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
Check the units registry (gridpath/auxiliary/units_registry.csv) against
every scenario directory under a location (the examples directory by
default). Units scaling (gridpath/auxiliary/units_scaling.py) multiplies the
input columns by powers of the scale factors according to the registry, so a
wrong unit in the registry silently changes the problem that is solved. This
scan is what keeps the registry honest. It has two modes.

**Structural mode (the default; nothing is solved).** Each scenario is copied
to a temporary directory and each of its problems is built twice: from the
native inputs and from the inputs rescaled with a set of odd, distinct prime
scale factors. The scaled problem must be an exact row and column scaling of
the native one: there must be a multiplier for every constraint and for every
variable (1 for integer variables, and the inverse of the cost scale factor
for the objective function) that takes every coefficient, right-hand side and
variable bound of the native problem to the one of the scaled problem. A
column with a wrong unit breaks this for every coefficient it enters, whether
or not the constraint binds in the solution. Before the problems are built,
zero and missing values of columns with units are replaced with nonzero ones
(where the problem still builds), so that, e.g., penalty costs that the
examples leave at zero are also checked.

A unit is only checked by the above if the column's values make it into a
problem. To know which do, with --check_verified the input columns with units
are also multiplied by a constant, one scenario at a time, and the problems
rebuilt: a column is *verified* if that changes a problem (of a scenario
whose structural check passes). The registry records the outcome in its
*verified* column, and units scaling refuses to rescale a nonzero value in a
column with units that is not verified. With --check_verified, the scan fails
if the registry's *verified* column is out of date for the input columns;
--update_registry rewrites it instead. A few columns that are only used when
results are exported are verified by review (REVIEWED_COLUMNS).

**Solve mode (--solve).** Each scenario that has native results (i.e., the
examples after the test suite has run) is solved in the scaled units, and the
objective function value and the results CSVs, which GridPath converts back
to native units after the solve, are compared with the native ones. The
objective function value must match. The values of a results column may
differ between two solves of a degenerate problem, but a results column with
a wrong unit in the registry differs from the native one by the same power of
the (prime) scale factors in every row, which is what the scan looks for. If
the solver fails on the scaled problem with the first set of scale factors,
the next set is tried. A results column with units is *verified* if it has a
nonzero value that comes out the same as the native one in a scenario that
passes; units scaling warns when it converts a results column that is not.
Which columns have such values depends on the solutions found, so the
registry's *verified* column is not checked for the results columns, only
rewritten with --update_registry.

Usage::

    python -m tests.scan_units_scaling
        [--scenario_location examples] [--scenarios A B ...] [--solve]
        [--check_verified] [--update_registry] [--n_parallel N] [--quiet]

The exit status is nonzero if any check fails, or if no scenario was
checked at all. The parallel test runner (scripts/run_tests_parallel.py)
runs the structural mode after its test lanes have regenerated the examples;
the CI workflow also runs it with --check_verified, and the solve mode, in
one of its jobs.
"""

import argparse
import csv
import itertools
import logging
import math
import multiprocessing
import os
import shutil
import subprocess
import sys
import tempfile
import time
import warnings
from collections import Counter, defaultdict, deque

from gridpath.auxiliary import units_scaling
from gridpath.auxiliary.units_scaling import (
    INPUT,
    NATIVE_INPUTS_DIRECTORY,
    NON_NUMERIC_CELLS,
    RESULT,
    UNITS_REGISTRY_FILE,
    UNITS_SCALING_FILENAME,
)

# Odd, distinct primes, so that no product of powers of the factors is 1 and
# the power of each factor in a ratio can be told from the ratio. The solve
# mode falls back to the next set if the solver fails with a set (some
# examples are numerically fragile); the structural mode uses the first set.
FACTOR_SETS = [
    {"power": 7.0, "cost": 13.0, "fuel": 11.0, "emissions": 17.0, "water": 19.0},
    {"power": 7.0, "cost": 1013.0, "fuel": 11.0, "emissions": 17.0, "water": 19.0},
    {"power": 23.0, "cost": 101.0, "fuel": 11.0, "emissions": 17.0, "water": 19.0},
]

# Not copied to the temporary scenario directories: outputs of previous runs,
# including the input files that a run writes for the next subproblem (which
# are in the units of that run). The pass-through input files that a run
# writes for the next stage are emptied instead (see copy_scenario).
IGNORE_PATTERNS = (
    "results",
    "logs",
    "prob_sol_files",
    "*linked_timepoint*",
    NATIVE_INPUTS_DIRECTORY,
)
PASS_THROUGH_DIRECTORY = "pass_through_inputs"

# Value given to zero and missing cells of columns with units, and the
# number the cells of a column are multiplied by to see whether the column
# makes it into the problem
INJECTED_VALUE = "1.25"
PERTURBATION_MULTIPLIER = 1.5
# Flag columns that are turned on along with the injected values, so that
# the injected violation penalties make it into the problem
ENABLED_FLAG_COLUMNS = ("allow_unserved_energy", "allow_overgeneration")
ENABLED_FLAG_COLUMNS_CONTAIN = ("allow", "violation")
# Input columns with units that are taken as verified although their values
# are not in any example problem, because in the examples they are only used
# when the results are exported. Their units have been reviewed by hand, and
# the results they go into are compared in the solve mode.
REVIEWED_COLUMNS = {
    # The threshold above which unserved energy is in the loss-of-load
    # summary; compared with the unserved energy in the same units
    ("load_zones.tab", "unserved_energy_stats_threshold_mw"),
    # Divides the committed capacity to get the committed units results
    ("projects.tab", "unit_size_mw"),
    # Multiplies the power output to get the emissions results; in the
    # problem only with a carbon cap, tax or policy, which no example with
    # non-fuel emissions has
    ("projects.tab", "nonfuel_carbon_emissions_per_mwh"),
}
# Columns that are left as they are: a value in them is not allowed along
# with other inputs of the examples
NOT_INJECTED_COLUMNS = {
    "load_component_params.tab": {"load_level_default"},
    "projects.tab": {"startup_fuel_mmbtu_per_mw"},
    "project_carbon_credits.tab": {
        "intensity_threshold_emissions_toCO2_per_MWh",
        "absolute_threshold_emissions_toCO2",
    },
    "new_build_potentials.tab": {
        "min_new_build_power",
        "max_new_build_power",
        "min_capacity_power",
        "max_capacity_power",
        "min_new_build_stor_energy",
        "max_new_build_stor_energy",
        "min_capacity_stor_energy",
        "max_capacity_stor_energy",
        "min_new_procured_energy",
        "max_new_procured_energy",
        "min_total_procured_energy",
        "max_total_procured_energy",
    },
}

# Relative tolerance on coefficients, right-hand sides and bounds
COEFFICIENT_TOLERANCE = 1e-9
# Relative tolerances on the objective function and results values in the
# solve mode
OBJECTIVE_TOLERANCE = 1e-6
# GridPath rounds the objective function value of the scenarios in the
# examples directory to two decimals; the scaled copies are solved elsewhere,
# so are not rounded
OBJECTIVE_ABSOLUTE_TOLERANCE = 6e-3
RESULTS_TOLERANCE = 1e-5
RATIO_TOLERANCE = 3e-4

OBJECTIVE_ROW = "__objective__"
# The "variable" that stands for the constant 1: the right-hand sides, the
# constants and the variable bounds are its coefficients
CONSTANT = "__constant__"


def parse_arguments(args):
    parser = argparse.ArgumentParser(description=__doc__.split("Usage::")[0])
    parser.add_argument(
        "--scenario_location",
        default=os.path.join(os.path.dirname(__file__), "..", "examples"),
        help="Directory holding the scenario directories to check.",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        default=None,
        help="Only check these scenarios (default: all in the location).",
    )
    parser.add_argument(
        "--solve",
        action="store_true",
        help="Solve mode: solve every scenario in scaled units and compare "
        "the objective function value and the results with the native ones.",
    )
    parser.add_argument(
        "--check_verified",
        action="store_true",
        help="Structural mode: also find which input columns with units make "
        "it into a problem, and fail if the verified column of the registry "
        "says otherwise. Use with all scenarios.",
    )
    parser.add_argument(
        "--update_registry",
        action="store_true",
        help="Rewrite the verified column of the registry: for the input "
        "columns in the structural mode, for the results columns in the "
        "solve mode. Use with all scenarios.",
    )
    parser.add_argument(
        "--n_parallel",
        type=int,
        default=max(1, min(4, os.cpu_count() or 1)),
        help="Number of scenarios to check in parallel.",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Do not print per-scenario progress."
    )
    return parser.parse_args(args)


# Scenario directories
###############################################################################


def list_scenarios(scenario_location, scenarios=None):
    """
    :return: the scenario directories (names) to check: those with input
        files that are not themselves in scaled units
    """
    selected = []
    for scenario in sorted(os.listdir(scenario_location)):
        if scenarios is not None and scenario not in scenarios:
            continue
        scenario_directory = os.path.join(scenario_location, scenario)
        if not os.path.isdir(scenario_directory):
            continue
        inputs_directories = find_inputs_directories(scenario_directory)
        if not inputs_directories or any(
            os.path.exists(os.path.join(os.path.dirname(d), UNITS_SCALING_FILENAME))
            for d in inputs_directories
        ):
            continue
        selected.append(scenario)

    return selected


def find_inputs_directories(scenario_directory):
    return sorted(
        os.path.join(root, "inputs")
        for root, directories, _ in os.walk(scenario_directory)
        if "inputs" in directories
    )


def copy_scenario(scenario_location, scenario, destination_location):
    destination = os.path.join(destination_location, scenario)
    shutil.copytree(
        os.path.join(scenario_location, scenario),
        destination,
        ignore=shutil.ignore_patterns(*IGNORE_PATTERNS),
    )
    # Leave only the headers of the pass-through input files, as at the
    # start of a run
    for root, _, files in os.walk(destination):
        if os.path.basename(root) == PASS_THROUGH_DIRECTORY:
            for file_name in files:
                with open(os.path.join(root, file_name), "r", newline="") as f:
                    header = f.readline()
                with open(os.path.join(root, file_name), "w", newline="") as f:
                    f.write(header)

    return destination


def get_problem_cells(scenario_directory):
    """
    :return: list of the (weather iteration, hydro iteration, availability
        iteration, subproblem, stage) directory names of the scenario's
        problems, and whether the scenario has stages
    """
    from gridpath.auxiliary.scenario_chars import (
        ScenarioDirectoryStructure,
        get_scenario_structure_from_disk,
        iterate_directory_structure,
    )

    scenario_structure = get_scenario_structure_from_disk(scenario_directory)
    directory_structure = ScenarioDirectoryStructure(
        scenario_structure
    ).SCENARIO_DIRECTORY_STRUCTURE
    cells = [
        (
            cell.weather_iteration_str,
            cell.hydro_iteration_str,
            cell.availability_iteration_str,
            cell.subproblem_str,
            cell.stage_str,
        )
        for cell in iterate_directory_structure(directory_structure)
    ]

    return cells, scenario_structure.STAGE_FLAG


# Extracting and comparing problems
###############################################################################


def extract_problem(scenario_directory, cell, multi_stage):
    """
    :return: dictionary with the problem's rows {name: (lower, upper,
        {variable: coefficient}, {(variable, variable): coefficient})} (the
        last item has the quadratic terms; the objective function is the row
        OBJECTIVE_ROW, with its constant as both bounds), its variables
        {name: (lower bound, upper bound, is discrete)}, and the names of
        the rows that are neither linear nor quadratic (which are not in the
        rows)
    """
    from pyomo.environ import Constraint, Objective, value
    from pyomo.repn import generate_standard_repn

    from gridpath import run_scenario

    build_arguments = argparse.Namespace(
        quiet=True, skip_duals=True, report_timing=False
    )
    _, instance = run_scenario.create_problem(
        scenario_directory, *cell, multi_stage, build_arguments
    )

    rows, variables, nonlinear_rows = {}, {}, []

    def add_row(name, expression, lower, upper):
        repn = generate_standard_repn(expression, compute_values=True, quadratic=True)
        if repn.nonlinear_expr is not None:
            nonlinear_rows.append(name)
            return

        def variable_name(variable):
            if variable.name not in variables:
                variables[variable.name] = (
                    variable.lb,
                    variable.ub,
                    not variable.is_continuous(),
                )
            return variable.name

        coefficients, quadratic_coefficients = {}, {}
        for coefficient, variable in zip(repn.linear_coefs, repn.linear_vars):
            if coefficient != 0:
                key = variable_name(variable)
                coefficients[key] = coefficients.get(key, 0) + coefficient
        for coefficient, pair in zip(repn.quadratic_coefs, repn.quadratic_vars):
            if coefficient != 0:
                key = tuple(sorted(variable_name(variable) for variable in pair))
                quadratic_coefficients[key] = (
                    quadratic_coefficients.get(key, 0) + coefficient
                )
        constant = repn.constant
        rows[name] = (
            None if lower is None else lower - constant,
            None if upper is None else upper - constant,
            coefficients,
            quadratic_coefficients,
        )

    for constraint in instance.component_data_objects(Constraint, active=True):
        add_row(
            constraint.name,
            constraint.body,
            None if constraint.lower is None else value(constraint.lower),
            None if constraint.upper is None else value(constraint.upper),
        )
    for objective in instance.component_data_objects(Objective, active=True):
        add_row(OBJECTIVE_ROW, objective.expr, 0, 0)

    return {"rows": rows, "variables": variables, "nonlinear_rows": nonlinear_rows}


def log_ratio(native_value, scaled_value):
    """
    :return: the log of scaled/native; None if both are zero, missing or
        infinite (nothing to check); nan if they cannot be a rescaling of
        each other
    """

    def nothing(x):
        return x is None or x == 0 or math.isinf(x)

    if nothing(native_value) or nothing(scaled_value):
        return None if native_value == scaled_value else float("nan")
    ratio = scaled_value / native_value

    return math.log(ratio) if ratio > 0 else float("nan")


def compare_problems(native, scaled, factors):
    """
    :return: list of strings describing how the scaled problem fails to be a
        row and column scaling of the native problem (empty if it is one)

    If x' = x / C is the vector of the variables in scaled units, with C the
    (diagonal) scale of each variable, then the scaled problem must be
    A' = R A C, b' = R b and l' = l / C, with R the (diagonal) scale of each
    row and 1 / (cost scale factor) for the objective function, and C = 1
    for integer variables. Find log R and log C from the ratios of the
    coefficients, starting from the objective function row and from the
    constant (the right-hand sides, constants and variable bounds are
    treated as the coefficients of a variable that is 1), then from the
    integer variables; every coefficient must agree with them.
    """
    if set(native["rows"]) != set(scaled["rows"]) or set(
        native["nonlinear_rows"]
    ) != set(scaled["nonlinear_rows"]):
        return ["the native and scaled problems do not have the same rows"]

    problems = []
    # Edges of the rows-variables graph with the log of the coefficient ratio
    row_edges, variable_edges = defaultdict(dict), defaultdict(dict)

    def add_edge(row, variable, native_value, scaled_value, description):
        weight = log_ratio(native_value, scaled_value)
        if weight is None:
            return
        if math.isnan(weight):
            problems.append(
                f"{row}: {description} is {scaled_value} in the scaled problem "
                f"and {native_value} in the native problem"
            )
            return
        row_edges[row][variable] = weight
        variable_edges[variable][row] = weight

    for row, (lower, upper, coefficients, _) in native["rows"].items():
        scaled_lower, scaled_upper, scaled_coefficients, _ = scaled["rows"][row]
        if set(coefficients) != set(scaled_coefficients):
            problems.append(f"{row}: not the same variables in the scaled problem")
            continue
        for variable, coefficient in coefficients.items():
            add_edge(
                row,
                variable,
                coefficient,
                scaled_coefficients[variable],
                f"the coefficient of {variable}",
            )
        # An equality has the same lower and upper bound; a range constraint
        # is checked as two rows
        add_edge(row, CONSTANT, lower, scaled_lower, "the lower bound")
        if upper != lower or scaled_upper != scaled_lower:
            add_edge(
                row + " (upper bound)", CONSTANT, upper, scaled_upper, "the upper bound"
            )
            for variable, weight in row_edges[row].items():
                if variable != CONSTANT:
                    row_edges[row + " (upper bound)"][variable] = weight
                    variable_edges[variable][row + " (upper bound)"] = weight
    for variable, (lower, upper, _) in native["variables"].items():
        scaled_lower, scaled_upper, _ = scaled["variables"][variable]
        for bound, scaled_bound, which in [
            (lower, scaled_lower, "lower"),
            (upper, scaled_upper, "upper"),
        ]:
            # The row "variable >= bound"
            bound_row = f"{variable} ({which} bound)"
            add_edge(bound_row, CONSTANT, bound, scaled_bound, "the bound")
            if bound_row in row_edges:
                row_edges[bound_row][variable] = 0.0
                variable_edges[variable][bound_row] = 0.0

    row_log, variable_log = {}, {}
    inconsistent = set()

    def spread(queue):
        while queue:
            kind, name = queue.popleft()
            if kind == "row":
                for variable, weight in row_edges[name].items():
                    implied = weight - row_log[name]
                    if variable not in variable_log:
                        variable_log[variable] = implied
                        queue.append(("variable", variable))
                    elif abs(variable_log[variable] - implied) > COEFFICIENT_TOLERANCE:
                        inconsistent.add((name, variable))
            else:
                for row, weight in variable_edges[name].items():
                    implied = weight - variable_log[name]
                    if row not in row_log:
                        row_log[row] = implied
                        queue.append(("row", row))
                    elif abs(row_log[row] - implied) > COEFFICIENT_TOLERANCE:
                        inconsistent.add((row, name))

    # The objective function is in cost units and the constant is 1
    queue = deque()
    if OBJECTIVE_ROW in row_edges:
        row_log[OBJECTIVE_ROW] = -math.log(factors["cost"])
        queue.append(("row", OBJECTIVE_ROW))
    if CONSTANT in variable_edges:
        variable_log[CONSTANT] = 0.0
        queue.append(("variable", CONSTANT))
    spread(queue)
    # Integer variables cannot be rescaled
    for variable in sorted(variable_edges):
        if variable not in variable_log and native["variables"][variable][2]:
            variable_log[variable] = 0.0
            spread(deque([("variable", variable)]))
    # Whatever is left is not connected to the objective function, to a
    # constant or to an integer variable, so only needs to be consistent
    # with itself
    for variable in sorted(variable_edges):
        if variable not in variable_log:
            variable_log[variable] = 0.0
            spread(deque([("variable", variable)]))

    for row, variable in sorted(inconsistent):
        what = (
            "the right-hand side, constant or bound"
            if variable == CONSTANT
            else f"the coefficient of {variable}"
        )
        problems.append(
            f"{row}: {what} is not scaled consistently with the rest of the "
            f"problem (scaled/native = "
            f"{describe_ratio(math.exp(row_edges[row][variable]), factors)}; "
            f"expected "
            f"{describe_ratio(math.exp(row_log[row] + variable_log[variable]), factors)})"
        )

    for variable, (_, _, discrete) in native["variables"].items():
        if discrete and abs(variable_log.get(variable, 0)) > COEFFICIENT_TOLERANCE:
            problems.append(
                f"{variable}: integer variable is rescaled (by "
                f"{describe_ratio(math.exp(-variable_log[variable]), factors)})"
            )

    # Quadratic terms
    for row, (_, _, _, quadratic_coefficients) in native["rows"].items():
        scaled_quadratic_coefficients = scaled["rows"][row][3]
        if set(quadratic_coefficients) != set(scaled_quadratic_coefficients):
            problems.append(
                f"{row}: not the same quadratic terms in the scaled problem"
            )
            continue
        for pair, coefficient in quadratic_coefficients.items():
            weight = log_ratio(coefficient, scaled_quadratic_coefficients[pair])
            expected = row_log.get(row, 0) + sum(variable_log.get(v, 0) for v in pair)
            if math.isnan(weight) or abs(weight - expected) > COEFFICIENT_TOLERANCE:
                problems.append(
                    f"{row}: the coefficient of {pair[0]} x {pair[1]} is not "
                    f"scaled consistently with the rest of the problem"
                )

    return problems


MONOMIALS = sorted(
    itertools.product(range(-2, 3), repeat=len(units_scaling.SCALING_METRICS)),
    key=lambda exponents: sum(abs(e) for e in exponents),
)


def ratio_exponents(ratio, factors, max_total_exponent=3):
    """
    :return: tuple of the exponent of each scaling metric's factor if the
        ratio is a product of (small) powers of the factors; None otherwise
    """
    if not ratio > 0:
        return None
    log_ratio = math.log(ratio)
    for exponents in MONOMIALS:
        if sum(abs(e) for e in exponents) > max_total_exponent:
            break
        log_monomial = sum(
            e * math.log(factors[metric])
            for e, metric in zip(exponents, units_scaling.SCALING_METRICS)
        )
        if abs(log_monomial - log_ratio) < RATIO_TOLERANCE:
            return exponents

    return None


def describe_exponents(exponents):
    return (
        "*".join(
            metric if e == 1 else f"{metric}^{e}"
            for e, metric in zip(exponents, units_scaling.SCALING_METRICS)
            if e != 0
        )
        or "1"
    )


def describe_ratio(ratio, factors):
    exponents = ratio_exponents(ratio, factors, max_total_exponent=6)

    return f"{ratio:.6g}" + (
        "" if exponents is None else f" [{describe_exponents(exponents)}]"
    )


# Changing the inputs: injected values and perturbations
###############################################################################


def rewrite_column_cells(file_path, columns, new_cell):
    """
    :param columns: the names of the columns to change
    :param new_cell: function of the cell value, returning the new value or
        None to leave the cell as it is
    :return: the names of the columns that had cells changed
    """
    header, rows = units_scaling.read_table(file_path, "\t")
    changed = set()
    for i, column in enumerate(header):
        if column not in columns:
            continue
        for row in rows:
            if i >= len(row):
                continue
            cell = new_cell(row[i])
            if cell is not None and cell != row[i]:
                row[i] = cell
                changed.add(column)
    if changed:
        with open(file_path, "w", newline="") as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")
            writer.writerow(header)
            writer.writerows(rows)

    return changed


def columns_with_units(registry, file_name):
    return {
        column
        for column, unit in registry.get((INPUT, file_name), {}).items()
        if units_scaling.parse_unit(unit)
    }


def inject_values(scenario_directory, registry, missing_too):
    """
    Give the zero (and, with missing_too, missing) cells of the input columns
    with units a nonzero value, and turn on the flags that allow constraint
    violations (so that the violation penalties are in the problem).
    """

    def is_flag(column):
        return column in ENABLED_FLAG_COLUMNS or all(
            part in column for part in ENABLED_FLAG_COLUMNS_CONTAIN
        )

    def new_zero_cell(cell):
        return None if cell in NON_NUMERIC_CELLS else new_cell(cell)

    def new_flag(cell):
        return "1" if cell == "0" else None

    def new_cell(cell):
        if cell in NON_NUMERIC_CELLS:
            return INJECTED_VALUE if cell == "." else None
        try:
            return INJECTED_VALUE if float(cell) == 0 else None
        except ValueError:
            return None

    for inputs_directory in find_inputs_directories(scenario_directory):
        for file_name in sorted(os.listdir(inputs_directory)):
            file_path = os.path.join(inputs_directory, file_name)
            columns = columns_with_units(registry, file_name)
            if columns:
                rewrite_column_cells(
                    file_path,
                    columns - NOT_INJECTED_COLUMNS.get(file_name, set()),
                    new_cell if missing_too else new_zero_cell,
                )
            flags = {c for c in registry.get((INPUT, file_name), {}) if is_flag(c)}
            if flags:
                rewrite_column_cells(file_path, flags - columns, new_flag)


def columns_with_values(scenario_directory, registry):
    """
    :return: set of the (file, column) of the input columns with units of
        the scenario that have at least one nonzero number
    """
    columns = set()
    for inputs_directory in find_inputs_directories(scenario_directory):
        for file_name in sorted(os.listdir(inputs_directory)):
            with_units = columns_with_units(registry, file_name)
            if not with_units:
                continue
            header, rows = units_scaling.read_table(
                os.path.join(inputs_directory, file_name), "\t"
            )
            for i, column in enumerate(header):
                if column in with_units and any(
                    i < len(row) and units_scaling.is_nonzero_number(row[i])
                    for row in rows
                ):
                    columns.add((file_name, column))

    return columns


def perturb_column(scenario_directory, file_name, column):
    def new_cell(cell):
        if not units_scaling.is_nonzero_number(cell):
            return None
        return repr(float(cell) * PERTURBATION_MULTIPLIER)

    for inputs_directory in find_inputs_directories(scenario_directory):
        file_path = os.path.join(inputs_directory, file_name)
        if os.path.exists(file_path):
            rewrite_column_cells(file_path, {column}, new_cell)


def silence():
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)


def extract_scenario(scenario_directory):
    """
    :return: dictionary of the extracted problem by problem cell; an error
        string instead of the problem if the problem could not be built
    """
    cells, multi_stage = get_problem_cells(scenario_directory)
    problems = {}
    for cell in cells:
        try:
            problems[cell] = extract_problem(scenario_directory, cell, multi_stage)
        except Exception as e:  # report and keep going
            problems[cell] = "{}: {}".format(type(e).__name__, e)

    return problems


# Structural mode
###############################################################################


def prepare_native_copy(scenario_location, scenario, work_directory, registry):
    """
    Copy the scenario and inject nonzero values; inject fewer if that stops
    a problem that builds from the scenario's own inputs from building.

    :return: the directory of the copy and its extracted problems
    """

    def not_built(problems):
        return {cell for cell, problem in problems.items() if isinstance(problem, str)}

    copies = {}
    for name, inject_zeros, inject_missing in [
        ("native", False, False),
        ("native_all", True, True),
        ("native_zeros", True, False),
    ]:
        location = os.path.join(work_directory, name)
        scenario_directory = copy_scenario(scenario_location, scenario, location)
        if inject_zeros:
            inject_values(scenario_directory, registry, missing_too=inject_missing)
        copies[name] = (scenario_directory, extract_scenario(scenario_directory))
        if name != "native" and not_built(copies[name][1]) == not_built(
            copies["native"][1]
        ):
            return copies[name]

    return copies["native"]


def structural_check_scenario(arguments):
    """
    :return: dictionary with the outcome for the scenario: the number of
        problems built, the errors and the list of failures, and the
        scenario's input columns with units and values
    """
    scenario_location, scenario, factors = arguments
    silence()
    registry = units_scaling.load_units_registry()
    outcome = {
        "scenario": scenario,
        "built": 0,
        "not_built": [],
        "nonlinear_rows": 0,
        "failures": [],
        "columns": set(),
        "size": 0,
    }
    with tempfile.TemporaryDirectory() as work_directory:
        native_directory, native = prepare_native_copy(
            scenario_location, scenario, work_directory, registry
        )
        outcome["columns"] = columns_with_values(native_directory, registry)
        outcome["size"] = sum(
            len(problem["rows"])
            for problem in native.values()
            if isinstance(problem, dict)
        )
        scaled_directory = os.path.join(work_directory, "scaled", scenario)
        shutil.copytree(native_directory, scaled_directory)
        try:
            for inputs_directory in find_inputs_directories(scaled_directory):
                units_scaling.rescale_inputs_directory(
                    inputs_directory, factors, registry=registry, check_verified=False
                )
        except units_scaling.UnitsScalingError as e:
            outcome["failures"].append(str(e))
            return outcome
        scaled = extract_scenario(scaled_directory)

    for cell, native_problem in native.items():
        cell_name = "/".join(c for c in cell if c) or "."
        if isinstance(native_problem, str):
            outcome["not_built"].append(f"{cell_name}: {native_problem}")
            continue
        if isinstance(scaled[cell], str):
            outcome["failures"].append(
                f"{cell_name}: the scaled problem does not build: {scaled[cell]}"
            )
            continue
        outcome["built"] += 1
        outcome["nonlinear_rows"] += len(native_problem["nonlinear_rows"])
        cell_failures = compare_problems(native_problem, scaled[cell], factors)
        outcome["failures"] += [f"{cell_name}: {f}" for f in cell_failures[:10]]
        if len(cell_failures) > 10:
            outcome["failures"].append(
                f"{cell_name}: ... and {len(cell_failures) - 10} more"
            )

    return outcome


def perturbation_check(arguments):
    """
    :return: list of the (file, column) that make it into the scenario's
        problems, of those given

    Perturb all the columns at once first: if that does not change the
    problems, none of the columns is in them; otherwise split the columns
    in two and repeat.
    """
    scenario_location, scenario, columns = arguments
    silence()
    registry = units_scaling.load_units_registry()
    entering = []
    with tempfile.TemporaryDirectory() as work_directory:
        native_directory, native = prepare_native_copy(
            scenario_location, scenario, work_directory, registry
        )

        def changes_problems(some_columns):
            perturbed_location = os.path.join(work_directory, "perturbed")
            perturbed_directory = os.path.join(perturbed_location, scenario)
            shutil.copytree(native_directory, perturbed_directory)
            for file_name, column in some_columns:
                perturb_column(perturbed_directory, file_name, column)
            perturbed = extract_scenario(perturbed_directory)
            shutil.rmtree(perturbed_location)
            # A problem that no longer builds (e.g., when the column is an
            # index) says nothing about the column's values being in it
            if any(isinstance(problem, str) for problem in perturbed.values()):
                return None
            return perturbed != native

        stack = [sorted(columns)]
        while stack:
            some_columns = stack.pop()
            if not some_columns:
                continue
            changed = changes_problems(some_columns)
            if len(some_columns) == 1:
                if changed:
                    entering.append(some_columns[0])
            elif changed is None or changed:
                half = len(some_columns) // 2
                stack += [some_columns[:half], some_columns[half:]]

    return entering


def run_in_pool(function, arguments, n_parallel, progress=None):
    results = []
    if n_parallel > 1 and len(arguments) > 1:
        with multiprocessing.get_context("spawn").Pool(n_parallel) as pool:
            for result in pool.imap_unordered(function, arguments):
                results.append(result)
                if progress is not None:
                    progress(result)
    else:
        for argument in arguments:
            results.append(function(argument))
            if progress is not None:
                progress(results[-1])

    return results


def find_verified_columns(scenario_location, outcomes, n_parallel):
    """
    :return: set of the (file, column) of the input columns with units that
        make it into the problem of a scenario whose structural check passed
    """
    passed = sorted(
        (o for o in outcomes if not o["failures"] and o["built"] > 0),
        key=lambda o: (o["size"], o["scenario"]),
    )
    verified = set()
    # Smallest scenarios first, a few at a time, each checking the columns
    # that no scenario before it has verified
    batch_size = max(1, n_parallel)
    for start in range(0, len(passed), batch_size):
        work = [
            (scenario_location, o["scenario"], sorted(o["columns"] - verified))
            for o in passed[start : start + batch_size]
            if o["columns"] - verified
        ]
        for entering in run_in_pool(perturbation_check, work, n_parallel):
            verified.update(entering)

    return verified


def check_registry_verified(kind, verified, update):
    """
    Compare the registry's verified column for the columns with units of the
    kind (INPUT or RESULT) with what the scan has verified; rewrite the
    registry file if asked to.

    :return: list of failures
    """
    with open(UNITS_REGISTRY_FILE, "r", newline="") as f:
        rows = list(csv.DictReader(f))
    out_of_date = []
    for row in rows:
        if row["kind"] != kind:
            continue
        if not units_scaling.parse_unit(row["unit"]):
            is_verified = ""
        else:
            is_verified = "1" if (row["file"], row["column"]) in verified else "0"
        if row["verified"] != is_verified:
            out_of_date.append(
                f"{row['file']}, {row['column']}: verified is "
                f"'{row['verified']}' in the registry, but the scan finds "
                f"'{is_verified}'"
            )
            row["verified"] = is_verified
    if update and out_of_date:
        with open(UNITS_REGISTRY_FILE, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        print(f"Updated verified for {len(out_of_date)} registry rows.")
        return []

    return out_of_date


def structural_scan(parsed):
    start = time.time()
    scenarios = list_scenarios(parsed.scenario_location, parsed.scenarios)
    factors = FACTOR_SETS[0]

    def progress(outcome):
        if not parsed.quiet:
            print(
                "{} ({:.0f}s){}".format(
                    outcome["scenario"],
                    time.time() - start,
                    " FAILED" if outcome["failures"] else "",
                ),
                flush=True,
            )

    outcomes = run_in_pool(
        structural_check_scenario,
        [(parsed.scenario_location, s, factors) for s in scenarios],
        parsed.n_parallel,
        progress,
    )
    outcomes.sort(key=lambda o: o["scenario"])

    failures = []
    for outcome in outcomes:
        failures += [f"{outcome['scenario']}: {f}" for f in outcome["failures"]]
    built = sum(o["built"] for o in outcomes)
    not_built = [f"{o['scenario']}: {n}" for o in outcomes for n in o["not_built"]]
    print(
        "Structural check of {} scenarios: {} problems built in native and "
        "scaled units ({} not built), {} nonlinear rows not checked, {} "
        "failure(s).".format(
            len(outcomes),
            built,
            len(not_built),
            sum(o["nonlinear_rows"] for o in outcomes),
            len(failures),
        )
    )
    for line in not_built:
        print("  NOT BUILT {}".format(line[:300]))
    if built == 0:
        failures.append("no problem was built")

    if (parsed.check_verified or parsed.update_registry) and not failures:
        verified = find_verified_columns(
            parsed.scenario_location, outcomes, parsed.n_parallel
        )
        registry = units_scaling.load_units_registry()
        with_units = {
            (file_name, column)
            for (kind, file_name), columns in registry.items()
            if kind == INPUT
            for column, unit in columns.items()
            if units_scaling.parse_unit(unit)
        }
        print(
            "{} of the {} input columns with units are verified: their "
            "values make it into a problem that passes the check.".format(
                len(verified), len(with_units)
            )
        )
        registry_failures = check_registry_verified(
            INPUT, verified | REVIEWED_COLUMNS, parsed.update_registry
        )
        if registry_failures:
            failures += registry_failures
            failures.append(
                "the verified column of the units registry is out of date for "
                "the input columns; run python -m tests.scan_units_scaling "
                "--update_registry"
            )

    return failures


# Solve mode
###############################################################################


def read_objectives(scenario_directory):
    objectives = {}
    for root, _, files in os.walk(scenario_directory):
        if (
            "objective_function_value.txt" in files
            and os.path.basename(root) == "results"
        ):
            with open(os.path.join(root, "objective_function_value.txt")) as f:
                text = f.read().strip()
            try:
                objectives[os.path.relpath(root, scenario_directory)] = float(text)
            except ValueError:
                objectives[os.path.relpath(root, scenario_directory)] = float("nan")

    return objectives


def compare_results_file(native_path, scaled_path, factors):
    """
    :return: dictionary of the description of the mismatch by column, for
        the columns whose values differ from the native ones by the same
        power of the scale factors; and the set of the columns that have a
        nonzero value that is the same as the native one
    """
    native_header, native_rows = units_scaling.read_table(native_path, ",")
    scaled_header, scaled_rows = units_scaling.read_table(scaled_path, ",")
    if native_header != scaled_header:
        return {"(header)": "the columns differ"}, set()
    if len(native_rows) != len(scaled_rows):
        # Degenerate solutions can have different rows in the summaries
        return {}, set()
    mismatches, matching_columns = {}, set()
    for i, column in enumerate(native_header):
        ratios = Counter()
        for native_row, scaled_row in zip(native_rows, scaled_rows):
            if i >= len(native_row) or i >= len(scaled_row):
                continue
            try:
                native_value, scaled_value = float(native_row[i]), float(scaled_row[i])
            except ValueError:
                continue
            if math.isclose(
                native_value, scaled_value, rel_tol=RESULTS_TOLERANCE, abs_tol=1e-6
            ):
                if units_scaling.is_nonzero_number(native_row[i]) and math.isclose(
                    native_value, scaled_value, rel_tol=RESULTS_TOLERANCE
                ):
                    matching_columns.add(column)
                continue
            exponents = (
                ratio_exponents(scaled_value / native_value, factors)
                if native_value != 0 and scaled_value != 0
                else None
            )
            ratios[exponents] += 1
        if not ratios:
            continue
        exponents, count = ratios.most_common(1)[0]
        if (
            exponents is not None
            and any(exponents)
            and count >= 2
            and count >= 0.5 * sum(ratios.values())
        ):
            mismatches[column] = (
                f"{count} of {sum(ratios.values())} differing values are the "
                f"native value x {describe_exponents(exponents)}"
            )

    return mismatches, matching_columns - set(mismatches)


def solve_check_scenario(arguments):
    """
    :return: dictionary with the outcome for the scenario
    """
    scenario_location, scenario = arguments
    native_directory = os.path.join(scenario_location, scenario)
    outcome = {
        "scenario": scenario,
        "failures": [],
        "skipped": None,
        "attempts": 0,
        "matching_columns": set(),
    }
    native_objectives = read_objectives(native_directory)
    if not native_objectives or any(math.isnan(v) for v in native_objectives.values()):
        outcome["skipped"] = "no native results"
        return outcome

    registry = units_scaling.load_units_registry()
    for factors in FACTOR_SETS:
        outcome["attempts"] += 1
        outcome["failures"] = []
        outcome["matching_columns"] = set()
        with tempfile.TemporaryDirectory() as work_directory:
            scaled_directory = copy_scenario(
                scenario_location, scenario, work_directory
            )
            try:
                for inputs_directory in find_inputs_directories(scaled_directory):
                    units_scaling.rescale_inputs_directory(
                        inputs_directory, factors, registry=registry
                    )
            except units_scaling.UnitsScalingError as e:
                outcome["skipped"] = f"cannot be rescaled: {e}"
                return outcome
            run = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "gridpath.run_scenario",
                    "--scenario",
                    scenario,
                    "--scenario_location",
                    work_directory,
                    "--quiet",
                    "--mute_solver_output",
                ],
                capture_output=True,
                text=True,
            )
            scaled_objectives = read_objectives(scaled_directory)
            solved = (
                run.returncode == 0
                and set(scaled_objectives) == set(native_objectives)
                and not any(math.isnan(v) for v in scaled_objectives.values())
            )
            if not solved:
                error = (run.stderr.strip().splitlines() or ["no objective"])[-1]
                outcome["failures"] = [
                    f"the scaled problem did not solve ({error[:300]})"
                ]
                if "UnitsScalingError" in error:
                    return outcome
                continue
            for results_directory, native_objective in native_objectives.items():
                if not math.isclose(
                    native_objective,
                    scaled_objectives[results_directory],
                    rel_tol=OBJECTIVE_TOLERANCE,
                    abs_tol=OBJECTIVE_ABSOLUTE_TOLERANCE,
                ):
                    outcome["failures"].append(
                        f"{results_directory}: objective function value "
                        f"{scaled_objectives[results_directory]}; native is "
                        f"{native_objective}"
                    )
                for file_name in sorted(
                    os.listdir(os.path.join(native_directory, results_directory))
                ):
                    scaled_path = os.path.join(
                        scaled_directory, results_directory, file_name
                    )
                    if not file_name.endswith(".csv") or not os.path.exists(
                        scaled_path
                    ):
                        continue
                    mismatches, matching_columns = compare_results_file(
                        os.path.join(native_directory, results_directory, file_name),
                        scaled_path,
                        factors,
                    )
                    outcome["matching_columns"].update(
                        (file_name, column) for column in matching_columns
                    )
                    for column, description in mismatches.items():
                        outcome["failures"].append(
                            f"{results_directory}/{file_name}, {column}: {description}"
                        )
        return outcome

    return outcome


def solve_scan(parsed):
    start = time.time()
    scenarios = list_scenarios(parsed.scenario_location, parsed.scenarios)

    def progress(outcome):
        if not parsed.quiet:
            print(
                "{} ({:.0f}s){}".format(
                    outcome["scenario"],
                    time.time() - start,
                    (
                        " SKIPPED"
                        if outcome["skipped"]
                        else " FAILED" if outcome["failures"] else ""
                    ),
                ),
                flush=True,
            )

    arguments = [(parsed.scenario_location, s) for s in scenarios]
    if parsed.n_parallel > 1 and len(arguments) > 1:
        # The work is done in subprocesses, so threads are enough here
        from multiprocessing.pool import ThreadPool

        outcomes = []
        with ThreadPool(parsed.n_parallel) as pool:
            for outcome in pool.imap_unordered(solve_check_scenario, arguments):
                outcomes.append(outcome)
                progress(outcome)
    else:
        outcomes = run_in_pool(solve_check_scenario, arguments, 1, progress)
    outcomes.sort(key=lambda o: o["scenario"])

    failures = []
    for outcome in outcomes:
        failures += [f"{outcome['scenario']}: {f}" for f in outcome["failures"]]
    skipped = [o for o in outcomes if o["skipped"]]
    solved = [o for o in outcomes if not o["skipped"] and not o["failures"]]
    print(
        "Solve check of {} scenarios: {} match the native results ({} needed "
        "another set of scale factors), {} skipped, {} failure(s).".format(
            len(outcomes),
            len(solved),
            sum(1 for o in solved if o["attempts"] > 1),
            len(skipped),
            len(failures),
        )
    )
    for outcome in skipped:
        print("  SKIPPED {}: {}".format(outcome["scenario"], outcome["skipped"][:300]))
    if not solved:
        failures.append("no scenario was solved in scaled units")

    # A results column with units is verified if it has a nonzero value, in
    # a scenario that passes, that comes out the same as the native one.
    # Which columns do depends on the solutions found, so the registry is
    # only updated, never checked.
    if parsed.update_registry and not failures:
        verified = set().union(*[o["matching_columns"] for o in solved])
        check_registry_verified(RESULT, verified, update=True)

    return failures


def main(args=None):
    if args is None:
        args = sys.argv[1:]
    parsed = parse_arguments(args)
    parsed.scenario_location = os.path.abspath(parsed.scenario_location)
    silence()

    failures = solve_scan(parsed) if parsed.solve else structural_scan(parsed)
    for failure in failures:
        print("  FAILED {}".format(failure))
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
