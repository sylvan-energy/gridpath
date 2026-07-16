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
Convergence criterion that compares transmission capacity results (min/max
flow limits) between a step's two most recent runs. The iteration is
considered converged for this criterion if the largest change in any
line-period's min_mw or max_mw is within tolerance. Lines present in only
one of the two runs are treated as having zero capacity in the other.

Optional parameters (the "params" dictionary in the config file):

* *capacity_tolerance_mw*: float; the maximum allowed min_mw/max_mw change
  (default 1.0)
"""


def _get_capacities(conn, scenario_id):
    """
    :return: dictionary of {(transmission_line, period): (min_mw, max_mw)}
        with None values converted to 0

    MIN(min_mw)/MAX(max_mw) aggregate across iterations/subproblems/stages,
    where capacity does not vary within a run.
    """
    c = conn.cursor()
    rows = c.execute(
        """
        SELECT transmission_line, period, MIN(min_mw), MAX(max_mw)
        FROM results_transmission_period
        WHERE scenario_id = ?
        GROUP BY transmission_line, period;
        """,
        (scenario_id,),
    ).fetchall()

    return {
        (line, period): (
            min_mw if min_mw is not None else 0.0,
            max_mw if max_mw is not None else 0.0,
        )
        for (line, period, min_mw, max_mw) in rows
    }


def check(conn, current_scenario_id, previous_scenario_id, params):
    """
    Compare transmission capacity results between the current and previous
    scenario and return whether they are within tolerance, plus a
    descriptive message.
    """
    capacity_tolerance_mw = params.get("capacity_tolerance_mw", 1.0)

    current = _get_capacities(conn=conn, scenario_id=current_scenario_id)
    previous = _get_capacities(conn=conn, scenario_id=previous_scenario_id)

    max_change_mw = 0.0
    for key in current.keys() | previous.keys():
        current_min, current_max = current.get(key, (0.0, 0.0))
        previous_min, previous_max = previous.get(key, (0.0, 0.0))
        max_change_mw = max(
            max_change_mw,
            abs(current_min - previous_min),
            abs(current_max - previous_max),
        )

    converged = max_change_mw <= capacity_tolerance_mw

    message = (
        "max transmission min/max capacity change {:.4f} MW "
        "(tolerance {})".format(max_change_mw, capacity_tolerance_mw)
    )

    return converged, message
