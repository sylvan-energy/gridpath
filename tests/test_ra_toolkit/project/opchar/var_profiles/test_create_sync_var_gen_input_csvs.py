# Copyright 2016-2024 Blue Marble Analytics LLC.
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

import pandas as pd

from db.create_database import main as create_database_main
from ra_toolkit.project.opchar.var_profiles.create_sync_var_gen_input_csvs import (
    main as create_sync_var_gen_input_csvs_main,
)

VAR_PROFILES_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar"
    "/var_profiles/pudl_ra_toolkit_var_profiles.csv"
)
VAR_UNITS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar"
    "/user_defined_var_project_units.csv"
)


class TestCreateSyncVarGenInputCsvs(unittest.TestCase):
    """
    Test create_sync_var_gen_input_csvs script
    """

    @classmethod
    def setUpClass(cls):
        """Set up test environment"""
        os.chdir(
            os.path.join(os.path.dirname(__file__), "..", "..", "..", "..", "..", "db")
        )
        # The scratch DB lives in a per-class temp dir: a shared
        # CWD-relative DB file caused flaky lock/disk-I/O errors and stale
        # WAL state across test modules
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "step_test_temp.db")

        # Create database first
        create_db_args = [
            "--database",
            cls.db_path,
            "--db_schema",
            "../ra_toolkit/raw_data_db_schema.sql",
            "--quiet",
        ]
        create_database_main(create_db_args)

    def test_create_sync_var_gen_input_csvs(self):
        """Test create_sync_var_gen_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--variable_generator_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/var_profiles/pudl_ra_toolkit_var_profiles.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/user_defined_var_project_units.csv",
            "--output_directory",
            "./csvs_test_examples/project/opchar/variable_generator_profiles",
            "--variable_generator_profile_scenario_id",
            "8",
            "--variable_generator_profile_scenario_name",
            "ra_toolkit_module_tests_sync",
            "--n_parallel_projects",
            "4",
            "--quiet",
            "--overwrite",
        ]
        create_sync_var_gen_input_csvs_main(args)

    def test_study_year_offsets_timepoints(self):
        """With --study_year, timepoint IDs are YYYY0001 through YYYY8760
        (per weather iteration) instead of 1 through 8760."""
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        args = [
            "--database",
            self.db_path,
            "--variable_generator_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/var_profiles/pudl_ra_toolkit_var_profiles.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/user_defined_var_project_units.csv",
            "--output_directory",
            out_dir.name,
            "--variable_generator_profile_scenario_id",
            "8",
            "--variable_generator_profile_scenario_name",
            "study_year_test",
            "--study_year",
            "2026",
            "--n_parallel_projects",
            "2",
            "--quiet",
            "--overwrite",
        ]
        create_sync_var_gen_input_csvs_main(args)

        profile_files = [
            f for f in os.listdir(out_dir.name) if f.endswith("-8-study_year_test.csv")
        ]
        self.assertTrue(profile_files)
        for f in profile_files:
            df = pd.read_csv(os.path.join(out_dir.name, f))
            self.assertFalse(df.empty, f)
            hour_of_year = df["timepoint"] - 2026 * 10000
            self.assertTrue((hour_of_year >= 1).all(), f)
            self.assertTrue((hour_of_year <= 8784).all(), f)
            self.assertTrue(
                (
                    df.groupby("weather_iteration")["timepoint"].min()
                    == 2026 * 10000 + 1
                ).all(),
                f,
            )

    def test_unit_without_profile_raises(self):
        """A unit with no profile data fails the step before any CSV is
        written, both as the only unit of its project and next to units
        that have data (the weighted sum would silently understate the
        project's profile)."""
        units_csv = "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/user_defined_var_project_units.csv"
        for extra_unit_row in [
            "NoProfile,NoProfileProject,1,solar",
            "NoProfile,Wind,0.5,wind",
        ]:
            with self.subTest(extra_unit_row=extra_unit_row):
                out_dir = tempfile.TemporaryDirectory()
                self.addCleanup(out_dir.cleanup)
                db_path = os.path.join(out_dir.name, "missing_unit_test.db")
                create_database_main(
                    [
                        "--database",
                        db_path,
                        "--db_schema",
                        "../ra_toolkit/raw_data_db_schema.sql",
                        "--quiet",
                    ]
                )
                units = pd.read_csv(units_csv)
                units.loc[len(units)] = extra_unit_row.split(",")
                test_units_csv = os.path.join(out_dir.name, "units.csv")
                units.to_csv(test_units_csv, index=False)
                profile_dir = os.path.join(out_dir.name, "profiles")

                with self.assertRaisesRegex(ValueError, r"NoProfile \(project"):
                    create_sync_var_gen_input_csvs_main(
                        [
                            "--database",
                            db_path,
                            "--variable_generator_profile_input_csv",
                            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/var_profiles/pudl_ra_toolkit_var_profiles.csv",
                            "--units_input_csv",
                            test_units_csv,
                            "--output_directory",
                            profile_dir,
                            "--quiet",
                            "--overwrite",
                        ]
                    )
                self.assertEqual(os.listdir(profile_dir), [])

    def make_out_dir(self):
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        return out_dir.name

    def read_outputs(self, out_dir):
        return {
            f: pd.read_csv(os.path.join(out_dir, f))
            for f in sorted(os.listdir(out_dir))
            if f.endswith(".csv")
        }

    def assert_tables_row_counts(self, expected_by_table):
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        for table, expected in expected_by_table.items():
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0],
                expected,
                table,
            )

    def run_profiles(self, profiles_csv):
        out_dir = self.make_out_dir()
        create_sync_var_gen_input_csvs_main(
            [
                "--database",
                self.db_path,
                "--variable_generator_profile_input_csv",
                profiles_csv,
                "--units_input_csv",
                VAR_UNITS_CSV,
                "--output_directory",
                out_dir,
                "--variable_generator_profile_scenario_id",
                "1",
                "--variable_generator_profile_scenario_name",
                "test",
                "--n_parallel_projects",
                "2",
                "--overwrite",
                "--quiet",
            ]
        )
        return self.read_outputs(out_dir)

    def test_input_csvs_are_not_stored(self):
        """The input CSVs apply to one run only: several profile cases can
        be run against the same raw database, and nothing is stored."""
        profiles = pd.read_csv(VAR_PROFILES_CSV)
        half_csv = os.path.join(self.make_out_dir(), "half_profiles.csv")
        profiles.assign(value=profiles["value"] * 0.5).to_csv(half_csv, index=False)

        full = self.run_profiles(VAR_PROFILES_CSV)
        half = self.run_profiles(half_csv)

        self.assertTrue(full)
        self.assertEqual(list(half), list(full))
        for f in full:
            self.assertFalse(full[f].empty, f)
            pd.testing.assert_series_equal(
                half[f]["cap_factor"],
                full[f]["cap_factor"] * 0.5,
                check_exact=False,
                rtol=1e-9,
                obj=f,
            )
        self.assert_tables_row_counts(
            {"raw_data_var_profiles": 0, "raw_data_var_project_units": 0}
        )

    def test_profile_gap_raises(self):
        profiles = pd.read_csv(VAR_PROFILES_CSV)
        gap_csv = os.path.join(self.make_out_dir(), "gap.csv")
        profiles[
            ~(
                (profiles["unit"] == "Wind")
                & (profiles["year"] == 2011)
                & (profiles["month"] == 7)
                & (profiles["day_of_month"] == 4)
                & (profiles["hour_of_day"] == 18)
            )
        ].to_csv(gap_csv, index=False)
        # Compared with the other units of its timeseries (Solar and Hybrid
        # are in another timeseries), so put Solar in Wind's
        units = pd.read_csv(VAR_UNITS_CSV)
        units.loc[units["unit"] == "Solar", "timeseries_name"] = "wind"
        units_csv = os.path.join(self.make_out_dir(), "units.csv")
        units.to_csv(units_csv, index=False)
        with self.assertRaisesRegex(
            ValueError, "project Wind 2011 unit Wind \\(8759 of 8760 hours\\)"
        ):
            create_sync_var_gen_input_csvs_main(
                [
                    "--database",
                    self.db_path,
                    "--variable_generator_profile_input_csv",
                    gap_csv,
                    "--units_input_csv",
                    units_csv,
                    "--output_directory",
                    self.make_out_dir(),
                    "--overwrite",
                    "--quiet",
                ]
            )

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
