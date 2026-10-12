# Copyright 2016-2023 Blue Marble Analytics LLC.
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

import os.path
from argparse import Namespace
from multiprocessing import get_context
from sqlite3 import Connection

import pandas as pd

from ra_toolkit.common_methods import attach_run_inputs
from ra_toolkit.project.stochastic.iterations import create_iterations_csv
from db.common_functions import connect_to_database


def check_units_have_data(
    conn,
    raw_data_table_name,
    raw_data_units_table_name,
    allow_projects_without_data,
):
    """
    :param conn: database connection
    :param raw_data_table_name: the unit-level profile table
    :param raw_data_units_table_name: the unit-to-project mapping table
    :param allow_projects_without_data: if True, projects none of whose
        units has data are not reported

    Raise an error listing the units in *raw_data_units_table_name* that have
    no rows in *raw_data_table_name*. A project's profile is the weighted sum
    of its units' values, so a unit without data would otherwise silently
    understate the project's profile (or leave it empty).
    """
    project_filter = (
        f"""AND project IN (
            SELECT DISTINCT project FROM {raw_data_units_table_name}
            WHERE unit IN (SELECT DISTINCT unit FROM {raw_data_table_name})
        )"""
        if allow_projects_without_data
        else ""
    )
    missing = conn.execute(f"""
        SELECT project, unit
        FROM {raw_data_units_table_name}
        WHERE unit NOT IN (SELECT DISTINCT unit FROM {raw_data_table_name})
        {project_filter}
        ORDER BY project, unit;
        """).fetchall()
    if missing:
        listed = ", ".join(f"{unit} (project {project})" for project, unit in missing)
        allowed = (
            " Projects none of whose units has data are allowed."
            if allow_projects_without_data
            else ""
        )
        raise ValueError(
            f"No {raw_data_table_name} data for {len(missing)} unit(s) in "
            f"{raw_data_units_table_name}: {listed}. Every unit of a project "
            f"needs data.{allowed}"
        )


def check_unit_coverage(
    conn,
    raw_data_table_name,
    raw_data_units_table_name,
    allow_projects_without_data,
):
    """
    :param conn: database connection
    :param raw_data_table_name: the unit-level profile table
    :param raw_data_units_table_name: the unit-to-project mapping table
    :param allow_projects_without_data: if True, projects none of whose
        units has data are not checked

    Make sure every unit has data for every hour that any unit of the same
    timeseries has data for in each year. Each year becomes a weather
    iteration, so a unit missing hours would otherwise silently understate
    its project's value in those hours (the weighted sum skips it). Units
    with no data at all are reported by check_units_have_data, which runs
    first.
    """
    project_filter = (
        f"""WHERE units.project IN (
            SELECT DISTINCT units.project
            FROM {raw_data_table_name} AS raw
            JOIN {raw_data_units_table_name} AS units USING (unit)
        )"""
        if allow_projects_without_data
        else ""
    )
    gaps = conn.execute(f"""
        WITH unit_hours AS (
            SELECT unit, year, COUNT(*) AS n_hours
            FROM {raw_data_table_name}
            GROUP BY unit, year
        ),
        timeseries_hours AS (
            SELECT units.timeseries_name, raw.year,
            COUNT(DISTINCT raw.month || '-' || raw.day_of_month || '-'
            || raw.hour_of_day) AS n_hours
            FROM {raw_data_table_name} AS raw
            JOIN (
                SELECT DISTINCT unit, timeseries_name
                FROM {raw_data_units_table_name}
            ) AS units USING (unit)
            GROUP BY units.timeseries_name, raw.year
        )
        SELECT DISTINCT units.project, t.year, units.unit,
        COALESCE(u.n_hours, 0) AS n_unit_hours, t.n_hours
        FROM {raw_data_units_table_name} AS units
        JOIN timeseries_hours AS t
        ON t.timeseries_name IS units.timeseries_name
        LEFT OUTER JOIN unit_hours AS u
        ON u.unit = units.unit AND u.year = t.year
        {project_filter}
        {"AND" if project_filter else "WHERE"} COALESCE(u.n_hours, 0) != t.n_hours
        ORDER BY units.project, t.year, units.unit;
        """).fetchall()
    if gaps:
        examples = "; ".join(
            f"project {project} {year} unit {unit} "
            f"({n_unit_hours} of {n_hours} hours)"
            for (project, year, unit, n_unit_hours, n_hours) in gaps[:10]
        )
        raise ValueError(
            f"The {raw_data_table_name} data has gaps for {len(gaps)} "
            f"(project, year, unit) combinations, e.g.: {examples}. Every "
            f"unit needs data for the same hours in each year as the other "
            f"units of its timeseries."
        )


def get_sync_project_pool_and_make_profile_csvs(
    db_path,
    param_name,
    raw_data_table_name,
    raw_data_units_table_name,
    profile_scenario_id,
    profile_scenario_name,
    stage_id,
    study_year,
    output_directory,
    overwrite,
    varies_by_weather,
    varies_by_hydro,
    include_hydro_iteration_column,
    n_parallel_projects,
    print_default_values,
    default_value,
    allow_projects_without_data=False,
    run_inputs=None,
):
    """
    :param allow_projects_without_data: if True, projects none of whose units
        has data are allowed (e.g., no weather derate means a derate of 1);
        a unit without data in a project whose other units have data is
        always an error
    :param run_inputs: the run's input CSVs (see run_input_tables), which
        take the place of the raw tables' contents
    """
    conn = connect_to_database(db_path=db_path)
    try:
        # The checks read the run's inputs, so attach them first
        attach_run_inputs(conn=conn, run_inputs=run_inputs)
        for check in [check_units_have_data, check_unit_coverage]:
            check(
                conn=conn,
                raw_data_table_name=raw_data_table_name,
                raw_data_units_table_name=raw_data_units_table_name,
                allow_projects_without_data=allow_projects_without_data,
            )
        projects = [
            prj[0]
            for prj in conn.execute(
                f"SELECT DISTINCT project FROM {raw_data_units_table_name};"
            ).fetchall()
        ]
    finally:
        conn.close()

    pool_data = tuple(
        [
            [
                db_path,
                prj,
                param_name,
                raw_data_table_name,
                raw_data_units_table_name,
                profile_scenario_id,
                profile_scenario_name,
                stage_id,
                study_year,
                output_directory,
                overwrite,
                varies_by_weather,
                varies_by_hydro,
                include_hydro_iteration_column,
                print_default_values,
                default_value,
                run_inputs,
            ]
            for prj in projects
        ]
    )

    # Pool must use spawn to work properly on Linux
    pool = get_context("spawn").Pool(int(n_parallel_projects))

    pool.map(create_project_profile_csv_pool, pool_data)
    pool.close()
    pool.join()


def create_project_profile_csv(
    db_path,
    project,
    profile_scenario_id,
    profile_scenario_name,
    stage_id,
    study_year,
    output_directory,
    overwrite,
    param_name,
    raw_data_table_name,
    raw_data_units_table_name,
    varies_by_weather,
    varies_by_hydro,
    include_hydro_iteration_column,
    print_default_values,
    default_value,
    run_inputs=None,
):
    """
    Timepoint IDs are the hour of the (historical) year, 1 through 8760/8784,
    offset by study_year * 10000 (so they start at 1 when study_year is 0, or
    at YYYY0001 for study year YYYY) -- the same convention the Monte Carlo
    steps use.
    """
    conn = connect_to_database(db_path=db_path)
    attach_run_inputs(conn=conn, run_inputs=run_inputs)

    # Get the weighted value for each of the project's constituent units,
    # get the UNION of these tables, and then find the project value
    # with SUM and GROUP BY
    hydro_iter_sql = "0 AS hydro_iteration," if include_hydro_iteration_column else ""
    query = f"""
        SELECT year AS weather_iteration, 
        {hydro_iter_sql}
        {stage_id} AS stage_id, 
        {study_year}*10000+hour_of_year AS timepoint, 
        sum(weighted_{param_name}) as {param_name}
            FROM (
            SELECT year, month, day_of_month, hour_of_day, unit, 
            project, unit_weight, value, unit_weight * value as 
            weighted_{param_name},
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
            FROM {raw_data_table_name}
            JOIN {raw_data_units_table_name}
            USING (unit)
            WHERE project = '{project}'
            )
        GROUP BY year, hour_of_year
        ORDER BY year, hour_of_year
    """

    # Put into a dataframe and add to file
    df = pd.read_sql(query, con=conn)

    # Filter out rows where the value is at the default, unless
    # print_default_values is True
    if not print_default_values:
        df = df[df[param_name] != default_value]

    filename = os.path.join(
        output_directory,
        f"{project}-{profile_scenario_id}-" f"{profile_scenario_name}.csv",
    )

    if overwrite:
        mode = "w"
    else:
        mode = "a"

    write_header = not os.path.exists(filename)

    df.to_csv(
        filename,
        mode=mode,
        header=True if mode == "w" or write_header else False,
        index=False,
    )

    # Create iterations CSV
    iterations_directory = os.path.join(output_directory, "iterations")
    os.makedirs(iterations_directory, exist_ok=True)
    create_iterations_csv(
        iterations_directory=iterations_directory,
        project=project,
        profile_id=profile_scenario_id,
        profile_name=profile_scenario_name,
        varies_by_weather=varies_by_weather,
        varies_by_hydro=varies_by_hydro,
        overwrite=overwrite,
    )

    conn.commit()
    conn.close()


def create_project_profile_csv_pool(pool_datum):
    [
        db_path,
        project,
        param_name,
        raw_data_table_name,
        raw_data_units_table_name,
        profile_scenario_id,
        profile_scenario_name,
        stage_id,
        study_year,
        output_directory,
        overwrite,
        varies_by_weather,
        varies_by_hydro,
        include_hydro_iteration_column,
        print_default_values,
        default_value,
        run_inputs,
    ] = pool_datum

    create_project_profile_csv(
        db_path=db_path,
        project=project,
        profile_scenario_id=profile_scenario_id,
        profile_scenario_name=profile_scenario_name,
        stage_id=stage_id,
        study_year=study_year,
        output_directory=output_directory,
        overwrite=overwrite,
        param_name=param_name,
        raw_data_table_name=raw_data_table_name,
        raw_data_units_table_name=raw_data_units_table_name,
        varies_by_weather=varies_by_weather,
        varies_by_hydro=varies_by_hydro,
        include_hydro_iteration_column=include_hydro_iteration_column,
        print_default_values=print_default_values,
        default_value=default_value,
        run_inputs=run_inputs,
    )
