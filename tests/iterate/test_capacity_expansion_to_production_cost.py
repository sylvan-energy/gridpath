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
The gridpath_iterate loop on real, solved scenarios: a capacity-expansion
run whose capacity results are passed to a production cost run in which the
candidate projects are fixed-capacity (gen_spec) projects.

The other iterate tests call the data links on hand-seeded results rows and
never run the loop itself. Here the loop runs both scenarios end to end on
the examples database, and the production cost run is checked against the
capacity-expansion run it should reproduce: with the capacities fixed at the
capacity-expansion results, the operations problem is the same, so the
capacities and the operating costs must match.

The production cost scenario is set up here (the examples have no
fixed-capacity twin of a new-build portfolio): a copy of the
capacity-expansion example with its candidate projects changed to gen_spec.
"""

import contextlib
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from db import create_database
from db.utilities import port_csvs_to_db, scenario
from gridpath.iterate.common_functions import create_scenario_variant
from gridpath.iterate.run_iterations import main as run_iterations

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"

CAPACITY_EXPANSION_EXAMPLE = "2periods_new_build"
PRODUCTION_COST_BASE = "2periods_new_build_as_production_cost"
SECOND_PRODUCTION_COST_BASE = "2periods_new_build_as_production_cost_2"
# Not used by the examples
FIXED_PORTFOLIO_ID = 9001
WILDCARD_CAPACITY_ID = 9002

OPERATING_COST_COLUMNS = [
    "Total_Variable_OM_Cost",
    "Total_Fuel_Cost",
    "Total_Startup_Cost",
    "Total_Shutdown_Cost",
    "Total_Load_Balance_Penalty_Costs",
]


class TestCapacityExpansionToProductionCost(unittest.TestCase):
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

        conn = sqlite3.connect(cls.db_path)
        capex = dict(
            zip(
                ["portfolio", "capacity"],
                conn.execute(
                    "SELECT project_portfolio_scenario_id, "
                    "project_specified_capacity_scenario_id "
                    "FROM scenarios WHERE scenario_name = ?;",
                    (CAPACITY_EXPANSION_EXAMPLE,),
                ).fetchone(),
            )
        )

        # The production cost portfolio: the capacity-expansion portfolio
        # with the candidate (gen_new_lin) projects as gen_spec
        cls.candidate_projects = [
            row[0]
            for row in conn.execute(
                "SELECT project FROM inputs_project_portfolios "
                "WHERE project_portfolio_scenario_id = ? "
                "AND capacity_type = 'gen_new_lin' ORDER BY project;",
                (capex["portfolio"],),
            )
        ]
        conn.execute(
            "INSERT INTO subscenarios_project_portfolios "
            "(project_portfolio_scenario_id, name) VALUES (?, ?);",
            (FIXED_PORTFOLIO_ID, "new_gas_as_gen_spec"),
        )
        conn.execute(
            """
            INSERT INTO inputs_project_portfolios
            (project_portfolio_scenario_id, project, specified, new_build,
            capacity_type)
            SELECT ?, project,
                CASE WHEN capacity_type = 'gen_new_lin' THEN 1
                    ELSE specified END,
                CASE WHEN capacity_type = 'gen_new_lin' THEN 0
                    ELSE new_build END,
                CASE WHEN capacity_type = 'gen_new_lin' THEN 'gen_spec'
                    ELSE capacity_type END
            FROM inputs_project_portfolios
            WHERE project_portfolio_scenario_id = ?;
            """,
            (FIXED_PORTFOLIO_ID, capex["portfolio"]),
        )

        # A specified-capacity subscenario for the production cost base in
        # which the existing projects have period 0 ("all periods") rows;
        # the candidate projects have no rows, as they would before a
        # capacity-expansion run
        conn.execute(
            "INSERT INTO subscenarios_project_specified_capacity "
            "(project_specified_capacity_scenario_id, name) VALUES (?, ?);",
            (WILDCARD_CAPACITY_ID, "existing_projects_all_periods"),
        )
        conn.execute(
            """
            INSERT INTO inputs_project_specified_capacity
            (project_specified_capacity_scenario_id, project, period,
            specified_capacity_mw)
            SELECT ?, project, 0, MAX(specified_capacity_mw)
            FROM inputs_project_specified_capacity
            WHERE project_specified_capacity_scenario_id = ?
            AND project IN (
                SELECT project FROM inputs_project_portfolios
                WHERE project_portfolio_scenario_id = ?
                AND capacity_type = 'gen_spec'
            )
            GROUP BY project;
            """,
            (WILDCARD_CAPACITY_ID, capex["capacity"], capex["portfolio"]),
        )
        conn.commit()

        create_scenario_variant(
            conn=conn,
            base_scenario_name=CAPACITY_EXPANSION_EXAMPLE,
            variant_scenario_name=PRODUCTION_COST_BASE,
            variant_description="Candidate projects as gen_spec.",
            column_overrides={
                "project_portfolio_scenario_id": FIXED_PORTFOLIO_ID,
                "project_specified_capacity_scenario_id": WILDCARD_CAPACITY_ID,
            },
        )
        # A second production cost base, fed by the same link (as the
        # production cost runs of several study years would be)
        create_scenario_variant(
            conn=conn,
            base_scenario_name=PRODUCTION_COST_BASE,
            variant_scenario_name=SECOND_PRODUCTION_COST_BASE,
            variant_description="Second target of the same link.",
            column_overrides={},
        )
        conn.close()

        cls.run_name = "capex_to_pcm"
        config_path = os.path.join(cls.tmp_dir.name, "config.json")
        with open(config_path, "w") as f:
            json.dump(
                {
                    "run_name": cls.run_name,
                    "max_cycles": 1,
                    "e2e_arguments": [
                        "--scenario_location",
                        cls.scenario_location,
                        "--mute_solver_output",
                    ],
                    "steps": [
                        {
                            "name": "capacity_expansion",
                            "base_scenario": CAPACITY_EXPANSION_EXAMPLE,
                            "data_links": [
                                {
                                    "type": "project_specified_capacity",
                                    "to_step": [
                                        "production_cost",
                                        "production_cost_2",
                                    ],
                                    "params": {},
                                }
                            ],
                        },
                        {
                            "name": "production_cost",
                            "base_scenario": PRODUCTION_COST_BASE,
                            "data_links": [],
                        },
                        {
                            "name": "production_cost_2",
                            "base_scenario": SECOND_PRODUCTION_COST_BASE,
                            "data_links": [],
                        },
                    ],
                },
                f,
            )

        with contextlib.redirect_stdout(io.StringIO()):
            cls.converged, cls.cycles_run, cls.history = run_iterations(
                [
                    "--database",
                    cls.db_path,
                    "--load_config",
                    config_path,
                    "--config_name",
                    cls.run_name,
                    "--quiet",
                ]
            )
        cls.capex_id = cls.history["capacity_expansion"][-1]["scenario_id"]
        cls.pcm_id = cls.history["production_cost"][-1]["scenario_id"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()

    def query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def get_capacities(self, scenario_id):
        return {
            (project, period): capacity_mw
            for project, period, capacity_mw in self.query(
                "SELECT project, period, capacity_mw "
                "FROM results_project_period WHERE scenario_id = ?;",
                (scenario_id,),
            )
        }

    def test_both_scenarios_ran_once(self):
        self.assertEqual(self.cycles_run, 1)
        for step in ["capacity_expansion", "production_cost", "production_cost_2"]:
            self.assertEqual(len(self.history[step]), 1)
        self.assertEqual(
            self.query(
                "SELECT run_status_name FROM scenarios "
                "JOIN mod_run_status_types USING (run_status_id) "
                "WHERE scenario_id IN (?, ?);",
                (self.capex_id, self.pcm_id),
            ),
            [("complete",), ("complete",)],
        )

    def test_capacity_expansion_builds_candidates(self):
        # Guard: the comparisons below are only meaningful if something was
        # built
        capacities = self.get_capacities(self.capex_id)
        built = [
            capacity
            for (project, period), capacity in capacities.items()
            if project in self.candidate_projects
        ]
        self.assertTrue(built)
        self.assertGreater(max(built), 0)

    def test_production_cost_uses_capacity_expansion_capacities(self):
        capex = self.get_capacities(self.capex_id)
        pcm = self.get_capacities(self.pcm_id)
        # Same project-periods (a candidate that is not operational in a
        # period of the capacity-expansion run is not in the production
        # cost run's either), same capacities
        self.assertEqual(sorted(capex.keys()), sorted(pcm.keys()))
        for key, capacity in capex.items():
            self.assertAlmostEqual(pcm[key], capacity, places=6, msg=key)

        # ... and the candidates are fixed-capacity projects there
        self.assertEqual(
            self.query(
                "SELECT DISTINCT capacity_type FROM results_project_period "
                "WHERE scenario_id = ?;",
                (self.pcm_id,),
            ),
            [("gen_spec",)],
        )

    def test_new_subscenario_does_not_mix_period_zero_and_explicit_rows(self):
        new_capacity_id = self.query(
            "SELECT project_specified_capacity_scenario_id FROM scenarios "
            "WHERE scenario_id = ?;",
            (self.pcm_id,),
        )[0][0]
        self.assertNotEqual(new_capacity_id, WILDCARD_CAPACITY_ID)
        periods_by_project = {}
        for project, period in self.query(
            "SELECT project, period FROM inputs_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ?;",
            (new_capacity_id,),
        ):
            periods_by_project.setdefault(project, set()).add(period)
        for project, periods in periods_by_project.items():
            self.assertTrue(periods == {0} or 0 not in periods, msg=project)
        # The base scenario and its subscenario are untouched
        self.assertEqual(
            self.query(
                "SELECT DISTINCT period FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (WILDCARD_CAPACITY_ID,),
            ),
            [(0,)],
        )

    def test_production_cost_reproduces_operating_costs(self):
        columns = ", ".join(OPERATING_COST_COLUMNS)
        capex_costs = self.query(
            "SELECT {} FROM results_system_costs WHERE scenario_id = ?;".format(
                columns
            ),
            (self.capex_id,),
        )[0]
        pcm_costs = self.query(
            "SELECT {} FROM results_system_costs WHERE scenario_id = ?;".format(
                columns
            ),
            (self.pcm_id,),
        )[0]
        # The same operations problem, so the same total operating cost
        # (compared in total: alternative optima can shift cost between the
        # components)
        self.assertGreater(sum(capex_costs), 0)
        self.assertAlmostEqual(sum(pcm_costs) / sum(capex_costs), 1.0, places=6)

    def test_one_capacity_subscenario_for_both_production_cost_steps(self):
        pcm_2_id = self.history["production_cost_2"][-1]["scenario_id"]
        capacity_ids = self.query(
            "SELECT DISTINCT project_specified_capacity_scenario_id "
            "FROM scenarios WHERE scenario_id IN (?, ?);",
            (self.pcm_id, pcm_2_id),
        )
        self.assertEqual(len(capacity_ids), 1)
        self.assertNotEqual(capacity_ids[0][0], WILDCARD_CAPACITY_ID)
        # ... and it is the only one the run created
        self.assertEqual(
            self.query(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity "
                "WHERE name LIKE ?;",
                (self.run_name + "_cycle%",),
            ),
            [(1,)],
        )
        # Same inputs, so the same solution
        self.assertEqual(
            self.get_capacities(pcm_2_id), self.get_capacities(self.pcm_id)
        )

    def test_iteration_log_written(self):
        log_path = os.path.join(
            self.tmp_dir.name, "{}_iteration_log.csv".format(self.run_name)
        )
        with open(log_path, "r") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 4)


if __name__ == "__main__":
    unittest.main()
