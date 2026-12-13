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
Monte Carlo Loads
*****************

Create GridPath Monte Carlo load profile inputs. Before running this module,
you will need to create weather draws with the ``create_monte_carlo_draws``
module (see :ref:`monte-carlo-draws-section-ref`).

===================
What this step does
===================

This module reads the synthetic per-iteration load implied by the weather
draws produced upstream and writes it out as the GridPath load input CSVs that
the model actually consumes. The synthetic per-iteration load is constructed
by joining the drawn synthetic weather days (``aux_weather_iterations``,
indexed by ``weather_bins_id`` and ``weather_draws_id``) back to the historical
hourly load in ``raw_data_system_load``. The resulting CSVs are tagged with
the given load / load-components / load-levels scenario ids and names and are
written to ``--output_directory``.

---------------------------------------
Load forecasts and multiple study years
---------------------------------------

The load data and the load zone/unit mapping can instead be passed as CSVs
for a single run with ``--load_profile_input_csv`` and ``--units_input_csv``
(same columns as ``raw_data_system_load`` and ``user_defined_load_zone_units``).
They are loaded into a scratch database that takes the place of those tables
for the run only; nothing is written to the raw database. The variable
generation profile and weather derate steps take their inputs the same way. This is how to use several
load forecasts -- for different study years, or several for the same study
year -- with one raw database: run this step once per forecast, each time
with its own CSV and its own load scenario ids. The weather draws only fix
which historical calendar days are used, so the same ``weather_draws_id`` can
serve every forecast for a study year, and a different ``weather_draws_id``
(created with the matching ``--study_year``) serves each study year.

A forecast must cover every historical day the draws can pick. If the load
data is not in the database at all, list the forecast's weather years for the
``load`` timeseries in ``user_defined_data_availability`` so that
``create_monte_carlo_weather_draw_profiles`` draws from those years only.

===========
Methodology
===========

The module produces up to three CSVs, each of which can be suppressed with a
corresponding ``--skip_*`` flag:

    * **Load scenario CSV** (``create_load_scenario_csv``): written to
      ``--output_directory`` as ``<load_scenario_id>_<load_scenario_name>.csv``.
      It is a one-row mapping that ties the ``load_scenario_id`` to its
      ``load_components_scenario_id`` and ``load_levels_scenario_id``.
    * **Load components CSV** (``create_load_components_scenario_csv``): written
      to the ``load_components`` subdirectory as
      ``<load_components_scenario_id>_<load_components_scenario_name>.csv``. It
      lists one ``load_component`` (named via ``--load_component``, default
      ``all``) per ``load_zone`` found in ``user_defined_load_zone_units``.
    * **Load levels CSV** (``create_load_levels_csv``): written to the
      ``load_levels`` subdirectory as
      ``<load_levels_scenario_id>_<load_levels_scenario_name>.csv``. This file
      holds the actual hourly ``load_mw`` per ``load_zone``, ``weather_iteration``,
      ``stage_id``, and ``timepoint``.

The load levels are built one synthetic weather iteration at a time. For every
drawn day in ``aux_weather_iterations`` (matched on ``weather_bins_id`` and
``weather_draws_id``), the module identifies the corresponding historical
calendar day and, for each ``load_zone``, sums the hourly load from
``raw_data_system_load`` across that zone's constituent ``unit`` rows, each
scaled by its ``unit_weight`` from ``user_defined_load_zone_units``. Timepoint
IDs are derived from the draw number and ``hour_of_day`` and are offset by
``--study_year`` (so they start at 1 by default, or at ``YYYY0001`` when a
study year is provided). Rows for successive draws are appended to the single
load-levels CSV for the scenario.

These CSVs are the files the GridPath model consumes for load; they are not
loaded back into the database by this step.

------------------
Overwrite behavior
------------------

By default each output file is created only if it does not already exist. The
three ``*_overwrite`` flags allow the corresponding scenario CSVs to be
regenerated in place when they already exist:

    * ``--load_scenario_overwrite`` for the load scenario CSV,
    * ``--load_components_overwrite`` for the load components CSV, and
    * ``--load_levels_overwrite`` for the load levels CSV.

For the load levels CSV, overwrite resets the file (writes a fresh header) only
on the first draw of the run and then appends the remaining draws, so the file
is rebuilt for the full ensemble rather than truncated mid-write.

=====
Usage
=====

>>> gridpath_run_ra_toolkit --single_step create_monte_carlo_load_input_csvs --settings_csv PATH/TO/SETTINGS/CSV

===================
Input prerequisites
===================

This module assumes the following raw input database tables have been populated:
    * aux_weather_iterations (see the ``create_monte_carlo_draws`` step for how to create synthetic weather years and populate this table)
    * raw_data_system_load (unless ``load_profile_input_csv`` is given)
    * user_defined_load_zone_units (unless ``units_input_csv`` is given)

Before writing anything, the step checks that every synthetic day has a
source day and that the load data has hours 1 through 24 of every drawn
source day for every unit in the zone/unit mapping, and raises an error
listing the gaps otherwise (a gap would silently understate a zone's load or
drop timepoints).

You must run **create_monte_carlo_draws** before running this module to
populate the database with the raw data and the synthetic weather draws.


=========
Settings
=========
    * database
    * load_profile_input_csv
    * units_input_csv
    * weather_bins_id
    * weather_draws_id
    * output_directory
    * load_scenario_id
    * load_scenario_name
    * load_components_scenario_id
    * load_components_scenario_name
    * load_levels_scenario_id
    * load_levels_scenario_name
    * stage_id
    * study_year
    * load_component
    * load_scenario_overwrite
    * load_components_overwrite
    * load_levels_overwrite
    * skip_load_scenario
    * skip_load_components
    * skip_load_levels

"""

import sys
from argparse import ArgumentParser
from gridpath.common_functions import get_version_parser
import os.path
import pandas as pd

from ra_toolkit.common_methods import attach_run_inputs, run_input_tables
from ra_toolkit.load.common_methods import (
    create_load_scenario_csv,
    create_load_components_scenario_csv,
)
from db.common_functions import connect_to_database

BINS_ID_DEFAULT = 1
DRAWS_ID_DEFAULT = 1
LOAD_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_SCENARIO_NAME_DEFAULT = "ra_toolkit"
LOAD_COMPONENTS_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_COMPONENTS_SCENARIO_NAME_DEFAULT = "ra_toolkit"
LOAD_LEVELS_SCENARIO_ID_DEFAULT = 1  # it's 6 in the test examples
LOAD_LEVELS_SCENARIO_NAME_DEFAULT = "ra_toolkit"
STAGE_ID_DEFAULT = 1
LOAD_COMPONENT_NAME_DEFAULT = "all"


# TODO: parallelize
# TODO: make sure hybrids are properly incorporated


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
        "-bins_id",
        "--weather_bins_id",
        default=BINS_ID_DEFAULT,
        help=f"Defaults to {BINS_ID_DEFAULT}.",
    )
    parser.add_argument(
        "-draws_id",
        "--weather_draws_id",
        default=DRAWS_ID_DEFAULT,
        help=f"Defaults to {DRAWS_ID_DEFAULT}.",
    )

    parser.add_argument("-out_dir", "--output_directory")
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


def check_drawn_day_coverage(conn, weather_bins_id, weather_draws_id):
    """
    Make sure every synthetic day of the weather draws has a source day and
    that the load data covers hours 1 through 24 of every drawn source day
    for every unit in user_defined_load_zone_units. A gap would otherwise
    silently understate a zone's load (the per-zone sum skips the missing
    unit) or drop timepoints, which fails only when the model loads.
    """
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(aux_weather_iterations);")
    }
    if not {"load_year", "load_month", "load_day_of_month"} <= columns:
        raise ValueError(
            "aux_weather_iterations has no source days for the 'load' "
            "timeseries. Run create_monte_carlo_weather_draw_profiles for "
            "the 'load' timeseries first."
        )

    draws_filter = "weather_bins_id = ? AND weather_draws_id = ?"
    draws_params = (weather_bins_id, weather_draws_id)

    n_draws, n_unassigned = conn.execute(
        f"""
        SELECT COUNT(*),
        SUM(load_year IS NULL OR load_month IS NULL OR load_day_of_month IS NULL)
        FROM aux_weather_iterations
        WHERE {draws_filter};
        """,
        draws_params,
    ).fetchone()
    if n_draws == 0:
        raise ValueError(
            f"No weather draws found for weather_bins_id {weather_bins_id} "
            f"and weather_draws_id {weather_draws_id}."
        )
    if n_unassigned:
        raise ValueError(
            f"{n_unassigned} synthetic days of weather_bins_id "
            f"{weather_bins_id} / weather_draws_id {weather_draws_id} have no "
            f"source day for the 'load' timeseries (see the warnings from "
            f"create_monte_carlo_weather_draw_profiles)."
        )

    gaps = conn.execute(
        f"""
        SELECT d.load_year, d.load_month, d.load_day_of_month, u.unit,
        COUNT(l.hour_of_day) AS n_hours
        FROM (
            SELECT DISTINCT load_year, load_month, load_day_of_month
            FROM aux_weather_iterations
            WHERE {draws_filter}
        ) AS d
        CROSS JOIN (
            SELECT DISTINCT unit FROM user_defined_load_zone_units
        ) AS u
        LEFT OUTER JOIN raw_data_system_load AS l
        ON l.year = d.load_year
        AND l.month = d.load_month
        AND l.day_of_month = d.load_day_of_month
        AND l.unit = u.unit
        GROUP BY d.load_year, d.load_month, d.load_day_of_month, u.unit
        HAVING COUNT(l.hour_of_day) != 24
        OR MIN(l.hour_of_day) != 1
        OR MAX(l.hour_of_day) != 24
        ORDER BY d.load_year, d.load_month, d.load_day_of_month, u.unit;
        """,
        draws_params,
    ).fetchall()
    if gaps:
        examples = "; ".join(
            f"{year}-{month:02d}-{day:02d} unit {unit} ({n_hours} hours)"
            for (year, month, day, unit, n_hours) in gaps[:10]
        )
        raise ValueError(
            f"The load data does not cover hours 1-24 of {len(gaps)} drawn "
            f"(source day, unit) pairs, e.g.: {examples}. The load data must "
            f"cover every weather year the draws can pick for every unit in "
            f"user_defined_load_zone_units."
        )


def create_load_levels_csv(
    conn,
    weather_bins_id,
    weather_draws_id,
    output_directory,
    load_levels_scenario_id,
    load_levels_scenario_name,
    stage_id,
    study_year,
    load_component_name,
    overwrite_load_levels_csv,
):
    """
    This module will create load profiles for each synthetic weather
    iteration created with the ``create_monte_carlo_draws`` GridPath Data
    Toolkit module (based on the weather_bins_id and weather_draws_id).

    Rows are written one weather iteration at a time (draws, then load zones
    in their order of first appearance in user_defined_load_zone_units, then
    hours) to keep memory bounded for large ensembles.
    """
    check_drawn_day_coverage(
        conn=conn,
        weather_bins_id=weather_bins_id,
        weather_draws_id=weather_draws_id,
    )

    filename = os.path.join(
        output_directory,
        "load_levels",
        f"{load_levels_scenario_id}_{load_levels_scenario_name}.csv",
    )

    weather_iterations = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT weather_iteration
            FROM aux_weather_iterations
            WHERE weather_bins_id = ?
            AND weather_draws_id = ?
            ORDER BY weather_iteration;
            """,
            (weather_bins_id, weather_draws_id),
        ).fetchall()
    ]

    # Zones in their order of first appearance (a plain scan, so this also
    # works when the table is a run-input view, which has no rowid)
    zones = list(
        dict.fromkeys(
            row[0]
            for row in conn.execute(
                "SELECT load_zone FROM user_defined_load_zone_units;"
            )
        )
    )
    zone_order_sql = " ".join("WHEN ? THEN " + str(n) for n in range(len(zones)))

    query = f"""
        SELECT u.load_zone, w.weather_iteration, {stage_id} AS stage_id,
        {study_year}*10000+(w.draw_number-1)*24+l.hour_of_day AS timepoint,
        '{load_component_name}' AS load_component,
        SUM(l.value * u.unit_weight) AS load_mw
        FROM aux_weather_iterations AS w
        JOIN raw_data_system_load AS l
        ON l.year = w.load_year
        AND l.month = w.load_month
        AND l.day_of_month = w.load_day_of_month
        JOIN user_defined_load_zone_units AS u
        ON u.unit = l.unit
        WHERE w.weather_bins_id = ?
        AND w.weather_draws_id = ?
        AND w.weather_iteration = ?
        GROUP BY u.load_zone, w.draw_number, l.hour_of_day
        ORDER BY w.draw_number, CASE u.load_zone {zone_order_sql} END,
        l.hour_of_day
        ;
        """

    for n, weather_iteration in enumerate(weather_iterations):
        df = pd.read_sql(
            query,
            con=conn,
            params=(weather_bins_id, weather_draws_id, weather_iteration, *zones),
        )
        if not os.path.exists(filename) or (overwrite_load_levels_csv and n == 0):
            mode = "w"
            write_header = True
        else:
            mode = "a"
            write_header = False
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
        print("Creating Monte Carlo load profile CSVs...")

    os.makedirs(parsed_args.output_directory, exist_ok=True)
    os.makedirs(
        os.path.join(parsed_args.output_directory, "load_components"), exist_ok=True
    )
    os.makedirs(
        os.path.join(parsed_args.output_directory, "load_levels"), exist_ok=True
    )

    # Run-specific input CSVs take the place of the raw tables' contents
    with run_input_tables(
        db_path=parsed_args.database,
        csv_by_table={
            "raw_data_system_load": parsed_args.load_profile_input_csv,
            "user_defined_load_zone_units": parsed_args.units_input_csv,
        },
    ) as run_inputs:
        conn = connect_to_database(db_path=parsed_args.database)

        try:
            attach_run_inputs(conn=conn, run_inputs=run_inputs)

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
                    weather_bins_id=parsed_args.weather_bins_id,
                    weather_draws_id=parsed_args.weather_draws_id,
                    output_directory=parsed_args.output_directory,
                    load_levels_scenario_id=parsed_args.load_levels_scenario_id,
                    load_levels_scenario_name=parsed_args.load_levels_scenario_name,
                    stage_id=parsed_args.stage_id,
                    study_year=int(parsed_args.study_year),
                    load_component_name=parsed_args.load_component,
                    overwrite_load_levels_csv=parsed_args.load_levels_overwrite,
                )
        finally:
            conn.close()


if __name__ == "__main__":
    main()
