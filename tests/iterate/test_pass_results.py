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
from unittest import mock

from gridpath.iterate.input_csvs import (
    get_subscenario_csv_structure,
    read_csv_structure,
)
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


class PassResultsFixture:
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


class TestPassResults(PassResultsFixture, unittest.TestCase):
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


class CsvDirectoryFixture(PassResultsFixture):
    """
    The same scenarios, with a CSV directory to keep in sync: its
    csv_structure.csv has the two capacity subscenarios, and its scenarios
    CSV has the "pcm" scenario.
    """

    def setUp(self):
        super().setUp()
        self.csv_location = os.path.join(self.tmp_dir.name, "csvs")
        os.makedirs(self.csv_location)
        with open(os.path.join(self.csv_location, "csv_structure.csv"), "w") as f:
            f.write(
                "path,feature,subscenario,table,subscenario_type,custom_method,"
                "sub_input_flag,sub_input_column,filename,cols_to_exclude_str,"
                "base_table,base_subscenario\n"
                "temporal,core,temporal_scenario_id,temporal,dir_subsc_only,,0,,,"
                "ignore,,\n"
                "project/capacity/specified_capacity,data_dependent,"
                "project_specified_capacity_scenario_id,"
                "project_specified_capacity,simple,,0,,,,,\n"
                "transmission/capacity/specified_capacity,transmission,"
                "transmission_specified_capacity_scenario_id,"
                "transmission_specified_capacity,simple,,0,,,,,\n"
            )
        self.scenarios_csv = os.path.join(self.csv_location, "scenarios.csv")
        with open(self.scenarios_csv, "w", newline="") as f:
            f.write(
                "optional_feature_or_subscenarios,pcm,other\r\n"
                "of_transmission,,1\r\n"
                "temporal_scenario_id,1,1\r\n"
                "project_specified_capacity_scenario_id,1,\r\n"
                "transmission_specified_capacity_scenario_id,,7\r\n"
            )
        self.csv_arguments = ["--csv_location", self.csv_location]

    def read_scenarios_csv(self):
        with open(self.scenarios_csv, "r", newline="") as f:
            return f.read()

    def list_csv_files(self):
        return sorted(
            os.path.relpath(os.path.join(directory, filename), self.csv_location)
            for directory, _, filenames in os.walk(self.csv_location)
            for filename in filenames
        )


class TestInputCsvs(CsvDirectoryFixture, TestPassResults):
    """
    The passes above also work with a CSV directory there, and these write
    to it.
    """

    def test_subscenario_csv_matches_the_database(self):
        result, output = self.run_command(
            ["--link", "project_specified_capacity"] + self.csv_arguments
        )
        new_id = result["column_overrides"]["project_specified_capacity_scenario_id"]
        directory = os.path.join(
            self.csv_location, "project", "capacity", "specified_capacity"
        )
        csv_path = os.path.join(directory, "{}_pass_from_capex.csv".format(new_id))
        self.assertEqual(
            result["csv_files"], [csv_path, csv_path.replace(".csv", ".txt")]
        )
        with open(csv_path, "r", newline="") as f:
            contents = f.read()
        self.assertNotIn("\r", contents)
        rows = list(csv.DictReader(io.StringIO(contents)))
        # The loader's columns: the inputs table's, in order, without the ID
        self.assertEqual(
            list(rows[0]),
            [
                row[1]
                for row in self.conn.execute(
                    "PRAGMA table_info(inputs_project_specified_capacity);"
                )
            ][1:],
        )
        self.assertEqual(
            [
                (row["project"], row["period"], row["specified_capacity_mw"])
                for row in rows
            ],
            [("Gas", "2020", "10.0"), ("Gas_new", "2020", "30.0")],
        )
        # NULLs are blank
        self.assertEqual(rows[0]["specified_stor_capacity_mwh"], "")
        with open(csv_path.replace(".csv", ".txt"), "r") as f:
            self.assertIn("gridpath_pass_results 'pass'", f.read())
        self.assertIn(csv_path, output)
        # No new scenario: the scenarios CSV is not touched
        self.assertNotIn("pass", self.read_scenarios_csv())

    def test_new_scenario_added_to_scenarios_csv(self):
        before = self.read_scenarios_csv()
        result, _ = self.run_command(
            [
                "--link",
                "project_specified_capacity",
                "--link",
                "transmission_specified_capacity",
                "--new_scenario",
                "pcm_w_capex_build",
            ]
            + self.csv_arguments
        )
        project_id, transmission_id = (
            result["column_overrides"][column]
            for column in [
                "project_specified_capacity_scenario_id",
                "transmission_specified_capacity_scenario_id",
            ]
        )
        # A new last column with the new scenario's values; the other
        # columns and the line endings as they were
        self.assertEqual(
            self.read_scenarios_csv(),
            "".join(
                "{},{}\r\n".format(line, value)
                for line, value in zip(
                    before.split("\r\n"),
                    ["pcm_w_capex_build", "", "1", project_id, transmission_id],
                )
            ),
        )
        self.assertEqual(
            self.list_csv_files(),
            sorted(
                os.path.normpath(path)
                for path in [
                    "csv_structure.csv",
                    "scenarios.csv",
                    "project/capacity/specified_capacity/"
                    "{}_pass_from_capex.csv".format(project_id),
                    "project/capacity/specified_capacity/"
                    "{}_pass_from_capex.txt".format(project_id),
                    "transmission/capacity/specified_capacity/"
                    "{}_pass_from_capex.csv".format(transmission_id),
                    "transmission/capacity/specified_capacity/"
                    "{}_pass_from_capex.txt".format(transmission_id),
                ]
            ),
        )
        self.assertEqual(result["csv_files"][-1], self.scenarios_csv)

    def test_scenarios_csv_column_replaced_with_overwrite(self):
        arguments = [
            "--link",
            "project_specified_capacity",
            "--new_scenario",
            "other",
            "--scenarios_csv",
            self.scenarios_csv,
        ] + self.csv_arguments
        before = self.read_scenarios_csv()
        with self.assertRaisesRegex(ValueError, "already has a scenario named"):
            self.run_command(arguments)
        # Refused before anything was created
        self.assertEqual(self.read_scenarios_csv(), before)
        self.assertEqual(self.list_csv_files(), ["csv_structure.csv", "scenarios.csv"])
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm"])

        result, _ = self.run_command(arguments + ["--overwrite"])
        new_id = result["column_overrides"]["project_specified_capacity_scenario_id"]
        self.assertEqual(
            self.read_scenarios_csv().split("\r\n")[:5],
            [
                "optional_feature_or_subscenarios,pcm,other",
                "of_transmission,,",
                "temporal_scenario_id,1,1",
                "project_specified_capacity_scenario_id,1,{}".format(new_id),
                "transmission_specified_capacity_scenario_id,,",
            ],
        )

    def test_name_made_safe_for_the_csv_loader(self):
        # "-" in a subscenario file name starts a default subscenario ID
        self.conn.execute(
            "UPDATE scenarios SET scenario_name = 'capex-high' "
            "WHERE scenario_name = 'capex';"
        )
        self.conn.commit()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = main(
                [
                    "--database",
                    self.db_path,
                    "--from_scenario",
                    "capex-high",
                    "--to_scenario",
                    "pcm",
                    "--link",
                    "project_specified_capacity",
                ]
                + self.csv_arguments
            )
        new_id = result["column_overrides"]["project_specified_capacity_scenario_id"]
        self.assertEqual(
            os.path.basename(result["csv_files"][0]),
            "{}_pass_from_capex_high.csv".format(new_id),
        )
        # ... and the database has the same name
        self.assertEqual(
            self.conn.execute(
                "SELECT name FROM subscenarios_project_specified_capacity "
                "WHERE project_specified_capacity_scenario_id = ?;",
                (new_id,),
            ).fetchone(),
            ("pass_from_capex_high",),
        )

    def test_out_of_sync_csv_directory_is_an_error_and_changes_nothing(self):
        directory = os.path.join(
            self.csv_location, "project", "capacity", "specified_capacity"
        )
        os.makedirs(directory)
        # The ID the database will give the new subscenario is taken
        with open(os.path.join(directory, "2_not_in_the_database.csv"), "w") as f:
            f.write("project,period\n")
        files_before = self.list_csv_files()
        with self.assertRaisesRegex(ValueError, "out of sync"):
            self.run_command(
                [
                    "--link",
                    "transmission_specified_capacity",
                    "--link",
                    "project_specified_capacity",
                    "--new_scenario",
                    "never_created",
                ]
                + self.csv_arguments
            )
        # The transmission CSV written before the failure is removed, and
        # the database has neither new subscenario
        self.assertEqual(self.list_csv_files(), files_before)
        for table, count in [
            ("subscenarios_project_specified_capacity", 1),
            ("subscenarios_transmission_specified_capacity", 0),
        ]:
            self.assertEqual(
                self.conn.execute("SELECT COUNT(*) FROM {};".format(table)).fetchone(),
                (count,),
            )
        self.assertEqual(self.get_scenario_names(), ["capex", "pcm"])

    def test_bad_csv_arguments(self):
        link = ["--link", "project_specified_capacity"]
        for arguments, message in [
            (["--csv_location", self.tmp_dir.name], "No csv_structure.csv found"),
            (["--scenarios_csv", self.scenarios_csv], "requires --csv_location"),
            (
                self.csv_arguments
                + ["--new_scenario", "a", "--scenarios_csv", "no_such.csv"],
                "Scenarios CSV 'no_such.csv' not found",
            ),
            (
                self.csv_arguments
                + [
                    "--new_scenario",
                    "a",
                    "--scenarios_csv",
                    os.path.join(self.csv_location, "csv_structure.csv"),
                ],
                "is not a scenarios CSV",
            ),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                self.run_command(link + arguments)
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
            ).fetchone(),
            (1,),
        )

    def test_subscenario_not_loaded_from_one_csv_per_id_is_an_error(self):
        csv_structure = read_csv_structure(csv_location=self.csv_location)
        self.assertEqual(
            get_subscenario_csv_structure(
                csv_structure, "project_specified_capacity_scenario_id"
            )["path"],
            "project/capacity/specified_capacity",
        )
        for column in ["temporal_scenario_id", "no_such_scenario_id"]:
            with self.assertRaisesRegex(ValueError, "Cannot write input CSVs"):
                get_subscenario_csv_structure(csv_structure, column)


class TestRepeatedPass(CsvDirectoryFixture, unittest.TestCase):
    """
    --replace and --update_scenario: the same pass, repeated after the
    source is re-solved, into a fixed set of scenarios.
    """

    LINK = [
        "--link",
        "project_specified_capacity",
        "--params",
        '{"base_project_specified_capacity_scenario_id": 1, "exclude_unbuilt": true}',
    ]
    COLUMN = "project_specified_capacity_scenario_id"

    def setUp(self):
        super().setUp()
        self.other_id = add_scenario(self.conn, "other", temporal_scenario_id=1)
        self.conn.commit()

    def resolve_source(self, capacity_mw):
        self.conn.execute(
            "UPDATE results_project_period SET capacity_mw = ? "
            "WHERE project = 'Gas_new';",
            (capacity_mw,),
        )
        self.conn.commit()

    def get_subscenario_ids(self):
        return [
            row[0]
            for row in self.conn.execute(
                "SELECT project_specified_capacity_scenario_id "
                "FROM subscenarios_project_specified_capacity ORDER BY 1;"
            )
        ]

    def get_capacity_ids_by_scenario(self):
        return dict(
            self.conn.execute(
                "SELECT scenario_name, project_specified_capacity_scenario_id "
                "FROM scenarios;"
            ).fetchall()
        )

    def read_all_files(self):
        contents = {}
        for path in self.list_csv_files():
            with open(os.path.join(self.csv_location, path), "rb") as f:
                contents[path] = f.read()
        return contents

    def test_same_command_first_and_every_time_after(self):
        command = (
            self.LINK
            + ["--replace", "--update_scenario", "pcm", "other"]
            + self.csv_arguments
        )
        first, output = self.run_command(command)
        self.assertEqual(first["column_overrides"], {self.COLUMN: 2})
        self.assertEqual(first["replaced"], [])
        self.assertEqual(
            first["updated_scenarios"],
            {"pcm": {self.COLUMN: (1, 2)}, "other": {self.COLUMN: (None, 2)}},
        )
        self.assertIn("{} 1 -> 2".format(self.COLUMN), output)
        self.assertEqual(
            self.get_capacity_ids_by_scenario(), {"capex": None, "pcm": 2, "other": 2}
        )
        files = self.read_all_files()

        # Nothing changed in the source: nothing changes in the CSVs
        self.run_command(command)
        self.assertEqual(self.read_all_files(), files)

        # A different build, passed under the same ID
        self.resolve_source(44.0)
        self.conn.execute(
            "INSERT INTO results_scenario (scenario_id, weather_iteration, "
            "hydro_iteration, availability_iteration, subproblem_id, stage_id) "
            "VALUES (?, 0, 0, 0, 1, 1);",
            (self.other_id,),
        )
        self.conn.commit()
        third, output = self.run_command(command)
        self.assertEqual(third["column_overrides"], {self.COLUMN: 2})
        self.assertEqual(third["replaced"], [self.COLUMN])
        self.assertEqual(third["updated_scenarios"], {"pcm": {}, "other": {}})
        self.assertEqual(self.get_subscenario_ids(), [1, 2])
        self.assertEqual(
            self.get_project_inputs(2), [("Gas", 2020, 10.0), ("Gas_new", 2020, 44.0)]
        )
        # Only the scenario with results needs a re-run
        self.assertEqual(third["outdated_scenarios"], ["other"])
        self.assertIn("re-run them: other", output)

        # The only file that changed is the subscenario's CSV
        new_files = self.read_all_files()
        self.assertEqual(list(new_files), list(files))
        self.assertEqual(
            [os.path.basename(f) for f in files if files[f] != new_files[f]],
            ["2_pass_from_capex.csv"],
        )

        # A project no longer built is gone, rather than surviving from the
        # earlier pass
        self.resolve_source(0.0)
        self.run_command(command)
        self.assertEqual(self.get_project_inputs(2), [("Gas", 2020, 10.0)])

        # The next new subscenario continues the IDs without a gap
        result, _ = self.run_command(self.LINK + ["--name", "another"])
        self.assertEqual(result["column_overrides"], {self.COLUMN: 3})

    def test_replace_refuses_to_build_on_what_it_replaces(self):
        command = [
            "--link",
            "project_specified_capacity",
            "--replace",
            "--update_scenario",
            "pcm",
        ]
        self.run_command(command)
        self.resolve_source(44.0)
        with self.assertRaisesRegex(
            ValueError, '"base_project_specified_capacity_scenario_id"'
        ):
            self.run_command(command)
        self.assertEqual(self.get_subscenario_ids(), [1, 2])
        self.assertIn(("Gas_new", 2020, 30.0), self.get_project_inputs(2))

    def test_replace_needs_one_subscenario_of_its_own_to_replace(self):
        self.run_command(self.LINK)
        self.run_command(self.LINK)
        with self.assertRaisesRegex(ValueError, "there are 2 with the name"):
            self.run_command(self.LINK + ["--replace"])
        self.assertEqual(self.get_subscenario_ids(), [1, 2, 3])

        # One of that name that the pass did not create
        self.conn.execute(
            "UPDATE subscenarios_project_specified_capacity "
            "SET name = 'mine_from_capex', description = 'By hand.' "
            "WHERE project_specified_capacity_scenario_id = 2;"
        )
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "its description is not"):
            self.run_command(self.LINK + ["--replace", "--name", "mine"])

        with self.assertRaisesRegex(ValueError, "applied more than once"):
            self.run_command(self.LINK + self.LINK + ["--replace"])

    def test_failed_replace_restores_files_and_database(self):
        command = (
            self.LINK + ["--replace", "--update_scenario", "pcm"] + self.csv_arguments
        )
        self.run_command(command)
        files = self.read_all_files()
        self.resolve_source(44.0)

        # Fail at the last step, when the subscenario CSV is already rewritten
        with mock.patch(
            "gridpath.iterate.pass_results.update_scenarios_in_scenarios_csv",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.run_command(command)
        self.assertEqual(self.read_all_files(), files)
        self.assertIn(("Gas_new", 2020, 30.0), self.get_project_inputs(2))

    def test_update_scenarios_in_scenarios_csv(self):
        # No final newline, and no row for the transmission column: a row is
        # added, no other cell changes, and still no final newline
        with open(self.scenarios_csv, "w", newline="") as f:
            f.write(
                "optional_feature_or_subscenarios,pcm,other,untouched\n"
                "temporal_scenario_id,1,1,5\n"
                "project_specified_capacity_scenario_id,1,,6"
            )
        self.run_command(
            self.LINK
            + ["--link", "transmission_specified_capacity"]
            + ["--update_scenario", "other"]
            + self.csv_arguments
        )
        self.assertEqual(
            self.read_scenarios_csv(),
            "optional_feature_or_subscenarios,pcm,other,untouched\n"
            "temporal_scenario_id,1,1,5\n"
            "project_specified_capacity_scenario_id,1,2,6\n"
            "transmission_specified_capacity_scenario_id,,1,",
        )

    def test_bad_update_scenarios(self):
        for arguments, message in [
            (["no_such"], "'no_such' to update not found"),
            (["capex"], "both the --from_scenario"),
            (["other", "--new_scenario", "other", "--overwrite"], "the --new_scenario"),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                self.run_command(self.LINK + ["--update_scenario"] + arguments)
        add_scenario(self.conn, "not_in_csv")
        self.conn.commit()
        with self.assertRaisesRegex(ValueError, "does not have .* not_in_csv"):
            self.run_command(
                self.LINK + ["--update_scenario", "not_in_csv"] + self.csv_arguments
            )
        self.assertEqual(self.get_subscenario_ids(), [1])

    def test_new_scenario_refused_if_target_edited_in_the_csv(self):
        contents = self.read_scenarios_csv()
        with open(self.scenarios_csv, "w", newline="") as f:
            f.write(
                contents.replace("temporal_scenario_id,1", "temporal_scenario_id,3")
            )
        with self.assertRaisesRegex(
            ValueError, "temporal_scenario_id is 3 in the CSV and 1 in the database"
        ):
            self.run_command(
                self.LINK + ["--new_scenario", "pcm_2"] + self.csv_arguments
            )
        self.assertEqual(self.get_subscenario_ids(), [1])


if __name__ == "__main__":
    unittest.main()
