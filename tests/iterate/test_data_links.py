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

import unittest

from gridpath.iterate.data_links import (
    project_specified_capacity,
    transmission_specified_capacity,
    unserved_energy_to_temporal,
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


if __name__ == "__main__":
    unittest.main()
