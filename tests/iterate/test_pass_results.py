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
gridpath_pass_results: applying data links once between two existing
scenarios. (A pass between real, solved scenarios is in
test_capacity_expansion_to_production_cost.)
"""

import contextlib
import csv
import io
import os
import sqlite3
import tempfile
import unittest

from gridpath.iterate.pass_results import (
    get_links,
    main,
    parse_arguments,
    pass_results,
)
from tests.iterate.common_fixtures import (
    DB_SCHEMA,
    add_load_balance_result,
    add_project_period_result,
    add_scenario,
    add_temporal_structure,
    add_transmission_period_result,
)

REQUIRED_ARGUMENTS = ["--from_scenario", "capex", "--to_scenario", "pcm"]


class TestArguments(unittest.TestCase):
    def parse_links(self, arguments):
        return get_links(
            parse_arguments(REQUIRED_ARGUMENTS + arguments).links_and_params
        )

    def test_each_params_belongs_to_the_link_before_it(self):
        self.assertEqual(
            self.parse_links(
                [
                    "--link",
                    "project_specified_capacity",
                    "--params",
                    '{"capacity_types": ["gen_new_lin"]}',
                    "--link",
                    "transmission_specified_capacity",
                    "--link",
                    "unserved_energy_to_temporal_structure_csv",
                    "--params",
                    '{"unserved_energy_threshold_mw": 1}',
                ]
            ),
            [
                {
                    "type": "project_specified_capacity",
                    "params": {"capacity_types": ["gen_new_lin"]},
                },
                {"type": "transmission_specified_capacity", "params": {}},
                {
                    "type": "unserved_energy_to_temporal_structure_csv",
                    "params": {"unserved_energy_threshold_mw": 1},
                },
            ],
        )

    def test_params_before_any_link_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "must come after the --link"):
            self.parse_links(["--params", "{}", "--link", "a_link"])

    def test_two_params_for_one_link_is_an_error(self):
        with self.assertRaisesRegex(ValueError, "More than one --params"):
            self.parse_links(["--link", "a_link", "--params", "{}", "--params", "{}"])

    def test_params_must_be_a_json_object(self):
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            self.parse_links(["--link", "a_link", "--params", "{capacity_types}"])
        with self.assertRaisesRegex(ValueError, "must be a JSON object"):
            self.parse_links(["--link", "a_link", "--params", '["gen_new_lin"]'])

    def test_link_and_scenarios_are_required(self):
        for arguments in [
            REQUIRED_ARGUMENTS,
            ["--from_scenario", "capex", "--link", "a_link"],
            ["--to_scenario", "pcm", "--link", "a_link"],
            REQUIRED_ARGUMENTS + ["--link", "a_link", "--no_such_argument"],
        ]:
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parse_arguments(arguments)


class TestPassResults(unittest.TestCase):
    """
    A solved capacity-expansion scenario ("capex": one existing and one
    candidate project, one candidate line) and a production cost scenario
    ("pcm") with a base specified-capacity subscenario for the existing
    project.
    """

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.conn = sqlite3.connect(self.db_path)
        self.conn.executescript(DB_SCHEMA)

        # The command's connection enforces foreign keys, and new scenarios
        # get status 0
        self.conn.execute("INSERT INTO mod_run_status_types VALUES (0, 'not_run');")
        self.conn.execute(
            "INSERT INTO mod_validation_status_types VALUES (0, 'not_validated');"
        )
        add_temporal_structure(self.conn, temporal_scenario_id=1)
        self.capex_id = add_scenario(self.conn, "capex", temporal_scenario_id=1)
        self.conn.execute(
            "INSERT INTO subscenarios_project_specified_capacity "
            "(project_specified_capacity_scenario_id, name) VALUES (1, 'base');"
        )
        self.conn.execute(
            "INSERT INTO inputs_project_specified_capacity "
            "(project_specified_capacity_scenario_id, project, period, "
            "specified_capacity_mw) VALUES (1, 'Gas', 0, 10);"
        )
        self.pcm_id = add_scenario(
            self.conn,
            "pcm",
            temporal_scenario_id=1,
            project_specified_capacity_scenario_id=1,
        )
        add_project_period_result(self.conn, self.capex_id, "Gas", 2020, 10.0)
        add_project_period_result(
            self.conn, self.capex_id, "Gas_new", 2020, 30.0, capacity_type="gen_new_lin"
        )
        add_transmission_period_result(
            self.conn, self.capex_id, "Tx_new", 2020, -50.0, 50.0
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        self.tmp_dir.cleanup()

    def run_command(self, arguments, expect_output=True):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = main(["--database", self.db_path] + REQUIRED_ARGUMENTS + arguments)
        self.assertEqual(bool(output.getvalue()), expect_output)

        return result, output.getvalue()

    def get_project_inputs(self, subscenario_id):
        return self.conn.execute(
            "SELECT project, period, specified_capacity_mw "
            "FROM inputs_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ? "
            "ORDER BY project, period;",
            (subscenario_id,),
        ).fetchall()

    def get_scenario_names(self):
        return sorted(
            row[0] for row in self.conn.execute("SELECT scenario_name FROM scenarios;")
        )

    def test_subscenario_created_and_scenarios_left_alone(self):
        result, output = self.run_command(["--link", "project_specified_capacity"])
        self.assertEqual(
            list(result["column_overrides"]), ["project_specified_capacity_scenario_id"]
        )
        new_id = result["column_overrides"]["project_specified_capacity_scenario_id"]
        self.assertEqual(
            self.get_project_inputs(new_id),
            [("Gas", 2020, 10.0), ("Gas_new", 2020, 30.0)],
        )
        # Named for the manual pass, not as a gridpath_iterate cycle
        name, description = self.conn.execute(
            "SELECT name, description "
            "FROM subscenarios_project_specified_capacity "
            "WHERE project_specified_capacity_scenario_id = ?;",
            (new_id,),
        ).fetchone()
        self.assertEqual(name, "pass_from_capex")
        self.assertIn("gridpath_pass_results 'pass'", description)

        # Nothing else changes: no new scenario, target still on its base
        self.assertIsNone(result["new_scenario_id"])
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm"])
        self.assertEqual(
            self.conn.execute(
                "SELECT project_specified_capacity_scenario_id FROM scenarios "
                "WHERE scenario_name = 'pcm';"
            ).fetchone(),
            (1,),
        )
        self.assertIn(
            "project_specified_capacity_scenario_id = {}".format(new_id), output
        )

    def test_new_scenario_uses_all_links_results(self):
        result, output = self.run_command(
            [
                "--link",
                "project_specified_capacity",
                "--params",
                '{"capacity_types": ["gen_new_lin"]}',
                "--link",
                "transmission_specified_capacity",
                "--name",
                "study_a",
                "--new_scenario",
                "pcm_w_capex_build",
            ]
        )
        self.assertEqual(
            sorted(result["column_overrides"]),
            [
                "project_specified_capacity_scenario_id",
                "transmission_specified_capacity_scenario_id",
            ],
        )
        new_scenario = self.conn.execute(
            "SELECT scenario_id, project_specified_capacity_scenario_id, "
            "transmission_specified_capacity_scenario_id, temporal_scenario_id "
            "FROM scenarios WHERE scenario_name = 'pcm_w_capex_build';"
        ).fetchone()
        self.assertEqual(
            new_scenario,
            (
                result["new_scenario_id"],
                result["column_overrides"]["project_specified_capacity_scenario_id"],
                result["column_overrides"][
                    "transmission_specified_capacity_scenario_id"
                ],
                1,
            ),
        )
        # capacity_types reached the link: the existing project keeps its
        # period 0 base row
        self.assertEqual(
            self.get_project_inputs(new_scenario[1]),
            [("Gas", 0, 10.0), ("Gas_new", 2020, 30.0)],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT name FROM subscenarios_transmission_specified_capacity;"
            ).fetchall(),
            [("study_a_from_capex",)],
        )
        self.assertIn("Created scenario 'pcm_w_capex_build'", output)

    def test_existing_new_scenario_needs_overwrite(self):
        arguments = ["--link", "project_specified_capacity", "--new_scenario", "pcm_2"]
        first, _ = self.run_command(arguments)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.run_command(arguments)
        # ... and the refused call created no subscenario
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
            ).fetchone(),
            (2,),
        )
        second, _ = self.run_command(arguments + ["--overwrite"])
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm", "pcm_2"])
        self.assertNotEqual(
            second["column_overrides"]["project_specified_capacity_scenario_id"],
            first["column_overrides"]["project_specified_capacity_scenario_id"],
        )

    def test_nothing_written_when_a_link_fails(self):
        # The transmission link fails: no transmission results for "pcm"
        with self.assertRaisesRegex(ValueError, "No transmission capacity results"):
            pass_results(
                conn=self.conn,
                from_scenario="pcm",
                to_scenario="pcm",
                links=[
                    {"type": "transmission_specified_capacity", "params": {}},
                ],
                quiet=True,
            )
        add_project_period_result(self.conn, self.pcm_id, "Gas", 2020, 10.0)
        self.conn.commit()
        with self.assertRaises(ValueError):
            pass_results(
                conn=self.conn,
                from_scenario="pcm",
                to_scenario="pcm",
                links=[
                    {"type": "project_specified_capacity", "params": {}},
                    {"type": "transmission_specified_capacity", "params": {}},
                ],
                new_scenario="never_created",
                quiet=True,
            )
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm"])

    def test_unknown_scenario_or_link_is_an_error(self):
        for arguments, message in [
            (dict(from_scenario="no_such"), "Source scenario 'no_such' not found"),
            (dict(to_scenario="no_such"), "Target scenario 'no_such' not found"),
            (dict(links=[]), "No data links"),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                pass_results(
                    **dict(
                        dict(
                            conn=self.conn,
                            from_scenario="capex",
                            to_scenario="pcm",
                            links=[
                                {"type": "project_specified_capacity", "params": {}}
                            ],
                        ),
                        **arguments,
                    )
                )
        with self.assertRaises(Exception) as context:
            self.run_command(["--link", "no_such_link"])
        self.assertIn("no_such_link", str(context.exception))

    def test_quiet_prints_nothing(self):
        self.run_command(
            ["--link", "project_specified_capacity", "--quiet"], expect_output=False
        )

    def test_conditions_link_gives_run_arguments(self):
        add_load_balance_result(
            self.conn, self.capex_id, 101, 5.0, weather_iteration=2010
        )
        self.conn.commit()
        result, output = self.run_command(
            [
                "--link",
                "unserved_energy_to_temporal_structure_csv",
                "--new_scenario",
                "pcm_conditions",
            ]
        )
        # The CSV goes next to the database, but SQLite may spell that
        # folder differently from tempfile (macOS resolves the /var ->
        # /private/var symlink; Windows can keep an 8.3 short name such as
        # RUNNER~1), so compare the file itself rather than the path string
        csv_path = os.path.join(
            self.tmp_dir.name, "pass_from_capex_temporal_structure.csv"
        )
        self.assertEqual(
            result["e2e_arguments"][:2],
            [
                "--temporal_structure_csv_overwrite",
                "--temporal_structure_csv_path",
            ],
        )
        self.assertEqual(len(result["e2e_arguments"]), 3)
        self.assertTrue(os.path.samefile(result["e2e_arguments"][2], csv_path))
        with open(csv_path, "r") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 1)
        self.assertFalse(result["skip"])
        self.assertEqual(result["column_overrides"], {})
        self.assertIsNotNone(result["new_scenario_id"])
        self.assertIn("Run scenario 'pcm_conditions' with", output)
        self.assertIn("--temporal_structure_csv_path", output)

    def test_conditions_link_with_nothing_to_rerun(self):
        add_load_balance_result(self.conn, self.capex_id, 101, 0.0)
        self.conn.commit()
        result, output = self.run_command(
            [
                "--link",
                "unserved_energy_to_temporal_structure_csv",
                "--new_scenario",
                "pcm_conditions",
            ]
        )
        self.assertTrue(result["skip"])
        self.assertIsNone(result["new_scenario_id"])
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm"])
        self.assertIn("Nothing to run", output)
        self.assertIn("'pcm_conditions' was not created", output)


if __name__ == "__main__":
    unittest.main()
