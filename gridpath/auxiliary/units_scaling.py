# Copyright 2026 Sylvan Energy Analytics LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Units scaling: solve a scenario in units other than the native ones.

GridPath's native units are MW/MWh, USD, MMBtu, tonnes of CO2 and the
user's own water volume unit. Problems whose coefficients span many orders of
magnitude in those units (e.g. costs up to 1e9 next to matrix coefficients of
order 1) can be slow or numerically unreliable to solve. This module lets a
scenario be solved in rescaled units, e.g. GW/GWh and millions of USD.

The scaling is explicit and visible on disk; nothing is hidden inside the
solve:

#. The scale is part of the scenario definition in the database (the
   *units_scaling_options_id* of the scenario), as one scale factor for each
   *scaling metric* (see :code:`SCALING_METRICS`). A factor of 1000 for
   *power* means the problem is solved in units of 1000 MW (GW).
#. *gridpath_get_inputs* writes the input .tab files and then rescales them
   in place (:code:`rescale_inputs_directory`). The factors in effect are
   written to *units_scaling.csv* next to each *inputs* directory (i.e., in
   the scenario directory if the scenario is a single problem), once its
   files have been rescaled. The .tab files, the problem file and the solver
   log are therefore all in the scaled units. With *--keep_native_inputs*,
   the unscaled files are kept in an *inputs_native* directory next to each
   *inputs* directory for comparison.
#. After the solve, if there is a *units_scaling.csv* next to the problem's
   *inputs* directory, the results CSVs and the objective function value are
   converted back to native units (:code:`convert_results_directory`) before
   anything is imported into the database. The database only ever holds
   native units.

Every column of every input .tab file and every results CSV file must have
its units declared in the units registry (*units_registry.csv* in this
directory). Rescaling is refused, with an error, if it comes across a file or
a column that is not in the registry: silently leaving a column unscaled
would change the problem that is solved. The registry is deliberately limited
to the files and columns exercised by the scaled-examples test suite, which
solves every example in native and in scaled units and compares the results.

Units are written as products and quotients of the scaling metrics, e.g.
:code:`cost/power` for a variable cost in USD per MWh, or :code:`1` for a
dimensionless quantity. Time is never rescaled, so MW and MWh share the
*power* metric and a cost per MW-yr is :code:`cost/power`. One further token,
:code:`policy`, is resolved for each row: it stands for the unit of a generic
policy, which depends on how projects and transmission lines contribute to
the policy (see :code:`get_policy_metrics`); the row's policy is read from its
*policy_name* column.
"""

import csv
import io
import math
import os
import shutil

# The metrics that can be given a scale factor. Time is never rescaled, so
# power and energy share a metric.
SCALING_METRICS = ("power", "cost", "fuel", "emissions", "water")

SCALING_METRIC_DESCRIPTIONS = {
    "power": "electric power and energy (MW, MWh, MWs)",
    "cost": "costs and revenues (USD)",
    "fuel": "fuel energy (MMBtu or fuel units)",
    "emissions": "carbon emissions and carbon credits (tonnes CO2)",
    "water": "water volume (the user's volume unit; flows are volume per second)",
}

UNITS_SCALING_FILENAME = "units_scaling.csv"
NATIVE_INPUTS_DIRECTORY = "inputs_native"
UNITS_REGISTRY_FILE = os.path.join(os.path.dirname(__file__), "units_registry.csv")

INPUT = "input"
RESULT = "result"

# Cell values that are not numbers and are passed through as they are
NON_NUMERIC_CELLS = {"", ".", "None", "nan", "NaN", "NULL"}

# Suffix of the temporary files the rescaled content is written to before it
# replaces the original files
TEMPORARY_FILE_SUFFIX = ".rescaling"

# Modification time (1 January 2000 UTC) given to results CSV files that are
# already in a results directory before the results of a scaled solve are
# exported to it; see mark_stale_results
STALE_RESULTS_MTIME = 946684800

# Policy contribution types that fix the unit of a generic policy
EMISSIONS_PROJECT_COMPLIANCE_TYPES = {"emissions"}
POWER_PROJECT_COMPLIANCE_TYPES = {
    "stor_losses",
    "sod_exceedance",
    "sod_flat_block",
    "sod_stor",
}
EMISSIONS_TX_COMPLIANCE_TYPES = {"import_emissions"}
POWER_TX_COMPLIANCE_TYPES = {"tx_losses"}


class UnitsScalingError(Exception):
    """
    Raised when the inputs or results cannot be safely rescaled.
    """


# Scale factors
###############################################################################


def validate_scale_factors(factors):
    """
    :param factors: dictionary of the scale factor by scaling metric
    :return: dictionary with a (float) factor for every scaling metric;
        metrics that were not given are set to 1

    Check that the metrics are known and the factors positive and finite.
    """
    unknown = sorted(set(factors) - set(SCALING_METRICS))
    if unknown:
        raise UnitsScalingError(
            f"Unknown units scaling metric(s) {unknown}. The scaling metrics "
            f"are {list(SCALING_METRICS)}."
        )
    validated = {}
    for metric in SCALING_METRICS:
        factor = float(factors.get(metric, 1))
        if not (factor > 0 and math.isfinite(factor)):
            raise UnitsScalingError(
                f"The scale factor for {metric} must be positive and finite; "
                f"got {factor}."
            )
        validated[metric] = factor

    return validated


def scaling_is_active(factors):
    """
    :param factors: dictionary of the scale factor by scaling metric, or None
    :return: True if any factor is different from 1
    """
    return factors is not None and any(f != 1 for f in factors.values())


def write_units_scaling_file(problem_directory, factors):
    """
    :param problem_directory: the directory that has the problem's inputs
        directory (the scenario directory if the scenario is a single
        problem)
    :param factors: dictionary of the scale factor by scaling metric, or None

    Write the scale factors in effect for the problem's inputs. The file is
    only written if the inputs are scaled; a file left over from a previous
    run is removed otherwise.
    """
    file_path = os.path.join(problem_directory, UNITS_SCALING_FILENAME)
    if os.path.exists(file_path):
        os.remove(file_path)
    if not scaling_is_active(factors):
        return
    factors = validate_scale_factors(factors)
    with open(file_path, "w", newline="") as f:
        writer = csv.writer(f, delimiter=",", lineterminator="\n")
        writer.writerow(["metric", "scale_factor", "description"])
        for metric in SCALING_METRICS:
            writer.writerow(
                [
                    metric,
                    format_number(factors[metric]),
                    SCALING_METRIC_DESCRIPTIONS[metric],
                ]
            )


def read_units_scaling_file(problem_directory):
    """
    :param problem_directory: the directory that has the problem's inputs
        directory (the scenario directory if the scenario is a single
        problem)
    :return: dictionary of the scale factor by scaling metric, or None if
        the problem's inputs are not scaled
    """
    file_path = os.path.join(problem_directory, UNITS_SCALING_FILENAME)
    if not os.path.exists(file_path):
        return None
    with open(file_path, "r", newline="") as f:
        factors = {
            row["metric"]: float(row["scale_factor"]) for row in csv.DictReader(f)
        }
    factors = validate_scale_factors(factors)

    return factors if scaling_is_active(factors) else None


def get_scale_factors_from_database(conn, scenario_id):
    """
    :param conn: the database connection
    :param scenario_id: the scenario ID
    :return: dictionary of the scale factor by scaling metric, or None if
        the scenario has no units scaling options

    Databases created before units scaling was added have no
    *units_scaling_options_id* column in the *scenarios* table; their
    scenarios have no units scaling.
    """
    c = conn.cursor()
    scenarios_columns = [
        row[1] for row in c.execute("PRAGMA table_info(scenarios)").fetchall()
    ]
    if "units_scaling_options_id" not in scenarios_columns:
        return None
    units_scaling_options_id = c.execute(
        "SELECT units_scaling_options_id FROM scenarios WHERE scenario_id = ?",
        (scenario_id,),
    ).fetchone()[0]
    if units_scaling_options_id is None:
        return None
    rows = c.execute(
        """SELECT metric, scale_factor
        FROM inputs_options_units_scaling
        WHERE units_scaling_options_id = ?""",
        (units_scaling_options_id,),
    ).fetchall()
    factors = validate_scale_factors({metric: factor for (metric, factor) in rows})

    return factors if scaling_is_active(factors) else None


# Units
###############################################################################


def parse_unit(unit):
    """
    :param unit: the unit expression, e.g. "cost/power", "1/water", "power"
    :return: dictionary of the exponent by token (empty if dimensionless)

    A unit is a "/"-separated list whose first item is the numerator and
    whose other items are denominators; each item is a "*"-separated list of
    tokens or 1.
    """
    exponents = {}
    for i, part in enumerate(unit.split("/")):
        for token in part.split("*"):
            token = token.strip()
            if token == "":
                raise UnitsScalingError(f"Malformed unit '{unit}'.")
            if token == "1":
                continue
            exponents[token] = exponents.get(token, 0) + (1 if i == 0 else -1)

    return {t: e for (t, e) in exponents.items() if e != 0}


def native_to_scaled_multiplier(exponents, factors):
    """
    :param exponents: dictionary of the exponent by scaling metric
    :param factors: dictionary of the scale factor by scaling metric
    :return: the number to multiply a native-units value by to get its value
        in the scaled units

    A quantity of 2000 MW is 2 in units of 1000 MW: the multiplier of a
    metric is the inverse of its scale factor.
    """
    multiplier = 1.0
    for metric, exponent in exponents.items():
        if metric not in factors:
            raise UnitsScalingError(f"Unknown units scaling metric '{metric}'.")
        multiplier *= factors[metric] ** (-exponent)

    return multiplier


def format_number(x):
    """
    :param x: float
    :return: the shortest string that reads back as exactly x
    """
    return repr(float(x))


def is_nonzero_number(cell):
    """
    :param cell: string, the cell value
    :return: True if the cell is a finite number other than zero
    """
    if cell in NON_NUMERIC_CELLS:
        return False
    try:
        value = float(cell)
    except ValueError:
        return False

    return value != 0 and math.isfinite(value)


def rescale_cell(cell, multiplier, file_name, column):
    """
    :param cell: string, the cell value
    :param multiplier: float, the number to multiply the value by
    :return: string, the rescaled cell value
    """
    if multiplier == 1 or cell in NON_NUMERIC_CELLS:
        return cell
    try:
        value = float(cell)
    except ValueError:
        raise UnitsScalingError(
            f"Column '{column}' of {file_name} is declared in the units "
            f"registry to have units, but its value '{cell}' is not a number."
        )
    if value == 0 or math.isinf(value) or math.isnan(value):
        return cell

    return format_number(value * multiplier)


# Registry
###############################################################################


class UnitsRegistry(dict):
    """
    The units registry: a dictionary {(kind, file): {column: unit}}, with
    the set of the (kind, file, column) whose unit has been verified by the
    registry scan (tests/scan_units_scaling.py) in its *verified* attribute.
    """

    def __init__(self):
        super().__init__()
        self.verified = set()


def load_units_registry(registry_file=UNITS_REGISTRY_FILE):
    """
    :param registry_file: path to the registry CSV
    :return: UnitsRegistry
    """
    registry = UnitsRegistry()
    with open(registry_file, "r", newline="") as f:
        for row in csv.DictReader(f):
            columns = registry.setdefault((row["kind"], row["file"]), {})
            if row["column"] in columns:
                raise UnitsScalingError(
                    f"Column '{row['column']}' of {row['file']} is in the units "
                    f"registry more than once."
                )
            columns[row["column"]] = row["unit"]
            if row["verified"] == "1":
                registry.verified.add((row["kind"], row["file"], row["column"]))

    return registry


def check_file_is_registered(registry, kind, file_name, header):
    """
    Raise an error if the file or any of its columns is not in the registry.
    """
    if (kind, file_name) not in registry:
        raise UnitsScalingError(
            f"The {kind} file {file_name} is not in the units registry "
            f"({os.path.basename(UNITS_REGISTRY_FILE)}), so this scenario "
            f"cannot be solved in scaled units: the units of each of the "
            f"file's columns must be declared (and covered by the scaled "
            f"examples tests) first."
        )
    unknown_columns = [c for c in header if c not in registry[kind, file_name]]
    if unknown_columns:
        raise UnitsScalingError(
            f"Column(s) {unknown_columns} of the {kind} file {file_name} are "
            f"not in the units registry "
            f"({os.path.basename(UNITS_REGISTRY_FILE)}), so this scenario "
            f"cannot be solved in scaled units: the units of the column(s) "
            f"must be declared (and covered by the scaled examples tests) "
            f"first."
        )


# Row-dependent units
###############################################################################


def read_table(file_path, delimiter):
    """
    :return: the header (list) and the rows (list of lists) of the file
    """
    with open(file_path, "r", newline="") as f:
        rows = list(csv.reader(f, delimiter=delimiter))
    if not rows:
        return [], []

    return rows[0], rows[1:]


def read_inputs_column_values(inputs_directory, file_name, columns):
    """
    :return: list of tuples with the values of the columns in each row of
        the input file; an empty list if the file does not exist
    """
    file_path = os.path.join(inputs_directory, file_name)
    if not os.path.exists(file_path):
        return []
    header, rows = read_table(file_path, delimiter="\t")
    indices = [header.index(c) for c in columns]

    return [tuple(row[i] for i in indices) for row in rows]


def get_policy_metrics(inputs_directory):
    """
    :param inputs_directory: the inputs directory of the subproblem/stage
    :return: dictionary of the scaling metric ("power" or "emissions") of
        each generic policy's unit by policy name

    The unit of a generic policy is not an input: it follows from what
    contributes to the policy. Contributions with the *emissions* project
    compliance type, import emissions of transmission lines and markets, and
    carbon credits are in emissions units; the storage losses, transmission
    losses and slice-of-day contributions are in power/energy units. The
    *f_output* compliance type has an explicit coefficient per unit of
    power, so it does not fix the unit; a policy with only such
    contributions is taken to be in power/energy units.

    A policy with contributions of both kinds is dimensionally inconsistent
    and cannot be rescaled.
    """
    evidence = {}

    def add(policy, metric, source):
        evidence.setdefault(policy, {}).setdefault(metric, source)

    for (policy,) in read_inputs_column_values(
        inputs_directory, "policy_zones.tab", ["policy_name"]
    ):
        evidence.setdefault(policy, {})
    for policy, compliance_type in read_inputs_column_values(
        inputs_directory, "project_policy_zones.tab", ["policy_name", "compliance_type"]
    ):
        if compliance_type in EMISSIONS_PROJECT_COMPLIANCE_TYPES:
            add(policy, "emissions", f"project compliance type {compliance_type}")
        elif compliance_type in POWER_PROJECT_COMPLIANCE_TYPES:
            add(policy, "power", f"project compliance type {compliance_type}")
    for policy, compliance_type in read_inputs_column_values(
        inputs_directory,
        "transmission_policy_zones.tab",
        ["policy_name", "compliance_type"],
    ):
        if compliance_type in EMISSIONS_TX_COMPLIANCE_TYPES:
            add(policy, "emissions", f"transmission compliance type {compliance_type}")
        elif compliance_type in POWER_TX_COMPLIANCE_TYPES:
            add(policy, "power", f"transmission compliance type {compliance_type}")
    for file_name, source in [
        ("transmission_policy_import_emissions.tab", "transmission import emissions"),
        ("market_policy_import_emissions.tab", "market import emissions"),
        ("policy_zones_carbon_credits_zone_mapping.tab", "carbon credits"),
    ]:
        for (policy,) in read_inputs_column_values(
            inputs_directory, file_name, ["policy_name"]
        ):
            add(policy, "emissions", source)
    for (policy,) in read_inputs_column_values(
        inputs_directory, "policy_month_hour_requirements.tab", ["policy_name"]
    ):
        add(policy, "power", "month-hour requirement")

    policy_metrics = {}
    for policy, metrics in evidence.items():
        if len(metrics) > 1:
            raise UnitsScalingError(
                f"Generic policy {policy} has contributions in both "
                f"power/energy units ({metrics['power']}) and emissions units "
                f"({metrics['emissions']}), so its unit cannot be determined "
                f"and the scenario cannot be solved in scaled units."
            )
        policy_metrics[policy] = list(metrics)[0] if metrics else "power"

    return policy_metrics


class RowUnitContext(object):
    """
    What is needed to resolve the row-dependent unit tokens for the files of
    one inputs (or results) directory.
    """

    def __init__(self, inputs_directory):
        self.inputs_directory = inputs_directory
        self._policy_metrics = None

    @property
    def policy_metrics(self):
        if self._policy_metrics is None:
            self._policy_metrics = get_policy_metrics(self.inputs_directory)
        return self._policy_metrics

    def policy_metric(self, policy, file_name):
        if policy not in self.policy_metrics:
            raise UnitsScalingError(
                f"Policy {policy} in {file_name} is not in policy_zones.tab, so "
                f"its unit cannot be determined."
            )
        return self.policy_metrics[policy]


def resolve_row_exponents(exponents, header_index, row, context, file_name):
    """
    :param exponents: dictionary of the exponent by token for the column
    :param header_index: dictionary of the column index by column name
    :param row: list, the row's values
    :param context: RowUnitContext
    :return: dictionary of the exponent by scaling metric for the row
    """
    if "policy" not in exponents:
        return exponents
    if "policy_name" not in header_index:
        raise UnitsScalingError(
            f"{file_name} has columns in policy units but no policy_name "
            f"column to determine the unit from."
        )
    resolved = {t: e for (t, e) in exponents.items() if t != "policy"}
    metric = context.policy_metric(row[header_index["policy_name"]], file_name)
    resolved[metric] = resolved.get(metric, 0) + exponents["policy"]

    return {t: e for (t, e) in resolved.items() if e != 0}


# Rescaling files
###############################################################################


def rescale_file(
    file_path,
    kind,
    factors,
    registry,
    context,
    delimiter,
    to_native,
    unverified_columns=None,
):
    """
    :param file_path: the file to rescale
    :param kind: INPUT or RESULT
    :param factors: dictionary of the scale factor by scaling metric
    :param registry: the units registry
    :param context: RowUnitContext
    :param delimiter: the file's delimiter
    :param to_native: boolean; False converts native units to scaled units,
        True converts scaled units to native units
    :param unverified_columns: list to which the (file, column) of the
        rescaled columns whose unit is not verified in the registry are
        added; not checked if None
    :return: the path of the temporary file with the rescaled content, or
        None if the file needs no changes

    Rescale every column of the file that has units. The file itself is not
    changed: the rescaled content is written to a temporary file next to it,
    which the caller moves into place once all files of the directory have
    been rescaled (see rescale_files). Raises an error if the file or any of
    its columns is not in the units registry.
    """
    file_name = os.path.basename(file_path)
    with open(file_path, "r", newline="") as f:
        content = f.read()
    line_terminator = "\r\n" if "\r\n" in content else "\n"
    rows = list(csv.reader(io.StringIO(content, newline=""), delimiter=delimiter))
    header, data_rows = (rows[0], rows[1:]) if rows else ([], [])
    check_file_is_registered(registry, kind, file_name, header)

    header_index = {c: i for (i, c) in enumerate(header)}
    column_exponents = {
        i: parse_unit(registry[kind, file_name][c]) for (i, c) in enumerate(header)
    }
    columns_with_units = [i for (i, e) in column_exponents.items() if e]
    fixed_multipliers = {}
    for i in columns_with_units:
        if "policy" not in column_exponents[i]:
            fixed_multipliers[i] = native_to_scaled_multiplier(
                column_exponents[i], factors
            )

    changed = False
    for row in data_rows:
        for i in columns_with_units:
            if i >= len(row):
                continue
            if i in fixed_multipliers:
                multiplier = fixed_multipliers[i]
            else:
                multiplier = native_to_scaled_multiplier(
                    resolve_row_exponents(
                        column_exponents[i], header_index, row, context, file_name
                    ),
                    factors,
                )
            if to_native:
                multiplier = 1 / multiplier
            new_cell = rescale_cell(row[i], multiplier, file_name, header[i])
            if new_cell != row[i]:
                row[i] = new_cell
                changed = True

    if not changed:
        return None

    if unverified_columns is not None:
        for i in columns_with_units:
            if (kind, file_name, header[i]) not in registry.verified and any(
                i < len(row) and is_nonzero_number(row[i]) for row in data_rows
            ):
                unverified_columns.append((file_name, header[i]))

    temporary_path = file_path + TEMPORARY_FILE_SUFFIX
    with open(temporary_path, "w", newline="") as f:
        writer = csv.writer(f, delimiter=delimiter, lineterminator=line_terminator)
        writer.writerow(header)
        writer.writerows(data_rows)

    return temporary_path


def rescale_files(
    file_paths,
    kind,
    factors,
    registry,
    context,
    delimiter,
    to_native,
    refuse_unverified=False,
):
    """
    :param file_paths: list of the files to rescale
    :param refuse_unverified: boolean; raise an error if a column whose unit
        is not verified in the registry has values to rescale
    :return: sorted list of the (file, column) of the rescaled columns whose
        unit is not verified in the registry

    Rescale the files, all or none: the rescaled content of every file is
    first written to a temporary file, and the temporary files only replace
    the originals once all of them have been written without error.
    """
    temporary_paths = {}
    unverified_columns = []
    try:
        for file_path in file_paths:
            temporary_path = rescale_file(
                file_path=file_path,
                kind=kind,
                factors=factors,
                registry=registry,
                context=context,
                delimiter=delimiter,
                to_native=to_native,
                unverified_columns=unverified_columns,
            )
            if temporary_path is not None:
                temporary_paths[file_path] = temporary_path
        if refuse_unverified and unverified_columns:
            raise UnitsScalingError(
                f"The units of the {kind} column(s) "
                f"{format_columns(unverified_columns)} are in the units "
                f"registry ({os.path.basename(UNITS_REGISTRY_FILE)}) but have "
                f"not been verified: no example has values in these columns "
                f"that make it into the problem, so the registry scan "
                f"(tests/scan_units_scaling.py) cannot confirm that rescaling "
                f"them leaves the problem unchanged. This scenario has "
                f"nonzero values in them, so it cannot be solved in scaled "
                f"units until an example that exercises them is added."
            )
    except Exception:
        for temporary_path in temporary_paths.values():
            os.remove(temporary_path)
        raise
    for file_path, temporary_path in temporary_paths.items():
        os.replace(temporary_path, file_path)

    return sorted(set(unverified_columns))


def format_columns(columns):
    """
    :param columns: list of (file, column)
    :return: string listing the columns
    """
    return ", ".join(f"{column} ({file_name})" for file_name, column in columns)


def rescale_inputs_directory(
    inputs_directory,
    factors,
    keep_native_inputs=False,
    registry=None,
    check_verified=True,
):
    """
    :param inputs_directory: an *inputs* directory with native-units .tab
        files as written by *gridpath_get_inputs*
    :param factors: dictionary of the scale factor by scaling metric
    :param keep_native_inputs: boolean; keep a copy of the native-units
        files in an *inputs_native* directory next to the inputs directory
    :param registry: the units registry (loaded from the default file if
        not specified)
    :param check_verified: boolean; refuse to rescale columns whose unit is
        not verified in the registry (the registry scan, which is what
        verifies the units, turns this off)

    Rescale all input files in the directory from native units to the scaled
    units. Nothing is rewritten unless every file and column in the
    directory is in the units registry and the unit of every column that has
    values to rescale has been verified.

    The scale factors are written to the units_scaling.csv file next to the
    inputs directory once its files have been rescaled. That file is what
    says that the inputs (and so the results the model exports) are in
    scaled units; it is removed first, so that it is never there along with
    native-units inputs, e.g., if the rescaling is refused.
    """
    problem_directory = os.path.dirname(os.path.normpath(inputs_directory))
    write_units_scaling_file(problem_directory, None)
    native_directory = os.path.join(problem_directory, NATIVE_INPUTS_DIRECTORY)
    if os.path.exists(native_directory):
        shutil.rmtree(native_directory)
    if not scaling_is_active(factors):
        return
    factors = validate_scale_factors(factors)
    if registry is None:
        registry = load_units_registry()

    file_names = sorted(os.listdir(inputs_directory))
    not_tab_files = [f for f in file_names if not f.endswith(".tab")]
    if not_tab_files:
        raise UnitsScalingError(
            f"Unexpected file(s) {not_tab_files} in {inputs_directory}: only "
            f".tab files can be rescaled."
        )

    # Check everything before changing anything
    for file_name in file_names:
        header, _ = read_table(os.path.join(inputs_directory, file_name), "\t")
        check_file_is_registered(registry, INPUT, file_name, header)

    # The row-dependent units are determined from the native files; the
    # values they depend on are not numbers, so are not changed by rescaling
    context = RowUnitContext(inputs_directory)
    _ = context.policy_metrics

    if keep_native_inputs:
        shutil.copytree(inputs_directory, native_directory)

    rescale_files(
        file_paths=[os.path.join(inputs_directory, f) for f in file_names],
        kind=INPUT,
        factors=factors,
        registry=registry,
        context=context,
        delimiter="\t",
        to_native=False,
        refuse_unverified=check_verified,
    )
    write_units_scaling_file(problem_directory, factors)


def mark_stale_results(results_directory):
    """
    :param results_directory: a *results* directory

    Called before the results of a scaled solve are exported. GridPath does
    not empty the results directory before exporting, so it may hold results
    CSV files from a previous run that this run does not write again (and
    that are already in native units if that run was scaled). So that
    convert_results_directory can tell such files from the ones this run has
    exported, give them a fixed modification time in the past.
    """
    for file_name in os.listdir(results_directory):
        if file_name.endswith(".csv"):
            os.utime(
                os.path.join(results_directory, file_name),
                (STALE_RESULTS_MTIME, STALE_RESULTS_MTIME),
            )


def convert_results_directory(
    results_directory, inputs_directory, factors, registry=None
):
    """
    :param results_directory: a *results* directory with the results CSV
        files as exported by the (scaled) model
    :param inputs_directory: the *inputs* directory of the same
        subproblem/stage
    :param factors: dictionary of the scale factor by scaling metric
    :param registry: the units registry (loaded from the default file if
        not specified)

    :return: sorted list of the (file, column) of the converted columns
        whose unit is not verified in the registry

    Convert the results CSV files in the directory from the scaled units
    back to native units, all or none: nothing is rewritten unless every
    file and column in the directory is in the units registry. Files marked
    as left over from a previous run (see mark_stale_results) are not
    converted.
    """
    if not scaling_is_active(factors):
        return []
    factors = validate_scale_factors(factors)
    if registry is None:
        registry = load_units_registry()

    file_paths = [
        os.path.join(results_directory, f)
        for f in sorted(os.listdir(results_directory))
        if f.endswith(".csv")
    ]
    file_paths = [f for f in file_paths if os.path.getmtime(f) != STALE_RESULTS_MTIME]
    try:
        unverified_columns = rescale_files(
            file_paths=file_paths,
            kind=RESULT,
            factors=factors,
            registry=registry,
            context=RowUnitContext(inputs_directory),
            delimiter=",",
            to_native=True,
        )
    except UnitsScalingError as e:
        raise UnitsScalingError(
            f"{e} The results in {results_directory} have been left in the "
            f"scaled units."
        )
    # The units of results columns are verified by comparing the results of
    # the examples solved in native and in scaled units, which is only
    # possible for the columns that have nonzero values in an example. The
    # other columns are converted with the unit in the registry, but flagged
    # (regardless of the --quiet setting).
    if unverified_columns:
        print(
            f"WARNING: converted the results column(s) "
            f"{format_columns(unverified_columns)} from the scaled to native "
            f"units with units from the units registry that no example has "
            f"verified yet. Check these results before relying on them."
        )

    return unverified_columns


def objective_to_native(objective_function_value, factors):
    """
    :param objective_function_value: the objective of the scaled problem
    :param factors: dictionary of the scale factor by scaling metric, or None
    :return: the objective in native cost units
    """
    if not scaling_is_active(factors):
        return objective_function_value

    return objective_function_value * factors["cost"]
