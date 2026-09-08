# Copyright 2016-2023 Blue Marble Analytics LLC.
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

from pyomo.environ import value
import csv
import os.path
import pandas as pd


# TODO: use this in capacity and operational type project subset
#  determinations
def determine_project_subset(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    column,
    type,
    prj_or_tx,
):
    """
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param column:
    :param type:
    :return:

    """

    project_subset = list()

    dynamic_components = pd.read_csv(
        os.path.join(
            scenario_directory,
            weather_iteration,
            hydro_iteration,
            availability_iteration,
            subproblem,
            stage,
            "inputs",
            "{}s.tab".format(prj_or_tx),
        ),
        sep="\t",
        usecols=[prj_or_tx, column],
    )

    for row in zip(dynamic_components[prj_or_tx], dynamic_components[column]):
        if row[1] == type:
            project_subset.append(row[0])

    return project_subset


def check_if_first_timepoint(mod, tmp, balancing_type):
    return tmp == mod.first_hrz_tmp[balancing_type, mod.horizon[tmp, balancing_type]]


def check_if_last_timepoint(mod, tmp, balancing_type):
    return tmp == mod.last_hrz_tmp[balancing_type, mod.horizon[tmp, balancing_type]]


def check_boundary_type(mod, tmp, balancing_type, boundary_type):
    return (
        mod.boundary[balancing_type, mod.horizon[tmp, balancing_type]] == boundary_type
    )


def check_if_boundary_type_and_first_timepoint(mod, tmp, balancing_type, boundary_type):
    if check_if_first_timepoint(
        mod=mod, tmp=tmp, balancing_type=balancing_type
    ) and check_boundary_type(
        mod=mod, tmp=tmp, balancing_type=balancing_type, boundary_type=boundary_type
    ):
        return True
    else:
        return False


def check_if_boundary_type_and_last_timepoint(mod, tmp, balancing_type, boundary_type):
    if check_if_last_timepoint(
        mod=mod, tmp=tmp, balancing_type=balancing_type
    ) and check_boundary_type(
        mod=mod, tmp=tmp, balancing_type=balancing_type, boundary_type=boundary_type
    ):
        return True
    else:
        return False


def get_column_row_value(header, column_name, row):
    """
    :param header: list; the CSV file header (list of column names)
    :param column_name: string; the column name we're looking for
    :param row: list; the values in the current row
    :return:

    Check if the header contains the column_name; if not, return None for
    the value for this column_name in this row; if it does, get the right
    value from the value based on the column_name index in the header.
    """
    try:
        column_index = header.index(column_name)
    except ValueError:
        column_index = None

    row_column_value = None if column_index is None else row[column_index]

    return row_column_value


def append_to_input_file(
    inputs_directory, input_file, query_results, index_n_columns, new_column_names
):
    """

    :param inputs_directory:
    :param input_file:
    :param query_results:
    :param new_column_names:
    :return:
    """

    # Make a dictionary by project for easy access
    dict_by_project = dict()
    for row in query_results:
        indx = tuple(row[:index_n_columns])
        indx_char = row[index_n_columns:]
        # Assign values for each project key
        # Replace None values with "." to feed into Pyomo
        dict_by_project[indx] = ["." if x is None else x for x in indx_char]

    # Open the projects file

    with open(os.path.join(inputs_directory, input_file), "r") as f_in:
        # Read in the file
        reader = csv.reader(f_in, delimiter="\t", lineterminator="\n")

        # We'll be changing each row of the reader and adding the updated
        # row to this list
        new_rows = list()

        # First, add the new items to the header and append the updated
        # header to the new_rows list
        header = next(reader)
        for h in new_column_names:
            header.append(h)
        new_rows.append(header)

        # Next, append the new values to the row for each project and add
        # the updated row to the new_rows list
        for row in reader:
            indx = tuple(row[:index_n_columns])
            # If the project is in the dictionary keys, add the values from
            # the dictionary to the project row and append the updated row
            # to the new_rows list
            if indx in list(dict_by_project.keys()):
                for char in dict_by_project[indx]:
                    row.append(char)
                new_rows.append(row)
            # If project is not in the dictionary keys, fill the row with
            # "." to feed empty values into Pyomo and append the updated row
            # to the new_rows list
            else:
                for h in new_column_names:
                    row.append(".")
                new_rows.append(row)

    # Now that we have updated all our rows, overwrite the previous
    # projects.tab file
    with open(os.path.join(inputs_directory, input_file), "w", newline="") as f_out:
        writer = csv.writer(f_out, delimiter="\t", lineterminator="\n")
        writer.writerows(new_rows)


def determine_future_timepoint(
    mod, dep_tmp, time_from_dep_tmp, balancing_type, keep_tmps=False
):
    """
    USER WARNING: timepoint durations longer than the travel time may create
    issues. You could also see issues if timepoints don't receive any flows
    because of short durations. This functionality is new and not yet
    extensively tested, so proceed with caution.

    Walk forward from dep_tmp along the horizons of *balancing_type* until
    time_from_dep_tmp hours have elapsed; return the arrival timepoint (or,
    with keep_tmps, every timepoint passed through). Shared by the water
    system's link travel times / flow ramp limits (with the water system's
    balancing type) and the gen_hydro windowed ramp limits (with the
    project's balancing type).

    The result depends only on the arguments (not on which link or project
    is asking), so it is cached on the model instance: entities sharing a
    window length would otherwise redo the same walk through the timepoints
    for every (entity, timepoint) pair.
    """
    cache = getattr(mod, "_gridpath_future_tmp_cache", None)
    if cache is None:
        cache = {}
        setattr(mod, "_gridpath_future_tmp_cache", cache)
    # The water system passes its balancing type as a scalar Param
    balancing_type = value(balancing_type)
    cache_key = (dep_tmp, time_from_dep_tmp, balancing_type, keep_tmps)
    if cache_key in cache:
        return cache[cache_key]

    dep_to_arr_tmps_list = []
    # If travel time is less than the hours in the departure timepoint,
    # balancing happens within the departure timepoint
    if time_from_dep_tmp < mod.hrs_in_tmp[dep_tmp]:
        arr_tmp = dep_tmp
        if keep_tmps:
            dep_to_arr_tmps_list.append(arr_tmp)
    # If this is the last timepoint of a linear horizon, there are no
    # timepoints to check and we'll return 'tmp_outside_horizon'
    elif check_if_boundary_type_and_last_timepoint(
        mod=mod,
        tmp=dep_tmp,
        balancing_type=balancing_type,
        boundary_type="linear",
    ):
        arr_tmp = "tmp_outside_horizon"
        if keep_tmps:
            dep_to_arr_tmps_list.append(arr_tmp)
    elif check_if_boundary_type_and_last_timepoint(
        mod=mod,
        tmp=dep_tmp,
        balancing_type=balancing_type,
        boundary_type="linked",
    ):
        # TODO: add linked
        arr_tmp = None
    else:
        # Otherwise, we check the following timepoints
        # First we'll check the next timepoint of the starting timepoint and
        # start with the duration of the starting timepoint
        arr_tmp = mod.next_tmp[dep_tmp, balancing_type]
        dep_to_arr_tmps_list.append(arr_tmp)
        hours_from_departure_tmp = mod.hrs_in_tmp[dep_tmp]
        while hours_from_departure_tmp < time_from_dep_tmp:
            # If we haven't exceeded the travel time yet, we move on to the next tmp
            # In a 'linear' horizon setting, once we reach the last
            # timepoint of the horizon, we set the arrival timepoint to
            # "tmp_outside_horizon" and break out of the loop
            if check_if_boundary_type_and_last_timepoint(
                mod=mod,
                tmp=arr_tmp,
                balancing_type=balancing_type,
                boundary_type="linear",
            ):
                arr_tmp = "tmp_outside_horizon"
                if keep_tmps:
                    dep_to_arr_tmps_list.append(arr_tmp)
                break
            # In a 'circular' horizon setting, once we loop back to the
            # departure timepoint again, we break out of the loop since there
            # are no more timepoints to consider (we have already checked all
            # horizon timepoints)
            elif (
                check_boundary_type(
                    mod=mod,
                    tmp=dep_tmp,
                    balancing_type=balancing_type,
                    boundary_type="circular",
                )
                and arr_tmp == dep_tmp
            ):
                arr_tmp = "tmp_outside_horizon"
                if keep_tmps:
                    dep_to_arr_tmps_list.append(arr_tmp)
                break
            # TODO: only allow the first horizon of a subproblem to have
            #  linked timepoints
            # In a 'linked' horizon setting, once we reach the first
            # timepoint of the horizon, we'll start adding the linked
            # timepoints until we reach the target min time
            elif check_if_boundary_type_and_last_timepoint(
                mod=mod,
                tmp=arr_tmp,
                balancing_type=balancing_type,
                boundary_type="linked",
            ):
                # TODO: add linked
                arr_tmp = None
                break
            # Otherwise, we move on to the next timepoint and will add that
            # timepoint's duration to hours_from_departure_tmp
            else:
                hours_from_departure_tmp += mod.hrs_in_tmp[arr_tmp]
                arr_tmp = mod.next_tmp[arr_tmp, balancing_type]
                if keep_tmps:
                    dep_to_arr_tmps_list.append(arr_tmp)
    result = dep_to_arr_tmps_list if keep_tmps else arr_tmp
    cache[cache_key] = result

    return result
