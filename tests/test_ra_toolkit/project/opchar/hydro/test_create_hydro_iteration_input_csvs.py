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
import tempfile
import unittest

import pandas as pd

from db.create_database import main as create_database_main
from tests.test_ra_toolkit.raw_data_fixtures import (
    WEATHER_BINS_CSV,
    count_rows,
    load_raw_tables,
)
from ra_toolkit.temporal.create_monte_carlo_weather_draws import (
    main as create_monte_carlo_weather_draws_main,
)
from ra_toolkit.project.opchar.hydro.create_hydro_iteration_input_csvs import (
    main as create_hydro_iteration_input_csvs_main,
)

HYDRO_OPCHARS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/hydro"
    "/ra_toolkit_hydro.csv"
)
BT_HORIZONS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/hydro"
    "/user_defined_bt_horizons.csv"
)
HYDRO_YEARS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/project/opchar/hydro"
    "/user_defined_hydro_years.csv"
)


class TestCreateHydroIterationInputCsvs(unittest.TestCase):
    """
    Test create_hydro_iteration_input_csvs script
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

        # Store the data the tests share (the steps' input CSVs apply to one
        # run only)
        load_raw_tables(
            cls.db_path,
            {
                "user_defined_weather_bins": WEATHER_BINS_CSV,
                "raw_data_project_hydro_opchars_by_year_month": HYDRO_OPCHARS_CSV,
                "user_defined_balancing_type_horizons": BT_HORIZONS_CSV,
                "raw_data_hydro_years": HYDRO_YEARS_CSV,
            },
        )

        # Create monte carlo weather draws (prerequisite)
        weather_draws_args = [
            "--database",
            cls.db_path,
            "--weather_draws_seed",
            "0",
            "--n_iterations",
            "2",
            "--study_year",
            "2026",
            "--quiet",
        ]
        create_monte_carlo_weather_draws_main(weather_draws_args)

    def test_parallel_matches_serial(self):
        """n_parallel_projects=4 produces byte-identical CSVs to n_parallel_projects=1.
        Catches any row-ordering or data-loss bugs in the spawn pool implementation."""
        serial_dir = (
            "./csvs_test_examples/project/opchar/hydro_operational_chars_serial"
        )
        parallel_dir = (
            "./csvs_test_examples/project/opchar/hydro_operational_chars_parallel"
        )
        os.makedirs(serial_dir, exist_ok=True)
        os.makedirs(parallel_dir, exist_ok=True)

        common_args = [
            "--database",
            self.db_path,
            "--stage_id",
            "1",
            "--hydro_operational_chars_scenario_id",
            "8",
            "--hydro_operational_chars_scenario_name",
            "ra_toolkit_parallel_consistency_test",
            "--overwrite",
            "--quiet",
        ]

        create_hydro_iteration_input_csvs_main(
            common_args
            + ["--output_directory", serial_dir, "--n_parallel_projects", "1"]
        )
        create_hydro_iteration_input_csvs_main(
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

        sort_cols = ["hydro_iteration", "balancing_type_project", "horizon"]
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

    def test_create_hydro_iteration_input_csvs(self):
        """Test create_hydro_iteration_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--stage_id",
            "1",
            "--hydro_operational_chars_scenario_id",
            "7",
            "--hydro_operational_chars_scenario_name",
            "ra_toolkit_module_tests",
            "--output_directory",
            "./csvs_test_examples/project/opchar/hydro_operational_chars",
            "--n_parallel_projects",
            "4",
            "--quiet",
            "--overwrite",
        ]
        create_hydro_iteration_input_csvs_main(args)

    def test_input_csvs_apply_to_the_run_only(self):
        """The hydro input CSVs take the place of the tables' contents in
        the main process and in every worker: against a database without
        hydro data, the CSVs written match the ones from the stored data, and
        nothing is stored."""
        csv_by_table = {
            "raw_data_project_hydro_opchars_by_year_month": HYDRO_OPCHARS_CSV,
            "raw_data_hydro_years": HYDRO_YEARS_CSV,
            "user_defined_balancing_type_horizons": BT_HORIZONS_CSV,
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            empty_db_path = os.path.join(tmp_dir, "no_hydro_data.db")
            create_database_main(
                [
                    "--database",
                    empty_db_path,
                    "--db_schema",
                    "../ra_toolkit/raw_data_db_schema.sql",
                    "--quiet",
                ]
            )
            common_args = [
                "--stage_id",
                "1",
                "--hydro_operational_chars_scenario_id",
                "1",
                "--hydro_operational_chars_scenario_name",
                "test",
                "--n_parallel_projects",
                "2",
                "--overwrite",
                "--quiet",
            ]
            stored_dir = os.path.join(tmp_dir, "stored")
            create_hydro_iteration_input_csvs_main(
                ["--database", self.db_path, "--output_directory", stored_dir]
                + common_args
            )
            csv_dir = os.path.join(tmp_dir, "from_csvs")
            create_hydro_iteration_input_csvs_main(
                [
                    "--database",
                    empty_db_path,
                    "--output_directory",
                    csv_dir,
                    "--project_hydro_opchars_by_year_month_input_csv",
                    HYDRO_OPCHARS_CSV,
                    "--hydro_years_input_csv",
                    HYDRO_YEARS_CSV,
                    "--balancing_type_horizons_input_csv",
                    BT_HORIZONS_CSV,
                ]
                + common_args
            )

            written = sorted(f for f in os.listdir(stored_dir) if f.endswith(".csv"))
            self.assertTrue(written)
            self.assertEqual(
                sorted(f for f in os.listdir(csv_dir) if f.endswith(".csv")), written
            )
            for fname in written:
                stored = pd.read_csv(os.path.join(stored_dir, fname))
                self.assertFalse(stored.empty, fname)
                pd.testing.assert_frame_equal(
                    pd.read_csv(os.path.join(csv_dir, fname)), stored, obj=fname
                )
            for table in csv_by_table:
                self.assertEqual(count_rows(empty_db_path, table), 0, table)

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
