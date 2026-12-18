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
Keeping the input CSVs in sync in a gridpath_iterate run: writing the
subscenarios the data links create, and removing what --overwrite deletes.
(Writing from gridpath_pass_results is in test_pass_results; a real loop
with a CSV directory is in test_capacity_expansion_to_production_cost.)
"""

import os
import tempfile
import unittest

from gridpath.iterate.common_functions import (
    delete_unused_run_subscenarios,
    get_run_subscenario_name,
    get_run_subscenario_name_pattern,
)
from gridpath.iterate.data_links import E2E_ARGUMENTS_KEY
from gridpath.iterate.input_csvs import (
    get_scenarios_csv_path,
    read_csv_structure,
    remove_deleted_subscenario_csvs,
    remove_scenarios_from_scenarios_csv,
)
from gridpath.iterate.run_iterations import write_new_subscenario_csvs
from tests.iterate.common_fixtures import build_schema_db

COLUMN = "project_specified_capacity_scenario_id"
CSV_STRUCTURE = (
    "path,feature,subscenario,table,subscenario_type,custom_method,"
    "sub_input_flag,sub_input_column,filename,cols_to_exclude_str,"
    "base_table,base_subscenario\n"
    "temporal,core,temporal_scenario_id,temporal,dir_subsc_only,,0,,,ignore,,\n"
    "project/capacity/specified_capacity,data_dependent,{},"
    "project_specified_capacity,simple,,0,,,,,\n".format(COLUMN)
)


class TestInputCsvsInARun(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.csv_location = self.tmp_dir.name
        with open(os.path.join(self.csv_location, "csv_structure.csv"), "w") as f:
            f.write(CSV_STRUCTURE)
        self.csv_structure = read_csv_structure(csv_location=self.csv_location)
        self.directory = os.path.join(
            self.csv_location, "project", "capacity", "specified_capacity"
        )
        self.subscenarios_in_csvs = set()

    def tearDown(self):
        self.conn.close()
        self.tmp_dir.cleanup()

    def add_subscenario(self, subscenario_id, name):
        self.conn.execute(
            "INSERT INTO subscenarios_project_specified_capacity "
            "({}, name, description) VALUES (?, ?, 'from a run');".format(COLUMN),
            (subscenario_id, name),
        )
        self.conn.execute(
            "INSERT INTO inputs_project_specified_capacity "
            "({}, project, period, specified_capacity_mw) "
            "VALUES (?, 'Gas', 2030, 10);".format(COLUMN),
            (subscenario_id,),
        )

    def write(self, overrides):
        write_new_subscenario_csvs(
            conn=self.conn,
            csv_location=self.csv_location,
            csv_structure=self.csv_structure,
            overrides=overrides,
            subscenarios_in_csvs=self.subscenarios_in_csvs,
            quiet=True,
        )

    def list_files(self):
        return (
            sorted(os.listdir(self.directory)) if os.path.isdir(self.directory) else []
        )

    def test_link_result_written_once_and_reserved_keys_ignored(self):
        self.add_subscenario(5, get_run_subscenario_name("loop", 1, "capex_loop_c1"))
        overrides = {COLUMN: 5, E2E_ARGUMENTS_KEY: ["--flag"]}
        self.write(overrides)
        files = [
            "5_loop_cycle1_from_capex_loop_c1.csv",
            "5_loop_cycle1_from_capex_loop_c1.txt",
        ]
        self.assertEqual(self.list_files(), files)
        # The same result for a second target step: nothing to write (a
        # second write would be refused as out of sync)
        self.write(overrides)
        self.assertEqual(self.list_files(), files)

    def test_failed_write_rolls_back_the_link(self):
        self.conn.commit()
        self.add_subscenario(5, "loop_cycle1_from_capex_loop_c1")
        os.makedirs(self.directory)
        with open(os.path.join(self.directory, "5_already_here.csv"), "w") as f:
            f.write("project,period\n")
        with self.assertRaisesRegex(ValueError, "out of sync"):
            self.write({COLUMN: 5})
        self.assertEqual(self.list_files(), ["5_already_here.csv"])
        self.assertEqual(
            self.conn.execute(
                "SELECT COUNT(*) FROM subscenarios_project_specified_capacity;"
            ).fetchone(),
            (0,),
        )
        self.assertEqual(self.subscenarios_in_csvs, set())

    def test_overwrite_removes_only_the_deleted_run_subscenarios_csvs(self):
        # A run named with a "-": its subscenario names are made file-name
        # safe when written, and must still be found for deletion
        run_name = "loop-a"
        for subscenario_id, name in [
            (1, "base"),
            (2, get_run_subscenario_name(run_name, 1, "capex_loop-a_c1")),
            (3, get_run_subscenario_name(run_name, 2, "capex_loop-a_c2")),
            (4, get_run_subscenario_name("other_run", 1, "capex_other_run_c1")),
        ]:
            self.add_subscenario(subscenario_id, name)
            if subscenario_id > 1:
                self.write({COLUMN: subscenario_id})
        self.conn.commit()
        self.assertEqual(
            self.conn.execute(
                "SELECT name FROM subscenarios_project_specified_capacity "
                "WHERE {} = 2;".format(COLUMN)
            ).fetchone(),
            ("loop_a_cycle1_from_capex_loop_a_c1",),
        )
        # A file of the user's own, and one still used by a scenario
        with open(os.path.join(self.directory, "9_my_own_case.csv"), "w") as f:
            f.write("project,period\n")
        self.conn.execute(
            "INSERT INTO scenarios (scenario_name, {}) VALUES ('kept', 3);".format(
                COLUMN
            )
        )
        self.conn.commit()

        deleted = delete_unused_run_subscenarios(
            conn=self.conn,
            run_name=run_name,
            subscenario_table="subscenarios_project_specified_capacity",
            input_tables=["inputs_project_specified_capacity"],
            scenarios_column=COLUMN,
        )
        self.assertEqual(deleted, [2])
        removed = remove_deleted_subscenario_csvs(
            conn=self.conn,
            csv_location=self.csv_location,
            csv_structure=self.csv_structure,
            name_pattern=get_run_subscenario_name_pattern(run_name=run_name),
        )
        self.assertEqual(
            sorted(os.path.basename(path) for path in removed),
            [
                "2_loop_a_cycle1_from_capex_loop_a_c1.csv",
                "2_loop_a_cycle1_from_capex_loop_a_c1.txt",
            ],
        )
        self.assertEqual(
            self.list_files(),
            [
                "3_loop_a_cycle2_from_capex_loop_a_c2.csv",
                "3_loop_a_cycle2_from_capex_loop_a_c2.txt",
                "4_other_run_cycle1_from_capex_other_run_c1.csv",
                "4_other_run_cycle1_from_capex_other_run_c1.txt",
                "9_my_own_case.csv",
            ],
        )

    def test_scenarios_removed_from_scenarios_csv(self):
        scenarios_csv = os.path.join(self.csv_location, "scenarios.csv")
        with open(scenarios_csv, "w", newline="") as f:
            f.write(
                "optional_feature_or_subscenarios,base,base_loop_c1,other,base_loop_c2\r\n"
                "of_transmission,,1,,1\r\n"
                "temporal_scenario_id,1,2,3,4\r\n"
            )
        self.assertEqual(
            remove_scenarios_from_scenarios_csv(
                scenarios_csv=scenarios_csv,
                scenario_names=["base_loop_c1", "base_loop_c2", "not_in_the_file"],
            ),
            ["base_loop_c1", "base_loop_c2"],
        )
        with open(scenarios_csv, "r", newline="") as f:
            self.assertEqual(
                f.read(),
                "optional_feature_or_subscenarios,base,other\r\n"
                "of_transmission,,\r\n"
                "temporal_scenario_id,1,3\r\n",
            )
        # Nothing to remove: the file is not rewritten
        modified = os.path.getmtime(scenarios_csv)
        self.assertEqual(
            remove_scenarios_from_scenarios_csv(
                scenarios_csv=scenarios_csv, scenario_names=["not_in_the_file"]
            ),
            [],
        )
        self.assertEqual(os.path.getmtime(scenarios_csv), modified)

    def test_scenarios_csv_path(self):
        self.assertIsNone(get_scenarios_csv_path(csv_location=None, scenarios_csv=None))
        self.assertEqual(
            get_scenarios_csv_path(csv_location="csvs", scenarios_csv=None),
            os.path.join("csvs", "scenarios.csv"),
        )
        self.assertEqual(
            get_scenarios_csv_path(csv_location="csvs", scenarios_csv="pcm.csv"),
            "pcm.csv",
        )
        with self.assertRaisesRegex(ValueError, "requires --csv_location"):
            get_scenarios_csv_path(csv_location=None, scenarios_csv="pcm.csv")


if __name__ == "__main__":
    unittest.main()
