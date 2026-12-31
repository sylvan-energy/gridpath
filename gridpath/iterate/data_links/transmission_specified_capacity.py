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
Data link that passes transmission capacity results (min/max flow limits)
from a source scenario (e.g. a capacity-expansion run with new-build
transmission) to a target scenario (e.g. a resource-adequacy run) via a new
*transmission_specified_capacity_scenario_id*.

The link creates a new subscenario in
subscenarios_transmission_specified_capacity and populates
inputs_transmission_specified_capacity as follows:

1. Rows from a "base" subscenario are copied over first. By default this is
   the subscenario the target is currently using (the override created by
   this link in an earlier cycle if any, otherwise the target base
   scenario's); a different base can be requested via the
   *base_transmission_specified_capacity_scenario_id* parameter, and the
   overlay can be skipped entirely with *no_base_overlay: true*.
2. Capacity results (min_mw/max_mw) from results_transmission_period for
   the source scenario are then written on top, replacing any base rows for
   the same line-period. The fixed_cost_per_mw_yr input is not derivable
   from the results (the results' fixed cost is a total, not a per-MW-yr
   rate), so an overlaid row keeps the value of the base row it replaces
   (NULL if there is none).

Results are passed period by period: by default a source period's
capacities go to the same period in the target. Use the *period_map*
parameter to direct them to one or more different target periods. A period
0 ("all periods") base row is kept for lines the source does not model and
dropped for lines with source results, which are then defined by the
results' periods only (GridPath does not allow mixing period 0 and explicit
rows). See :mod:`gridpath.iterate.data_links.project_specified_capacity`.

The target scenario's transmission portfolio determines which lines
actually make it into the target's inputs, and only lines with the tx_spec
capacity type use these inputs — so it is safe for the new subscenario to
contain lines the target does not model.

Capacity results are aggregated with MIN(min_mw)/MAX(max_mw) across
iterations, subproblems, and stages, where capacity does not vary within a
run.

Optional parameters (the "params" dictionary in the config file):

* *tx_capacity_types*: list of transmission capacity types; if specified,
  only source lines of these types are passed (e.g. pass only new-build
  line results with ["tx_new_lin"])
* *base_transmission_specified_capacity_scenario_id*: integer; the
  subscenario whose rows to copy before overlaying the source scenario's
  results
* *no_base_overlay*: boolean; if true, do not copy any base rows
* *period_map*: dictionary mapping source periods to target periods, e.g.
  {"2030": 2032} or {"2030": [2031, 2032]}; source periods not in the map
  are passed to the same period in the target
* *capacity_decimals*: integer; round the source's capacities to this many
  decimals (default: no rounding)

When a pass is repeated, the default base is the subscenario of the earlier
pass; name the base to always start from the same rows. See
:mod:`gridpath.iterate.data_links.project_specified_capacity`.
"""

from gridpath.iterate.common_functions import (
    create_subscenario,
    delete_unused_run_subscenarios,
    get_period_map,
    get_run_description,
    get_run_subscenario_name,
    get_scenario_row,
    overlay_period_results,
    round_capacities,
)

# The inputs_transmission_specified_capacity columns the results provide
# (under the same names in results_transmission_period)
RESULT_COLUMNS = ["min_mw", "max_mw"]

# Columns with no counterpart in the results (the results' fixed cost is a
# total, not a per-MW-yr rate); an overlaid row keeps the value of the base
# row it replaces
CARRIED_OVER_COLUMNS = ["fixed_cost_per_mw_yr"]


def get_base_subscenario_id(
    conn, target_base_scenario_name, target_current_overrides, params
):
    """
    :return: the ID of the subscenario whose rows the results are laid over
        (None for no base rows): by default the one the target is currently
        using -- the override from an earlier cycle if any, otherwise the
        target base scenario's
    """
    if params.get("no_base_overlay", False):
        return None
    if "base_transmission_specified_capacity_scenario_id" in params:
        return params["base_transmission_specified_capacity_scenario_id"]
    if "transmission_specified_capacity_scenario_id" in target_current_overrides:
        return target_current_overrides["transmission_specified_capacity_scenario_id"]

    return get_scenario_row(conn=conn, scenario_name=target_base_scenario_name)[
        "transmission_specified_capacity_scenario_id"
    ]


def get_reuse_key(conn, target_base_scenario_name, target_current_overrides, params):
    """
    :return: what, besides the source run and the params, this link's
        result depends on for a given target: the base subscenario

    Lets the orchestrator reuse one new subscenario for every target step
    with the same base subscenario (see the *get_reuse_key* contract in
    :mod:`gridpath.iterate.data_links`) -- e.g. one capacity subscenario
    for the production cost runs of every study year, rather than an
    identical copy per year.
    """
    return get_base_subscenario_id(
        conn=conn,
        target_base_scenario_name=target_base_scenario_name,
        target_current_overrides=target_current_overrides,
        params=params,
    )


def delete_run_subscenarios(conn, run_name):
    """
    :return: list of the deleted subscenario IDs

    Delete the subscenarios this link created in earlier runs of the
    iterate config and that no scenario uses any more (the orchestrator
    calls this under --overwrite, after deleting the run's scenarios).
    """
    return delete_unused_run_subscenarios(
        conn=conn,
        run_name=run_name,
        subscenario_table="subscenarios_transmission_specified_capacity",
        input_tables=["inputs_transmission_specified_capacity"],
        scenarios_column="transmission_specified_capacity_scenario_id",
    )


def apply(
    conn,
    source_scenario_id,
    source_scenario_name,
    target_base_scenario_name,
    target_current_overrides,
    run_name,
    cycle,
    params,
    quiet=False,
):
    """
    Create a new transmission_specified_capacity subscenario from the
    source scenario's transmission capacity results and return the
    scenarios-table override pointing to it.
    """
    c = conn.cursor()

    base_subscenario_id = get_base_subscenario_id(
        conn=conn,
        target_base_scenario_name=target_base_scenario_name,
        target_current_overrides=target_current_overrides,
        params=params,
    )

    # Get the source scenario's transmission capacity results;
    # MIN(min_mw)/MAX(max_mw) aggregate across iterations/subproblems/
    # stages, where capacity does not vary
    tx_capacity_type_filter = ""
    query_data = (source_scenario_id,)
    if "tx_capacity_types" in params:
        tx_capacity_type_filter = "AND tx_capacity_type IN ({})".format(
            ",".join("?" * len(params["tx_capacity_types"]))
        )
        query_data += tuple(params["tx_capacity_types"])

    results = c.execute(
        """
        SELECT transmission_line, period, MIN(min_mw), MAX(max_mw)
        FROM results_transmission_period
        WHERE scenario_id = ?
        {}
        GROUP BY transmission_line, period;
        """.format(tx_capacity_type_filter),
        query_data,
    ).fetchall()

    if not results:
        raise ValueError(
            "No transmission capacity results found in "
            "results_transmission_period for source scenario '{}' "
            "(scenario_id {}). Was the run imported into the database, and "
            "does the source scenario model transmission?".format(
                source_scenario_name, source_scenario_id
            )
        )

    input_columns = RESULT_COLUMNS + CARRIED_OVER_COLUMNS

    # The base subscenario's rows (if any), which may include period 0
    # ("all periods") rows
    base_rows = {}
    if base_subscenario_id is not None:
        for row in c.execute(
            """
            SELECT transmission_line, period, {}
            FROM inputs_transmission_specified_capacity
            WHERE transmission_specified_capacity_scenario_id = ?;
            """.format(", ".join(input_columns)),
            (base_subscenario_id,),
        ).fetchall():
            base_rows[(row[0], row[1])] = dict(zip(input_columns, row[2:]))

    new_rows = overlay_period_results(
        base_rows=base_rows,
        result_rows={
            (row[0], row[1]): round_capacities(
                values=dict(zip(RESULT_COLUMNS, row[2:])), params=params
            )
            for row in results
        },
        period_map=get_period_map(params=params),
        carried_over_columns=CARRIED_OVER_COLUMNS,
        entity_description="transmission line",
    )

    # Create the new subscenario and write its rows
    new_subscenario_id = create_subscenario(
        conn=conn,
        subscenario_table="subscenarios_transmission_specified_capacity",
        name=get_run_subscenario_name(
            run_name=run_name,
            cycle=cycle,
            source_scenario_name=source_scenario_name,
        ),
        description="Transmission capacities from scenario '{}' created by "
        "{}.".format(
            source_scenario_name,
            get_run_description(run_name=run_name, cycle=cycle),
        ),
    )
    c.executemany(
        """
        INSERT INTO inputs_transmission_specified_capacity
        (transmission_specified_capacity_scenario_id, transmission_line,
         period, {})
        VALUES (?, ?, ?, {});
        """.format(", ".join(input_columns), ", ".join("?" * len(input_columns))),
        [
            (new_subscenario_id, line, period)
            + tuple(values[column] for column in input_columns)
            for (line, period), values in sorted(new_rows.items())
        ],
    )

    if not quiet:
        print(
            "......created transmission_specified_capacity_scenario_id {} "
            "with {} line-period rows, with capacities for {} line-periods "
            "from scenario '{}'".format(
                new_subscenario_id, len(new_rows), len(results), source_scenario_name
            )
        )

    return {"transmission_specified_capacity_scenario_id": new_subscenario_id}
