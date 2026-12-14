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

import contextlib
import io
import os
import sqlite3
import tempfile
import unittest

from gridpath.iterate.iterate_configs import (
    ITERATE_CONFIG_TABLES,
    create_iterate_config_tables_if_not_exist,
    get_iterate_config_tables_ddl,
    delete_config_from_db,
    get_iterate_config_id,
    list_configs_in_db,
    load_config_into_db,
    read_config_from_db,
)
from tests.iterate.common_fixtures import build_schema_db

FULL_CONFIG = {
    "run_name": "test_loop",
    "description": "a test loop",
    "max_cycles": 4,
    "e2e_arguments": ["--solver", "cbc"],
    "steps": [
        {
            "name": "capex",
            "base_scenario": "capex_base",
            "e2e_arguments": ["--n_threads", "2"],
            "data_links": [
                {
                    "type": "project_specified_capacity",
                    "to_step": "ra",
                    "params": {"capacity_types": ["gen_new_lin"]},
                },
                {"type": "transmission_specified_capacity", "to_step": "ra"},
            ],
        },
        {
            "name": "ra",
            "base_scenario": "ra_base",
            "data_links": [
                {
                    "type": "unserved_energy_to_temporal_structure_csv",
                    "to_step": "capex",
                }
            ],
        },
    ],
    "convergence": {
        "require_all": False,
        "criteria": [
            {
                "type": "unserved_energy",
                "step": "capex",
                "params": {"unserved_energy_threshold_mwh": 0.5},
            },
            {"type": "unserved_energy", "step": "ra"},
        ],
    },
}


class TestIterateConfigsInDb(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()

    def tearDown(self):
        self.conn.close()

    def test_old_database_tables_match_the_schema(self):
        # The tables added to a pre-existing database are the schema
        # file's: same columns, keys and constraints as in a database
        # created from the schema
        bare_conn = sqlite3.connect(":memory:")
        create_iterate_config_tables_if_not_exist(conn=bare_conn)

        def describe(conn, table):
            return {
                pragma: conn.execute("PRAGMA {}({});".format(pragma, table)).fetchall()
                for pragma in ["table_info", "foreign_key_list", "index_list"]
            }

        for table in ITERATE_CONFIG_TABLES:
            self.assertTrue(describe(self.conn, table)["table_info"], msg=table)
            self.assertEqual(
                describe(bare_conn, table), describe(self.conn, table), msg=table
            )
        bare_conn.close()

    def test_missing_table_definition_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            schema_path = os.path.join(tmp_dir, "schema.sql")
            with open(schema_path, "w") as f:
                f.write("CREATE TABLE iterate_configs\n(\n    name VARCHAR(64)\n);\n")
            with self.assertRaisesRegex(ValueError, "iterate_config_steps"):
                get_iterate_config_tables_ddl(db_schema_path=schema_path)

    def test_tables_created_on_old_database(self):
        # Simulate a database created before the iterate-config tables
        # existed: a bare connection with no tables at all
        bare_conn = sqlite3.connect(":memory:")
        create_iterate_config_tables_if_not_exist(conn=bare_conn)
        # Idempotent on second call
        create_iterate_config_tables_if_not_exist(conn=bare_conn)
        tables = {
            row[0]
            for row in bare_conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name LIKE 'iterate%';"
            )
        }
        self.assertEqual(
            tables,
            {
                "iterate_configs",
                "iterate_config_steps",
                "iterate_config_data_links",
                "iterate_config_convergence_criteria",
            },
        )
        bare_conn.close()

    def test_to_step_list_stored_as_one_link_per_target(self):
        config = {
            "run_name": "one_to_many",
            "max_cycles": 1,
            "e2e_arguments": [],
            "convergence": {"require_all": True, "criteria": []},
            "steps": [
                {
                    "name": "capex",
                    "base_scenario": "capex_base",
                    "data_links": [
                        {
                            "type": "project_specified_capacity",
                            "to_step": ["pcm_2030", "pcm_2031"],
                            "params": {"capacity_types": ["gen_new_lin"]},
                        },
                        {"type": "transmission_specified_capacity", "to_step": "ra"},
                    ],
                },
                {"name": "pcm_2030", "base_scenario": "pcm_2030_base"},
                {"name": "pcm_2031", "base_scenario": "pcm_2031_base"},
                {"name": "ra", "base_scenario": "ra_base"},
            ],
        }
        load_config_into_db(conn=self.conn, config=config)
        read_back = read_config_from_db(conn=self.conn, config_name="one_to_many")
        self.assertEqual(
            read_back["steps"][0]["data_links"],
            [
                {
                    "type": "project_specified_capacity",
                    "to_step": "pcm_2030",
                    "params": {"capacity_types": ["gen_new_lin"]},
                },
                {
                    "type": "project_specified_capacity",
                    "to_step": "pcm_2031",
                    "params": {"capacity_types": ["gen_new_lin"]},
                },
                {
                    "type": "transmission_specified_capacity",
                    "to_step": "ra",
                    "params": {},
                },
            ],
        )

    def test_round_trip(self):
        load_config_into_db(conn=self.conn, config=FULL_CONFIG)
        read_back = read_config_from_db(conn=self.conn, config_name="test_loop")

        # The read-back config matches the loaded one, modulo
        # normalization: description is stored but not part of the run-time
        # dict, and omitted params/e2e_arguments come back as {}/[]
        expected = {
            "run_name": "test_loop",
            "max_cycles": 4,
            "e2e_arguments": ["--solver", "cbc"],
            "steps": [
                {
                    "name": "capex",
                    "base_scenario": "capex_base",
                    "e2e_arguments": ["--n_threads", "2"],
                    "data_links": [
                        {
                            "type": "project_specified_capacity",
                            "to_step": "ra",
                            "params": {"capacity_types": ["gen_new_lin"]},
                        },
                        {
                            "type": "transmission_specified_capacity",
                            "to_step": "ra",
                            "params": {},
                        },
                    ],
                },
                {
                    "name": "ra",
                    "base_scenario": "ra_base",
                    "e2e_arguments": [],
                    "data_links": [
                        {
                            "type": "unserved_energy_to_temporal_structure_csv",
                            "to_step": "capex",
                            "params": {},
                        }
                    ],
                },
            ],
            "convergence": {
                "require_all": False,
                "criteria": [
                    {
                        "type": "unserved_energy",
                        "step": "capex",
                        "params": {"unserved_energy_threshold_mwh": 0.5},
                    },
                    {"type": "unserved_energy", "step": "ra", "params": {}},
                ],
            },
        }
        self.assertEqual(read_back, expected)
        # Description is stored on the config row
        self.assertEqual(
            self.conn.execute(
                "SELECT description FROM iterate_configs WHERE name = 'test_loop';"
            ).fetchone()[0],
            "a test loop",
        )

    def test_duplicate_name_raises_unless_overwrite(self):
        load_config_into_db(conn=self.conn, config=FULL_CONFIG)
        with self.assertRaisesRegex(ValueError, "already exists"):
            load_config_into_db(conn=self.conn, config=FULL_CONFIG)

        changed = dict(FULL_CONFIG, max_cycles=9)
        load_config_into_db(conn=self.conn, config=changed, overwrite=True)
        read_back = read_config_from_db(conn=self.conn, config_name="test_loop")
        self.assertEqual(read_back["max_cycles"], 9)
        # The replace did not leave duplicate child rows behind
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM iterate_config_steps;").fetchone()[
                0
            ],
            2,
        )

    def test_read_missing_config_raises_with_available_names(self):
        load_config_into_db(conn=self.conn, config=FULL_CONFIG)
        with self.assertRaisesRegex(ValueError, "test_loop"):
            read_config_from_db(conn=self.conn, config_name="no_such_config")

    def test_delete_config(self):
        load_config_into_db(conn=self.conn, config=FULL_CONFIG)
        delete_config_from_db(conn=self.conn, config_name="test_loop")
        self.assertIsNone(
            get_iterate_config_id(conn=self.conn, config_name="test_loop")
        )
        for table in [
            "iterate_config_steps",
            "iterate_config_data_links",
            "iterate_config_convergence_criteria",
        ]:
            self.assertEqual(
                self.conn.execute("SELECT COUNT(*) FROM {};".format(table)).fetchone()[
                    0
                ],
                0,
            )

    def test_delete_missing_config_raises(self):
        with self.assertRaisesRegex(ValueError, "No iterate config"):
            delete_config_from_db(conn=self.conn, config_name="no_such_config")

    def test_list_configs(self):
        load_config_into_db(conn=self.conn, config=FULL_CONFIG)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            list_configs_in_db(conn=self.conn)
        self.assertIn("test_loop", output.getvalue())
        self.assertIn("capex_base", output.getvalue())

    def test_list_configs_empty(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            list_configs_in_db(conn=self.conn)
        self.assertIn("No iterate configs", output.getvalue())


if __name__ == "__main__":
    unittest.main()
