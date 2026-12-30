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
Storage idx1-idx2 compliance type.

Storage projects contribute net discharge (discharge - charge) to an idx1-idx2
policy requirement. The discharge and charge variables are completely decoupled
from operational dispatch — they represent a hypothetical compliance-accounting
dispatch subject only to policy-specific duration and efficiency constraints:

  1. discharge[idx2]   <= Capacity_MW[g, p]
  2. charge[idx2]      <= Capacity_MW[g, p]
  3. sum(discharge)    <= Energy_Storage_Capacity_MWh[g, p] * round_trip_efficiency
  4. sum(charge)       >= sum(discharge) / round_trip_efficiency

These constraints are per (project, policy, zone, period, idx1), i.e. the
charge and discharge balance over the idx2 values within each idx1.
The round-trip efficiency (idx1_idx2_stor_rte) is specified directly in the
project_policy_zones input alongside the compliance_type.
"""

import csv
import os.path

from pyomo.environ import Set, Param, Var, Constraint, NonNegativeReals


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
    # -------------------------------------------------------------------------
    # Sets and params
    # -------------------------------------------------------------------------

    # (project, policy, zone) for storage projects — subset of PROJECT_POLICY_ZONES
    m.STOR_PROJECT_POLICY_ZONES = Set(dimen=3, within=m.PROJECT_POLICY_ZONES)
    m.policy_stor_round_trip_efficiency = Param(
        m.STOR_PROJECT_POLICY_ZONES, within=NonNegativeReals
    )

    # (project, policy, zone, period, idx1) — cross params set with idx1-idx2
    # requirements, filtering to operational periods. One row per unique idx1
    # across all of its idx2 values.
    m.STOR_PRJ_POL_ZONE_PRD_IDX1 = Set(
        dimen=5,
        initialize=lambda mod: list(
            set(
                (prj, pol, zone, prd, idx1)
                for (prj, pol, zone) in mod.STOR_PROJECT_POLICY_ZONES
                for (p, z, prd, idx1, idx2) in mod.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ
                if p == pol and z == zone and (prj, prd) in mod.PRJ_OPR_PRDS
            )
        ),
    )

    # (project, policy, zone, period, idx1, idx2) — full index
    m.STOR_PRJ_POL_ZONE_PRD_IDX1_IDX2 = Set(
        dimen=6,
        initialize=lambda mod: [
            (prj, pol, zone, prd, idx1, idx2)
            for (prj, pol, zone, prd, idx1) in mod.STOR_PRJ_POL_ZONE_PRD_IDX1
            for (p, z, pp, _idx1, idx2) in mod.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ
            if p == pol and z == zone and pp == prd and _idx1 == idx1
        ],
    )

    # The idx2 values for each (project, policy, zone, period, idx1) — for constraint sums
    m.STOR_POL_IDX2_BY_PRJ_ZONE_PRD_IDX1 = Set(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1,
        initialize=lambda mod, prj, pol, zone, prd, idx1: [
            idx2
            for (p, z, pp, _idx1, idx2) in mod.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ
            if p == pol and z == zone and pp == prd and _idx1 == idx1
        ],
    )

    # -------------------------------------------------------------------------
    # Variables — completely independent of operational dispatch
    # -------------------------------------------------------------------------

    m.Stor_Policy_Discharge_MW = Var(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1_IDX2, within=NonNegativeReals
    )

    m.Stor_Policy_Charge_MW = Var(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1_IDX2, within=NonNegativeReals
    )

    # -------------------------------------------------------------------------
    # Constraints
    # -------------------------------------------------------------------------

    def max_discharge_rule(mod, prj, pol, zone, prd, idx1, idx2):
        return (
            mod.Stor_Policy_Discharge_MW[prj, pol, zone, prd, idx1, idx2]
            <= mod.Capacity_MW[prj, prd]
        )

    m.Stor_Policy_Max_Discharge_Constraint = Constraint(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1_IDX2, rule=max_discharge_rule
    )

    def max_charge_rule(mod, prj, pol, zone, prd, idx1, idx2):
        return (
            mod.Stor_Policy_Charge_MW[prj, pol, zone, prd, idx1, idx2]
            <= mod.Capacity_MW[prj, prd]
        )

    m.Stor_Policy_Max_Charge_Constraint = Constraint(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1_IDX2, rule=max_charge_rule
    )

    def energy_limit_rule(mod, prj, pol, zone, prd, idx1):
        return sum(
            mod.Stor_Policy_Discharge_MW[prj, pol, zone, prd, idx1, idx2]
            for idx2 in mod.STOR_POL_IDX2_BY_PRJ_ZONE_PRD_IDX1[
                prj, pol, zone, prd, idx1
            ]
        ) <= (
            mod.Energy_Storage_Capacity_MWh[prj, prd]
            * mod.policy_stor_round_trip_efficiency[prj, pol, zone]
        )

    m.Stor_Policy_Energy_Limit_Constraint = Constraint(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1, rule=energy_limit_rule
    )

    def charge_balance_rule(mod, prj, pol, zone, prd, idx1):
        return (
            sum(
                mod.Stor_Policy_Charge_MW[prj, pol, zone, prd, idx1, idx2]
                for idx2 in mod.STOR_POL_IDX2_BY_PRJ_ZONE_PRD_IDX1[
                    prj, pol, zone, prd, idx1
                ]
            )
            >= sum(
                mod.Stor_Policy_Discharge_MW[prj, pol, zone, prd, idx1, idx2]
                for idx2 in mod.STOR_POL_IDX2_BY_PRJ_ZONE_PRD_IDX1[
                    prj, pol, zone, prd, idx1
                ]
            )
            / mod.policy_stor_round_trip_efficiency[prj, pol, zone]
        )

    m.Stor_Policy_Charge_Balance_Constraint = Constraint(
        m.STOR_PRJ_POL_ZONE_PRD_IDX1, rule=charge_balance_rule
    )


def contribution_in_idx1_idx2(mod, prj, policy, zone, prd, idx1, idx2):
    """
    Net discharge contribution in a (period, idx1, idx2). Completely
    independent of operational dispatch.
    """
    return (
        mod.Stor_Policy_Discharge_MW[prj, policy, zone, prd, idx1, idx2]
        - mod.Stor_Policy_Charge_MW[prj, policy, zone, prd, idx1, idx2]
    )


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
    """
    Load STOR_PROJECT_POLICY_ZONES and policy_stor_round_trip_efficiency from
    the project_policy_zones.tab file (filtering to idx1_idx2_stor compliance type).
    """
    ppz_file = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        "project_policy_zones.tab",
    )

    stor_ppz = []
    rte_dict = {}
    with open(ppz_file, "r") as f:
        reader = csv.DictReader(f, delimiter="\t")
        for row in reader:
            if row["compliance_type"] == "idx1_idx2_stor":
                prj = row["project"]
                pol = row["policy_name"]
                zone = row["policy_zone"]
                stor_ppz.append((prj, pol, zone))
                rte = row["idx1_idx2_stor_rte"]
                rte_dict[(prj, pol, zone)] = float(rte)

    data_portal.data()["STOR_PROJECT_POLICY_ZONES"] = {None: stor_ppz}
    data_portal.data()["policy_stor_round_trip_efficiency"] = rte_dict


def validate_inputs(
    scenario_id,
    subscenarios,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    conn,
):
    pass
