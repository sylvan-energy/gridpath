# Copyright 2016-2024 Blue Marble Analytics LLC.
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
Variable Gen Profiles (Sync)
****************************

Create GridPath sync variable generation profile inputs.

=====
Usage
=====

>>> gridpath_run_ra_toolkit --single_step create_sync_var_gen_input_csvs --settings_csv PATH/TO/SETTINGS/CSV

===================
Input prerequisites
===================

This module assumes the following raw input database tables have been populated:
    * raw_data_var_profiles (unless ``variable_generator_profile_input_csv`` is given)
    * raw_data_var_project_units (unless ``units_input_csv`` is given)

``variable_generator_profile_input_csv`` and ``units_input_csv`` (same columns
as those tables) take the place of the tables' contents for this run only;
nothing is written to the database. Use them to run the step once per input
case against one raw database.

Every unit must have profile data for the same hours in each year as the other
units of its timeseries; the step raises an error listing the gaps otherwise.

=========
Settings
=========
    * database
    * variable_generator_profile_input_csv
    * units_input_csv
    * output_directory
    * variable_generator_profile_scenario_id
    * variable_generator_profile_scenario_name
    * stage_id
    * study_year
    * overwrite
    * n_parallel_projects

Timepoint IDs are the hour of the historical year (1 through 8760, or 8784 in
a leap year) offset by ``study_year * 10000``, so they start at 1 by default
or at ``YYYY0001`` when a study year is provided -- the same convention the
Monte Carlo steps use. Each historical year becomes a weather iteration.

A project's profile is the unit-weighted sum of its units' profiles, so every
unit in ``raw_data_var_project_units`` must have data in
``raw_data_var_profiles``; the step raises an error listing any unit without
data before writing any CSVs.

"""

from argparse import ArgumentParser
from gridpath.common_functions import get_version_parser
import os.path
import sys

from ra_toolkit.common_methods import run_input_tables
from ra_toolkit.project.stochastic.sync_gen_common import (
    get_sync_project_pool_and_make_profile_csvs,
)

VAR_ID_DEFAULT = 1
VAR_NAME_DEFAULT = "ra_toolkit"
STAGE_ID_DEFAULT = 1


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
        "-v_csv",
        "--variable_generator_profile_input_csv",
        default=None,
        help="""Path to a CSV with the raw_data_var_profiles columns to use
        instead of that table's contents for this run only (e.g., profiles for a different weather or build-out case). Nothing is
        written to the database. If not specified, the raw_data_var_profiles table is
        used.""",
    )
    parser.add_argument(
        "-u_csv",
        "--units_input_csv",
        default=None,
        help="""Path to a CSV with the raw_data_var_project_units columns to use
        instead of that table's contents for this run only. Nothing is
        written to the database. If not specified, the raw_data_var_project_units table is
        used.""",
    )
    parser.add_argument("-out_dir", "--output_directory")
    parser.add_argument(
        "-id",
        "--variable_generator_profile_scenario_id",
        default=VAR_ID_DEFAULT,
        help=f"Defaults to {VAR_ID_DEFAULT}.",
    )
    parser.add_argument(
        "-name",
        "--variable_generator_profile_scenario_name",
        default=VAR_NAME_DEFAULT,
        help=f"Defaults to '{VAR_NAME_DEFAULT}'.",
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
        "-o",
        "--overwrite",
        default=False,
        action="store_true",
        help="Overwrite existing CSV files.",
    )

    parser.add_argument(
        "-parallel",
        "--n_parallel_projects",
        default=1,
        help="The number of projects to simulate in parallel. Defaults to 1.",
    )

    parser.add_argument("-q", "--quiet", default=False, action="store_true")

    parsed_arguments = parser.parse_known_args(args=args)[0]

    return parsed_arguments


def main(args=None):
    if args is None:
        args = sys.argv[1:]

    parsed_args = parse_arguments(args=args)

    if not parsed_args.quiet:
        print("Creating sync variable gen CSVs...")

    os.makedirs(parsed_args.output_directory, exist_ok=True)

    # Run-specific input CSVs take the place of the raw tables' contents
    with run_input_tables(
        db_path=parsed_args.database,
        csv_by_table={
            "raw_data_var_profiles": parsed_args.variable_generator_profile_input_csv,
            "raw_data_var_project_units": parsed_args.units_input_csv,
        },
    ) as run_inputs:
        get_sync_project_pool_and_make_profile_csvs(
            db_path=parsed_args.database,
            param_name="cap_factor",
            raw_data_table_name="raw_data_var_profiles",
            raw_data_units_table_name="raw_data_var_project_units",
            profile_scenario_id=parsed_args.variable_generator_profile_scenario_id,
            profile_scenario_name=parsed_args.variable_generator_profile_scenario_name,
            stage_id=parsed_args.stage_id,
            study_year=int(parsed_args.study_year),
            output_directory=parsed_args.output_directory,
            overwrite=parsed_args.overwrite,
            varies_by_weather=1,
            varies_by_hydro=0,
            include_hydro_iteration_column=True,
            n_parallel_projects=parsed_args.n_parallel_projects,
            print_default_values=True,
            default_value=None,
            run_inputs=run_inputs,
        )


if __name__ == "__main__":
    main()
