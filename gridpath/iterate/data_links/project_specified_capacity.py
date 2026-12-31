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
Data link that passes project capacity results from a source scenario (e.g.
a capacity-expansion run) to a target scenario (e.g. a resource-adequacy
run) via a new *project_specified_capacity_scenario_id*.

The link creates a new subscenario in subscenarios_project_specified_capacity
and populates inputs_project_specified_capacity as follows:

1. Rows from a "base" specified-capacity subscenario are copied over first.
   By default this is the target base scenario's current
   project_specified_capacity_scenario_id (so projects the source scenario
   does not model keep their capacities); a different base can be requested
   via the *base_project_specified_capacity_scenario_id* parameter, and the
   overlay can be skipped entirely by setting it to null explicitly with
   *no_base_overlay: true*.
2. Capacity results from results_project_period for the source scenario are
   then written on top, replacing any base rows for the same project-period.
   The shaping_capacity_mw input has no counterpart in the results, so an
   overlaid row keeps the value of the base row it replaces.

Results are passed period by period: by default a source period's
capacities go to the same period in the target, so a target that models a
period the source does not gets no capacity (and therefore no operational
period) for the source's projects there. Use the *period_map* parameter to
direct the capacities of a source (investment) period to one or more
different target periods -- e.g. to run a 2032 production cost study on the
2030 capacity-expansion build.

Period 0 ("all periods") rows in the base subscenario are kept for projects
the source does not model. For a project WITH source results, a period 0
base row is dropped -- GridPath does not allow a project to mix period 0
and explicit rows -- so that project is defined by the results' periods
only.

Note that the target scenario's portfolio determines which projects actually
make it into the target scenario's inputs (inputs are joined against the
portfolio when .tab files are written), so it is safe for the new
subscenario to contain projects the target scenario does not model. Also
note that only projects with "specified" capacity types in the target
scenario's portfolio will use these inputs.

Capacity results are aggregated with MAX() across iterations, subproblems,
and stages, since capacity is decided per period and does not vary across
those dimensions within a run.

Optional parameters (the "params" dictionary in the config file):

* *capacity_types*: list of capacity types; if specified, only source
  projects of these capacity types are passed (e.g. pass only new-build
  project results with ["gen_new_lin", "stor_new_lin"])
* *base_project_specified_capacity_scenario_id*: integer; the subscenario
  whose rows to copy before overlaying the source scenario's results
* *no_base_overlay*: boolean; if true, do not copy any base rows
* *period_map*: dictionary mapping source periods to target periods, e.g.
  {"2030": 2032} or, to use one source period for several target periods,
  {"2030": [2031, 2032]}. Source periods not in the map are passed to the
  same period in the target, except when the map directs another source
  period there: with {"2030": 2020}, the target's 2020 gets the source's
  2030 capacities and the source's own 2020 capacities are not passed. Two
  mapped source periods may not share a target period.
* *exclude_unbuilt*: boolean; if true, leave out the projects that are
  new-build projects in the source and that it built no capacity of in any
  period, rather than passing them as 0-MW projects (default: false). Their
  base rows, if any, are left out too. The target's portfolio must then not
  list them: the *project_portfolio* link, with the same parameter, writes
  such a portfolio.
* *capacity_decimals*: integer; round the source's capacities to this many
  decimals (default: no rounding), so that input CSVs are readable and do
  not change with solver noise

The base when a pass is repeated: once the target uses a subscenario this
link created, that subscenario is the default base of the next pass, and
whatever the source does not replace survives from the earlier pass -- e.g.
the capacities in a period the source no longer models, or the projects it
no longer has. To always start from the same rows, name the base::

    {"base_project_specified_capacity_scenario_id": 1}
"""

from gridpath.iterate.common_functions import (
    NEW_BUILD_TO_SPECIFIED_CAPACITY_TYPES,
    create_subscenario,
    delete_unused_run_subscenarios,
    get_built_projects,
    get_period_map,
    get_run_description,
    get_run_subscenario_name,
    get_scenario_row,
    overlay_period_results,
    round_capacities,
)

# Mapping of results_project_period columns to their
# inputs_project_specified_capacity counterparts
RESULTS_TO_INPUTS_COLUMNS = [
    ("capacity_mw", "specified_capacity_mw"),
    ("energy_mwh", "specified_energy_mwh"),
    ("hyb_gen_capacity_mw", "hyb_gen_specified_capacity_mw"),
    ("hyb_stor_capacity_mw", "hyb_stor_specified_capacity_mw"),
    ("stor_energy_capacity_mwh", "specified_stor_capacity_mwh"),
    ("fuel_prod_capacity_fuelunitperhour", "fuel_production_capacity_fuelunitperhour"),
    ("fuel_rel_capacity_fuelunitperhour", "fuel_release_capacity_fuelunitperhour"),
    ("fuel_stor_capacity_fuelunit", "fuel_storage_capacity_fuelunit"),
]

# inputs_project_specified_capacity columns with no counterpart in the
# results; an overlaid row keeps the value of the base row it replaces
CARRIED_OVER_COLUMNS = ["shaping_capacity_mw"]


def get_base_subscenario_id(
    conn, target_base_scenario_name, target_current_overrides, params
):
    """
    :return: the ID of the subscenario whose rows the results are laid over
        (None for no base rows): by default the one the target is currently
        using -- the override from an earlier cycle if any, otherwise the
        target base scenario's
    """
    if params.get("no_base_overlay", False):
        return None
    if "base_project_specified_capacity_scenario_id" in params:
        return params["base_project_specified_capacity_scenario_id"]
    if "project_specified_capacity_scenario_id" in target_current_overrides:
        return target_current_overrides["project_specified_capacity_scenario_id"]

    return get_scenario_row(conn=conn, scenario_name=target_base_scenario_name)[
        "project_specified_capacity_scenario_id"
    ]


def get_reuse_key(conn, target_base_scenario_name, target_current_overrides, params):
    """
    :return: what, besides the source run and the params, this link's
        result depends on for a given target: the base subscenario

    Lets the orchestrator reuse one new subscenario for every target step
    with the same base subscenario (see the *get_reuse_key* contract in
    :mod:`gridpath.iterate.data_links`) -- e.g. one capacity subscenario
    for the production cost runs of every study year, rather than an
    identical copy per year.
    """
    return get_base_subscenario_id(
        conn=conn,
        target_base_scenario_name=target_base_scenario_name,
        target_current_overrides=target_current_overrides,
        params=params,
    )


def delete_run_subscenarios(conn, run_name):
    """
    :return: list of the deleted subscenario IDs

    Delete the subscenarios this link created in earlier runs of the
    iterate config and that no scenario uses any more (the orchestrator
    calls this under --overwrite, after deleting the run's scenarios).
    """
    return delete_unused_run_subscenarios(
        conn=conn,
        run_name=run_name,
        subscenario_table="subscenarios_project_specified_capacity",
        input_tables=["inputs_project_specified_capacity"],
        scenarios_column="project_specified_capacity_scenario_id",
    )


def apply(
    conn,
    source_scenario_id,
    source_scenario_name,
    target_base_scenario_name,
    target_current_overrides,
    run_name,
    cycle,
    params,
    quiet=False,
):
    """
    Create a new project_specified_capacity subscenario from the source
    scenario's capacity results and return the scenarios-table override
    pointing to it.
    """
    c = conn.cursor()

    base_subscenario_id = get_base_subscenario_id(
        conn=conn,
        target_base_scenario_name=target_base_scenario_name,
        target_current_overrides=target_current_overrides,
        params=params,
    )

    # Get the source scenario's capacity results; MAX() aggregates across
    # iterations/subproblems/stages, where capacity does not vary
    capacity_type_filter = ""
    query_data = (source_scenario_id,)
    if "capacity_types" in params:
        capacity_type_filter = "AND capacity_type IN ({})".format(
            ",".join("?" * len(params["capacity_types"]))
        )
        query_data += tuple(params["capacity_types"])

    results = c.execute(
        """
        SELECT project, period, MAX(capacity_type), {}
        FROM results_project_period
        WHERE scenario_id = ?
        {}
        GROUP BY project, period;
        """.format(
            ", ".join(
                "MAX({})".format(res) for (res, inp) in RESULTS_TO_INPUTS_COLUMNS
            ),
            capacity_type_filter,
        ),
        query_data,
    ).fetchall()

    if not results:
        raise ValueError(
            "No capacity results found in results_project_period for source "
            "scenario '{}' (scenario_id {}). Was the run imported into the "
            "database?".format(source_scenario_name, source_scenario_id)
        )

    # New-build projects with no capacity to leave out, with their base rows
    unbuilt_projects = set()
    if params.get("exclude_unbuilt", False):
        built_projects = get_built_projects(
            conn=conn,
            source_scenario_id=source_scenario_id,
            source_scenario_name=source_scenario_name,
        )
        unbuilt_projects = {
            row[0]
            for row in results
            if row[2] in NEW_BUILD_TO_SPECIFIED_CAPACITY_TYPES
            and row[0] not in built_projects
        }
        results = [row for row in results if row[0] not in unbuilt_projects]

    result_columns = [inp for (res, inp) in RESULTS_TO_INPUTS_COLUMNS]
    input_columns = result_columns + CARRIED_OVER_COLUMNS

    # The base subscenario's rows (if any), which may include period 0
    # ("all periods") rows
    base_rows = {}
    if base_subscenario_id is not None:
        for row in c.execute(
            """
            SELECT project, period, {}
            FROM inputs_project_specified_capacity
            WHERE project_specified_capacity_scenario_id = ?;
            """.format(", ".join(input_columns)),
            (base_subscenario_id,),
        ).fetchall():
            if row[0] not in unbuilt_projects:
                base_rows[(row[0], row[1])] = dict(zip(input_columns, row[2:]))

    new_rows = overlay_period_results(
        base_rows=base_rows,
        result_rows={
            (row[0], row[1]): round_capacities(
                values=dict(zip(result_columns, row[3:])), params=params
            )
            for row in results
        },
        period_map=get_period_map(params=params),
        carried_over_columns=CARRIED_OVER_COLUMNS,
        entity_description="project",
    )

    # Create the new subscenario and write its rows
    new_subscenario_id = create_subscenario(
        conn=conn,
        subscenario_table="subscenarios_project_specified_capacity",
        name=get_run_subscenario_name(
            run_name=run_name,
            cycle=cycle,
            source_scenario_name=source_scenario_name,
        ),
        description="Capacities from scenario '{}' created by {}.".format(
            source_scenario_name,
            get_run_description(run_name=run_name, cycle=cycle),
        ),
    )
    c.executemany(
        """
        INSERT INTO inputs_project_specified_capacity
        (project_specified_capacity_scenario_id, project, period, {})
        VALUES (?, ?, ?, {});
        """.format(", ".join(input_columns), ", ".join("?" * len(input_columns))),
        [
            (new_subscenario_id, project, period)
            + tuple(values[column] for column in input_columns)
            for (project, period), values in sorted(new_rows.items())
        ],
    )

    if not quiet:
        print(
            "......created project_specified_capacity_scenario_id {} with "
            "{} project-period rows, with capacities for {} project-periods "
            "from scenario '{}'{}".format(
                new_subscenario_id,
                len(new_rows),
                len(results),
                source_scenario_name,
                (
                    ", leaving out {} new-build projects with no "
                    "capacity".format(len(unbuilt_projects))
                    if unbuilt_projects
                    else ""
                ),
            )
        )

    return {"project_specified_capacity_scenario_id": new_subscenario_id}
