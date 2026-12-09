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

"""
Helpers for the RA Toolkit step tests to store fixture data in a raw
database. The steps' input CSV settings apply to one run only, so data that
several steps or tests share is loaded into the raw tables, as the
load_raw_data step does. Paths are relative to the db directory, which the
step tests change into.
"""

import sqlite3

from db.common_functions import read_and_import_csv

WEATHER_BINS_CSV = (
    "./csvs_test_examples/raw_data_ra_toolkit/monte_carlo_weather"
    "/user_defined_monte_carlo_weather_bins.csv"
)


def load_raw_tables(db_path, csv_by_table):
    """
    :param db_path: path to the raw database
    :param csv_by_table: dictionary of {table: CSV path}

    Append each CSV's rows to its raw table.
    """
    conn = sqlite3.connect(db_path)
    try:
        for table, csv_path in csv_by_table.items():
            read_and_import_csv(conn=conn, f_path=csv_path, table=table)
        conn.commit()
    finally:
        conn.close()


def count_rows(db_path, table):
    """
    :param db_path: path to the raw database
    :param table: table name
    :return: the number of rows stored in the table
    """
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()[0]
    finally:
        conn.close()
