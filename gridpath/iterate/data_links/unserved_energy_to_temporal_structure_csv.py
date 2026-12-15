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
Data link that makes the target scenario re-run ONLY the conditions --
weather/hydro/availability iteration and subproblem combinations -- in which
the source scenario had unserved energy, via *gridpath_run_e2e*'s
--temporal_structure_csv_overwrite functionality.

Unlike the subscenario-creating links, this link does not modify the target
scenario's definition at all: the target keeps its temporal_scenario_id
(which must be the same as the source's -- the conditions in the CSV are
identified within that structure). Instead, the link writes a
temporal-structure CSV listing only the flagged conditions (columns
weather_iteration, hydro_iteration, availability_iteration, subproblem,
stage -- the format gridpath.auxiliary.scenario_chars.
get_scenario_structure_from_csv reads) and passes::

    --temporal_structure_csv_overwrite --temporal_structure_csv_path <file>

to the target's next gridpath_run_e2e call via the E2E_ARGUMENTS_KEY
mechanism. gridpath_get_inputs then writes inputs only for those conditions
and the run solves/imports only them. All stages of a flagged subproblem are
included (from the source's temporal structure), since stages within a
subproblem chain into each other.

If the source scenario has no unserved energy above the threshold, there is
nothing to re-run and the link returns the SKIP_NEXT_RUN_KEY signal, so the
target step's next run is skipped entirely.

The typical setup is a one-cycle, two-step config (base run, then the
conditions-only run)::

    {
      "run_name": "ue_conditions",
      "max_cycles": 1,
      "e2e_arguments": ["--scenario_location", "../scenarios"],
      "steps": [
        {
          "name": "base",
          "base_scenario": "ra_base",
          "data_links": [
            {
              "type": "unserved_energy_to_temporal_structure_csv",
              "to_step": "conditions_rerun",
              "params": {}
            }
          ]
        },
        {
          "name": "conditions_rerun",
          "base_scenario": "ra_conditions_base",
          "data_links": []
        }
      ]
    }

where 'ra_conditions_base' is a scenario already set up with the same
temporal_scenario_id as 'ra_base' (it may differ in other ways, e.g. finer
operational detail). The CSV file is written next to the database by
default and named <run_name>_cycle<cycle>_from_<source scenario>_
temporal_structure.csv.

Optional parameters (the "params" dictionary in the config file):

* *unserved_energy_threshold_mw*: float; only timepoints with unserved
  energy above this are flagged (default 0)
* *csv_directory*: str; directory to write the temporal-structure CSV to
  (default: the database's directory)
* *skip_temporal_match_check*: boolean; the link errors if the target is
  not using the same temporal_scenario_id as the source, since the CSV's
  conditions are only meaningful within the same structure -- set to true
  to bypass the check if you know the structures are compatible
"""

import csv
import os

from gridpath.iterate.common_functions import (
    get_database_directory,
    get_run_subscenario_name,
    get_scenario_row,
)
from gridpath.iterate.data_links import E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY

CSV_COLUMNS = [
    "weather_iteration",
    "hydro_iteration",
    "availability_iteration",
    "subproblem",
    "stage",
]


def get_unserved_energy_conditions(conn, scenario_id, threshold_mw):
    """
    :return: list of distinct (weather_iteration, hydro_iteration,
        availability_iteration, subproblem_id) tuples with unserved energy
        above the threshold in the scenario's load-balance results

    Conditions are distinct across load zones, timepoints, and stages.
    """
    c = conn.cursor()

    return c.execute(
        """
        SELECT DISTINCT weather_iteration, hydro_iteration,
            availability_iteration, subproblem_id
        FROM results_system_load_zone_timepoint
        WHERE scenario_id = ?
        AND unserved_energy_mw > ?
        ORDER BY weather_iteration, hydro_iteration, availability_iteration,
            subproblem_id;
        """,
        (scenario_id, threshold_mw),
    ).fetchall()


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
    Write the temporal-structure CSV with the source's unserved-energy
    conditions and return the e2e-argument override pointing the target's
    next run at it (or the skip signal if there are no such conditions).
    """
    threshold_mw = params.get("unserved_energy_threshold_mw", 0.0)

    source_temporal_id = get_scenario_row(
        conn=conn, scenario_name=source_scenario_name
    )["temporal_scenario_id"]

    # The CSV's conditions are identified within the source's temporal
    # structure, so the target must be using the same one
    if not params.get("skip_temporal_match_check", False):
        target_temporal_id = target_current_overrides.get(
            "temporal_scenario_id",
            get_scenario_row(conn=conn, scenario_name=target_base_scenario_name)[
                "temporal_scenario_id"
            ],
        )
        if target_temporal_id != source_temporal_id:
            raise ValueError(
                "The 'unserved_energy_to_temporal_structure_csv' data link "
                "requires the target to use the same temporal_scenario_id "
                "as the source (source '{}' uses {}, target '{}' uses {}), "
                "since the conditions in the CSV are identified within that "
                "structure. Set the 'skip_temporal_match_check' parameter "
                "to true to bypass this check.".format(
                    source_scenario_name,
                    source_temporal_id,
                    target_base_scenario_name,
                    target_temporal_id,
                )
            )

    conditions = get_unserved_energy_conditions(
        conn=conn, scenario_id=source_scenario_id, threshold_mw=threshold_mw
    )

    if not conditions:
        if not quiet:
            print(
                "......no conditions with unserved energy above {} MW in "
                "scenario '{}'; the next run of the target step will be "
                "skipped".format(threshold_mw, source_scenario_name)
            )
        return {SKIP_NEXT_RUN_KEY: True}

    # All stages of a flagged subproblem are run (stages chain into each
    # other within a subproblem)
    stages_by_subproblem = {}
    for subproblem_id, stage_id in conn.execute(
        "SELECT subproblem_id, stage_id FROM inputs_temporal_subproblems_stages "
        "WHERE temporal_scenario_id = ? ORDER BY subproblem_id, stage_id;",
        (source_temporal_id,),
    ):
        stages_by_subproblem.setdefault(subproblem_id, []).append(stage_id)

    missing = {
        subproblem_id
        for (_, _, _, subproblem_id) in conditions
        if subproblem_id not in stages_by_subproblem
    }
    if missing:
        raise ValueError(
            "Subproblem(s) {} appear in scenario '{}''s results but not in "
            "its temporal structure (temporal_scenario_id {}) -- cannot "
            "determine their stages.".format(
                sorted(missing), source_scenario_name, source_temporal_id
            )
        )

    csv_directory = params.get("csv_directory")
    if csv_directory is None:
        csv_directory = get_database_directory(conn=conn)
    csv_path = os.path.join(
        csv_directory,
        "{}_temporal_structure.csv".format(
            get_run_subscenario_name(
                run_name=run_name,
                cycle=cycle,
                source_scenario_name=source_scenario_name,
            )
        ),
    )

    with open(csv_path, "w", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(CSV_COLUMNS)
        for weather, hydro, availability, subproblem_id in conditions:
            for stage_id in stages_by_subproblem[subproblem_id]:
                writer.writerow([weather, hydro, availability, subproblem_id, stage_id])

    if not quiet:
        print(
            "......{} condition(s) with unserved energy in scenario '{}'; "
            "the target step's next run will run only these (temporal "
            "structure CSV: {})".format(len(conditions), source_scenario_name, csv_path)
        )

    return {
        E2E_ARGUMENTS_KEY: [
            "--temporal_structure_csv_overwrite",
            "--temporal_structure_csv_path",
            csv_path,
        ]
    }
