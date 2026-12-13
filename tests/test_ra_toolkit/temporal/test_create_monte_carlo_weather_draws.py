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

from db.create_database import main as create_database_main
from tests.test_ra_toolkit.raw_data_fixtures import WEATHER_BINS_CSV, load_raw_tables
from ra_toolkit.temporal.create_monte_carlo_weather_draws import (
    main as create_monte_carlo_weather_draws_main,
)


class TestCreateMonteCarloWeatherDraws(unittest.TestCase):
    """
    Test create_monte_carlo_weather_draws script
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
        load_raw_tables(cls.db_path, {"user_defined_weather_bins": WEATHER_BINS_CSV})

    def test_create_monte_carlo_weather_draws(self):
        """Test create_monte_carlo_weather_draws with hardcoded arguments"""
        args = [
            "--database",
            self.db_path,
            "--weather_draws_seed",
            "0",
            "--n_iterations",
            "2",
            "--study_year",
            "2026",
            "--quiet",
        ]
        create_monte_carlo_weather_draws_main(args)

    def test_removed_input_csv_setting_raises(self):
        """The weather bins are loaded with load_raw_data; the removed
        input_csv setting is an error instead of being silently ignored."""
        with self.assertRaisesRegex(ValueError, "input_csv .* has been removed"):
            create_monte_carlo_weather_draws_main(
                [
                    "--database",
                    self.db_path,
                    "--input_csv",
                    WEATHER_BINS_CSV,
                    "--n_iterations",
                    "2",
                    "--quiet",
                ]
            )

    @classmethod
    def tearDownClass(cls):
        """Clean up test database"""
        cls.tmp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
