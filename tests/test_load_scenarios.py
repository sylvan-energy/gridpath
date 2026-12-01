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
Tests for the gridpath_load_scenarios entry point (db/utilities/scenario.py),
in particular the --yes flag that skips the interactive delete/re-load
confirmation prompts for non-interactive use, and which scenario_id a loaded
scenario gets (--scenario_id, re-loads).
"""

import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from db import create_database
from db.utilities import scenario


class TestLoadScenariosYesFlag(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.db_path = os.path.join(tmp_dir.name, "test.db")
        # Schema plus the model-defaults data (the status-type lookup tables
        # the scenarios table's defaults reference); a scenario row with no
        # subscenario IDs set needs no other input data
        create_database.main(
            [
                "--database",
                self.db_path,
                "--data_directory",
                os.path.join(os.path.dirname(create_database.__file__), "data"),
            ]
        )
        self.csv_path = os.path.join(tmp_dir.name, "scenarios.csv")
        with open(self.csv_path, "w", newline="") as f:
            f.write(
                "optional_feature_or_subscenarios,s1\n"
                "of_transmission,0\n"
                "of_policy,1\n"
            )

    def _scenario_ids(self):
        conn = sqlite3.connect(self.db_path)
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT scenario_id FROM scenarios WHERE scenario_name = 's1'"
            )
        ]
        conn.close()
        return ids

    def _main(self, *extra_args):
        scenario.main(
            [
                "--database",
                self.db_path,
                "--csv_path",
                self.csv_path,
                "--scenario",
                "s1",
                "--quiet",
                *extra_args,
            ]
        )

    def test_yes_skips_reload_and_delete_prompts(self):
        # Any call to input() would hang a headless run; make it fail loudly
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            self._main()
            first_ids = self._scenario_ids()
            self.assertEqual(1, len(first_ids))

            # Re-loading an existing scenario deletes and re-creates it,
            # under the same scenario_id
            self._main("--yes")
            second_ids = self._scenario_ids()
            self.assertEqual(first_ids, second_ids)

            self._main("--yes", "--delete")
            self.assertEqual([], self._scenario_ids())

    def test_prompts_without_yes(self):
        self._main()

        with mock.patch("builtins.input", return_value="n") as prompt:
            self._main("--delete")
        prompt.assert_called_once()
        self.assertEqual(1, len(self._scenario_ids()))

        with mock.patch("builtins.input", return_value="n") as prompt:
            self._main()
        prompt.assert_called_once()
        self.assertEqual(1, len(self._scenario_ids()))

        with mock.patch("builtins.input", return_value="y"):
            self._main("--delete")
        self.assertEqual([], self._scenario_ids())


class TestLoadScenariosScenarioId(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.db_path = os.path.join(tmp_dir.name, "test.db")
        create_database.main(
            [
                "--database",
                self.db_path,
                "--data_directory",
                os.path.join(os.path.dirname(create_database.__file__), "data"),
            ]
        )
        self.csv_path = os.path.join(tmp_dir.name, "scenarios.csv")
        with open(self.csv_path, "w", newline="") as f:
            f.write(
                "optional_feature_or_subscenarios,s1,s2,s3,s4,s5\n"
                "of_transmission,0,0,0,0,0\n"
                "of_policy,1,0,1,0,1\n"
            )

    def _main(self, *args):
        with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
            scenario.main(
                ["--database", self.db_path, "--csv_path", self.csv_path, "--quiet"]
                + list(args)
            )

    def _query(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _ids(self):
        return dict(self._query("SELECT scenario_name, scenario_id FROM scenarios"))

    def _sequence(self):
        return self._query("SELECT seq FROM sqlite_sequence WHERE name = 'scenarios'")[
            0
        ][0]

    def test_reload_keeps_scenario_id_and_deletes_results(self):
        for name in ["s1", "s2", "s3"]:
            self._main("--scenario", name)
        ids = self._ids()
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "INSERT INTO status_validation (scenario_id, gridpath_module) "
            "VALUES (?, 'test')",
            (ids["s2"],),
        )
        conn.execute("UPDATE scenarios SET of_policy = 0 WHERE scenario_name = 's2'")
        conn.commit()
        conn.close()

        self._main("--scenario", "s2", "--yes")

        self.assertEqual(ids, self._ids())
        self.assertEqual(
            [],
            self._query(
                "SELECT * FROM status_validation WHERE scenario_id = ?", (ids["s2"],)
            ),
        )
        # The definition was re-loaded from the CSV
        self.assertEqual(
            [(0,)],
            self._query("SELECT of_policy FROM scenarios WHERE scenario_name = 's2'"),
        )

    def test_reload_all_scenarios_keeps_scenario_ids(self):
        self._main()
        ids = self._ids()
        self.assertEqual(5, len(ids))
        self._main("--yes")
        self.assertEqual(ids, self._ids())

    def test_explicit_scenario_id_for_new_scenario(self):
        self._main("--scenario", "s1", "--scenario_id", "42")
        self.assertEqual({"s1": 42}, self._ids())
        # The next new scenario continues from the highest ID
        self._main("--scenario", "s2")
        self.assertEqual({"s1": 42, "s2": 43}, self._ids())

    def test_explicit_low_scenario_id_does_not_reset_sequence(self):
        for name in ["s1", "s2", "s3"]:
            self._main("--scenario", name)
        self._main("--scenario", "s2", "--delete", "--yes")
        self.assertEqual(3, self._sequence())

        self._main("--scenario", "s4", "--scenario_id", "2")
        self._main("--scenario", "s5")

        self.assertEqual({"s1": 1, "s3": 3, "s4": 2, "s5": 4}, self._ids())

    def test_explicit_scenario_id_moves_existing_scenario(self):
        self._main("--scenario", "s1")
        self._main("--scenario", "s1", "--scenario_id", "10", "--yes")
        self.assertEqual({"s1": 10}, self._ids())

    def test_explicit_scenario_id_of_same_scenario_is_a_reload(self):
        self._main("--scenario", "s1")
        self._main("--scenario", "s1", "--scenario_id", "1", "--yes")
        self.assertEqual({"s1": 1}, self._ids())

    def test_scenario_id_of_another_scenario_fails_without_changes(self):
        self._main("--scenario", "s1")
        self._main("--scenario", "s2")
        ids = self._ids()
        rows = self._query("SELECT * FROM scenarios ORDER BY scenario_id")
        sequence = self._sequence()

        with self.assertRaisesRegex(ValueError, "already belongs to scenario 's1'"):
            self._main("--scenario", "s2", "--scenario_id", str(ids["s1"]), "--yes")
        with self.assertRaisesRegex(ValueError, "already belongs to scenario 's1'"):
            self._main("--scenario", "s3", "--scenario_id", str(ids["s1"]))

        self.assertEqual(
            rows, self._query("SELECT * FROM scenarios ORDER BY scenario_id")
        )
        self.assertEqual(sequence, self._sequence())

    def test_scenario_id_requires_scenario(self):
        with self.assertRaisesRegex(ValueError, "requires '--scenario'"):
            self._main("--scenario_id", "5")
        self.assertEqual({}, self._ids())

    def test_scenario_id_rejected_with_delete_or_non_positive(self):
        self._main("--scenario", "s1")
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            self._main("--scenario", "s1", "--scenario_id", "1", "--delete", "--yes")
        with self.assertRaisesRegex(ValueError, "positive integer"):
            self._main("--scenario", "s2", "--scenario_id", "0")
        self.assertEqual({"s1": 1}, self._ids())

    def test_create_scenario_with_scenario_id(self):
        conn = sqlite3.connect(self.db_path)
        try:
            scenario.create_scenario(
                io=conn,
                c=conn.cursor(),
                column_values_dict={"scenario_name": "x", "of_policy": 1},
                scenario_id=7,
            )
            conn.commit()
        finally:
            conn.close()
        self.assertEqual(
            [(7, "x", 1)],
            self._query("SELECT scenario_id, scenario_name, of_policy FROM scenarios"),
        )


if __name__ == "__main__":
    unittest.main()
