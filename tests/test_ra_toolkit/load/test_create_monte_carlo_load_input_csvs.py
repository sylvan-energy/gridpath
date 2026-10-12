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
from ra_toolkit.load.create_monte_carlo_load_input_csvs import (
    main as create_monte_carlo_load_input_csvs_main,
)

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", "..", "db"))

LOAD_CSV = "./csvs_test_examples/raw_data_ra_toolkit/system_load/ra_toolkit_load.csv"
UNITS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/system_load"
    "/user_defined_load_zone_units.csv"
)


def build_raw_db_with_draws(db_path, load_in_db=True):
    """
    Raw DB with two seeded weather iterations for study year 2026 and the
    'load' timeseries' source days drawn. With load_in_db=False, no load data
    or zone/unit mapping is stored; the draws use the years listed in
    user_defined_data_availability instead.
    """
    create_database_main(
        [
            "--database",
            db_path,
            "--db_schema",
            "../ra_toolkit/raw_data_db_schema.sql",
            "--quiet",
        ]
    )
    create_monte_carlo_weather_draws_main(
        [
            "--database",
            db_path,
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
    )
    if load_in_db:
        data_args = [
            "--raw_data_input_csv",
            LOAD_CSV,
            "--units_input_csv",
            UNITS_CSV,
        ]
    else:
        data_args = []
        conn = sqlite3.connect(db_path)
        conn.executemany(
            "INSERT INTO user_defined_data_availability VALUES ('load', ?);",
            [(2010,), (2011,)],
        )
        conn.commit()
        conn.close()
    create_monte_carlo_weather_draw_profiles_main(
        ["--database", db_path]
        + data_args
        + [
            "--timeseries_name",
            "load",
            "--consider_day_types",
            "1",
            "--timeseries_type",
            "load",
            "--study_year",
            "2026",
            "--timeseries_iteration_draw_initial_seed",
            "0",
            "--quiet",
        ]
    )


def write_forecast_csvs(directory, scale_by_unit, weight_by_unit):
    """
    Write a load CSV with one unit per entry of *scale_by_unit*, each the
    fixture's Zone1 load times its scale, and a zone/unit mapping putting all
    of them in Zone1 with the given weights.
    """
    base = pd.read_csv(LOAD_CSV)
    load_csv = os.path.join(directory, "forecast_load.csv")
    units_csv = os.path.join(directory, "forecast_units.csv")
    pd.concat(
        [
            base.assign(unit=unit, value=base["value"] * scale)
            for unit, scale in scale_by_unit.items()
        ]
    ).to_csv(load_csv, index=False)
    pd.DataFrame(
        {
            "unit": list(weight_by_unit),
            "load_zone": "Zone1",
            "unit_weight": list(weight_by_unit.values()),
            "timeseries_name": "load",
        }
    ).to_csv(units_csv, index=False)
    return load_csv, units_csv


def run_load_levels(db_path, out_dir, extra_args=()):
    create_monte_carlo_load_input_csvs_main(
        [
            "--database",
            db_path,
            "--output_directory",
            out_dir,
            "--load_levels_scenario_id",
            "1",
            "--load_levels_scenario_name",
            "test",
            "--skip_load_scenario",
            "--load_components_overwrite",
            "--load_levels_overwrite",
            "--quiet",
        ]
        + list(extra_args)
    )
    return pd.read_csv(os.path.join(out_dir, "load_levels", "1_test.csv"))


class TestCreateMonteCarloLoadInputCsvs(unittest.TestCase):
    """
    Test create_monte_carlo_load_input_csvs script
    """

    @classmethod
    def setUpClass(cls):
        """Set up test environment"""
        # The scratch DB lives in a per-class temp dir: a shared
        # CWD-relative DB file caused flaky lock/disk-I/O errors and stale
        # WAL state across test modules
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "step_test_temp.db")

        build_raw_db_with_draws(cls.db_path)

    def test_create_monte_carlo_load_input_csvs(self):
        """Test create_monte_carlo_load_input_csvs with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--output_directory",
            "./csvs_test_examples/system_load/system_load",
            "--load_scenario_id",
            "12",
            "--load_scenario_name",
            "ra_toolkit_module_tests_mc",
            "--load_components_scenario_id",
            "8",
            "--load_components_scenario_name",
            "ra_toolkit_module_tests_mc",
            "--load_levels_scenario_id",
            "13",
            "--load_levels_scenario_name",
            "ra_toolkit_module_tests_mc",
            "--load_levels_overwrite",
            "--load_components_overwrite",
            "--load_scenario_overwrite",
            "--quiet",
        ]
        create_monte_carlo_load_input_csvs_main(args)

    def make_out_dir(self):
        out_dir = tempfile.TemporaryDirectory()
        self.addCleanup(out_dir.cleanup)
        return out_dir.name

    def test_load_forecast_csv_with_multi_unit_zone(self):
        """A load forecast passed as CSVs replaces the stored load for the run
        only: zones sum their units' weighted load, several forecasts can use
        the same draws, and the raw database is left untouched."""
        stored = run_load_levels(self.db_path, self.make_out_dir())

        out_dir = self.make_out_dir()
        load_csv, units_csv = write_forecast_csvs(
            out_dir,
            scale_by_unit={"Zone1_res": 1.1, "Zone1_com": 2.0},
            weight_by_unit={"Zone1_res": 0.6, "Zone1_com": 0.4},
        )
        csv_args = [
            "--load_profile_input_csv",
            load_csv,
            "--units_input_csv",
            units_csv,
        ]
        forecast = run_load_levels(self.db_path, out_dir, csv_args)
        # Rerunning with the same CSVs works (nothing was stored)
        rerun = run_load_levels(self.db_path, out_dir, csv_args)

        key = ["load_zone", "weather_iteration", "stage_id", "timepoint"]
        pd.testing.assert_frame_equal(forecast[key], stored[key])
        pd.testing.assert_series_equal(
            forecast["load_mw"],
            stored["load_mw"] * (1.1 * 0.6 + 2.0 * 0.4),
            check_exact=False,
            rtol=1e-9,
        )
        pd.testing.assert_frame_equal(rerun, forecast)

        # One load component row per zone, not per unit
        components = pd.read_csv(
            os.path.join(out_dir, "load_components", "1_ra_toolkit.csv")
        )
        self.assertEqual(components["load_zone"].tolist(), ["Zone1"])

        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM raw_data_system_load;").fetchone(),
            (len(pd.read_csv(LOAD_CSV)),),
        )
        self.assertEqual(
            conn.execute("SELECT unit FROM user_defined_load_zone_units;").fetchall(),
            [("Zone1",)],
        )

    def test_load_gap_on_a_drawn_day_raises(self):
        """A unit missing a drawn source day fails before anything is
        written, instead of silently understating its zone's load."""
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        year, month, day = conn.execute(
            "SELECT load_year, load_month, load_day_of_month "
            "FROM aux_weather_iterations "
            "ORDER BY weather_iteration, draw_number LIMIT 1;"
        ).fetchone()

        out_dir = self.make_out_dir()
        load_csv, units_csv = write_forecast_csvs(
            out_dir,
            scale_by_unit={"Zone1_res": 1.0, "Zone1_com": 1.0},
            weight_by_unit={"Zone1_res": 0.5, "Zone1_com": 0.5},
        )
        load = pd.read_csv(load_csv)
        load[
            ~(
                (load["unit"] == "Zone1_com")
                & (load["year"] == year)
                & (load["month"] == month)
                & (load["day_of_month"] == day)
            )
        ].to_csv(load_csv, index=False)

        with self.assertRaisesRegex(
            ValueError, f"{year}-{month:02d}-{day:02d} unit Zone1_com \\(0 hours\\)"
        ):
            run_load_levels(
                self.db_path,
                out_dir,
                ["--load_profile_input_csv", load_csv, "--units_input_csv", units_csv],
            )
        self.assertFalse(
            os.path.exists(os.path.join(out_dir, "load_levels", "1_test.csv"))
        )

    def test_load_data_kept_out_of_the_database(self):
        """With the load years listed in user_defined_data_availability, the
        draws need no load data in the database, and a forecast CSV gives the
        same load levels as with the load stored."""
        tmp_dir = self.make_out_dir()
        db_path = os.path.join(tmp_dir, "no_load.db")
        build_raw_db_with_draws(db_path, load_in_db=False)

        csv_args = [
            "--load_profile_input_csv",
            LOAD_CSV,
            "--units_input_csv",
            UNITS_CSV,
        ]
        pd.testing.assert_frame_equal(
            run_load_levels(db_path, self.make_out_dir(), csv_args),
            run_load_levels(self.db_path, self.make_out_dir()),
        )

    def test_no_data_years_without_load_or_availability(self):
        tmp_dir = self.make_out_dir()
        db_path = os.path.join(tmp_dir, "no_years.db")
        create_database_main(
            [
                "--database",
                db_path,
                "--db_schema",
                "../ra_toolkit/raw_data_db_schema.sql",
                "--quiet",
            ]
        )
        create_monte_carlo_weather_draws_main(
            [
                "--database",
                db_path,
                "--input_csv",
                "./csvs_test_examples/raw_data_ra_toolkit/monte_carlo_weather"
                "/user_defined_monte_carlo_weather_bins.csv",
                "--n_iterations",
                "1",
                "--study_year",
                "2026",
                "--quiet",
            ]
        )
        with self.assertRaisesRegex(ValueError, "user_defined_data_availability"):
            create_monte_carlo_weather_draw_profiles_main(
                [
                    "--database",
                    db_path,
                    "--timeseries_name",
                    "load",
                    "--consider_day_types",
                    "1",
                    "--timeseries_type",
                    "load",
                    "--timeseries_iteration_draw_initial_seed",
                    "0",
                    "--quiet",
                ]
            )

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
