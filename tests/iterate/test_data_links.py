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

import csv
import os
import tempfile
import unittest

from gridpath.iterate.data_links import (
    E2E_ARGUMENTS_KEY,
    SKIP_NEXT_RUN_KEY,
    project_specified_capacity,
    transmission_specified_capacity,
    unserved_energy_to_temporal,
    unserved_energy_to_temporal_structure_csv,
)
from tests.iterate.common_fixtures import (
    add_load_balance_result,
    add_project_period_result,
    add_scenario,
    add_temporal_structure,
    add_transmission_period_result,
    build_schema_db,
)


def apply_link(link_module, conn, params=None, overrides=None):
    """
    Call a data link with this file's standard source/target scenario names
    and return its scenarios-table overrides.
    """
    source_id = conn.execute(
        "SELECT scenario_id FROM scenarios WHERE scenario_name = 'source';"
    ).fetchone()[0]

    return link_module.apply(
        conn=conn,
        source_scenario_id=source_id,
        source_scenario_name="source",
        target_base_scenario_name="target",
        target_current_overrides={} if overrides is None else overrides,
        run_name="testrun",
        cycle=1,
        params={} if params is None else params,
        quiet=True,
    )


class TestProjectSpecifiedCapacityLink(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()
        self.source_id = add_scenario(self.conn, "source")
        add_scenario(self.conn, "target", project_specified_capacity_scenario_id=1)
        # Base subscenario 1: one project the source does not model, plus a
        # stale value for Gas that the results must replace
        self.conn.execute(
            "INSERT INTO subscenarios_project_specified_capacity "
            "(project_specified_capacity_scenario_id, name) VALUES (1, 'base');"
        )
        self.conn.executemany(
            "INSERT INTO inputs_project_specified_capacity "
            "(project_specified_capacity_scenario_id, project, period, "
            "specified_capacity_mw) VALUES (1, ?, 2020, ?);",
            [("LegacyHydro", 25.0), ("Gas", 1.0)],
        )
        # Source results: Gas across two stages (MAX-aggregated), a
        # new-build project, and a storage project with energy capacity
        add_project_period_result(
            self.conn, self.source_id, "Gas", 2020, 10.0, stage_id=1
        )
        add_project_period_result(
            self.conn, self.source_id, "Gas", 2020, 10.0, stage_id=2
        )
        add_project_period_result(
            self.conn,
            self.source_id,
            "Gas_new",
            2020,
            30.0,
            capacity_type="gen_new_lin",
        )
        add_project_period_result(
            self.conn,
            self.source_id,
            "Battery",
            2020,
            6.0,
            stor_energy_capacity_mwh=24.0,
            capacity_type="stor_new_lin",
        )

    def tearDown(self):
        self.conn.close()

    def get_inputs(self, subscenario_id):
        return {
            (project, period): (capacity_mw, stor_mwh)
            for project, period, capacity_mw, stor_mwh in self.conn.execute(
                "SELECT project, period, specified_capacity_mw, "
                "specified_stor_capacity_mwh "
                "FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (subscenario_id,),
            )
        }

    def test_results_overlaid_on_target_base(self):
        overrides = apply_link(project_specified_capacity, self.conn)
        self.assertEqual(
            list(overrides.keys()), ["project_specified_capacity_scenario_id"]
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        # Base-only project preserved; Gas replaced by the results value;
        # results-only projects added
        self.assertEqual(inputs[("LegacyHydro", 2020)], (25.0, None))
        self.assertEqual(inputs[("Gas", 2020)], (10.0, None))
        self.assertEqual(inputs[("Gas_new", 2020)], (30.0, None))
        self.assertEqual(inputs[("Battery", 2020)], (6.0, 24.0))

    def test_capacity_types_filter(self):
        overrides = apply_link(
            project_specified_capacity,
            self.conn,
            params={"capacity_types": ["gen_new_lin", "stor_new_lin"]},
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        # Gas is spec-type in the results, so its base value survives
        self.assertEqual(inputs[("Gas", 2020)], (1.0, None))
        self.assertEqual(inputs[("Gas_new", 2020)], (30.0, None))

    def test_no_base_overlay(self):
        overrides = apply_link(
            project_specified_capacity, self.conn, params={"no_base_overlay": True}
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        self.assertNotIn(("LegacyHydro", 2020), inputs)
        self.assertEqual(inputs[("Gas", 2020)], (10.0, None))

    def test_current_override_used_as_overlay_base(self):
        # A subscenario "created in an earlier cycle" with a project the
        # base subscenario does not have
        self.conn.execute(
            "INSERT INTO subscenarios_project_specified_capacity "
            "(project_specified_capacity_scenario_id, name) VALUES (50, 'c1');"
        )
        self.conn.execute(
            "INSERT INTO inputs_project_specified_capacity "
            "(project_specified_capacity_scenario_id, project, period, "
            "specified_capacity_mw) VALUES (50, 'FromCycle1', 2020, 5.0);"
        )
        overrides = apply_link(
            project_specified_capacity,
            self.conn,
            overrides={"project_specified_capacity_scenario_id": 50},
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        self.assertIn(("FromCycle1", 2020), inputs)
        self.assertNotIn(("LegacyHydro", 2020), inputs)

    def test_no_results_raises(self):
        self.conn.execute("DELETE FROM results_project_period;")
        with self.assertRaisesRegex(ValueError, "No capacity results"):
            apply_link(project_specified_capacity, self.conn)

    def test_period_zero_base_rows(self):
        # Base rows for "all periods" (period 0): one for a project the
        # source does not model, one (with a shaping capacity) for a
        # project it does
        self.conn.executemany(
            "INSERT INTO inputs_project_specified_capacity "
            "(project_specified_capacity_scenario_id, project, period, "
            "specified_capacity_mw, shaping_capacity_mw) VALUES (1, ?, 0, ?, ?);",
            [("LegacyNuclear", 40.0, None), ("Battery", 2.0, 3.0)],
        )
        overrides = apply_link(project_specified_capacity, self.conn)
        new_id = overrides["project_specified_capacity_scenario_id"]
        inputs = self.get_inputs(new_id)
        # Kept as is for the project without results
        self.assertEqual(inputs[("LegacyNuclear", 0)], (40.0, None))
        # Dropped for the project with results: a project may not mix
        # period 0 and explicit rows
        self.assertNotIn(("Battery", 0), inputs)
        self.assertEqual(inputs[("Battery", 2020)], (6.0, 24.0))
        # No project mixes period 0 and explicit rows
        mixed = self.conn.execute(
            "SELECT project FROM inputs_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ? "
            "GROUP BY project HAVING MIN(period) = 0 AND MAX(period) != 0;",
            (new_id,),
        ).fetchall()
        self.assertEqual(mixed, [])
        # The shaping capacity, which the results do not have, carries over
        # from the replaced (here period 0) base row
        self.assertEqual(
            self.conn.execute(
                "SELECT shaping_capacity_mw "
                "FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ? "
                "AND project = 'Battery' AND period = 2020;",
                (new_id,),
            ).fetchone()[0],
            3.0,
        )

    def test_shaping_capacity_carried_over_from_explicit_base_row(self):
        self.conn.execute(
            "UPDATE inputs_project_specified_capacity "
            "SET shaping_capacity_mw = 7.0 WHERE project = 'Gas';"
        )
        overrides = apply_link(project_specified_capacity, self.conn)
        self.assertEqual(
            self.conn.execute(
                "SELECT specified_capacity_mw, shaping_capacity_mw "
                "FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ? "
                "AND project = 'Gas' AND period = 2020;",
                (overrides["project_specified_capacity_scenario_id"],),
            ).fetchone(),
            (10.0, 7.0),
        )

    def test_period_map(self):
        # One source period to another target period
        overrides = apply_link(
            project_specified_capacity, self.conn, params={"period_map": {"2020": 2022}}
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        self.assertEqual(inputs[("Gas_new", 2022)], (30.0, None))
        self.assertNotIn(("Gas_new", 2020), inputs)
        # Explicit base rows of other periods are kept
        self.assertEqual(inputs[("Gas", 2020)], (1.0, None))
        self.assertEqual(inputs[("Gas", 2022)], (10.0, None))

        # One source period to several target periods
        overrides = apply_link(
            project_specified_capacity,
            self.conn,
            params={"period_map": {"2020": [2021, 2022]}},
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        self.assertEqual(inputs[("Battery", 2021)], (6.0, 24.0))
        self.assertEqual(inputs[("Battery", 2022)], (6.0, 24.0))

    def test_period_map_precedence_and_collision(self):
        add_project_period_result(self.conn, self.source_id, "Gas", 2030, 12.0)
        add_project_period_result(self.conn, self.source_id, "Gas", 2040, 14.0)
        # A mapped source period takes precedence over the unmapped source
        # period of the same number: 2020 gets the 2030 results
        overrides = apply_link(
            project_specified_capacity, self.conn, params={"period_map": {"2030": 2020}}
        )
        inputs = self.get_inputs(overrides["project_specified_capacity_scenario_id"])
        self.assertEqual(inputs[("Gas", 2020)], (12.0, None))
        self.assertEqual(inputs[("Gas", 2040)], (14.0, None))
        self.assertNotIn(("Gas", 2030), inputs)

        # Two mapped source periods to one target period is an error
        subscenarios_before = self.conn.execute(
            "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "one source period only"):
            apply_link(
                project_specified_capacity,
                self.conn,
                params={"period_map": {"2030": 2020, "2040": 2020}},
            )
        # Nothing is left behind by the failed link
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
            ).fetchone()[0],
            subscenarios_before,
        )


class TestTransmissionSpecifiedCapacityLink(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()
        self.source_id = add_scenario(self.conn, "source")
        add_scenario(self.conn, "target", transmission_specified_capacity_scenario_id=1)
        self.conn.execute(
            "INSERT INTO subscenarios_transmission_specified_capacity "
            "(transmission_specified_capacity_scenario_id, name) "
            "VALUES (1, 'base');"
        )
        self.conn.execute(
            "INSERT INTO inputs_transmission_specified_capacity "
            "(transmission_specified_capacity_scenario_id, transmission_line, "
            "period, min_mw, max_mw, fixed_cost_per_mw_yr) "
            "VALUES (1, 'Tx_legacy', 2020, -10.0, 10.0, 2.0);"
        )
        add_transmission_period_result(
            self.conn,
            self.source_id,
            "Tx_new",
            2020,
            -31.5,
            31.5,
            tx_capacity_type="tx_new_lin",
        )

    def tearDown(self):
        self.conn.close()

    def get_inputs(self, subscenario_id):
        return {
            line: (min_mw, max_mw, fixed_cost)
            for line, min_mw, max_mw, fixed_cost in self.conn.execute(
                "SELECT transmission_line, min_mw, max_mw, "
                "fixed_cost_per_mw_yr "
                "FROM inputs_transmission_specified_capacity "
                "WHERE transmission_specified_capacity_scenario_id = ?;",
                (subscenario_id,),
            )
        }

    def test_results_overlaid_on_target_base(self):
        overrides = apply_link(transmission_specified_capacity, self.conn)
        inputs = self.get_inputs(
            overrides["transmission_specified_capacity_scenario_id"]
        )
        # Base line preserved with its fixed cost; results line added with
        # NULL fixed cost (not derivable from the results)
        self.assertEqual(inputs["Tx_legacy"], (-10.0, 10.0, 2.0))
        self.assertEqual(inputs["Tx_new"], (-31.5, 31.5, None))

    def test_period_zero_base_row_fixed_cost_and_period_map(self):
        # The source's line has an "all periods" base row with a fixed cost
        self.conn.execute(
            "INSERT INTO inputs_transmission_specified_capacity "
            "(transmission_specified_capacity_scenario_id, transmission_line, "
            "period, min_mw, max_mw, fixed_cost_per_mw_yr) "
            "VALUES (1, 'Tx_new', 0, -1.0, 1.0, 5.0);"
        )
        overrides = apply_link(
            transmission_specified_capacity,
            self.conn,
            params={"period_map": {"2020": 2022}},
        )
        rows = self.conn.execute(
            "SELECT transmission_line, period, min_mw, max_mw, "
            "fixed_cost_per_mw_yr "
            "FROM inputs_transmission_specified_capacity "
            "WHERE transmission_specified_capacity_scenario_id = ? "
            "ORDER BY transmission_line, period;",
            (overrides["transmission_specified_capacity_scenario_id"],),
        ).fetchall()
        # The period 0 row is replaced by the mapped results row, which
        # keeps its fixed cost rate
        self.assertEqual(
            rows,
            [
                ("Tx_legacy", 2020, -10.0, 10.0, 2.0),
                ("Tx_new", 2022, -31.5, 31.5, 5.0),
            ],
        )

    def test_tx_capacity_types_filter_and_no_results(self):
        with self.assertRaisesRegex(ValueError, "No transmission capacity"):
            apply_link(
                transmission_specified_capacity,
                self.conn,
                params={"tx_capacity_types": ["tx_spec"]},
            )


class TestUnservedEnergyToTemporalLink(unittest.TestCase):
    """
    Source: one period (2020), two days -- horizon 1 (tmps 101, 102) and
    horizon 2 (tmps 201, 202). Target: same period, day 1 only, with 'day'
    and 'year' balancing types. Unserved energy on tmp 201 makes day 2 the
    stress day.
    """

    def setUp(self):
        self.conn = build_schema_db()
        add_temporal_structure(
            self.conn,
            temporal_scenario_id=1,
            days=((1, (101, 102)), (2, (201, 202))),
        )
        add_temporal_structure(
            self.conn,
            temporal_scenario_id=2,
            days=((1, (101, 102)),),
            balancing_types=("day", "year"),
        )
        self.source_id = add_scenario(self.conn, "source", temporal_scenario_id=1)
        add_scenario(self.conn, "target", temporal_scenario_id=2)

    def tearDown(self):
        self.conn.close()

    def add_unserved_energy(self, timepoint=201, unserved_energy_mw=42.0):
        add_load_balance_result(
            self.conn, self.source_id, timepoint, unserved_energy_mw
        )

    def test_no_unserved_energy_returns_no_override(self):
        add_load_balance_result(self.conn, self.source_id, 201, 0.0)
        self.assertEqual(apply_link(unserved_energy_to_temporal, self.conn), {})

    def test_stress_day_added(self):
        self.add_unserved_energy()
        overrides = apply_link(unserved_energy_to_temporal, self.conn)
        new_temporal_id = overrides["temporal_scenario_id"]

        timepoints = {
            timepoint: (weight, period)
            for timepoint, weight, period in self.conn.execute(
                "SELECT timepoint, timepoint_weight, period "
                "FROM inputs_temporal WHERE temporal_scenario_id = ?;",
                (new_temporal_id,),
            )
        }
        # Source timepoint IDs preserved; stress-day weight defaults to 1
        self.assertEqual(set(timepoints.keys()), {101, 102, 201, 202})
        self.assertEqual(timepoints[201], (1.0, 2020))
        self.assertEqual(timepoints[202], (1.0, 2020))
        # Pre-existing weights rescaled so the period still sums to 8760:
        # 2 x 4380 -> 2 x 4380 * (8760 - 2) / 8760 = 4379
        self.assertAlmostEqual(timepoints[101][0], 4379.0)
        self.assertAlmostEqual(
            sum(weight for (weight, period) in timepoints.values()), 8760.0
        )
        # The stress day keeps its source horizon ID (2) under BOTH of the
        # target's balancing types
        horizon_rows = set(
            self.conn.execute(
                "SELECT balancing_type_horizon, horizon "
                "FROM inputs_temporal_horizon_timepoints "
                "WHERE temporal_scenario_id = ? AND timepoint = 201;",
                (new_temporal_id,),
            )
        )
        self.assertEqual(horizon_rows, {("day", 2), ("year", 2)})
        # New horizons are circular
        boundaries = {
            row[0]
            for row in self.conn.execute(
                "SELECT boundary FROM inputs_temporal_horizons "
                "WHERE temporal_scenario_id = ? AND horizon = 2;",
                (new_temporal_id,),
            )
        }
        self.assertEqual(boundaries, {"circular"})
        # The target's own temporal subscenario is untouched
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM inputs_temporal "
                "WHERE temporal_scenario_id = 2;"
            ).fetchone()[0],
            2,
        )

    def test_stress_day_weight_and_max_days(self):
        self.add_unserved_energy(timepoint=201, unserved_energy_mw=1.0)
        self.add_unserved_energy(timepoint=102, unserved_energy_mw=99.0)
        # Day 1 (tmp 102) has more unserved energy, but its timepoints are
        # already in the target, so with max_days=1 the worst day is
        # skipped and nothing new is left to add
        overrides = apply_link(
            unserved_energy_to_temporal, self.conn, params={"max_days": 1}
        )
        self.assertEqual(overrides, {})
        # Without max_days, day 2 is added with the requested weight
        overrides = apply_link(
            unserved_energy_to_temporal,
            self.conn,
            params={"stress_day_weight": 3.0},
        )
        weight = self.conn.execute(
            "SELECT timepoint_weight FROM inputs_temporal "
            "WHERE temporal_scenario_id = ? AND timepoint = 201;",
            (overrides["temporal_scenario_id"],),
        ).fetchone()[0]
        self.assertEqual(weight, 3.0)

    def test_already_added_day_skipped_or_raises(self):
        self.add_unserved_energy()
        first_overrides = apply_link(unserved_energy_to_temporal, self.conn)
        # Second cycle: the day is in the target now -- skipped by default
        self.assertEqual(
            apply_link(
                unserved_energy_to_temporal, self.conn, overrides=first_overrides
            ),
            {},
        )
        with self.assertRaisesRegex(ValueError, "collides"):
            apply_link(
                unserved_energy_to_temporal,
                self.conn,
                params={"skip_days_already_in_target": False},
                overrides=first_overrides,
            )

    def test_horizon_id_fallback_for_other_balancing_types(self):
        # Occupy (year, 2) in the target so the stress day cannot keep its
        # source horizon ID under the 'year' balancing type
        self.conn.execute(
            "INSERT INTO inputs_temporal_horizons "
            "(temporal_scenario_id, balancing_type_horizon, horizon, "
            "boundary) VALUES (2, 'year', 2, 'circular');"
        )
        self.add_unserved_energy()
        overrides = apply_link(unserved_energy_to_temporal, self.conn)
        horizon_by_bt = dict(
            self.conn.execute(
                "SELECT balancing_type_horizon, horizon "
                "FROM inputs_temporal_horizon_timepoints "
                "WHERE temporal_scenario_id = ? AND timepoint = 201;",
                (overrides["temporal_scenario_id"],),
            )
        )
        # Preserved for the stress balancing type; fresh ID (max + 1 = 3)
        # where the source ID is taken
        self.assertEqual(horizon_by_bt["day"], 2)
        self.assertEqual(horizon_by_bt["year"], 3)

    def test_period_not_in_target_raises_unless_mapped(self):
        add_temporal_structure(
            self.conn,
            temporal_scenario_id=3,
            period=2030,
            days=((1, (301, 302)),),
        )
        self.conn.execute(
            "UPDATE scenarios SET temporal_scenario_id = 3 "
            "WHERE scenario_name = 'target';"
        )
        self.add_unserved_energy()
        with self.assertRaisesRegex(ValueError, "period_map"):
            apply_link(unserved_energy_to_temporal, self.conn)
        overrides = apply_link(
            unserved_energy_to_temporal,
            self.conn,
            params={"period_map": {"2020": 2030}},
        )
        period = self.conn.execute(
            "SELECT period FROM inputs_temporal "
            "WHERE temporal_scenario_id = ? AND timepoint = 201;",
            (overrides["temporal_scenario_id"],),
        ).fetchone()[0]
        self.assertEqual(period, 2030)

    def test_multi_subproblem_target_raises(self):
        self.conn.execute("INSERT INTO inputs_temporal_subproblems VALUES (2, 2);")
        self.conn.execute(
            "INSERT INTO inputs_temporal_subproblems_stages VALUES (2, 2, 1);"
        )
        self.add_unserved_energy()
        with self.assertRaisesRegex(ValueError, "single subproblem"):
            apply_link(unserved_energy_to_temporal, self.conn)

    def test_excessive_stress_day_weight_raises(self):
        self.add_unserved_energy()
        with self.assertRaisesRegex(ValueError, "stress_day_weight"):
            apply_link(
                unserved_energy_to_temporal,
                self.conn,
                params={"stress_day_weight": 5000.0},
            )


class TestUnservedEnergyToTemporalStructureCsvLink(unittest.TestCase):
    """
    Source and target share temporal_scenario_id 1 (subproblem 1 with stage
    1, subproblem 2 with stages 1 and 2). Unserved energy occurs in weather
    iteration 2010 / subproblem 1 and weather iteration 2011 / subproblem 2.
    """

    def setUp(self):
        self.conn = build_schema_db()
        add_temporal_structure(self.conn, temporal_scenario_id=1)
        # A second, two-stage subproblem
        self.conn.execute("INSERT INTO inputs_temporal_subproblems VALUES (1, 2);")
        self.conn.executemany(
            "INSERT INTO inputs_temporal_subproblems_stages VALUES (1, 2, ?);",
            [(1,), (2,)],
        )
        self.source_id = add_scenario(self.conn, "source", temporal_scenario_id=1)
        add_scenario(self.conn, "target", temporal_scenario_id=1)

        self.tmp_dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp_dir.cleanup()
        self.conn.close()

    def add_unserved_energy_results(self):
        # Two flagged rows in the same condition (different zones) must
        # yield ONE condition; a zero-unserved-energy condition is excluded
        add_load_balance_result(
            self.conn, self.source_id, 101, 5.0, weather_iteration=2010
        )
        add_load_balance_result(
            self.conn,
            self.source_id,
            101,
            3.0,
            load_zone="Zone2",
            weather_iteration=2010,
        )
        add_load_balance_result(
            self.conn,
            self.source_id,
            101,
            0.5,
            weather_iteration=2011,
            subproblem_id=2,
        )
        add_load_balance_result(
            self.conn, self.source_id, 101, 0.0, weather_iteration=2012
        )

    def apply(self, params=None, overrides=None):
        link_params = {"csv_directory": self.tmp_dir.name}
        link_params.update(params or {})

        return apply_link(
            unserved_energy_to_temporal_structure_csv,
            self.conn,
            params=link_params,
            overrides=overrides,
        )

    def read_csv(self, csv_path):
        with open(csv_path) as f:
            return list(csv.reader(f))

    def test_csv_written_and_e2e_arguments_returned(self):
        self.add_unserved_energy_results()
        returned = self.apply()

        self.assertEqual(list(returned.keys()), [E2E_ARGUMENTS_KEY])
        arguments = returned[E2E_ARGUMENTS_KEY]
        self.assertEqual(arguments[0], "--temporal_structure_csv_overwrite")
        self.assertEqual(arguments[1], "--temporal_structure_csv_path")
        csv_path = arguments[2]
        self.assertEqual(os.path.dirname(csv_path), self.tmp_dir.name)
        # The file name identifies the run, cycle, and source scenario
        self.assertEqual(
            os.path.basename(csv_path),
            "testrun_cycle1_from_source_temporal_structure.csv",
        )

        # One row per condition-stage: subproblem 1 has one stage,
        # subproblem 2 has two (both included -- stages chain within a
        # subproblem)
        self.assertEqual(
            self.read_csv(csv_path),
            [
                [
                    "weather_iteration",
                    "hydro_iteration",
                    "availability_iteration",
                    "subproblem",
                    "stage",
                ],
                ["2010", "0", "0", "1", "1"],
                ["2011", "0", "0", "2", "1"],
                ["2011", "0", "0", "2", "2"],
            ],
        )

    def test_threshold_filters_conditions(self):
        self.add_unserved_energy_results()
        returned = self.apply(params={"unserved_energy_threshold_mw": 1.0})
        rows = self.read_csv(returned[E2E_ARGUMENTS_KEY][2])
        # The 0.5-MW condition (weather 2011) is below the threshold
        self.assertEqual(rows[1:], [["2010", "0", "0", "1", "1"]])

    def test_conditions_deduplicated_across_stages_and_timepoints(self):
        # Unserved energy in both stages and several timepoints of the same
        # iteration/subproblem must still yield a single condition (whose
        # stages then all appear via the stage expansion)
        for stage_id, timepoint in [(1, 101), (1, 102), (2, 101)]:
            add_load_balance_result(
                self.conn,
                self.source_id,
                timepoint,
                7.0,
                weather_iteration=2011,
                subproblem_id=2,
                stage_id=stage_id,
            )
        returned = self.apply()
        rows = self.read_csv(returned[E2E_ARGUMENTS_KEY][2])
        self.assertEqual(
            rows[1:],
            [["2011", "0", "0", "2", "1"], ["2011", "0", "0", "2", "2"]],
        )

    def test_no_unserved_energy_returns_skip_signal(self):
        add_load_balance_result(self.conn, self.source_id, 101, 0.0)
        self.assertEqual(self.apply(), {SKIP_NEXT_RUN_KEY: True})
        self.assertEqual(os.listdir(self.tmp_dir.name), [])

    def test_temporal_mismatch_raises_unless_bypassed(self):
        add_temporal_structure(self.conn, temporal_scenario_id=2)
        self.conn.execute(
            "UPDATE scenarios SET temporal_scenario_id = 2 "
            "WHERE scenario_name = 'target';"
        )
        self.add_unserved_energy_results()
        with self.assertRaisesRegex(ValueError, "same temporal_scenario_id"):
            self.apply()
        # A matching temporal id in the target's current overrides passes
        self.assertIn(
            E2E_ARGUMENTS_KEY,
            self.apply(overrides={"temporal_scenario_id": 1}),
        )
        # And the check can be bypassed explicitly
        self.assertIn(
            E2E_ARGUMENTS_KEY,
            self.apply(params={"skip_temporal_match_check": True}),
        )

    def test_flagged_subproblem_missing_from_structure_raises(self):
        add_load_balance_result(self.conn, self.source_id, 101, 5.0, subproblem_id=99)
        with self.assertRaisesRegex(ValueError, "not in"):
            self.apply()


if __name__ == "__main__":
    unittest.main()
