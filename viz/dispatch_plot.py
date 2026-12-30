# Copyright 2016-2025 Blue Marble Analytics LLC.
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
Make results dispatch plot for a specified zone/stage/set of timepoints
"""

# TODO: adjust x-axis for timepoint duration? (assumes 1h now) - could
#  use timestamp from inputs_temporal instead and create x-axis automatically
#  using built-in datestime libraries?
# TODO: create a database table with technologies and colors for each tech
#   note: currently technology more narrowly defined than tech color (latter
#   includes curtailment etc.)
# TODO: okay to default stage to 1 for cases with only one stage? Need to
#   make sure this is aligned with SQL tables (default value for column)
#   and data validation


from argparse import ArgumentParser
from bokeh.models import ColumnDataSource, Legend, NumeralTickFormatter
from bokeh.plotting import figure
from bokeh.models.tools import HoverTool
from bokeh.embed import json_item
from bokeh.palettes import cividis

import pandas as pd
import sys

# GridPath modules
from db.common_functions import connect_to_database
from gridpath.auxiliary.db_interface import get_scenario_id_and_name
from viz.common_functions import (
    show_hide_legend,
    show_plot,
    get_parent_parser,
    get_tech_colors,
    get_tech_plotting_order,
    get_unit,
)

DEFAULT_BATCH_SIZE = 1000


def _validate_batch_size(batch_size):
    """
    Validate that batch_size is a positive integer.
    """
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or batch_size < 1
    ):
        raise ValueError("batch_size must be a positive integer.")


def create_parser():
    parser = ArgumentParser(add_help=True, parents=[get_parent_parser()])
    parser.add_argument(
        "--scenario_id",
        help="The scenario ID. Required if " "no --scenario is specified.",
    )
    parser.add_argument(
        "--scenario",
        help="The scenario name. Required if " "no --scenario_id is specified.",
    )
    parser.add_argument(
        "--load_zone",
        required=True,
        type=str,
        help="The name of the load zone. Required.",
    )
    parser.add_argument(
        "--starting_tmp",
        default=None,
        type=int,
        help="The starting timepoint. Defaults to None (" "first timepoint)",
    )
    parser.add_argument(
        "--ending_tmp",
        default=None,
        type=int,
        help="The ending timepoint. Defaults to None (" "last timepoint)",
    )
    parser.add_argument(
        "--stage", default=1, type=int, help="The stage ID. Defaults to 1."
    )
    parser.add_argument(
        "--weather_iteration", default=0, type=int, help="Defaults to 0."
    )
    parser.add_argument("--hydro_iteration", default=0, type=int, help="Defaults to 0.")
    parser.add_argument(
        "--availability_iteration", default=0, type=int, help="Defaults to 0."
    )
    parser.add_argument(
        "--batch_size",
        default=DEFAULT_BATCH_SIZE,
        type=int,
        help=(
            "Maximum number of timepoints per database query batch. "
            f"Defaults to {DEFAULT_BATCH_SIZE}."
        ),
    )

    return parser


def parse_arguments(arguments):
    """

    :return:
    """
    parser = create_parser()
    parsed_arguments = parser.parse_args(args=arguments)

    if parsed_arguments.batch_size < 1:
        parser.error("--batch_size must be at least 1.")

    return parsed_arguments


def get_timepoints(conn, scenario_id, starting_tmp=None, ending_tmp=None, stage_id=1):
    """
    Note: assumes timepoints are ordered!
    :param conn:
    :param scenario_id:
    :param starting_tmp:
    :param ending_tmp:
    :param stage_id:
    :return:
    """

    if starting_tmp is None:
        start_query = ""
    else:
        start_query = "AND timepoint >= {}".format(starting_tmp)

    if ending_tmp is None:
        end_query = ""
    else:
        end_query = "AND timepoint <= {}".format(ending_tmp)

    query = """SELECT timepoint
        FROM inputs_temporal
        INNER JOIN
        (SELECT temporal_scenario_id FROM scenarios WHERE scenario_id = {})
        USING (temporal_scenario_id)
        WHERE stage_id = {}
        {}
        {}
        ;""".format(scenario_id, stage_id, start_query, end_query)

    tmps = [i[0] for i in conn.execute(query).fetchall()]

    return tmps


def _batch_query_with_timepoints(
    query_template, conn, timepoints, batch_size=DEFAULT_BATCH_SIZE
):
    """
    Helper function to batch large timepoint queries to avoid SQLite limit.
    Splits timepoints into batches and concatenates results.

    :param query_template: Query template that accepts a timepoints_str placeholder
    :param conn: Database connection
    :param timepoints: List of all timepoints
    :param batch_size: Max number of timepoints per query
    :return: Concatenated DataFrame or list of results
    """
    _validate_batch_size(batch_size)
    all_dfs = []

    for i in range(0, len(timepoints), batch_size):
        batch = timepoints[i : i + batch_size]
        timepoints_str = ",".join(["?"] * len(batch))
        query = query_template.format(timepoints_str=timepoints_str)
        df = pd.read_sql(query, conn, params=batch)
        if not df.empty:
            all_dfs.append(df)

    if all_dfs:
        return pd.concat(all_dfs, ignore_index=True)
    else:
        return pd.DataFrame()


def get_power_by_tech_results(
    conn,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """
    Get results for power by technology for a given load_zone and set of
    points.
    :param conn:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """

    # Power by technology with batching to handle large timepoint lists
    query_template = f"""SELECT timepoint, technology, power_mw
        FROM results_project_dispatch_by_technology
        WHERE scenario_id = {scenario_id}
        AND load_zone = '{load_zone}'
        AND weather_iteration = {weather_iteration}
        AND hydro_iteration = {hydro_iteration}
        AND availability_iteration = {availability_iteration}
        AND stage_id = {stage}
        AND timepoint IN ({{timepoints_str}})
        ;"""

    df = _batch_query_with_timepoints(
        query_template, conn, timepoints, batch_size=batch_size
    )
    if not df.empty:
        df = df.pivot(index="timepoint", columns="technology")["power_mw"]
        return df
    # If the dataframe was empty, we still need to send the timepoint index
    # downstream
    else:
        index_only_df = pd.DataFrame(index=timepoints)
        return index_only_df


def _batch_execute_query(
    query_template, cursor, timepoints, batch_size=DEFAULT_BATCH_SIZE
):
    """
    Helper function to batch large timepoint queries to avoid SQLite limit.
    Splits timepoints into batches and concatenates results.

    :param query_template: Query template that accepts a timepoints_str placeholder
    :param cursor: Database cursor
    :param timepoints: List of all timepoints
    :param batch_size: Max number of timepoints per query
    :return: List of concatenated results
    """
    _validate_batch_size(batch_size)
    all_results = []

    for i in range(0, len(timepoints), batch_size):
        batch = timepoints[i : i + batch_size]
        timepoints_str = ",".join(["?"] * len(batch))
        query = query_template.format(timepoints_str=timepoints_str)
        results = cursor.execute(query, batch).fetchall()
        all_results.extend(results)

    return all_results


def get_variable_curtailment_results(
    c,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """
    Get variable generator curtailment for a given load_zone and set of
    timepoints.
    :param c:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """
    query_template = f"""SELECT scheduled_curtailment_mw
            FROM results_project_curtailment_variable_periodagg
            WHERE scenario_id = {scenario_id}
            AND load_zone = '{load_zone}'
            AND weather_iteration = {weather_iteration}
            AND hydro_iteration = {hydro_iteration}
            AND availability_iteration = {availability_iteration}
            AND stage_id = {stage}
            AND timepoint IN ({{timepoints_str}})
            ;"""

    results = _batch_execute_query(query_template, c, timepoints, batch_size=batch_size)
    curtailment = [i[0] for i in results]

    return curtailment


def get_hydro_curtailment_results(
    c,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """
    Get conventional hydro curtailment for a given load_zone and set of
    timepoints.
    :param c:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """
    query_template = f"""SELECT scheduled_curtailment_mw
            FROM results_project_curtailment_hydro_periodagg
            WHERE scenario_id = {scenario_id}
            AND load_zone = '{load_zone}'
            AND weather_iteration = {weather_iteration}
            AND hydro_iteration = {hydro_iteration}
            AND availability_iteration = {availability_iteration}
            AND stage_id = {stage}
            AND timepoint IN ({{timepoints_str}})
            ;"""

    results = _batch_execute_query(query_template, c, timepoints, batch_size=batch_size)
    curtailment = [i[0] for i in results]

    return curtailment


def get_imports_exports_results(
    c,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """
    Get imports/exports results for a given load_zone and set of timepoints.
    :param c:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """
    query_template = f"""SELECT net_imports_mw
        FROM results_system_load_zone_timepoint
        WHERE scenario_id = {scenario_id}
        AND load_zone = '{load_zone}'
        AND weather_iteration = {weather_iteration}
        AND hydro_iteration = {hydro_iteration}
        AND availability_iteration = {availability_iteration}
        AND stage_id = {stage}
        AND timepoint IN ({{timepoints_str}})
        ;"""

    net_imports = _batch_execute_query(
        query_template, c, timepoints, batch_size=batch_size
    )

    # None values should only happen if the transmission feature was not
    # included
    imports = [0 if i[0] is None else i[0] if i[0] > 0 else 0 for i in net_imports]
    exports = [0 if e[0] is None else -e[0] if e[0] < 0 else 0 for e in net_imports]

    return imports, exports


def get_market_participation_results(
    c,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """
    Get market participation results for a given load_zone and set of timepoints.
    :param c:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """
    query_template = f"""SELECT net_market_purchases_mw
        FROM results_system_load_zone_timepoint
        WHERE scenario_id = {scenario_id}
            AND load_zone = '{load_zone}'
            AND weather_iteration = {weather_iteration}
            AND hydro_iteration = {hydro_iteration}
            AND availability_iteration = {availability_iteration}
            AND stage_id = {stage}
            AND timepoint IN ({{timepoints_str}})
            ;"""

    market_participation = _batch_execute_query(
        query_template, c, timepoints, batch_size=batch_size
    )

    sales = []
    purchases = []
    for i in market_participation:
        if i[0] is None:  # markets feature not included
            sales.append(0)
            purchases.append(0)
        else:
            if i[0] < 0:
                sales.append(-i[0])
                purchases.append(0)
            elif i[0] > 0:
                sales.append(0)
                purchases.append(i[0])
            else:
                sales.append(0)
                purchases.append(0)

    return sales, purchases


def get_load(
    c,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    stage,
    timepoints,
    batch_size=DEFAULT_BATCH_SIZE,
):
    """

    :param c:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param stage:
    :param timepoints:
    :param batch_size: Max number of timepoints per query
    :return:
    """

    query_template = f"""SELECT static_load_mw, unserved_energy_mw
        FROM results_system_load_zone_timepoint
        WHERE scenario_id = {scenario_id}
        AND load_zone = '{load_zone}'
        AND weather_iteration = {weather_iteration}
        AND hydro_iteration = {hydro_iteration}
        AND availability_iteration = {availability_iteration}
        AND stage_id = {stage}
        AND timepoint IN ({{timepoints_str}})
        ;"""

    load_balance = _batch_execute_query(
        query_template, c, timepoints, batch_size=batch_size
    )

    load = [i[0] for i in load_balance]
    unserved_energy = [i[1] for i in load_balance]

    return load, unserved_energy


def get_plotting_data(
    conn,
    scenario_id,
    load_zone,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    starting_tmp,
    ending_tmp,
    stage,
    batch_size=DEFAULT_BATCH_SIZE,
    **kwargs,
):
    """
    Get the dispatch data by timepoint and technology for a given
    scenario/load_zone/set of timepoints/stage.

    **kwargs needed, so that an error isn't thrown when calling this
    function with extra arguments from the UI.

    :param conn:
    :param scenario_id:
    :param load_zone:
    :param weather_iteration:
    :param hydro_iteration:
    :param availability_iteration:
    :param starting_tmp:
    :param ending_tmp:
    :param stage:
    :param batch_size: Max number of timepoints per query
    :return:
    """
    _validate_batch_size(batch_size)

    c = conn.cursor()

    # Get the relevant timepoints
    timepoints = get_timepoints(conn, scenario_id, starting_tmp, ending_tmp, stage)

    # Get dispatch by technology
    # TODO: Let tech order depend on specified order in database table.
    #  Storage might be tricky because we manipulate it!
    df = get_power_by_tech_results(
        conn=conn,
        scenario_id=scenario_id,
        load_zone=load_zone,
        stage=stage,
        timepoints=timepoints,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        batch_size=batch_size,
    )

    # Add x axis
    # TODO: assumes hourly timepoints for now, make it flexible instead
    df["x"] = range(0, len(df))

    # Split storage into charging and discharging and aggregate storage charging
    # Assume any dispatch that is negative is storage charging
    # TODO: this doesn't work if there are other negative dispatch values (
    #  e.g., negative capacity factors for certain technologies)
    df["Storage_Charging"] = 0
    stor_techs = df.columns[(df < 0).any()]
    # stor_techs = ["Battery"]
    for tech in stor_techs:
        df["Storage_Charging"] += -df[tech].clip(upper=0)
        df[tech] = df[tech].clip(lower=0)

    # df["Flex_Load_Charging"] = 0
    # flex_load_techs = ["Flexible_Load"]
    # for tech in flex_load_techs:
    #     df["Flex_Load_Charging"] += -df[tech].clip(upper=0)
    #     df[tech] = df[tech].clip(lower=0)

    # Add variable curtailment (if any)
    curtailment_variable = get_variable_curtailment_results(
        c=c,
        scenario_id=scenario_id,
        load_zone=load_zone,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        stage=stage,
        timepoints=timepoints,
        batch_size=batch_size,
    )
    if curtailment_variable:
        df["Curtailment_Variable"] = curtailment_variable

    # Add hydro curtailment (if any)
    curtailment_hydro = get_hydro_curtailment_results(
        c=c,
        scenario_id=scenario_id,
        load_zone=load_zone,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        stage=stage,
        timepoints=timepoints,
        batch_size=batch_size,
    )
    if curtailment_hydro:
        df["Curtailment_Hydro"] = curtailment_hydro

    # Add imports and exports (if any)
    imports, exports = get_imports_exports_results(
        c=c,
        scenario_id=scenario_id,
        load_zone=load_zone,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        stage=stage,
        timepoints=timepoints,
        batch_size=batch_size,
    )
    if imports:
        df["Imports"] = imports
    if exports:
        df["Exports"] = exports

    # Add market participation (if any)
    market_sales, market_purchases = get_market_participation_results(
        c=c,
        scenario_id=scenario_id,
        load_zone=load_zone,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        stage=stage,
        timepoints=timepoints,
        batch_size=batch_size,
    )
    if market_sales:
        df["Market_Sales"] = market_sales
    if market_purchases:
        df["Market_Purchases"] = market_purchases

    # Add load
    load_balance = get_load(
        c=c,
        scenario_id=scenario_id,
        load_zone=load_zone,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        stage=stage,
        timepoints=timepoints,
        batch_size=batch_size,
    )

    df["Load"] = load_balance[0]
    df["Unserved_Energy"] = load_balance[1]

    # Dataframe for testing without database
    # df = pd.DataFrame(
    #     data={
    #         "unspecified": range(10),
    #         "Nuclear": range(10),
    #         "Coal": range(10),
    #         "CHP": range(10),
    #         "Geothermal": range(10),
    #         "Biomass": range(10),
    #         "Small_Hydro": range(10),
    #         "Steam": range(10),
    #         "CCGT": range(10),
    #         "Hydro": range(10),
    #         "Imports": range(10),
    #         "Peaker": range(10),
    #         "Wind": range(10),
    #         "Solar_BTM": range(10),
    #         "Solar": range(10),
    #         "Pumped_Storage": range(10),
    #         "Battery": range(10),
    #         "Curtailment_Variable": range(10),
    #         "Curtailment_Hydro": range(10),
    #         "x": range(10),
    #         "Load": range(10),
    #         "Exports": range(10),
    #         "Pumped_Storage_Charging": [-5] * 10,
    #         "Battery_Charging": [-10] * 10
    #     }
    # )

    return df


def create_plot(
    df, title, power_unit, tech_colors={}, tech_plotting_order={}, ylimit=None
):
    """

    :param df:
    :param title: string, plot title
    :param power_unit: string, the unit of power used in the database/model
    :param tech_colors: optional dict that maps technologies to colors.
        Technologies without a specified color map will use a default palette
    :param tech_plotting_order: optional dict that maps technologies to their
        plotting order in the stacked bar/area chart.
    :param ylimit: float/int, upper limit of y-axis; optional
    :return:
    """

    # Re-arrange df according to plotting order
    for col in df.columns:
        if col not in tech_plotting_order:
            tech_plotting_order[col] = max(tech_plotting_order.values()) + 1
    df = df.reindex(sorted(df.columns, key=lambda x: tech_plotting_order[x]), axis=1)

    # Set up data source
    source = ColumnDataSource(data=df)

    # Determine column types for plotting, legend and colors
    # Order of stacked_cols will define order of stacked areas in chart
    all_cols = list(df.columns)
    x_col = "x"
    # We'll need to remove the following from the stacked columns (will be
    # treated as lines instead)
    # Note: the order of this list determines the order of the 'Load + ...'
    # lines
    items_treated_as_load_plus_lines = [
        # "Flex_Load_Charging",
        "Storage_Charging",
        "Exports",
        "Market_Sales",
    ]
    line_cols_storage_sum_track = [
        "Load",
    ] + items_treated_as_load_plus_lines
    stacked_cols = [
        c for c in all_cols if c not in line_cols_storage_sum_track + [x_col]
    ]

    # Set up color scheme. Use cividis palette for unspecified colors
    unspecified_columns = [c for c in stacked_cols if c not in tech_colors.keys()]
    unspecified_tech_colors = dict(
        zip(unspecified_columns, cividis(len(unspecified_columns)))
    )
    colors = []
    for tech in stacked_cols:
        if tech in tech_colors:
            colors.append(tech_colors[tech])
        else:
            colors.append(unspecified_tech_colors[tech])

    # Set up the figure
    plot = figure(
        min_width=1200,
        min_height=500,
        tools=["pan", "reset", "zoom_in", "zoom_out", "save", "help"],
        title=title,
        # sizing_mode="scale_both"
    )

    # Add stacked area chart to plot
    area_renderers = plot.vbar_stack(
        stackers=stacked_cols,
        x=x_col,
        source=source,
        color=colors,
        width=1,
    )
    # Note: can easily change vbar_stack to varea_stack by replacing the plot
    # function and removing the width argument. However, hovertools don't work
    # with varea_stack.

    # Add load line chart to plot
    load_renderer = plot.line(
        x=df[x_col], y=df["Load"], line_color="black", line_width=2, name="Load"
    )

    # Keep track of legend items and load renderers
    legend_items = [
        (x, [area_renderers[i]]) for i, x in enumerate(stacked_cols) if df[x].mean() > 0
    ] + [("Load", [load_renderer])]
    load_renderers = [load_renderer]

    # Add 'Load + ...' lines
    active_items = []
    for i in items_treated_as_load_plus_lines:
        if i not in df.columns:
            inactive = True
        else:
            inactive = (df[i] == 0).all()
        if not inactive:
            active_items.append(i)

    previously_processed_items = []
    for active_item in active_items:
        line_cols_storage_sum_track = (
            ["Load"] + previously_processed_items + [active_item]
        )
        # Add export line to plot
        label = " + ".join(str(x) for x in line_cols_storage_sum_track)
        exports_renderer = plot.line(
            x=df[x_col],
            y=df[line_cols_storage_sum_track].sum(axis=1),
            line_color="black",
            line_width=len(line_cols_storage_sum_track),
            line_dash=(
                "dashed" if (len(line_cols_storage_sum_track) % 2) == 0 else "dotted"
            ),
            name=label,
        )
        legend_items.append((label, [exports_renderer]))
        load_renderers.append(exports_renderer)

        previously_processed_items += [active_item]

    # Add Legend
    legend = Legend(items=legend_items)
    plot.add_layout(legend, "right")
    plot.legend[0].items.reverse()  # Reverse legend to match stacked order
    plot.legend.click_policy = "hide"  # Add interactivity to the legend
    # Note: Doesn't rescale the graph down, simply hides the area
    # Note2: There's currently no way to auto-size legend based on graph size(?)
    # except for maybe changing font size automatically?
    show_hide_legend(plot=plot)  # Hide legend on double click

    # Format Axes (labels, number formatting, range, etc.)
    plot.xaxis.axis_label = "Hour Ending"
    plot.yaxis.axis_label = "Dispatch ({})".format(power_unit)
    plot.yaxis.formatter = NumeralTickFormatter(format="0,0")
    if ylimit is not None:
        plot.y_range.end = ylimit  # will be ignored if ylimit is None

    # Add HoverTools for stacked bars/areas
    for r in area_renderers:
        power_source = r.name
        hover = HoverTool(
            tooltips=[
                ("Hour Ending", "@x"),
                ("Source", power_source),
                ("Dispatch", "@%s{0,0} %s" % (power_source, power_unit)),
            ],
            renderers=[r],
            visible=False,
        )
        plot.add_tools(hover)

    # Add HoverTools for load lines
    for r in load_renderers:
        load_type = r.name
        hover = HoverTool(
            tooltips=[
                ("Hour Ending", "@x"),
                (load_type, "@y{0,0} %s" % power_unit),
            ],
            renderers=[r],
            visible=False,
        )
        plot.add_tools(hover)

    return plot, source


def main(args=None):
    """
    Parse the arguments, get the data in a df, and create the plot

    :return: if requested, return the plot as JSON object
    """
    if args is None:
        args = sys.argv[1:]
    parsed_args = parse_arguments(arguments=args)

    conn = connect_to_database(db_path=parsed_args.database)
    c = conn.cursor()

    scenario_id, scenario = get_scenario_id_and_name(
        scenario_id_arg=parsed_args.scenario_id,
        scenario_name_arg=parsed_args.scenario,
        c=c,
        script="dispatch_plot",
    )

    tech_colors = get_tech_colors(c)
    tech_plotting_order = get_tech_plotting_order(c)
    power_unit = get_unit(c, "power")

    plot_title = "{}Dispatch Plot - {} - Stage {} - Timepoints {}-{}".format(
        "{} - ".format(scenario) if parsed_args.scenario_name_in_title else "",
        parsed_args.load_zone,
        parsed_args.stage,
        parsed_args.starting_tmp,
        parsed_args.ending_tmp,
    )
    plot_name = "dispatchPlot-{}-{}-{}-{}".format(
        parsed_args.load_zone,
        parsed_args.stage,
        parsed_args.starting_tmp,
        parsed_args.ending_tmp,
    )

    df = get_plotting_data(
        conn=conn,
        scenario_id=scenario_id,
        load_zone=parsed_args.load_zone,
        starting_tmp=parsed_args.starting_tmp,
        ending_tmp=parsed_args.ending_tmp,
        stage=parsed_args.stage,
        weather_iteration=parsed_args.weather_iteration,
        hydro_iteration=parsed_args.hydro_iteration,
        availability_iteration=parsed_args.availability_iteration,
        batch_size=parsed_args.batch_size,
    )

    conn.close()

    plot, source = create_plot(
        df=df,
        title=plot_title,
        power_unit=power_unit,
        tech_colors=tech_colors,
        tech_plotting_order=tech_plotting_order,
        ylimit=parsed_args.ylimit,
    )

    # Show plot in HTML browser file if requested
    if parsed_args.show:
        show_plot(
            plot=plot,
            plot_name=plot_name,
            plot_write_directory=parsed_args.plot_write_directory,
            scenario=scenario,
            source=source,
        )

    # Return plot in json format if requested
    if parsed_args.return_json:
        return json_item(plot, "plotHTMLTarget")


if __name__ == "__main__":
    main()
