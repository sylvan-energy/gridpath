# Copyright 2026 Sylvan Energy Analytics LLC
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
Tests for deleting and reloading a subscenario ID with gridpath_load_csvs
(db/utilities/port_csvs_to_db.py --delete) on a database built from the
example CSVs, with foreign keys enforced: the confirmation asked when
scenarios use the ID (--yes, declining, no input to answer from) and the
reload of project-level inputs referenced by the operational
characteristics table.
"""

import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from db import create_database
from db.utilities import port_csvs_to_db, scenario

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
CSV_PATH = os.path.join(REPO_DIRECTORY, "db", "csvs_test_examples")
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"

TEMPORAL_ARGS = ["--subscenario", "temporal_scenario_id", "--subscenario_id", "1"]
HEAT_RATE_ARGS = [
    "--subscenario",
    "heat_rate_curves_scenario_id",
    "--subscenario_id",
    "1",
    "--project",
    "Coal",
]

# Tables the reloads touch (or temporarily NULL references in)
COMPARED_TABLES = [
    "scenarios",
    "subscenarios_temporal",
    "inputs_temporal",
    "inputs_temporal_periods",
    "inputs_temporal_horizon_timepoints",
    "inputs_project_operational_chars",
    "subscenarios_project_heat_rate_curves",
    "inputs_project_heat_rate_curves",
]


class TestLoadCsvsDelete(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.base_db_path = os.path.join(cls.tmp_dir.name, "base.db")
        template_path = os.environ.get(DB_TEMPLATE_ENV_VAR)
        if template_path and os.path.exists(template_path):
            shutil.copyfile(template_path, cls.base_db_path)
        else:
            create_database.main(
                [
                    "--database",
                    cls.base_db_path,
                    "--db_schema",
                    os.path.join(REPO_DIRECTORY, "db", "db_schema.sql"),
                    "--data_directory",
                    os.path.join(REPO_DIRECTORY, "db", "data"),
                ]
            )
            port_csvs_to_db.main(
                ["--database", cls.base_db_path, "--csv_location", CSV_PATH, "--quiet"]
            )
            scenario.main(
                [
                    "--database",
                    cls.base_db_path,
                    "--csv_path",
                    os.path.join(CSV_PATH, "scenarios.csv"),
                    "--quiet",
                ]
            )
        # Fold any WAL content into the file so it can be copied per test
        conn = sqlite3.connect(cls.base_db_path)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.close()
        cls.base_tables = cls.read_tables(cls.base_db_path)

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()

    def setUp(self):
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        for suffix in ["", "-wal", "-shm"]:
            if os.path.exists(self.db_path + suffix):
                os.remove(self.db_path + suffix)
        shutil.copyfile(self.base_db_path, self.db_path)

    @staticmethod
    def read_tables(db_path):
        conn = sqlite3.connect(db_path)
        try:
            return {
                t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr)
                for t in COMPARED_TABLES
            }
        finally:
            conn.close()

    def load_csvs(self, *args):
        port_csvs_to_db.main(
            [
                "--database",
                self.db_path,
                "--csv_location",
                CSV_PATH,
                "--delete",
                "--quiet",
                *args,
            ]
        )

    def assert_database_unchanged(self):
        self.assertEqual(self.read_tables(self.db_path), self.base_tables)
        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check;").fetchall(), [])
        conn.close()

    def count_scenarios_using(self, column, value):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                f"SELECT COUNT(*) FROM scenarios WHERE {column} = ?", (value,)
            ).fetchone()[0]
        finally:
            conn.close()

    def test_examples_use_the_ids(self):
        """The IDs reloaded below are used by scenarios (else no prompt)."""
        self.assertGreater(self.count_scenarios_using("temporal_scenario_id", 1), 0)
        conn = sqlite3.connect(self.db_path)
        n = conn.execute("""SELECT COUNT(*) FROM scenarios
            JOIN inputs_project_operational_chars USING
            (project_operational_chars_scenario_id)
            WHERE project = 'Coal' AND heat_rate_curves_scenario_id = 1
            """).fetchone()[0]
        conn.close()
        self.assertGreater(n, 0)

    def test_yes_reloads_without_prompt(self):
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            self.load_csvs(*TEMPORAL_ARGS, "--yes")
        self.assert_database_unchanged()

    def test_project_level_reload_with_foreign_keys(self):
        """
        The project's references in the operational characteristics table
        are cleared before the delete and restored after the reload.
        """
        with mock.patch("builtins.input", return_value="y"):
            self.load_csvs(*HEAT_RATE_ARGS)
        self.assert_database_unchanged()

    def test_project_level_reload_with_yes(self):
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            self.load_csvs(*HEAT_RATE_ARGS, "--yes")
        self.assert_database_unchanged()

    def test_no_input_fails_without_changes(self):
        for args in [TEMPORAL_ARGS, HEAT_RATE_ARGS]:
            with self.subTest(args=args):
                with mock.patch("builtins.input", side_effect=EOFError):
                    with self.assertRaisesRegex(RuntimeError, "--yes"):
                        self.load_csvs(*args)
                self.assert_database_unchanged()

    def test_declining_exits_with_error_without_changes(self):
        for args in [TEMPORAL_ARGS, HEAT_RATE_ARGS]:
            with self.subTest(args=args):
                with mock.patch("builtins.input", return_value="n"):
                    with self.assertRaises(SystemExit) as cm:
                        self.load_csvs(*args)
                # A string code exits with status 1
                self.assertNotIn(cm.exception.code, [None, 0])
                self.assert_database_unchanged()


if __name__ == "__main__":
    unittest.main()
