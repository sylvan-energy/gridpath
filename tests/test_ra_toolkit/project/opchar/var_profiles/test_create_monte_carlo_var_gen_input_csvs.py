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
from ra_toolkit.temporal.create_monte_carlo_weather_draws import (
    main as create_monte_carlo_weather_draws_main,
)
from ra_toolkit.temporal.create_monte_carlo_weather_draw_profiles import (
    main as create_monte_carlo_weather_draw_profiles_main,
)
from ra_toolkit.project.opchar.var_profiles.create_monte_carlo_var_gen_input_csvs import (
    main as create_monte_carlo_var_gen_input_csvs_main,
)

VAR_PROFILES_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar"
    "/var_profiles/pudl_ra_toolkit_var_profiles.csv"
)
VAR_UNITS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar"
    "/user_defined_var_project_units.csv"
)


class TestCreateMonteCarloVarGenInputCsvs(unittest.TestCase):
    """
    Test create_monte_carlo_var_gen_input_csvs script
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
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/"
            "/user_defined_monte_carlo_timeseries_var_only.csv",
            "--timeseries_type",
            "var_profiles",
            "--raw_data_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar"
            "/var_profiles/pudl_ra_toolkit_var_profiles.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/"
            "/user_defined_var_project_units.csv",
            "--study_year",
            "2026",
            "--quiet",
        ]
        create_monte_carlo_weather_draw_profiles_main(weather_profiles_args)

    def test_parallel_matches_serial(self):
        """n_parallel_projects=4 produces byte-identical CSVs to n_parallel_projects=1.
        Catches any row-ordering or data-loss bugs in the spawn pool implementation."""
        serial_dir = (
            "./csvs_test_examples/project/opchar/variable_generator_profiles_serial"
        )
        parallel_dir = (
            "./csvs_test_examples/project/opchar/variable_generator_profiles_parallel"
        )
        os.makedirs(serial_dir, exist_ok=True)
        os.makedirs(parallel_dir, exist_ok=True)

        common_args = [
            "--database",
            self.db_path,
            "--variable_generator_profile_scenario_id",
            "8",
            "--variable_generator_profile_scenario_name",
            "ra_toolkit_parallel_consistency_test",
            "--stage_id",
            "1",
            "--overwrite",
            "--quiet",
        ]

        create_monte_carlo_var_gen_input_csvs_main(
            common_args
            + ["--output_directory", serial_dir, "--n_parallel_projects", "1"]
        )
        create_monte_carlo_var_gen_input_csvs_main(
            common_args
            + ["--output_directory", parallel_dir, "--n_parallel_projects", "4"]
        )

        serial_files = sorted(f for f in os.listdir(serial_dir) if f.endswith(".csv"))
        parallel_files = sorted(
            f for f in os.listdir(parallel_dir) if f.endswith(".csv")
        )
        self.assertEqual(
            serial_files,
            parallel_files,
            "Different set of output files between serial and parallel runs",
        )

        sort_cols = ["weather_iteration", "timepoint"]
        for fname in serial_files:
            s = pd.read_csv(os.path.join(serial_dir, fname))
            p = pd.read_csv(os.path.join(parallel_dir, fname))
            s = s.sort_values(sort_cols).reset_index(drop=True)
            p = p.sort_values(sort_cols).reset_index(drop=True)
            pd.testing.assert_frame_equal(
                s,
                p,
                check_like=False,
                obj=f"{fname}: serial vs parallel",
            )

    def test_create_monte_carlo_var_gen_input_csvs(self):
        """Test create_monte_carlo_var_gen_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--output_directory",
            "./csvs_test_examples/project/opchar/variable_generator_profiles",
            "--variable_generator_profile_scenario_id",
            "7",
            "--variable_generator_profile_scenario_name",
            "ra_toolkit_module_tests_mc",
            "--stage_id",
            "1",
            "--overwrite",
            "--n_parallel_projects",
            "4",
            "--quiet",
        ]
        create_monte_carlo_var_gen_input_csvs_main(args)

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

    def test_profile_csv_replaces_stored_profiles_for_the_run(self):
        """Profiles passed as CSVs are used instead of the stored ones by
        every worker process, and nothing is stored."""
        common_args = [
            "--database",
            self.db_path,
            "--variable_generator_profile_scenario_id",
            "1",
            "--variable_generator_profile_scenario_name",
            "test",
            "--overwrite",
            "--n_parallel_projects",
            "2",
            "--quiet",
        ]
        stored_dir = self.make_out_dir()
        create_monte_carlo_var_gen_input_csvs_main(
            common_args + ["--output_directory", stored_dir]
        )

        csv_dir = self.make_out_dir()
        profiles = pd.read_csv(VAR_PROFILES_CSV)
        profiles_csv = os.path.join(csv_dir, "half_profiles.csv")
        profiles.assign(value=profiles["value"] * 0.5).to_csv(profiles_csv, index=False)
        out_dir = self.make_out_dir()
        create_monte_carlo_var_gen_input_csvs_main(
            common_args
            + [
                "--output_directory",
                out_dir,
                "--variable_generator_profile_input_csv",
                profiles_csv,
                "--units_input_csv",
                VAR_UNITS_CSV,
            ]
        )

        stored = self.read_outputs(stored_dir)
        halved = self.read_outputs(out_dir)
        self.assertEqual(list(halved), list(stored))
        self.assertTrue(stored)
        for f in stored:
            self.assertFalse(stored[f].empty, f)
            pd.testing.assert_series_equal(
                halved[f]["cap_factor"],
                stored[f]["cap_factor"] * 0.5,
                check_exact=False,
                rtol=1e-9,
                obj=f,
            )
        self.assert_tables_row_counts(
            {
                "raw_data_var_profiles": len(profiles),
                "raw_data_var_project_units": len(pd.read_csv(VAR_UNITS_CSV)),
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

    def test_profile_gap_on_a_drawn_day_raises(self):
        """A unit missing a drawn source day fails before anything is
        written, instead of silently understating its project's profile."""
        year, month, day = self.first_drawn_day("wind")
        profiles_csv = self.write_without(
            VAR_PROFILES_CSV, "gap.csv", "Wind", year, month, day
        )
        out_dir = self.make_out_dir()
        with self.assertRaisesRegex(
            ValueError,
            f"'wind' timeseries, e.g.: project Wind unit Wind "
            f"{year}-{month:02d}-{day:02d} \\(0 hours\\)",
        ):
            create_monte_carlo_var_gen_input_csvs_main(
                [
                    "--database",
                    self.db_path,
                    "--output_directory",
                    out_dir,
                    "--variable_generator_profile_input_csv",
                    profiles_csv,
                    "--units_input_csv",
                    VAR_UNITS_CSV,
                    "--overwrite",
                    "--quiet",
                ]
            )
        self.assertEqual(os.listdir(out_dir), [])

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
