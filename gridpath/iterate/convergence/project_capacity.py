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
Convergence criterion that compares project capacity results between a
step's two most recent runs. The iteration is considered converged for this
criterion if the largest change in any project-period's power capacity
(capacity_mw) and storage energy capacity (stor_energy_capacity_mwh) is
within tolerance. Projects present in only one of the two runs are treated
as having zero capacity in the other.

Optional parameters (the "params" dictionary in the config file):

* *capacity_tolerance_mw*: float; the maximum allowed capacity_mw change
  (default 1.0)
* *energy_tolerance_mwh*: float; the maximum allowed
  stor_energy_capacity_mwh change (default: same as capacity_tolerance_mw)
"""


def _get_capacities(conn, scenario_id):
    """
    :return: dictionary of {(project, period): (capacity_mw,
        stor_energy_capacity_mwh)} with None values converted to 0

    MAX() aggregates across iterations/subproblems/stages, where capacity
    does not vary within a run.
    """
    c = conn.cursor()
    rows = c.execute(
        """
        SELECT project, period, MAX(capacity_mw), MAX(stor_energy_capacity_mwh)
        FROM results_project_period
        WHERE scenario_id = ?
        GROUP BY project, period;
        """,
        (scenario_id,),
    ).fetchall()

    return {
        (project, period): (
            capacity_mw if capacity_mw is not None else 0.0,
            energy_mwh if energy_mwh is not None else 0.0,
        )
        for (project, period, capacity_mw, energy_mwh) in rows
    }


def check(conn, current_scenario_id, previous_scenario_id, params):
    """
    Compare capacity results between the current and previous scenario and
    return whether they are within tolerance, plus a descriptive message.
    """
    capacity_tolerance_mw = params.get("capacity_tolerance_mw", 1.0)
    energy_tolerance_mwh = params.get("energy_tolerance_mwh", capacity_tolerance_mw)

    current = _get_capacities(conn=conn, scenario_id=current_scenario_id)
    previous = _get_capacities(conn=conn, scenario_id=previous_scenario_id)

    max_capacity_change_mw = 0.0
    max_energy_change_mwh = 0.0
    for key in current.keys() | previous.keys():
        current_mw, current_mwh = current.get(key, (0.0, 0.0))
        previous_mw, previous_mwh = previous.get(key, (0.0, 0.0))
        max_capacity_change_mw = max(
            max_capacity_change_mw, abs(current_mw - previous_mw)
        )
        max_energy_change_mwh = max(
            max_energy_change_mwh, abs(current_mwh - previous_mwh)
        )

    converged = (
        max_capacity_change_mw <= capacity_tolerance_mw
        and max_energy_change_mwh <= energy_tolerance_mwh
    )

    message = (
        "max capacity change {:.4f} MW (tolerance {}), max storage energy "
        "capacity change {:.4f} MWh (tolerance {})".format(
            max_capacity_change_mw,
            capacity_tolerance_mw,
            max_energy_change_mwh,
            energy_tolerance_mwh,
        )
    )

    return converged, message
