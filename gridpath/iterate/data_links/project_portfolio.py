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
Data link that gives a target scenario (e.g. a production cost run) the
project portfolio of a source scenario (e.g. a capacity-expansion run) with
the new-build projects as "specified" projects, via a new
*project_portfolio_scenario_id*.

Use it together with the *project_specified_capacity* link: that link
writes the capacities the source built, but only projects with a specified
capacity type in the target's portfolio read them. This link writes that
portfolio.

The new portfolio has the projects of the source's portfolio, with the
new-build capacity types changed to their specified counterparts:

* gen_new_lin, gen_new_bin: gen_spec
* stor_new_lin, stor_new_bin: stor_spec
* energy_new_lin: energy_spec
* fuel_prod_new: fuel_prod_spec

Projects of all other capacity types keep their type. That includes
dr_new, which has no specified counterpart, and the gen_ret_lin and
gen_ret_bin types: the target makes its own decisions for those projects,
and the link prints which new-build projects it could not change.

The target's own portfolio is not used: projects that only the target
models are not in the new portfolio. The target's other inputs (e.g.
operational characteristics, load zones, availability) must cover the
source's projects.

Optional parameters (the "params" dictionary in the config file):

* *exclude_unbuilt*: boolean; if true, leave out the new-build projects
  that the source built no capacity of in any period (default: false). Give
  the *project_specified_capacity* link the same parameter to leave them
  out of the capacities as well. Projects that are not new-build in the
  source are always kept.
"""

from gridpath.iterate.common_functions import (
    NEW_BUILD_TO_SPECIFIED_CAPACITY_TYPES,
    create_subscenario,
    delete_unused_run_subscenarios,
    get_built_projects,
    get_run_description,
    get_run_subscenario_name,
    get_scenario_row,
)


def get_reuse_key(conn, target_base_scenario_name, target_current_overrides, params):
    """
    :return: a constant, since the result does not depend on the target:
        every target step gets the same portfolio (see the *get_reuse_key*
        contract in :mod:`gridpath.iterate.data_links`)
    """
    return "source_portfolio"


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
        subscenario_table="subscenarios_project_portfolios",
        input_tables=["inputs_project_portfolios"],
        scenarios_column="project_portfolio_scenario_id",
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
    Create a new project_portfolio subscenario from the source scenario's
    portfolio and return the scenarios-table override pointing to it.
    """
    c = conn.cursor()

    source_portfolio = c.execute(
        """
        SELECT project, specified, new_build, capacity_type
        FROM inputs_project_portfolios
        WHERE project_portfolio_scenario_id = ?
        ORDER BY rowid;
        """,
        (
            get_scenario_row(conn=conn, scenario_name=source_scenario_name)[
                "project_portfolio_scenario_id"
            ],
        ),
    ).fetchall()
    if not source_portfolio:
        raise ValueError(
            "Source scenario '{}' has no projects in its project "
            "portfolio.".format(source_scenario_name)
        )

    built_projects = None
    if params.get("exclude_unbuilt", False):
        built_projects = get_built_projects(
            conn=conn,
            source_scenario_id=source_scenario_id,
            source_scenario_name=source_scenario_name,
        )

    rows = []
    excluded = []
    unchanged = []
    for project, specified, new_build, capacity_type in source_portfolio:
        specified_type = NEW_BUILD_TO_SPECIFIED_CAPACITY_TYPES.get(capacity_type)
        if specified_type is None:
            if capacity_type == "dr_new":
                unchanged.append(project)
            rows.append((project, specified, new_build, capacity_type))
        elif built_projects is not None and project not in built_projects:
            excluded.append(project)
        else:
            # The two flags are optional and informational; keep them
            # consistent with the new type where the source uses them
            if specified is not None or new_build is not None:
                specified, new_build = 1, 0
            rows.append((project, specified, new_build, specified_type))

    new_subscenario_id = create_subscenario(
        conn=conn,
        subscenario_table="subscenarios_project_portfolios",
        name=get_run_subscenario_name(
            run_name=run_name,
            cycle=cycle,
            source_scenario_name=source_scenario_name,
        ),
        description="Portfolio of scenario '{}' with new-build projects as "
        "specified projects, created by {}.".format(
            source_scenario_name,
            get_run_description(run_name=run_name, cycle=cycle),
        ),
    )
    c.executemany(
        """
        INSERT INTO inputs_project_portfolios
        (project_portfolio_scenario_id, project, specified, new_build,
        capacity_type)
        VALUES (?, ?, ?, ?, ?);
        """,
        [(new_subscenario_id,) + row for row in rows],
    )

    if not quiet:
        print(
            "......created project_portfolio_scenario_id {} with {} projects "
            "from scenario '{}'{}".format(
                new_subscenario_id,
                len(rows),
                source_scenario_name,
                (
                    ", leaving out {} new-build projects with no "
                    "capacity".format(len(excluded))
                    if excluded
                    else ""
                ),
            )
        )
        if unchanged:
            print(
                "......NOTE: these projects are still new-build projects (no "
                "specified counterpart of dr_new): {}".format(", ".join(unchanged))
            )

    return {"project_portfolio_scenario_id": new_subscenario_id}
