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
    delete_run_scenarios,
    delete_unused_run_subscenarios,
    get_run_subscenario_name,
    get_variant_scenario_name,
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


class TestRunCleanUp(unittest.TestCase):
    """
    Deleting what earlier runs of an iterate config created.
    """

    def setUp(self):
        self.conn = build_schema_db()
        for subscenario_id, name in [
            (1, "base"),
            (2, get_run_subscenario_name("loop", 1, "capex_loop_c1")),
            (3, get_run_subscenario_name("loop", 2, "capex_loop_c2")),
            (4, get_run_subscenario_name("loop_b", 1, "capex_loop_b_c1")),
        ]:
            self.conn.execute(
                "INSERT INTO subscenarios_project_specified_capacity "
                "(project_specified_capacity_scenario_id, name) VALUES (?, ?);",
                (subscenario_id, name),
            )
            self.conn.execute(
                "INSERT INTO inputs_project_specified_capacity "
                "(project_specified_capacity_scenario_id, project, period, "
                "specified_capacity_mw) VALUES (?, 'Gas', 2030, 10);",
                (subscenario_id,),
            )
        for scenario_name, subscenario_id in [
            ("pcm", 1),
            ("pcm_loop_c1", 2),
            ("pcm_loop_c2", 3),
            ("pcm_loop_c2_kept_by_user", 3),
            ("pcm_loop_b_c1", 4),
            ("pcm_other_loop_c1", 1),
        ]:
            add_scenario(
                self.conn,
                scenario_name,
                project_specified_capacity_scenario_id=subscenario_id,
            )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def get_scenario_names(self):
        return sorted(
            row[0] for row in self.conn.execute("SELECT scenario_name FROM scenarios;")
        )

    def delete_unused(self):
        return delete_unused_run_subscenarios(
            conn=self.conn,
            run_name="loop",
            subscenario_table="subscenarios_project_specified_capacity",
            input_tables=["inputs_project_specified_capacity"],
            scenarios_column="project_specified_capacity_scenario_id",
        )

    def test_names(self):
        self.assertEqual(get_variant_scenario_name("pcm", "loop", 2), "pcm_loop_c2")
        self.assertEqual(
            get_run_subscenario_name("loop", 2, "capex_loop_c2"),
            "loop_cycle2_from_capex_loop_c2",
        )

    def test_only_this_runs_scenarios_are_deleted(self):
        deleted = delete_run_scenarios(
            conn=self.conn, run_name="loop", base_scenario_names=["pcm", "capex"]
        )
        self.assertEqual(sorted(deleted), ["pcm_loop_c1", "pcm_loop_c2"])
        self.assertEqual(
            self.get_scenario_names(),
            [
                "pcm",
                "pcm_loop_b_c1",
                "pcm_loop_c2_kept_by_user",
                "pcm_other_loop_c1",
            ],
        )

    def test_only_this_runs_unused_subscenarios_are_deleted(self):
        delete_run_scenarios(
            conn=self.conn, run_name="loop", base_scenario_names=["pcm"]
        )
        # 3 is still used by a scenario the user made; 4 is another run's
        self.assertEqual(self.delete_unused(), [2])
        for table in [
            "subscenarios_project_specified_capacity",
            "inputs_project_specified_capacity",
        ]:
            self.assertEqual(
                [
                    row[0]
                    for row in self.conn.execute(
                        "SELECT project_specified_capacity_scenario_id "
                        "FROM {} ORDER BY 1;".format(table)
                    )
                ],
                [1, 3, 4],
            )

    def test_subscenarios_in_use_are_left_alone(self):
        self.assertEqual(self.delete_unused(), [])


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
