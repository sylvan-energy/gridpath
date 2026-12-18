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
Write what *gridpath_pass_results* creates in the database to the study's
input CSVs as well, so that the CSVs and the database stay in sync: a
database rebuilt from the CSVs (*gridpath_load_csvs*,
*gridpath_load_scenarios*) has the same subscenarios, under the same IDs,
and the same scenario.

Two kinds of files are written:

* a new subscenario's inputs: <subscenario ID>_<subscenario name>.csv in the
  directory that the CSV directory's csv_structure.csv gives for the
  subscenario, with the columns of its inputs table (plus a .txt file of the
  same name with the subscenario's description);
* a new scenario: a column in the scenarios CSV.

Only subscenarios that csv_structure.csv loads from one CSV file per
subscenario ID (subscenario_type "simple", not project-level) can be
written; that covers the subscenarios the data links create.
"""

import csv
import os

CSV_STRUCTURE_FILENAME = "csv_structure.csv"
SCENARIOS_CSV_FILENAME = "scenarios.csv"
SCENARIOS_CSV_LABEL_COLUMN = "optional_feature_or_subscenarios"


def read_csv_structure(csv_location):
    """
    :param csv_location: str; the CSV directory (the one with
        csv_structure.csv)
    :return: list of dictionaries, the rows of csv_structure.csv
    """
    csv_structure_path = os.path.join(csv_location, CSV_STRUCTURE_FILENAME)
    if not os.path.isfile(csv_structure_path):
        raise ValueError(
            "No {} found in the CSV directory '{}'. Is this the directory "
            "the database is loaded from?".format(CSV_STRUCTURE_FILENAME, csv_location)
        )
    with open(csv_structure_path, "r", newline="") as f:
        return list(csv.DictReader(f))


def get_subscenario_csv_structure(csv_structure, subscenario_column):
    """
    :param csv_structure: list of dictionaries, the rows of csv_structure.csv
    :param subscenario_column: str; the subscenario ID column (e.g.
        project_specified_capacity_scenario_id)
    :return: the csv_structure.csv row for the subscenario

    Raise an error if the subscenario is not one this module can write.
    """
    rows = [row for row in csv_structure if row["subscenario"] == subscenario_column]
    if (
        len(rows) != 1
        or rows[0]["subscenario_type"] != "simple"
        or rows[0]["sub_input_flag"] not in ("", "0")
        or rows[0]["filename"] != ""
    ):
        raise ValueError(
            "Cannot write input CSVs for {}: {} must load it from one CSV "
            "file per subscenario ID (a single row with subscenario_type "
            "'simple' that is not project-level); found {} row(s){}.".format(
                subscenario_column,
                CSV_STRUCTURE_FILENAME,
                len(rows),
                (
                    " of type(s) {}".format(
                        ", ".join(sorted(set(r["subscenario_type"] for r in rows)))
                    )
                    if rows
                    else ""
                ),
            )
        )

    return rows[0]


def get_csv_safe_name(name):
    """
    :return: the name with the characters replaced that the CSV loader
        gives a meaning to in a file name ("-" starts a default subscenario
        ID) or that cannot be in a file name
    """
    return "".join(
        "_" if character in '-/\\:*?"<>|' else character for character in name
    )


def write_subscenario_csv(
    conn, csv_location, csv_structure, column, subscenario_id, written=None
):
    """
    :param conn: the database connection object
    :param csv_location: str; the CSV directory
    :param csv_structure: list of dictionaries, the rows of csv_structure.csv
    :param column: str; the subscenario ID column
    :param subscenario_id: int; the (new) subscenario to write
    :param written: optional list to which the path of each file is added
        as soon as it is created, so that the caller can remove the files if
        a later step fails
    :return: list of the paths of the files written, the CSV file first

    Write the subscenario's input rows to its CSV file and its description
    to the .txt file next to it. Nothing is overwritten: a file for this
    subscenario ID that is already there means the CSVs and the database
    are out of sync, which is an error.

    The file name carries the subscenario's name, so the name is first made
    file-name safe in the database too (see get_csv_safe_name).
    """
    structure = get_subscenario_csv_structure(
        csv_structure=csv_structure, subscenario_column=column
    )
    subscenario_table = "subscenarios_{}".format(structure["table"])
    inputs_table = "inputs_{}".format(structure["table"])
    directory = os.path.join(csv_location, *structure["path"].split("/"))

    c = conn.cursor()
    name, description = c.execute(
        "SELECT name, description FROM {} WHERE {} = ?;".format(
            subscenario_table, column
        ),
        (subscenario_id,),
    ).fetchone()
    safe_name = get_csv_safe_name(name=name)
    if safe_name != name:
        c.execute(
            "UPDATE {} SET name = ? WHERE {} = ?;".format(subscenario_table, column),
            (safe_name, subscenario_id),
        )

    os.makedirs(directory, exist_ok=True)
    existing = [
        filename
        for filename in os.listdir(directory)
        if filename.split("_", 1)[0] == str(subscenario_id)
    ]
    if existing:
        raise ValueError(
            "The CSV directory already has a file for {} {} ({}), which is "
            "the ID of the subscenario just created in the database. The "
            "CSVs and the database are out of sync: load the CSV into the "
            "database (or remove it) and try again.".format(
                column, subscenario_id, os.path.join(directory, existing[0])
            )
        )

    input_columns = [
        row[1]
        for row in c.execute("PRAGMA table_info({});".format(inputs_table))
        if row[1] != column
    ]
    rows = c.execute(
        "SELECT {} FROM {} WHERE {} = ? ORDER BY rowid;".format(
            ", ".join(input_columns), inputs_table, column
        ),
        (subscenario_id,),
    ).fetchall()

    basename = "{}_{}".format(subscenario_id, safe_name)
    csv_path = os.path.join(directory, basename + ".csv")
    paths = [csv_path]
    if written is not None:
        written.append(csv_path)
    with open(csv_path, "w", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(input_columns)
        writer.writerows(
            ["" if value is None else value for value in row] for row in rows
        )
    if description:
        description_path = os.path.join(directory, basename + ".txt")
        paths.append(description_path)
        if written is not None:
            written.append(description_path)
        with open(description_path, "w") as f:
            f.write(description)

    return paths


def check_scenarios_csv(scenarios_csv, scenario_name, overwrite):
    """
    Raise an error if the scenario cannot be added to the scenarios CSV:
    the file is missing or is not a scenarios CSV, or it already has the
    scenario and overwrite is False.
    """
    rows = read_scenarios_csv(scenarios_csv=scenarios_csv)
    if scenario_name in rows[0][1:] and not overwrite:
        raise ValueError(
            "The scenarios CSV '{}' already has a scenario named '{}'. Use "
            "--overwrite to replace it.".format(scenarios_csv, scenario_name)
        )


def read_scenarios_csv(scenarios_csv):
    """
    :return: list of lists of str, the rows of the scenarios CSV
    """
    if not os.path.isfile(scenarios_csv):
        raise ValueError(
            "Scenarios CSV '{}' not found. Specify it with "
            "--scenarios_csv.".format(scenarios_csv)
        )
    with open(scenarios_csv, "r", newline="") as f:
        rows = list(csv.reader(f))
    if not rows or not rows[0] or rows[0][0] != SCENARIOS_CSV_LABEL_COLUMN:
        raise ValueError(
            "'{}' is not a scenarios CSV: its first column must be '{}'.".format(
                scenarios_csv, SCENARIOS_CSV_LABEL_COLUMN
            )
        )

    return rows


def add_scenario_to_scenarios_csv(conn, scenarios_csv, scenario_name):
    """
    :param conn: the database connection object
    :param scenarios_csv: str; the path of the scenarios CSV
    :param scenario_name: str; a scenario in the database

    Add the scenario to the scenarios CSV as a new last column (replacing
    its column if the file already has the scenario), with the scenario's
    value in the database for every feature and subscenario row of the
    file. The other columns, and the file's line endings, are left as they
    are.
    """
    rows = read_scenarios_csv(scenarios_csv=scenarios_csv)
    with open(scenarios_csv, "r", newline="") as f:
        line_terminator = "\r\n" if "\r\n" in f.read() else "\n"

    c = conn.cursor()
    scenario_row = c.execute(
        "SELECT * FROM scenarios WHERE scenario_name = ?;", (scenario_name,)
    ).fetchone()
    scenario = dict(zip([d[0] for d in c.description], scenario_row))
    unknown = [row[0] for row in rows[1:] if row and row[0] not in scenario]
    if unknown:
        raise ValueError(
            "The scenarios CSV '{}' has rows that are not columns of the "
            "scenarios table: {}.".format(scenarios_csv, unknown)
        )

    header = rows[0]
    n_columns = len(header)
    if scenario_name in header[1:]:
        column_index = header.index(scenario_name, 1)
    else:
        column_index = n_columns
        n_columns += 1
    for row in rows:
        if not row:
            continue
        row.extend([""] * (n_columns - len(row)))
        if row is header:
            row[column_index] = scenario_name
        else:
            value = scenario[row[0]]
            row[column_index] = "" if value is None else str(value)

    with open(scenarios_csv, "w", newline="") as f:
        csv.writer(f, lineterminator=line_terminator).writerows(rows)
