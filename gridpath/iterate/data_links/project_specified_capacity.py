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
"""

from gridpath.iterate.common_functions import create_subscenario, get_scenario_row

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

    # Determine the base subscenario to overlay results onto; by default,
    # the one the target is currently using (the override from an earlier
    # cycle if any, otherwise the base scenario's)
    if params.get("no_base_overlay", False):
        base_subscenario_id = None
    elif "base_project_specified_capacity_scenario_id" in params:
        base_subscenario_id = params["base_project_specified_capacity_scenario_id"]
    elif "project_specified_capacity_scenario_id" in target_current_overrides:
        base_subscenario_id = target_current_overrides[
            "project_specified_capacity_scenario_id"
        ]
    else:
        target_row = get_scenario_row(
            conn=conn, scenario_name=target_base_scenario_name
        )
        base_subscenario_id = target_row["project_specified_capacity_scenario_id"]

    # Create the new subscenario
    new_subscenario_id = create_subscenario(
        conn=conn,
        subscenario_table="subscenarios_project_specified_capacity",
        name="{}_cycle{}_from_{}".format(run_name, cycle, source_scenario_name),
        description="Capacities from scenario '{}' created by gridpath_iterate "
        "run '{}', cycle {}.".format(source_scenario_name, run_name, cycle),
    )

    input_columns = [inp for (res, inp) in RESULTS_TO_INPUTS_COLUMNS]

    # Copy the base subscenario's rows first (if any)
    if base_subscenario_id is not None:
        c.execute(
            """
            INSERT INTO inputs_project_specified_capacity
            (project_specified_capacity_scenario_id, project, period,
             specified_capacity_mw, specified_energy_mwh, shaping_capacity_mw,
             hyb_gen_specified_capacity_mw, hyb_stor_specified_capacity_mw,
             specified_stor_capacity_mwh,
             fuel_production_capacity_fuelunitperhour,
             fuel_release_capacity_fuelunitperhour,
             fuel_storage_capacity_fuelunit)
            SELECT ?, project, period,
                specified_capacity_mw, specified_energy_mwh,
                shaping_capacity_mw, hyb_gen_specified_capacity_mw,
                hyb_stor_specified_capacity_mw, specified_stor_capacity_mwh,
                fuel_production_capacity_fuelunitperhour,
                fuel_release_capacity_fuelunitperhour,
                fuel_storage_capacity_fuelunit
            FROM inputs_project_specified_capacity
            WHERE project_specified_capacity_scenario_id = ?;
            """,
            (new_subscenario_id, base_subscenario_id),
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
        SELECT project, period, {}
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

    # Write the results on top of the base rows; REPLACE relies on the
    # table's (subscenario, project, period) primary key
    c.executemany(
        """
        INSERT OR REPLACE INTO inputs_project_specified_capacity
        (project_specified_capacity_scenario_id, project, period, {})
        VALUES (?, ?, ?, {});
        """.format(", ".join(input_columns), ", ".join("?" * len(input_columns))),
        [(new_subscenario_id,) + tuple(row) for row in results],
    )

    if not quiet:
        print(
            "......created project_specified_capacity_scenario_id {} with "
            "capacities for {} project-periods from scenario '{}'".format(
                new_subscenario_id, len(results), source_scenario_name
            )
        )

    return {"project_specified_capacity_scenario_id": new_subscenario_id}
