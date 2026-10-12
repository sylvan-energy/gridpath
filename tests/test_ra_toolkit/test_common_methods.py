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
import sqlite3
import tempfile
import unittest

import pandas as pd

from ra_toolkit.common_methods import shadow_table_with_csv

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
"""


class TestShadowTableWithCsv(unittest.TestCase):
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
        conn.commit()
        conn.close()

    def write_csv(self, name, rows, columns=None):
        path = os.path.join(self.tmp, name)
        pd.DataFrame(
            rows,
            columns=columns
            or [
                "year",
                "month",
                "day_of_month",
                "day_type",
                "hour_of_day",
                "unit",
                "value",
            ],
        ).to_csv(path, index=False)
        return path

    def connect(self):
        conn = sqlite3.connect(self.db_path)
        self.addCleanup(conn.close)
        return conn

    def test_csv_rows_replace_table_rows_for_the_connection_only(self):
        csv_path = self.write_csv(
            "forecast.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0), (2010, 1, 1, 0, 2, "A", 160.0)],
        )
        conn = self.connect()
        shadow_table_with_csv(
            conn=conn, table="raw_data_system_load", csv_path=csv_path
        )
        self.assertEqual(
            conn.execute(
                "SELECT hour_of_day, value FROM raw_data_system_load "
                "ORDER BY hour_of_day;"
            ).fetchall(),
            [(1, 150.0), (2, 160.0)],
        )
        # Nothing reaches the database file, even after a commit
        conn.commit()
        other = self.connect()
        self.assertEqual(
            other.execute("SELECT value FROM raw_data_system_load;").fetchall(),
            [(100.0,)],
        )

    def test_shadowing_again_replaces_the_previous_csv(self):
        conn = self.connect()
        for value in (150.0, 175.0):
            shadow_table_with_csv(
                conn=conn,
                table="raw_data_system_load",
                csv_path=self.write_csv(
                    f"forecast_{value}.csv", [(2010, 1, 1, 0, 1, "A", value)]
                ),
            )
        self.assertEqual(
            conn.execute("SELECT value FROM raw_data_system_load;").fetchall(),
            [(175.0,)],
        )

    def test_csv_columns_may_be_a_subset(self):
        csv_path = self.write_csv(
            "no_day_type.csv",
            [(2010, 1, 1, 1, "A", 150.0)],
            columns=["year", "month", "day_of_month", "hour_of_day", "unit", "value"],
        )
        conn = self.connect()
        shadow_table_with_csv(
            conn=conn, table="raw_data_system_load", csv_path=csv_path
        )
        self.assertEqual(
            conn.execute(
                "SELECT day_type, value FROM raw_data_system_load;"
            ).fetchall(),
            [(None, 150.0)],
        )

    def test_duplicate_rows_raise(self):
        csv_path = self.write_csv(
            "duplicates.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0), (2010, 1, 1, 0, 1, "A", 151.0)],
        )
        conn = self.connect()
        with self.assertRaisesRegex(ValueError, "duplicates.csv"):
            shadow_table_with_csv(
                conn=conn, table="raw_data_system_load", csv_path=csv_path
            )

    def test_unknown_column_raises(self):
        csv_path = self.write_csv(
            "extra_column.csv",
            [(2010, 1, 1, 0, 1, "A", 150.0, 2030)],
            columns=[
                "year",
                "month",
                "day_of_month",
                "day_type",
                "hour_of_day",
                "unit",
                "value",
                "study_year",
            ],
        )
        conn = self.connect()
        with self.assertRaisesRegex(ValueError, "study_year"):
            shadow_table_with_csv(
                conn=conn, table="raw_data_system_load", csv_path=csv_path
            )

    def test_unknown_table_raises(self):
        conn = self.connect()
        with self.assertRaisesRegex(ValueError, "does not exist"):
            shadow_table_with_csv(
                conn=conn,
                table="raw_data_nonexistent",
                csv_path=self.write_csv("any.csv", []),
            )


if __name__ == "__main__":
    unittest.main()
