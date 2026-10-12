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

import filecmp
import os
import sqlite3
import tempfile
import unittest

import pandas as pd

from db.create_database import main as create_database_main
from ra_toolkit.temporal.create_monte_carlo_weather_draws import (
    main as create_monte_carlo_weather_draws_main,
)
from ra_toolkit.temporal.create_monte_carlo_weather_draw_profiles import (
    main as create_monte_carlo_weather_draw_profiles_main,
)
from ra_toolkit.project.availability.weather_derates.create_monte_carlo_gen_weather_derate_input_csvs import (
    main as create_monte_carlo_gen_weather_derate_input_csvs_main,
)

DERATES_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
    "/user_defined_weather_derates.csv"
)
UNIT_PARAMS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
    "/user_defined_unit_availability_params.csv"
)


class TestCreateMonteCarloGenWeatherDerateInputCsvs(unittest.TestCase):
    """
    Test create_monte_carlo_gen_weather_derate_input_csvs script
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

        # Create monte carlo weather draws (prerequisite)
        weather_draws_args = [
            "--database",
            cls.db_path,
            "--input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/monte_carlo_weather"
            "/user_defined_monte_carlo_weather_bins.csv",
            "--weather_draws_seed",
            "0",
            "--n_iterations",
            "2",
            "--study_year",
            "2026",
            "--quiet",
        ]
        create_monte_carlo_weather_draws_main(weather_draws_args)

        # Create monte carlo weather draw profiles (prerequisite)
        weather_profiles_args = [
            "--database",
            cls.db_path,
            "--timeseries_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/"
            "/user_defined_monte_carlo_timeseries_thermal_only.csv",
            "--timeseries_type",
            "availability",
            "--raw_data_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
            "/user_defined_weather_derates.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/availability/"
            "/user_defined_unit_availability_params.csv",
            "--study_year",
            "2026",
            "--quiet",
        ]
        create_monte_carlo_weather_draw_profiles_main(weather_profiles_args)

    def test_create_monte_carlo_gen_weather_derate_input_csvs(self):
        """Test create_monte_carlo_gen_weather_derate_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--output_directory",
            "./csvs_test_examples/project/availability/exogenous_weather",
            "--exogenous_availability_weather_scenario_id",
            "5",
            "--exogenous_availability_weather_scenario_name",
            "ra_toolkit_module_tests_mc",
            "--stage_id",
            "1",
            "--overwrite",
            "--n_parallel_projects",
            "4",
            "--quiet",
        ]
        create_monte_carlo_gen_weather_derate_input_csvs_main(args)

    def test_csv_loading_flags(self):
        """The step's --availability_profile_input_csv and --units_input_csv
        flags are read (regression: main() read a nonexistent
        parsed_args.input_csv). The stored rows are deleted, so the derates
        can only match the committed ones if the step reads the CSVs; the
        stored rows are restored afterwards for the other tests."""
        tables = [
            "raw_data_availability_profiles",
            "raw_data_unit_availability_params",
        ]
        conn = sqlite3.connect(self.db_path)
        stored = {t: pd.read_sql(f"SELECT * FROM {t};", conn) for t in tables}
        for t in tables:
            conn.execute(f"DELETE FROM {t};")
        conn.commit()
        conn.close()

        def restore_stored_rows():
            restore_conn = sqlite3.connect(self.db_path)
            for t, df in stored.items():
                df.to_sql(t, restore_conn, if_exists="append", index=False)
            restore_conn.commit()
            restore_conn.close()

        self.addCleanup(restore_stored_rows)

        with tempfile.TemporaryDirectory() as out_dir:
            args = [
                "--database",
                self.db_path,
                "--availability_profile_input_csv",
                "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
                "/user_defined_weather_derates.csv",
                "--units_input_csv",
                "./csvs_test_examples/raw_data_ra_toolkit/project/availability"
                "/user_defined_unit_availability_params.csv",
                "--output_directory",
                out_dir,
                "--exogenous_availability_weather_scenario_id",
                "5",
                "--exogenous_availability_weather_scenario_name",
                "ra_toolkit_module_tests_mc",
                "--stage_id",
                "1",
                "--overwrite",
                "--quiet",
            ]
            create_monte_carlo_gen_weather_derate_input_csvs_main(args)

            committed_dir = (
                "./csvs_test_examples/project/availability/exogenous_weather"
            )
            written = sorted(f for f in os.listdir(out_dir) if f.endswith(".csv"))
            self.assertEqual(
                written,
                [
                    f"{prj}-5-ra_toolkit_module_tests_mc.csv"
                    for prj in ["Batteries", "Gas", "Hybrid", "TestOnes"]
                ],
            )
            for f in written:
                self.assertTrue(
                    filecmp.cmp(
                        os.path.join(out_dir, f),
                        os.path.join(committed_dir, f),
                        shallow=False,
                    ),
                    f,
                )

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

    def test_input_csvs_match_stored_inputs(self):
        """Passing the stored derates and unit parameters as CSVs gives the
        same profiles from every worker process, and nothing is stored."""
        common_args = [
            "--database",
            self.db_path,
            "--exogenous_availability_weather_scenario_id",
            "1",
            "--exogenous_availability_weather_scenario_name",
            "test",
            "--overwrite",
            "--n_parallel_projects",
            "2",
            "--quiet",
        ]
        stored_dir = self.make_out_dir()
        create_monte_carlo_gen_weather_derate_input_csvs_main(
            common_args + ["--output_directory", stored_dir]
        )
        csv_dir = self.make_out_dir()
        create_monte_carlo_gen_weather_derate_input_csvs_main(
            common_args
            + [
                "--output_directory",
                csv_dir,
                "--availability_profile_input_csv",
                DERATES_CSV,
                "--units_input_csv",
                UNIT_PARAMS_CSV,
            ]
        )

        stored = self.read_outputs(stored_dir)
        self.assertTrue(stored)
        from_csvs = self.read_outputs(csv_dir)
        self.assertEqual(list(from_csvs), list(stored))
        # Some projects have no derates other than 1
        self.assertTrue(any(not df.empty for df in stored.values()))
        for f in stored:
            pd.testing.assert_frame_equal(from_csvs[f], stored[f], obj=f)
        self.assert_tables_row_counts(
            {
                "raw_data_availability_profiles": len(pd.read_csv(DERATES_CSV)),
                "raw_data_unit_availability_params": len(pd.read_csv(UNIT_PARAMS_CSV)),
            }
        )

    def first_drawn_day(self, timeseries_name):
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        return conn.execute(
            f"SELECT {timeseries_name}_year, {timeseries_name}_month, "
            f"{timeseries_name}_day_of_month FROM aux_weather_iterations "
            "ORDER BY weather_iteration, draw_number LIMIT 1;"
        ).fetchone()

    def write_without(self, csv_path, name, unit, year=None, month=None, day=None):
        """Copy of the CSV without the unit's rows (on the given day)."""
        df = pd.read_csv(csv_path)
        drop = df["unit"] == unit
        if year is not None:
            drop &= (
                (df["year"] == year)
                & (df["month"] == month)
                & (df["day_of_month"] == day)
            )
        path = os.path.join(self.make_out_dir(), name)
        df[~drop].to_csv(path, index=False)
        return path

    def run_derates(self, derates_csv):
        create_monte_carlo_gen_weather_derate_input_csvs_main(
            [
                "--database",
                self.db_path,
                "--output_directory",
                self.make_out_dir(),
                "--availability_profile_input_csv",
                derates_csv,
                "--units_input_csv",
                UNIT_PARAMS_CSV,
                "--overwrite",
                "--quiet",
            ]
        )

    def test_derate_gap_on_a_drawn_day_raises(self):
        year, month, day = self.first_drawn_day("thermal")
        derates_csv = self.write_without(
            DERATES_CSV, "gap.csv", "GasCT1", year, month, day
        )
        with self.assertRaisesRegex(
            ValueError,
            f"project Gas unit GasCT1 {year}-{month:02d}-{day:02d} " f"\\(0 hours\\)",
        ):
            self.run_derates(derates_csv)

    def test_project_with_some_units_without_derates_raises(self):
        """Projects with no derate data at all (Batteries, Hybrid, TestOnes)
        are fine, but a unit without derates in a project whose other units
        have them would silently understate the project's derate."""
        derates_csv = self.write_without(DERATES_CSV, "no_ct.csv", "GasCT1")
        with self.assertRaisesRegex(ValueError, "project Gas unit GasCT1"):
            self.run_derates(derates_csv)

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
