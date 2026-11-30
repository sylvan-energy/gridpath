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
The aggregate results tables that process_results fills from the
per-iteration results (costs by load zone, curtailment, emissions by
technology, ...) must keep the weather, hydro, and availability iterations
apart rather than add them together.
"""

import os
import re
import shutil
import sqlite3
import tempfile
import unittest

import pandas as pd

from db import create_database
from db.utilities import port_csvs_to_db, scenario
from gridpath import run_end_to_end

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB_SCHEMA_FILE = os.path.join(REPO_DIRECTORY, "db", "db_schema.sql")
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"

ITERATION_COLUMNS = ["weather_iteration", "hydro_iteration", "availability_iteration"]

# Four weather/hydro iteration combinations, two subproblems
EXAMPLE = "ra_toolkit_sync"
# Below the example's unserved energy penalty of 1 per MWh, so that Gas is
# still dispatched
GAS_VARIABLE_OM_COST_PER_MWH = 0.5

INSERT_RE = re.compile(
    r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(results_\w+)\s*(\(([^)]*)\))?",
    re.IGNORECASE,
)


class TestAggregateInsertsSetIterationKeys(unittest.TestCase):
    def test_inserts_into_iteration_keyed_results_tables_set_the_keys(self):
        """
        Every INSERT INTO a results table with iteration columns lists them
        (lists built at run time, e.g. from a data frame's columns, are not
        checked).
        """
        conn = sqlite3.connect(":memory:")
        try:
            with open(DB_SCHEMA_FILE) as f:
                conn.executescript(f.read())
            table_columns = {}
            missing = []
            n_checked = 0
            for root, _, files in os.walk(os.path.join(REPO_DIRECTORY, "gridpath")):
                for file_name in files:
                    if not file_name.endswith(".py"):
                        continue
                    path = os.path.join(root, file_name)
                    with open(path) as f:
                        source = f.read()
                    for match in INSERT_RE.finditer(source):
                        table, column_list = match.group(1), match.group(3)
                        if table not in table_columns:
                            table_columns[table] = {
                                row[1]
                                for row in conn.execute(f"PRAGMA table_info({table})")
                            }
                        if not set(ITERATION_COLUMNS) <= table_columns[table]:
                            continue
                        if column_list is not None and "{}" in column_list:
                            continue
                        n_checked += 1
                        listed = set(re.findall(r"\w+", column_list or ""))
                        if not set(ITERATION_COLUMNS) <= listed:
                            missing.append(
                                f"{os.path.relpath(path, REPO_DIRECTORY)}: {table}"
                            )
        finally:
            conn.close()

        # The aggregations as of this writing number more than a dozen
        self.assertGreater(n_checked, 12)
        self.assertEqual(missing, [])


class TestAggregateResultsByIteration(unittest.TestCase):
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
                    DB_SCHEMA_FILE,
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

        # The example has no costs: give the Gas project a variable O&M cost
        # so that the cost aggregates differ by iteration
        conn = sqlite3.connect(cls.db_path)
        try:
            conn.execute(
                """
                UPDATE inputs_project_operational_chars
                SET variable_om_cost_per_mwh = ?
                WHERE project = 'Gas'
                AND project_operational_chars_scenario_id = (
                    SELECT project_operational_chars_scenario_id
                    FROM scenarios
                    WHERE scenario_name = ?
                )
                """,
                (GAS_VARIABLE_OM_COST_PER_MWH, EXAMPLE),
            )
            conn.commit()
        finally:
            conn.close()

        run_end_to_end.main(
            [
                "--database",
                cls.db_path,
                "--scenario",
                EXAMPLE,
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

    def query(self, sql):
        conn = sqlite3.connect(self.db_path)
        try:
            return pd.read_sql(
                f"""
                SELECT * FROM ({sql})
                WHERE scenario_id = (
                    SELECT scenario_id FROM scenarios
                    WHERE scenario_name = '{EXAMPLE}'
                )
                """,
                conn,
            )
        finally:
            conn.close()

    def assert_frames_close(self, actual, expected, keys, column):
        merged = actual.merge(
            expected, on=keys, how="outer", suffixes=("_actual", "_expected")
        )
        self.assertEqual(len(merged), len(expected))
        for _, row in merged.iterrows():
            self.assertAlmostEqual(
                row[f"{column}_actual"],
                row[f"{column}_expected"],
                delta=1e-6 * max(1.0, abs(row[f"{column}_expected"])),
            )

    def test_aggregates_have_rows_for_each_iteration(self):
        expected = {
            tuple(row)
            for row in self.query("SELECT * FROM results_project_timepoint")[
                ITERATION_COLUMNS
            ].itertuples(index=False)
        }
        self.assertEqual(len(expected), 4)
        for table in [
            "results_project_curtailment_variable_periodagg",
            "results_project_costs_operations_agg",
            "results_project_costs_capacity_agg",
            "results_project_carbon_emissions_by_technology_period",
            "results_costs_by_period_load_zone",
            "results_costs_by_period",
            "results_costs_by_period_w_weights",
        ]:
            with self.subTest(table=table):
                df = self.query(f"SELECT * FROM {table}")
                self.assertGreater(len(df), 0)
                self.assertEqual(
                    {
                        tuple(row)
                        for row in df[ITERATION_COLUMNS].itertuples(index=False)
                    },
                    expected,
                )

    def test_curtailment_aggregate_by_iteration(self):
        keys = ITERATION_COLUMNS + ["subproblem_id", "stage_id", "timepoint"]
        agg = self.query("SELECT * FROM results_project_curtailment_variable_periodagg")
        agg = agg.groupby(keys, as_index=False)["scheduled_curtailment_mw"].sum()
        tmp = self.query("""
            SELECT * FROM results_project_timepoint
            WHERE operational_type IN ('gen_var', 'gen_var_stor_hyb')
            """)
        tmp = tmp.groupby(keys, as_index=False)["scheduled_curtailment_mw"].sum()
        self.assertGreater(tmp["scheduled_curtailment_mw"].sum(), 0)
        self.assert_frames_close(agg, tmp, keys, "scheduled_curtailment_mw")

    def test_variable_om_cost_by_iteration(self):
        """
        The operational cost aggregate equals each iteration's own costs, and
        the costs-by-period views weighted by the period objective weight
        give each iteration's Total_Variable_OM_Cost.
        """
        keys = ITERATION_COLUMNS + ["subproblem_id", "stage_id", "period"]
        agg = self.query("SELECT * FROM results_project_costs_operations_agg")
        agg = agg.groupby(keys, as_index=False)["variable_om_cost"].sum()
        tmp = self.query("""
            SELECT *, variable_om_cost * timepoint_weight
                * number_of_hours_in_timepoint AS weighted_variable_om_cost
            FROM results_project_timepoint
            """)
        tmp = (
            tmp.groupby(keys, as_index=False)["weighted_variable_om_cost"]
            .sum()
            .rename(columns={"weighted_variable_om_cost": "variable_om_cost"})
        )
        # The cost differs between iterations, so a sum over iterations
        # cannot pass for any one of them
        self.assertGreater(tmp["variable_om_cost"].sum(), 0)
        self.assertGreater(tmp["variable_om_cost"].nunique(), 1)
        self.assert_frames_close(agg, tmp, keys, "variable_om_cost")

        system_keys = ITERATION_COLUMNS + ["subproblem_id", "stage_id"]
        view = self.query("""
            SELECT *, variable_om_cost * period_objective_weight
                AS Total_Variable_OM_Cost
            FROM results_costs_by_period_w_weights
            """)
        view = view.groupby(system_keys, as_index=False)["Total_Variable_OM_Cost"].sum()
        system = self.query("SELECT * FROM results_system_costs")[
            system_keys + ["Total_Variable_OM_Cost"]
        ]
        self.assert_frames_close(view, system, system_keys, "Total_Variable_OM_Cost")


if __name__ == "__main__":
    unittest.main()
