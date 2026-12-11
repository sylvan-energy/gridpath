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
The transmission-timepoint results that the hurdle cost and transmission
target modules add must reach transmission_timepoint.csv and the
results_transmission_timepoint table: the examples are solved end to end
into a temporary database and the imported values are reconciled with the
system-level results.
"""

import os
import shutil
import sqlite3
import tempfile
import unittest

import pandas as pd

from db import create_database
from db.utilities import port_csvs_to_db, scenario
from gridpath import run_end_to_end

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"

HURDLE_RATES = "2periods_new_build_2zones_transmission_w_hurdle_rates"
HURDLE_RATES_BY_TMP = (
    "2periods_new_build_2zones_transmission_w_hurdle_rates_by_timepoint"
)
TX_TARGETS = "test_tx_targets_max"


class TestTransmissionTimepointResults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "examples.db")
        cls.scenario_location = os.path.join(cls.tmp_dir.name, "scenarios")
        os.makedirs(cls.scenario_location)

        template_path = os.environ.get(DB_TEMPLATE_ENV_VAR)
        if template_path and os.path.exists(template_path):
            shutil.copyfile(template_path, cls.db_path)
        else:
            csv_path = os.path.join(REPO_DIRECTORY, "db", "csvs_test_examples")
            create_database.main(
                [
                    "--database",
                    cls.db_path,
                    "--db_schema",
                    os.path.join(REPO_DIRECTORY, "db", "db_schema.sql"),
                    "--data_directory",
                    os.path.join(REPO_DIRECTORY, "db", "data"),
                ]
            )
            port_csvs_to_db.main(
                ["--database", cls.db_path, "--csv_location", csv_path, "--quiet"]
            )
            scenario.main(
                [
                    "--database",
                    cls.db_path,
                    "--csv_path",
                    os.path.join(csv_path, "scenarios.csv"),
                    "--quiet",
                ]
            )

        for scenario_name in [HURDLE_RATES, HURDLE_RATES_BY_TMP, TX_TARGETS]:
            run_end_to_end.main(
                [
                    "--database",
                    cls.db_path,
                    "--scenario",
                    scenario_name,
                    "--scenario_location",
                    cls.scenario_location,
                    "--quiet",
                    "--mute_solver_output",
                    "--testing",
                ]
            )

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return pd.read_sql(sql, conn, params=params)
        finally:
            conn.close()

    def read_results_csv(self, scenario_name):
        return pd.read_csv(
            os.path.join(
                self.scenario_location,
                scenario_name,
                "results",
                "transmission_timepoint.csv",
            )
        )

    def read_periods(self, scenario_name):
        return pd.read_csv(
            os.path.join(
                self.scenario_location, scenario_name, "inputs", "periods.tab"
            ),
            sep="\t",
        ).set_index("period")

    def assert_hurdle_costs_reconcile(self, scenario_name, cost_columns):
        csv = self.read_results_csv(scenario_name)
        for c in cost_columns:
            self.assertIn(c, csv.columns)

        tx_tmp = self.query(
            f"""
            SELECT period, timepoint_weight, number_of_hours_in_timepoint,
            {", ".join(f"typeof({c}) AS type_{c}, {c}" for c in cost_columns)}
            FROM results_transmission_timepoint
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(scenario_name,),
        )
        self.assertGreater(len(tx_tmp), 0)
        for c in cost_columns:
            self.assertEqual(set(tx_tmp[f"type_{c}"]), {"real"})

        # Same weighting as the objective's aggregate_hurdle_costs
        periods = self.read_periods(scenario_name)
        years = periods["period_end_year"] - periods["period_start_year"]
        weights = (
            tx_tmp["timepoint_weight"]
            * tx_tmp["number_of_hours_in_timepoint"]
            * tx_tmp["period"].map(years)
            * tx_tmp["period"].map(periods["discount_factor"])
        )
        total = (tx_tmp[cost_columns].sum(axis=1) * weights).sum()

        expected = self.total_hurdle_cost(scenario_name)
        self.assertAlmostEqual(total, expected, delta=1e-6 * expected)

    def total_hurdle_cost(self, scenario_name):
        total = self.query(
            """
            SELECT Total_Hurdle_Cost
            FROM results_system_costs
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(scenario_name,),
        )["Total_Hurdle_Cost"].iloc[0]
        self.assertGreater(total, 0)
        return total

    def period_objective_weights(self, scenario_name):
        """
        Years represented x discount factor by period, which together with
        the timepoint weight and hours (already in the aggregates) give the
        objective's weighting.
        """
        periods = self.read_periods(scenario_name)
        return (periods["period_end_year"] - periods["period_start_year"]) * periods[
            "discount_factor"
        ]

    def line_zones(self, scenario_name):
        lines = self.query(
            """
            SELECT DISTINCT load_zone_from, load_zone_to
            FROM results_transmission_timepoint
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(scenario_name,),
        )
        return set(lines["load_zone_from"]) | set(lines["load_zone_to"])

    def test_hurdle_cost_aggregation_by_period_and_zone(self):
        """
        Every zone at either end of a line has a row (the example's line runs
        Zone1 to Zone2, so neither zone is at both ends), costs go to the
        destination zone, and the rows add up to Total_Hurdle_Cost.
        """
        agg = self.query(
            """
            SELECT load_zone, period, spinup_or_lookahead, tx_hurdle_cost
            FROM results_transmission_hurdle_costs_agg
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(HURDLE_RATES,),
        )
        self.assertEqual(set(agg["load_zone"]), self.line_zones(HURDLE_RATES))
        self.assertTrue(agg["spinup_or_lookahead"].isna().all())

        # The line flows Zone1 to Zone2 in every timepoint
        by_zone = agg.groupby("load_zone")["tx_hurdle_cost"].sum()
        self.assertEqual(by_zone["Zone1"], 0)
        self.assertGreater(by_zone["Zone2"], 0)

        weights = self.period_objective_weights(HURDLE_RATES)
        total = (agg["tx_hurdle_cost"] * agg["period"].map(weights)).sum()
        expected = self.total_hurdle_cost(HURDLE_RATES)
        self.assertAlmostEqual(total, expected, delta=1e-6 * expected)

        # The costs-by-load-zone view picks the aggregate up
        view = self.query(
            """
            SELECT load_zone, period, tx_hurdle_cost
            FROM results_costs_by_period_load_zone
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(HURDLE_RATES,),
        ).set_index(["load_zone", "period"])
        for _, row in agg.iterrows():
            self.assertAlmostEqual(
                view.loc[(row["load_zone"], row["period"]), "tx_hurdle_cost"],
                row["tx_hurdle_cost"],
                places=6,
            )

    def test_hurdle_cost_by_timepoint_aggregation_by_timepoint_and_zone(self):
        agg = self.query(
            """
            SELECT load_zone, timepoint, period, tx_hurdle_cost_by_timepoint
            FROM results_transmission_hurdle_costs_by_timepoint_agg
            JOIN (
                SELECT DISTINCT scenario_id, timepoint, period
                FROM results_transmission_timepoint
            ) USING (scenario_id, timepoint)
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(HURDLE_RATES_BY_TMP,),
        )
        self.assertEqual(set(agg["load_zone"]), self.line_zones(HURDLE_RATES_BY_TMP))

        weights = self.period_objective_weights(HURDLE_RATES_BY_TMP)
        total = (agg["tx_hurdle_cost_by_timepoint"] * agg["period"].map(weights)).sum()
        expected = self.total_hurdle_cost(HURDLE_RATES_BY_TMP)
        self.assertAlmostEqual(total, expected, delta=1e-6 * expected)

    def test_hurdle_costs_are_exported_and_imported(self):
        self.assert_hurdle_costs_reconcile(
            HURDLE_RATES,
            ["hurdle_cost_positive_direction", "hurdle_cost_negative_direction"],
        )

    def test_hurdle_costs_by_timepoint_are_exported_and_imported(self):
        self.assert_hurdle_costs_reconcile(
            HURDLE_RATES_BY_TMP,
            [
                "hurdle_cost_by_timepoint_positive_direction",
                "hurdle_cost_by_timepoint_negative_direction",
            ],
        )

    def test_imports_exports_aggregation(self):
        """
        Each zone's imports and exports equal the weighted flows into and
        out of it.
        """
        agg = self.query(
            """
            SELECT load_zone, period, imports, exports
            FROM results_transmission_imports_exports_agg
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(HURDLE_RATES,),
        ).set_index(["load_zone", "period"])
        tx_tmp = self.query(
            """
            SELECT load_zone_from, load_zone_to, period,
            transmission_flow_mw * timepoint_weight
                * number_of_hours_in_timepoint AS flow_mwh
            FROM results_transmission_timepoint
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            """,
            params=(HURDLE_RATES,),
        )
        positive = tx_tmp["flow_mwh"].clip(lower=0)
        negative = (-tx_tmp["flow_mwh"]).clip(lower=0)
        expected = (
            pd.concat(
                [
                    pd.DataFrame(
                        {
                            "load_zone": tx_tmp["load_zone_to"],
                            "period": tx_tmp["period"],
                            "imports": positive,
                            "exports": negative,
                        }
                    ),
                    pd.DataFrame(
                        {
                            "load_zone": tx_tmp["load_zone_from"],
                            "period": tx_tmp["period"],
                            "imports": negative,
                            "exports": positive,
                        }
                    ),
                ]
            )
            .groupby(["load_zone", "period"])
            .sum()
        )

        self.assertEqual(set(agg.index), set(expected.index))
        self.assertGreater(expected["imports"].sum(), 0)
        for idx in expected.index:
            for c in ["imports", "exports"]:
                self.assertAlmostEqual(agg.loc[idx, c], expected.loc[idx, c], places=6)

    def test_transmission_target_energy_is_exported_and_imported(self):
        """
        The lines' transmission target energy summed by zone equals each
        zone's total in results_system_transmission_targets (the example's
        targets are by period).
        """
        tx_tmp = self.query(
            """
            SELECT transmission_target_zone, period,
            SUM(transmission_target_energy_positive_direction_mw
                * timepoint_weight * number_of_hours_in_timepoint) AS pos_mwh,
            SUM(transmission_target_energy_negative_direction_mw
                * timepoint_weight * number_of_hours_in_timepoint) AS neg_mwh
            FROM results_transmission_timepoint
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            GROUP BY transmission_target_zone, period
            """,
            params=(TX_TARGETS,),
        ).set_index(["transmission_target_zone", "period"])
        zones = self.query(
            """
            SELECT transmission_target_zone, horizon AS period,
            total_transmission_target_energy_pos_dir_mwh AS pos_mwh,
            total_transmission_target_energy_neg_dir_mwh AS neg_mwh
            FROM results_system_transmission_targets
            JOIN scenarios USING (scenario_id)
            WHERE scenario_name = ?
            AND balancing_type = 'period'
            """,
            params=(TX_TARGETS,),
        ).set_index(["transmission_target_zone", "period"])

        self.assertEqual(set(tx_tmp.index), set(zones.index))
        # The example's negative-direction target binds
        self.assertGreater(zones["neg_mwh"].max(), 0)
        for idx in zones.index:
            for c in ["pos_mwh", "neg_mwh"]:
                self.assertAlmostEqual(tx_tmp.loc[idx, c], zones.loc[idx, c], places=6)


if __name__ == "__main__":
    unittest.main()
