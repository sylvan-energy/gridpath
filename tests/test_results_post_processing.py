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
Results post-processing (process_results) on solved examples whose results
are then set to known values, for cases that the examples do not produce on
their own: variable curtailment from both gen_var and gen_var_stor_hyb
projects, and project capacity costs in a scenario with spinup and lookahead
timepoints.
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
from gridpath.project.capacity import costs as project_capacity_costs
from gridpath.project.operations.operational_types import gen_var, gen_var_stor_hyb

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"

# Has a gen_var_stor_hyb project (Hybrid); Wind is made gen_var below
VARIABLE_EXAMPLE = "ra_toolkit_sync"
SPINUP_EXAMPLE = "single_stage_prod_cost_w_spinup_lookahead"


class TestResultsPostProcessing(unittest.TestCase):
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

        # Wind is gen_var_must_take in the example; make it gen_var (it reads
        # the same profiles) so that both variable types are in the solve
        cls.execute(
            """
            UPDATE inputs_project_operational_chars
            SET operational_type = 'gen_var'
            WHERE project = 'Wind'
            AND project_operational_chars_scenario_id = (
                SELECT project_operational_chars_scenario_id
                FROM scenarios
                WHERE scenario_name = ?
            )
            """,
            (VARIABLE_EXAMPLE,),
        )

        for scenario_name in [VARIABLE_EXAMPLE, SPINUP_EXAMPLE]:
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

    @classmethod
    def execute(cls, sql, params=()):
        conn = sqlite3.connect(cls.db_path)
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return pd.read_sql(sql, conn, params=params)
        finally:
            conn.close()

    def scenario_id(self, scenario_name):
        return int(
            self.query(
                "SELECT scenario_id FROM scenarios WHERE scenario_name = ?",
                params=(scenario_name,),
            )["scenario_id"].iloc[0]
        )

    def process(self, module, scenario_id):
        conn = sqlite3.connect(self.db_path)
        try:
            process = getattr(
                module,
                "process_model_results",
                getattr(module, "process_results", None),
            )
            process(conn, conn.cursor(), scenario_id, None, True)
            conn.commit()
        finally:
            conn.close()

    def test_variable_curtailment_from_both_operational_types(self):
        """
        The curtailment aggregate holds the curtailment of both gen_var and
        gen_var_stor_hyb projects, whichever module processes its results
        last.
        """
        scenario_id = self.scenario_id(VARIABLE_EXAMPLE)
        # Known, different curtailment by type and timepoint
        for project, mw in [("Wind", 1.0), ("Hybrid", 10.0)]:
            self.execute(
                """
                UPDATE results_project_timepoint
                SET scheduled_curtailment_mw = ? * (timepoint % 7 + 1)
                WHERE scenario_id = ? AND project = ?
                """,
                (mw, scenario_id, project),
            )
        keys = [
            "weather_iteration",
            "hydro_iteration",
            "availability_iteration",
            "subproblem_id",
            "stage_id",
            "timepoint",
            "load_zone",
        ]
        tmp = self.query(
            """
            SELECT * FROM results_project_timepoint
            WHERE scenario_id = ?
            AND operational_type IN ('gen_var', 'gen_var_stor_hyb')
            """,
            params=(scenario_id,),
        )
        self.assertEqual(set(tmp["operational_type"]), {"gen_var", "gen_var_stor_hyb"})
        expected = (
            tmp.groupby(keys)["scheduled_curtailment_mw"].sum().rename("expected")
        )

        for modules in [(gen_var, gen_var_stor_hyb), (gen_var_stor_hyb, gen_var)]:
            for module in modules:
                self.process(module, scenario_id)
            agg = (
                self.query(
                    """
                    SELECT * FROM results_project_curtailment_variable_periodagg
                    WHERE scenario_id = ?
                    """,
                    params=(scenario_id,),
                )
                .set_index(keys)["scheduled_curtailment_mw"]
                .rename("actual")
            )
            merged = pd.concat([agg, expected], axis=1)
            self.assertEqual(len(merged), len(expected))
            self.assertTrue(
                ((merged["actual"] - merged["expected"]).abs() < 1e-9).all()
            )

    def test_project_capacity_cost_wo_spinup_or_lookahead(self):
        scenario_id = self.scenario_id(SPINUP_EXAMPLE)
        self.execute(
            """
            UPDATE results_project_period
            SET capacity_cost = 1000.0 * subproblem_id
            WHERE scenario_id = ?
            """,
            (scenario_id,),
        )
        self.process(project_capacity_costs, scenario_id)

        df = self.query(
            """
            SELECT capacity_cost, capacity_cost_wo_spinup_or_lookahead,
            fraction_of_hours_in_subproblem
            FROM results_project_period
            JOIN spinup_or_lookahead_ratios
            USING (scenario_id, subproblem_id, stage_id, period)
            WHERE scenario_id = ?
            AND spinup_or_lookahead = 0
            """,
            params=(scenario_id,),
        )
        self.assertGreater(len(df), 0)
        # The example has spinup or lookahead timepoints in every subproblem
        self.assertTrue((df["fraction_of_hours_in_subproblem"] < 1).all())
        expected = df["capacity_cost"] * df["fraction_of_hours_in_subproblem"]
        self.assertTrue(
            ((df["capacity_cost_wo_spinup_or_lookahead"] - expected).abs() < 1e-9).all()
        )


if __name__ == "__main__":
    unittest.main()
