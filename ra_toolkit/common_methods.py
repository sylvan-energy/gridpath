# Copyright 2016-2025 Blue Marble Analytics LLC.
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

""" """

import os.path
import re
import sqlite3

import pandas as pd


def shadow_table_with_csv(conn, table, csv_path):
    """
    :param conn: the database connection
    :param table: the name of an existing table in the main database
    :param csv_path: path to the CSV whose rows replace the table's rows
    :return:

    Load *csv_path* into a TEMP table with the same name and definition
    (including the primary key) as *table*. SQLite resolves unqualified table
    names to the temp schema first, so for the rest of this connection's life
    every query on *table* reads the CSV's rows instead of the persistent
    ones; nothing is written to the database file, and the temp table is
    dropped when the connection closes. This lets a step run against
    inputs that vary from run to run (e.g., one of several load forecasts)
    without storing each of them in the raw database.
    """
    ddl = conn.execute(
        "SELECT sql FROM main.sqlite_master WHERE type = 'table' AND name = ?;",
        (table,),
    ).fetchone()
    if ddl is None:
        raise ValueError(f"Table {table} does not exist in the database.")
    temp_ddl, n_subs = re.subn(
        r"^\s*CREATE\s+TABLE", "CREATE TEMP TABLE", ddl[0], count=1, flags=re.I
    )
    if n_subs != 1:
        raise ValueError(f"Could not parse the definition of table {table}.")

    table_columns = [
        row[1] for row in conn.execute(f"PRAGMA main.table_info({table});")
    ]
    df = pd.read_csv(csv_path, delimiter=",", low_memory=False)
    unknown_columns = [col for col in df.columns if col not in table_columns]
    if unknown_columns:
        raise ValueError(
            f"{csv_path} has columns that are not in table {table}: "
            f"{unknown_columns}."
        )

    conn.execute(f"DROP TABLE IF EXISTS temp.{table};")
    conn.execute(temp_ddl)
    rows = df.astype(object).where(df.notna(), None).itertuples(index=False)
    try:
        conn.executemany(
            f"INSERT INTO temp.{table} ({', '.join(df.columns)}) "
            f"VALUES ({', '.join('?' for _ in df.columns)});",
            rows,
        )
    except sqlite3.IntegrityError as e:
        raise ValueError(
            f"{csv_path} violates a constraint of table {table} "
            f"(e.g., duplicate rows): {e}"
        ) from e


def create_csv_generic(
    filename,
    df,
    overwrite,
):
    """ """
    if not os.path.exists(filename) or overwrite:
        df.to_csv(
            filename,
            mode="w",
            index=False,
        )
    else:
        raise ValueError(
            f"The file {filename} already exists and overwrite has not been "
            "indicated."
        )
