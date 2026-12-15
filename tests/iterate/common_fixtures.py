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
Shared fixtures for the gridpath.iterate unit tests: an in-memory database
built from the real db_schema.sql (so the tests can't drift from the
schema), plus terse helpers for inserting the scenarios, temporal
structures, and results rows the iterate modules read.
"""

import os
import sqlite3

with open(
    os.path.join(os.path.dirname(__file__), "..", "..", "db", "db_schema.sql"), "r"
) as _schema_file:
    DB_SCHEMA = _schema_file.read()


def build_schema_db():
    """
    :return: an in-memory database connection with the full GridPath schema
    """
    conn = sqlite3.connect(":memory:")
    conn.executescript(DB_SCHEMA)

    return conn


def add_scenario(conn, scenario_name, **columns):
    """
    Insert a scenarios-table row with the given columns and return its
    scenario_id.
    """
    column_names = ["scenario_name"] + list(columns.keys())
    conn.execute(
        "INSERT INTO scenarios ({}) VALUES ({});".format(
            ", ".join(column_names), ", ".join("?" * len(column_names))
        ),
        (scenario_name, *columns.values()),
    )

    return conn.execute(
        "SELECT scenario_id FROM scenarios WHERE scenario_name = ?;",
        (scenario_name,),
    ).fetchone()[0]


def add_temporal_structure(
    conn,
    temporal_scenario_id,
    period=2020,
    days=((1, (101, 102)), (2, (201, 202))),
    balancing_types=("day",),
):
    """
    Insert a minimal single-subproblem, single-stage temporal subscenario:
    hourly timepoints grouped into the given (horizon_id, timepoint_ids)
    "days", each day a circular horizon under every given balancing type,
    with weights summing to 8760 for the period.
    """
    c = conn.cursor()
    c.execute(
        "INSERT INTO subscenarios_temporal (temporal_scenario_id, name) "
        "VALUES (?, ?);",
        (temporal_scenario_id, "test_temporal_{}".format(temporal_scenario_id)),
    )
    c.execute(
        "INSERT INTO inputs_temporal_subproblems VALUES (?, 1);",
        (temporal_scenario_id,),
    )
    c.execute(
        "INSERT INTO inputs_temporal_subproblems_stages VALUES (?, 1, 1);",
        (temporal_scenario_id,),
    )
    c.execute(
        "INSERT INTO inputs_temporal_periods "
        "(temporal_scenario_id, period, discount_factor, period_start_year, "
        "period_end_year) VALUES (?, ?, 1.0, ?, ?);",
        (temporal_scenario_id, period, period, period + 1),
    )

    n_timepoints = sum(len(timepoints) for (horizon, timepoints) in days)
    timepoint_weight = 8760.0 / n_timepoints

    for horizon, timepoints in days:
        for balancing_type in balancing_types:
            c.execute(
                "INSERT INTO inputs_temporal_horizons "
                "(temporal_scenario_id, balancing_type_horizon, horizon, "
                "boundary) VALUES (?, ?, ?, 'circular');",
                (temporal_scenario_id, balancing_type, horizon),
            )
        for hour, timepoint in enumerate(timepoints, start=1):
            c.execute(
                "INSERT INTO inputs_temporal "
                "(temporal_scenario_id, subproblem_id, stage_id, timepoint, "
                "period, number_of_hours_in_timepoint, timepoint_weight, "
                "spinup_or_lookahead, month, hour_of_day) "
                "VALUES (?, 1, 1, ?, ?, 1, ?, 0, 1, ?);",
                (temporal_scenario_id, timepoint, period, timepoint_weight, hour),
            )
            for balancing_type in balancing_types:
                c.execute(
                    "INSERT INTO inputs_temporal_horizon_timepoints "
                    "(temporal_scenario_id, subproblem_id, stage_id, "
                    "timepoint, balancing_type_horizon, horizon) "
                    "VALUES (?, 1, 1, ?, ?, ?);",
                    (temporal_scenario_id, timepoint, balancing_type, horizon),
                )
    conn.commit()


def add_project_period_result(
    conn,
    scenario_id,
    project,
    period,
    capacity_mw,
    stor_energy_capacity_mwh=None,
    capacity_type="gen_spec",
    subproblem_id=1,
    stage_id=1,
):
    """
    Insert a results_project_period row (iterations 0, other capacity
    dimensions NULL).
    """
    conn.execute(
        "INSERT INTO results_project_period "
        "(scenario_id, project, period, weather_iteration, hydro_iteration, "
        "availability_iteration, subproblem_id, stage_id, capacity_type, "
        "capacity_mw, stor_energy_capacity_mwh) "
        "VALUES (?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?);",
        (
            scenario_id,
            project,
            period,
            subproblem_id,
            stage_id,
            capacity_type,
            capacity_mw,
            stor_energy_capacity_mwh,
        ),
    )


def add_transmission_period_result(
    conn,
    scenario_id,
    transmission_line,
    period,
    min_mw,
    max_mw,
    tx_capacity_type="tx_spec",
    subproblem_id=1,
    stage_id=1,
):
    """
    Insert a results_transmission_period row (iterations 0).
    """
    conn.execute(
        "INSERT INTO results_transmission_period "
        "(scenario_id, transmission_line, period, weather_iteration, "
        "hydro_iteration, availability_iteration, subproblem_id, stage_id, "
        "tx_capacity_type, min_mw, max_mw) "
        "VALUES (?, ?, ?, 0, 0, 0, ?, ?, ?, ?, ?);",
        (
            scenario_id,
            transmission_line,
            period,
            subproblem_id,
            stage_id,
            tx_capacity_type,
            min_mw,
            max_mw,
        ),
    )


def add_load_balance_result(
    conn,
    scenario_id,
    timepoint,
    unserved_energy_mw,
    load_zone="Zone1",
    subproblem_id=1,
    stage_id=1,
    weather_iteration=0,
    hydro_iteration=0,
    availability_iteration=0,
    number_of_hours_in_timepoint=1,
    timepoint_weight=1.0,
    spinup_or_lookahead=None,
):
    """
    Insert a results_system_load_zone_timepoint row. Note
    spinup_or_lookahead defaults to None (NULL), matching what the results
    import writes for scenarios without spinup/lookahead timepoints.
    """
    conn.execute(
        "INSERT INTO results_system_load_zone_timepoint "
        "(scenario_id, load_zone, timepoint, weather_iteration, "
        "hydro_iteration, availability_iteration, subproblem_id, stage_id, "
        "number_of_hours_in_timepoint, timepoint_weight, "
        "spinup_or_lookahead, unserved_energy_mw) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
        (
            scenario_id,
            load_zone,
            timepoint,
            weather_iteration,
            hydro_iteration,
            availability_iteration,
            subproblem_id,
            stage_id,
            number_of_hours_in_timepoint,
            timepoint_weight,
            spinup_or_lookahead,
            unserved_energy_mw,
        ),
    )
