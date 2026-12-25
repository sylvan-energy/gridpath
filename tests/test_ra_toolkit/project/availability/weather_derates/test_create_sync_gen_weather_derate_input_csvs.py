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
from ra_toolkit.project.availability.weather_derates.create_sync_gen_weather_derate_input_csvs import (
    main as create_sync_gen_weather_derate_input_csvs_main,
)

DERATES_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
    "/user_defined_weather_derates.csv"
)
UNIT_PARAMS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
    "/user_defined_unit_availability_params.csv"
)


class TestCreateSyncGenWeatherDerateInputCsvs(unittest.TestCase):
    """
    Test create_sync_gen_weather_derate_input_csvs script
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

    def test_create_sync_gen_weather_derate_input_csvs(self):
        """Test create_sync_gen_weather_derate_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--availability_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_weather_derates.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_unit_availability_params.csv",
            "--output_directory",
            "./csvs_test_examples/project/availability/exogenous_weather",
            "--exogenous_availability_weather_scenario_id",
            "6",
            "--exogenous_availability_weather_scenario_name",
            "ra_toolkit_module_tests_sync",
            "--n_parallel_projects",
            "4",
            "--quiet",
            "--overwrite",
        ]
        create_sync_gen_weather_derate_input_csvs_main(args)

    def test_study_year_offsets_timepoints(self):
        """With --study_year, timepoint IDs are offset by YYYY0000 instead
        of running 1 through 8760."""
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        args = [
            "--database",
            self.db_path,
            "--availability_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_weather_derates.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_unit_availability_params.csv",
            "--output_directory",
            out_dir.name,
            "--exogenous_availability_weather_scenario_id",
            "6",
            "--exogenous_availability_weather_scenario_name",
            "study_year_test",
            "--study_year",
            "2026",
            "--print_ones",
            "--n_parallel_projects",
            "2",
            "--quiet",
            "--overwrite",
        ]
        create_sync_gen_weather_derate_input_csvs_main(args)

        profile_files = [
            f for f in os.listdir(out_dir.name) if f.endswith("-6-study_year_test.csv")
        ]
        self.assertTrue(profile_files)
        # Only some fixture projects have derate profile rows; the others
        # get header-only CSVs
        n_populated = 0
        for f in profile_files:
            df = pd.read_csv(os.path.join(out_dir.name, f))
            if df.empty:
                continue
            n_populated += 1
            hour_of_year = df["timepoint"] - 2026 * 10000
            self.assertTrue((hour_of_year >= 1).all(), f)
            self.assertTrue((hour_of_year <= 8784).all(), f)
            # --print_ones keeps every hour, so each iteration starts at hour 1
            self.assertTrue(
                (
                    df.groupby("weather_iteration")["timepoint"].min()
                    == 2026 * 10000 + 1
                ).all(),
                f,
            )
        self.assertGreater(n_populated, 0)

    def test_unit_without_derates_in_project_with_derates_raises(self):
        """Projects none of whose units has derate data are allowed (no
        weather derate), but a unit without data in a project whose other
        units have data fails the step before any CSV is written."""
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
        units = pd.read_csv(
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_unit_availability_params.csv"
        )
        extra_unit = units[units["project"] == "Gas"].iloc[[0]].copy()
        extra_unit["unit"] = "GasNoDerates"
        units = pd.concat([units, extra_unit], ignore_index=True)
        test_units_csv = os.path.join(out_dir.name, "units.csv")
        units.to_csv(test_units_csv, index=False)
        derate_dir = os.path.join(out_dir.name, "derates")

        with self.assertRaisesRegex(ValueError, r"GasNoDerates \(project Gas\)"):
            create_sync_gen_weather_derate_input_csvs_main(
                [
                    "--database",
                    db_path,
                    "--availability_profile_input_csv",
                    "./csvs_test_examples/raw_data_ra_toolkit/project/availability/user_defined_weather_derates.csv",
                    "--units_input_csv",
                    test_units_csv,
                    "--output_directory",
                    derate_dir,
                    "--quiet",
                    "--overwrite",
                ]
            )
        self.assertEqual(os.listdir(derate_dir), [])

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

    def test_input_csvs_are_not_stored(self):
        """Rerunning with the same input CSVs gives the same profiles (no
        unique-constraint errors), and nothing is stored."""
        outputs = []
        for _ in range(2):
            out_dir = self.make_out_dir()
            create_sync_gen_weather_derate_input_csvs_main(
                [
                    "--database",
                    self.db_path,
                    "--availability_profile_input_csv",
                    DERATES_CSV,
                    "--units_input_csv",
                    UNIT_PARAMS_CSV,
                    "--output_directory",
                    out_dir,
                    "--exogenous_availability_weather_scenario_id",
                    "1",
                    "--exogenous_availability_weather_scenario_name",
                    "test",
                    "--n_parallel_projects",
                    "2",
                    "--overwrite",
                    "--quiet",
                ]
            )
            outputs.append(self.read_outputs(out_dir))

        self.assertTrue(outputs[0])
        self.assertEqual(list(outputs[1]), list(outputs[0]))
        # Some projects have no derates other than 1
        self.assertTrue(any(not df.empty for df in outputs[0].values()))
        for f in outputs[0]:
            pd.testing.assert_frame_equal(outputs[1][f], outputs[0][f], obj=f)
        self.assert_tables_row_counts(
            {
                "raw_data_availability_profiles": 0,
                "raw_data_unit_availability_params": 0,
            }
        )

    def test_derate_gap_raises(self):
        """A unit missing hours that the other units of its timeseries have
        would silently understate its project's derate in those hours; the
        projects with no derate data at all (the fixture's Batteries, Hybrid
        and TestOnes) are not reported."""
        derates = pd.read_csv(DERATES_CSV)
        derates_csv = os.path.join(self.make_out_dir(), "gap.csv")
        derates[
            ~(
                (derates["unit"] == "GasCT1")
                & (derates["year"] == 2010)
                & (derates["month"] == 7)
                & (derates["day_of_month"] == 4)
                & (derates["hour_of_day"] == 18)
            )
        ].to_csv(derates_csv, index=False)
        with self.assertRaisesRegex(
            ValueError,
            "gaps for 1 \\(project, year, unit\\) combinations, e.g.: "
            "project Gas 2010 unit GasCT1 \\(8759 of 8760 hours\\)",
        ):
            create_sync_gen_weather_derate_input_csvs_main(
                [
                    "--database",
                    self.db_path,
                    "--availability_profile_input_csv",
                    derates_csv,
                    "--units_input_csv",
                    UNIT_PARAMS_CSV,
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
