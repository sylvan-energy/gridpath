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
Convergence criterion that is met when the step's most recent run has total
unserved energy below a pre-specified value. Unlike run-to-run comparison
criteria, this is a threshold on a single run, so it can be met as early as
the first cycle.

Total unserved energy is computed from the load-balance results as
SUM(unserved_energy_mw x number_of_hours_in_timepoint x timepoint_weight)
over all load zones, timepoints, subproblems, and stages, excluding spinup/
lookahead timepoints. If the run has multiple weather/hydro/availability
iterations, the total is by default the average across iterations (i.e. an
expected-unserved-energy-style metric); set the *statistic* parameter to
"max" to require the worst iteration to be below the threshold, or "sum" to
total across all iterations.

Optional parameters (the "params" dictionary in the config file):

* *unserved_energy_threshold_mwh*: float; the criterion is met when the
  total unserved energy is at or below this value (default 0.01, i.e.
  effectively zero while tolerating solver noise)
* *statistic*: "mean" (default), "max", or "sum" across the run's
  weather/hydro/availability iterations
"""

# This criterion evaluates a single run, so the orchestrator can check it
# from the first cycle on (previous_scenario_id will be None)
REQUIRES_PREVIOUS_RUN = False


def get_total_unserved_energy_by_iteration(conn, scenario_id):
    """
    :return: list of total unserved energy in MWh, one value per
        weather/hydro/availability iteration combination
    """
    c = conn.cursor()

    # spinup_or_lookahead is NULL (not 0) in the results when the scenario
    # has no spinup/lookahead timepoints
    rows = c.execute(
        """
        SELECT SUM(unserved_energy_mw * number_of_hours_in_timepoint
                   * timepoint_weight)
        FROM results_system_load_zone_timepoint
        WHERE scenario_id = ?
        AND (spinup_or_lookahead = 0 OR spinup_or_lookahead IS NULL)
        GROUP BY weather_iteration, hydro_iteration, availability_iteration;
        """,
        (scenario_id,),
    ).fetchall()

    return [row[0] if row[0] is not None else 0.0 for row in rows]


def check(conn, current_scenario_id, previous_scenario_id, params):
    """
    Return whether the current run's total unserved energy is at or below
    the threshold, plus a descriptive message.
    """
    threshold_mwh = params.get("unserved_energy_threshold_mwh", 0.01)
    statistic = params.get("statistic", "mean")

    totals = get_total_unserved_energy_by_iteration(
        conn=conn, scenario_id=current_scenario_id
    )
    if not totals:
        raise ValueError(
            "No load-balance results found in "
            "results_system_load_zone_timepoint for scenario_id {}. Was the "
            "run imported into the database?".format(current_scenario_id)
        )

    if statistic == "mean":
        total_mwh = sum(totals) / len(totals)
    elif statistic == "max":
        total_mwh = max(totals)
    elif statistic == "sum":
        total_mwh = sum(totals)
    else:
        raise ValueError(
            "Unknown statistic '{}'; must be 'mean', 'max', or "
            "'sum'.".format(statistic)
        )

    converged = total_mwh <= threshold_mwh

    message = (
        "{} total unserved energy {:.4f} MWh across {} iteration(s) "
        "(threshold {} MWh)".format(statistic, total_mwh, len(totals), threshold_mwh)
    )

    return converged, message
