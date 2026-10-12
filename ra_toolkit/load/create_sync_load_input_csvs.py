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

"""
Sync Loads
**********

Create GridPath sync load profile inputs.

=====
Usage
=====

>>> gridpath_run_ra_toolkit --single_step create_sync_load_input_csvs --settings_csv PATH/TO/SETTINGS/CSV

===================
Input prerequisites
===================

This module assumes the following raw input database tables have been populated:
    * raw_data_system_load (unless ``load_profile_input_csv`` is given)
    * user_defined_load_zone_units (unless ``units_input_csv`` is given)

``load_profile_input_csv`` and ``units_input_csv`` (same columns as those
tables) take the place of the tables' contents for this run only; nothing is
written to the database. Use them to run the step once per load forecast
(e.g., for several study years) against one raw database.

Every unit in the zone/unit mapping must have load data for the same hours in
each year; the step raises an error listing the gaps otherwise.

The load_zone values in user_defined_load_zone_units must use the same zone
vocabulary as the rest of the scenario's inputs — i.e., match the
load_zone_level (BA, EIA930 region, or interconnect) used for the eia930_load_zone and
project-level steps.

=========
Settings
=========
    * database
    * load_profile_input_csv
    * units_input_csv
    * output_directory
    * load_scenario_id
    * load_scenario_name
    * stage_id
    * study_year
    * overwrite

Timepoint IDs are the hour of the historical year (1 through 8760, or 8784 in
a leap year) offset by ``study_year * 10000``, so they start at 1 by default
or at ``YYYY0001`` when a study year is provided -- the same convention the
Monte Carlo steps use. Each historical year becomes a weather iteration.

"""

import sys
from argparse import ArgumentParser
from gridpath.common_functions import get_version_parser
import os.path
import pandas as pd

from ra_toolkit.common_methods import shadow_table_with_csv
from ra_toolkit.load.common_methods import (
    create_load_scenario_csv,
    create_load_components_scenario_csv,
)
from db.common_functions import connect_to_database

LOAD_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_SCENARIO_NAME_DEFAULT = "ra_toolkit"
LOAD_COMPONENTS_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_COMPONENTS_SCENARIO_NAME_DEFAULT = "ra_toolkit"
LOAD_LEVELS_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_LEVELS_SCENARIO_NAME_DEFAULT = "ra_toolkit"
STAGE_ID_DEFAULT = 1
LOAD_COMPONENT_NAME_DEFAULT = "all"


def parse_arguments(args):
    """
    :param args: the script arguments specified by the user
    :return: the parsed known argument values (<class 'argparse.Namespace'>
    Python object)

    Parse the known arguments.
    """
    parser = ArgumentParser(add_help=True, parents=[get_version_parser()])

    parser.add_argument("-db", "--database")
    parser.add_argument(
        "-l_csv",
        "--load_profile_input_csv",
        default=None,
        help="""Path to a CSV with the raw_data_system_load columns to use
        instead of that table's contents for this run only (e.g., one of
        several load forecasts). Nothing is written to the database. If not
        specified, the raw_data_system_load table is used.""",
    )
    parser.add_argument(
        "-u_csv",
        "--units_input_csv",
        default=None,
        help="""Path to a CSV with the user_defined_load_zone_units columns
        to use instead of that table's contents for this run only. Nothing is
        written to the database. If not specified, the
        user_defined_load_zone_units table is used.""",
    )

    parser.add_argument(
        "-out_dir",
        "--output_directory",
        help="""This will be the location of the load_scenario_id file. The 
        load components and load levels files are assumed to be in the 
        'load_components' and 'load_levels' subdirectories respectively.""",
    )
    parser.add_argument(
        "-id",
        "--load_scenario_id",
        default=LOAD_SCENARIO_ID_DEFAULT,
        help=f"Defaults to {LOAD_SCENARIO_ID_DEFAULT}.",
    )
    parser.add_argument(
        "-name",
        "--load_scenario_name",
        default=LOAD_SCENARIO_NAME_DEFAULT,
        help=f"Defaults to '{LOAD_SCENARIO_NAME_DEFAULT}'.",
    )
    parser.add_argument(
        "-lc_id",
        "--load_components_scenario_id",
        default=LOAD_COMPONENTS_SCENARIO_ID_DEFAULT,
        help=f"Defaults to {LOAD_COMPONENTS_SCENARIO_ID_DEFAULT}.",
    )
    parser.add_argument(
        "-lc_name",
        "--load_components_scenario_name",
        default=LOAD_COMPONENTS_SCENARIO_NAME_DEFAULT,
        help=f"Defaults to '{LOAD_COMPONENTS_SCENARIO_NAME_DEFAULT}'.",
    )
    parser.add_argument(
        "-ll_id",
        "--load_levels_scenario_id",
        default=LOAD_LEVELS_SCENARIO_ID_DEFAULT,
        help=f"Defaults to {LOAD_LEVELS_SCENARIO_ID_DEFAULT}.",
    )
    parser.add_argument(
        "-ll_name",
        "--load_levels_scenario_name",
        default=LOAD_LEVELS_SCENARIO_NAME_DEFAULT,
        help=f"Defaults to '{LOAD_LEVELS_SCENARIO_NAME_DEFAULT}'.",
    )

    parser.add_argument(
        "-stage",
        "--stage_id",
        default=STAGE_ID_DEFAULT,
        help=f"Defaults to '{STAGE_ID_DEFAULT}",
    )

    parser.add_argument(
        "-s_y",
        "--study_year",
        default=0,
        help=f"Defaults to 0. Timepoint IDs will start at 1. Set to YYYY to "
        f"have timepoint IDs start at YYYY0001.",
    )

    parser.add_argument(
        "-comp",
        "--load_component",
        default=LOAD_COMPONENT_NAME_DEFAULT,
        help=f"Defaults to '{LOAD_COMPONENT_NAME_DEFAULT}",
    )

    parser.add_argument(
        "-l_o",
        "--load_scenario_overwrite",
        default=False,
        action="store_true",
        help="Overwrite existing CSV files.",
    )
    parser.add_argument(
        "-lc_o",
        "--load_components_overwrite",
        default=False,
        action="store_true",
        help="Overwrite existing CSV files.",
    )
    parser.add_argument(
        "-ll_o",
        "--load_levels_overwrite",
        default=False,
        action="store_true",
        help="Overwrite existing CSV files.",
    )

    parser.add_argument(
        "-skip_l",
        "--skip_load_scenario",
        default=False,
        action="store_true",
        help="Don't create load_scenario file.",
    )
    parser.add_argument(
        "-skip_lc",
        "--skip_load_components",
        default=False,
        action="store_true",
        help="Don't create load components file.",
    )
    parser.add_argument(
        "-skip_ll",
        "--skip_load_levels",
        default=False,
        action="store_true",
        help="Don't create load levels file.",
    )

    parser.add_argument("-q", "--quiet", default=False, action="store_true")

    parsed_arguments = parser.parse_known_args(args=args)[0]

    return parsed_arguments


def check_unit_coverage(conn):
    """
    Make sure every unit in user_defined_load_zone_units has load data for
    every hour that any of those units has data for in each year. Each year
    becomes a weather iteration, so a unit missing hours would otherwise
    silently understate its zone's load in those hours (the per-zone sum
    skips it).
    """
    gaps = conn.execute("""
        WITH mapped AS (
            SELECT DISTINCT unit FROM user_defined_load_zone_units
        ),
        year_hours AS (
            SELECT year, COUNT(DISTINCT month || '-' || day_of_month || '-'
            || hour_of_day) AS n_hours
            FROM raw_data_system_load
            WHERE unit IN (SELECT unit FROM mapped)
            GROUP BY year
        )
        SELECT y.year, m.unit, COUNT(l.hour_of_day) AS n_unit_hours, y.n_hours
        FROM year_hours AS y
        CROSS JOIN mapped AS m
        LEFT OUTER JOIN raw_data_system_load AS l
        ON l.year = y.year
        AND l.unit = m.unit
        GROUP BY y.year, m.unit
        HAVING COUNT(l.hour_of_day) != y.n_hours
        ORDER BY y.year, m.unit;
        """).fetchall()
    if gaps:
        examples = "; ".join(
            f"{year} unit {unit} ({n_unit_hours} of {n_hours} hours)"
            for (year, unit, n_unit_hours, n_hours) in gaps[:10]
        )
        raise ValueError(
            f"The load data has gaps for {len(gaps)} (year, unit) pairs, "
            f"e.g.: {examples}. Every unit in user_defined_load_zone_units "
            f"needs data for the same hours in each year."
        )


def create_load_levels_csv(
    conn,
    output_directory,
    load_levels_scenario_id,
    load_levels_scenario_name,
    stage_id,
    study_year,
    load_component_name,
    overwrite,
):
    """
    Timepoint IDs are the hour of the (historical) year, 1 through 8760/8784,
    offset by study_year * 10000 (so they start at 1 when study_year is 0, or
    at YYYY0001 for study year YYYY). The query will aggregate loads based on
    the aggregations and weights defined in the user_defined_load_zone_units
    table.
    """
    check_unit_coverage(conn=conn)

    query = f"""
        SELECT load_zone, year AS weather_iteration, {stage_id} as stage_id, 
        {study_year}*10000+hour_of_year AS timepoint, 
        '{load_component_name}' AS load_component, sum(weighted_load_mw) as 
        load_mw
        FROM (
        SELECT year, month, day_of_month, hour_of_day, unit, load_zone, 
        unit_weight, value, unit_weight * value as weighted_load_mw,
            (CAST(
                strftime('%j',
                    year || '-' || 
                    CASE
                    WHEN month > 9 THEN month
                    ELSE '0' || month END
                    || '-' || 
                    CASE
                    WHEN day_of_month > 9 THEN day_of_month
                    ELSE '0' || day_of_month END
                    ) AS DECIMAL
                ) - 1) * 24 + hour_of_day AS hour_of_year
        FROM raw_data_system_load
        JOIN user_defined_load_zone_units
        USING (unit)
        )
    GROUP BY load_zone, year, hour_of_year
    """

    # Put into a dataframe and add to file
    df = pd.read_sql(query, con=conn)

    filename = os.path.join(
        output_directory,
        "load_levels",
        f"{load_levels_scenario_id}_{load_levels_scenario_name}.csv",
    )
    if overwrite:
        mode = "w"
        write_header = True
    else:
        mode = "a"
        write_header = not os.path.exists(filename)

    df.to_csv(
        filename,
        mode=mode,
        header=write_header,
        index=False,
    )


def main(args=None):
    if args is None:
        args = sys.argv[1:]

    parsed_args = parse_arguments(args=args)

    if not parsed_args.quiet:
        print("Creating sync load profile CSVs...")

    os.makedirs(parsed_args.output_directory, exist_ok=True)
    os.makedirs(
        os.path.join(parsed_args.output_directory, "load_components"), exist_ok=True
    )
    os.makedirs(
        os.path.join(parsed_args.output_directory, "load_levels"), exist_ok=True
    )

    conn = connect_to_database(db_path=parsed_args.database)

    try:
        # Run-specific inputs shadow the raw tables for this connection only
        if parsed_args.load_profile_input_csv is not None:
            shadow_table_with_csv(
                conn=conn,
                table="raw_data_system_load",
                csv_path=parsed_args.load_profile_input_csv,
            )
        if parsed_args.units_input_csv is not None:
            shadow_table_with_csv(
                conn=conn,
                table="user_defined_load_zone_units",
                csv_path=parsed_args.units_input_csv,
            )

        if not parsed_args.skip_load_scenario:
            create_load_scenario_csv(
                output_directory=parsed_args.output_directory,
                load_scenario_id=parsed_args.load_scenario_id,
                load_scenario_name=parsed_args.load_scenario_name,
                load_components_scenario_id=parsed_args.load_components_scenario_id,
                load_levels_scenario_id=parsed_args.load_levels_scenario_id,
                overwrite_load_scenario_csv=parsed_args.load_scenario_overwrite,
            )

        if not parsed_args.skip_load_components:
            create_load_components_scenario_csv(
                conn=conn,
                output_directory=parsed_args.output_directory,
                load_component_name=parsed_args.load_component,
                load_components_scenario_id=parsed_args.load_components_scenario_id,
                load_components_scenario_name=parsed_args.load_components_scenario_name,
                overwrite_load_components_csv=parsed_args.load_components_overwrite,
            )

        if not parsed_args.skip_load_levels:
            create_load_levels_csv(
                conn=conn,
                output_directory=parsed_args.output_directory,
                load_levels_scenario_id=parsed_args.load_levels_scenario_id,
                load_levels_scenario_name=parsed_args.load_levels_scenario_name,
                stage_id=parsed_args.stage_id,
                study_year=int(parsed_args.study_year),
                load_component_name=parsed_args.load_component,
                overwrite=parsed_args.load_levels_overwrite,
            )

        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
