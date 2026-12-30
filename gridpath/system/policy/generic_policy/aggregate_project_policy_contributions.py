# Copyright 2016-2024 Blue Marble Analytics LLC.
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
Aggregate the projects' contributions toward each policy requirement to the
policy-zone-horizon level, and add them to the policy requirement constraint.
"""

from pyomo.environ import Expression, Set, value

from gridpath.auxiliary.dynamic_components import (
    policy_balance_contribution_components,
)
from gridpath.common_functions import create_results_df
from gridpath.system.policy.energy_targets import ENERGY_TARGET_ZONE_HRZ_DF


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

    :param m:
    :param d:
    :return:
    """

    # Group the project-timepoint contribution indices by requirement
    # (policy, zone, balancing type, horizon) in ONE pass over the big set,
    # so the aggregation rules below don't rescan it for every requirement
    # index (see the performance conventions in the developer docs).
    def prj_tmps_by_policy_zone_bln_type_hrz_init(mod):
        prj_tmps_by_req = {idx: [] for idx in mod.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ}
        for prj, policy, zone, tmp in mod.PRJ_POLICY_ZONE_OPR_TMPS:
            for bt in mod.BLN_TYPES:
                idx = (policy, zone, bt, mod.horizon[tmp, bt])
                if idx in prj_tmps_by_req:
                    prj_tmps_by_req[idx].append((prj, tmp))

        return prj_tmps_by_req

    m.PRJ_TMPS_BY_POLICY_ZONE_BLN_TYPE_HRZ = Set(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        dimen=2,
        initialize=prj_tmps_by_policy_zone_bln_type_hrz_init,
    )

    def policy_target_total_tmp_contributions_rule(mod, policy, zone, bt, h):
        """
        :param mod:
        :param zone:
        :param bt:
        :param h:
        :return:
        """
        return sum(
            mod.Policy_Contribution_in_Timepoint[prj, policy, zone, tmp]
            * mod.hrs_in_tmp[tmp]
            * mod.tmp_weight[tmp]
            for (prj, tmp) in mod.PRJ_TMPS_BY_POLICY_ZONE_BLN_TYPE_HRZ[
                policy, zone, bt, h
            ]
        )

    m.Total_Project_Policy_Zone_Tmp_Contributions = Expression(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        rule=policy_target_total_tmp_contributions_rule,
    )

    # Same one-pass grouping for the idx1-idx2 requirements.
    def prjs_by_policy_zone_prd_idx1_idx2_init(mod):
        prjs_by_req = {idx: [] for idx in mod.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ}
        for prj, policy, zone, prd, idx1, idx2 in mod.PRJ_POLICY_ZONE_PRDS_IDX1_IDX2:
            prjs_by_req[policy, zone, prd, idx1, idx2].append(prj)

        return prjs_by_req

    m.PRJS_BY_POLICY_ZONE_PRD_IDX1_IDX2 = Set(
        m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ,
        initialize=prjs_by_policy_zone_prd_idx1_idx2_init,
    )

    def policy_target_total_idx1_idx2_contributions_rule(
        mod, policy, zone, prd, idx1, idx2
    ):
        return sum(
            mod.Policy_Contribution_in_Idx1_Idx2[prj, policy, zone, prd, idx1, idx2]
            for prj in mod.PRJS_BY_POLICY_ZONE_PRD_IDX1_IDX2[
                policy, zone, prd, idx1, idx2
            ]
        )

    m.Total_Project_Policy_Zone_Idx1_Idx2_Contributions = Expression(
        m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ,
        rule=policy_target_total_idx1_idx2_contributions_rule,
    )

    record_dynamic_components(dynamic_components=d)


def record_dynamic_components(dynamic_components):
    """
    :param dynamic_components:

    Add the project contributions to the policy requirement constraint.
    """

    getattr(dynamic_components, policy_balance_contribution_components).append(
        "Total_Project_Policy_Zone_Tmp_Contributions"
    )


def export_results(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
    m,
    d,
):
    """

    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param m:
    :param d:
    :return:
    """
    #
    # results_columns = [
    #     "delivered_energy_target_energy_mwh",
    #     "curtailed_energy_target_energy_mwh",
    # ]
    # data = [
    #     [
    #         z,
    #         bt,
    #         h,
    #         value(m.Total_Project_Policy_Zone_Tmp_Contributions[z, bt, h]),
    #         value(m.Total_Curtailed_Horizon_Energy_Target_Energy_MWh[z, bt, h]),
    #     ]
    #     for (z, bt, h) in m.ENERGY_TARGET_ZONE_BLN_TYPE_HRZS_WITH_ENERGY_TARGET
    # ]
    # results_df = create_results_df(
    #     index_columns=["energy_target_zone", "balancing_type", "horizon"],
    #     results_columns=results_columns,
    #     data=data,
    # )
    #
    # for c in results_columns:
    #     getattr(d, ENERGY_TARGET_ZONE_HRZ_DF)[c] = None
    # getattr(d, ENERGY_TARGET_ZONE_HRZ_DF).update(results_df)

    pass
