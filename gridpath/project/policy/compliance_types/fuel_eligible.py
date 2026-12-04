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
The *fuel_eligible* compliance type: a multi-fuel project (e.g. a unit that
can fire LNG or biodiesel) contributes the share of its output produced with
the fuels that are eligible for the policy (e.g. biodiesel toward an RPS).

The eligible output is the project's output times the eligible fuels' share
of its operations fuel burn. That product of two decision variables is not
linear, so the contribution is instead the output less the output attributed
to the *ineligible* fuels at a reference heat rate:

.. math::

    contribution_{tmp} = BulkPower_{tmp} - (1 + dlf) \\times
    \\sum_{f \\ ineligible} FuelBurn_{f, tmp} / HR^{ref}_{period}

with :math:`dlf` the project's distribution loss adjustment factor (so that
the subtracted output is on the same bulk-system basis as the output). The
reference heat rate is the lowest average heat rate on the project's heat
rate curve in the period (at its load points or at full load). Since the
project's actual average heat rate is never below it while it operates
within its curve's load points, the contribution never exceeds the eligible
output: it is exact for a constant heat rate (a one-point curve) and
conservative otherwise; auxiliary consumption makes it slightly more
conservative still (the fuel burn is for the gross output).

Subtracting the ineligible fuels' output rather than counting the eligible
fuels' output keeps the contribution from being inflated: the fuel burn of
a project with a heat rate curve is only bounded from below by the curve,
so crediting the eligible fuel burn would let the model burn more eligible
fuel than it needs just to create credits. Burning more fuel can instead
only lower this contribution (through the ineligible fuels' minimum blend
fractions). Startup fuel burn produces no output and is not counted.

The same argument requires the policy's requirements to be floors: under a
``max`` requirement the model would want the contribution low and could burn
more ineligible fuel than it needs. The compliance type is therefore refused
for policy zones with a ``max`` requirement.

The eligible fuels are given per project-policy-zone row through its
:code:`eligible_fuels_scenario_id`; the project's other fuels are ineligible.
The project needs at least one eligible and at least one ineligible fuel (a
project burning only eligible fuel is just *f_output* with a slope of 1).
"""

import csv
import os.path

import pandas as pd
from pyomo.environ import Set, Param, PositiveReals

from gridpath.auxiliary.db_interface import directories_to_db_values
from gridpath.project.operations import calculate_slope_intercept

FUEL_ELIGIBLE = "fuel_eligible"
ELIGIBLE_FUELS_FILENAME = "project_policy_eligible_fuels.tab"


def add_model_components(
    m,
    d,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    """
    The following Pyomo model components are defined in this module:

    +-------------------------------------------------------------------------+
    | Sets                                                                    |
    +=========================================================================+
    | | :code:`FUEL_ELIGIBLE_PROJECT_POLICY_ZONES`                            |
    | | *Within*: :code:`PROJECT_POLICY_ZONES`                                |
    |                                                                         |
    | The project, policy and policy zone combinations with the               |
    | *fuel_eligible* compliance type.                                        |
    +-------------------------------------------------------------------------+
    | | :code:`FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS`                           |
    |                                                                         |
    | The fuels eligible for each *fuel_eligible* project, policy and policy  |
    | zone.                                                                   |
    +-------------------------------------------------------------------------+
    | | :code:`INELIGIBLE_FUELS_BY_FUEL_ELIGIBLE_PRJ_POLICY_ZONE`             |
    | | *Defined over*: :code:`FUEL_ELIGIBLE_PROJECT_POLICY_ZONES`            |
    |                                                                         |
    | The project's fuels that are not eligible for the policy.               |
    +-------------------------------------------------------------------------+
    | | :code:`FUEL_ELIGIBLE_PRJ_PRDS`                                        |
    |                                                                         |
    | The *fuel_eligible* projects and the periods of their heat rate curves. |
    +-------------------------------------------------------------------------+

    |

    +-------------------------------------------------------------------------+
    | Derived Params                                                          |
    +=========================================================================+
    | | :code:`fuel_eligible_reference_heat_rate_mmbtu_per_mwh`               |
    | | *Defined over*: :code:`FUEL_ELIGIBLE_PRJ_PRDS`                        |
    | | *Within*: :code:`PositiveReals`                                       |
    |                                                                         |
    | The lowest average heat rate on the project's heat rate curve in the    |
    | period, at which the ineligible fuel burn is converted to output.       |
    +-------------------------------------------------------------------------+
    """
    m.FUEL_ELIGIBLE_PROJECT_POLICY_ZONES = Set(
        dimen=3,
        within=m.PROJECT_POLICY_ZONES,
        initialize=lambda mod: [
            (prj, policy, zone)
            for (prj, policy, zone) in mod.PROJECT_POLICY_ZONES
            if mod.compliance_type[prj, policy, zone] == FUEL_ELIGIBLE
        ],
    )

    m.FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS = Set(dimen=4)

    m.INELIGIBLE_FUELS_BY_FUEL_ELIGIBLE_PRJ_POLICY_ZONE = Set(
        m.FUEL_ELIGIBLE_PROJECT_POLICY_ZONES,
        initialize=ineligible_fuels_init,
    )

    m.FUEL_ELIGIBLE_PRJ_PRDS = Set(dimen=2)

    m.fuel_eligible_reference_heat_rate_mmbtu_per_mwh = Param(
        m.FUEL_ELIGIBLE_PRJ_PRDS, within=PositiveReals
    )


def ineligible_fuels_init(mod, prj, policy, zone):
    """
    The project's fuels other than the eligible ones. Refuses the
    configurations the formulation can't represent (validation reports the
    same problems from the database).
    """
    if not hasattr(mod, "_gridpath_fuel_eligible_fuels"):
        eligible = {}
        for p, pol, z, f in mod.FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS:
            eligible.setdefault((p, pol, z), set()).add(f)
        mod._gridpath_fuel_eligible_fuels = eligible

        max_policy_zones = set(
            (pol, z)
            for (pol, z, bt, h) in mod.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ
            if mod.policy_requirement_sense[pol, z, bt, h] == "max"
        )
        mod._gridpath_fuel_eligible_max_policy_zones = max_policy_zones

    row = f"project {prj}, policy {policy}, policy zone {zone}"
    if (policy, zone) in mod._gridpath_fuel_eligible_max_policy_zones:
        raise ValueError(
            f"The {FUEL_ELIGIBLE} compliance type ({row}) is only supported "
            f"for policy zones whose requirements are all floors ('min'), "
            f"but the zone has a 'max' requirement."
        )
    if prj not in mod.FUEL_PRJS:
        raise ValueError(
            f"The {FUEL_ELIGIBLE} compliance type ({row}) requires a project "
            f"with fuels."
        )
    project_fuels = list(mod.FUELS_BY_PRJ[prj])
    eligible = mod._gridpath_fuel_eligible_fuels.get((prj, policy, zone), set())
    unknown = sorted(eligible - set(project_fuels))
    if unknown:
        raise ValueError(
            f"The {FUEL_ELIGIBLE} compliance type ({row}): eligible fuel(s) "
            f"{', '.join(unknown)} are not fuels of the project."
        )
    ineligible = [f for f in project_fuels if f not in eligible]
    if not eligible or not ineligible:
        raise ValueError(
            f"The {FUEL_ELIGIBLE} compliance type ({row}) requires at least "
            f"one eligible and one ineligible fuel among the project's fuels."
        )

    return ineligible


def contribution_in_timepoint(mod, prj, policy, zone, tmp):
    """
    The project's output less the output attributed to its ineligible fuels
    at the reference heat rate.
    """
    prd = mod.period[tmp]
    if (prj, prd) not in mod.FUEL_ELIGIBLE_PRJ_PRDS:
        raise ValueError(
            f"The {FUEL_ELIGIBLE} compliance type requires a heat rate curve "
            f"for project {prj} in period {prd}."
        )
    ineligible_fuel_burn = sum(
        mod.Project_Opr_Fuel_Burn_by_Fuel[prj, f, tmp]
        for f in mod.INELIGIBLE_FUELS_BY_FUEL_ELIGIBLE_PRJ_POLICY_ZONE[
            prj, policy, zone
        ]
    )
    return (
        mod.Bulk_Power_Provision_MW[prj, tmp]
        - (1 + mod.distribution_loss_adjustment_factor[prj])
        * ineligible_fuel_burn
        / mod.fuel_eligible_reference_heat_rate_mmbtu_per_mwh[prj, prd]
    )


def reference_heat_rate(project, load_points, average_heat_rates):
    """
    The lowest average heat rate on a heat rate curve: at one of its load
    points or, if the curve stops short of full load, at full load on the
    extrapolated curve (the fuel burn per MW at full load is the largest of
    the segments' slope plus intercept, as in the fuel burn constraints).

    :param project: the project name (for error messages)
    :param load_points: the curve's load points (fractions of Pmax)
    :param average_heat_rates: the average heat rates at the load points
    :return: the reference heat rate in MMBtu per MWh
    """
    slopes, intercepts = calculate_slope_intercept(
        project, load_points, average_heat_rates
    )
    full_load_heat_rate = max(s + i for (s, i) in zip(slopes, intercepts))

    return float(min(min(average_heat_rates), full_load_heat_rate))


def load_model_data(
    m,
    d,
    data_portal,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    inputs_directory = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
    )

    eligible_fuels_file = os.path.join(inputs_directory, ELIGIBLE_FUELS_FILENAME)
    if os.path.exists(eligible_fuels_file):
        data_portal.load(
            filename=eligible_fuels_file,
            set=m.FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS,
        )

    # Reference heat rates for the fuel_eligible projects from their heat rate
    # curves (already resolved to the modeled periods)
    ppz_df = pd.read_csv(
        os.path.join(inputs_directory, "project_policy_zones.tab"),
        sep="\t",
        usecols=["project", "compliance_type"],
    )
    projects = set(ppz_df.loc[ppz_df["compliance_type"] == FUEL_ELIGIBLE, "project"])

    hr_curves_file = os.path.join(inputs_directory, "heat_rate_curves.tab")
    reference_heat_rates = {}
    if projects and os.path.exists(hr_curves_file):
        hr_df = pd.read_csv(hr_curves_file, sep="\t")
        hr_df = hr_df[hr_df["project"].isin(projects)]
        for (prj, prd), curve in hr_df.groupby(["project", "period"]):
            curve = curve.sort_values(by="load_point_fraction")
            reference_heat_rates[(prj, int(prd))] = reference_heat_rate(
                prj,
                curve["load_point_fraction"].values,
                curve["average_heat_rate_mmbtu_per_mwh"].values,
            )

    data_portal.data()["FUEL_ELIGIBLE_PRJ_PRDS"] = {
        None: sorted(reference_heat_rates.keys())
    }
    data_portal.data()[
        "fuel_eligible_reference_heat_rate_mmbtu_per_mwh"
    ] = reference_heat_rates


def get_inputs_from_database(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
):
    """
    The eligible fuels of the portfolio's fuel_eligible project-policy-zone
    rows in the scenario's policy zones.
    """
    c = conn.cursor()
    return c.execute(f"""SELECT ppz.project, ppz.policy_name, ppz.policy_zone, ef.fuel
        FROM
        (SELECT project
            FROM inputs_project_portfolios
            WHERE project_portfolio_scenario_id =
            {subscenarios.PROJECT_PORTFOLIO_SCENARIO_ID}) AS relevant_projects
        JOIN inputs_project_policy_zones AS ppz
          USING (project)
        JOIN inputs_project_policy_eligible_fuels AS ef
          ON ef.project = ppz.project
         AND ef.eligible_fuels_scenario_id = ppz.eligible_fuels_scenario_id
        JOIN
        (SELECT policy_name, policy_zone
         FROM inputs_geography_policy_zones
         WHERE policy_zone_scenario_id = {subscenarios.POLICY_ZONE_SCENARIO_ID}
        ) AS relevant_zones
        USING (policy_name, policy_zone)
        WHERE ppz.project_policy_zone_scenario_id =
        {subscenarios.PROJECT_POLICY_ZONE_SCENARIO_ID}
        AND ppz.compliance_type = '{FUEL_ELIGIBLE}'
        ORDER BY ppz.project, ppz.policy_name, ppz.policy_zone, ef.fuel;
        """).fetchall()


def validate_fuel_eligible_rows(conn, subscenarios, subproblem, stage, df):
    """
    Check the fuel_eligible project-policy-zone rows: each needs an eligible
    fuels subscenario whose fuels are all fuels of the project, at least one
    ineligible project fuel, a heat rate curve, and a policy zone with only
    floor ('min') requirements in the subproblem and stage.

    :param conn: database connection
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem: the subproblem ID (database value)
    :param stage: the stage ID (database value)
    :param df: DataFrame with the project policy zones, including the
        project, policy_name, policy_zone and compliance_type columns
    :return: list of error messages
    """
    fe_df = df[df["compliance_type"] == FUEL_ELIGIBLE]
    if fe_df.empty:
        return []

    c = conn.cursor()
    eligible_fuels = {}
    for prj, policy, zone, fuel in get_inputs_from_database(
        None, subscenarios, None, None, None, subproblem, stage, conn
    ):
        eligible_fuels.setdefault((prj, policy, zone), set()).add(fuel)

    opchars = {
        prj: (fuel_id, hr_id)
        for (prj, fuel_id, hr_id) in c.execute(
            f"""SELECT project, project_fuel_scenario_id,
            heat_rate_curves_scenario_id
            FROM inputs_project_operational_chars
            WHERE project_operational_chars_scenario_id =
            {subscenarios.PROJECT_OPERATIONAL_CHARS_SCENARIO_ID};"""
        ).fetchall()
    }

    max_policy_zones = set(c.execute(f"""SELECT DISTINCT policy_name, policy_zone
            FROM inputs_system_policy_requirements
            WHERE policy_requirement_scenario_id =
            {subscenarios.POLICY_REQUIREMENT_SCENARIO_ID}
            AND subproblem_id = {subproblem}
            AND stage_id = {stage}
            AND policy_requirement_sense = 'max';""").fetchall())

    errors = []
    for prj, policy, zone in zip(
        fe_df["project"], fe_df["policy_name"], fe_df["policy_zone"]
    ):
        row = f"project:{prj}, policy:{policy}, policy_zone:{zone} ~ "
        fuel_id, hr_id = opchars.get(prj, (None, None))
        project_fuels = set(
            f
            for (f,) in c.execute(
                """SELECT fuel FROM inputs_project_fuels
                WHERE project = ? AND project_fuel_scenario_id = ?;""",
                (prj, fuel_id),
            ).fetchall()
        )
        eligible = eligible_fuels.get((prj, policy, zone), set())

        if not eligible:
            errors.append(
                f"{row}the {FUEL_ELIGIBLE} compliance type requires an "
                f"eligible_fuels_scenario_id with at least one eligible fuel."
            )
        unknown = sorted(eligible - project_fuels)
        if unknown:
            errors.append(
                f"{row}eligible fuel(s) {', '.join(unknown)} are not fuels of "
                f"the project."
            )
        if not project_fuels - eligible:
            errors.append(
                f"{row}the {FUEL_ELIGIBLE} compliance type requires at least "
                f"one of the project's fuels to be ineligible (use f_output "
                f"for a project whose fuels are all eligible)."
            )
        has_curve = (
            hr_id is not None
            and c.execute(
                """SELECT 1 FROM inputs_project_heat_rate_curves
                WHERE project = ? AND heat_rate_curves_scenario_id = ?
                LIMIT 1;""",
                (prj, hr_id),
            ).fetchone()
            is not None
        )
        if not has_curve:
            errors.append(
                f"{row}the {FUEL_ELIGIBLE} compliance type requires a heat "
                f"rate curve for the project."
            )
        if (policy, zone) in max_policy_zones:
            errors.append(
                f"{row}the {FUEL_ELIGIBLE} compliance type is only supported "
                f"for policy zones whose requirements are all floors ('min'); "
                f"the zone has a 'max' requirement."
            )

    return errors


def write_model_inputs(
    scenario_directory,
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
):
    (
        db_weather_iteration,
        db_hydro_iteration,
        db_availability_iteration,
        db_subproblem,
        db_stage,
    ) = directories_to_db_values(
        weather_iteration, hydro_iteration, availability_iteration, subproblem, stage
    )

    rows = get_inputs_from_database(
        scenario_id,
        subscenarios,
        db_weather_iteration,
        db_hydro_iteration,
        db_availability_iteration,
        db_subproblem,
        db_stage,
        conn,
    )
    if rows:
        with open(
            os.path.join(
                scenario_directory,
                weather_iteration,
                hydro_iteration,
                availability_iteration,
                subproblem,
                stage,
                "inputs",
                ELIGIBLE_FUELS_FILENAME,
            ),
            "w",
            newline="",
        ) as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")
            writer.writerow(["project", "policy_name", "policy_zone", "fuel"])
            for row in rows:
                writer.writerow(row)
