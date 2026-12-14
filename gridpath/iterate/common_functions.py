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

from db.utilities.scenario import (
    check_if_scenario_name_exists,
    create_scenario,
    delete_scenario,
)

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
