# Copyright 2026 Sylvan Energy Analytics LLC.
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
Shared helpers for the *gridpath_iterate* workflow: cloning scenarios with
column overrides, creating new subscenarios, and loading the pluggable data
link and convergence modules.
"""

from importlib import import_module
import os
import re

from db.utilities.scenario import (
    check_if_scenario_name_exists,
    create_scenario,
    delete_scenario,
)
from gridpath.iterate.input_csvs import get_csv_safe_name

# Columns of the scenarios table that describe a particular run rather than
# the scenario definition; these are never copied when cloning a scenario
SCENARIO_BOOKKEEPING_COLUMNS = [
    "scenario_id",
    "scenario_name",
    "scenario_description",
    "validation_status_id",
    "queue_order_id",
    "run_status_id",
    "run_process_id",
    "run_start_time",
    "run_end_time",
]

# The specified capacity type that takes as an input what the new-build
# capacity type decides
NEW_BUILD_TO_SPECIFIED_CAPACITY_TYPES = {
    "gen_new_lin": "gen_spec",
    "gen_new_bin": "gen_spec",
    "stor_new_lin": "stor_spec",
    "stor_new_bin": "stor_spec",
    "energy_new_lin": "energy_spec",
    "fuel_prod_new": "fuel_prod_spec",
}

# results_project_period columns that hold a project's capacity
PROJECT_CAPACITY_RESULTS_COLUMNS = [
    "capacity_mw",
    "energy_mwh",
    "hyb_gen_capacity_mw",
    "hyb_stor_capacity_mw",
    "stor_energy_capacity_mwh",
    "fuel_prod_capacity_fuelunitperhour",
    "fuel_rel_capacity_fuelunitperhour",
    "fuel_stor_capacity_fuelunit",
]

# Capacities up to this size are solver noise, not a build
UNBUILT_CAPACITY_TOLERANCE = 1e-6


def get_scenario_row(conn, scenario_name):
    """
    :param conn: the database connection object
    :param scenario_name: str
    :return: dictionary of {column_name: value} for the scenario's row in
        the scenarios table, or None if the scenario does not exist

    Get a scenario's full row from the scenarios table keyed by column name.
    """
    c = conn.cursor()
    c.execute("SELECT * FROM scenarios WHERE scenario_name = ?;", (scenario_name,))
    row = c.fetchone()
    if row is None:
        return None

    return {description[0]: row[i] for i, description in enumerate(c.description)}


def create_scenario_variant(
    conn,
    base_scenario_name,
    variant_scenario_name,
    variant_description,
    column_overrides,
    overwrite=False,
):
    """
    :param conn: the database connection object
    :param base_scenario_name: str; the scenario to clone
    :param variant_scenario_name: str; the name for the new scenario
    :param variant_description: str; the description for the new scenario
    :param column_overrides: dictionary of {scenarios_column: value} to
        change relative to the base scenario (e.g. a new
        project_specified_capacity_scenario_id)
    :param overwrite: boolean; if True, delete a pre-existing scenario with
        the variant name (including all of its results) before creating the
        variant; if False, raise an error on a name collision
    :return: the new scenario's scenario_id

    Clone a scenario under a new name, applying the requested column
    overrides. Run-status/bookkeeping columns are reset to their defaults.
    """
    base_row = get_scenario_row(conn=conn, scenario_name=base_scenario_name)
    if base_row is None:
        raise ValueError(
            "Base scenario '{}' not found in the database.".format(base_scenario_name)
        )

    unknown_columns = [c for c in column_overrides if c not in base_row]
    if unknown_columns:
        raise ValueError(
            "Column overrides {} for scenario variant '{}' are not columns "
            "of the scenarios table.".format(unknown_columns, variant_scenario_name)
        )

    existing_id = check_if_scenario_name_exists(
        conn=conn, scenario_name=variant_scenario_name
    )
    if existing_id is not None:
        if overwrite:
            delete_scenario(conn=conn, scenario_id=existing_id)
        else:
            raise ValueError(
                "A scenario named '{}' already exists. Use --overwrite to "
                "delete it (and its results) and re-create it.".format(
                    variant_scenario_name
                )
            )

    column_values = {
        column: value
        for column, value in base_row.items()
        if column not in SCENARIO_BOOKKEEPING_COLUMNS
    }
    column_values["scenario_name"] = variant_scenario_name
    column_values["scenario_description"] = variant_description
    column_values.update(column_overrides)

    create_scenario(io=conn, c=conn.cursor(), column_values_dict=column_values)
    conn.commit()

    return check_if_scenario_name_exists(conn=conn, scenario_name=variant_scenario_name)


def create_subscenario(conn, subscenario_table, name, description):
    """
    :param conn: the database connection object
    :param subscenario_table: str; the subscenarios_* table to insert into
    :param name: str; the new subscenario's name
    :param description: str; the new subscenario's description
    :return: the new subscenario's ID

    Insert a new row into a subscenarios_* table (all of which have an
    AUTOINCREMENT ID plus name and description columns) and return the
    auto-assigned ID.
    """
    c = conn.cursor()
    c.execute(
        "INSERT INTO {} (name, description) VALUES (?, ?);".format(subscenario_table),
        (name, description),
    )

    return c.lastrowid


def get_subscenario_tables(conn, column):
    """
    :param conn: the database connection object
    :param column: str; a subscenario ID column of the scenarios table
    :return: tuple of the subscenarios_* table and the list of the inputs_*
        tables that hold the subscenario's data

    The subscenarios_* table is the one the scenarios-table column
    references; the inputs_* tables are the ones that have the column.
    """
    c = conn.cursor()
    subscenario_table = next(
        row[2]
        for row in c.execute("PRAGMA foreign_key_list(scenarios);").fetchall()
        if row[3] == column
    )
    input_tables = [
        table
        for (table,) in c.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name;"
        ).fetchall()
        if table.startswith("inputs_")
        and column
        in [row[1] for row in c.execute("PRAGMA table_info({});".format(table))]
    ]

    return subscenario_table, input_tables


def replace_previous_subscenario(conn, column, new_subscenario_id):
    """
    :param conn: the database connection object
    :param column: str; the subscenario ID column
    :param new_subscenario_id: int; the subscenario a data link just created
    :return: the ID the subscenario has now: that of the earlier subscenario
        it replaced, or new_subscenario_id if there was none to replace

    Give a subscenario that a data link just created the ID of the one an
    earlier pass created under the same name, whose data are deleted.
    Scenarios that use that ID then use the new data. Does not commit.

    Raise an error if it is not clear what to replace: there are several
    subscenarios of that name, or the one there is has another description,
    i.e. was not created by the same pass (or was edited since).
    """
    c = conn.cursor()
    subscenario_table, input_tables = get_subscenario_tables(conn=conn, column=column)
    name, description = c.execute(
        "SELECT name, description FROM {} WHERE {} = ?;".format(
            subscenario_table, column
        ),
        (new_subscenario_id,),
    ).fetchone()
    # The earlier one's name may have been made file-name safe (see
    # gridpath.iterate.input_csvs)
    previous = c.execute(
        "SELECT {column}, name, description FROM {table} "
        "WHERE name IN (?, ?) AND {column} != ? ORDER BY {column};".format(
            column=column, table=subscenario_table
        ),
        (name, get_csv_safe_name(name), new_subscenario_id),
    ).fetchall()
    if not previous:
        return new_subscenario_id
    if len(previous) > 1:
        raise ValueError(
            "Cannot tell which subscenario to replace: there are {} with the "
            "name '{}' ({} {}). Delete the ones you do not need "
            "(gridpath_load_csvs --delete), and their CSV files, or use "
            "another --name.".format(
                len(previous), name, column, ", ".join(str(row[0]) for row in previous)
            )
        )
    previous_id, previous_name, previous_description = previous[0]
    if previous_description != description:
        raise ValueError(
            "Not replacing {} {} ('{}'): its description is not the one this "
            "pass gives, so it was created by something else or edited since. "
            "Description: '{}'; expected: '{}'. Use another --name, or restore "
            "the description.".format(
                column, previous_id, previous_name, previous_description, description
            )
        )

    # The earlier subscenario's row stays, since scenarios reference it, and
    # the new data move to its ID
    for table in input_tables:
        c.execute("DELETE FROM {} WHERE {} = ?;".format(table, column), (previous_id,))
        c.execute(
            "UPDATE {table} SET {column} = ? WHERE {column} = ?;".format(
                table=table, column=column
            ),
            (previous_id, new_subscenario_id),
        )
    c.execute(
        "DELETE FROM {} WHERE {} = ?;".format(subscenario_table, column),
        (new_subscenario_id,),
    )
    # The new ID was never used outside this transaction: hand it back, so
    # that repeated passes leave no gaps in the IDs
    c.execute(
        "UPDATE sqlite_sequence SET seq = ? WHERE name = ? AND seq = ?;",
        (new_subscenario_id - 1, subscenario_table, new_subscenario_id),
    )

    return previous_id


def get_variant_scenario_name(base_scenario_name, run_name, cycle):
    """
    :return: the name of the scenario a step runs in a cycle: its base
        scenario's name, the run name, and the cycle number
    """
    return "{}_{}_c{}".format(base_scenario_name, run_name, cycle)


def get_run_subscenario_name(run_name, cycle, source_scenario_name):
    """
    :return: the name data links give the subscenarios (and files) they
        create. In a gridpath_iterate run it identifies the run and cycle
        that created them (see delete_unused_run_subscenarios); in a
        one-off gridpath_pass_results call there is no cycle (None) and the
        name is the user's label and the source scenario, which
        gridpath_iterate --overwrite never deletes.
    """
    if cycle is None:
        return "{}_from_{}".format(run_name, source_scenario_name)

    return "{}_cycle{}_from_{}".format(run_name, cycle, source_scenario_name)


def get_run_subscenario_name_pattern(run_name):
    """
    :return: compiled regular expression that matches (from the start) the
        names get_run_subscenario_name gives in a gridpath_iterate run of
        this name, as given or as made file-name safe when the subscenario
        was also written to the input CSVs (see
        gridpath.iterate.input_csvs)
    """
    return re.compile(
        r"^({})_cycle\d+_from_".format(
            "|".join(
                sorted({re.escape(run_name), re.escape(get_csv_safe_name(run_name))})
            )
        )
    )


def get_run_description(run_name, cycle):
    """
    :return: how a data link's subscenario description names what created
        it: a gridpath_iterate run and cycle, or a one-off
        gridpath_pass_results call (cycle None)
    """
    if cycle is None:
        return "gridpath_pass_results '{}'".format(run_name)

    return "gridpath_iterate run '{}', cycle {}".format(run_name, cycle)


def delete_run_scenarios(conn, run_name, base_scenario_names):
    """
    :param conn: the database connection object
    :param run_name: str; the iterate run's name
    :param base_scenario_names: list of str; the base scenarios of the
        run's steps
    :return: list of the names of the deleted scenarios

    Delete the scenarios (with their results) that earlier runs of this
    iterate config created from the base scenarios, for every cycle: the
    ones named as get_variant_scenario_name names them.
    """
    deleted = []
    for base_scenario_name in base_scenario_names:
        pattern = re.compile(
            r"^{}_c\d+$".format(re.escape("{}_{}".format(base_scenario_name, run_name)))
        )
        for scenario_id, scenario_name in conn.execute(
            "SELECT scenario_id, scenario_name FROM scenarios;"
        ).fetchall():
            if pattern.match(scenario_name) and scenario_name not in deleted:
                delete_scenario(conn=conn, scenario_id=scenario_id)
                deleted.append(scenario_name)
    conn.commit()

    return deleted


def delete_unused_run_subscenarios(
    conn, run_name, subscenario_table, input_tables, scenarios_column
):
    """
    :param conn: the database connection object
    :param run_name: str; the iterate run's name
    :param subscenario_table: str; the subscenarios_* table
    :param input_tables: list of str; the inputs_* tables holding the
        subscenarios' data
    :param scenarios_column: str; the subscenario ID column, which has the
        same name in the scenarios table and in the tables above
    :return: list of the deleted subscenario IDs

    Delete the subscenarios that data links created in earlier runs of this
    iterate config -- those named as get_run_subscenario_name names them --
    and that NO scenario uses any more. Call after the run's scenarios have
    been deleted (delete_run_scenarios); a subscenario that some other
    scenario was pointed at in the meantime is left alone.
    """
    pattern = get_run_subscenario_name_pattern(run_name=run_name)
    c = conn.cursor()
    deleted = []
    for subscenario_id, name in c.execute(
        "SELECT {}, name FROM {};".format(scenarios_column, subscenario_table)
    ).fetchall():
        if name is None or not pattern.match(name):
            continue
        in_use = c.execute(
            "SELECT COUNT(*) FROM scenarios WHERE {} = ?;".format(scenarios_column),
            (subscenario_id,),
        ).fetchone()[0]
        if in_use:
            continue
        for table in list(input_tables) + [subscenario_table]:
            c.execute(
                "DELETE FROM {} WHERE {} = ?;".format(table, scenarios_column),
                (subscenario_id,),
            )
        deleted.append(subscenario_id)
    conn.commit()

    return deleted


def get_built_projects(conn, source_scenario_id, source_scenario_name):
    """
    :param conn: the database connection object
    :param source_scenario_id: int
    :param source_scenario_name: str; for the error message
    :return: set of the projects with capacity in at least one period of the
        source scenario's results

    The links' *exclude_unbuilt* parameter leaves out the new-build projects
    that are not in this set.
    """
    largest_capacities = conn.execute(
        "SELECT project, {} FROM results_project_period "
        "WHERE scenario_id = ? GROUP BY project;".format(
            ", ".join(
                "MAX(COALESCE({}, 0))".format(column)
                for column in PROJECT_CAPACITY_RESULTS_COLUMNS
            )
        ),
        (source_scenario_id,),
    ).fetchall()
    if not largest_capacities:
        raise ValueError(
            "No capacity results found in results_project_period for source "
            "scenario '{}' (scenario_id {}). Was the run imported into the "
            "database?".format(source_scenario_name, source_scenario_id)
        )

    return {
        row[0]
        for row in largest_capacities
        if max(row[1:]) > UNBUILT_CAPACITY_TOLERANCE
    }


def round_capacities(values, params):
    """
    :param values: dictionary of {column: capacity or None}
    :param params: a data link's params dictionary
    :return: the dictionary with the capacities rounded to the optional
        *capacity_decimals* parameter (as they are if not specified)
    """
    decimals = params.get("capacity_decimals")
    if decimals is None:
        return values
    if isinstance(decimals, bool) or not isinstance(decimals, int) or decimals < 0:
        raise ValueError(
            "capacity_decimals must be a non-negative integer; got {}.".format(decimals)
        )

    return {
        column: None if value is None else round(value, decimals)
        for column, value in values.items()
    }


def get_period_map(params):
    """
    :param params: a data link's params dictionary
    :return: dictionary of {source_period: [target_period, ...]} from the
        optional *period_map* parameter (empty if not specified)

    JSON object keys are strings and periods are integers, so the keys are
    converted here. A source period may map to one target period or to a
    list of them (e.g. {"2030": [2030, 2031]} to use one investment
    period's capacities in two operational study years).
    """
    period_map = {}
    for source_period, target_periods in params.get("period_map", {}).items():
        if not isinstance(target_periods, list):
            target_periods = [target_periods]
        period_map[int(source_period)] = [int(period) for period in target_periods]

    return period_map


def overlay_period_results(
    base_rows, result_rows, period_map, carried_over_columns, entity_description
):
    """
    :param base_rows: dictionary of {(entity, period): {column: value}};
        the rows of the base specified-capacity subscenario, which may
        include period 0 rows ("all periods")
    :param result_rows: dictionary of {(entity, source_period): {column:
        value}}; the source scenario's capacity results
    :param period_map: dictionary of {source_period: [target_period, ...]};
        source periods not in the map are used as they are, unless the
        map directs another source period to that period
    :param carried_over_columns: list of input columns that cannot be
        derived from the results (e.g. a fixed cost rate); an overlaid
        row takes these from the base row it replaces
    :param entity_description: str; what an entity is (e.g. "project"),
        for error messages
    :return: dictionary of {(entity, period): {column: value}}; the rows
        for the new subscenario

    Lay the source scenario's by-period capacity results over the rows of
    a base specified-capacity subscenario.

    Entities without results keep their base rows untouched, period 0 rows
    included. For an entity with results, each result row replaces the
    base row of the same (target) period; its other explicit base rows are
    kept. A period 0 base row of an entity with results is DROPPED, since
    GridPath does not allow a series to mix period 0 and explicit rows:
    the entity is then defined by the results' periods only. Values for
    the *carried_over_columns* come from the replaced base row -- the
    explicit one for the period if there is one, otherwise the entity's
    period 0 row.
    """
    # Relabel the results with their target periods. A target period that
    # the period_map names takes its results from the mapped source period
    # only -- not also from the unmapped source period of the same number
    # (e.g. with {"2030": 2020}, the source's own 2020 results are not
    # passed)
    mapped_target_periods = {
        target_period
        for target_periods in period_map.values()
        for target_period in target_periods
    }
    mapped_results = {}
    result_sources = {}
    for (entity, source_period), values in result_rows.items():
        if source_period in period_map:
            target_periods = period_map[source_period]
        elif source_period in mapped_target_periods:
            continue
        else:
            target_periods = [source_period]
        for target_period in target_periods:
            key = (entity, target_period)
            if key in mapped_results:
                raise ValueError(
                    "The period_map sends the results of both source "
                    "period {} and source period {} to target period {} "
                    "({} '{}'). Each target period can take its capacities "
                    "from one source period only.".format(
                        result_sources[key],
                        source_period,
                        target_period,
                        entity_description,
                        entity,
                    )
                )
            mapped_results[key] = values
            result_sources[key] = source_period

    entities_with_results = {entity for (entity, period) in mapped_results}

    new_rows = {
        (entity, period): dict(values)
        for (entity, period), values in base_rows.items()
        if not (period == 0 and entity in entities_with_results)
    }
    for (entity, period), values in mapped_results.items():
        replaced_row = base_rows.get((entity, period), base_rows.get((entity, 0), {}))
        new_row = dict(values)
        for column in carried_over_columns:
            new_row[column] = replaced_row.get(column)
        new_rows[(entity, period)] = new_row

    return new_rows


def get_database_directory(conn):
    """
    :param conn: the database connection object
    :return: the directory of the connection's database file (the current
        working directory for in-memory databases)

    Used by data links that write files (e.g. a temporal-structure
    overwrite CSV) to place them next to the database by default.
    """
    for _, name, filename in conn.execute("PRAGMA database_list;"):
        if name == "main":
            if filename:
                return os.path.dirname(os.path.abspath(filename))
            break

    return os.getcwd()


def load_plugin_modules(plugin_types, package, required_function):
    """
    :param plugin_types: iterable of str; the module names to load
    :param package: str; the package to load them from (e.g.
        'gridpath.iterate.data_links')
    :param required_function: str; the function each module must implement
        (e.g. 'apply' for data links, 'check' for convergence criteria)
    :return: dictionary of {plugin_type: imported module}

    Load pluggable modules by name from a package and check that they
    implement the required interface. This is the same subtype-module
    dispatch pattern used for operational types, compliance types, etc.
    """
    modules = {}
    for plugin_type in plugin_types:
        try:
            modules[plugin_type] = import_module(
                ".{}".format(plugin_type), package=package
            )
        except ImportError as e:
            raise ValueError(
                "Unknown module '{}' in package '{}': {}".format(
                    plugin_type, package, e
                )
            )
        if not hasattr(modules[plugin_type], required_function):
            raise ValueError(
                "Module '{}.{}' does not implement the required '{}()' "
                "function.".format(package, plugin_type, required_function)
            )

    return modules
