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
Run a sequence of GridPath scenarios end-to-end in a loop, feeding selected
results from each run into the inputs of the next run, until a convergence
condition is met or a maximum number of cycles is reached. Each run uses the
full *gridpath_run_e2e* functionality (get inputs, solve, import results,
process results).

Configurations are stored in the database (the iterate_configs,
iterate_config_steps, iterate_config_data_links, and
iterate_config_convergence_criteria tables; see
:mod:`gridpath.iterate.iterate_configs`). A JSON file is the authoring
format: load it into the database once, then run the config by name.

Use the *gridpath_iterate* command when GridPath is installed:

>>> gridpath_iterate --database PATH/TO/DB --load_config PATH/TO/CONFIG.json
>>> gridpath_iterate --database PATH/TO/DB --config_name my_loop

(Passing both --load_config and --config_name loads and then runs in one
call. --list_configs shows the configs in the database; --delete_config
removes one. Configs in databases created before these tables existed work
too -- the tables are created on first use.)

What gets passed between the runs and when the iteration stops are both
modular: data links and convergence criteria are chosen by name in the
configuration. To see the menu of available types, run:

>>> gridpath_iterate --list_options

The JSON authoring format, e.g.::

    {
      "run_name": "capex_to_production_cost",
      "max_cycles": 1,
      "e2e_arguments": ["--scenario_location", "../scenarios",
                        "--solver", "highs"],
      "steps": [
        {
          "name": "capacity_expansion",
          "base_scenario": "capex_base",
          "e2e_arguments": [],
          "data_links": [
            {
              "type": "project_specified_capacity",
              "to_step": ["production_cost_2030", "production_cost_2035"],
              "params": {"capacity_types": ["gen_new_lin", "stor_new_lin"]}
            }
          ]
        },
        {
          "name": "production_cost_2030",
          "base_scenario": "production_cost_2030_base",
          "data_links": []
        },
        {
          "name": "production_cost_2035",
          "base_scenario": "production_cost_2035_base",
          "data_links": []
        }
      ],
      "convergence": {
        "require_all": true,
        "criteria": [
          {
            "type": "unserved_energy",
            "step": "production_cost_2035",
            "params": {"unserved_energy_threshold_mwh": 0.01}
          }
        ]
      }
    }

(Here the production cost base scenarios are set up with the
capacity-expansion scenario's candidate projects as fixed-capacity projects;
see :mod:`gridpath.iterate.data_links.project_specified_capacity`.)

Configuration keys:

* *run_name*: the config's (unique) name in the database; also used in the
  names of the scenarios and subscenarios the run creates
* *description*: optional description stored with the config
* *max_cycles*: the maximum number of full cycles through the steps
  (default 1, i.e. a single pass that hands results from each step to the
  next); with more cycles, the iteration stops earlier if the convergence
  criteria are met. The *--max_cycles* command-line argument overrides this per run
  without modifying the stored config -- e.g. force a single cycle with
  --max_cycles 1, or extend a run that hit the config's limit without
  converging.
* *e2e_arguments*: extra command-line arguments passed to every
  *gridpath_run_e2e* call (the --database and --scenario arguments are added
  automatically); a step's own *e2e_arguments* are appended to these
* *steps*: the scenarios to run, in order, within each cycle. Each step has
  a unique *name*, a *base_scenario* (an existing scenario in the database
  that serves as the template — it is never run or modified itself), and a
  list of *data_links*. Each data link has a *type* (the name of a module in
  :mod:`gridpath.iterate.data_links`), a *to_step* (the name of the step
  whose next run receives the data, or a list of step names to feed several
  steps, e.g. the production cost runs of several study years), and
  optional link-specific *params*.
* *convergence*: optional; a list of *criteria*, each with a *type* (the
  name of a module in :mod:`gridpath.iterate.convergence`), the *step*
  whose successive results to compare, and optional criterion-specific
  *params*. If *require_all* is true (the default), all criteria must be
  met to stop; otherwise any single criterion suffices. With no criteria,
  the iteration simply runs *max_cycles* cycles.

In each cycle, each step's base scenario is cloned to a new scenario named
<base_scenario>_<run_name>_c<cycle> with the latest data-link overrides
applied, and that clone is run end-to-end. Data links are applied right
after each run, so links to later steps take effect within the same cycle
and links to earlier steps take effect in the next cycle. Overrides persist
across cycles: a link that produces no update in some cycle leaves its
column at the last value rather than reverting it to the base scenario's. Besides scenario-column overrides,
data links can contribute extra gridpath_run_e2e arguments for the target's
next run (e.g. a temporal-structure CSV overwrite restricting the run to
the source's unserved-energy conditions) or request that the target's next
run be skipped entirely -- see :mod:`gridpath.iterate.data_links` for the
reserved-key contract. Convergence is evaluated at the end of
each cycle; run-to-run criteria need a step to have run twice, while
single-run threshold criteria (e.g. unserved energy below a limit) can
stop the iteration after the first cycle.

A summary of the run's steps is written to <run_name>_iteration_log.csv next
to the database file, replacing the log of an earlier run of the config.

Re-running a config: the scenarios of an earlier run are still in the
database, so the run stops unless --overwrite is given. With --overwrite,
the earlier runs' scenarios (every cycle's, with their results) and the
subscenarios their data links created are deleted first; a link-created
subscenario that some other scenario uses is kept.

To keep a study's input CSVs in sync with its database, give the CSV
directory the database is loaded from with --csv_location. Every subscenario
a data link creates is then also written as a CSV file where
gridpath_load_csvs would load it from, under the same ID, and every scenario
the run creates is added as a column to the scenarios CSV (--scenarios_csv;
default: scenarios.csv in the CSV directory). With --overwrite, the files
and columns of what is deleted from the database are removed as well. See
:mod:`gridpath.iterate.input_csvs`.

The iteration stops with an error when a step's end-to-end run fails, and
also when the run finishes but none of its subproblems solved (there are
then no results to pass on). A run in which only some subproblems solved
does not stop it.
"""

from argparse import ArgumentParser
import csv
import datetime
import json
import os
import sys

from db.common_functions import connect_to_database
from gridpath import run_end_to_end
from gridpath.common_functions import get_version_parser
from gridpath.iterate.common_functions import (
    create_scenario_variant,
    delete_run_scenarios,
    get_run_subscenario_name_pattern,
    get_scenario_row,
    get_variant_scenario_name,
    load_plugin_modules,
)
from gridpath.iterate.data_links import E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY
from gridpath.iterate.input_csvs import (
    add_scenario_to_scenarios_csv,
    check_scenarios_csv,
    get_scenarios_csv_path,
    read_csv_structure,
    read_scenarios_csv,
    remove_deleted_subscenario_csvs,
    remove_scenarios_from_scenarios_csv,
    write_subscenario_csv,
)
from gridpath.iterate.iterate_configs import (
    create_iterate_config_tables_if_not_exist,
    delete_config_from_db,
    list_configs_in_db,
    load_config_into_db,
    read_config_from_db,
)

DATA_LINKS_PACKAGE = "gridpath.iterate.data_links"
CONVERGENCE_PACKAGE = "gridpath.iterate.convergence"


def positive_int(value):
    """
    Argparse type for arguments that must be positive integers (e.g. the
    number of cycles).
    """
    from argparse import ArgumentTypeError

    try:
        int_value = int(value)
    except ValueError:
        raise ArgumentTypeError("'{}' is not an integer".format(value))
    if int_value < 1:
        raise ArgumentTypeError("'{}' is not a positive integer".format(value))

    return int_value


def parse_arguments(args):
    """
    :param args: the script arguments specified by the user
    :return: the parsed known argument values (<class 'argparse.Namespace'>
    Python object)

    Parse the known arguments.
    """
    parser = ArgumentParser(add_help=True, parents=[get_version_parser()])

    parser.add_argument(
        "--database",
        default="../db/io.db",
        help="The database file path relative to the current working "
        "directory. Defaults to ../db/io.db",
    )
    parser.add_argument(
        "--config_name",
        help="Name of the iterate config (in the database) to run. Load "
        "configs into the database with --load_config; list them with "
        "--list_configs.",
    )
    parser.add_argument(
        "--load_config",
        help="Path to a JSON configuration file to load into the database "
        "(see the gridpath.iterate.run_iterations module documentation for "
        "the format). Loads and exits unless --config_name is also given, "
        "in which case that config is run after loading.",
    )
    parser.add_argument(
        "--list_configs",
        default=False,
        action="store_true",
        help="List the iterate configs in the database and exit.",
    )
    parser.add_argument(
        "--delete_config",
        help="Name of an iterate config to delete from the database (runs "
        "and their scenarios/results are not touched); the script then "
        "exits.",
    )
    parser.add_argument(
        "--max_cycles",
        type=positive_int,
        help="Number of cycles (loops through the steps) to run, overriding "
        "the config's max_cycles for this run only (the stored config is "
        "not modified). The iteration still stops earlier if the "
        "convergence criteria are met.",
    )
    parser.add_argument(
        "--list_options",
        default=False,
        action="store_true",
        help="List the available data link and convergence criterion types "
        "(the values usable as 'type' in the configuration) and exit.",
    )
    parser.add_argument(
        "--csv_location",
        help="The CSV directory the database is loaded from (the one with "
        "csv_structure.csv). If specified, the subscenarios the data links "
        "create are also written as input CSVs there and the scenarios the "
        "run creates are added to the scenarios CSV, keeping the CSVs in "
        "sync with the database.",
    )
    parser.add_argument(
        "--scenarios_csv",
        help="The scenarios CSV to add the run's scenarios to. Defaults to "
        "scenarios.csv in --csv_location.",
    )
    parser.add_argument(
        "--overwrite",
        default=False,
        action="store_true",
        help="Delete what earlier runs of this config left in the database "
        "before running: the scenarios they created (for every cycle, "
        "including their results) and the subscenarios their data links "
        "created, where no other scenario uses those. Without this flag, "
        "the run stops if one of its scenarios already exists. With "
        "--csv_location, also remove the deleted scenarios and subscenarios "
        "from the CSVs. With "
        "--load_config, also replace an existing config with the same name.",
    )
    parser.add_argument(
        "--quiet", default=False, action="store_true", help="Don't print run output."
    )

    # Strict parsing: gridpath_iterate does not forward its own arguments
    # anywhere (gridpath_run_e2e arguments go in the config), so an unknown
    # argument is a typo -- fail rather than silently ignore it (e.g. a
    # misspelled --max_cycles would otherwise run the config's full count)
    parsed_arguments = parser.parse_args(args=args)

    return parsed_arguments


def list_options():
    """
    Print the menu of available plugin types: the data link and convergence
    criterion modules that can be referenced as 'type' in the configuration
    file, each with the first paragraph of its module docstring.
    """
    import pkgutil
    from importlib import import_module

    for title, package_name in [
        ("Available data link types (steps > data_links > type)", DATA_LINKS_PACKAGE),
        (
            "Available convergence criterion types (convergence > criteria > type)",
            CONVERGENCE_PACKAGE,
        ),
    ]:
        package = import_module(package_name)
        print("{}:".format(title))
        for module_info in pkgutil.iter_modules(package.__path__):
            module = import_module("{}.{}".format(package_name, module_info.name))
            print("\n  * {}".format(module_info.name))
            first_paragraph = (module.__doc__ or "").strip().split("\n\n")[0]
            for line in first_paragraph.splitlines():
                print("      {}".format(line.strip()))
        print()


def load_config(config_path):
    """
    :param config_path: path to the JSON configuration file
    :return: the configuration dictionary

    Load a configuration from its JSON authoring file and apply defaults
    (used when loading a config into the database; at run time the config
    is read back from the database in this same shape).
    """
    with open(config_path, "r") as f:
        config = json.load(f)

    if not config.get("run_name"):
        raise ValueError(
            "The configuration file must specify a 'run_name' -- it is the "
            "config's unique name in the database."
        )
    config.setdefault("max_cycles", 1)
    config.setdefault("e2e_arguments", [])
    config.setdefault("convergence", {})
    config["convergence"].setdefault("criteria", [])
    config["convergence"].setdefault("require_all", True)

    return config


def validate_config(conn, config, data_link_modules, convergence_modules):
    """
    :param conn: the database connection object
    :param config: the configuration dictionary
    :param data_link_modules: {type: module} of loaded data link modules
    :param convergence_modules: {type: module} of loaded convergence modules

    Fail fast on configuration problems before any (potentially very long)
    scenario runs are started. Plugin modules were already loaded (and their
    interfaces checked) by this point, so here we check the loop structure
    and that the base scenarios exist.
    """
    steps = config.get("steps", [])
    if not steps:
        raise ValueError("The configuration must specify at least one step.")

    step_names = [step["name"] for step in steps]
    if len(step_names) != len(set(step_names)):
        raise ValueError("Step names must be unique; got {}.".format(step_names))

    for step in steps:
        if get_scenario_row(conn=conn, scenario_name=step["base_scenario"]) is None:
            raise ValueError(
                "Base scenario '{}' for step '{}' not found in the "
                "database.".format(step["base_scenario"], step["name"])
            )
        for data_link in step.get("data_links", []):
            if data_link["to_step"] not in step_names:
                raise ValueError(
                    "Data link '{}' of step '{}' targets unknown step "
                    "'{}'.".format(
                        data_link["type"], step["name"], data_link["to_step"]
                    )
                )

    for criterion in config["convergence"]["criteria"]:
        if criterion["step"] not in step_names:
            raise ValueError(
                "Convergence criterion '{}' references unknown step "
                "'{}'.".format(criterion["type"], criterion["step"])
            )


def route_data_link_return(
    returned,
    data_link_type,
    to_step,
    pending_overrides,
    pending_e2e_arguments,
    pending_skip,
):
    """
    :param returned: the dictionary a data link's apply() returned

    Route a data link's return value into the pending-state structures:
    reserved keys (see gridpath.iterate.data_links) update the target
    step's extra e2e arguments (per link type) or set its one-shot skip
    flag; everything else is scenarios-table column overrides.
    """
    returned = dict(returned)
    if returned.pop(SKIP_NEXT_RUN_KEY, False):
        pending_skip[to_step] = True
    link_e2e_arguments = returned.pop(E2E_ARGUMENTS_KEY, None)
    if link_e2e_arguments is not None:
        pending_e2e_arguments[to_step][data_link_type] = link_e2e_arguments
    pending_overrides[to_step].update(returned)


def apply_data_link(
    conn,
    module,
    data_link,
    reusable_results,
    source_scenario_id,
    source_scenario_name,
    target_base_scenario_name,
    target_current_overrides,
    run_name,
    cycle,
    quiet,
):
    """
    :param module: the data link's module
    :param data_link: the data link's configuration dictionary
    :param reusable_results: dictionary of the results of the reusable
        links applied so far after this run of the source step, by (link
        type, params, reuse key); updated here
    :return: the dictionary the link's apply() returned, or the one it
        returned earlier for a target with the same reuse key

    Apply a data link to one target step. If the link module defines
    get_reuse_key() (see gridpath.iterate.data_links) and the link was
    already applied after this source run with equal params and an equal
    reuse key, the earlier result is reused rather than calling apply()
    again -- so, e.g., a capacity-expansion run feeding many production
    cost steps creates one capacity subscenario, not a copy per step.
    Results containing a reserved key are never reused.
    """
    params = data_link.get("params", {})
    apply_arguments = dict(
        conn=conn,
        target_base_scenario_name=target_base_scenario_name,
        target_current_overrides=target_current_overrides,
        params=params,
    )

    cache_key = None
    if hasattr(module, "get_reuse_key"):
        cache_key = (
            data_link["type"],
            json.dumps(params, sort_keys=True),
            module.get_reuse_key(**apply_arguments),
        )
        if cache_key in reusable_results:
            if not quiet:
                print(
                    "......same result as for an earlier target step; "
                    "reusing {}".format(reusable_results[cache_key])
                )
            return dict(reusable_results[cache_key])

    returned = module.apply(
        source_scenario_id=source_scenario_id,
        source_scenario_name=source_scenario_name,
        run_name=run_name,
        cycle=cycle,
        quiet=quiet,
        **apply_arguments,
    )

    if cache_key is not None and not any(
        key in returned for key in (E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY)
    ):
        reusable_results[cache_key] = dict(returned)

    return returned


def write_new_subscenario_csvs(
    conn, csv_location, csv_structure, overrides, subscenarios_in_csvs, quiet
):
    """
    :param conn: the database connection, with the data link's changes not
        yet committed
    :param csv_location: str; the CSV directory
    :param csv_structure: the rows of its csv_structure.csv
    :param overrides: the dictionary the data link returned
    :param subscenarios_in_csvs: set of the (column, subscenario ID) written
        in this run so far; updated here

    Write the subscenarios a data link just created to the CSV directory
    (see gridpath.iterate.input_csvs). If a file cannot be written, the
    files written here are removed and the link's database changes rolled
    back before the error is raised, so that the two stay in sync.
    """
    written = []
    try:
        for column, subscenario_id in overrides.items():
            if (
                column in (E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY)
                or (column, subscenario_id) in subscenarios_in_csvs
            ):
                continue
            paths = write_subscenario_csv(
                conn=conn,
                csv_location=csv_location,
                csv_structure=csv_structure,
                column=column,
                subscenario_id=subscenario_id,
                written=written,
            )
            subscenarios_in_csvs.add((column, subscenario_id))
            if not quiet:
                print("......wrote {}".format(paths[0]))
    except Exception:
        conn.rollback()
        for path in written:
            os.remove(path)
        raise


def run_step_e2e(db_path, scenario_name, config, step, data_link_arguments, quiet):
    """
    :param db_path: the database file path
    :param scenario_name: the (cloned) scenario to run
    :param config: the configuration dictionary
    :param step: the step's configuration dictionary
    :param data_link_arguments: extra command-line arguments contributed by
        data links (e.g. a temporal-structure CSV overwrite)
    :param quiet: boolean

    Run one scenario through the full end-to-end workflow via
    run_end_to_end.main(). run_end_to_end exits via sys.exit(1) when an E2E
    step fails, so convert that into an exception that stops the iteration
    with context. A run in which no subproblem solved finishes without an
    error but leaves no results, so stop the iteration then too: there is
    nothing to check for convergence or to pass on.
    """
    e2e_args = (
        ["--database", db_path, "--scenario", scenario_name]
        + config["e2e_arguments"]
        + step.get("e2e_arguments", [])
        + data_link_arguments
    )
    if quiet:
        e2e_args += ["--quiet"]

    try:
        run_end_to_end.main(args=e2e_args)
    except SystemExit as e:
        if e.code:
            raise RuntimeError(
                "End-to-end run failed for scenario '{}' (step '{}'). See "
                "the run output/logs for details.".format(scenario_name, step["name"])
            ) from e
        raise

    conn = connect_to_database(db_path=db_path)
    try:
        termination_conditions = conn.execute(
            """
            SELECT solver_termination_condition,
                objective_function_value IS NOT NULL
            FROM results_scenario
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?;
            """,
            (scenario_name,),
        ).fetchall()
    finally:
        conn.close()
    if termination_conditions and not any(
        solved for (_condition, solved) in termination_conditions
    ):
        raise RuntimeError(
            "Scenario '{}' (step '{}') did not solve: no subproblem has "
            "results (solver termination condition(s): {}). Stopping the "
            "iteration.".format(
                scenario_name,
                step["name"],
                ", ".join(
                    sorted(
                        set(
                            str(condition) for (condition, _s) in termination_conditions
                        )
                    )
                ),
            )
        )


def check_convergence(db_path, config, convergence_modules, scenario_history, quiet):
    """
    :param db_path: the database file path
    :param config: the configuration dictionary
    :param convergence_modules: {type: module} of loaded convergence modules
    :param scenario_history: {step_name: [{"cycle", "scenario_id",
        "scenario_name"}, ...]} of the runs so far
    :param quiet: boolean
    :return: boolean; whether the iteration has converged

    Evaluate all convergence criteria. Run-to-run criteria (the default)
    compare each step's two most recent runs and so cannot be met before
    the step has run twice; criteria that declare REQUIRES_PREVIOUS_RUN =
    False (e.g. an unserved-energy threshold) evaluate the most recent run
    only and can be met from the first cycle. With no criteria configured,
    never report convergence (the iteration then runs for max_cycles).
    """
    criteria = config["convergence"]["criteria"]
    if not criteria:
        return False

    conn = connect_to_database(db_path=db_path)
    criteria_met = []
    for criterion in criteria:
        module = convergence_modules[criterion["type"]]
        requires_previous_run = getattr(module, "REQUIRES_PREVIOUS_RUN", True)
        history = scenario_history[criterion["step"]]
        if len(history) < (2 if requires_previous_run else 1):
            criteria_met.append(False)
            continue

        converged, message = module.check(
            conn=conn,
            current_scenario_id=history[-1]["scenario_id"],
            previous_scenario_id=(
                history[-2]["scenario_id"] if requires_previous_run else None
            ),
            params=criterion.get("params", {}),
        )
        if not quiet:
            print(
                "...convergence criterion '{}' on step '{}': {} ({})".format(
                    criterion["type"],
                    criterion["step"],
                    "met" if converged else "not met",
                    message,
                )
            )
        criteria_met.append(converged)
    conn.close()

    if config["convergence"]["require_all"]:
        return all(criteria_met)
    else:
        return any(criteria_met)


def clean_up_previous_runs(
    db_path,
    config,
    data_link_modules,
    quiet,
    csv_location=None,
    csv_structure=None,
    scenarios_csv=None,
):
    """
    :param db_path: the database file path
    :param config: the configuration dictionary
    :param data_link_modules: {type: module} of loaded data link modules
    :param quiet: boolean
    :param csv_location: str or None; the CSV directory kept in sync
    :param csv_structure: the rows of its csv_structure.csv
    :param scenarios_csv: str or None; its scenarios CSV

    Delete what earlier runs of this config left in the database (called
    under --overwrite, before the first cycle): the scenarios cloned from
    the steps' base scenarios, for every cycle and with their results, and
    then the subscenarios the config's data links created for them, where
    no other scenario uses them. The base scenarios and the stored config
    are not touched. With a CSV directory, the deleted scenarios' columns
    in the scenarios CSV and the deleted subscenarios' CSV files are
    removed too.
    """
    conn = connect_to_database(db_path=db_path)
    deleted_scenarios = delete_run_scenarios(
        conn=conn,
        run_name=config["run_name"],
        base_scenario_names=[step["base_scenario"] for step in config["steps"]],
    )
    deleted_subscenarios = {}
    for data_link_type, module in sorted(data_link_modules.items()):
        if hasattr(module, "delete_run_subscenarios"):
            deleted_ids = module.delete_run_subscenarios(
                conn=conn, run_name=config["run_name"]
            )
            if deleted_ids:
                deleted_subscenarios[data_link_type] = deleted_ids

    removed_csvs = []
    if csv_location is not None:
        remove_scenarios_from_scenarios_csv(
            scenarios_csv=scenarios_csv, scenario_names=deleted_scenarios
        )
        removed_csvs = remove_deleted_subscenario_csvs(
            conn=conn,
            csv_location=csv_location,
            csv_structure=csv_structure,
            name_pattern=get_run_subscenario_name_pattern(run_name=config["run_name"]),
        )
    conn.close()

    if not quiet and (deleted_scenarios or deleted_subscenarios):
        print(
            "Deleted from earlier runs of '{}' (--overwrite): scenarios {}; "
            "subscenarios created by data links {}".format(
                config["run_name"], deleted_scenarios, deleted_subscenarios
            )
        )
    if not quiet and removed_csvs:
        print("Removed their input CSVs: {}".format(removed_csvs))


def append_to_iteration_log(log_path, row, new_log=False):
    """
    :param log_path: the iteration log CSV path
    :param row: dictionary with the run's summary info
    :param new_log: boolean; if True, start the file anew (the first row of
        a run), replacing the log of an earlier run of the config

    Append a row to the iteration log CSV, writing the header first if the
    file is new.
    """
    write_header = new_log or not os.path.exists(log_path)
    with open(log_path, "w" if new_log else "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(row.keys()))
        if write_header:
            writer.writeheader()
        writer.writerow(row)


def main(args=None):
    """
    The *gridpath_iterate* entry point: orchestrate the iteration loop.
    """
    if args is None:
        args = sys.argv[1:]

    parsed_args = parse_arguments(args=args)

    if parsed_args.list_options:
        list_options()
        return

    db_path = parsed_args.database
    quiet = parsed_args.quiet

    # Make sure the config tables exist (databases created before the
    # tables were added to the schema get them here), then handle the
    # config-management operations
    conn = connect_to_database(db_path=db_path)
    create_iterate_config_tables_if_not_exist(conn=conn)

    if parsed_args.list_configs:
        list_configs_in_db(conn=conn)
        conn.close()
        return

    if parsed_args.delete_config:
        delete_config_from_db(conn=conn, config_name=parsed_args.delete_config)
        conn.close()
        if not quiet:
            print("Deleted iterate config '{}'.".format(parsed_args.delete_config))
        return

    if parsed_args.load_config:
        try:
            loaded_name = load_config_into_db(
                conn=conn,
                config=load_config(config_path=parsed_args.load_config),
                overwrite=parsed_args.overwrite,
            )
        except KeyError as e:
            raise ValueError(
                "Configuration file '{}' is missing the required key "
                "{}.".format(parsed_args.load_config, e)
            ) from e
        if not quiet:
            print("Loaded iterate config '{}' into the database.".format(loaded_name))
        if parsed_args.config_name is None:
            conn.close()
            return

    if parsed_args.config_name is None:
        conn.close()
        raise ValueError(
            "Specify --config_name to run an iterate config (or use "
            "--load_config to load one from a JSON file, --list_configs to "
            "see what is in the database, --list_options to see the "
            "available data link/convergence types, or --delete_config)."
        )

    config = read_config_from_db(conn=conn, config_name=parsed_args.config_name)
    conn.close()

    # A per-run cycle count from the command line overrides the config's
    # (the stored config is not modified)
    if parsed_args.max_cycles is not None:
        if not quiet:
            print(
                "Running {} cycle(s) (--max_cycles given; the config "
                "specifies {}).".format(parsed_args.max_cycles, config["max_cycles"])
            )
        config["max_cycles"] = parsed_args.max_cycles

    run_name = config["run_name"]
    steps = config["steps"]

    # Load the requested data link and convergence plugin modules (this also
    # checks that they implement the required interface)
    data_link_modules = load_plugin_modules(
        plugin_types={
            data_link["type"]
            for step in steps
            for data_link in step.get("data_links", [])
        },
        package=DATA_LINKS_PACKAGE,
        required_function="apply",
    )
    convergence_modules = load_plugin_modules(
        plugin_types={
            criterion["type"] for criterion in config["convergence"]["criteria"]
        },
        package=CONVERGENCE_PACKAGE,
        required_function="check",
    )

    # Fail fast on configuration problems
    conn = connect_to_database(db_path=db_path)
    validate_config(
        conn=conn,
        config=config,
        data_link_modules=data_link_modules,
        convergence_modules=convergence_modules,
    )
    conn.close()

    iteration_log_path = os.path.join(
        os.path.dirname(os.path.abspath(db_path)),
        "{}_iteration_log.csv".format(run_name),
    )

    # The input CSVs to keep in sync with the database, if requested
    csv_location = parsed_args.csv_location
    scenarios_csv = get_scenarios_csv_path(
        csv_location=csv_location, scenarios_csv=parsed_args.scenarios_csv
    )
    csv_structure = None
    if csv_location is not None:
        csv_structure = read_csv_structure(csv_location=csv_location)
        read_scenarios_csv(scenarios_csv=scenarios_csv)
    # The subscenarios written to CSV so far (a link result shared by
    # several target steps is written once)
    subscenarios_in_csvs = set()

    # Under --overwrite, first remove what earlier runs of this config left
    # behind, including cycles this run may not reach
    if parsed_args.overwrite:
        clean_up_previous_runs(
            db_path=db_path,
            config=config,
            data_link_modules=data_link_modules,
            quiet=quiet,
            csv_location=csv_location,
            csv_structure=csv_structure,
            scenarios_csv=scenarios_csv,
        )

    # Scenarios-table column overrides accumulated by data links. These
    # persist across cycles (each clone gets the latest override for each
    # column), so a link that produces no update in some cycle does not
    # revert its column to the base value
    pending_overrides = {step["name"]: {} for step in steps}
    # Extra e2e command-line arguments contributed by data links (e.g. a
    # temporal-structure CSV overwrite), per target step and link type;
    # these also persist across cycles
    pending_e2e_arguments = {step["name"]: {} for step in steps}
    # One-shot skip flags: a data link can request that the target step's
    # next run be skipped (e.g. no unserved-energy conditions to re-run)
    pending_skip = {step["name"]: False for step in steps}
    # The scenarios each step has run so far (for convergence checks)
    scenario_history = {step["name"]: [] for step in steps}

    converged = False
    cycles_run = 0
    # The log holds this run only: the first row replaces an earlier run's
    new_iteration_log = True
    for cycle in range(1, config["max_cycles"] + 1):
        cycles_run = cycle
        if not quiet:
            print(
                "Starting gridpath_iterate run '{}' cycle {} of up to "
                "{}".format(run_name, cycle, config["max_cycles"])
            )

        for step in steps:
            step_name = step["name"]

            # A data link may have requested that this step's next run be
            # skipped (one-shot)
            if pending_skip[step_name]:
                pending_skip[step_name] = False
                if not quiet:
                    print(
                        "...step '{}': skipping this cycle (requested by a "
                        "data link)".format(step_name)
                    )
                continue

            data_link_arguments = [
                argument
                for arguments in pending_e2e_arguments[step_name].values()
                for argument in arguments
            ]
            variant_name = get_variant_scenario_name(
                base_scenario_name=step["base_scenario"],
                run_name=run_name,
                cycle=cycle,
            )
            if not quiet:
                print(
                    "...step '{}': creating scenario '{}' from base '{}' "
                    "with overrides {}{}".format(
                        step_name,
                        variant_name,
                        step["base_scenario"],
                        pending_overrides[step_name],
                        (
                            " and data-link e2e arguments {}".format(
                                data_link_arguments
                            )
                            if data_link_arguments
                            else ""
                        ),
                    )
                )

            # Clone the base scenario with any pending data-link overrides
            if csv_location is not None:
                check_scenarios_csv(
                    scenarios_csv=scenarios_csv,
                    scenario_name=variant_name,
                    overwrite=parsed_args.overwrite,
                )
            conn = connect_to_database(db_path=db_path)
            scenario_id = create_scenario_variant(
                conn=conn,
                base_scenario_name=step["base_scenario"],
                variant_scenario_name=variant_name,
                variant_description="Created by gridpath_iterate run '{}', "
                "cycle {}.".format(run_name, cycle),
                column_overrides=pending_overrides[step_name],
                overwrite=parsed_args.overwrite,
            )
            if csv_location is not None:
                add_scenario_to_scenarios_csv(
                    conn=conn, scenarios_csv=scenarios_csv, scenario_name=variant_name
                )
            conn.close()

            # Run the scenario end-to-end
            step_start_time = datetime.datetime.now()
            run_step_e2e(
                db_path=db_path,
                scenario_name=variant_name,
                config=config,
                step=step,
                data_link_arguments=data_link_arguments,
                quiet=quiet,
            )
            step_end_time = datetime.datetime.now()

            scenario_history[step_name].append(
                {
                    "cycle": cycle,
                    "scenario_id": scenario_id,
                    "scenario_name": variant_name,
                }
            )
            append_to_iteration_log(
                log_path=iteration_log_path,
                new_log=new_iteration_log,
                row={
                    "run_name": run_name,
                    "cycle": cycle,
                    "step": step_name,
                    "scenario_id": scenario_id,
                    "scenario_name": variant_name,
                    "start_time": step_start_time,
                    "end_time": step_end_time,
                },
            )
            new_iteration_log = False

            # Apply this step's data links to build the target steps' inputs.
            # Results of links that define get_reuse_key() are kept for
            # this run of the step, so that targets for which the link
            # would produce the same thing share one result
            reusable_results = {}
            for data_link in step.get("data_links", []):
                if not quiet:
                    print(
                        "...step '{}': applying data link '{}' to step "
                        "'{}'".format(
                            step_name, data_link["type"], data_link["to_step"]
                        )
                    )
                target_step = next(
                    s for s in steps if s["name"] == data_link["to_step"]
                )
                conn = connect_to_database(db_path=db_path)
                overrides = apply_data_link(
                    conn=conn,
                    module=data_link_modules[data_link["type"]],
                    data_link=data_link,
                    reusable_results=reusable_results,
                    source_scenario_id=scenario_id,
                    source_scenario_name=variant_name,
                    target_base_scenario_name=target_step["base_scenario"],
                    target_current_overrides=dict(
                        pending_overrides[data_link["to_step"]]
                    ),
                    run_name=run_name,
                    cycle=cycle,
                    quiet=quiet,
                )
                if csv_location is not None:
                    write_new_subscenario_csvs(
                        conn=conn,
                        csv_location=csv_location,
                        csv_structure=csv_structure,
                        overrides=overrides,
                        subscenarios_in_csvs=subscenarios_in_csvs,
                        quiet=quiet,
                    )
                conn.commit()
                conn.close()
                route_data_link_return(
                    returned=overrides,
                    data_link_type=data_link["type"],
                    to_step=data_link["to_step"],
                    pending_overrides=pending_overrides,
                    pending_e2e_arguments=pending_e2e_arguments,
                    pending_skip=pending_skip,
                )

        # Evaluate convergence at the end of each full cycle
        if check_convergence(
            db_path=db_path,
            config=config,
            convergence_modules=convergence_modules,
            scenario_history=scenario_history,
            quiet=quiet,
        ):
            converged = True
            break

    if not quiet:
        if converged:
            print(
                "gridpath_iterate run '{}' converged after {} cycle(s).".format(
                    run_name, cycles_run
                )
            )
        elif config["convergence"]["criteria"]:
            print(
                "gridpath_iterate run '{}' stopped after reaching the "
                "maximum of {} cycle(s) without converging.".format(
                    run_name, config["max_cycles"]
                )
            )
        else:
            print(
                "gridpath_iterate run '{}' completed {} cycle(s) (no "
                "convergence criteria configured).".format(run_name, cycles_run)
            )

    return converged, cycles_run, scenario_history


def cli(args=None):
    """
    Console-script entry point for gridpath_iterate.

    This discards the (converged, cycles_run, scenario_history) tuple that
    main() returns for programmatic callers, so that the console script
    exits with status 0 on success. See gridpath.run_scenario.cli for
    additional explanation.
    """
    main(args=args)


if __name__ == "__main__":
    cli(args=sys.argv[1:])
