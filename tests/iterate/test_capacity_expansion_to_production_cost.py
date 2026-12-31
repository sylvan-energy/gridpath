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
import csv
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
from gridpath import run_end_to_end
from gridpath.iterate.pass_results import main as pass_results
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


def build_examples_database(db_path):
    """
    Create the examples database at db_path: a copy of the pre-built
    template if the test runner provides one, otherwise built from the CSVs.
    """
    template_path = os.environ.get(DB_TEMPLATE_ENV_VAR)
    if template_path and os.path.exists(template_path):
        shutil.copyfile(template_path, db_path)
        return

    csv_path = os.path.join(REPO_DIRECTORY, "db", "csvs_test_examples")
    create_database.main(
        [
            "--database",
            db_path,
            "--db_schema",
            os.path.join(REPO_DIRECTORY, "db", "db_schema.sql"),
            "--data_directory",
            os.path.join(REPO_DIRECTORY, "db", "data"),
        ]
    )
    port_csvs_to_db.main(["--database", db_path, "--csv_location", csv_path, "--quiet"])
    scenario.main(
        [
            "--database",
            db_path,
            "--csv_path",
            os.path.join(csv_path, "scenarios.csv"),
            "--quiet",
        ]
    )


def add_fixed_capacity_portfolio(conn, from_portfolio_id, new_portfolio_id):
    """
    Add a project portfolio that is a copy of another with its gen_new_lin
    projects as gen_spec, and return those projects.
    """
    conn.execute(
        "INSERT INTO subscenarios_project_portfolios "
        "(project_portfolio_scenario_id, name) VALUES (?, ?);",
        (new_portfolio_id, "candidates_as_gen_spec_{}".format(new_portfolio_id)),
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
        (new_portfolio_id, from_portfolio_id),
    )

    return [
        row[0]
        for row in conn.execute(
            "SELECT project FROM inputs_project_portfolios "
            "WHERE project_portfolio_scenario_id = ? "
            "AND capacity_type = 'gen_new_lin' ORDER BY project;",
            (from_portfolio_id,),
        )
    ]


def copy_csv_directory_files(csv_location):
    """
    Make a CSV directory with the examples' csv_structure.csv and
    scenarios.csv (and no inputs), and return its path.
    """
    os.makedirs(csv_location)
    for filename in ["csv_structure.csv", "scenarios.csv"]:
        shutil.copyfile(
            os.path.join(REPO_DIRECTORY, "db", "csvs_test_examples", filename),
            os.path.join(csv_location, filename),
        )

    return csv_location


def read_scenarios_csv_header(csv_location):
    with open(os.path.join(csv_location, "scenarios.csv"), "r", newline="") as f:
        return next(csv.reader(f))


def list_subscenario_csvs(csv_location):
    """
    :return: sorted list of the files in the CSV directory's project
        specified-capacity directory
    """
    directory = os.path.join(csv_location, "project", "capacity", "specified_capacity")

    return sorted(os.listdir(directory)) if os.path.isdir(directory) else []


def run_config(test_class, config):
    """
    Write the config to a file in the test class's temporary directory,
    load it, run it, and return main()'s (converged, cycles_run, history).
    Further arguments can be given in config["_arguments"].
    """
    arguments = config.pop("_arguments", [])
    config_path = os.path.join(
        test_class.tmp_dir.name, "{}.json".format(config["run_name"])
    )
    with open(config_path, "w") as f:
        json.dump(config, f)
    with contextlib.redirect_stdout(io.StringIO()):
        return run_iterations(
            [
                "--database",
                test_class.db_path,
                "--load_config",
                config_path,
                "--config_name",
                config["run_name"],
                "--quiet",
            ]
            + arguments
        )


def query(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


class TestCapacityExpansionToProductionCost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "examples.db")
        cls.scenario_location = os.path.join(cls.tmp_dir.name, "scenarios")
        os.makedirs(cls.scenario_location)

        build_examples_database(db_path=cls.db_path)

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
        cls.candidate_projects = add_fixed_capacity_portfolio(
            conn=conn,
            from_portfolio_id=capex["portfolio"],
            new_portfolio_id=FIXED_PORTFOLIO_ID,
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
        cls.config = {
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
                            "to_step": ["production_cost", "production_cost_2"],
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
        }
        # The loop also keeps a CSV directory in sync with the database
        cls.loop_csv_location = copy_csv_directory_files(
            csv_location=os.path.join(cls.tmp_dir.name, "loop_csvs")
        )
        cls.csv_arguments = ["--csv_location", cls.loop_csv_location]
        cls.scenarios_csv_before = read_scenarios_csv_header(cls.loop_csv_location)
        cls.converged, cls.cycles_run, cls.history = run_config(
            cls, dict(cls.config, _arguments=cls.csv_arguments)
        )
        cls.capex_id = cls.history["capacity_expansion"][-1]["scenario_id"]
        cls.pcm_id = cls.history["production_cost"][-1]["scenario_id"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()

    def query(self, sql, params=()):
        return query(self.db_path, sql, params)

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

    def test_loop_keeps_the_csv_directory_in_sync(self):
        # One CSV (and description) for the capacity subscenario the two
        # production cost steps share, under its ID in the database
        capacity_id, name = self.query(
            "SELECT project_specified_capacity_scenario_id, name "
            "FROM subscenarios_project_specified_capacity WHERE name LIKE ?;",
            (self.run_name + "_cycle%",),
        )[0]
        self.assertEqual(
            list_subscenario_csvs(self.loop_csv_location),
            [
                "{}_{}.csv".format(capacity_id, name),
                "{}_{}.txt".format(capacity_id, name),
            ],
        )
        # The run's three scenarios are the scenarios CSV's new last columns
        self.assertEqual(
            read_scenarios_csv_header(self.loop_csv_location),
            self.scenarios_csv_before
            + [
                "{}_{}_c1".format(base, self.run_name)
                for base in [
                    CAPACITY_EXPANSION_EXAMPLE,
                    PRODUCTION_COST_BASE,
                    SECOND_PRODUCTION_COST_BASE,
                ]
            ],
        )

        # The CSV rebuilds the subscenario the production cost runs used
        rebuilt_db_path = os.path.join(self.tmp_dir.name, "rebuilt_from_loop.db")
        if os.path.exists(rebuilt_db_path):
            os.remove(rebuilt_db_path)
        build_examples_database(db_path=rebuilt_db_path)
        port_csvs_to_db.main(
            [
                "--database",
                rebuilt_db_path,
                "--csv_location",
                self.loop_csv_location,
                "--subscenario",
                "project_specified_capacity_scenario_id",
                "--subscenario_id",
                str(capacity_id),
                "--quiet",
            ]
        )
        sql = (
            "SELECT * FROM inputs_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ? "
            "ORDER BY project, period;"
        )
        self.assertTrue(self.query(sql, (capacity_id,)))
        self.assertEqual(
            query(rebuilt_db_path, sql, (capacity_id,)),
            self.query(sql, (capacity_id,)),
        )

    def test_manual_pass_gives_the_same_inputs_and_solution(self):
        # gridpath_pass_results from the solved capacity-expansion scenario
        # to the production cost base, then an ordinary run of the result
        capex_name = self.history["capacity_expansion"][-1]["scenario_name"]
        manual_scenario = "production_cost_from_manual_pass"
        with contextlib.redirect_stdout(io.StringIO()):
            result = pass_results(
                [
                    "--database",
                    self.db_path,
                    "--from_scenario",
                    capex_name,
                    "--to_scenario",
                    PRODUCTION_COST_BASE,
                    "--link",
                    "project_specified_capacity",
                    "--name",
                    "manual",
                    "--new_scenario",
                    manual_scenario,
                ]
            )
            run_end_to_end.main(
                [
                    "--database",
                    self.db_path,
                    "--scenario",
                    manual_scenario,
                    "--scenario_location",
                    self.scenario_location,
                    "--quiet",
                    "--mute_solver_output",
                ]
            )

        # The same inputs as the loop's pass created ...
        inputs_sql = (
            "SELECT * FROM inputs_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ("
            "SELECT project_specified_capacity_scenario_id FROM scenarios "
            "WHERE scenario_id = ?) ORDER BY project, period;"
        )
        manual_inputs, loop_inputs = (
            [row[1:] for row in self.query(inputs_sql, (scenario_id,))]
            for scenario_id in (result["new_scenario_id"], self.pcm_id)
        )
        self.assertTrue(manual_inputs)
        self.assertEqual(manual_inputs, loop_inputs)
        # ... in a subscenario of its own, named for the manual pass
        self.assertEqual(
            self.query(
                "SELECT name FROM subscenarios_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (result["column_overrides"]["project_specified_capacity_scenario_id"],),
            ),
            [("manual_from_{}".format(capex_name),)],
        )
        # ... and the same solution
        self.assertEqual(
            self.get_capacities(result["new_scenario_id"]),
            self.get_capacities(self.capex_id),
        )

    def test_repeated_pass_with_portfolio_link_gives_the_same_solution(self):
        # The production cost scenario starts as a plain copy of the
        # capacity-expansion scenario: the portfolio link makes its
        # candidates fixed-capacity projects. The same command, twice, as
        # after two solves of the source; the scenario is run after the second
        repeated_scenario = "production_cost_from_repeated_pass"
        conn = sqlite3.connect(self.db_path)
        create_scenario_variant(
            conn=conn,
            base_scenario_name=CAPACITY_EXPANSION_EXAMPLE,
            variant_scenario_name=repeated_scenario,
            variant_description="Target of a repeated pass.",
            column_overrides={},
        )
        conn.close()
        with contextlib.redirect_stdout(io.StringIO()):
            first, second = (
                pass_results(
                    [
                        "--database",
                        self.db_path,
                        "--from_scenario",
                        self.history["capacity_expansion"][-1]["scenario_name"],
                        "--to_scenario",
                        repeated_scenario,
                        "--link",
                        "project_portfolio",
                        "--params",
                        '{"exclude_unbuilt": true}',
                        "--link",
                        "project_specified_capacity",
                        "--params",
                        json.dumps(
                            {
                                "base_project_specified_capacity_scenario_id": (
                                    WILDCARD_CAPACITY_ID
                                ),
                                "exclude_unbuilt": True,
                            }
                        ),
                        "--name",
                        "repeated",
                        "--replace",
                        "--update_scenario",
                        repeated_scenario,
                    ]
                )
                for _ in range(2)
            )
            run_end_to_end.main(
                [
                    "--database",
                    self.db_path,
                    "--scenario",
                    repeated_scenario,
                    "--scenario_location",
                    self.scenario_location,
                    "--quiet",
                    "--mute_solver_output",
                ]
            )
        self.assertEqual(first["column_overrides"], second["column_overrides"])
        self.assertEqual(
            sorted(second["replaced"]),
            [
                "project_portfolio_scenario_id",
                "project_specified_capacity_scenario_id",
            ],
        )

        ((scenario_id, objective),) = self.query(
            "SELECT scenario_id, objective_function_value FROM results_scenario "
            "JOIN scenarios USING (scenario_id) WHERE scenario_name = ?;",
            (repeated_scenario,),
        )
        # The capacity-expansion run's capacities, without the candidates it
        # did not build, all as specified projects
        capex = self.get_capacities(self.capex_id)
        built = {project for (project, _), mw in capex.items() if mw > 1e-6}
        capacities = self.get_capacities(scenario_id)
        self.assertEqual(
            sorted(capacities),
            sorted(
                key
                for key in capex
                if key[0] in built or key[0] not in self.candidate_projects
            ),
        )
        for key, capacity in capacities.items():
            self.assertAlmostEqual(capacity, capex[key], places=6, msg=key)
        self.assertEqual(
            self.query(
                "SELECT DISTINCT capacity_type FROM results_project_period "
                "WHERE scenario_id = ?;",
                (scenario_id,),
            ),
            [("gen_spec",)],
        )
        # ... and the objective of the run with a hand-written portfolio
        ((loop_objective,),) = self.query(
            "SELECT objective_function_value FROM results_scenario "
            "WHERE scenario_id = ?;",
            (self.pcm_id,),
        )
        self.assertAlmostEqual(objective / loop_objective, 1.0, places=6)

    def test_manual_pass_csvs_rebuild_the_same_inputs_and_scenario(self):
        # gridpath_pass_results with --csv_location, then the written CSVs
        # loaded into a fresh examples database with the ordinary loaders:
        # same subscenario, under the same ID, and same scenario
        csv_location = copy_csv_directory_files(
            csv_location=os.path.join(self.tmp_dir.name, "csvs")
        )
        new_scenario = "capex_w_its_own_build_passed_back"
        with contextlib.redirect_stdout(io.StringIO()):
            result = pass_results(
                [
                    "--database",
                    self.db_path,
                    "--from_scenario",
                    self.history["capacity_expansion"][-1]["scenario_name"],
                    "--to_scenario",
                    CAPACITY_EXPANSION_EXAMPLE,
                    "--link",
                    "project_specified_capacity",
                    "--name",
                    "csv_round_trip",
                    "--new_scenario",
                    new_scenario,
                    "--csv_location",
                    csv_location,
                ]
            )
        new_id = result["column_overrides"]["project_specified_capacity_scenario_id"]

        rebuilt_db_path = os.path.join(self.tmp_dir.name, "rebuilt.db")
        build_examples_database(db_path=rebuilt_db_path)
        port_csvs_to_db.main(
            [
                "--database",
                rebuilt_db_path,
                "--csv_location",
                csv_location,
                "--subscenario",
                "project_specified_capacity_scenario_id",
                "--subscenario_id",
                str(new_id),
                "--quiet",
            ]
        )
        scenario.main(
            [
                "--database",
                rebuilt_db_path,
                "--csv_path",
                os.path.join(csv_location, "scenarios.csv"),
                "--scenario",
                new_scenario,
                "--quiet",
            ]
        )

        for sql, params in [
            (
                "SELECT * FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ? "
                "ORDER BY project, period;",
                (new_id,),
            ),
            (
                "SELECT name, description "
                "FROM subscenarios_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (new_id,),
            ),
        ]:
            in_database = self.query(sql, params)
            self.assertTrue(in_database)
            self.assertEqual(query(rebuilt_db_path, sql, params), in_database)

        # The feature and subscenario columns (the scenarios CSV's rows)
        with open(os.path.join(csv_location, "scenarios.csv"), "r", newline="") as f:
            columns = [row[0] for row in list(csv.reader(f))[1:]]
        scenario_sql = "SELECT {} FROM scenarios WHERE scenario_name = ?;".format(
            ", ".join(columns)
        )
        in_database = self.query(scenario_sql, (new_scenario,))
        self.assertEqual(len(in_database), 1)
        self.assertEqual(
            in_database[0][columns.index("project_specified_capacity_scenario_id")],
            new_id,
        )
        self.assertEqual(
            query(rebuilt_db_path, scenario_sql, (new_scenario,)), in_database
        )

    def test_z_rerun_needs_overwrite_and_leaves_nothing_behind(self):
        # (Named to run last: it replaces the first run's scenarios.)
        # Without --overwrite, a re-run stops at the first existing scenario
        with self.assertRaisesRegex(ValueError, "already"):
            run_config(self, dict(self.config, _arguments=self.csv_arguments))
        csvs_before = list_subscenario_csvs(self.loop_csv_location)

        scenarios_before = self.query("SELECT COUNT(*) FROM scenarios;")
        first_capacity_id = self.query(
            "SELECT project_specified_capacity_scenario_id FROM scenarios "
            "WHERE scenario_id = ?;",
            (self.pcm_id,),
        )[0][0]

        _, cycles_run, history = run_config(
            self, dict(self.config, _arguments=["--overwrite"] + self.csv_arguments)
        )
        self.assertEqual(cycles_run, 1)

        # The CSV directory followed the database: the first run's capacity
        # CSV is gone, the re-run's is there, and the scenarios CSV still
        # has each of the run's scenarios once
        self.assertEqual(len(csvs_before), 2)
        csvs_after = list_subscenario_csvs(self.loop_csv_location)
        self.assertEqual(len(csvs_after), 2)
        self.assertFalse(set(csvs_after) & set(csvs_before))
        self.test_loop_keeps_the_csv_directory_in_sync()

        # Same number of scenarios; the first run's capacity subscenario
        # and its rows are gone, and the re-run's is the only one
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM scenarios;"), scenarios_before
        )
        run_subscenarios = self.query(
            "SELECT project_specified_capacity_scenario_id "
            "FROM subscenarios_project_specified_capacity WHERE name LIKE ?;",
            (self.run_name + "_cycle%",),
        )
        self.assertEqual(len(run_subscenarios), 1)
        self.assertNotEqual(run_subscenarios[0][0], first_capacity_id)
        self.assertEqual(
            self.query(
                "SELECT COUNT(*) FROM inputs_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (first_capacity_id,),
            ),
            [(0,)],
        )
        # What a manual pass (gridpath_pass_results) created is not the
        # run's to delete
        self.assertEqual(
            self.query(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity "
                "WHERE name LIKE 'manual_from_%';"
            ),
            self.query(
                "SELECT COUNT(*) FROM scenarios "
                "WHERE scenario_name = 'production_cost_from_manual_pass';"
            ),
        )
        # The base subscenario is untouched, and the log holds one run
        self.assertEqual(
            self.query(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (WILDCARD_CAPACITY_ID,),
            ),
            [(1,)],
        )
        log_path = os.path.join(
            self.tmp_dir.name, "{}_iteration_log.csv".format(self.run_name)
        )
        with open(log_path, "r") as f:
            self.assertEqual(len(f.read().splitlines()), 4)
        # ... and the re-run solved the same problem
        self.assertEqual(
            self.get_capacities(history["production_cost"][-1]["scenario_id"]),
            self.get_capacities(history["capacity_expansion"][-1]["scenario_id"]),
        )


TX_CAPACITY_EXPANSION_EXAMPLE = "2periods_new_build_2zones_new_build_transmission"
TX_CAPACITY_EXPANSION_BASE = "tx_capex_w_zero_build_candidate"
TX_PRODUCTION_COST_BASE = "tx_capex_as_production_cost"
SWAPPED_PRODUCTION_COST_BASE = "tx_capex_as_production_cost_periods_swapped"
TX_FIXED_PORTFOLIO_ID = 9003
FIXED_TX_PORTFOLIO_ID = 9004
ZERO_POTENTIAL_ID = 9005
# The example's very large cost coefficients make HiGHS's default dual
# simplex fail on some of the fixed-capacity problems; these solver options
# (no presolve, Dantzig pricing) are the ones other examples use for that
HIGHS_ROBUST_SOLVER_OPTIONS_ID = 5
# Kept from being built in the capacity-expansion run
ZERO_BUILD_CANDIDATE = "Gas_CCGT_new"


class TestTransmissionZeroBuildAndPeriodMap(unittest.TestCase):
    """
    A capacity-expansion example with candidate generators in two zones and
    a candidate transmission line, feeding two production cost runs through
    both capacity links:

    * one with the same periods, in which the candidate line is tx_spec and
      one candidate generator, capped at zero in the capacity-expansion
      run, is passed as a 0-MW gen_spec project;
    * one with a period_map that swaps the two periods' capacities.
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "examples.db")
        cls.scenario_location = os.path.join(cls.tmp_dir.name, "scenarios")
        os.makedirs(cls.scenario_location)
        build_examples_database(db_path=cls.db_path)

        conn = sqlite3.connect(cls.db_path)
        project_portfolio_id, tx_portfolio_id = conn.execute(
            "SELECT project_portfolio_scenario_id, "
            "transmission_portfolio_scenario_id "
            "FROM scenarios WHERE scenario_name = ?;",
            (TX_CAPACITY_EXPANSION_EXAMPLE,),
        ).fetchone()
        cls.periods = [
            row[0]
            for row in conn.execute(
                "SELECT period FROM inputs_temporal_periods "
                "WHERE temporal_scenario_id = (SELECT temporal_scenario_id "
                "FROM scenarios WHERE scenario_name = ?) ORDER BY period;",
                (TX_CAPACITY_EXPANSION_EXAMPLE,),
            )
        ]

        # Capacity expansion with one candidate capped at zero
        conn.execute(
            "INSERT INTO subscenarios_project_new_potential "
            "(project_new_potential_scenario_id, name) VALUES (?, ?);",
            (ZERO_POTENTIAL_ID, "one_candidate_capped_at_zero"),
        )
        conn.executemany(
            "INSERT INTO inputs_project_new_potential "
            "(project_new_potential_scenario_id, project, period, "
            "max_capacity_power) VALUES (?, ?, ?, 0);",
            [(ZERO_POTENTIAL_ID, ZERO_BUILD_CANDIDATE, p) for p in cls.periods],
        )
        conn.commit()
        create_scenario_variant(
            conn=conn,
            base_scenario_name=TX_CAPACITY_EXPANSION_EXAMPLE,
            variant_scenario_name=TX_CAPACITY_EXPANSION_BASE,
            variant_description="One candidate capped at zero.",
            column_overrides={"project_new_potential_scenario_id": ZERO_POTENTIAL_ID},
        )

        # Production cost: candidate generators as gen_spec, candidate
        # lines as tx_spec
        cls.candidate_projects = add_fixed_capacity_portfolio(
            conn=conn,
            from_portfolio_id=project_portfolio_id,
            new_portfolio_id=TX_FIXED_PORTFOLIO_ID,
        )
        conn.execute(
            "INSERT INTO subscenarios_transmission_portfolios "
            "(transmission_portfolio_scenario_id, name) VALUES (?, ?);",
            (FIXED_TX_PORTFOLIO_ID, "candidate_lines_as_tx_spec"),
        )
        conn.execute(
            """
            INSERT INTO inputs_transmission_portfolios
            (transmission_portfolio_scenario_id, transmission_line,
            capacity_type)
            SELECT ?, transmission_line,
                CASE WHEN capacity_type = 'tx_new_lin' THEN 'tx_spec'
                    ELSE capacity_type END
            FROM inputs_transmission_portfolios
            WHERE transmission_portfolio_scenario_id = ?;
            """,
            (FIXED_TX_PORTFOLIO_ID, tx_portfolio_id),
        )
        conn.commit()
        for base in [TX_PRODUCTION_COST_BASE, SWAPPED_PRODUCTION_COST_BASE]:
            create_scenario_variant(
                conn=conn,
                base_scenario_name=TX_CAPACITY_EXPANSION_EXAMPLE,
                variant_scenario_name=base,
                variant_description="Candidates as gen_spec and tx_spec.",
                column_overrides={
                    "project_portfolio_scenario_id": TX_FIXED_PORTFOLIO_ID,
                    "transmission_portfolio_scenario_id": FIXED_TX_PORTFOLIO_ID,
                    "solver_options_id": HIGHS_ROBUST_SOLVER_OPTIONS_ID,
                },
            )
        conn.close()

        first, second = cls.periods
        swap = {str(first): second, str(second): first}
        cls.converged, cls.cycles_run, cls.history = run_config(
            cls,
            {
                "run_name": "tx_capex_to_pcm",
                "max_cycles": 1,
                "e2e_arguments": [
                    "--scenario_location",
                    cls.scenario_location,
                    "--mute_solver_output",
                ],
                "steps": [
                    {
                        "name": "capacity_expansion",
                        "base_scenario": TX_CAPACITY_EXPANSION_BASE,
                        "data_links": [
                            {
                                "type": "project_specified_capacity",
                                "to_step": "production_cost",
                            },
                            {
                                "type": "transmission_specified_capacity",
                                "to_step": "production_cost",
                            },
                            {
                                "type": "project_specified_capacity",
                                "to_step": "production_cost_swapped",
                                "params": {"period_map": swap},
                            },
                            {
                                "type": "transmission_specified_capacity",
                                "to_step": "production_cost_swapped",
                                "params": {"period_map": swap},
                            },
                        ],
                    },
                    {
                        "name": "production_cost",
                        "base_scenario": TX_PRODUCTION_COST_BASE,
                    },
                    {
                        "name": "production_cost_swapped",
                        "base_scenario": SWAPPED_PRODUCTION_COST_BASE,
                    },
                ],
            },
        )
        cls.capex_id = cls.history["capacity_expansion"][-1]["scenario_id"]
        cls.pcm_id = cls.history["production_cost"][-1]["scenario_id"]
        cls.swapped_id = cls.history["production_cost_swapped"][-1]["scenario_id"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()

    def get_project_capacities(self, scenario_id):
        return {
            (project, period): capacity_mw
            for project, period, capacity_mw in query(
                self.db_path,
                "SELECT project, period, capacity_mw "
                "FROM results_project_period WHERE scenario_id = ?;",
                (scenario_id,),
            )
        }

    def get_line_capacities(self, scenario_id):
        return {
            (line, period): (min_mw, max_mw)
            for line, period, min_mw, max_mw in query(
                self.db_path,
                "SELECT transmission_line, period, min_mw, max_mw "
                "FROM results_transmission_period WHERE scenario_id = ?;",
                (scenario_id,),
            )
        }

    def assert_same_capacities(self, actual, expected):
        self.assertEqual(sorted(actual.keys()), sorted(expected.keys()))
        for key, values in expected.items():
            for value, actual_value in zip(
                values if isinstance(values, tuple) else (values,),
                actual[key] if isinstance(actual[key], tuple) else (actual[key],),
            ):
                self.assertAlmostEqual(actual_value, value, places=6, msg=key)

    def test_all_three_runs_completed(self):
        self.assertEqual(
            query(
                self.db_path,
                "SELECT run_status_name FROM scenarios "
                "JOIN mod_run_status_types USING (run_status_id) "
                "WHERE scenario_id IN (?, ?, ?);",
                (self.capex_id, self.pcm_id, self.swapped_id),
            ),
            [("complete",)] * 3,
        )

    def test_capacity_expansion_builds_a_line_and_not_the_capped_candidate(self):
        # Guards: there is something to pass, and the zero-build case is
        # really in the run
        new_line_capacities = query(
            self.db_path,
            "SELECT max_mw FROM results_transmission_period "
            "WHERE scenario_id = ? AND tx_capacity_type = 'tx_new_lin';",
            (self.capex_id,),
        )
        self.assertTrue(new_line_capacities)
        self.assertGreater(max(row[0] for row in new_line_capacities), 0)

        capped = [
            capacity
            for (project, period), capacity in self.get_project_capacities(
                self.capex_id
            ).items()
            if project == ZERO_BUILD_CANDIDATE
        ]
        self.assertTrue(capped)
        self.assertEqual(max(capped), 0)

    def test_production_cost_uses_project_and_line_capacities(self):
        self.assert_same_capacities(
            self.get_project_capacities(self.pcm_id),
            self.get_project_capacities(self.capex_id),
        )
        self.assert_same_capacities(
            self.get_line_capacities(self.pcm_id),
            self.get_line_capacities(self.capex_id),
        )
        self.assertEqual(
            query(
                self.db_path,
                "SELECT DISTINCT tx_capacity_type FROM results_transmission_period "
                "WHERE scenario_id = ?;",
                (self.pcm_id,),
            ),
            [("tx_spec",)],
        )

    def test_zero_build_candidate_is_a_zero_mw_project_in_production_cost(self):
        pcm = self.get_project_capacities(self.pcm_id)
        for period in self.periods:
            if (ZERO_BUILD_CANDIDATE, period) in self.get_project_capacities(
                self.capex_id
            ):
                self.assertEqual(pcm[(ZERO_BUILD_CANDIDATE, period)], 0)
        self.assertEqual(
            query(
                self.db_path,
                "SELECT COALESCE(SUM(ABS(power_mw)), 0) "
                "FROM results_project_timepoint "
                "WHERE scenario_id = ? AND project = ?;",
                (self.pcm_id, ZERO_BUILD_CANDIDATE),
            ),
            [(0,)],
        )

    def test_production_cost_reproduces_operating_costs(self):
        columns = " + ".join(
            "COALESCE({}, 0)".format(column)
            for column in OPERATING_COST_COLUMNS + ["Total_Hurdle_Cost"]
        )
        capex_cost, pcm_cost = (
            query(
                self.db_path,
                "SELECT {} FROM results_system_costs WHERE scenario_id = ?;".format(
                    columns
                ),
                (scenario_id,),
            )[0][0]
            for scenario_id in (self.capex_id, self.pcm_id)
        )
        self.assertGreater(capex_cost, 0)
        self.assertAlmostEqual(pcm_cost / capex_cost, 1.0, places=6)

    def test_period_map_swaps_the_periods_capacities(self):
        first, second = self.periods
        swap = {first: second, second: first}
        for get_capacities in [self.get_project_capacities, self.get_line_capacities]:
            capex = get_capacities(self.capex_id)
            candidates = {
                (name, swap[period]): values for (name, period), values in capex.items()
            }
            self.assert_same_capacities(get_capacities(self.swapped_id), candidates)
        # Guard: the swap changes something
        capex = self.get_project_capacities(self.capex_id)
        self.assertTrue(
            any(
                capex.get((project, first)) != capex.get((project, second))
                for project in self.candidate_projects
            )
        )


if __name__ == "__main__":
    unittest.main()
