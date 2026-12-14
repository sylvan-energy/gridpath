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

from gridpath.iterate.convergence import unserved_energy
from tests.iterate.common_fixtures import (
    add_load_balance_result,
    add_scenario,
    build_schema_db,
)

CURRENT = 1
PREVIOUS = 2


class TestUnservedEnergyCriterion(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()
        add_scenario(self.conn, "current")

    def tearDown(self):
        self.conn.close()

    def check(self, params=None):
        return unserved_energy.check(
            conn=self.conn,
            current_scenario_id=CURRENT,
            previous_scenario_id=None,
            params={} if params is None else params,
        )

    def test_is_single_run_criterion(self):
        self.assertFalse(unserved_energy.REQUIRES_PREVIOUS_RUN)

    def test_zero_unserved_energy_converged(self):
        add_load_balance_result(self.conn, CURRENT, 101, 0.0)
        converged, message = self.check()
        self.assertTrue(converged)
        self.assertIn("0.0000 MWh", message)

    def test_null_spinup_rows_are_counted(self):
        # spinup_or_lookahead is NULL (not 0) when the scenario has no
        # spinup/lookahead timepoints -- these rows must not be filtered out
        add_load_balance_result(self.conn, CURRENT, 101, 5.0, spinup_or_lookahead=None)
        converged, message = self.check()
        self.assertFalse(converged)
        self.assertIn("5.0000 MWh", message)
        # Actual spinup rows ARE excluded
        add_load_balance_result(self.conn, CURRENT, 102, 100.0, spinup_or_lookahead=1)
        converged, message = self.check()
        self.assertIn("5.0000 MWh", message)

    def test_weight_and_hours_applied(self):
        add_load_balance_result(
            self.conn,
            CURRENT,
            101,
            2.0,
            number_of_hours_in_timepoint=4,
            timepoint_weight=10.0,
        )
        converged, message = self.check(params={"unserved_energy_threshold_mwh": 100.0})
        # 2 MW x 4 h x weight 10 = 80 MWh
        self.assertIn("80.0000 MWh", message)
        self.assertTrue(converged)

    def test_statistics_across_iterations(self):
        add_load_balance_result(self.conn, CURRENT, 101, 10.0, weather_iteration=1)
        add_load_balance_result(self.conn, CURRENT, 101, 30.0, weather_iteration=2)
        _, mean_message = self.check(params={"statistic": "mean"})
        self.assertIn("20.0000 MWh", mean_message)
        _, max_message = self.check(params={"statistic": "max"})
        self.assertIn("30.0000 MWh", max_message)
        _, sum_message = self.check(params={"statistic": "sum"})
        self.assertIn("40.0000 MWh", sum_message)
        with self.assertRaisesRegex(ValueError, "statistic"):
            self.check(params={"statistic": "median"})

    def test_no_results_raises(self):
        with self.assertRaisesRegex(ValueError, "No load-balance results"):
            self.check()


if __name__ == "__main__":
    unittest.main()
