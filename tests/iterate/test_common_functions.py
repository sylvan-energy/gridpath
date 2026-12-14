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

import os
import sqlite3
import tempfile
import unittest

from gridpath.iterate.common_functions import (
    create_scenario_variant,
    create_subscenario,
    get_database_directory,
    get_scenario_row,
    load_plugin_modules,
)
from tests.iterate.common_fixtures import add_scenario, build_schema_db


class TestScenarioHelpers(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()

    def tearDown(self):
        self.conn.close()

    def test_get_scenario_row(self):
        add_scenario(self.conn, "base", temporal_scenario_id=7, of_transmission=1)
        row = get_scenario_row(conn=self.conn, scenario_name="base")
        self.assertEqual(row["scenario_name"], "base")
        self.assertEqual(row["temporal_scenario_id"], 7)
        self.assertEqual(row["of_transmission"], 1)
        # Unset columns come back as None
        self.assertIsNone(row["project_portfolio_scenario_id"])

    def test_get_scenario_row_missing_returns_none(self):
        self.assertIsNone(get_scenario_row(conn=self.conn, scenario_name="nope"))

    def test_create_scenario_variant_copies_and_overrides(self):
        add_scenario(
            self.conn,
            "base",
            temporal_scenario_id=7,
            project_specified_capacity_scenario_id=3,
            of_transmission=1,
            run_status_id=2,  # bookkeeping: must NOT be copied
        )
        variant_id = create_scenario_variant(
            conn=self.conn,
            base_scenario_name="base",
            variant_scenario_name="variant",
            variant_description="a variant",
            column_overrides={"project_specified_capacity_scenario_id": 99},
        )
        variant = get_scenario_row(conn=self.conn, scenario_name="variant")
        self.assertEqual(variant["scenario_id"], variant_id)
        self.assertEqual(variant["scenario_description"], "a variant")
        # Copied and overridden columns
        self.assertEqual(variant["temporal_scenario_id"], 7)
        self.assertEqual(variant["of_transmission"], 1)
        self.assertEqual(variant["project_specified_capacity_scenario_id"], 99)
        # Bookkeeping columns reset to their defaults, not copied
        self.assertEqual(variant["run_status_id"], 0)
        self.assertIsNone(variant["run_process_id"])
        # The base scenario is untouched
        base = get_scenario_row(conn=self.conn, scenario_name="base")
        self.assertEqual(base["project_specified_capacity_scenario_id"], 3)
        self.assertEqual(base["run_status_id"], 2)

    def test_create_scenario_variant_missing_base_raises(self):
        with self.assertRaisesRegex(ValueError, "not found"):
            create_scenario_variant(
                conn=self.conn,
                base_scenario_name="nope",
                variant_scenario_name="variant",
                variant_description="",
                column_overrides={},
            )

    def test_create_scenario_variant_unknown_override_column_raises(self):
        add_scenario(self.conn, "base")
        with self.assertRaisesRegex(ValueError, "not columns"):
            create_scenario_variant(
                conn=self.conn,
                base_scenario_name="base",
                variant_scenario_name="variant",
                variant_description="",
                column_overrides={"no_such_column": 1},
            )

    def test_create_scenario_variant_collision_raises_unless_overwrite(self):
        add_scenario(self.conn, "base", temporal_scenario_id=7)
        create_scenario_variant(
            conn=self.conn,
            base_scenario_name="base",
            variant_scenario_name="variant",
            variant_description="",
            column_overrides={},
        )
        with self.assertRaisesRegex(ValueError, "already exists"):
            create_scenario_variant(
                conn=self.conn,
                base_scenario_name="base",
                variant_scenario_name="variant",
                variant_description="",
                column_overrides={},
            )
        # With overwrite=True the variant is deleted and re-created
        variant_id = create_scenario_variant(
            conn=self.conn,
            base_scenario_name="base",
            variant_scenario_name="variant",
            variant_description="",
            column_overrides={"temporal_scenario_id": 8},
            overwrite=True,
        )
        variant = get_scenario_row(conn=self.conn, scenario_name="variant")
        self.assertEqual(variant["scenario_id"], variant_id)
        self.assertEqual(variant["temporal_scenario_id"], 8)

    def test_create_subscenario(self):
        first_id = create_subscenario(
            conn=self.conn,
            subscenario_table="subscenarios_project_specified_capacity",
            name="first",
            description="first desc",
        )
        second_id = create_subscenario(
            conn=self.conn,
            subscenario_table="subscenarios_project_specified_capacity",
            name="second",
            description="second desc",
        )
        self.assertEqual(second_id, first_id + 1)
        name, description = self.conn.execute(
            "SELECT name, description FROM "
            "subscenarios_project_specified_capacity WHERE "
            "project_specified_capacity_scenario_id = ?;",
            (first_id,),
        ).fetchone()
        self.assertEqual((name, description), ("first", "first desc"))


class TestGetDatabaseDirectory(unittest.TestCase):
    def test_file_database_returns_its_directory(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = os.path.join(tmp_dir, "test.db")
            conn = sqlite3.connect(db_path)
            # Close the connection before comparing: on Windows a failed
            # assertion would otherwise leave the file open and the
            # temporary directory could not be removed
            try:
                database_directory = get_database_directory(conn=conn)
            finally:
                conn.close()
            # The same directory, however it is spelled (on Windows the
            # temporary directory may be given by its short 8.3 name)
            self.assertTrue(os.path.samefile(database_directory, tmp_dir))

    def test_in_memory_database_falls_back_to_cwd(self):
        conn = sqlite3.connect(":memory:")
        self.assertEqual(get_database_directory(conn=conn), os.getcwd())
        conn.close()


class TestLoadPluginModules(unittest.TestCase):
    def test_loads_real_plugins(self):
        modules = load_plugin_modules(
            plugin_types=[
                "project_specified_capacity",
                "unserved_energy_to_temporal_structure_csv",
            ],
            package="gridpath.iterate.data_links",
            required_function="apply",
        )
        self.assertTrue(callable(modules["project_specified_capacity"].apply))
        self.assertTrue(
            callable(modules["unserved_energy_to_temporal_structure_csv"].apply)
        )

    def test_unknown_module_raises(self):
        with self.assertRaisesRegex(ValueError, "Unknown module 'no_such_link'"):
            load_plugin_modules(
                plugin_types=["no_such_link"],
                package="gridpath.iterate.data_links",
                required_function="apply",
            )

    def test_missing_required_function_raises(self):
        # common_functions is importable from the package but has no apply()
        with self.assertRaisesRegex(ValueError, "does not implement"):
            load_plugin_modules(
                plugin_types=["common_functions"],
                package="gridpath.iterate",
                required_function="apply",
            )


if __name__ == "__main__":
    unittest.main()
