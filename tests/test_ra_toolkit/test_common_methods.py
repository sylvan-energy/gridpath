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

import os
import pickle
import sqlite3
import tempfile
import unittest

import pandas as pd

from ra_toolkit.common_methods import attach_run_inputs, run_input_tables

SCHEMA = """
CREATE TABLE raw_data_system_load
(
    year         INTEGER,
    month        INTEGER,
    day_of_month INTEGER,
    day_type     INTEGER,
    hour_of_day  INTEGER,
    unit         VARCHAR(64),
    value        FLOAT,
    PRIMARY KEY (year, month, day_of_month, hour_of_day, unit)
);
CREATE TABLE user_defined_load_zone_units
(
    unit            TEXT,
    load_zone       TEXT,
    unit_weight     DECIMAL,
    timeseries_name VARCHAR(32),
    PRIMARY KEY (unit, load_zone)
);
"""

LOAD_COLUMNS = [
    "year",
    "month",
    "day_of_month",
    "day_type",
    "hour_of_day",
    "unit",
    "value",
]


class TestRunInputTables(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tmp = tmp_dir.name
        self.db_path = os.path.join(self.tmp, "raw.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO raw_data_system_load VALUES (2010, 1, 1, 0, 1, 'A', 100);"
        )
        conn.execute(
            "INSERT INTO user_defined_load_zone_units VALUES ('A', 'Z', 1, 'load');"
        )
        conn.commit()
        conn.close()

    def write_csv(self, name, rows, columns=LOAD_COLUMNS):
        path = os.path.join(self.tmp, name)
        pd.DataFrame(rows, columns=columns).to_csv(path, index=False)
        return path

    def connect(self, run_inputs):
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        attach_run_inputs(conn=conn, run_inputs=run_inputs)
        return conn

    def test_csv_rows_replace_table_rows_on_attached_connections(self):
        csv_path = self.write_csv(
            "forecast.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0), (2010, 1, 1, 0, 2, "A", 160.0)],
        )
        with run_input_tables(
            db_path=self.db_path,
            csv_by_table={
                "raw_data_system_load": csv_path,
                "user_defined_load_zone_units": None,
            },
        ) as run_inputs:
            self.assertEqual(run_inputs.tables, ("raw_data_system_load",))
            # Any number of connections (e.g., one per worker process) see
            # the CSV rows; tables without a CSV are unaffected
            for _ in range(2):
                conn = self.connect(run_inputs)
                self.assertEqual(
                    conn.execute(
                        "SELECT hour_of_day, value FROM raw_data_system_load "
                        "ORDER BY hour_of_day;"
                    ).fetchall(),
                    [(1, 150.0), (2, 160.0)],
                )
                self.assertEqual(
                    conn.execute(
                        "SELECT unit FROM user_defined_load_zone_units;"
                    ).fetchall(),
                    [("A",)],
                )
                conn.close()
            scratch_dir = os.path.dirname(run_inputs.db_path)

        # Nothing reached the raw database, and the scratch database is gone
        self.assertEqual(
            self.connect(None)
            .execute("SELECT value FROM raw_data_system_load;")
            .fetchall(),
            [(100.0,)],
        )
        self.assertFalse(os.path.exists(scratch_dir))

    def test_run_inputs_are_read_only(self):
        csv_path = self.write_csv("forecast.csv", [(2010, 1, 1, 0, 1, "A", 150.0)])
        with run_input_tables(
            db_path=self.db_path, csv_by_table={"raw_data_system_load": csv_path}
        ) as run_inputs:
            conn = self.connect(run_inputs)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO raw_data_system_load "
                    "VALUES (2010, 1, 1, 0, 2, 'A', 1);"
                )
            conn.close()

    def test_run_inputs_can_be_passed_to_worker_processes(self):
        csv_path = self.write_csv("forecast.csv", [(2010, 1, 1, 0, 1, "A", 150.0)])
        with run_input_tables(
            db_path=self.db_path, csv_by_table={"raw_data_system_load": csv_path}
        ) as run_inputs:
            self.assertEqual(pickle.loads(pickle.dumps(run_inputs)), run_inputs)

    def test_no_csvs_means_no_run_inputs(self):
        with run_input_tables(
            db_path=self.db_path, csv_by_table={"raw_data_system_load": None}
        ) as run_inputs:
            self.assertIsNone(run_inputs)
            conn = self.connect(run_inputs)
            self.assertEqual(
                conn.execute("SELECT value FROM raw_data_system_load;").fetchall(),
                [(100.0,)],
            )

    def test_csv_columns_may_be_a_subset(self):
        csv_path = self.write_csv(
            "no_day_type.csv",
            [(2010, 1, 1, 1, "A", 150.0)],
            columns=["year", "month", "day_of_month", "hour_of_day", "unit", "value"],
        )
        with run_input_tables(
            db_path=self.db_path, csv_by_table={"raw_data_system_load": csv_path}
        ) as run_inputs:
            conn = self.connect(run_inputs)
            self.assertEqual(
                conn.execute(
                    "SELECT day_type, value FROM raw_data_system_load;"
                ).fetchall(),
                [(None, 150.0)],
            )
            conn.close()

    def assert_run_input_tables_raise(self, csv_by_table, message):
        with self.assertRaisesRegex(ValueError, message):
            with run_input_tables(db_path=self.db_path, csv_by_table=csv_by_table):
                pass

    def test_duplicate_rows_raise(self):
        csv_path = self.write_csv(
            "duplicates.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0), (2010, 1, 1, 0, 1, "A", 151.0)],
        )
        self.assert_run_input_tables_raise(
            {"raw_data_system_load": csv_path}, "duplicates.csv"
        )

    def test_unknown_column_raises(self):
        csv_path = self.write_csv(
            "extra_column.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0, 2030)],
            columns=LOAD_COLUMNS + ["study_year"],
        )
        self.assert_run_input_tables_raise(
            {"raw_data_system_load": csv_path}, "study_year"
        )

    def test_unknown_table_raises(self):
        self.assert_run_input_tables_raise(
            {"raw_data_nonexistent": self.write_csv("any.csv", [])},
            "does not exist",
        )


if __name__ == "__main__":
    unittest.main()
