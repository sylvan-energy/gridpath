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

from collections import namedtuple
from contextlib import contextmanager
import os.path
import shutil
import sqlite3
import tempfile

import pandas as pd

RUN_INPUTS_SCHEMA = "run_inputs"

# Location and table names of a run's input CSVs, loaded into a scratch
# database; picklable, so it can be handed to spawned worker processes
RunInputs = namedtuple("RunInputs", ["db_path", "tables"])


@contextmanager
def run_input_tables(db_path, csv_by_table):
    """
    :param db_path: path to the raw database
    :param csv_by_table: dictionary of {table: CSV path or None}
    :return: a RunInputs to pass to attach_run_inputs, or None if no CSV was
        given

    Load each given CSV into a table of a scratch database with the same
    name and definition (including the primary key) as the table in the raw
    database. Every connection the step opens then calls attach_run_inputs
    so that its queries on those tables read the CSVs' rows instead of the
    raw database's. Nothing is written to the raw database, and the scratch
    database is deleted on exit. This lets a step run against inputs that
    vary from run to run (e.g., one of several load forecasts) without
    storing each of them in the raw database.
    """
    csv_by_table = {
        table: csv_path
        for table, csv_path in csv_by_table.items()
        if csv_path is not None
    }
    if not csv_by_table:
        yield None
        return

    scratch_dir = tempfile.mkdtemp(prefix="gridpath_run_inputs_")
    try:
        run_inputs = RunInputs(
            db_path=os.path.join(scratch_dir, "run_inputs.db"),
            tables=tuple(csv_by_table),
        )
        raw_conn = sqlite3.connect(db_path)
        scratch_conn = sqlite3.connect(run_inputs.db_path)
        try:
            for table, csv_path in csv_by_table.items():
                load_csv_into_table_copy(
                    raw_conn=raw_conn,
                    scratch_conn=scratch_conn,
                    table=table,
                    csv_path=csv_path,
                )
            scratch_conn.commit()
        finally:
            scratch_conn.close()
            raw_conn.close()

        yield run_inputs
    finally:
        shutil.rmtree(scratch_dir, ignore_errors=True)


def load_csv_into_table_copy(raw_conn, scratch_conn, table, csv_path):
    """
    Create *table* in the scratch database with the raw database's
    definition and insert the CSV's rows, whose columns must be a subset of
    the table's.
    """
    ddl = raw_conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?;",
        (table,),
    ).fetchone()
    if ddl is None:
        raise ValueError(f"Table {table} does not exist in the database.")
    table_columns = [row[1] for row in raw_conn.execute(f"PRAGMA table_info({table});")]

    df = pd.read_csv(csv_path, delimiter=",", low_memory=False)
    unknown_columns = [col for col in df.columns if col not in table_columns]
    if unknown_columns:
        raise ValueError(
            f"{csv_path} has columns that are not in table {table}: "
            f"{unknown_columns}."
        )

    scratch_conn.execute(ddl[0])
    rows = df.astype(object).where(df.notna(), None).itertuples(index=False)
    try:
        scratch_conn.executemany(
            f"INSERT INTO {table} ({', '.join(df.columns)}) "
            f"VALUES ({', '.join('?' for _ in df.columns)});",
            rows,
        )
    except sqlite3.IntegrityError as e:
        raise ValueError(
            f"{csv_path} violates a constraint of table {table} "
            f"(e.g., duplicate rows): {e}"
        ) from e


def attach_run_inputs(conn, run_inputs):
    """
    :param conn: a connection to the raw database
    :param run_inputs: the RunInputs from run_input_tables, or None
    :return:

    Make this connection's queries on the run-input tables read the run's
    CSV rows: attach the scratch database and create a TEMP view with each
    table's name. SQLite resolves unqualified names to the temp schema
    first, so the views take the place of the raw tables for this
    connection only (and are read-only). Does nothing if *run_inputs* is
    None.
    """
    if run_inputs is None:
        return
    conn.execute(f"ATTACH DATABASE ? AS {RUN_INPUTS_SCHEMA};", (run_inputs.db_path,))
    for table in run_inputs.tables:
        conn.execute(
            f"CREATE TEMP VIEW {table} AS "
            f"SELECT * FROM {RUN_INPUTS_SCHEMA}.{table};"
        )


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
