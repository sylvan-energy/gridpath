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

"""
This operational type is the simplified, power/energy-based stand-in for a
hydro powerhouse in a water system (:code:`gen_hydro_water`) when the water
system itself is not modeled. It behaves like :code:`gen_hydro` -- power
between horizon min/max fractions of available capacity, an optional horizon
energy budget, curtailment, reserves, ramp rates -- and adds the
power-translated counterparts of the water system's flow constraints, all on
GROSS power (output before curtailment, the analog of the total release
including spill):

* optional per-timepoint min/max gross power bounds
  (``hydro_tmp_power_bounds``);
* optional min/max energy bounds over balancing-type horizons of any
  balancing type (``hydro_bt_hrz_energy_bounds``);
* optional windowed ramp limits, i.e. limits on the change in gross power
  from a timepoint to every timepoint within an n-hour window
  (``hydro_ramp_limits``);
* optional violation slacks with per-MWh penalties for the bounds and the
  energy budget.

The energy budget (average power fraction) is optional here: a
project-horizon with an empty value has no budget constraint. These inputs
are typically produced by translating a water-system scenario.

Costs for this operational type include variable O&M costs and the violation
penalties.

"""

import csv
import os.path
from pyomo.environ import (
    Var,
    Set,
    Param,
    Constraint,
    Expression,
    NonNegativeReals,
    PercentFraction,
    PositiveReals,
    value,
    Reals,
    Any,
    Boolean,
)
import warnings

from gridpath.auxiliary.auxiliary import (
    subset_init_by_param_value,
    subset_init_by_set_membership,
)
from gridpath.auxiliary.db_interface import directories_to_db_values
from gridpath.auxiliary.dynamic_components import headroom_variables, footroom_variables
from gridpath.project.operations.reserves.reserve_aggregation import (
    headroom_provision_rule,
    footroom_provision_rule,
)
from gridpath.project.common_functions import (
    check_if_boundary_type_and_first_timepoint,
    check_if_first_timepoint,
    check_if_last_timepoint,
    check_boundary_type,
    determine_future_timepoint,
)
from gridpath.project.operations.operational_types.common_functions import (
    load_optype_model_data,
    load_hydro_opchars,
    write_tab_file_model_inputs,
    check_for_tmps_to_link,
    validate_opchars,
    validate_hydro_opchars,
    get_prj_temporal_index_opr_inputs_from_db,
    BT_HRZ_INDEX_QUERY_PARAMS,
    ANY_BT_HRZ_INDEX_QUERY_PARAMS,
    load_hydro_bt_hrz_energy_bounds,
    validate_hydro_bt_hrz_energy_bounds,
    TIMEPOINT_INDEX_QUERY_PARAMS,
    load_hydro_tmp_power_bounds,
    validate_hydro_tmp_power_bounds,
    load_hydro_energy_storage,
    validate_hydro_energy_storage,
    HYDRO_ENERGY_STORAGE_COLUMNS,
    get_hydro_ramp_limit_inputs_from_db,
    validate_hydro_ramp_limits,
)
from gridpath.common_functions import create_results_df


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

    +---------------------------------------------------------------------------------------+
    | Sets                                                                                  |
    +=======================================================================================+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                                  |
    |                                                                                       |
    | The set of generators of the :code:`gen_hydro_simplified_water` operational type.     |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS`                                      |
    |                                                                                       |
    | Two-dimensional set with generators of the :code:`gen_hydro_simplified_water`         |
    | operational type and their operational horizons.                                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET`                      |
    |                                                                                       |
    | The subset of :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS` with an energy           |
    | budget (a specified average power fraction). Project-horizons                         |
    | without one only have min/max power bounds.                                           |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND`                       |
    |                                                                                       |
    | Two-dimensional set of gen_hydro projects and the operational                         |
    | timepoints with a minimum gross power bound.                                          |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND`                       |
    |                                                                                       |
    | Two-dimensional set of gen_hydro projects and the operational                         |
    | timepoints with a maximum gross power bound.                                          |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND`                       |
    |                                                                                       |
    | Three-dimensional set of gen_hydro projects and the                                   |
    | balancing-type horizons (of any balancing type) over which a minimum                  |
    | horizon energy bound applies.                                                         |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND`                       |
    |                                                                                       |
    | Three-dimensional set of gen_hydro projects and the                                   |
    | balancing-type horizons (of any balancing type) over which a maximum                  |
    | horizon energy bound applies.                                                         |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS`                                      |
    |                                                                                       |
    | Two-dimensional set of gen_hydro projects and the names of their                      |
    | windowed ramp limits (a direction and an n-hour window each).                         |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ`                               |
    |                                                                                       |
    | Four-dimensional set of ramp limits and the balancing-type horizons                   |
    | (of any balancing type) for which an allowed delta is specified.                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS`                          |
    |                                                                                       |
    | Four-dimensional set of ramp limits, departure timepoints, and every                  |
    | later timepoint within the limit's window (or                                         |
    | :code:`tmp_outside_horizon` at a linear horizon's end).                               |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                                 |
    |                                                                                       |
    | Two-dimensional set of project-timepoints with an energy-storage state:               |
    | an inflow-energy profile and bounds on the stored energy, tracked like a              |
    | storage project's state of charge (from :code:`hydro_energy_storage.tab`).            |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                                         |
    |                                                                                       |
    | Two-dimensional set with generators of the :code:`gen_hydro_simplified_water`         |
    | operational type and their operational timepoints.                                    |
    +---------------------------------------------------------------------------------------+
    | | :code:`GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS`                                      |
    |                                                                                       |
    | Two-dimensional set with generators of the :code:`gen_hydro_simplified_water`         |
    | operational type and their linked timepoints.                                         |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Required Input Params                                                                 |
    +=======================================================================================+
    | | :code:`gen_hydro_simplified_water_max_power_fraction`                               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS`                      |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The project's maximum power output in each operational horizon as a                   |
    | fraction of its available capacity.                                                   |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_min_power_fraction`                               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS`                      |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The project's minimum power output in each operational horizon as a                   |
    | fraction of its available capacity.                                                   |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_average_power_fraction`                           |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET`      |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The project's avarage power output in each operational horizon as a                   |
    | fraction of its capacity (not availability-derated). This is the                      |
    | project's average capacity factor or plant load factor.                               |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Optional Input Params                                                                 |
    +=======================================================================================+
    | | :code:`gen_hydro_simplified_water_min_gross_power_fraction`                         |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND`       |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The minimum gross power (before curtailment) in the timepoint as a                    |
    | fraction of the project's capacity, e.g. a minimum release                            |
    | requirement translated to power.                                                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_max_gross_power_fraction`                         |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND`       |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The maximum gross power (before curtailment) in the timepoint as a                    |
    | fraction of the project's capacity, e.g. a maximum release                            |
    | translated to power. Unlike :code:`gen_hydro_simplified_water_max_power_fraction`,    |
    | which caps turbine output, this caps the total release (output plus                   |
    | curtailment) and can exceed 1.                                                        |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_min_average_gross_power_fraction`                 |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND`       |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The minimum average gross power (before curtailment) over the                         |
    | balancing-type horizon as a fraction of the project's available                       |
    | capacity, i.e. a minimum horizon energy. Unlike the energy budget, it                 |
    | can be specified on any balancing type.                                               |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_max_average_gross_power_fraction`                 |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND`       |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The maximum average gross power (before curtailment) over the                         |
    | balancing-type horizon as a fraction of the project's available                       |
    | capacity, i.e. a maximum horizon energy.                                              |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ramp_limit_up_or_down`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS`                      |
    | | *Within*: :code:`[1, -1]`                                                           |
    |                                                                                       |
    | 1 for an upward ramp limit, -1 for a downward one.                                    |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ramp_limit_n_hours`                               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS`                      |
    | | *Within*: :code:`PositiveReals`                                                     |
    |                                                                                       |
    | The window over which the limit applies: the change in gross power                    |
    | from a timepoint to every timepoint within this many hours after it                   |
    | is limited.                                                                           |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ramp_limit_bt_hrz_allowed_delta_mw`               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ`               |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`inf`                                                              |
    |                                                                                       |
    | The allowed change in gross power (MW) in the limit's direction over                  |
    | its window, by balancing-type horizon; a timepoint in several such                    |
    | horizons gets the most binding (smallest) value.                                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_inflow_energy_mw`                                 |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Energy inflow to the reservoir (MW), i.e. the exogenous water inflow                  |
    | converted with the flow-to-power factor.                                              |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_min_stored_energy_mwh`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Minimum stored energy at the start of the timepoint (and at the end of                |
    | the last timepoint of a linear horizon).                                              |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_max_stored_energy_mwh`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`inf`                                                              |
    |                                                                                       |
    | Maximum stored energy (the usable reservoir volume in MWh).                           |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_starting_stored_energy_mwh`                       |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Optional (sparse): the stored energy at the start of the first timepoint              |
    | of a linear horizon (the analog of a target starting volume); the                     |
    | starting stored energy is otherwise free within its bounds there.                     |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ending_stored_energy_mwh`                         |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Optional (sparse): the required stored energy at the end of the                       |
    | timepoint (the analog of a target ending volume).                                     |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ramp_up_when_on_rate`                             |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`inf`                                                              |
    |                                                                                       |
    | The project's upward ramp rate limit during operations, defined as a                  |
    | fraction of its capacity per minute.                                                  |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_ramp_down_when_on_rate`                           |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`inf`                                                              |
    |                                                                                       |
    | The project's downward ramp rate limit during operations, defined as a                |
    | fraction of its capacity per minute.                                                  |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_aux_consumption_frac_capacity`                    |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`PercentFraction`                                                   |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Auxiliary consumption as a fraction of capacity. This would be                        |
    | incurred in all timepoints when capacity is available.                                |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_aux_consumption_frac_power`                       |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`PercentFraction`                                                   |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Auxiliary consumption as a fraction of gross power output.                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_allow_hydro_tmp_min_power_violation`              |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`Boolean`                                                           |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Whether the project may violate its per-timepoint minimum gross                       |
    | power bound                                                                           |
    | (soft constraint with a penalty) or not (hard constraint).                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_hydro_tmp_min_power_violation_penalty_per_mwh`    |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | The penalty per MWh of per-timepoint minimum gross power bound                        |
    | violation.                                                                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_allow_hydro_tmp_max_power_violation`              |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`Boolean`                                                           |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Whether the project may violate its per-timepoint maximum gross                       |
    | power bound                                                                           |
    | (soft constraint with a penalty) or not (hard constraint).                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_hydro_tmp_max_power_violation_penalty_per_mwh`    |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | The penalty per MWh of per-timepoint maximum gross power bound                        |
    | violation.                                                                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_allow_hydro_hrz_min_energy_violation`             |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`Boolean`                                                           |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Whether the project may violate its horizon minimum energy bound                      |
    | (soft constraint with a penalty) or not (hard constraint).                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_hydro_hrz_min_energy_violation_penalty_per_mwh`   |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | The penalty per MWh of horizon minimum energy bound violation.                        |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_allow_hydro_hrz_max_energy_violation`             |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`Boolean`                                                           |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Whether the project may violate its horizon maximum energy bound                      |
    | (soft constraint with a penalty) or not (hard constraint).                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_hydro_hrz_max_energy_violation_penalty_per_mwh`   |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | The penalty per MWh of horizon maximum energy bound violation.                        |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_allow_hydro_energy_budget_violation`              |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`Boolean`                                                           |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | Whether the project may violate its horizon energy budget                             |
    | (soft constraint with a penalty) or not (hard constraint).                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_hydro_energy_budget_violation_penalty_per_mwh`    |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER`                                  |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    | | *Default*: :code:`0`                                                                |
    |                                                                                       |
    | The penalty per MWh of horizon energy budget violation.                               |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Linked Input Params                                                                   |
    +=======================================================================================+
    | | :code:`gen_hydro_simplified_water_linked_power`                                     |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS`                      |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | The project's power provision in the linked timepoints.                               |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_linked_curtailment`                               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS`                      |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | The project's curtailment in the linked timepoints.                                   |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_linked_upwards_reserves`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS`                      |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | The project's upward reserve provision in the linked timepoints.                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`gen_hydro_simplified_water_linked_downwards_reserves`                        |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS`                      |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | The project's downward reserve provision in the linked timepoints.                    |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Variables                                                                             |
    +=======================================================================================+
    | | :code:`GenHydroSimplifiedWater_Gross_Power_MW`                                      |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    | | *Within*: :code:`Reals`                                                             |
    |                                                                                       |
    | Gross power in MW from this project in each timepoint in which the                    |
    | project is operational (capacity exists and the project is available).                |
    | We'll subtract curtailment and auxiliary consumption from this for                    |
    | load balance purposes.                                                                |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Curtail_MW`                                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Curtailment in MW from this project in each timepoint in which the                    |
    | project is operational (capacity exists and the project is available).                |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Starting_Stored_Energy_MWh`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Energy stored in the reservoir at the start of the timepoint (MWh,                    |
    | relative to the minimum volume).                                                      |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND`       |
    | | *Within*: :code:`NonNegativeReals`                                                  |
    |                                                                                       |
    | Violation of the per-timepoint minimum gross power bound; likewise                    |
    | :code:`GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW` over                       |
    | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND`,                        |
    | :code:`GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh` /                        |
    | :code:`GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh` over the horizon energy  |
    | bound sets, and :code:`GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh` /         |
    | :code:`GenHydroSimplifiedWater_Energy_Budget_Excess_MWh` over                         |
    | :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET`. Each enters its       |
    | constraint through a :code:`*_Expression` that is the variable if the                 |
    | project's :code:`gen_hydro_simplified_water_allow_*_violation` flag is set and 0      |
    | otherwise, and is penalized in the objective at the project's                         |
    | :code:`gen_hydro_simplified_water_hydro_*_violation_penalty_per_mwh`.                 |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Expressions                                                                           |
    +=======================================================================================+
    | | :code:`GenHydroSimplifiedWater_Ending_Stored_Energy_MWh`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    |                                                                                       |
    | Starting stored energy plus (inflow energy minus gross power) times the               |
    | timepoint duration.                                                                   |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Auxiliary_Consumption_MW`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    |                                                                                       |
    | The project's auxiliary consumption (power consumed on-site and not                   |
    | sent to the grid) in each timepoint.                                                  |
    +---------------------------------------------------------------------------------------+

    |

    +---------------------------------------------------------------------------------------+
    | Constraints                                                                           |
    +=======================================================================================+
    | Power                                                                                 |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Max_Power_Constraint`                                |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS`                      |
    |                                                                                       |
    | Limits the power plus upward reserves based on the                                    |
    | :code:`gen_hydro_simplified_water_max_power_fraction` and the available capacity.     |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Min_Power_Constraint`                                |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS`                      |
    |                                                                                       |
    | Power provision minus downward reserves should exceed a certain level                 |
    | based on the :code:`gen_hydro_simplified_water_min_power_fraction` and the available  |
    | capacity.                                                                             |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Energy_Budget_Constraint`                            |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET`      |
    |                                                                                       |
    | The project's average capacity factor in each operational horizon,                    |
    | including curtailment, should match the specified                                     |
    | :code:`gen_hydro_simplified_water_average_power_fraction`.                            |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Min_Gross_Power_Constraint`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND`       |
    |                                                                                       |
    | Gross power must be at least                                                          |
    | :code:`gen_hydro_simplified_water_min_gross_power_fraction` times capacity.           |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Max_Gross_Power_Constraint`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND`       |
    |                                                                                       |
    | Gross power must be at most                                                           |
    | :code:`gen_hydro_simplified_water_max_gross_power_fraction` times capacity.           |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Min_Hrz_Energy_Constraint`                           |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND`       |
    |                                                                                       |
    | The project's gross energy over the balancing-type horizon must be                    |
    | at least :code:`gen_hydro_simplified_water_min_average_gross_power_fraction` times its|
    | capacity times the horizon hours.                                                     |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Max_Hrz_Energy_Constraint`                           |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND`       |
    |                                                                                       |
    | The project's gross energy over the balancing-type horizon must be                    |
    | at most :code:`gen_hydro_simplified_water_max_average_gross_power_fraction` times its |
    | capacity times the horizon hours.                                                     |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Ramp_Limit_Constraint`                               |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS`          |
    |                                                                                       |
    | Limits the change in gross power from the departure timepoint to                      |
    | each timepoint within the window, in the limit's direction, to the                    |
    | allowed delta (the analog of a water flow ramp limit).                                |
    +---------------------------------------------------------------------------------------+
    | Energy-storage state                                                                  |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Stored_Energy_Tracking_Constraint`                   |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    |                                                                                       |
    | Starting stored energy equals the previous timepoint's ending stored                  |
    | energy (starting + (inflow - gross power) x hours); at the first                      |
    | timepoint of a linear horizon it equals the specified starting value if               |
    | there is one, and is otherwise free within the bounds.                                |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Min_Stored_Energy_Constraint`                        |
    | | :code:`GenHydroSimplifiedWater_Max_Stored_Energy_Constraint`                        |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    |                                                                                       |
    | Bounds on the starting stored energy.                                                 |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Last_Tmp_Min_Ending_Stored_Energy_Constraint`        |
    | | :code:`GenHydroSimplifiedWater_Last_Tmp_Max_Ending_Stored_Energy_Constraint`        |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    |                                                                                       |
    | Bounds on the ending stored energy of the last timepoint of a linear                  |
    | horizon (not otherwise bounded through a next timepoint).                             |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Ending_Stored_Energy_Target_Constraint`              |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS`                 |
    |                                                                                       |
    | Where an ending stored energy is specified, the ending stored energy                  |
    | must equal it.                                                                        |
    +---------------------------------------------------------------------------------------+
    | Ramps                                                                                 |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Ramp_Up_Constraint`                                  |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    |                                                                                       |
    | Limits the allowed project upward ramp based on the                                   |
    | :code:`gen_hydro_simplified_water_ramp_up_when_on_rate`.                              |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Ramp_Down_Constraint`                                |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    |                                                                                       |
    | Limits the allowed project downward ramp based on the                                 |
    | :code:`gen_hydro_simplified_water_ramp_down_when_on_rate`.                            |
    +---------------------------------------------------------------------------------------+
    | Curtailment                                                                           |
    +---------------------------------------------------------------------------------------+
    | | :code:`GenHydroSimplifiedWater_Max_Curtailment_Constraint`                          |
    | | *Defined over*: :code:`GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS`                         |
    |                                                                                       |
    | Limits the allowed curtailment to the available power.                                |
    +---------------------------------------------------------------------------------------+

    """
    # Sets
    ###########################################################################

    m.GEN_HYDRO_SIMPLIFIED_WATER = Set(
        within=m.PROJECTS,
        initialize=lambda mod: subset_init_by_param_value(
            mod, "PROJECTS", "operational_type", "gen_hydro_simplified_water"
        ),
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS = Set(dimen=3)

    m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET = Set(
        dimen=3, within=m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND = Set(
        dimen=3, within=m.GEN_HYDRO_SIMPLIFIED_WATER * m.BLN_TYPE_HRZS
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND = Set(
        dimen=3, within=m.GEN_HYDRO_SIMPLIFIED_WATER * m.BLN_TYPE_HRZS
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS = Set(
        dimen=2,
        initialize=lambda mod: subset_init_by_set_membership(
            mod=mod,
            superset="PRJ_OPR_TMPS",
            index=0,
            membership_set=mod.GEN_HYDRO_SIMPLIFIED_WATER,
        ),
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND = Set(
        dimen=2, within=m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND = Set(
        dimen=2, within=m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS = Set(dimen=2)

    # Required Params
    ###########################################################################

    m.gen_hydro_simplified_water_max_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS, within=Reals
    )

    m.gen_hydro_simplified_water_min_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS, within=Reals
    )

    m.gen_hydro_simplified_water_average_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET, within=Reals
    )

    m.gen_hydro_simplified_water_min_gross_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND, within=Reals
    )

    m.gen_hydro_simplified_water_max_gross_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND, within=Reals
    )

    m.gen_hydro_simplified_water_min_average_gross_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND, within=Reals
    )

    m.gen_hydro_simplified_water_max_average_gross_power_fraction = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND, within=Reals
    )

    # Windowed ramp limits (optional): named limits with a direction and an
    # n-hour window, allowed gross power deltas by balancing-type horizon
    m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS = Set(
        dimen=2, within=m.GEN_HYDRO_SIMPLIFIED_WATER * Any
    )

    m.gen_hydro_simplified_water_ramp_limit_up_or_down = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS, within=[1, -1]
    )

    m.gen_hydro_simplified_water_ramp_limit_n_hours = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS, within=PositiveReals
    )

    m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ = Set(
        dimen=4, within=m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS * m.BLN_TYPE_HRZS
    )

    m.gen_hydro_simplified_water_ramp_limit_bt_hrz_allowed_delta_mw = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ,
        within=NonNegativeReals,
        default=float("inf"),
    )

    # Energy-storage state (optional): project-timepoints with an inflow
    # energy profile whose stored energy is tracked like a storage project's
    # state of charge (the energy-units analog of a reservoir mass balance)
    m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS = Set(
        dimen=2, within=m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
    )

    m.gen_hydro_simplified_water_inflow_energy_mw = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, within=NonNegativeReals
    )

    m.gen_hydro_simplified_water_min_stored_energy_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        within=NonNegativeReals,
        default=0,
    )

    m.gen_hydro_simplified_water_max_stored_energy_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        within=NonNegativeReals,
        default=float("inf"),
    )

    # Sparse: only where a target is specified (no default)
    m.gen_hydro_simplified_water_starting_stored_energy_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, within=NonNegativeReals
    )

    m.gen_hydro_simplified_water_ending_stored_energy_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, within=NonNegativeReals
    )

    def tmp_ramp_limit_init(mod):
        """
        Each timepoint gets the allowed delta of the balancing-type horizons
        containing it; the most binding (smallest) if several. One pass over
        the bt-hrz values rather than a scan per timepoint.
        """
        tmp_ramp_limits = {}
        for (
            prj,
            ramp_limit,
            bt,
            hrz,
        ) in mod.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ:
            delta = mod.gen_hydro_simplified_water_ramp_limit_bt_hrz_allowed_delta_mw[
                prj, ramp_limit, bt, hrz
            ]
            for tmp in mod.TMPS_BY_BLN_TYPE_HRZ[bt, hrz]:
                key = (prj, ramp_limit, tmp)
                tmp_ramp_limits[key] = min(tmp_ramp_limits.get(key, delta), delta)

        return tmp_ramp_limits

    m.gen_hydro_simplified_water_ramp_limit_tmp_allowed_delta_mw = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS,
        m.TMPS,
        within=NonNegativeReals,
        default=float("inf"),
        initialize=tmp_ramp_limit_init,
    )

    def ramp_limit_dep_arr_tmps_init(mod):
        """
        For each ramp limit and operational departure timepoint, the
        timepoints within the limit's window along the project's balancing
        type (walk shared with the water system's flow ramp limits).
        """
        dep_arr_tmps = []
        for prj, ramp_limit in mod.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS:
            n_hours = mod.gen_hydro_simplified_water_ramp_limit_n_hours[prj, ramp_limit]
            balancing_type = mod.balancing_type_project[prj]
            for tmp in mod.TMPS:
                if (prj, tmp) not in mod.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS:
                    continue
                for arr_tmp in determine_future_timepoint(
                    mod, tmp, n_hours, balancing_type=balancing_type, keep_tmps=True
                ):
                    dep_arr_tmps.append((prj, ramp_limit, tmp, arr_tmp))

        return dep_arr_tmps

    # No within= domain check: derived from model data by construction
    m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS = Set(
        dimen=4, initialize=ramp_limit_dep_arr_tmps_init
    )

    # Optional Params
    ###########################################################################

    m.gen_hydro_simplified_water_ramp_up_when_on_rate = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=float("inf")
    )

    m.gen_hydro_simplified_water_ramp_down_when_on_rate = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=float("inf")
    )

    m.gen_hydro_simplified_water_aux_consumption_frac_capacity = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=PercentFraction, default=0
    )

    m.gen_hydro_simplified_water_aux_consumption_frac_power = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=PercentFraction, default=0
    )

    # Violation slacks (optional): allow flags and per-MWh penalties
    m.gen_hydro_simplified_water_allow_hydro_tmp_min_power_violation = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=Boolean, default=0
    )

    m.gen_hydro_simplified_water_hydro_tmp_min_power_violation_penalty_per_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=0
    )

    m.gen_hydro_simplified_water_allow_hydro_tmp_max_power_violation = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=Boolean, default=0
    )

    m.gen_hydro_simplified_water_hydro_tmp_max_power_violation_penalty_per_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=0
    )

    m.gen_hydro_simplified_water_allow_hydro_hrz_min_energy_violation = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=Boolean, default=0
    )

    m.gen_hydro_simplified_water_hydro_hrz_min_energy_violation_penalty_per_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=0
    )

    m.gen_hydro_simplified_water_allow_hydro_hrz_max_energy_violation = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=Boolean, default=0
    )

    m.gen_hydro_simplified_water_hydro_hrz_max_energy_violation_penalty_per_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=0
    )

    m.gen_hydro_simplified_water_allow_hydro_energy_budget_violation = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=Boolean, default=0
    )

    m.gen_hydro_simplified_water_hydro_energy_budget_violation_penalty_per_mwh = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER, within=NonNegativeReals, default=0
    )

    # Linked Params
    ###########################################################################

    m.gen_hydro_simplified_water_linked_power = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS, within=Reals
    )

    m.gen_hydro_simplified_water_linked_curtailment = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS, within=NonNegativeReals
    )

    m.gen_hydro_simplified_water_linked_upwards_reserves = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS, within=NonNegativeReals
    )

    m.gen_hydro_simplified_water_linked_downwards_reserves = Param(
        m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS, within=NonNegativeReals
    )

    # Variables
    ###########################################################################

    m.GenHydroSimplifiedWater_Gross_Power_MW = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, within=Reals
    )

    m.GenHydroSimplifiedWater_Curtail_MW = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, within=NonNegativeReals
    )

    # Violation slacks
    m.GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND, within=NonNegativeReals
    )
    m.GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND, within=NonNegativeReals
    )
    m.GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND, within=NonNegativeReals
    )
    m.GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND, within=NonNegativeReals
    )
    m.GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET,
        within=NonNegativeReals,
    )
    m.GenHydroSimplifiedWater_Energy_Budget_Excess_MWh = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET,
        within=NonNegativeReals,
    )

    # Expressions
    ###########################################################################

    def upwards_reserve_rule(mod, g, tmp):
        return headroom_provision_rule(d, mod, g, tmp)

    m.GenHydroSimplifiedWater_Upwards_Reserves_MW = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=upwards_reserve_rule
    )

    def downwards_reserve_rule(mod, g, tmp):
        return footroom_provision_rule(d, mod, g, tmp)

    m.GenHydroSimplifiedWater_Downwards_Reserves_MW = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=downwards_reserve_rule
    )

    def auxiliary_consumption_rule(mod, g, tmp):
        """
        **Expression Name**: GenHydroSimplifiedWater_Auxiliary_Consumption_MW
        **Defined Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
        """
        return (
            mod.Capacity_MW[g, mod.period[tmp]]
            * mod.Availability_Derate[g, tmp]
            * mod.gen_hydro_simplified_water_aux_consumption_frac_capacity[g]
            + mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
            * mod.gen_hydro_simplified_water_aux_consumption_frac_power[g]
        )

    m.GenHydroSimplifiedWater_Auxiliary_Consumption_MW = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=auxiliary_consumption_rule
    )

    # Violation expressions: the slack variable if the project may violate
    # the constraint, 0 otherwise (a hard constraint)
    def violation_expression(allow_param, violation_var):
        def rule(mod, g, *index):
            if getattr(mod, allow_param)[g]:
                return getattr(mod, violation_var)[(g,) + index]
            return 0

        return rule

    m.GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_tmp_min_power_violation",
            "GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW",
        ),
    )
    m.GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_tmp_max_power_violation",
            "GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW",
        ),
    )
    m.GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_hrz_min_energy_violation",
            "GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh",
        ),
    )
    m.GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_hrz_max_energy_violation",
            "GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh",
        ),
    )
    m.GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_energy_budget_violation",
            "GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh",
        ),
    )
    m.GenHydroSimplifiedWater_Energy_Budget_Excess_MWh_Expression = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET,
        rule=violation_expression(
            "gen_hydro_simplified_water_allow_hydro_energy_budget_violation",
            "GenHydroSimplifiedWater_Energy_Budget_Excess_MWh",
        ),
    )

    # Constraints
    ###########################################################################

    m.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh = Var(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, within=NonNegativeReals
    )

    def ending_stored_energy_rule(mod, g, tmp):
        """
        **Expression Name**: GenHydroSimplifiedWater_Ending_Stored_Energy_MWh
        **Defined Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

        Stored energy at the end of the timepoint: the starting stored energy
        plus the inflow energy minus the gross power (turbined plus
        curtailed, i.e. the total release), times the timepoint duration.
        """
        return (
            mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[g, tmp]
            + (
                mod.gen_hydro_simplified_water_inflow_energy_mw[g, tmp]
                - mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
            )
            * mod.hrs_in_tmp[tmp]
        )

    m.GenHydroSimplifiedWater_Ending_Stored_Energy_MWh = Expression(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, rule=ending_stored_energy_rule
    )

    m.GenHydroSimplifiedWater_Max_Power_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=max_power_rule
    )

    m.GenHydroSimplifiedWater_Min_Power_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=min_power_rule
    )

    m.GenHydroSimplifiedWater_Energy_Budget_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET,
        rule=energy_budget_rule,
    )

    m.GenHydroSimplifiedWater_Min_Gross_Power_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND,
        rule=min_gross_power_rule,
    )

    m.GenHydroSimplifiedWater_Max_Gross_Power_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND,
        rule=max_gross_power_rule,
    )

    m.GenHydroSimplifiedWater_Min_Hrz_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND,
        rule=min_hrz_energy_rule,
    )

    m.GenHydroSimplifiedWater_Max_Hrz_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND,
        rule=max_hrz_energy_rule,
    )

    m.GenHydroSimplifiedWater_Ramp_Limit_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS, rule=ramp_limit_rule
    )

    m.GenHydroSimplifiedWater_Ramp_Up_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=ramp_up_rule
    )

    m.GenHydroSimplifiedWater_Ramp_Down_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=ramp_down_rule
    )

    m.GenHydroSimplifiedWater_Max_Curtailment_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS, rule=max_curtailment_rule
    )

    m.GenHydroSimplifiedWater_Stored_Energy_Tracking_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        rule=stored_energy_tracking_rule,
    )

    m.GenHydroSimplifiedWater_Min_Stored_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, rule=min_stored_energy_rule
    )

    m.GenHydroSimplifiedWater_Max_Stored_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS, rule=max_stored_energy_rule
    )

    m.GenHydroSimplifiedWater_Last_Tmp_Min_Ending_Stored_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        rule=last_tmp_min_ending_stored_energy_rule,
    )

    m.GenHydroSimplifiedWater_Last_Tmp_Max_Ending_Stored_Energy_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        rule=last_tmp_max_ending_stored_energy_rule,
    )

    m.GenHydroSimplifiedWater_Ending_Stored_Energy_Target_Constraint = Constraint(
        m.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS,
        rule=ending_stored_energy_target_rule,
    )


# Constraint Formulation Rules
###############################################################################


def max_power_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Max_Power_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS

    Power plus upward reserves shall not exceed the maximum power output.
    The maximum power output (fraction) is a user input that is specified
    by horizon. If the unit is unavailable, it will be further de-rated.

    Example: The maximum power is 90% of the installed capacity in horizon
    1, which represents a winter week. If the installed capacity during the
    timepoint (period) of interest (which can be a user input or a decision
    variable, depending on the capacity type) is 1,000 MW and the project is
    fully available, the project's maximum power output is 900 MW.
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp]
        + mod.GenHydroSimplifiedWater_Upwards_Reserves_MW[g, tmp]
        <= mod.gen_hydro_simplified_water_max_power_fraction[
            g,
            mod.balancing_type_project[g],
            mod.horizon[tmp, mod.balancing_type_project[g]],
        ]
        * mod.Capacity_MW[g, mod.period[tmp]]
        * mod.Availability_Derate[g, tmp]
    )


def min_power_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Min_Power_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS

    Power minus downward reserves must exceed the minimum power output.
    The minimum power output (fraction) is a user input that is specified
    by horizon. If the unit is unavailable, it will be further de-rated.

    Example: The minimum power is 30% of the installed capacity in horizon
    1, which represents a winter week. If the installed capacity during the
    timepoint (period) of interest (which can be a user input or a decision
    variable, depending on the capacity type) is 1,000 MW and the project is
    fully available, the project's minimum power output is 300 MW.
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Downwards_Reserves_MW[g, tmp]
        >= mod.gen_hydro_simplified_water_min_power_fraction[
            g,
            mod.balancing_type_project[g],
            mod.horizon[tmp, mod.balancing_type_project[g]],
        ]
        * mod.Capacity_MW[g, mod.period[tmp]]
        * mod.Availability_Derate[g, tmp]
    )


def energy_budget_rule(mod, g, bt, h):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Energy_Budget_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET

    The sum of hydro energy output within a horizon must match the horizon's
    hydro energy budget. The budget is optional: project-horizons without a
    specified average power fraction are not in the constraint's index set
    and are bounded only by their min and max power fractions.

    The budget is calculated by multiplying the
    user-specified average power fraction (i.e. the average capacity factor)
    for that horizon with the product of the matching period's installed
    capacity (which can be a user input or a decision variable, depending on
    the capacity type) and the number of hours in that horizon.

    Unlike :code:`gen_hydro`, availability derates do NOT reduce the budget:
    the budget is the energy equivalent of the water that must be released
    over the horizon, and water passes (as curtailment, i.e. spill) whether
    or not the turbines are available. Availability limits only the net
    power output (see the max power constraint).

    Example: The average power fraction is 50% of the installed capacity in
    horizon 1, which represents a winter week. If the installed capacity
    during the period of interest is 1,000 MW and there are 168 hours in
    the horizon (1 week), the hydro budget for this horizon is
    0.5 * 1,000 MW * 168 h = 84,000 MWh, regardless of availability.
    """
    return sum(
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp] * mod.hrs_in_tmp[tmp]
        for tmp in mod.TMPS_BY_BLN_TYPE_HRZ[bt, h]
    ) + mod.GenHydroSimplifiedWater_Energy_Budget_Shortfall_MWh_Expression[
        g, bt, h
    ] - mod.GenHydroSimplifiedWater_Energy_Budget_Excess_MWh_Expression[
        g, bt, h
    ] == sum(
        mod.gen_hydro_simplified_water_average_power_fraction[g, bt, h]
        * mod.Capacity_MW[g, mod.period[tmp]]
        * mod.hrs_in_tmp[tmp]
        for tmp in mod.TMPS_BY_BLN_TYPE_HRZ[bt, h]
    )


def min_gross_power_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Min_Gross_Power_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND

    Gross power (output before curtailment, the total-release analog) must be
    at least the minimum gross power fraction times the capacity (not derated by availability, since
    water passes whether or not the turbines are available).
    A minimum release can be met by spill, so this bounds gross power rather
    than turbine output and carries no reserve terms.
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        + mod.GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW_Expression[g, tmp]
        >= mod.gen_hydro_simplified_water_min_gross_power_fraction[g, tmp]
        * mod.Capacity_MW[g, mod.period[tmp]]
    )


def max_gross_power_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Max_Gross_Power_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND

    Gross power (output before curtailment, the total-release analog) must be
    at most the maximum gross power fraction times the capacity (not derated by availability, since
    water passes whether or not the turbines are available).
    Unlike the horizon-level :code:`gen_hydro_simplified_water_max_power_fraction`, which caps
    turbine output, this caps the total release, so the fraction can exceed 1.
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW_Expression[g, tmp]
        <= mod.gen_hydro_simplified_water_max_gross_power_fraction[g, tmp]
        * mod.Capacity_MW[g, mod.period[tmp]]
    )


def ramp_limit_rule(mod, g, ramp_limit, tmp, future_tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Ramp_Limit_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS

    The change in gross power (the total-release analog) from the departure
    timepoint to each timepoint within the limit's window, in the limit's
    direction (up: future minus departure; down: departure minus future),
    may not exceed the allowed delta for the departure timepoint. Skipped
    where the window runs past a linear horizon's end, where no delta is
    specified for the departure timepoint, and for the trivial self-pair.
    """
    if future_tmp == "tmp_outside_horizon" or future_tmp == tmp:
        return Constraint.Skip
    allowed_delta = mod.gen_hydro_simplified_water_ramp_limit_tmp_allowed_delta_mw[
        g, ramp_limit, tmp
    ]
    if allowed_delta == float("inf"):
        return Constraint.Skip
    if (g, future_tmp) not in mod.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS:
        return Constraint.Skip
    return (
        mod.gen_hydro_simplified_water_ramp_limit_up_or_down[g, ramp_limit]
        * (
            mod.GenHydroSimplifiedWater_Gross_Power_MW[g, future_tmp]
            - mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        )
        <= allowed_delta
    )


def hrz_energy_terms(mod, g, bt, h):
    """
    Gross energy over the balancing-type horizon and the available-capacity
    energy it is bounded against, for the horizon energy bounds. Only the
    project's operational timepoints in the horizon count; returns None
    when there are none (the bound is then skipped).
    """
    tmps = [
        tmp
        for tmp in mod.TMPS_BY_BLN_TYPE_HRZ[bt, h]
        if (g, tmp) in mod.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
    ]
    if not tmps:
        return None
    gross_energy = sum(
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp] * mod.hrs_in_tmp[tmp]
        for tmp in tmps
    )
    # Not derated by availability: these bound the water release, which passes
    # (as curtailment) whether or not the turbines are available
    capacity_energy = sum(
        mod.Capacity_MW[g, mod.period[tmp]] * mod.hrs_in_tmp[tmp] for tmp in tmps
    )
    return gross_energy, capacity_energy


def min_hrz_energy_rule(mod, g, bt, h):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Min_Hrz_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND

    The gross energy (before curtailment) over the balancing-type horizon
    must be at least the minimum average gross power fraction times the
    capacity energy (not derated by availability). Unlike the energy budget, the horizon can be
    of any balancing type, so e.g. a daily-budget project can carry
    half-day minimum energy requirements (the analog of a minimum average
    flow requirement).
    """
    terms = hrz_energy_terms(mod, g, bt, h)
    if terms is None:
        return Constraint.Skip
    gross_energy, capacity_energy = terms
    return (
        gross_energy
        + mod.GenHydroSimplifiedWater_Hrz_Min_Energy_Violation_MWh_Expression[g, bt, h]
        >= mod.gen_hydro_simplified_water_min_average_gross_power_fraction[g, bt, h]
        * capacity_energy
    )


def max_hrz_energy_rule(mod, g, bt, h):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Max_Hrz_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND

    The gross energy (before curtailment) over the balancing-type horizon
    must be at most the maximum average gross power fraction times the
    capacity energy (not derated by availability; the analog of a maximum
    average flow).
    """
    terms = hrz_energy_terms(mod, g, bt, h)
    if terms is None:
        return Constraint.Skip
    gross_energy, capacity_energy = terms
    return (
        gross_energy
        - mod.GenHydroSimplifiedWater_Hrz_Max_Energy_Violation_MWh_Expression[g, bt, h]
        <= mod.gen_hydro_simplified_water_max_average_gross_power_fraction[g, bt, h]
        * capacity_energy
    )


def _is_open_horizon_start(mod, g, tmp):
    """First timepoint of a linear or linked horizon of the project's
    balancing type: the stored energy has no previous timepoint to track."""
    bt = mod.balancing_type_project[g]
    return check_if_first_timepoint(mod=mod, tmp=tmp, balancing_type=bt) and (
        check_boundary_type(mod=mod, tmp=tmp, balancing_type=bt, boundary_type="linear")
        or check_boundary_type(
            mod=mod, tmp=tmp, balancing_type=bt, boundary_type="linked"
        )
    )


def _is_open_horizon_end(mod, g, tmp):
    """Last timepoint of a linear or linked horizon: its ending stored energy
    is not bounded through a next timepoint's tracking constraint."""
    bt = mod.balancing_type_project[g]
    return check_if_last_timepoint(mod=mod, tmp=tmp, balancing_type=bt) and (
        check_boundary_type(mod=mod, tmp=tmp, balancing_type=bt, boundary_type="linear")
        or check_boundary_type(
            mod=mod, tmp=tmp, balancing_type=bt, boundary_type="linked"
        )
    )


def stored_energy_tracking_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Stored_Energy_Tracking_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

    The stored energy at the start of a timepoint equals the stored energy at
    the end of the previous timepoint. At the first timepoint of a linear (or
    linked) horizon the starting stored energy is fixed to the specified
    starting value if there is one, and is otherwise free within the bounds.
    """
    if _is_open_horizon_start(mod, g, tmp):
        if (g, tmp) in mod.gen_hydro_simplified_water_starting_stored_energy_mwh:
            return (
                mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[g, tmp]
                == mod.gen_hydro_simplified_water_starting_stored_energy_mwh[g, tmp]
            )
        return Constraint.Skip
    prev = mod.prev_tmp[tmp, mod.balancing_type_project[g]]
    if (g, prev) not in mod.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS:
        return Constraint.Skip
    return (
        mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[g, tmp]
        == mod.GenHydroSimplifiedWater_Ending_Stored_Energy_MWh[g, prev]
    )


def min_stored_energy_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Min_Stored_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

    Starting stored energy at least the minimum (the variable's domain
    already enforces a zero minimum).
    """
    min_mwh = mod.gen_hydro_simplified_water_min_stored_energy_mwh[g, tmp]
    if min_mwh <= 0:
        return Constraint.Skip
    return mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[g, tmp] >= min_mwh


def max_stored_energy_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Max_Stored_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

    Starting stored energy at most the maximum (skipped when unbounded).
    """
    max_mwh = mod.gen_hydro_simplified_water_max_stored_energy_mwh[g, tmp]
    if max_mwh == float("inf"):
        return Constraint.Skip
    return mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[g, tmp] <= max_mwh


def last_tmp_min_ending_stored_energy_rule(mod, g, tmp):
    """
    **Constraint Name**:
    GenHydroSimplifiedWater_Last_Tmp_Min_Ending_Stored_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

    At the last timepoint of a linear (or linked) horizon the ending stored
    energy is not bounded through a next timepoint, so bound it explicitly.
    """
    if not _is_open_horizon_end(mod, g, tmp):
        return Constraint.Skip
    return (
        mod.GenHydroSimplifiedWater_Ending_Stored_Energy_MWh[g, tmp]
        >= mod.gen_hydro_simplified_water_min_stored_energy_mwh[g, tmp]
    )


def last_tmp_max_ending_stored_energy_rule(mod, g, tmp):
    """
    **Constraint Name**:
    GenHydroSimplifiedWater_Last_Tmp_Max_Ending_Stored_Energy_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS
    """
    if not _is_open_horizon_end(mod, g, tmp):
        return Constraint.Skip
    max_mwh = mod.gen_hydro_simplified_water_max_stored_energy_mwh[g, tmp]
    if max_mwh == float("inf"):
        return Constraint.Skip
    return mod.GenHydroSimplifiedWater_Ending_Stored_Energy_MWh[g, tmp] <= max_mwh


def ending_stored_energy_target_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Ending_Stored_Energy_Target_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS

    Where an ending stored energy is specified (typically the last timepoint
    of a horizon, the analog of a reservoir's target ending volume), the
    ending stored energy must equal it.
    """
    if (g, tmp) not in mod.gen_hydro_simplified_water_ending_stored_energy_mwh:
        return Constraint.Skip
    return (
        mod.GenHydroSimplifiedWater_Ending_Stored_Energy_MWh[g, tmp]
        == mod.gen_hydro_simplified_water_ending_stored_energy_mwh[g, tmp]
    )


def ramp_up_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Ramp_Up_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS

    Difference between power generation of consecutive timepoints, adjusted
    for reserve provision in current and previous timepoint, has to obey
    ramp up rate limits.

    We assume that a unit has to reach its setpoint at the start of the
    timepoint; as such, the ramping between 2 timepoints is assumed to
    take place during the duration of the first timepoint, and the
    ramp rate limit is adjusted for the duration of the first timepoint.
    """
    if check_if_boundary_type_and_first_timepoint(
        mod=mod,
        tmp=tmp,
        balancing_type=mod.balancing_type_project[g],
        boundary_type="linear",
    ):
        return Constraint.Skip
    else:
        if check_if_boundary_type_and_first_timepoint(
            mod=mod,
            tmp=tmp,
            balancing_type=mod.balancing_type_project[g],
            boundary_type="linked",
        ):
            prev_tmp_hrs_in_tmp = mod.hrs_in_linked_tmp[0]
            prev_tmp_power = mod.gen_hydro_simplified_water_linked_power[g, 0]
            prev_tmp_curtailment = mod.gen_hydro_simplified_water_linked_curtailment[
                g, 0
            ]
            prev_tmp_downwards_reserves = (
                mod.gen_hydro_simplified_water_linked_downwards_reserves[g, 0]
            )
        else:
            prev_tmp_hrs_in_tmp = mod.hrs_in_tmp[
                mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
            prev_tmp_power = mod.GenHydroSimplifiedWater_Gross_Power_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
            prev_tmp_downwards_reserves = (
                mod.GenHydroSimplifiedWater_Downwards_Reserves_MW[
                    g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
                ]
            )
            prev_tmp_curtailment = mod.GenHydroSimplifiedWater_Curtail_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
        if mod.gen_hydro_simplified_water_ramp_up_when_on_rate[g] == float("inf"):
            return Constraint.Skip
        else:
            return (
                mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
                + mod.GenHydroSimplifiedWater_Upwards_Reserves_MW[g, tmp]
            ) - (
                prev_tmp_power + prev_tmp_curtailment - prev_tmp_downwards_reserves
            ) <= mod.gen_hydro_simplified_water_ramp_up_when_on_rate[
                g
            ] * 60 * prev_tmp_hrs_in_tmp * mod.Capacity_MW[
                g, mod.period[tmp]
            ] * mod.Availability_Derate[
                g, tmp
            ]


def ramp_down_rule(mod, g, tmp):
    """
    **Constraint Name**: GenHydroSimplifiedWater_Ramp_Down_Constraint
    **Enforced Over**: GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS

    Difference between power generation of consecutive timepoints, adjusted
    for reserve provision in current and previous timepoint, has to obey
    ramp down rate limits.

    We assume that a unit has to reach its setpoint at the start of the
    timepoint; as such, the ramping between 2 timepoints is assumed to
    take place during the duration of the first timepoint, and the
    ramp rate limit is adjusted for the duration of the first timepoint.
    """
    if check_if_boundary_type_and_first_timepoint(
        mod=mod,
        tmp=tmp,
        balancing_type=mod.balancing_type_project[g],
        boundary_type="linear",
    ):
        return Constraint.Skip
    else:
        if check_if_boundary_type_and_first_timepoint(
            mod=mod,
            tmp=tmp,
            balancing_type=mod.balancing_type_project[g],
            boundary_type="linked",
        ):
            prev_tmp_hrs_in_tmp = mod.hrs_in_linked_tmp[0]
            prev_tmp_power = mod.gen_hydro_simplified_water_linked_power[g, 0]
            prev_tmp_curtailment = mod.gen_hydro_simplified_water_linked_curtailment[
                g, 0
            ]
            prev_tmp_upwards_reserves = (
                mod.gen_hydro_simplified_water_linked_upwards_reserves[g, 0]
            )
        else:
            prev_tmp_hrs_in_tmp = mod.hrs_in_tmp[
                mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
            prev_tmp_power = mod.GenHydroSimplifiedWater_Gross_Power_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
            prev_tmp_upwards_reserves = mod.GenHydroSimplifiedWater_Upwards_Reserves_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
            prev_tmp_curtailment = mod.GenHydroSimplifiedWater_Curtail_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]

        if mod.gen_hydro_simplified_water_ramp_down_when_on_rate[g] == float("inf"):
            return Constraint.Skip
        else:
            return (
                mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
                - mod.GenHydroSimplifiedWater_Downwards_Reserves_MW[g, tmp]
            ) - (
                prev_tmp_power + prev_tmp_curtailment + prev_tmp_upwards_reserves
            ) >= -mod.gen_hydro_simplified_water_ramp_down_when_on_rate[
                g
            ] * 60 * prev_tmp_hrs_in_tmp * mod.Capacity_MW[
                g, mod.period[tmp]
            ] * mod.Availability_Derate[
                g, tmp
            ]


def max_curtailment_rule(mod, g, tmp):
    """
    Can't curtail more than the available power (i.e. can't act as net load).
    """
    return (
        mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp]
        <= mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
    )


# Operational Type Methods
###############################################################################


def power_provision_rule(mod, g, tmp):
    """
    Power provision from curtailable hydro is the gross power minus
    curtailment.
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp]
        - mod.GenHydroSimplifiedWater_Auxiliary_Consumption_MW[g, tmp]
    )


def variable_om_cost_rule(mod, g, tmp):
    """
    Variable cost is incurred on all power produced (including what's
    curtailed).
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        * mod.variable_om_cost_per_mwh[g]
    )


def variable_om_by_period_cost_rule(mod, prj, tmp):
    """ """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[prj, tmp]
        * mod.variable_om_cost_per_mwh_by_period[prj, mod.period[tmp]]
    )


def variable_om_by_timepoint_cost_rule(mod, prj, tmp):
    """ """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[prj, tmp]
        * mod.variable_om_cost_per_mwh_by_timepoint[prj, tmp]
    )


def scheduled_curtailment_rule(mod, g, tmp):
    """ """
    return mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp]


def curtailment_cost_rule(mod, g, tmp):
    """ """
    return mod.GenHydroSimplifiedWater_Curtail_MW[g, tmp] * (
        mod.curtailment_cost_per_powerunithour[g, mod.period[tmp]]
        if (g, mod.period[tmp]) in mod.CURTAILMENT_COST_PRJ_PRDS
        else 0
    )


def power_delta_rule(mod, g, tmp):
    """
    This rule is only used in tuning costs, so fine to skip for linked
    horizon's first timepoint.
    """
    if check_if_first_timepoint(
        mod=mod, tmp=tmp, balancing_type=mod.balancing_type_project[g]
    ) and (
        check_boundary_type(
            mod=mod,
            tmp=tmp,
            balancing_type=mod.balancing_type_project[g],
            boundary_type="linear",
        )
        or check_boundary_type(
            mod=mod,
            tmp=tmp,
            balancing_type=mod.balancing_type_project[g],
            boundary_type="linked",
        )
    ):
        pass
    else:
        return (
            mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
            - mod.GenHydroSimplifiedWater_Gross_Power_MW[
                g, mod.prev_tmp[tmp, mod.balancing_type_project[g]]
            ]
        )


def capacity_providing_inertia_rule(mod, g, tmp):
    """
    Capacity providing inertia for GEN_hydro project is set to be
    equal to the capacity engaged (This is assumed to be sum of the power
    output and the headroom available or the sum of the capacity of the
    engaged turbines)
    """
    return (
        mod.GenHydroSimplifiedWater_Gross_Power_MW[g, tmp]
        + mod.GenHydroSimplifiedWater_Upwards_Reserves_MW[g, tmp]
    )


# Input-Output
###############################################################################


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

    :param m:
    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :return:
    """

    # Determine list of projects load params from projects.tab (optional
    # ramp rates)
    projects = load_optype_model_data(
        mod=m,
        data_portal=data_portal,
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type="gen_hydro_simplified_water",
    )

    # Load hydro operational data from hydro-specific input files
    load_hydro_opchars(
        data_portal=data_portal,
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type="gen_hydro_simplified_water",
        projects=projects,
        budget_optional=True,
    )

    # Optional energy-storage state
    load_hydro_energy_storage(
        data_portal=data_portal,
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type="gen_hydro_simplified_water",
        projects=projects,
    )

    # Optional per-timepoint gross power bounds
    load_hydro_tmp_power_bounds(
        data_portal=data_portal,
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type="gen_hydro_simplified_water",
        projects=projects,
    )

    # Optional horizon energy bounds (any balancing type)
    load_hydro_bt_hrz_energy_bounds(
        data_portal=data_portal,
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
        op_type="gen_hydro_simplified_water",
        projects=projects,
    )

    # Optional windowed ramp limits
    inputs_directory = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
    )
    ramp_limits_fname = os.path.join(inputs_directory, "hydro_ramp_limits.tab")
    if os.path.exists(ramp_limits_fname):
        data_portal.load(
            filename=ramp_limits_fname,
            index=m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS,
            param=(
                m.gen_hydro_simplified_water_ramp_limit_up_or_down,
                m.gen_hydro_simplified_water_ramp_limit_n_hours,
            ),
        )
    ramp_limit_values_fname = os.path.join(
        inputs_directory, "hydro_ramp_limit_values.tab"
    )
    if os.path.exists(ramp_limit_values_fname):
        data_portal.load(
            filename=ramp_limit_values_fname,
            index=m.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ,
            param=m.gen_hydro_simplified_water_ramp_limit_bt_hrz_allowed_delta_mw,
        )

    # Linked timepoint params
    linked_inputs_filename = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
        "gen_hydro_simplified_water_linked_timepoint_params.tab",
    )
    if os.path.exists(linked_inputs_filename):
        data_portal.load(
            filename=linked_inputs_filename,
            index=m.GEN_HYDRO_SIMPLIFIED_WATER_LINKED_TMPS,
            param=(
                m.gen_hydro_simplified_water_linked_power,
                m.gen_hydro_simplified_water_linked_curtailment,
                m.gen_hydro_simplified_water_linked_upwards_reserves,
                m.gen_hydro_simplified_water_linked_downwards_reserves,
            ),
        )


def add_to_prj_tmp_results(mod):
    results_columns = [
        "gross_power_mw",
        "scheduled_curtailment_mw",
        "auxiliary_consumption_mw",
        "gross_power_min_violation_mw",
        "gross_power_max_violation_mw",
        "starting_energy_mwh",
    ]

    def stored_energy_value(prj, tmp):
        if (prj, tmp) in mod.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS:
            return value(
                mod.GenHydroSimplifiedWater_Starting_Stored_Energy_MWh[prj, tmp]
            )
        return float("nan")

    def violation_value(expression, prj, tmp):
        # NaN (not None) where the project-timepoint has no such bound, so
        # the results column stays numeric
        if (prj, tmp) in expression:
            return value(expression[prj, tmp])
        return float("nan")

    data = [
        [
            prj,
            tmp,
            value(mod.GenHydroSimplifiedWater_Gross_Power_MW[prj, tmp]),
            value(mod.GenHydroSimplifiedWater_Curtail_MW[prj, tmp]),
            value(mod.GenHydroSimplifiedWater_Auxiliary_Consumption_MW[prj, tmp]),
            violation_value(
                mod.GenHydroSimplifiedWater_Tmp_Min_Power_Violation_MW_Expression,
                prj,
                tmp,
            ),
            violation_value(
                mod.GenHydroSimplifiedWater_Tmp_Max_Power_Violation_MW_Expression,
                prj,
                tmp,
            ),
            stored_energy_value(prj, tmp),
        ]
        for (prj, tmp) in mod.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
    ]

    optype_dispatch_df = create_results_df(
        index_columns=["project", "timepoint"],
        results_columns=results_columns,
        data=data,
    )

    return results_columns, optype_dispatch_df


def export_results(
    mod,
    d,
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    """

    :param scenario_directory:
    :param subproblem:
    :param stage:
    :param mod:
    :param d:
    :return:
    """

    # Dispatch results added to project_timepoint.csv via add_to_prj_tmp_results()

    # If there's a linked_subproblems_map CSV file, check which of the
    # current subproblem TMPS we should export results for to link to the
    # next subproblem
    tmps_to_link, tmp_linked_tmp_dict = check_for_tmps_to_link(
        scenario_directory=scenario_directory, subproblem=subproblem, stage=stage
    )

    # If the list of timepoints to link is not empty, write the linked
    # timepoint results for this module in the next subproblem's input
    # directory
    if tmps_to_link:
        next_subproblem = str(int(subproblem) + 1)

        # Export params by project and timepoint
        with open(
            os.path.join(
                scenario_directory,
                next_subproblem,
                stage,
                "inputs",
                "gen_hydro_simplified_water_linked_timepoint_params.tab",
            ),
            "w",
            newline="",
        ) as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")
            writer.writerow(
                [
                    "project",
                    "linked_timepoint",
                    "linked_provide_power",
                    "linked_curtailment",
                    "linked_upward_reserves",
                    "linked_downward_reserves",
                ]
            )
            for p, tmp in sorted(mod.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS):
                if tmp in tmps_to_link:
                    writer.writerow(
                        [
                            p,
                            tmp_linked_tmp_dict[tmp],
                            max(
                                value(
                                    mod.GenHydroSimplifiedWater_Gross_Power_MW[p, tmp]
                                ),
                                0,
                            ),
                            max(
                                value(mod.GenHydroSimplifiedWater_Curtail_MW[p, tmp]), 0
                            ),
                            max(
                                value(
                                    mod.GenHydroSimplifiedWater_Upwards_Reserves_MW[
                                        p, tmp
                                    ]
                                ),
                                0,
                            ),
                            max(
                                value(
                                    mod.GenHydroSimplifiedWater_Downwards_Reserves_MW[
                                        p, tmp
                                    ]
                                ),
                                0,
                            ),
                        ]
                    )


# Database
###############################################################################


def get_model_inputs_from_database(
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
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return: cursor object with query results
    """
    (
        db_weather_iteration,
        db_hydro_iteration,
        db_availability_iteration,
        db_subproblem,
        db_stage,
    ) = directories_to_db_values(
        weather_iteration, hydro_iteration, availability_iteration, subproblem, stage
    )

    prj_bt_hrz_data = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=db_weather_iteration,
        hydro_iteration=db_hydro_iteration,
        availability_iteration=db_availability_iteration,
        subproblem=db_subproblem,
        stage=db_stage,
        conn=conn,
        op_type="gen_hydro_simplified_water",
        table="inputs_project_hydro_operational_chars",
        subscenario_id_column="hydro_operational_chars_scenario_id",
        data_column="average_power_fraction, min_power_fraction, " "max_power_fraction",
        opr_index_dict=BT_HRZ_INDEX_QUERY_PARAMS,
    )

    prj_bt_hrz_energy_bounds = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=db_weather_iteration,
        hydro_iteration=db_hydro_iteration,
        availability_iteration=db_availability_iteration,
        subproblem=db_subproblem,
        stage=db_stage,
        conn=conn,
        op_type="gen_hydro_simplified_water",
        table="inputs_project_hydro_bt_hrz_energy_bounds",
        subscenario_id_column="hydro_bt_hrz_energy_bounds_scenario_id",
        data_column="min_average_gross_power_fraction, "
        "max_average_gross_power_fraction",
        opr_index_dict=ANY_BT_HRZ_INDEX_QUERY_PARAMS,
    )

    prj_tmp_power_bounds = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=db_weather_iteration,
        hydro_iteration=db_hydro_iteration,
        availability_iteration=db_availability_iteration,
        subproblem=db_subproblem,
        stage=db_stage,
        conn=conn,
        op_type="gen_hydro_simplified_water",
        table="inputs_project_hydro_tmp_power_bounds",
        subscenario_id_column="hydro_tmp_power_bounds_scenario_id",
        data_column="min_gross_power_fraction, max_gross_power_fraction",
        opr_index_dict=TIMEPOINT_INDEX_QUERY_PARAMS,
    )

    ramp_limits, ramp_limit_values = get_hydro_ramp_limit_inputs_from_db(
        subscenarios, db_subproblem, db_stage, conn, "gen_hydro_simplified_water"
    )

    prj_energy_storage = get_prj_temporal_index_opr_inputs_from_db(
        subscenarios=subscenarios,
        weather_iteration=db_weather_iteration,
        hydro_iteration=db_hydro_iteration,
        availability_iteration=db_availability_iteration,
        subproblem=db_subproblem,
        stage=db_stage,
        conn=conn,
        op_type="gen_hydro_simplified_water",
        table="inputs_project_hydro_energy_storage",
        subscenario_id_column="hydro_energy_storage_scenario_id",
        data_column=", ".join(HYDRO_ENERGY_STORAGE_COLUMNS),
        opr_index_dict=TIMEPOINT_INDEX_QUERY_PARAMS,
    )

    return (
        prj_bt_hrz_data,
        prj_bt_hrz_energy_bounds,
        prj_tmp_power_bounds,
        ramp_limits,
        ramp_limit_values,
        prj_energy_storage,
    )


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
    """
    Get inputs from database and write out the model input
    hydro_conventional_horizon_params.tab file.
    :param scenario_directory: string, the scenario directory
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return:
    """

    (
        data,
        energy_bounds_data,
        tmp_bounds_data,
        ramp_limits_data,
        ramp_limit_values_data,
        energy_storage_data,
    ) = get_model_inputs_from_database(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
    )
    fname = "hydro_conventional_horizon_params.tab"

    # A NULL average power fraction (no energy budget) is written as "."
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        fname,
        data,
        replace_nulls=True,
    )

    # Optional horizon energy bounds; the file is only written if there are
    # data, and a NULL min or max (no bound on that side) is written as "."
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "hydro_bt_hrz_energy_bounds.tab",
        energy_bounds_data,
        replace_nulls=True,
    )

    # Optional per-timepoint gross power bounds; same conventions
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "hydro_tmp_power_bounds.tab",
        tmp_bounds_data,
        replace_nulls=True,
    )

    # Optional windowed ramp limits (definitions and per-horizon deltas);
    # files only written if there are data
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "hydro_ramp_limits.tab",
        ramp_limits_data,
    )
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "hydro_ramp_limit_values.tab",
        ramp_limit_values_data,
        replace_nulls=True,  # NULL delta = no limit on that horizon
    )
    # Optional energy-storage state; NULL bounds/targets are written as "."
    write_tab_file_model_inputs(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "hydro_energy_storage.tab",
        energy_storage_data,
        replace_nulls=True,
    )


# Validation
###############################################################################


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
    """
    Get inputs from database and validate the inputs
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return:
    """

    # Validate operational chars table inputs
    validate_opchars(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
    )

    # Validate hydro opchars input table
    hydro_opchar_fraction_error = validate_hydro_opchars(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
        budget_optional=True,
    )

    # Validate the optional horizon energy bounds
    energy_bounds_fraction_error = validate_hydro_bt_hrz_energy_bounds(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
    )

    # Validate the optional windowed ramp limits
    validate_hydro_ramp_limits(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
    )

    # Validate the optional energy-storage state inputs
    validate_hydro_energy_storage(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
    )
    # Validate the optional per-timepoint power bounds
    tmp_bounds_fraction_error = validate_hydro_tmp_power_bounds(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
        "gen_hydro_simplified_water",
    )

    if (
        hydro_opchar_fraction_error
        or energy_bounds_fraction_error
        or tmp_bounds_fraction_error
    ):
        warnings.warn("""
            Found hydro min, max, or average that are <0 or >1. This is 
            allowed but this warning is here to make sure it is intended.
            """)
