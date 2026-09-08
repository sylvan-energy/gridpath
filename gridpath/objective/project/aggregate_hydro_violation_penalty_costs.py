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
Penalty costs for violating the gen_hydro_simplified_water bounds and budget (per-timepoint
gross power bounds, horizon energy bounds, and the horizon energy budget)
where a project is allowed to violate them. Per-timepoint violations (MW)
are weighted like other timepoint costs (hours, timepoint weight, years
represented, discount factor); horizon-level violations (MWh) are weighted
like the horizon energy-target violations (years represented and discount
factor of the horizon's last timepoint). All totals are 0 when no gen_hydro_simplified_water
project is in the scenario.
"""

from pyomo.environ import Expression

from gridpath.auxiliary.dynamic_components import cost_components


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
    # The gen_hydro_simplified_water components only exist if a gen_hydro_simplified_water project is in the
    # scenario (operational types are loaded on demand)
    has_gen_hydro = hasattr(m, "GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND")

    def tmp_penalty_rule(index_set, violation_expression, penalty_param):
        def rule(mod):
            if not has_gen_hydro:
                return 0
            return sum(
                getattr(mod, violation_expression)[g, tmp]
                * getattr(mod, penalty_param)[g]
                * mod.hrs_in_tmp[tmp]
                * mod.tmp_weight[tmp]
                * mod.number_years_represented[mod.period[tmp]]
                * mod.discount_factor[mod.period[tmp]]
                for (g, tmp) in getattr(mod, index_set)
            )

        return rule

    def hrz_penalty_rule(index_set, violation_expressions, penalty_param):
        def rule(mod):
            if not has_gen_hydro:
                return 0
            return sum(
                sum(getattr(mod, expr)[g, bt, h] for expr in violation_expressions)
                * getattr(mod, penalty_param)[g]
                * mod.number_years_represented[mod.period[mod.last_hrz_tmp[bt, h]]]
                * mod.discount_factor[mod.period[mod.last_hrz_tmp[bt, h]]]
                for (g, bt, h) in getattr(mod, index_set)
            )

        return rule

    m.Total_Hydro_Tmp_Min_Power_Violation_Penalty_Cost = Expression(
        rule=tmp_penalty_rule(
            "GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND",
            "GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW_Expression",
            "gen_hydro_simplified_water_hydro_tmp_min_power_violation_penalty_per_mwh",
        )
    )
    m.Total_Hydro_Tmp_Max_Power_Violation_Penalty_Cost = Expression(
        rule=tmp_penalty_rule(
            "GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND",
            "GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW_Expression",
            "gen_hydro_simplified_water_hydro_tmp_max_power_violation_penalty_per_mwh",
        )
    )
    m.Total_Hydro_Hrz_Min_Energy_Violation_Penalty_Cost = Expression(
        rule=hrz_penalty_rule(
            "GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND",
            ["GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh_Expression"],
            "gen_hydro_simplified_water_hydro_hrz_min_energy_violation_penalty_per_mwh",
        )
    )
    m.Total_Hydro_Hrz_Max_Energy_Violation_Penalty_Cost = Expression(
        rule=hrz_penalty_rule(
            "GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND",
            ["GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh_Expression"],
            "gen_hydro_simplified_water_hydro_hrz_max_energy_violation_penalty_per_mwh",
        )
    )
    m.Total_Hydro_Energy_Budget_Violation_Penalty_Cost = Expression(
        rule=hrz_penalty_rule(
            "GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET",
            [
                "GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh_Expression",
                "GenHydroSimplifiedWater_Energy_Budget_Excess_MWh_Expression",
            ],
            "gen_hydro_simplified_water_hydro_energy_budget_violation_penalty_per_mwh",
        )
    )

    record_dynamic_components(dynamic_components=d)


def record_dynamic_components(dynamic_components):
    """
    :param dynamic_components:

    Add the hydro violation penalty costs to the cost components
    """
    for component in [
        "Total_Hydro_Tmp_Min_Power_Violation_Penalty_Cost",
        "Total_Hydro_Tmp_Max_Power_Violation_Penalty_Cost",
        "Total_Hydro_Hrz_Min_Energy_Violation_Penalty_Cost",
        "Total_Hydro_Hrz_Max_Energy_Violation_Penalty_Cost",
        "Total_Hydro_Energy_Budget_Violation_Penalty_Cost",
    ]:
        getattr(dynamic_components, cost_components).append(component)
