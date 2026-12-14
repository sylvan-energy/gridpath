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
Data link that passes "stress days" -- days with unserved energy -- from a
source scenario (e.g. a resource-adequacy run) to a target scenario (e.g. a
capacity-expansion run) via a new *temporal_scenario_id*.

The link works as follows:

1. Timepoints with unserved energy above a threshold are identified in the
   source scenario's load-balance results (across all load zones, weather/
   hydro/availability iterations, subproblems, and stages).
2. The flagged timepoints are mapped to the horizons of a chosen balancing
   type (default "day") in the source scenario's temporal structure; each
   such horizon is a "stress day". Days are ranked by their total unserved
   energy (MW x hours, summed over zones and iterations).
3. A new temporal subscenario is created for the target as a full copy of
   the temporal structure the target is currently using (its base temporal
   subscenario, or the one created by this link in an earlier cycle).
4. Each stress day's timepoints (with their durations, months, hours of
   day, etc.) are appended to the copy in the matching target period. Each
   stress day becomes its OWN new horizon under EVERY balancing type in the
   target's temporal structure, i.e. the stress day is operationally
   isolated: storage/hydro must balance within the day, and no existing
   horizon's chronology is disturbed.
5. The pre-existing timepoints' weights in the affected periods are scaled
   down so each period's weighted hours still sum to the number of hours in
   a year (which GridPath validates); the added stress-day timepoints get a
   weight of *stress_day_weight* (days per period-year they represent).

**Timepoint and horizon IDs are preserved from the source.** IDs are the
join keys to every other timepoint- and horizon-indexed input -- load
profiles, variable generator profiles, hydro budgets, etc. -- so the added
timepoints only get data if the target's subscenarios cover those IDs.
This holds naturally when the source and target scenarios draw on the same
underlying input data (e.g. data-toolkit-generated full-year profiles and
the representative-day temporal structures selected from them). The
stress day's horizon ID is likewise preserved for the stress balancing
type (so e.g. daily hydro budgets join); under the target's OTHER
balancing types the day gets a fresh, isolated horizon ID, so
horizon-indexed inputs tied to those balancing types will not cover it.
A day whose IDs already exist in the target is already represented there
and is skipped (or raises, see *skip_days_already_in_target*).

If the source scenario has no unserved energy above the threshold (or all
stress days are skipped), no new subscenario is created and the link returns
no override, so the target keeps the temporal structure it is currently
using.

The initial version supports targets with a single subproblem and a single
stage (the typical capacity-expansion setup) and raises otherwise; the
source may have any subproblem/stage/iteration structure.

Optional parameters (the "params" dictionary in the config file):

* *unserved_energy_threshold_mw*: float; only timepoints with unserved
  energy above this are flagged (default 0)
* *balancing_type*: str; the balancing type in the SOURCE temporal
  structure whose horizons define a "day" (default "day")
* *max_days*: integer; if specified, only the worst max_days stress days
  (by total unserved energy) are added per cycle
* *stress_day_weight*: float; the timepoint weight given to the added
  timepoints, i.e. how many days per period-year each stress day represents
  (default 1.0)
* *boundary*: str; the horizon boundary for the new stress-day horizons
  (default "circular")
* *period_map*: dictionary mapping source periods to target periods, e.g.
  {"2030": 2030}; by default the source period is used directly and must
  exist in the target's periods
* *skip_days_already_in_target*: boolean; if true (the default), a stress
  day is skipped when its timepoint IDs or day-horizon ID already exist in
  the target temporal structure (i.e. the day is already represented,
  possibly added in an earlier cycle -- this prevents re-adding the same
  day every cycle); if false, such a collision raises an error instead
"""

from gridpath.iterate.common_functions import create_subscenario, get_scenario_row

# All tables holding a temporal subscenario's data, in insert (FK) order
TEMPORAL_INPUT_TABLES = [
    "inputs_temporal_iterations",
    "inputs_temporal_subproblems",
    "inputs_temporal_subproblems_stages",
    "inputs_temporal_periods",
    "inputs_temporal_superperiods",
    "inputs_temporal",
    "inputs_temporal_horizons",
    "inputs_temporal_horizon_timepoints_start_end",
    "inputs_temporal_horizon_timepoints",
]


def get_stress_days(
    conn, scenario_id, temporal_scenario_id, balancing_type, threshold_mw
):
    """
    :return: list of (subproblem_id, stage_id, horizon,
        total_unserved_energy) tuples, worst horizon first

    Find the source horizons of the given balancing type that contain
    timepoints with unserved energy above the threshold. Total unserved
    energy (the ranking score) is summed over load zones, iterations, and
    the horizon's flagged timepoints.
    """
    c = conn.cursor()

    return c.execute(
        """
        SELECT hztmp.subproblem_id, hztmp.stage_id, hztmp.horizon,
            SUM(results.unserved_energy_mw
                * results.number_of_hours_in_timepoint) AS unserved_energy
        FROM results_system_load_zone_timepoint results
        JOIN inputs_temporal_horizon_timepoints hztmp
            ON hztmp.temporal_scenario_id = ?
            AND hztmp.subproblem_id = results.subproblem_id
            AND hztmp.stage_id = results.stage_id
            AND hztmp.timepoint = results.timepoint
            AND hztmp.balancing_type_horizon = ?
        WHERE results.scenario_id = ?
        AND results.unserved_energy_mw > ?
        GROUP BY hztmp.subproblem_id, hztmp.stage_id, hztmp.horizon
        ORDER BY unserved_energy DESC;
        """,
        (temporal_scenario_id, balancing_type, scenario_id, threshold_mw),
    ).fetchall()


def get_day_timepoints(
    conn, temporal_scenario_id, subproblem_id, stage_id, balancing_type, horizon
):
    """
    :return: list of dictionaries with the attributes of the (non-spinup/
        lookahead) timepoints of one source horizon, in chronological
        (timepoint ID) order
    """
    c = conn.cursor()

    rows = c.execute(
        """
        SELECT tmp.timepoint, tmp.period, tmp.number_of_hours_in_timepoint,
            tmp.year, tmp.month, tmp.day_of_month, tmp.hour_of_day,
            tmp.timestamp
        FROM inputs_temporal tmp
        JOIN inputs_temporal_horizon_timepoints hztmp
            ON hztmp.temporal_scenario_id = tmp.temporal_scenario_id
            AND hztmp.subproblem_id = tmp.subproblem_id
            AND hztmp.stage_id = tmp.stage_id
            AND hztmp.timepoint = tmp.timepoint
        WHERE tmp.temporal_scenario_id = ?
        AND tmp.subproblem_id = ?
        AND tmp.stage_id = ?
        AND hztmp.balancing_type_horizon = ?
        AND hztmp.horizon = ?
        AND tmp.spinup_or_lookahead = 0
        ORDER BY tmp.timepoint;
        """,
        (temporal_scenario_id, subproblem_id, stage_id, balancing_type, horizon),
    ).fetchall()

    columns = [
        "timepoint",
        "period",
        "number_of_hours_in_timepoint",
        "year",
        "month",
        "day_of_month",
        "hour_of_day",
        "timestamp",
    ]

    return [dict(zip(columns, row)) for row in rows]


def copy_temporal_subscenario(conn, from_temporal_scenario_id, to_temporal_scenario_id):
    """
    Copy all rows of a temporal subscenario across the full family of
    inputs_temporal* tables to a new temporal_scenario_id. Column lists are
    read from the schema so this stays correct if columns are added.
    """
    c = conn.cursor()

    for table in TEMPORAL_INPUT_TABLES:
        columns = [row[1] for row in c.execute("PRAGMA table_info({});".format(table))]
        other_columns = [col for col in columns if col != "temporal_scenario_id"]
        c.execute(
            """
            INSERT INTO {table} (temporal_scenario_id, {columns})
            SELECT ?, {columns}
            FROM {table}
            WHERE temporal_scenario_id = ?;
            """.format(table=table, columns=", ".join(other_columns)),
            (to_temporal_scenario_id, from_temporal_scenario_id),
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
    Create a new temporal subscenario for the target -- its current temporal
    structure plus the source's stress days -- and return the
    scenarios-table override pointing to it. Return no override if there are
    no (new) stress days.
    """
    threshold_mw = params.get("unserved_energy_threshold_mw", 0.0)
    balancing_type = params.get("balancing_type", "day")
    stress_day_weight = params.get("stress_day_weight", 1.0)
    boundary = params.get("boundary", "circular")
    # JSON object keys are strings; periods are integers
    period_map = {
        int(key): int(value) for key, value in params.get("period_map", {}).items()
    }
    skip_existing_days = params.get("skip_days_already_in_target", True)

    c = conn.cursor()

    source_temporal_id = get_scenario_row(
        conn=conn, scenario_name=source_scenario_name
    )["temporal_scenario_id"]
    # The temporal structure the target is currently using: the one this
    # link created in an earlier cycle if any, otherwise the base's
    current_temporal_id = target_current_overrides.get(
        "temporal_scenario_id",
        get_scenario_row(conn=conn, scenario_name=target_base_scenario_name)[
            "temporal_scenario_id"
        ],
    )

    # Find the stress days in the source results
    stress_days = get_stress_days(
        conn=conn,
        scenario_id=source_scenario_id,
        temporal_scenario_id=source_temporal_id,
        balancing_type=balancing_type,
        threshold_mw=threshold_mw,
    )
    if params.get("max_days") is not None:
        stress_days = stress_days[: params["max_days"]]

    if not stress_days:
        if not quiet:
            print(
                "......no timepoints with unserved energy above {} MW in "
                "scenario '{}'; keeping temporal_scenario_id {}".format(
                    threshold_mw, source_scenario_name, current_temporal_id
                )
            )
        return {}

    # The initial version supports single-subproblem, single-stage targets
    target_subproblem_stages = c.execute(
        "SELECT subproblem_id, stage_id FROM inputs_temporal_subproblems_stages "
        "WHERE temporal_scenario_id = ?;",
        (current_temporal_id,),
    ).fetchall()
    if len(target_subproblem_stages) != 1:
        raise ValueError(
            "The 'unserved_energy_to_temporal' data link currently supports "
            "target scenarios with a single subproblem and stage; the "
            "target's temporal_scenario_id {} has subproblem-stages "
            "{}.".format(current_temporal_id, target_subproblem_stages)
        )
    target_subproblem, target_stage = target_subproblem_stages[0]

    target_periods = {
        row[0]
        for row in c.execute(
            "SELECT period FROM inputs_temporal_periods "
            "WHERE temporal_scenario_id = ?;",
            (current_temporal_id,),
        )
    }
    target_balancing_types = [
        row[0]
        for row in c.execute(
            "SELECT DISTINCT balancing_type_horizon FROM inputs_temporal_horizons "
            "WHERE temporal_scenario_id = ? ORDER BY balancing_type_horizon;",
            (current_temporal_id,),
        )
    ]
    used_timepoint_ids = {
        row[0]
        for row in c.execute(
            "SELECT timepoint FROM inputs_temporal WHERE temporal_scenario_id = ?;",
            (current_temporal_id,),
        )
    }
    used_horizons = {
        (row[0], row[1])
        for row in c.execute(
            "SELECT balancing_type_horizon, horizon FROM inputs_temporal_horizons "
            "WHERE temporal_scenario_id = ?;",
            (current_temporal_id,),
        )
    }
    next_fallback_horizon = max(horizon for (bt, horizon) in used_horizons) + 1

    # Gather each stress day's timepoints and decide what to add
    days_to_add = []
    for subproblem_id, stage_id, horizon, unserved_energy in stress_days:
        day_timepoints = get_day_timepoints(
            conn=conn,
            temporal_scenario_id=source_temporal_id,
            subproblem_id=subproblem_id,
            stage_id=stage_id,
            balancing_type=balancing_type,
            horizon=horizon,
        )

        source_periods = {tmp["period"] for tmp in day_timepoints}
        if len(source_periods) != 1:
            raise ValueError(
                "Source horizon {} of balancing type '{}' spans multiple "
                "periods {}; a stress day must belong to a single "
                "period.".format(horizon, balancing_type, source_periods)
            )
        target_period = period_map.get(min(source_periods), min(source_periods))
        if target_period not in target_periods:
            raise ValueError(
                "Stress days from source period {} map to period {}, which "
                "is not in the target's periods {}. Use the 'period_map' "
                "parameter to direct them to a target period.".format(
                    min(source_periods), target_period, sorted(target_periods)
                )
            )

        # Source timepoint and horizon IDs are PRESERVED: they are the join
        # keys to every other timepoint-/horizon-indexed input (load
        # profiles, variable generator profiles, hydro budgets, ...), so
        # remapping them would orphan the added timepoints from their data.
        # A day whose timepoints (or day-horizon ID) already exist in the
        # target is therefore already represented there and is skipped (or
        # errors, if skipping is turned off).
        if (
            any(tmp["timepoint"] in used_timepoint_ids for tmp in day_timepoints)
            or (balancing_type, horizon) in used_horizons
        ):
            if skip_existing_days:
                if not quiet:
                    print(
                        "......skipping stress day (source subproblem {}, "
                        "horizon {}): its timepoints or horizon ID are "
                        "already in the target temporal structure".format(
                            subproblem_id, horizon
                        )
                    )
                continue
            else:
                raise ValueError(
                    "Stress day (source subproblem {}, horizon {}) collides "
                    "with timepoint/horizon IDs already in the target "
                    "temporal structure. Timepoint and horizon IDs are "
                    "preserved because they key all other timepoint- and "
                    "horizon-indexed inputs; a colliding day cannot be "
                    "added. Leave 'skip_days_already_in_target' at its "
                    "default (true) to skip such days.".format(subproblem_id, horizon)
                )
        new_ids = [tmp["timepoint"] for tmp in day_timepoints]
        used_timepoint_ids.update(new_ids)

        # The stress day keeps its source horizon ID under every balancing
        # type where that ID is free (it always is for the stress balancing
        # type, per the collision check above); a fresh ID is used for any
        # other balancing type where it is taken. Only the stress balancing
        # type's horizon ID carries data (e.g. hydro budgets), so the
        # fallback IDs are inconsequential.
        horizon_by_balancing_type = {}
        for bt in target_balancing_types:
            if (bt, horizon) not in used_horizons:
                horizon_by_balancing_type[bt] = horizon
            else:
                horizon_by_balancing_type[bt] = next_fallback_horizon
                next_fallback_horizon += 1
        used_horizons.update((bt, hrz) for bt, hrz in horizon_by_balancing_type.items())

        days_to_add.append(
            {
                "source_subproblem": subproblem_id,
                "source_horizon": horizon,
                "unserved_energy": unserved_energy,
                "target_period": target_period,
                "timepoints": day_timepoints,
                "new_timepoint_ids": new_ids,
                "horizon_by_balancing_type": horizon_by_balancing_type,
            }
        )

    if not days_to_add:
        if not quiet:
            print(
                "......all stress days already in the target temporal "
                "structure; keeping temporal_scenario_id {}".format(current_temporal_id)
            )
        return {}

    # Create the new subscenario and copy the current temporal structure
    new_temporal_id = create_subscenario(
        conn=conn,
        subscenario_table="subscenarios_temporal",
        name="{}_cycle{}_from_{}".format(run_name, cycle, source_scenario_name),
        description="Temporal subscenario {} plus {} stress day(s) with "
        "unserved energy from scenario '{}', created by gridpath_iterate "
        "run '{}', cycle {}.".format(
            current_temporal_id,
            len(days_to_add),
            source_scenario_name,
            run_name,
            cycle,
        ),
    )
    copy_temporal_subscenario(
        conn=conn,
        from_temporal_scenario_id=current_temporal_id,
        to_temporal_scenario_id=new_temporal_id,
    )

    # Scale down the copied timepoints' weights so each affected period's
    # weighted hours stay at the number of hours in a year (GridPath
    # validates this); do this BEFORE inserting the stress-day timepoints
    added_weighted_hours_by_period = {}
    for day in days_to_add:
        added_weighted_hours_by_period[
            day["target_period"]
        ] = added_weighted_hours_by_period.get(
            day["target_period"], 0.0
        ) + stress_day_weight * sum(
            tmp["number_of_hours_in_timepoint"] for tmp in day["timepoints"]
        )

    for period, added_weighted_hours in added_weighted_hours_by_period.items():
        period_weighted_hours = c.execute(
            """
            SELECT SUM(timepoint_weight * number_of_hours_in_timepoint)
            FROM inputs_temporal
            WHERE temporal_scenario_id = ? AND period = ?
            AND spinup_or_lookahead = 0;
            """,
            (new_temporal_id, period),
        ).fetchone()[0]
        if added_weighted_hours >= period_weighted_hours:
            raise ValueError(
                "The stress days added to period {} represent {} weighted "
                "hours, which is not less than the period's total of {}; "
                "reduce 'stress_day_weight' or 'max_days'.".format(
                    period, added_weighted_hours, period_weighted_hours
                )
            )
        c.execute(
            """
            UPDATE inputs_temporal
            SET timepoint_weight = timepoint_weight * ?
            WHERE temporal_scenario_id = ? AND period = ?
            AND spinup_or_lookahead = 0;
            """,
            (
                (period_weighted_hours - added_weighted_hours) / period_weighted_hours,
                new_temporal_id,
                period,
            ),
        )

    # Append the stress days: timepoints, plus one new horizon per day under
    # every balancing type in the target structure (the day is operationally
    # isolated -- no existing horizon's chronology changes)
    for day in days_to_add:
        c.executemany(
            """
            INSERT INTO inputs_temporal
            (temporal_scenario_id, subproblem_id, stage_id, timepoint,
             period, number_of_hours_in_timepoint, timepoint_weight,
             previous_stage_timepoint_map, spinup_or_lookahead,
             linked_timepoint, year, month, day_of_month, hour_of_day,
             timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?, NULL, 0, NULL, ?, ?, ?, ?, ?);
            """,
            [
                (
                    new_temporal_id,
                    target_subproblem,
                    target_stage,
                    new_id,
                    day["target_period"],
                    tmp["number_of_hours_in_timepoint"],
                    stress_day_weight,
                    tmp["year"],
                    tmp["month"],
                    tmp["day_of_month"],
                    tmp["hour_of_day"],
                    tmp["timestamp"],
                )
                for new_id, tmp in zip(day["new_timepoint_ids"], day["timepoints"])
            ],
        )
        c.executemany(
            """
            INSERT INTO inputs_temporal_horizons
            (temporal_scenario_id, balancing_type_horizon, horizon, boundary)
            VALUES (?, ?, ?, ?);
            """,
            [
                (new_temporal_id, bt, day["horizon_by_balancing_type"][bt], boundary)
                for bt in target_balancing_types
            ],
        )
        c.executemany(
            """
            INSERT INTO inputs_temporal_horizon_timepoints
            (temporal_scenario_id, subproblem_id, stage_id, timepoint,
             balancing_type_horizon, horizon)
            VALUES (?, ?, ?, ?, ?, ?);
            """,
            [
                (
                    new_temporal_id,
                    target_subproblem,
                    target_stage,
                    new_id,
                    bt,
                    day["horizon_by_balancing_type"][bt],
                )
                for bt in target_balancing_types
                for new_id in day["new_timepoint_ids"]
            ],
        )
        c.executemany(
            """
            INSERT INTO inputs_temporal_horizon_timepoints_start_end
            (temporal_scenario_id, stage_id, balancing_type_horizon, horizon,
             tmp_start, tmp_start_spinup_or_lookahead, tmp_end,
             tmp_end_spinup_or_lookahead)
            VALUES (?, ?, ?, ?, ?, 0, ?, 0);
            """,
            [
                (
                    new_temporal_id,
                    target_stage,
                    bt,
                    day["horizon_by_balancing_type"][bt],
                    day["new_timepoint_ids"][0],
                    day["new_timepoint_ids"][-1],
                )
                for bt in target_balancing_types
            ],
        )

    if not quiet:
        print(
            "......created temporal_scenario_id {}: temporal_scenario_id {} "
            "plus {} stress day(s) from scenario '{}' (worst day: {:.4f} "
            "MWh unserved)".format(
                new_temporal_id,
                current_temporal_id,
                len(days_to_add),
                source_scenario_name,
                days_to_add[0]["unserved_energy"],
            )
        )

    return {"temporal_scenario_id": new_temporal_id}
