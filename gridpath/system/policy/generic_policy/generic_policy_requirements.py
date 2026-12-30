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
# See the License for the gitspecific language governing permissions and
# limitations under the License.

"""
Requirements for each policy and policy zone.

A horizon-level requirement is a floor by default (the policy's contributions
must be at least the requirement) and can instead be declared a ceiling
(``policy_requirement_sense`` = ``max``: the contributions may not exceed the
requirement), e.g. a cap on the emissions or the generation of the projects
mapped to the policy.

Requirements can instead be defined by period and a generic, user-defined
two-level index, (``policy_idx1``, ``policy_idx2``). Both are integer labels
that are not tied to the calendar or the timepoints: ``policy_idx1`` is the
outer group, within which storage balances its charging and discharging, and
``policy_idx2`` is the slot within the group. For example, they are the month
and the hour of the day for a slice-of-day requirement, or the month and a
constant 1 for a requirement with a single value per month.
"""

import csv
import os.path

from pyomo.environ import Set, Param, Reals, NonNegativeReals, Expression, value, Any

from gridpath.auxiliary.db_interface import directories_to_db_values
from gridpath.auxiliary.validations import (
    warn_on_unknown_balancing_types,
    write_validation_to_database,
)
from gridpath.common_functions import create_results_df, update_results_df

from gridpath.system.policy.generic_policy import (
    POLICY_ZONE_PRD_DF,
    POLICY_IDX1_IDX2_DF,
)

MIN = "min"
MAX = "max"
REQUIREMENT_SENSES = [MIN, MAX]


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
    | | :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`                          |
    |                                                                         |
    | Four-dimensional set of the policy, policy zone, balancing type and     |
    | horizon combinations with a horizon-level requirement.                  |
    +-------------------------------------------------------------------------+
    | | :code:`POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ`                         |
    |                                                                         |
    | Five-dimensional set of the policy, policy zone, period, idx1 and idx2  |
    | combinations with an idx1-idx2 requirement.                             |
    +-------------------------------------------------------------------------+

    |

    +-------------------------------------------------------------------------+
    | Optional Input Params                                                   |
    +=========================================================================+
    | | :code:`policy_requirement`                                            |
    | | *Defined over*: :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`          |
    | | *Within*: :code:`Reals`                                               |
    | | *Default*: :code:`0`                                                  |
    |                                                                         |
    | The scalar part of the requirement.                                     |
    +-------------------------------------------------------------------------+
    | | :code:`policy_requirement_f_load_coeff`                               |
    | | *Defined over*: :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`          |
    | | *Within*: :code:`NonNegativeReals`                                    |
    | | *Default*: :code:`0`                                                  |
    |                                                                         |
    | The requirement per unit of load in the policy zone's mapped load       |
    | zones.                                                                  |
    +-------------------------------------------------------------------------+
    | | :code:`policy_requirement_sense`                                      |
    | | *Defined over*: :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`          |
    | | *Within*: :code:`["min", "max"]`                                      |
    | | *Default*: :code:`"min"`                                              |
    |                                                                         |
    | Whether the requirement is a floor (``min``: the contributions must be  |
    | at least the requirement) or a ceiling (``max``: the contributions may  |
    | not exceed the requirement).                                            |
    +-------------------------------------------------------------------------+
    | | :code:`policy_requirement_f_base_coeff`                               |
    | | *Defined over*: :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`          |
    | | *Within*: :code:`NonNegativeReals`                                    |
    | | *Default*: :code:`0`                                                  |
    |                                                                         |
    | The requirement per unit of the requirement's base (the output or       |
    | capacity of its base projects, see the policy requirement base module), |
    | e.g. an emissions intensity per MWh of those projects' output; applied  |
    | in the policy target balance.                                           |
    +-------------------------------------------------------------------------+
    | | :code:`policy_idx1_idx2_requirement`                                  |
    | | *Defined over*: :code:`POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ`         |
    | | *Within*: :code:`NonNegativeReals`                                    |
    | | *Default*: :code:`0`                                                  |
    |                                                                         |
    | The requirement in each (period, idx1, idx2).                           |
    +-------------------------------------------------------------------------+

    |

    +-------------------------------------------------------------------------+
    | Expressions                                                             |
    +=========================================================================+
    | | :code:`Policy_Zone_Horizon_Requirement`                               |
    | | *Defined over*: :code:`POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ`          |
    |                                                                         |
    | The requirement: the scalar part plus the load coefficient times the    |
    | load in the mapped load zones over the horizon.                         |
    +-------------------------------------------------------------------------+
    | | :code:`Policy_Zone_Idx1_Idx2_Requirement`                             |
    | | *Defined over*: :code:`POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ`         |
    |                                                                         |
    | The requirement in each (period, idx1, idx2).                           |
    +-------------------------------------------------------------------------+

    :param m:
    :param d:
    :return:
    """

    m.POLICIES = Set(
        within=Any,
        initialize=lambda mod: sorted(list(set([p for (p, z) in mod.POLICIES_ZONES]))),
    )
    m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ = Set(
        dimen=4, within=m.POLICIES_ZONES * m.BLN_TYPE_HRZS
    )

    # Target specified as a scalar
    m.policy_requirement = Param(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ, within=Reals, default=0
    )

    # Target specified as a function of load
    m.policy_requirement_f_load_coeff = Param(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        within=NonNegativeReals,
        default=0,
    )

    # Whether the target is a floor or a ceiling on the contributions
    m.policy_requirement_sense = Param(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        within=REQUIREMENT_SENSES,
        default=MIN,
    )

    # Target specified as a function of the requirement's base (the base
    # projects' output or capacity)
    m.policy_requirement_f_base_coeff = Param(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        within=NonNegativeReals,
        default=0,
    )

    # Load zones included in the function of load policy requirement
    m.POLICIES_ZONE_LOAD_ZONES = Set(dimen=3, within=m.POLICIES_ZONES * m.LOAD_ZONES)
    m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ = Set(dimen=5)
    m.policy_idx1_idx2_requirement = Param(
        m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ, within=NonNegativeReals, default=0
    )
    m.POLICIES_ZONE_LOAD_ZONES_IDX1_IDX2 = Set(dimen=5)

    def policy_requirement_rule(mod, policy_name, policy_zone, bt, h):
        """
        The policy target consists of two additive components: an energy term
        and a 'percent of load x load' term, where a mapping between the policy
        zone and the load zones whose load to consider must be specified.
        Either the energy target or the percent target can be omitted (they
        default to 0). If a mapping is not specified, the
        'percent of load x load' is 0.
        """
        # If we have a map of policy zones to load zones, apply the percentage
        # target; if no map provided, the fraction_target is 0
        if mod.POLICIES_ZONE_LOAD_ZONES:
            total_bt_horizon_load_modifier_adjusted_load = sum(
                mod.LZ_Modified_Load_in_Tmp[lz, tmp]
                * mod.hrs_in_tmp[tmp]
                * mod.tmp_weight[tmp]
                for (
                    _policy_name,
                    _policy_requirement_zone,
                    lz,
                ) in mod.POLICIES_ZONE_LOAD_ZONES
                if (_policy_name, _policy_requirement_zone)
                == (policy_name, policy_zone)
                for tmp in mod.TMPS
                if tmp in mod.TMPS_BY_BLN_TYPE_HRZ[bt, h]
            )
            fraction_target = (
                mod.policy_requirement_f_load_coeff[policy_name, policy_zone, bt, h]
                * total_bt_horizon_load_modifier_adjusted_load
            )
        else:
            fraction_target = 0

        return mod.policy_requirement[policy_name, policy_zone, bt, h] + fraction_target

    m.Policy_Zone_Horizon_Requirement = Expression(
        m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
        rule=policy_requirement_rule,
    )

    def policy_idx1_idx2_requirement_rule(
        mod, policy_name, policy_zone, period, idx1, idx2
    ):
        return mod.policy_idx1_idx2_requirement[
            policy_name, policy_zone, period, idx1, idx2
        ]

    m.Policy_Zone_Idx1_Idx2_Requirement = Expression(
        m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ,
        rule=policy_idx1_idx2_requirement_rule,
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

    :param m:
    :param d:
    :param data_portal:
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :return:
    """
    input_dir = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "inputs",
    )

    horizon_policy_zones = set()
    idx1_idx2_policy_zones = set()

    # Load horizon requirements if present
    policy_requirements_file = os.path.join(input_dir, "policy_requirements.tab")
    if os.path.exists(policy_requirements_file):
        data_portal.load(
            filename=policy_requirements_file,
            index=m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ,
            param=(
                m.policy_requirement,
                m.policy_requirement_f_load_coeff,
                m.policy_requirement_sense,
                m.policy_requirement_f_base_coeff,
            ),
            select=(
                "policy_name",
                "policy_zone",
                "balancing_type",
                "horizon",
                "policy_requirement",
                "policy_requirement_f_load_coeff",
                "policy_requirement_sense",
                "policy_requirement_f_base_coeff",
            ),
        )
        with open(policy_requirements_file, "r") as f:
            reader = csv.DictReader(f, delimiter="\t")
            for row in reader:
                horizon_policy_zones.add((row["policy_name"], row["policy_zone"]))
    else:
        data_portal.data()["POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ"] = {None: []}

    # Load idx1-idx2 requirements if present
    idx1_idx2_requirements_file = os.path.join(
        input_dir, "policy_idx1_idx2_requirements.tab"
    )
    if os.path.exists(idx1_idx2_requirements_file):
        data_portal.load(
            filename=idx1_idx2_requirements_file,
            index=m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ,
            param=m.policy_idx1_idx2_requirement,
        )
        with open(idx1_idx2_requirements_file, "r") as f:
            reader = csv.DictReader(f, delimiter="\t")
            for row in reader:
                idx1_idx2_policy_zones.add((row["policy_name"], row["policy_zone"]))
    else:
        data_portal.data()["POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ"] = {None: []}

    # Validate no policy name appears in both horizon and idx1-idx2 requirements
    horizon_policies = {p for (p, z) in horizon_policy_zones}
    idx1_idx2_policies = {p for (p, z) in idx1_idx2_policy_zones}
    overlap = horizon_policies.intersection(idx1_idx2_policies)
    if overlap:
        overlap_fmt = ", ".join(sorted(overlap))
        raise ValueError(
            "A policy can be either horizon or idx1-idx2 based, not both. "
            f"Found overlaps for: {overlap_fmt}"
        )

    data_portal.data()["POLICIES_ZONE_LOAD_ZONES_IDX1_IDX2"] = {None: []}

    # Load zone map for horizon percent-of-load targets if present
    map_filename = os.path.join(input_dir, "policy_zone_load_zone_map.tab")
    if os.path.exists(map_filename):
        data_portal.load(filename=map_filename, set=m.POLICIES_ZONE_LOAD_ZONES)
    else:
        data_portal.data()["POLICIES_ZONE_LOAD_ZONES"] = {None: []}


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
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return:
    """

    # Balancing types the temporal scenario lacks are dropped by the query
    # below
    warn_on_unknown_balancing_types(
        conn=conn,
        temporal_scenario_id=subscenarios.TEMPORAL_SCENARIO_ID,
        table="inputs_system_policy_requirements",
        bt_column="balancing_type_horizon",
        row_filter=f"""policy_requirement_scenario_id = {subscenarios.POLICY_REQUIREMENT_SCENARIO_ID}
        AND subproblem_id = {subproblem}
        AND stage_id = {stage}
        AND policy_zone IN (
            SELECT policy_zone
            FROM inputs_geography_policy_zones
            WHERE policy_zone_scenario_id = {subscenarios.POLICY_ZONE_SCENARIO_ID}
        )""",
    )

    c = conn.cursor()
    policy_requirements = c.execute(
        """SELECT policy_name, policy_zone, balancing_type_horizon, horizon,
        policy_requirement, policy_requirement_f_load_coeff,
        COALESCE(policy_requirement_sense, 'min') AS policy_requirement_sense,
        policy_requirement_f_base_coeff
        FROM inputs_system_policy_requirements
        JOIN
        (SELECT balancing_type_horizon, horizon
        FROM inputs_temporal_horizons
        WHERE temporal_scenario_id = {}) as relevant_horizons
        USING (balancing_type_horizon, horizon)
        JOIN
        (SELECT policy_zone
        FROM inputs_geography_policy_zones
        WHERE policy_zone_scenario_id = {}) as relevant_zones
        using (policy_zone)
        WHERE policy_requirement_scenario_id = {}
        AND subproblem_id = {}
        AND stage_id = {};
        """.format(
            subscenarios.TEMPORAL_SCENARIO_ID,
            subscenarios.POLICY_ZONE_SCENARIO_ID,
            subscenarios.POLICY_REQUIREMENT_SCENARIO_ID,
            subproblem,
            stage,
        )
    )

    # Get any policy zone to load zone mapping for the percent target
    c2 = conn.cursor()
    lz_mapping = c2.execute(
        """SELECT policy_name, policy_zone, load_zone
        FROM inputs_system_policy_requirements_load_zone_map
        JOIN
        (SELECT policy_name, policy_zone
        FROM inputs_geography_policy_zones
        WHERE policy_zone_scenario_id = {}) as relevant_zones
        USING (policy_name, policy_zone)
        WHERE policy_requirement_scenario_id = {}
        """.format(
            subscenarios.POLICY_ZONE_SCENARIO_ID,
            subscenarios.POLICY_REQUIREMENT_SCENARIO_ID,
        )
    )

    c3 = conn.cursor()
    idx1_idx2_policy_requirements = c3.execute(
        """SELECT policy_name, policy_zone, period, policy_idx1, policy_idx2,
        policy_requirement
        FROM inputs_system_policy_idx1_idx2_requirements
        JOIN
        (SELECT DISTINCT period
        FROM inputs_temporal
        WHERE temporal_scenario_id = {}
        AND subproblem_id = {}
        AND stage_id = {}) as relevant_periods
        USING (period)
        JOIN
        (SELECT policy_zone
        FROM inputs_geography_policy_zones
        WHERE policy_zone_scenario_id = {}) as relevant_zones
        using (policy_zone)
        WHERE policy_requirement_scenario_id = {};
        """.format(
            subscenarios.TEMPORAL_SCENARIO_ID,
            subproblem,
            stage,
            subscenarios.POLICY_ZONE_SCENARIO_ID,
            subscenarios.POLICY_REQUIREMENT_SCENARIO_ID,
        )
    )

    return policy_requirements, lz_mapping, idx1_idx2_policy_requirements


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
    Get inputs from database and validate the inputs: the requirement sense
    must be one of the supported senses.
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return:
    """
    policy_requirements, _, _ = get_inputs_from_database(
        scenario_id,
        subscenarios,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        conn,
    )

    bad_rows = [
        (policy, zone, bt, h, sense)
        for (policy, zone, bt, h, _req, _coeff, sense, _base_coeff) in (
            policy_requirements
        )
        if sense not in REQUIREMENT_SENSES
    ]
    errors = [
        "Policy-zone-horizon(s) {}: Invalid entry for policy_requirement_sense. "
        "Valid options are {}.".format(
            ", ".join(
                "'{}-{}-{}-{}' ({})".format(*row_and_sense)
                for row_and_sense in bad_rows
            ),
            REQUIREMENT_SENSES,
        )
    ]
    if bad_rows:
        write_validation_to_database(
            conn=conn,
            scenario_id=scenario_id,
            weather_iteration=weather_iteration,
            hydro_iteration=hydro_iteration,
            availability_iteration=availability_iteration,
            subproblem_id=subproblem,
            stage_id=stage,
            gridpath_module=__name__,
            db_table="inputs_system_policy_requirements",
            severity="High",
            errors=errors,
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
    policy_requirements.tab file.
    :param scenario_directory: string, the scenario directory
    :param subscenarios: SubScenarios object with all subscenario info
    :param subproblem:
    :param stage:
    :param conn: database connection
    :return:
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

    (
        policy_requirements,
        lz_mapping,
        idx1_idx2_policy_requirements,
    ) = get_inputs_from_database(
        scenario_id,
        subscenarios,
        db_weather_iteration,
        db_hydro_iteration,
        db_availability_iteration,
        db_subproblem,
        db_stage,
        conn,
    )

    horizon_rows = [row for row in policy_requirements]
    if horizon_rows:
        with open(
            os.path.join(
                scenario_directory,
                weather_iteration,
                hydro_iteration,
                availability_iteration,
                subproblem,
                stage,
                "inputs",
                "policy_requirements.tab",
            ),
            "w",
            newline="",
        ) as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")

            # Write header
            writer.writerow(
                [
                    "policy_name",
                    "policy_zone",
                    "balancing_type",
                    "horizon",
                    "policy_requirement",
                    "policy_requirement_f_load_coeff",
                    "policy_requirement_sense",
                    "policy_requirement_f_base_coeff",
                ]
            )

            for row in horizon_rows:
                # It's OK if targets are not specified; they default to 0
                writer.writerow(["." if i is None else i for i in row])

    idx1_idx2_rows = [row for row in idx1_idx2_policy_requirements]
    if idx1_idx2_rows:
        with open(
            os.path.join(
                scenario_directory,
                weather_iteration,
                hydro_iteration,
                availability_iteration,
                subproblem,
                stage,
                "inputs",
                "policy_idx1_idx2_requirements.tab",
            ),
            "w",
            newline="",
        ) as f:
            writer = csv.writer(f, delimiter="\t", lineterminator="\n")
            writer.writerow(
                [
                    "policy_name",
                    "policy_zone",
                    "period",
                    "policy_idx1",
                    "policy_idx2",
                    "policy_requirement",
                ]
            )
            for row in idx1_idx2_rows:
                replace_nulls = ["." if i is None else i for i in row]
                writer.writerow(replace_nulls)

    # Write the policy-zone to load zone map file for the policy percent
    # target if there are any mappings only
    policy_zone_lz_map_list = [row for row in lz_mapping]
    if policy_zone_lz_map_list:
        with open(
            os.path.join(
                scenario_directory,
                weather_iteration,
                hydro_iteration,
                availability_iteration,
                subproblem,
                stage,
                "inputs",
                "policy_zone_load_zone_map.tab",
            ),
            "w",
            newline="",
        ) as policy_zone_lz_map_tab_file:
            writer = csv.writer(
                policy_zone_lz_map_tab_file, delimiter="\t", lineterminator="\n"
            )

            # Write header
            writer.writerow(["policy_name", "policy_zone", "load_zone"])
            for row in policy_zone_lz_map_list:
                writer.writerow(["." if i is None else i for i in row])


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

    if m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ:
        results_columns = [
            "policy_requirement",
            "policy_requirement_sense",
        ]
        data = [
            [
                p,
                z,
                bt,
                h,
                m.policy_requirement[p, z, bt, h],
                m.policy_requirement_sense[p, z, bt, h],
            ]
            for (p, z, bt, h) in m.POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ
        ]
        results_df = create_results_df(
            index_columns=[
                "policy_name",
                "policy_zone",
                "balancing_type_horizon",
                "horizon",
            ],
            results_columns=results_columns,
            data=data,
        )

        update_results_df(getattr(d, POLICY_ZONE_PRD_DF), results_df)

    if m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ:
        results_columns = ["policy_idx1_idx2_requirement"]
        data = [
            [
                p,
                z,
                prd,
                idx1,
                idx2,
                m.policy_idx1_idx2_requirement[p, z, prd, idx1, idx2],
            ]
            for (p, z, prd, idx1, idx2) in m.POLICIES_ZONE_PRDS_IDX1_IDX2_WITH_REQ
        ]
        results_df = create_results_df(
            index_columns=[
                "policy_name",
                "policy_zone",
                "period",
                "policy_idx1",
                "policy_idx2",
            ],
            results_columns=results_columns,
            data=data,
        )
        update_results_df(getattr(d, POLICY_IDX1_IDX2_DF), results_df)
