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
from ra_toolkit.load.create_sync_load_input_csvs import (
    main as create_sync_load_input_csvs_main,
)

LOAD_CSV = "./csvs_test_examples/raw_data_ra_toolkit/system_load/ra_toolkit_load.csv"
UNITS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/system_load"
    "/user_defined_load_zone_units.csv"
)


class TestCreateSyncLoadInputCsvs(unittest.TestCase):
    """
    Test create_sync_load_input_csvs script
    """

    @classmethod
    def setUpClass(cls):
        """Set up test environment"""
        os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", "..", "db"))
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

    def test_create_sync_load_input_csvs(self):
        """Test create_sync_load_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--load_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/system_load"
            "/ra_toolkit_load.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/system_load"
            "/user_defined_load_zone_units.csv",
            "--output_directory",
            "./csvs_test_examples/system_load/system_load",
            "--load_scenario_id",
            "13",
            "--load_scenario_name",
            "ra_toolkit_module_tests_sync",
            "--load_components_scenario_id",
            "7",
            "--load_components_scenario_name",
            "ra_toolkit_module_tests_sync",
            "--load_levels_scenario_id",
            "14",
            "--load_levels_scenario_name",
            "ra_toolkit_module_tests_sync",
            "--load_levels_overwrite",
            "--load_components_overwrite",
            "--load_scenario_overwrite",
            "--quiet",
        ]
        create_sync_load_input_csvs_main(args)

    def test_study_year_offsets_timepoints(self):
        """With --study_year, timepoint IDs are YYYY0001 through YYYY8760
        (per weather iteration) instead of 1 through 8760."""
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        args = [
            "--database",
            self.db_path,
            "--load_profile_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/system_load"
            "/ra_toolkit_load.csv",
            "--units_input_csv",
            "./csvs_test_examples/raw_data_ra_toolkit/system_load"
            "/user_defined_load_zone_units.csv",
            "--output_directory",
            out_dir.name,
            "--load_levels_scenario_id",
            "14",
            "--load_levels_scenario_name",
            "study_year_test",
            "--study_year",
            "2026",
            "--skip_load_scenario",
            "--skip_load_components",
            "--load_levels_overwrite",
            "--quiet",
        ]
        create_sync_load_input_csvs_main(args)

        df = pd.read_csv(
            os.path.join(out_dir.name, "load_levels", "14_study_year_test.csv")
        )
        self.assertFalse(df.empty)
        hour_of_year = df["timepoint"] - 2026 * 10000
        self.assertTrue((hour_of_year >= 1).all())
        self.assertTrue((hour_of_year <= 8784).all())
        # Every (zone, weather iteration) starts at hour 1 of the study year
        self.assertTrue(
            (
                df.groupby(["load_zone", "weather_iteration"])["timepoint"].min()
                == 2026 * 10000 + 1
            ).all()
        )

    def run_load_levels(self, out_dir, load_csv, units_csv):
        create_sync_load_input_csvs_main(
            [
                "--database",
                self.db_path,
                "--load_profile_input_csv",
                load_csv,
                "--units_input_csv",
                units_csv,
                "--output_directory",
                out_dir,
                "--load_levels_scenario_id",
                "1",
                "--load_levels_scenario_name",
                "test",
                "--skip_load_scenario",
                "--skip_load_components",
                "--load_levels_overwrite",
                "--quiet",
            ]
        )
        return pd.read_csv(os.path.join(out_dir, "load_levels", "1_test.csv"))

    def test_input_csvs_are_not_stored(self):
        """The input CSVs apply to one run only: several forecasts can be
        run against the same raw database, and nothing is stored in it."""
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        load = pd.read_csv(LOAD_CSV)
        forecast_csv = os.path.join(out_dir.name, "forecast.csv")
        load.assign(value=load["value"] * 1.25).to_csv(forecast_csv, index=False)

        stored = self.run_load_levels(out_dir.name, LOAD_CSV, UNITS_CSV)
        forecast = self.run_load_levels(out_dir.name, forecast_csv, UNITS_CSV)

        pd.testing.assert_series_equal(
            forecast["load_mw"],
            stored["load_mw"] * 1.25,
            check_exact=False,
            rtol=1e-9,
        )
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        for table in ("raw_data_system_load", "user_defined_load_zone_units"):
            self.assertEqual(
                conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone(), (0,)
            )

    def test_unit_gap_raises(self):
        """A unit missing hours that other units of the year have fails
        instead of silently understating its zone's load."""
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        load = pd.read_csv(LOAD_CSV)
        load_csv = os.path.join(out_dir.name, "two_units.csv")
        units_csv = os.path.join(out_dir.name, "two_units_map.csv")
        second_unit = load.assign(unit="Zone1_com")
        # Drop the second unit's hour 5 of Jan 3, 2011
        second_unit = second_unit[
            ~(
                (second_unit["year"] == 2011)
                & (second_unit["month"] == 1)
                & (second_unit["day_of_month"] == 3)
                & (second_unit["hour_of_day"] == 5)
            )
        ]
        pd.concat([load, second_unit]).to_csv(load_csv, index=False)
        pd.DataFrame(
            {
                "unit": ["Zone1", "Zone1_com"],
                "load_zone": "Zone1",
                "unit_weight": [0.5, 0.5],
            }
        ).to_csv(units_csv, index=False)

        with self.assertRaisesRegex(
            ValueError, "2011 unit Zone1_com \\(8759 of 8760 hours\\)"
        ):
            self.run_load_levels(out_dir.name, load_csv, units_csv)

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
