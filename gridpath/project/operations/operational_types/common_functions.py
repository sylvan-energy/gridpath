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

import csv
import os.path
import pandas as pd
import warnings

from db.common_functions import spin_on_database_lock
from gridpath.auxiliary.db_interface import directories_to_db_values
from gridpath.project.common_functions import (
    check_if_boundary_type_and_first_timepoint,
    check_boundary_type,
)
from gridpath.auxiliary.auxiliary import cursor_to_df
from gridpath.auxiliary.calendar_rows import (
    CALENDAR_HOUR_TIMEPOINT_MAP_ID,
    calendar_hour_sql,
    calendar_index_cte_sql,
    calendar_rows_sql,
)
from gridpath.project.capacity.capacity_types.common_methods import (
    get_new_build_operational_periods,
    spec_non_operational_periods_sql,
    spec_projects_not_operational_sql,
)
from gridpath.auxiliary.validations import (
    write_validation_to_database,
    validate_req_cols,
    validate_missing_inputs,
    validate_values,
    validate_column_monotonicity,
)


def determine_relevant_timepoints(mod, g, tmp, min_time):
    """
    :param mod:
    :param g:
    :param tmp:
    :param min_time:
    :return: the relevant timepoints to look at for the minimum up/down time
        constraints

    We need to figure out how far back we need to look,
    i.e. which timepoints we need to consider when capacity could have
    been turned on/off that must still be on/off in the current timepoint *t*.

    Any capacity that was turned on/off between t and t-1 must still be
    on/off in t, so timepoint *t* is a relevant timepoint.

    Capacity must also still be on/off if it was turned on/off less than its
    up/down time ago, i.e. if it was turned on/off between timepoints that
    are within the min up/down time from the beginning of the current
    timepoint. Once we reach a timepoint whose duration takes us to a
    point in time that is removed from the beginning of timepoint *t* by a
    time greater than or equal to the min_time, that timepoint is not
    relevant anymore and we have completed our list of relevant timepoints.

    In a simple case, let's assume all timepoints have durations of 1 hour.
    Timepoint t-1 is removed from the start of timepoint *t* by an hour,
    timepoint t-2 by 2 hours, timepoint t-3 by 3 hours, etc. Therefore, if
    if a generator has a 4-hour minimum up time and was started up in t-3 (
    i.e. between t-4 and t-3), then it must still be on in the current
    timepoint. If it was started up in t-4, it has already been up for 4
    hours by the time timepoint *t* begins, so it can be turned off. The
    relevant timepoints are therefore t-1, t-2, and t-3; we do not need to
    constrain capacity turned on/off in t-4 or farther in the past.

    If t-2 has duration of 2-hours, on the other hand, the total duration of
    the previous three timepoints would be 4 hours and the generator turned
    on in t-3 should therefore be allowed to turn off in the current
    timepoint *t*. In this case, the relevant timepoints would be t-1 and
    t-2. By the time we reach t-3, we will have reached the 4-hour minimum
    up/down time, so t-3 will not be relevant for the minimum up time
    constraint in timepoint *t*.
    """

    # The first possible relevant timepoint is the current timepoint
    relevant_tmps = [tmp]
    relevant_linked_tmps = []
    # The first possible linked timepoint is 0
    linked_tmp = 0

    # If we have already reached the first timepoint of a horizon in a
    # linear boundary type we'll just pass, as there are no more relevant
    # timepoints to add
    if check_if_boundary_type_and_first_timepoint(
        mod=mod,
        tmp=tmp,
        balancing_type=mod.balancing_type_project[g],
        boundary_type="linear",
    ):
        pass  # no more relevant timepoints, keep list limited to *t*
    # If we have already reached the first timepoint in a linked horizon
    # setting, we'll immediately move on to the linked timepoints without
    # looking for a previous timepoint
    elif check_if_boundary_type_and_first_timepoint(
        mod=mod,
        tmp=tmp,
        balancing_type=mod.balancing_type_project[g],
        boundary_type="linked",
    ):
        # Add the first linked timepoint's duration to hours_from_tmp
        hours_from_tmp = mod.hrs_in_linked_tmp[linked_tmp]
        # If we haven't exceeded the min time yet, the first linked
        # timepoint is relevant, so we'll add it and move on to the
        # next one
        while hours_from_tmp < min_time:
            relevant_linked_tmps.append(linked_tmp)
            # If this is the furthest linked timepoint, break out of
            # the linked timepoints loop; otherwise, move on to the next
            # linked timepoint
            if linked_tmp == mod.furthest_linked_tmp:
                break
            else:
                linked_tmp += -1
                hours_from_tmp += mod.hrs_in_linked_tmp[linked_tmp]
    # If we haven't reached the first timepoint of a linear or linked
    # horizon, we'll look for the previous timepoint
    else:
        # The next possible relevant timepoint is the previous timepoint,
        # so we'll check its duration (if it's longer than or equal to the
        # minimum up/down time, we'll break out of the loop immediately)
        relevant_tmp = mod.prev_tmp[tmp, mod.balancing_type_project[g]]
        hours_from_tmp = mod.hrs_in_tmp[
            mod.prev_tmp[tmp, mod.balancing_type_project[g]]
        ]

        while hours_from_tmp < min_time:
            # If we haven't exceed the minimum up/down time yet, this timepoint
            # is relevant and we add it to our list
            relevant_tmps.append(relevant_tmp)

            # In a 'linear' horizon setting, once we reach the first
            # timepoint of the horizon, we break out of the loop since there
            # are no more timepoints to consider
            if check_if_boundary_type_and_first_timepoint(
                mod=mod,
                tmp=relevant_tmp,
                balancing_type=mod.balancing_type_project[g],
                boundary_type="linear",
            ):
                break
            # In a 'circular' horizon setting, once we reach timepoint *t*,
            # we break out of the loop since there are no more timepoints to
            # consider (we have already added all horizon timepoints as
            # relevant)
            elif (
                check_boundary_type(
                    mod=mod,
                    tmp=tmp,
                    balancing_type=mod.balancing_type_project[g],
                    boundary_type="circular",
                )
                and relevant_tmp == tmp
            ):
                break
            # TODO: only allow the first horizon of a subproblem to have
            #  linked timepoints
            # In a 'linked' horizon setting, once we reach the first
            # timepoint of the horizon, we'll start adding the linked
            # timepoints until we reach the target min time
            elif check_if_boundary_type_and_first_timepoint(
                mod=mod,
                tmp=relevant_tmp,
                balancing_type=mod.balancing_type_project[g],
                boundary_type="linked",
            ):
                # Add the first linked timepoint's duration to hours_from_tmp
                hours_from_tmp += mod.hrs_in_linked_tmp[linked_tmp]
                # If we haven't exceeded the min time yet, the first linked
                # timepoint is relevant, so we'll add it and move on to the
                # next one
                while hours_from_tmp < min_time:
                    relevant_linked_tmps.append(linked_tmp)
                    # If this is the furthest linked timepoint, break out of
                    # the linked timepoints loop; otherwise, move on to the
                    # next linked timepoint
                    if linked_tmp == mod.furthest_linked_tmp:
                        break
                    else:
                        linked_tmp += -1
                        hours_from_tmp += mod.hrs_in_linked_tmp[linked_tmp]
                # Break out from the outer while loop when done with the
                # linked timepoints
                break
            # Otherwise, we move on to the relevant timepoint's previous
            # timepoint and will add that timepoint's duration to
            # hours_from_tmp
            else:
                hours_from_tmp += mod.hrs_in_tmp[
                    mod.prev_tmp[relevant_tmp, mod.balancing_type_project[g]]
                ]
                relevant_tmp = mod.prev_tmp[relevant_tmp, mod.balancing_type_project[g]]

    return relevant_tmps, relevant_linked_tmps


def get_optype_inputs_as_df(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
    required_columns,
    optional_columns,
):
    """
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param op_type:
    :param required_columns:
    :param optional_columns:
    :return: the project dataframe filtered for the operational type and
        with the appropriate columns for the operational type

    Create a dataframe for the operational type from the projects.tab file.
    This dataframe takes only the rows with projects of this operational
    type and only the columns required or optional for the operational type.
    """

    # Figure out which headers we have
    header = pd.read_csv(
        os.path.join(
            scenario_directory,
            weather_iteration,
            hydro_iteration,
            availability_iteration,
            subproblem,
            stage,
            "inputs",
            "projects.tab",
        ),
        sep="\t",
        header=None,
        nrows=1,
    ).values[0]

    # Get the columns for the optional params (it's OK if they don't exist)
    used_columns = [c for c in optional_columns if c in header]

    # Read in the appropriate columns for the operational type from
    # projects.tab
    df = pd.read_csv(
        os.path.join(
            scenario_directory,
            weather_iteration,
            hydro_iteration,
            availability_iteration,
            subproblem,
            stage,
            "inputs",
            "projects.tab",
        ),
        sep="\t",
        usecols=["project", "operational_type"] + required_columns + used_columns,
    )

    # Filter for the operational type
    optype_df = df.loc[df["operational_type"] == op_type]

    return optype_df


def get_param_dict(df, column_name, cast_as_type):
    """
    :param df: the project-params dataframe
    :param column_name: string, column name of the parameter to look for
    :param cast_as_type: the type for the parameter
    :return: dictionary, {project: param_value}

    Create a dictionary for the parameter to load into Pyomo.
    """
    param_dict = dict()

    for row in zip(df["project"], df[column_name]):
        [prj, param_val] = row
        # Add to the param dictionary if a value is specified
        # Otherwise, we'll use the default value (or Pyomo will throw an
        # error if no default value)
        if param_val != ".":
            param_dict[prj] = cast_as_type(row[1])

    return param_dict


def get_optype_param_requirements(op_type):
    """
    :param op_type: string
    :return: three dictionaries of the required, optional, and other
        projects.tab columns for the operational type with their types as
        values.

    Read in the required, optional, and other columns for an operational
    type. Make a dictionary for each with the types for each as values. We
    need the types to cast when loading into Pyomo. "other" columns are columns
    that are neither required nor optional and for which we don't expect any
    inputs for for that operational type.
    """

    df = pd.read_csv(
        os.path.join(os.path.dirname(__file__), "opchar_param_requirements.csv"),
        sep=",",
        dtype=str,
    )
    # df.set_index('ID').T.to_dict('list')
    required_columns = df.loc[df[op_type] == "required"][["char", "type"]]
    required_columns_dict = dict(
        zip(required_columns["char"], required_columns["type"])
    )
    optional_columns = df.loc[df[op_type] == "optional"][["char", "type"]]
    optional_columns_dict = dict(
        zip(optional_columns["char"], optional_columns["type"])
    )
    other_columns = df.loc[~df[op_type].isin(["optional", "required"])][
        ["char", "type"]
    ]
    other_columns_dict = dict(zip(other_columns["char"], other_columns["type"]))

    return required_columns_dict, optional_columns_dict, other_columns_dict


def get_types_dict():
    """
    :return: type name read in as string to type method mapping
    """
    return {"str": str, "float": float, "int": int}


def load_optype_model_data(
    mod,
    data_portal,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
):
    """

    :param mod:
    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param op_type:
    :return:
    """
    # String to method dictionary for types
    types_dict = get_types_dict()

    # Get the required and optional columns with their types
    required_columns_types, optional_columns_types, _ = get_optype_param_requirements(
        op_type=op_type
    )

    # Load in the inputs dataframe for the op type module
    op_type_df = get_optype_inputs_as_df(
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type=op_type,
        required_columns=[r for r in required_columns_types.keys()],
        optional_columns=[o for o in optional_columns_types.keys()],
    )

    # Get the list of projects of this operational type
    # We'll return this at the end, as some operational types use the list
    # after calling this function
    op_type_projects = op_type_df["project"].to_list()

    # Load required param data into the Pyomo DataPortal
    # This requires that the param name consist of the operational type
    # name, an underscore, and the column name
    for req in required_columns_types.keys():
        type_method = types_dict[required_columns_types[req]]
        data_portal.data()["{}_{}".format(op_type, req)] = get_param_dict(
            df=op_type_df, column_name=req, cast_as_type=type_method
        )

    # Load optional param data into the Pyomo DataPortal
    # Ignore if relevant columns are not found in the dataframe
    # TODO: figure out how to flag what gets loaded at the module level vs
    #  what we can load downstream
    for opt in optional_columns_types.keys():
        type_method = types_dict[optional_columns_types[opt]]
        try:
            data_portal.data()["{}_{}".format(op_type, opt)] = get_param_dict(
                df=op_type_df, column_name=opt, cast_as_type=type_method
            )
        # These columns are optional, so it's OK if we don't find them
        except KeyError:
            pass

    return op_type_projects


def write_tab_file_model_inputs(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    fname,
    data,
    replace_nulls=False,
    check_rows=None,
):
    """
    Write inputs to tab-delimited file in appropriate directory

    TODO: could use this function in many more modules where we write to file
     but need to make sure db column names and tab file column names are
     consistent

    :param scenario_directory: string, the scenario directory
    :param subproblem: the active subproblem, set to "" if only 1 subproblem
    :param stage: the active stage, set to " if only 1 stage
    :param fname: the filename (with the .tab file extension)
    :param data: cursor object with query results
    :param replace_nulls: Booolean, whether the replace Nulls with "."
    :param check_rows: optional function called with the list of data rows
        before anything is written (e.g. to raise on missing inputs)
    :return:
    """

    out_file = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        fname,
    )
    f_exists = os.path.isfile(out_file)
    append_mode = "a" if f_exists else "w"

    # Only write if we have data
    data_list = [row for row in data.fetchall()]
    if check_rows is not None:
        check_rows(data_list)
    if data_list:
        with open(out_file, append_mode, newline="") as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")

            # If file doesn't exist, write header first
            if not f_exists:
                cols = [s[0] for s in data.description]
                writer.writerow(cols)

            for row in data_list:
                if replace_nulls:
                    row = ["." if i is None else i for i in row]
                writer.writerow(row)


def load_var_profile_inputs(
    data_portal,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
    tab_filename="variable_generator_profiles.tab",
    param_name="cap_factor",
):
    """
    Capacity factors vary by horizon and stage, so get inputs from appropriate
    directory.

    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param op_type:
    :param tab_filename: defaults to "variable_generator_profiles.tab"
    :param param_name: defaults to "cap_factor"
    :return:
    """

    var_op_types = [
        "gen_var_must_take",
        "gen_var",
        "gen_var_stor_hyb",
        "energy_profile",
        "load_component_modifier",
        "load_component_shift",
    ]
    other_var_op_types = set(var_op_types) - set([op_type])
    assert op_type in var_op_types

    # Determine projects of this op_type and other var op_types
    # TODO: re-factor getting projects of certain op-type?
    prj_df = pd.read_csv(
        os.path.join(
            scenario_directory,
            weather_iteration,
            hydro_iteration,
            availability_iteration,
            subproblem,
            stage,
            "inputs",
            "projects.tab",
        ),
        sep="\t",
        usecols=["project", "operational_type"],
    )
    op_type_prjs = prj_df[prj_df["operational_type"] == op_type]["project"]
    other_var_op_type_prjs = prj_df[
        prj_df["operational_type"].isin(other_var_op_types)
    ]["project"]
    var_prjs = list(op_type_prjs) + list(other_var_op_type_prjs)

    # Read in the cap factors, filter for projects with the correct op_type
    # and convert to dictionary; there is no file if none of the projects
    # are operational in the subproblem's periods
    cf_file = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        tab_filename,
    )
    if not os.path.exists(cf_file):
        data_portal.data()[f"{op_type}_{param_name}"] = {}
        return
    cf_df = pd.read_csv(
        cf_file,
        sep="\t",
        usecols=["project", "timepoint", param_name],
        dtype={param_name: float},
    )
    op_type_cf_df = cf_df[cf_df["project"].isin(op_type_prjs)]
    param_value = op_type_cf_df.set_index(["project", "timepoint"])[
        param_name
    ].to_dict()

    # Throw warning if profile exists for a project not in projects.tab
    # (as 'gen_var' or 'gen_var_must_take')
    # TODO: this will throw warning twice, once for gen_var and once for
    #  gen_var_must_take
    # TODO: move this to validation instead?
    invalid_prjs = cf_df[~cf_df["project"].isin(var_prjs)]["project"].unique()
    for prj in invalid_prjs:
        warnings.warn(f"""WARNING: Profiles are specified for '{prj}' in 
            {tab_filename}, but '{prj}' is not in 
            projects.tab.""")

    # Load data
    data_portal.data()[f"{op_type}_{param_name}"] = param_value


# TODO: scenario setup tables; run slow queries only once, then select from
#  smaller table for iterations/subproblems


# TODO: consolidate with horizon equivalent methods below
# The map_* keys describe the optional opchar temporal maps
# (inputs_project_opchar_timepoint_map / inputs_project_opchar_horizon_map):
# a project may point its data subscenario at data stored under other
# timepoints/horizons via the corresponding *_tmp_map_scenario_id /
# *_hrz_map_scenario_id column of inputs_project_operational_chars (derived
# from the data subscenario column name via map_column_suffix). The
# map_resolved_index_cte resolves each model timepoint (bt-horizon) to the
# timepoint (horizon) to read data at -- itself if not listed in the map --
# and map_select_columns/map_join_condition relabel the data rows with the
# model timepoint (horizon) when joining the data table through the map.
# Built-in maps have no rows in the map table: builtin_map_resolved_index_ctes
# resolves them instead (the calendar-hour timepoint map reads each
# timepoint's data at its calendar hour; see gridpath.auxiliary.calendar_rows).
TIMEPOINT_INDEX_QUERY_PARAMS = {
    "select_columns": "timepoint",
    "index_columns": "timepoint",
    "index_join_table": "inputs_temporal",
    "index_columns_join_table": "timepoint",
    "map_column_suffix": "_tmp_map_scenario_id",
    "map_resolved_index_cte": """,
        resolved_index_{map_id} AS (
            SELECT rt.timepoint AS timepoint,
                COALESCE(m.data_timepoint, rt.timepoint) AS data_timepoint
            FROM relevant_temporal rt
            LEFT JOIN inputs_project_opchar_timepoint_map m
                ON m.opchar_timepoint_map_scenario_id = {map_id}
                AND m.timepoint = rt.timepoint
        )""",
    "builtin_map_resolved_index_ctes": {
        CALENDAR_HOUR_TIMEPOINT_MAP_ID: """,
        resolved_index_{map_id} AS (
            SELECT t.timepoint AS timepoint,
                """
        + calendar_hour_sql("t")
        + """ AS data_timepoint
            FROM inputs_temporal AS t
            WHERE t.temporal_scenario_id = {temporal_scenario_id}
            AND t.subproblem_id = {subproblem}
            AND t.stage_id = {stage}
        )"""
    },
    "map_select_columns": "resolved_index.timepoint AS timepoint",
    "map_join_condition": "{table}.timepoint = resolved_index.data_timepoint",
}


def get_bt_hrz_index_query_params(bt_column):
    """
    Build the opr_index_dict for balancing-type/horizon-indexed opchar
    inputs whose data table stores the balancing type in column
    *bt_column*: the hydro opchars tables use the (historical) column name
    balancing_type_project, as the horizons are the project's own; tables
    indexed by horizons of OTHER balancing types (e.g. the hydro budget
    allocation limits) use the canonical balancing_type_horizon.
    """
    return {
        "bt_column": bt_column,
        "select_columns": f"{bt_column}, horizon",
        "index_columns": f"{bt_column}, horizon",
        "index_join_table": "inputs_temporal_horizon_timepoints",
        "index_columns_join_table": "balancing_type_horizon, horizon",
        "map_column_suffix": "_hrz_map_scenario_id",
        # DISTINCT, as relevant_temporal has one row per timepoint here
        "map_resolved_index_cte": """,
        resolved_index_{map_id} AS (
            SELECT DISTINCT rt.balancing_type_horizon AS balancing_type_horizon,
                rt.horizon AS horizon,
                COALESCE(m.data_horizon, rt.horizon) AS data_horizon
            FROM relevant_temporal rt
            LEFT JOIN inputs_project_opchar_horizon_map m
                ON m.opchar_horizon_map_scenario_id = {map_id}
                AND m.balancing_type_horizon = rt.balancing_type_horizon
                AND m.horizon = rt.horizon
        )""",
        "map_select_columns": f"resolved_index.balancing_type_horizon AS "
        f"{bt_column}, resolved_index.horizon AS horizon",
        "map_join_condition": f"{{table}}.{bt_column} = "
        f"resolved_index.balancing_type_horizon "
        f"AND {{table}}.horizon = resolved_index.data_horizon",
    }


BT_HRZ_INDEX_QUERY_PARAMS = get_bt_hrz_index_query_params("balancing_type_project")


def get_prj_temporal_index_opr_inputs_from_db(
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
    op_type,
    table,
    subscenario_id_column,
    data_column,
    opr_index_dict=None,
    exclude_stage=False,
    map_data_gaps_handler=None,
):
    """
    Determine appropriate iterations for projects and get those inputs

    Projects of the specified and new-build capacity types get no rows for
    the timepoints of the periods in which they aren't operational, and no
    rows for the horizons whose timepoints are all in such periods (see
    :code:`non_operational_periods_sql`), as the model has no operational
    timepoints or horizons for them there.

    For projects reading timepoint-indexed data through a timepoint map,
    every operational timepoint must find data at its resolved data
    timepoint (mapped timepoints don't fall back to their own data): the
    (project, timepoint, data_timepoint)s without data are passed to
    *map_data_gaps_handler*, by default raising a ValueError (validation
    passes a handler recording them instead).
    """
    if opr_index_dict is None:
        opr_index_dict = TIMEPOINT_INDEX_QUERY_PARAMS

    select_columns = opr_index_dict["select_columns"]
    index_columns = opr_index_dict["index_columns"]
    index_join_table = opr_index_dict["index_join_table"]
    index_columns_join_table = opr_index_dict["index_columns_join_table"]
    # The opchar column with the project's (optional) timepoint/horizon map
    # for this input type, e.g. variable_generator_profile_scenario_id -->
    # variable_generator_profile_tmp_map_scenario_id
    map_column = subscenario_id_column.replace(
        "_scenario_id", opr_index_dict["map_column_suffix"]
    )

    optype_filter = (
        f"""AND operational_type = '{op_type}'""" if op_type != "all" else ""
    )

    # Build the CTE once at the top level
    cte_prj_sql = f"""
        WITH portfolio_projects AS (
            SELECT project FROM inputs_project_portfolios
            WHERE project_portfolio_scenario_id = {subscenarios.PROJECT_PORTFOLIO_SCENARIO_ID}
        ),
        optype_projects AS (
            SELECT project, {subscenario_id_column}, {map_column}
            FROM inputs_project_operational_chars
            WHERE project_operational_chars_scenario_id = {subscenarios.PROJECT_OPERATIONAL_CHARS_SCENARIO_ID}
            {optype_filter}
        )"""
    cte_tmp_sql = f""",
        relevant_temporal AS (
            SELECT {index_columns_join_table}
            FROM {index_join_table}
            WHERE temporal_scenario_id = {subscenarios.TEMPORAL_SCENARIO_ID}
            AND subproblem_id = {subproblem}
            AND stage_id = {stage}
        ),
        iteration_config AS (
            SELECT project, {subscenario_id_column},
                   varies_by_weather_iteration,
                   varies_by_hydro_iteration
            FROM {table}_iterations
        )
    """

    # Query iteration and map configuration once to see which combinations
    # actually exist; we'll only iterate over those to make the UNION ALL
    # queries
    c = conn.cursor()
    iteration_configs = c.execute(f"""
        {cte_prj_sql}
        SELECT DISTINCT varies_by_weather_iteration, varies_by_hydro_iteration,
            {map_column}
        FROM {table}_iterations
        JOIN optype_projects USING (project, {subscenario_id_column})
        WHERE project IN portfolio_projects
    """).fetchall()

    # Add a resolved-index CTE for each distinct temporal map in use; if no
    # projects use a map, the query is unchanged
    map_ids = sorted(
        {config[2] for config in iteration_configs if config[2] is not None}
    )
    builtin_map_ctes = opr_index_dict.get("builtin_map_resolved_index_ctes", {})
    map_cte_sql = "".join(
        builtin_map_ctes.get(map_id, opr_index_dict["map_resolved_index_cte"]).format(
            map_id=map_id,
            temporal_scenario_id=subscenarios.TEMPORAL_SCENARIO_ID,
            subproblem=subproblem,
            stage=stage,
        )
        for map_id in map_ids
    )
    # Calendar rows (see gridpath.auxiliary.calendar_rows) apply to
    # horizon-indexed inputs only
    bt_column = opr_index_dict.get("bt_column")
    calendar_cte_sql = (
        calendar_index_cte_sql(
            temporal_scenario_id=subscenarios.TEMPORAL_SCENARIO_ID,
            subproblem=subproblem,
            stage=stage,
        )
        if bt_column is not None
        else ""
    )
    cte_sql = cte_prj_sql + cte_tmp_sql + map_cte_sql + calendar_cte_sql

    # The periods in which projects of the specified and new-build capacity
    # types aren't operational; if there are none, the query is unchanged
    non_opr_sql = non_operational_periods_sql(
        conn=conn, subscenarios=subscenarios, subproblem=subproblem, stage=stage
    )
    has_non_opr_periods = (
        c.execute(f"SELECT 1 FROM ({non_opr_sql}) LIMIT 1").fetchone() is not None
    )
    if has_non_opr_periods:
        cte_sql += non_operational_index_ctes_sql(
            non_opr_sql=non_opr_sql,
            subscenarios=subscenarios,
            subproblem=subproblem,
            stage=stage,
            horizon_indexed=bt_column is not None,
        )

    # If no iteration configs exist, return empty result
    if not iteration_configs:
        return c.execute("SELECT NULL WHERE 1=0")

    # If weather_iteration and hydro_iteration are both 0, we should only have (0,0) config
    if weather_iteration == 0 and hydro_iteration == 0:
        # Check if any projects vary by iteration when they shouldn't
        non_zero_configs = [
            config for config in iteration_configs if config[:2] != (0, 0)
        ]
        if non_zero_configs:
            raise ValueError(
                f"Table {table} has iteration configurations {non_zero_configs} "
                f"but weather_iteration=0 and hydro_iteration=0. "
                f"Projects should not vary by iteration when iterations are set to 0."
            )
        # Force iteration_configs to only (0,0) (preserving the distinct
        # temporal maps in use)
        forced_configs = []
        if any(config[2] is None for config in iteration_configs):
            forced_configs.append((0, 0, None))
        forced_configs += [(0, 0, map_id) for map_id in map_ids]
        iteration_configs = forced_configs

    # Check if weather_iteration is 0 but projects vary by weather
    if weather_iteration == 0:
        invalid_configs = [config for config in iteration_configs if config[0] != 0]
        if invalid_configs:
            raise ValueError(
                f"Table {table} has iteration configurations {invalid_configs} "
                f"with varies_by_weather_iteration=1, but weather_iteration=0. "
                f"Projects should not vary by weather iteration when weather_iteration is set to 0."
            )

    # Check if hydro_iteration is 0 but projects vary by hydro
    if hydro_iteration == 0:
        invalid_configs = [config for config in iteration_configs if config[1] != 0]
        if invalid_configs:
            raise ValueError(
                f"Table {table} has iteration configurations {invalid_configs} "
                f"with varies_by_hydro_iteration=1, but hydro_iteration=0. "
                f"Projects should not vary by hydro iteration when hydro_iteration is set to 0."
            )

    # Build UNION ALL queries only for iteration/map configs that actually
    # exist
    union_parts = []
    stage_subquery = "" if exclude_stage else f"AND stage_id = {stage}"

    for varies_weather, varies_hydro, map_id in iteration_configs:
        weather_iter = weather_iteration if varies_weather else 0
        hydro_iter = hydro_iteration if varies_hydro else 0

        if map_id is None:
            # If any projects use a temporal map for this input, keep them
            # out of the no-map branch; with no maps in use, the query is
            # unchanged
            map_filter = (
                f"""AND (project, {subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column} FROM optype_projects
                WHERE {map_column} IS NULL
            )"""
                if map_ids
                else ""
            )
            union_parts.append(f"""
            SELECT project, {select_columns}, {data_column}
            FROM {table}
            WHERE project IN (SELECT project FROM portfolio_projects)
            AND (project, {subscenario_id_column}) IN (SELECT project, {subscenario_id_column} FROM optype_projects)
            AND (project, {subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column}
                FROM iteration_config
                WHERE varies_by_weather_iteration = {varies_weather}
                AND varies_by_hydro_iteration = {varies_hydro}
            )
            AND ({index_columns}) IN (SELECT {index_columns_join_table} FROM relevant_temporal)
            AND weather_iteration = {weather_iter}
            AND hydro_iteration = {hydro_iter}
            {stage_subquery}
            {map_filter}
        """)
            if bt_column is not None:
                # Calendar (month-of-year and day-of-year) rows for the
                # calendar horizons without an explicit row, relabeled with the model horizon (projects
                # with a temporal map read only what the map points to)
                explicit_stage = (
                    "" if exclude_stage else f"AND explicit.stage_id = {stage}"
                )
                union_parts.append(
                    calendar_rows_sql(
                        table=table,
                        bt_column=bt_column,
                        select_columns=("project", data_column),
                        row_filter=f"""project IN (SELECT project FROM portfolio_projects)
            AND (project, {subscenario_id_column}) IN (SELECT project, {subscenario_id_column} FROM optype_projects)
            AND (project, {subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column}
                FROM iteration_config
                WHERE varies_by_weather_iteration = {varies_weather}
                AND varies_by_hydro_iteration = {varies_hydro}
            )
            AND weather_iteration = {weather_iter}
            AND hydro_iteration = {hydro_iter}
            {stage_subquery}
            {map_filter}""",
                        key_columns=["project", subscenario_id_column],
                        explicit_filter=f"""AND explicit.weather_iteration = {weather_iter}
                AND explicit.hydro_iteration = {hydro_iter}
                {explicit_stage}""",
                    )
                )
        else:
            # Projects with a temporal map read their data at the resolved
            # (mapped) timepoints/horizons instead, relabeled with the
            # model's timepoints/horizons. The resolved index goes first and
            # CROSS JOIN makes SQLite keep that loop order, so each resolved
            # timepoint/horizon is a primary-key lookup into the data table;
            # with the data table outer, SQLite re-evaluates the map CTE per
            # data row (minutes for 8760-hour profiles)
            map_select_columns = opr_index_dict["map_select_columns"]
            map_join_condition = opr_index_dict["map_join_condition"].format(
                table=table
            )
            union_parts.append(f"""
            SELECT project, {map_select_columns}, {data_column}
            FROM resolved_index_{map_id} AS resolved_index
            CROSS JOIN {table}
                ON {map_join_condition}
            WHERE project IN (SELECT project FROM portfolio_projects)
            AND (project, {subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column} FROM optype_projects
                WHERE {map_column} = {map_id}
            )
            AND (project, {subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column}
                FROM iteration_config
                WHERE varies_by_weather_iteration = {varies_weather}
                AND varies_by_hydro_iteration = {varies_hydro}
            )
            AND weather_iteration = {weather_iter}
            AND hydro_iteration = {hydro_iter}
            {stage_subquery}
        """)

    # Mapped timepoints without data
    if map_ids and bt_column is None:
        gaps = c.execute(
            cte_sql
            + mapped_timepoint_data_gaps_sql(
                subscenarios=subscenarios,
                subproblem=subproblem,
                stage=stage,
                table=table,
                subscenario_id_column=subscenario_id_column,
                map_column=map_column,
                iteration_configs=[
                    (
                        varies_weather,
                        varies_hydro,
                        map_id,
                        weather_iteration if varies_weather else 0,
                        hydro_iteration if varies_hydro else 0,
                    )
                    for varies_weather, varies_hydro, map_id in iteration_configs
                    if map_id is not None
                ],
                stage_subquery=stage_subquery,
                has_non_opr_periods=has_non_opr_periods,
            )
        ).fetchall()
        if gaps:
            if map_data_gaps_handler is None:
                raise ValueError(mapped_timepoint_data_gaps_error(table, gaps))
            map_data_gaps_handler(gaps)

    # Combine CTE with UNION ALL
    all_projects_sql = "\nUNION ALL\n".join(union_parts)
    if has_non_opr_periods:
        all_projects_sql = non_operational_index_filter_sql(
            inputs_sql=all_projects_sql,
            subscenarios=subscenarios,
            subproblem=subproblem,
            stage=stage,
            bt_column=bt_column,
        )
    all_projects_sql = cte_sql + all_projects_sql

    prj_tmp_data = c.execute(all_projects_sql)

    return prj_tmp_data


def non_operational_periods_sql(conn, subscenarios, subproblem, stage):
    """
    :param subproblem: the subproblem ID in the database
    :param stage: the stage ID in the database
    :return: SQL selecting the (project, period)s of the subproblem's
        periods in which portfolio projects aren't operational: projects of
        the specified capacity types (see
        :code:`spec_non_operational_periods_sql`) and of the new-build
        capacity types (see :code:`get_new_build_operational_periods`)
    """
    projects, periods, periods_by_vintage = get_new_build_operational_periods(
        conn=conn, subscenarios=subscenarios, subproblem=subproblem, stage=stage
    )
    operational = {
        (prj, prd) for (prj, _), prds in periods_by_vintage.items() for prd in prds
    }
    sql = f"""SELECT project, period FROM (
        {spec_non_operational_periods_sql(subscenarios, subproblem)}
        )"""
    new_build_values = ", ".join(
        "('{}', {})".format(prj.replace("'", "''"), prd)
        for prj in projects
        for prd in periods
        if (prj, prd) not in operational
    )
    if new_build_values:
        sql += f"""
        UNION ALL
        SELECT column1 AS project, column2 AS period
        FROM (VALUES {new_build_values})"""
    return sql


def get_projects_not_operational_in_subproblem(conn, subscenarios, subproblem, stage):
    """
    :param subproblem: the subproblem ID in the database
    :param stage: the stage ID in the database
    :return: the portfolio projects of the specified (see
        :code:`spec_projects_not_operational_sql`) and new-build (see
        :code:`get_new_build_operational_periods`) capacity types that
        aren't operational in any of the subproblem's periods
    """
    projects, _, periods_by_vintage = get_new_build_operational_periods(
        conn=conn, subscenarios=subscenarios, subproblem=subproblem, stage=stage
    )
    spec_not_operational = {
        prj
        for (prj,) in conn.cursor()
        .execute(spec_projects_not_operational_sql(subscenarios, subproblem))
        .fetchall()
    }
    operational = {prj for (prj, _), prds in periods_by_vintage.items() if prds}
    return spec_not_operational | (set(projects) - operational)


def non_operational_index_ctes_sql(
    non_opr_sql, subscenarios, subproblem, stage, horizon_indexed
):
    """
    :param non_opr_sql: SQL selecting the (project, period)s in which
        projects aren't operational (see :code:`non_operational_periods_sql`)
    :param horizon_indexed: whether the inputs are indexed by balancing type
        and horizon
    :return: CTEs (following the CTEs of
        :code:`get_prj_temporal_index_opr_inputs_from_db`) with those
        (project, period)s and, for horizon-indexed inputs, the (project,
        balancing type, horizon)s whose timepoints are all in such periods
    """
    ctes = f""",
        non_operational_periods AS ({non_opr_sql})"""
    if horizon_indexed:
        ctes += f""",
        horizon_periods AS (
            SELECT DISTINCT h.balancing_type_horizon, h.horizon, t.period
            FROM inputs_temporal_horizon_timepoints AS h
            JOIN inputs_temporal AS t
            USING (temporal_scenario_id, subproblem_id, stage_id, timepoint)
            WHERE h.temporal_scenario_id = {subscenarios.TEMPORAL_SCENARIO_ID}
            AND h.subproblem_id = {subproblem}
            AND h.stage_id = {stage}
        ),
        non_operational_horizons AS (
            SELECT DISTINCT non_opr.project, hp.balancing_type_horizon,
                hp.horizon
            FROM non_operational_periods AS non_opr
            JOIN horizon_periods AS hp USING (period)
            EXCEPT
            -- The horizons with a timepoint in an operational period
            SELECT prj.project, hp.balancing_type_horizon, hp.horizon
            FROM (SELECT DISTINCT project FROM non_operational_periods)
                AS prj
            CROSS JOIN horizon_periods AS hp
            WHERE (prj.project, hp.period) NOT IN (
                SELECT project, period FROM non_operational_periods
            )
        )"""
    return ctes


def non_operational_index_filter_sql(
    inputs_sql, subscenarios, subproblem, stage, bt_column
):
    """
    :param inputs_sql: SQL selecting project, the index columns, and the
        data columns of the inputs
    :param bt_column: the balancing type column of horizon-indexed inputs;
        None for timepoint-indexed inputs
    :return: SQL selecting the rows of *inputs_sql* other than those of the
        timepoints (horizons) in which projects aren't operational (see
        :code:`non_operational_index_ctes_sql`)
    """
    if bt_column is None:
        non_operational_filter = f"""(opr_inputs.project, (
                SELECT period FROM inputs_temporal AS t
                WHERE t.temporal_scenario_id = {subscenarios.TEMPORAL_SCENARIO_ID}
                AND t.subproblem_id = {subproblem}
                AND t.stage_id = {stage}
                AND t.timepoint = opr_inputs.timepoint
            )) NOT IN (
                SELECT project, period FROM non_operational_periods
            )"""
    else:
        non_operational_filter = f"""(opr_inputs.project,
                opr_inputs.{bt_column}, opr_inputs.horizon) NOT IN (
                SELECT project, balancing_type_horizon, horizon
                FROM non_operational_horizons
            )"""
    return f"""
        SELECT * FROM ({inputs_sql}) AS opr_inputs
        WHERE {non_operational_filter}"""


def mapped_timepoint_data_gaps_sql(
    subscenarios,
    subproblem,
    stage,
    table,
    subscenario_id_column,
    map_column,
    iteration_configs,
    stage_subquery,
    has_non_opr_periods=False,
):
    """
    :param iteration_configs: (varies_by_weather_iteration,
        varies_by_hydro_iteration, map_id, weather_iteration,
        hydro_iteration) of the mapped project groups
    :param has_non_opr_periods: whether the CTEs include the periods in
        which projects aren't operational (see
        :code:`non_operational_index_ctes_sql`), whose timepoints need no
        data
    :return: SQL (following the CTEs of
        :code:`get_prj_temporal_index_opr_inputs_from_db`) selecting the
        (project, timepoint, data_timepoint)s of the mapped projects'
        operational timepoints whose resolved data timepoint has no data
    """
    non_opr_filter = (
        f"""AND (op.project, (
                SELECT period FROM inputs_temporal AS t
                WHERE t.temporal_scenario_id = {subscenarios.TEMPORAL_SCENARIO_ID}
                AND t.subproblem_id = {subproblem}
                AND t.stage_id = {stage}
                AND t.timepoint = op.timepoint
            )) NOT IN (
                SELECT project, period FROM non_operational_periods
            )"""
        if has_non_opr_periods
        else ""
    )
    parts = []
    for (
        varies_weather,
        varies_hydro,
        map_id,
        weather_iter,
        hydro_iter,
    ) in iteration_configs:
        parts.append(f"""
            SELECT op.project AS project, op.timepoint AS timepoint,
                resolved_index.data_timepoint AS data_timepoint
            FROM project_operational_timepoints AS op
            JOIN resolved_index_{map_id} AS resolved_index
                ON resolved_index.timepoint = op.timepoint
            JOIN optype_projects AS prj ON prj.project = op.project
            WHERE op.project_portfolio_scenario_id =
                {subscenarios.PROJECT_PORTFOLIO_SCENARIO_ID}
            AND op.project_operational_chars_scenario_id =
                {subscenarios.PROJECT_OPERATIONAL_CHARS_SCENARIO_ID}
            AND op.temporal_scenario_id = {subscenarios.TEMPORAL_SCENARIO_ID}
            AND (op.project_specified_capacity_scenario_id =
                    {subscenarios.PROJECT_SPECIFIED_CAPACITY_SCENARIO_ID}
                OR op.project_new_cost_scenario_id =
                    {subscenarios.PROJECT_NEW_COST_SCENARIO_ID})
            AND op.subproblem_id = {subproblem}
            AND op.stage_id = {stage}
            AND prj.{map_column} = {map_id}
            AND (prj.project, prj.{subscenario_id_column}) IN (
                SELECT project, {subscenario_id_column}
                FROM iteration_config
                WHERE varies_by_weather_iteration = {varies_weather}
                AND varies_by_hydro_iteration = {varies_hydro}
            )
            {non_opr_filter}
            AND NOT EXISTS (
                SELECT 1 FROM {table}
                WHERE {table}.project = prj.project
                AND {table}.{subscenario_id_column} = prj.{subscenario_id_column}
                AND {table}.timepoint = resolved_index.data_timepoint
                AND weather_iteration = {weather_iter}
                AND hydro_iteration = {hydro_iter}
                {stage_subquery}
            )""")
    return "\nUNION\n".join(parts) + "\nORDER BY project, timepoint"


def mapped_timepoint_data_gaps_error(table, gaps):
    """
    :param gaps: (project, timepoint, data_timepoint)s without data
    :return: the error message
    """
    return (
        f"{table}: {len(gaps)} operational timepoint(s) of projects reading "
        f"their data through a timepoint map have no data at the data "
        f"timepoint the map points them to, e.g. (project, timepoint, "
        f"data_timepoint) {gaps[:5]}. Mapped timepoints don't read their "
        f"own data instead; with the calendar-hour map, e.g. a February 29 "
        f"timepoint reads the data at 229HH."
    )


def make_project_str(projects_list):
    project_str = "("
    list_len = len(projects_list)
    n = 1
    for prj in projects_list:
        project_str += f"{prj}"
        if n < list_len:
            project_str += ", "
        else:
            project_str += ")"
        n += 1

    return project_str


##


def validate_var_profiles(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
    op_type,
    table="inputs_project_variable_generator_profiles",
    subscenario_id_column="variable_generator_profile_scenario_id",
    data_column="cap_factor",
):
    """

    :param subscenarios:
    :param subproblem:
    :param stage:
    :param conn:
    :param op_type:
    :return:
    """
    map_data_gaps = []
    var_profiles = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        conn=conn,
        op_type=op_type,
        table=table,
        subscenario_id_column=subscenario_id_column,
        data_column=data_column,
        map_data_gaps_handler=map_data_gaps.extend,
    )

    # Convert input data into pandas DataFrame
    df = cursor_to_df(var_profiles)

    value_cols = [data_column]

    # Check for missing inputs
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table=table,
        severity="High",
        errors=validate_missing_inputs(df, value_cols, ["project", "timepoint"]),
    )

    # Check for mapped timepoints without data
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table=table,
        severity="High",
        errors=(
            [mapped_timepoint_data_gaps_error(table, map_data_gaps)]
            if map_data_gaps
            else []
        ),
    )

    # We now allow negative values and values > 1, so commenting this out
    # # Check for sign (should be percent fraction)
    # cap_factor_validation_error = write_validation_to_database(
    #     conn=conn,
    #     scenario_id=scenario_id,
    #     weather_iteration=weather_iteration,
    #     hydro_iteration=hydro_iteration,
    #     availability_iteration=availability_iteration,
    #     subproblem_id=subproblem,
    #     stage_id=stage,
    #     gridpath_module=__name__,
    #     db_table=table,
    #     severity="Low",
    #     errors=validate_values(df, [data_column], min=0, max=1),
    # )
    #
    # return cap_factor_validation_error


def load_hydro_opchars(
    data_portal,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
    projects,
):
    """
    Load hydro operational data from hydro-specific input files
    Determine subset of project-horizons in hydro budgets file

    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param op_type:
    :param projects:
    :return:
    """

    project_bt_horizons = list()
    avg = dict()
    min = dict()
    max = dict()

    # There is no file if none of the hydro projects are operational in the
    # subproblem's periods
    opchar_file = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        "hydro_conventional_horizon_params.tab",
    )
    opchar_columns = [
        "project",
        "balancing_type_project",
        "horizon",
        "average_power_fraction",
        "min_power_fraction",
        "max_power_fraction",
    ]
    prj_hor_opchar_df = (
        pd.read_csv(opchar_file, sep="\t", usecols=opchar_columns)
        if os.path.exists(opchar_file)
        else pd.DataFrame(columns=opchar_columns)
    )
    for row in zip(
        prj_hor_opchar_df["project"],
        prj_hor_opchar_df["balancing_type_project"],
        prj_hor_opchar_df["horizon"],
        prj_hor_opchar_df["average_power_fraction"],
        prj_hor_opchar_df["min_power_fraction"],
        prj_hor_opchar_df["max_power_fraction"],
    ):
        if row[0] in projects:
            project_bt_horizons.append((row[0], row[1], row[2]))
            avg[(row[0], row[1], row[2])] = float(row[3])
            min[(row[0], row[1], row[2])] = float(row[4])
            max[(row[0], row[1], row[2])] = float(row[5])

    # Load data
    data_portal.data()["{}_OPR_BT_HRZS".format(op_type.upper())] = {
        None: project_bt_horizons
    }
    data_portal.data()["{}_average_power_fraction".format(op_type)] = avg
    data_portal.data()["{}_min_power_fraction".format(op_type)] = min
    data_portal.data()["{}_max_power_fraction".format(op_type)] = max


def get_energy_budget_bt_by_prj(conn, subscenarios, op_type):
    """
    :return: dict of each *op_type* portfolio project's energy-budget
        balancing type (energy_budget_balancing_type if specified, else
        balancing_type_project)
    """
    c = conn.cursor()
    return dict(c.execute(f"""SELECT project,
            COALESCE(energy_budget_balancing_type, balancing_type_project)
            FROM inputs_project_operational_chars
            WHERE project_operational_chars_scenario_id =
            {subscenarios.PROJECT_OPERATIONAL_CHARS_SCENARIO_ID}
            AND operational_type = '{op_type}'
            AND project IN (
                SELECT project FROM inputs_project_portfolios
                WHERE project_portfolio_scenario_id =
                {subscenarios.PROJECT_PORTFOLIO_SCENARIO_ID}
            );""").fetchall())


def projects_without_bt_hrz_rows_error(projects, db_table):
    return (
        f"project(s) {projects}: no {db_table} rows for any horizon of "
        f"the temporal scenario (of the project's energy-budget balancing "
        f"type); the per-horizon parameters are required for every "
        f"operational timepoint and the model would fail to build. On the "
        f"built-in subproblem_period_month_* and subproblem_period_day_* "
        f"balancing types, rows may also be given per month of year "
        f"(horizon 1-12) or day of year (horizon month * 100 + day, 101-1231)."
    )


def get_projects_operational_in_subproblem(
    conn, subscenarios, subproblem, stage, op_type
):
    """
    :param subproblem: the subproblem ID in the database
    :param stage: the stage ID in the database
    :return: the *op_type* portfolio projects other than those that aren't
        operational in any of the subproblem's periods (see
        :code:`get_projects_not_operational_in_subproblem`)
    """
    return set(get_energy_budget_bt_by_prj(conn, subscenarios, op_type)) - (
        get_projects_not_operational_in_subproblem(
            conn=conn, subscenarios=subscenarios, subproblem=subproblem, stage=stage
        )
    )


def require_bt_hrz_rows_for_every_project(
    conn, subscenarios, subproblem, stage, op_type, db_table
):
    """
    :param subproblem: the subproblem directory name ("" if there is a single
        subproblem)
    :param stage: the stage directory name ("" if there is a single stage)
    :return: a check_rows function for write_tab_file_model_inputs that
        raises a ValueError if any *op_type* portfolio project operational in
        the subproblem has no (project, balancing type, horizon)-indexed rows
        (project in the first column), as the model would fail to build (the
        same check as validate_energy_budget_balancing_type_rows)
    """
    db_subproblem = 1 if subproblem == "" else int(subproblem)
    db_stage = 1 if stage == "" else int(stage)

    def check_rows(rows):
        projects = get_projects_operational_in_subproblem(
            conn, subscenarios, db_subproblem, db_stage, op_type
        )
        without_rows = sorted(projects - {row[0] for row in rows})
        if without_rows:
            raise ValueError(projects_without_bt_hrz_rows_error(without_rows, db_table))

    return check_rows


def validate_energy_budget_balancing_type_rows(
    conn,
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
    db_table,
    df,
):
    """
    Each *op_type* portfolio project's (balancing type, horizon)-indexed
    opchar rows in *df* (columns include project and balancing_type_project)
    must be for horizons of the project's energy-budget balancing type
    (energy_budget_balancing_type if specified, else balancing_type_project):
    rows for any other balancing type are never looked up by the per-horizon
    constraints. Every such project operational in the subproblem must also
    have at least one row for the temporal scenario's horizons (in this
    subproblem, stage, and iteration):
    the per-horizon parameters are looked up for each of the project's
    operational timepoints, so a project without rows fails at model
    construction (a KeyError), not here. Writes High-severity validation
    errors to the database. (That the balancing types exist in the temporal
    scenario is validated in gridpath.project.operations.)
    """
    budget_bt_by_prj = get_energy_budget_bt_by_prj(conn, subscenarios, op_type)
    mismatched = df[df["balancing_type_project"] != df["project"].map(budget_bt_by_prj)]
    errors = (
        [
            f"project(s) {sorted(mismatched['project'].unique())}: {db_table} "
            f"rows are specified for horizons of balancing type(s) "
            f"{sorted(mismatched['balancing_type_project'].unique())}, which "
            f"is not the project's energy-budget balancing type "
            f"(energy_budget_balancing_type if specified, else "
            f"balancing_type_project)."
        ]
        if not mismatched.empty
        else []
    )
    # Only rows for (balancing type, horizon)s of the temporal scenario are
    # returned, so this also catches rows that exist but are all for
    # horizons outside it (e.g. of an unknown balancing type)
    without_rows = sorted(
        get_projects_operational_in_subproblem(
            conn, subscenarios, subproblem, stage, op_type
        )
        - set(df["project"])
    )
    if without_rows:
        errors.append(projects_without_bt_hrz_rows_error(without_rows, db_table))
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table=db_table,
        severity="High",
        errors=errors,
    )


def validate_hydro_opchars(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
    op_type,
):
    """

    :param subscenarios:
    :param subproblem:
    :param stage:
    :param conn:
    :param op_type:
    :return:
    """

    hydro_chars = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        conn=conn,
        op_type=op_type,
        table="inputs_project_hydro_operational_chars",
        subscenario_id_column="hydro_operational_chars_scenario_id",
        data_column="average_power_fraction, min_power_fraction, max_power_fraction",
        opr_index_dict=BT_HRZ_INDEX_QUERY_PARAMS,
    )

    # Convert input data into pandas DataFrame
    df = cursor_to_df(hydro_chars)
    value_cols = ["min_power_fraction", "average_power_fraction", "max_power_fraction"]

    validate_energy_budget_balancing_type_rows(
        conn=conn,
        scenario_id=scenario_id,
        subscenarios=subscenarios,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type=op_type,
        db_table="inputs_project_hydro_operational_chars",
        df=df,
    )

    # Check for missing inputs
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_hydro_operational_chars",
        severity="High",
        errors=validate_missing_inputs(df, value_cols, ["project", "horizon"]),
    )

    # Check for sign (should be percent fraction)
    hydro_opchar_fraction_error = write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_hydro_operational_chars",
        severity="Low",
        errors=validate_values(df, value_cols, min=0, max=1),
    )

    # Check min <= avg <= sign
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_hydro_operational_chars",
        severity="Mid",
        errors=validate_column_monotonicity(
            df=df, cols=value_cols, idx_col=["project", "horizon"]
        ),
    )

    validate_hydro_reserves_max_power_fraction(
        scenario_id=scenario_id,
        subscenarios=subscenarios,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        conn=conn,
        op_type=op_type,
        hydro_chars_df=df,
    )

    return hydro_opchar_fraction_error


def validate_hydro_reserves_max_power_fraction(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
    op_type,
    hydro_chars_df,
):
    """
    Flag (Low) a reserves_max_power_fraction outside [0, 1] and one below
    the project's max_power_fraction in any horizon: power output plus upward
    reserves are then limited more tightly than power output alone would be
    under the horizon's max_power_fraction. Both are allowed, but likely
    unintended.

    :param hydro_chars_df: the project's hydro opchars (project, horizon,
        max_power_fraction, ...) as validated in validate_hydro_opchars
    """
    opchar_df = get_optype_inputs_from_db(scenario_id, subscenarios, conn, op_type)
    opchar_df = opchar_df[["project", "reserves_max_power_fraction"]].dropna()
    if opchar_df.empty:
        return

    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_operational_chars",
        severity="Low",
        errors=validate_values(opchar_df, "reserves_max_power_fraction", min=0, max=1),
    )

    merged = hydro_chars_df.merge(opchar_df, on="project")
    below = merged[merged["reserves_max_power_fraction"] < merged["max_power_fraction"]]
    errors = []
    if not below.empty:
        errors.append(
            "(project, horizon)(s) {}: reserves_max_power_fraction is below "
            "the max_power_fraction, so power output plus upward reserves "
            "are limited below the max_power_fraction.".format(
                sorted(set(zip(below["project"], below["horizon"].astype(int))))
            )
        )
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_operational_chars",
        severity="Low",
        errors=errors,
    )


def load_startup_chars(
    data_portal,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    op_type,
    projects,
):
    """

    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param op_type:
    :param projects:
    :return:
    """

    startup_chars_file = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        "startup_chars.tab",
    )

    if os.path.exists(startup_chars_file):
        df = pd.read_csv(startup_chars_file, sep="\t")

        # Note: the rank function requires at least one numeric input in the
        # down_time_cutoff_hours column (can't be all NULL/None).
        if len(df) > 0:
            df["startup_type_id"] = df.groupby("project")[
                "down_time_cutoff_hours"
            ].rank()

        startup_ramp_projects = set()
        startup_ramp_projects_types = list()
        down_time_cutoff_hours_dict = dict()
        startup_plus_ramp_up_rate_dict = dict()

        for i, row in df.iterrows():
            project = row["project"]
            startup_type_id = row["startup_type_id"]
            down_time_cutoff_hours = row["down_time_cutoff_hours"]
            startup_plus_ramp_up_rate = row["startup_plus_ramp_up_rate"]

            if (
                down_time_cutoff_hours != "."
                and startup_plus_ramp_up_rate != "."
                and project in projects
            ):
                startup_ramp_projects.add(project)
                startup_ramp_projects_types.append((project, startup_type_id))
                down_time_cutoff_hours_dict[(project, startup_type_id)] = float(
                    down_time_cutoff_hours
                )
                startup_plus_ramp_up_rate_dict[(project, startup_type_id)] = float(
                    startup_plus_ramp_up_rate
                )

        if startup_ramp_projects:
            data_portal.data()[
                "{}_down_time_cutoff_hours".format(op_type)
            ] = down_time_cutoff_hours_dict
            data_portal.data()[
                "{}_startup_plus_ramp_up_rate_by_st".format(op_type)
            ] = startup_plus_ramp_up_rate_dict


def check_for_tmps_to_link(scenario_directory, subproblem, stage):
    """
    :param scenario_directory: str
    :param subproblem: str
    :param stage: str
    :return:

    If there's a linked_subproblems_map CSV file, check which of the current
    subproblem TMPS we should export results for to link to the next
    subproblem and pass that; otherwise, pass empty list.
    """
    try:
        map_df = pd.read_csv(
            os.path.join(scenario_directory, "linked_subproblems_map.csv"), sep=","
        )

        # Figure out which timepoints we'll be linking to the next subproblem
        # Stages must match in the linked subproblems
        # These are subset of all TMPS in the current subproblem
        tmps_to_link_df = map_df.loc[
            (map_df["subproblem"] == int(subproblem))
            & (map_df["stage"] == (1 if stage == "" else int(stage)))
        ]
        tmps_to_link = tmps_to_link_df["timepoint"].tolist()
        tmp_linked_tmp_dict = tmps_to_link_df.set_index("timepoint")[
            "linked_timepoint"
        ].to_dict()

        return tmps_to_link, tmp_linked_tmp_dict
    except FileNotFoundError:
        return [], {}


def get_optype_inputs_from_db(scenario_id, subscenarios, conn, op_type):
    """

    :param subscenarios:
    :param conn:
    :param op_type:
    :return:
    """

    # TODO: consolidate this with what happens in projects.init so we only
    #  hard-code the list of project opchars once.
    #  Also remove min/max duration since not really an opchar?
    cols = [
        "project",
        "variable_om_cost_per_mwh",
        "operational_type",
        "min_stable_level_fraction",
        "unit_size_mw",
        "startup_cost_per_mw",
        "shutdown_cost_per_mw",
        "startup_fuel_mmbtu_per_mw",
        "startup_plus_ramp_up_rate",
        "shutdown_plus_ramp_down_rate",
        "ramp_up_when_on_rate",
        "ramp_down_when_on_rate",
        "min_up_time_hours, min_down_time_hours",
        "allow_startup_shutdown_power",
        "storage_efficiency",
        "charging_efficiency",
        "discharging_efficiency",
        "charging_capacity_multiplier",
        "discharging_capacity_multiplier",
        "minimum_duration_hours",
        "maximum_duration_hours",
        "max_losses_in_hrz_frac_stor_energy_capacity",
        "aux_consumption_frac_capacity",
        "aux_consumption_frac_power",
        "cap_factor_default",
        "powerunithour_per_fuelunit",
        "partial_availability_threshold",
        "powerhouse",
        "generator_efficiency",
        "linked_load_component",
        "efficiency_factor",
        "energy_requirement_factor",
        "losses_factor_in_energy_target",
        "losses_factor_curtailment",
        "upward_reserves_to_soc_depletion",
        "reserves_setpoint_duration_hours",
        "energy_budget_balancing_type",
        "market",
        "dispatch_at_equal_cost",
        "reserves_max_power_fraction",
    ]

    sql = """SELECT {}
        FROM inputs_project_portfolios
        INNER JOIN
        inputs_project_operational_chars
        USING (project)
        WHERE project_portfolio_scenario_id = {}
        AND project_operational_chars_scenario_id = {}
        AND operational_type = '{}';
        """.format(
        ",".join(cols),
        subscenarios.PROJECT_PORTFOLIO_SCENARIO_ID,
        subscenarios.PROJECT_OPERATIONAL_CHARS_SCENARIO_ID,
        op_type,
    )

    df = pd.read_sql(sql, conn)

    return df


def validate_opchars(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
    op_type,
):
    """

    :param subscenarios:
    :param subproblem:
    :param stage:
    :param conn:
    :param op_type:
    :return:
    """

    # TODO: deal with fuel and variable O&M column, which are nor optional nor
    #  required for any?

    # Get the opchar inputs for this operational type
    df = get_optype_inputs_from_db(scenario_id, subscenarios, conn, op_type)

    # Get the required, optional, and other columns with their types
    (
        required_columns_types,
        optional_columns_types,
        other_columns_types,
    ) = get_optype_param_requirements(op_type=op_type)
    req_cols = required_columns_types.keys()
    na_cols = other_columns_types.keys()

    # Check that required inputs are present
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_operational_chars",
        severity="High",
        errors=validate_req_cols(df, req_cols, True, op_type),
    )

    # Check that other (not required or optional) inputs are not present
    write_validation_to_database(
        conn=conn,
        scenario_id=scenario_id,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem_id=subproblem,
        stage_id=stage,
        gridpath_module=__name__,
        db_table="inputs_project_operational_chars",
        severity="Low",
        errors=validate_req_cols(df, na_cols, False, op_type),
    )

    # TODO: do data-type and numeric non-negativity checking here rather than
    #  in project.init?

    # Return the opchar df (sometimes used for further validations)
    return df


# The operational types whose scheduled curtailment goes into
# results_project_curtailment_variable_periodagg
VARIABLE_CURTAILMENT_OPERATIONAL_TYPES = ("gen_var", "gen_var_stor_hyb")


def aggregate_variable_curtailment(db, c, scenario_id, quiet):
    """
    Aggregate the scheduled curtailment of all variable operational types
    by iteration, subproblem, stage, timepoint, and load zone. The types
    share the aggregate table (which has no operational type column), so
    they are aggregated together; each type's module calls this, and the
    result does not depend on how many times it runs.
    :param db:
    :param c:
    :param scenario_id:
    :param quiet:
    :return:
    """
    if not quiet:
        print("aggregate variable curtailment")

    del_sql = """
        DELETE FROM results_project_curtailment_variable_periodagg
        WHERE scenario_id = ?;
        """
    spin_on_database_lock(
        conn=db, cursor=c, sql=del_sql, data=(scenario_id,), many=False
    )

    op_types = ", ".join("?" for _ in VARIABLE_CURTAILMENT_OPERATIONAL_TYPES)
    insert_sql = f"""
        INSERT INTO results_project_curtailment_variable_periodagg
        (scenario_id, weather_iteration, hydro_iteration, availability_iteration,
        subproblem_id, stage_id, period, timepoint,
        timepoint_weight, number_of_hours_in_timepoint, month, hour_of_day,
        load_zone, scheduled_curtailment_mw)
        SELECT
        scenario_id, weather_iteration, hydro_iteration, availability_iteration,
        subproblem_id, stage_id, period, timepoint,
        timepoint_weight, number_of_hours_in_timepoint, month, hour_of_day,
        load_zone, scheduled_curtailment_mw
        FROM (
            SELECT scenario_id, weather_iteration, hydro_iteration,
            availability_iteration, subproblem_id, stage_id, period,
            timepoint, timepoint_weight, number_of_hours_in_timepoint,
            load_zone,
            SUM(scheduled_curtailment_mw) AS scheduled_curtailment_mw
            FROM results_project_timepoint
            WHERE scenario_id = ?
            AND operational_type IN ({op_types})
            GROUP BY scenario_id, weather_iteration, hydro_iteration,
            availability_iteration, subproblem_id, stage_id, timepoint,
            load_zone
        ) as agg_curtailment_tbl
        JOIN (
            SELECT subproblem_id, stage_id, timepoint, month, hour_of_day
            FROM inputs_temporal
            WHERE temporal_scenario_id = (
                SELECT temporal_scenario_id
                FROM scenarios
                WHERE scenario_id = ?
                )
        ) as tmp_info_tbl
        USING (subproblem_id, stage_id, timepoint)
        ORDER BY subproblem_id, stage_id, load_zone, timepoint;"""

    spin_on_database_lock(
        conn=db,
        cursor=c,
        sql=insert_sql,
        data=(scenario_id, *VARIABLE_CURTAILMENT_OPERATIONAL_TYPES, scenario_id),
        many=False,
    )
