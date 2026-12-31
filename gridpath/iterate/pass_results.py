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
Pass results from one scenario to another by hand: apply one or more
*gridpath_iterate* data links once, between two scenarios that already exist
in the database, without running anything.

This is the "pass" step of *gridpath_iterate*
(:mod:`gridpath.iterate.run_iterations`) on its own. Use it when the source
scenario is already solved and imported -- e.g. a long capacity-expansion
run -- and you want its results in the inputs of another scenario that you
will then run yourself. The same data link modules do the work
(:mod:`gridpath.iterate.data_links`), so a manual pass and a pass inside a
gridpath_iterate run produce the same inputs.

For example, to give a production cost scenario the capacities a
capacity-expansion scenario built:

>>> gridpath_pass_results --database PATH/TO/DB
... --from_scenario capex_solved --to_scenario production_cost_2030
... --link project_specified_capacity
... --params '{"capacity_types": ["gen_new_lin", "stor_new_lin"]}'
... --link transmission_specified_capacity
... --new_scenario production_cost_2030_w_capex_build

Arguments:

* *--from_scenario*: the source scenario; its results must be in the
  database. It is not modified.
* *--to_scenario*: the scenario that is to receive the results. It is not
  modified either (unless it is also an --update_scenario): links that
  build on the target's inputs (e.g. the capacity links, which lay the
  source's capacities over the target's specified-capacity rows) read them
  from it.
* *--link*: the data link to apply -- the name of a module in
  :mod:`gridpath.iterate.data_links`; *gridpath_iterate --list_options*
  shows the menu. Repeat the argument to apply several links; they are
  applied in the order given.
* *--params*: a link's parameters as a JSON object, e.g. the capacity
  links' *capacity_types* and *period_map*. Each *--params* belongs to the
  *--link* before it; a link without one gets no parameters.
* *--name*: a label used in the names of the subscenarios and files the
  links create, which are named <name>_from_<source scenario> (default:
  "pass"). gridpath_iterate --overwrite never deletes these.
* *--new_scenario*: create a new scenario with this name as a copy of
  --to_scenario that uses what the links created. Without it, nothing
  points to the new subscenarios yet: the command prints the scenarios-table
  columns and subscenario IDs for you to use in a scenario of your own.
  With *--overwrite*, an existing scenario of that name is deleted first,
  with its results.
* *--update_scenario*: one or more existing scenarios to point at what the
  links created, e.g. the production cost scenarios of every study year.
  They all get the same subscenarios, which build on --to_scenario's inputs
  (not on each scenario's own). Nothing else about them changes, and their
  results are kept: the command lists the ones whose results are now out of
  date.
* *--replace*: put what the links create in place of what an earlier pass
  with the same --name and --from_scenario created, under the same
  subscenario IDs, rather than under new ones. Scenarios that use those IDs
  need no change. If there is no earlier pass, new subscenarios are created
  as usual, so the same command works the first time and every time after.

Some links do not change the target's inputs but how it is to be run: the
*unserved_energy_to_temporal_structure_csv* link writes a temporal-structure
CSV and the command prints the *gridpath_run_e2e* arguments to run the
target scenario with. If the link finds nothing to re-run (no unserved
energy in the source), the command says so and no scenario is created.

To keep a study's input CSVs in sync with its database, give the CSV
directory the database is loaded from with *--csv_location*. Each new
subscenario is then also written as a CSV file, in the directory and under
the file name (<subscenario ID>_<subscenario name>.csv) from which
*gridpath_load_csvs* would load it, and a scenario created with
*--new_scenario* is also added as a column to the scenarios CSV
(*--scenarios_csv*; default: scenarios.csv in the CSV directory). A database
rebuilt from the CSVs then has the same inputs, IDs, and scenario. See
:mod:`gridpath.iterate.input_csvs`.

With *--replace*, the subscenario's CSV files are rewritten, and with
*--update_scenario*, the scenarios' cells in the scenarios CSV are changed.
If --to_scenario is in the scenarios CSV with other values than in the
database, --new_scenario is refused, as the new column would silently carry
the old values: re-load the scenario first.

Nothing is written, to the database or the CSVs, if any of the links fails.

**Repeating a pass.** When a capacity-expansion scenario is re-solved from
time to time and its build dispatched in a fixed set of production cost
scenarios, one command, repeated as it is after each solve, brings them all
up to date:

>>> gridpath_pass_results --database PATH/TO/DB --csv_location PATH/TO/CSVS
... --from_scenario capex_solved --to_scenario production_cost_2030
... --link project_portfolio --params '{"exclude_unbuilt": true}'
... --link project_specified_capacity
... --params '{"base_project_specified_capacity_scenario_id": 1,
... "exclude_unbuilt": true, "capacity_decimals": 3}'
... --replace
... --update_scenario production_cost_2030 production_cost_2031

Name the base subscenario, as here, when you repeat a pass. By default the
capacity links build on the subscenario --to_scenario uses, which after the
first pass is the one the pass created: capacities of the earlier build
would survive wherever the new one does not replace them. *--replace*
therefore refuses to build on the subscenario it is about to replace.
"""

from argparse import Action, ArgumentParser
import json
import os
import sys

from db.common_functions import connect_to_database
from db.utilities.scenario import update_scenario_multiple_columns
from gridpath.common_functions import get_version_parser
from gridpath.iterate.common_functions import (
    create_scenario_variant,
    get_scenario_row,
    load_plugin_modules,
    replace_previous_subscenario,
)
from gridpath.iterate.data_links import E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY
from gridpath.iterate.input_csvs import (
    SCENARIOS_CSV_FILENAME,
    add_scenario_to_scenarios_csv,
    check_scenario_matches_scenarios_csv,
    check_scenarios_csv,
    check_scenarios_in_scenarios_csv,
    get_scenarios_csv_path,
    get_subscenario_csv_files,
    get_subscenario_csv_structure,
    read_csv_structure,
    update_scenarios_in_scenarios_csv,
    write_subscenario_csv,
)

DATA_LINKS_PACKAGE = "gridpath.iterate.data_links"
DEFAULT_NAME = "pass"


class OrderedAppend(Action):
    """
    An argparse action that appends (option name, value) to the
    destination, so that arguments sharing the destination keep their
    relative order on the command line.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        items = list(getattr(namespace, self.dest, None) or [])
        items.append((option_string.lstrip("-"), values))
        setattr(namespace, self.dest, items)


def parse_arguments(args):
    """
    :param args: the script arguments specified by the user
    :return: the parsed known argument values (<class 'argparse.Namespace'>
        Python object)

    Parse the arguments. The --link and --params values are collected in
    the order given (parsed_args.links_and_params, a list of
    ("link" | "params", value) tuples) so that each --params can be matched
    to the --link before it; see get_links().
    """
    parser = ArgumentParser(add_help=True, parents=[get_version_parser()])

    parser.add_argument(
        "--database",
        default="../db/io.db",
        help="The database file path relative to the current working "
        "directory. Defaults to ../db/io.db ",
    )
    parser.add_argument(
        "--from_scenario",
        required=True,
        help="The scenario whose results to pass on. It must have been "
        "run, with its results imported into the database.",
    )
    parser.add_argument(
        "--to_scenario",
        required=True,
        help="The scenario that is to receive the results. It is not "
        "modified; see --new_scenario.",
    )
    parser.add_argument(
        "--link",
        required=True,
        metavar="LINK_TYPE",
        dest="links_and_params",
        action=OrderedAppend,
        help="The data link to apply (see gridpath_iterate --list_options "
        "for the available types). Repeat to apply several links.",
    )
    parser.add_argument(
        "--params",
        metavar="JSON",
        dest="links_and_params",
        action=OrderedAppend,
        help="The parameters of the --link before this argument, as a JSON "
        'object, e.g. \'{"capacity_types": ["gen_new_lin"]}\'.',
    )
    parser.add_argument(
        "--name",
        default=DEFAULT_NAME,
        help="Label for the subscenarios and files the links create, which "
        "are named <name>_from_<source scenario>. Defaults to '{}'.".format(
            DEFAULT_NAME
        ),
    )
    parser.add_argument(
        "--new_scenario",
        help="Create a scenario with this name: a copy of --to_scenario "
        "that uses the inputs the links created. If neither this nor "
        "--update_scenario is specified, the new subscenario IDs are only "
        "printed.",
    )
    parser.add_argument(
        "--update_scenario",
        nargs="+",
        action="extend",
        default=[],
        metavar="SCENARIO",
        help="Existing scenario(s) to change to use the inputs the links "
        "created, which all of them share. Their results are kept, but are "
        "out of date.",
    )
    parser.add_argument(
        "--replace",
        default=False,
        action="store_true",
        help="Replace the subscenarios an earlier pass with the same --name "
        "and --from_scenario created, keeping their IDs, instead of "
        "creating new ones. Creates them if there are none yet.",
    )
    parser.add_argument(
        "--csv_location",
        help="The CSV directory the database is loaded from (the one with "
        "csv_structure.csv). If specified, the new subscenarios are also "
        "written as input CSVs there and a --new_scenario is added to the "
        "scenarios CSV, keeping the CSVs in sync with the database.",
    )
    parser.add_argument(
        "--scenarios_csv",
        help="The scenarios CSV to add the --new_scenario to, and with the "
        "--update_scenario scenarios. Defaults to {} in --csv_location.".format(
            SCENARIOS_CSV_FILENAME
        ),
    )
    parser.add_argument(
        "--overwrite",
        default=False,
        action="store_true",
        help="If a scenario named --new_scenario exists, delete it and "
        "its results first (and replace its column in the scenarios CSV).",
    )
    parser.add_argument(
        "--quiet", default=False, action="store_true", help="Don't print output."
    )

    return parser.parse_args(args=args)


def get_links(links_and_params):
    """
    :param links_and_params: list of ("link" | "params", value) tuples in
        command-line order
    :return: list of {"type": link type, "params": dict}, one per --link

    Match each --params to the --link before it and parse its JSON.
    """
    links = []
    for argument, value in links_and_params:
        if argument == "link":
            links.append({"type": value, "params": None})
            continue
        if not links:
            raise ValueError(
                "--params must come after the --link it belongs to; got "
                "--params {} before any --link.".format(value)
            )
        if links[-1]["params"] is not None:
            raise ValueError(
                "More than one --params given for --link {}.".format(links[-1]["type"])
            )
        try:
            params = json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError(
                "The --params of --link {} are not valid JSON ({}): {}".format(
                    links[-1]["type"], e, value
                )
            ) from e
        if not isinstance(params, dict):
            raise ValueError(
                "The --params of --link {} must be a JSON object, e.g. "
                '\'{{"capacity_types": ["gen_new_lin"]}}\'; got {}'.format(
                    links[-1]["type"], value
                )
            )
        links[-1]["params"] = params

    for link in links:
        if link["params"] is None:
            link["params"] = {}

    return links


def pass_results(
    conn,
    from_scenario,
    to_scenario,
    links,
    name=DEFAULT_NAME,
    new_scenario=None,
    overwrite=False,
    quiet=False,
    csv_location=None,
    scenarios_csv=None,
    update_scenarios=(),
    replace=False,
):
    """
    :param conn: the database connection object
    :param from_scenario: str; the name of the source scenario
    :param to_scenario: str; the name of the target scenario
    :param links: list of {"type": link type, "params": dict}
    :param name: str; label for what the links create
    :param new_scenario: str or None; the name of the scenario to create
        from the target with the links' overrides
    :param overwrite: boolean; replace an existing scenario named
        new_scenario
    :param quiet: boolean
    :param csv_location: str or None; the CSV directory in which to also
        write the new subscenarios (and the new scenario)
    :param scenarios_csv: str or None; the scenarios CSV to add the new
        scenario to; None for scenarios.csv in csv_location
    :param update_scenarios: list of str; existing scenarios to change to
        use what the links created
    :param replace: boolean; replace the subscenarios an earlier pass of
        this name from this source created, keeping their IDs
    :return: dictionary with keys "column_overrides" ({scenarios-table
        column: new subscenario ID}), "e2e_arguments" (list of extra
        gridpath_run_e2e arguments for running the target), "skip" (True if
        a link found there is nothing for the target to run),
        "new_scenario_id" (None if no scenario was created), "csv_files"
        (list of the paths of the CSV directory files written or changed),
        "replaced" (list of the columns whose subscenario replaced an
        earlier one), "updated_scenarios" ({scenario: {column: (old ID, new
        ID)}}, the changes only), and "outdated_scenarios" (list of the
        scenarios with results from before their inputs were changed or
        replaced here)

    Apply the links, in order, from the source to the target scenario, and
    optionally create a copy of the target that uses the result and point
    existing scenarios at it. Nothing is
    committed, and no file is left in the CSV directory, unless every link
    succeeds and every new subscenario's CSV is written.
    """
    if not links:
        raise ValueError("No data links to apply.")

    source_row = get_scenario_row(conn=conn, scenario_name=from_scenario)
    if source_row is None:
        raise ValueError(
            "Source scenario '{}' not found in the database.".format(from_scenario)
        )
    if get_scenario_row(conn=conn, scenario_name=to_scenario) is None:
        raise ValueError(
            "Target scenario '{}' not found in the database.".format(to_scenario)
        )
    if (
        new_scenario is not None
        and not overwrite
        and get_scenario_row(conn=conn, scenario_name=new_scenario) is not None
    ):
        raise ValueError(
            "A scenario named '{}' already exists. Use --overwrite to "
            "delete it (and its results) and re-create it.".format(new_scenario)
        )

    # In the order given, each once
    update_scenarios = list(dict.fromkeys(update_scenarios))
    for scenario_name in update_scenarios:
        if scenario_name in (from_scenario, new_scenario):
            raise ValueError(
                "Scenario '{}' cannot be both the {} and an "
                "--update_scenario.".format(
                    scenario_name,
                    (
                        "--from_scenario"
                        if scenario_name == from_scenario
                        else "--new_scenario"
                    ),
                )
            )
        if get_scenario_row(conn=conn, scenario_name=scenario_name) is None:
            raise ValueError(
                "Scenario '{}' to update not found in the database.".format(
                    scenario_name
                )
            )
    link_types = [link["type"] for link in links]
    if replace and len(set(link_types)) < len(link_types):
        raise ValueError(
            "--replace cannot tell apart the subscenarios of a --link that is "
            "applied more than once. Use a separate call, with its own "
            "--name, for each."
        )

    csv_structure = None
    scenarios_csv = get_scenarios_csv_path(
        csv_location=csv_location, scenarios_csv=scenarios_csv
    )
    if csv_location is not None:
        csv_structure = read_csv_structure(csv_location=csv_location)
        if new_scenario is not None:
            check_scenarios_csv(
                scenarios_csv=scenarios_csv,
                scenario_name=new_scenario,
                overwrite=overwrite,
            )
            check_scenario_matches_scenarios_csv(
                conn=conn, scenarios_csv=scenarios_csv, scenario_name=to_scenario
            )
        if update_scenarios:
            check_scenarios_in_scenarios_csv(
                scenarios_csv=scenarios_csv, scenario_names=update_scenarios
            )

    modules = load_plugin_modules(
        plugin_types=link_types,
        package=DATA_LINKS_PACKAGE,
        required_function="apply",
    )

    column_overrides = {}
    e2e_arguments = []
    skip = False
    csv_files = []
    # What the files that are rewritten had in them, to restore on failure
    previous_contents = {}
    replaced = []
    updated_scenarios = {}
    try:
        for link in links:
            overrides_before = dict(column_overrides)
            if not quiet:
                print(
                    "Applying data link '{}' from scenario '{}' to scenario "
                    "'{}'...".format(link["type"], from_scenario, to_scenario)
                )
            returned = dict(
                modules[link["type"]].apply(
                    conn=conn,
                    source_scenario_id=source_row["scenario_id"],
                    source_scenario_name=from_scenario,
                    target_base_scenario_name=to_scenario,
                    target_current_overrides=dict(column_overrides),
                    run_name=name,
                    cycle=None,
                    params=link["params"],
                    quiet=quiet,
                )
            )
            skip = bool(returned.pop(SKIP_NEXT_RUN_KEY, False)) or skip
            e2e_arguments += returned.pop(E2E_ARGUMENTS_KEY, None) or []
            if replace:
                returned = replace_previous_subscenarios(
                    conn=conn,
                    module=modules[link["type"]],
                    created=returned,
                    to_scenario=to_scenario,
                    overrides_before=overrides_before,
                    params=link["params"],
                    replaced=replaced,
                    quiet=quiet,
                )
            column_overrides.update(returned)

        if not skip:
            updated_scenarios = update_scenarios_in_database(
                conn=conn,
                scenario_names=update_scenarios,
                column_overrides=column_overrides,
            )
        outdated_scenarios = get_outdated_scenarios(
            conn=conn,
            updated_scenarios=updated_scenarios,
            replaced={column: column_overrides[column] for column in replaced},
        )

        if csv_structure is not None:
            for column, subscenario_id in column_overrides.items():
                if column in replaced:
                    for path in get_subscenario_csv_files(
                        csv_location=csv_location,
                        structure=get_subscenario_csv_structure(
                            csv_structure=csv_structure, subscenario_column=column
                        ),
                        subscenario_id=subscenario_id,
                    ):
                        previous_contents[path] = read_bytes(path)
                written = write_subscenario_csv(
                    conn=conn,
                    csv_location=csv_location,
                    csv_structure=csv_structure,
                    column=column,
                    subscenario_id=subscenario_id,
                    written=csv_files,
                    replace=column in replaced,
                )
                if not quiet:
                    print("...wrote {}".format(written[0]))
            if update_scenarios and column_overrides and not skip:
                previous_contents[scenarios_csv] = read_bytes(scenarios_csv)
                csv_files.append(scenarios_csv)
                update_scenarios_in_scenarios_csv(
                    scenarios_csv=scenarios_csv,
                    scenario_names=update_scenarios,
                    column_values=column_overrides,
                )
                if not quiet:
                    print("...updated {}".format(scenarios_csv))
        conn.commit()
    except Exception:
        conn.rollback()
        for csv_file in csv_files:
            if csv_file not in previous_contents and os.path.exists(csv_file):
                os.remove(csv_file)
        for path, contents in previous_contents.items():
            with open(path, "wb") as f:
                f.write(contents)
        raise

    new_scenario_id = None
    if new_scenario is not None and not skip:
        new_scenario_id = create_scenario_variant(
            conn=conn,
            base_scenario_name=to_scenario,
            variant_scenario_name=new_scenario,
            variant_description="Scenario '{}' with results passed from "
            "scenario '{}' by gridpath_pass_results ({}).".format(
                to_scenario,
                from_scenario,
                ", ".join(link["type"] for link in links),
            ),
            column_overrides=column_overrides,
            overwrite=overwrite,
        )
        if csv_structure is not None:
            add_scenario_to_scenarios_csv(
                conn=conn,
                scenarios_csv=scenarios_csv,
                scenario_name=new_scenario,
                required_columns=column_overrides,
            )
            if scenarios_csv not in csv_files:
                csv_files.append(scenarios_csv)
            if not quiet:
                print(
                    "...added scenario '{}' to {}".format(new_scenario, scenarios_csv)
                )

    return {
        "column_overrides": column_overrides,
        "e2e_arguments": e2e_arguments,
        "skip": skip,
        "new_scenario_id": new_scenario_id,
        "csv_files": csv_files,
        "replaced": replaced,
        "updated_scenarios": updated_scenarios,
        "outdated_scenarios": outdated_scenarios,
    }


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def replace_previous_subscenarios(
    conn, module, created, to_scenario, overrides_before, params, replaced, quiet
):
    """
    :param conn: the database connection object
    :param module: the data link's module
    :param created: dictionary of {scenarios-table column: new subscenario
        ID}, what the link returned
    :param to_scenario: str; the target scenario
    :param overrides_before: dictionary; the overrides the link was given
    :param params: dictionary; the link's parameters
    :param replaced: list of the columns for which a subscenario was
        replaced; updated here
    :param quiet: boolean
    :return: dictionary of {scenarios-table column: subscenario ID}, with
        the IDs of the earlier subscenarios that were replaced

    Put the subscenarios a link created in place of the ones an earlier pass
    created. It is an error if the link built on the one to be replaced
    (see the module docstring).
    """
    base_subscenario_id = None
    if hasattr(module, "get_base_subscenario_id"):
        base_subscenario_id = module.get_base_subscenario_id(
            conn=conn,
            target_base_scenario_name=to_scenario,
            target_current_overrides=overrides_before,
            params=params,
        )

    result = {}
    for column, new_id in created.items():
        result[column] = replace_previous_subscenario(
            conn=conn, column=column, new_subscenario_id=new_id
        )
        if result[column] == new_id:
            continue
        if result[column] == base_subscenario_id:
            raise ValueError(
                "The pass would build on {column} {id}, which is the "
                "subscenario it is to replace, so capacities of the earlier "
                "pass could survive in it. Name the subscenario to build on "
                "in the link's --params, e.g. "
                "'{{\"base_{column}\": 1}}', or use "
                "'{{\"no_base_overlay\": true}}'.".format(
                    column=column, id=base_subscenario_id
                )
            )
        replaced.append(column)
        if not quiet:
            print(
                "......replaced {} {} with it, keeping ID {}".format(
                    column, result[column], result[column]
                )
            )

    return result


def update_scenarios_in_database(conn, scenario_names, column_overrides):
    """
    :return: dictionary of {scenario: {column: (old value, new value)}} with
        the changes made

    Set the scenarios' columns to the overrides. Does not commit.
    """
    changes = {}
    for scenario_name in scenario_names:
        row = get_scenario_row(conn=conn, scenario_name=scenario_name)
        changes[scenario_name] = {
            column: (row[column], value)
            for column, value in column_overrides.items()
            if row[column] != value
        }
        update_scenario_multiple_columns(
            io=conn,
            c=conn.cursor(),
            scenario_name=scenario_name,
            column_values_dict={
                column: new for column, (_, new) in changes[scenario_name].items()
            },
        )

    return changes


def get_outdated_scenarios(conn, updated_scenarios, replaced):
    """
    :param conn: the database connection object
    :param updated_scenarios: dictionary; see update_scenarios_in_database
    :param replaced: dictionary of {column: subscenario ID} of the
        subscenarios whose data were replaced
    :return: list of the scenarios that have results and that were pointed
        at other inputs, or use inputs that were replaced
    """
    affected = {name for name, changes in updated_scenarios.items() if changes}
    for column, subscenario_id in replaced.items():
        affected.update(
            row[0]
            for row in conn.execute(
                "SELECT scenario_name FROM scenarios WHERE {} = ?;".format(column),
                (subscenario_id,),
            )
        )

    return [
        row[0]
        for row in conn.execute(
            "SELECT scenario_name FROM scenarios WHERE scenario_id IN "
            "(SELECT scenario_id FROM results_scenario) ORDER BY scenario_id;"
        )
        if row[0] in affected
    ]


def print_summary(result, to_scenario, new_scenario, update_scenarios=()):
    """
    Tell the user what was created and what to do with it.
    """
    if result["outdated_scenarios"]:
        print(
            "These scenarios have results from before their inputs changed; "
            "re-run them: {}".format(", ".join(result["outdated_scenarios"]))
        )

    if result["skip"]:
        print(
            "Nothing to run: a data link found nothing in the source "
            "scenario's results for scenario '{}' to run on.{}{}".format(
                to_scenario,
                (
                    " Scenario '{}' was not created.".format(new_scenario)
                    if new_scenario is not None
                    else ""
                ),
                (" No scenario was updated." if update_scenarios else ""),
            )
        )
        return

    for scenario_name, changes in result["updated_scenarios"].items():
        print(
            "Scenario '{}': {}".format(
                scenario_name,
                (
                    ", ".join(
                        "{} {} -> {}".format(column, old, new)
                        for column, (old, new) in changes.items()
                    )
                    if changes
                    else "already uses these inputs"
                ),
            )
        )

    scenario_to_run = to_scenario
    if result["new_scenario_id"] is not None:
        scenario_to_run = new_scenario
        print(
            "Created scenario '{}' (scenario_id {}) from '{}'{}.".format(
                new_scenario,
                result["new_scenario_id"],
                to_scenario,
                (
                    " with {}".format(
                        ", ".join(
                            "{} = {}".format(column, value)
                            for column, value in result["column_overrides"].items()
                        )
                    )
                    if result["column_overrides"]
                    else ""
                ),
            )
        )
    elif result["column_overrides"] and not update_scenarios:
        print(
            "To use the new inputs, set these scenarios-table columns in a "
            "scenario based on '{}' (or re-run with --new_scenario or "
            "--update_scenario):".format(to_scenario)
            if not result["replaced"]
            else "The inputs are in:"
        )
        for column, value in result["column_overrides"].items():
            print("  {} = {}".format(column, value))

    if result["e2e_arguments"]:
        print(
            "Run scenario '{}' with these additional gridpath_run_e2e "
            "arguments:\n  {}".format(
                scenario_to_run, " ".join(str(a) for a in result["e2e_arguments"])
            )
        )


def main(args=None):
    """
    The *gridpath_pass_results* entry point.

    :return: the dictionary pass_results() returns
    """
    if args is None:
        args = sys.argv[1:]

    parsed_args = parse_arguments(args=args)
    links = get_links(links_and_params=parsed_args.links_and_params)

    conn = connect_to_database(db_path=parsed_args.database)
    try:
        result = pass_results(
            conn=conn,
            from_scenario=parsed_args.from_scenario,
            to_scenario=parsed_args.to_scenario,
            links=links,
            name=parsed_args.name,
            new_scenario=parsed_args.new_scenario,
            overwrite=parsed_args.overwrite,
            quiet=parsed_args.quiet,
            csv_location=parsed_args.csv_location,
            scenarios_csv=parsed_args.scenarios_csv,
            update_scenarios=parsed_args.update_scenario,
            replace=parsed_args.replace,
        )
    finally:
        conn.close()

    if not parsed_args.quiet:
        print_summary(
            result=result,
            to_scenario=parsed_args.to_scenario,
            new_scenario=parsed_args.new_scenario,
            update_scenarios=parsed_args.update_scenario,
        )

    return result


def cli(args=None):
    """
    Console-script entry point for gridpath_pass_results.

    This discards the dictionary that main() returns for programmatic
    callers, so that the console script exits with status 0 on success. See
    gridpath.run_scenario.cli for additional explanation.
    """
    main(args=args)


if __name__ == "__main__":
    cli(args=sys.argv[1:])
