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

from importlib import import_module
import os.path
import sys
import unittest

import sqlite3
from types import SimpleNamespace

import numpy as np
import pandas as pd
from pyomo.repn import generate_standard_repn

from tests.common_functions import create_abstract_model, add_components_and_load_data
from gridpath.project.policy.compliance_types.fuel_eligible import (
    ineligible_fuels_init,
    reference_heat_rate,
    validate_fuel_eligible_rows,
)

DB_SCHEMA = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "db", "db_schema.sql"
)

TEST_DATA_DIRECTORY = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "test_data",
)

# Import prerequisite modules
PREREQUISITE_MODULE_NAMES = [
    "temporal.operations.timepoints",
    "temporal.investment.periods",
    "temporal.operations.horizons",
    "geography.load_zones",
    "geography.markets",
    "system.markets.prices",
    "system.load_balance.static_load_requirement",
    "geography.generic_policy",
    "system.policy.generic_policy.generic_policy_requirements",
    "geography.water_network",
    "system.water.water_system_params",
    "system.water.water_nodes",
    "system.water.water_flows",
    "system.water.water_node_inflows_outflows",
    "system.water.reservoirs",
    "system.water.water_node_balance",
    "system.water.powerhouses",
    "project",
    "project.capacity.capacity",
    "project.availability.availability",
    "project.fuels",
    "project.operations",
    "project.capacity.potential",
    "project.operations.operational_types",
    "project.operations.power",
    "project.operations.fuel_burn",
    "project.operations.carbon_emissions",
]
# The fuel_eligible compliance type's components are added by the
# policy_contribution module, which loops over all required compliance types
NAME_OF_MODULE_BEING_TESTED = "project.policy.policy_contribution"
IMPORTED_PREREQ_MODULES = list()
for mdl in PREREQUISITE_MODULE_NAMES:
    try:
        imported_module = import_module("." + str(mdl), package="gridpath")
        IMPORTED_PREREQ_MODULES.append(imported_module)
    except ImportError:
        print("ERROR! Module " + str(mdl) + " not found.")
        sys.exit(1)
# Import the module we'll test
try:
    MODULE_BEING_TESTED = import_module(
        "." + NAME_OF_MODULE_BEING_TESTED, package="gridpath"
    )
except ImportError:
    print("ERROR! Couldn't import module " + NAME_OF_MODULE_BEING_TESTED + " to test.")


class TestFuelEligible(unittest.TestCase):
    """ """

    def test_add_model_components(self):
        """
        Test that there are no errors when adding model components
        :return:
        """
        create_abstract_model(
            prereq_modules=IMPORTED_PREREQ_MODULES,
            module_to_test=MODULE_BEING_TESTED,
            test_data_dir=TEST_DATA_DIRECTORY,
            weather_iteration="",
            hydro_iteration="",
            availability_iteration="",
            subproblem="",
            stage="",
        )

    def test_load_model_data(self):
        """
        Test that data are loaded with no errors
        :return:
        """
        add_components_and_load_data(
            prereq_modules=IMPORTED_PREREQ_MODULES,
            module_to_test=MODULE_BEING_TESTED,
            test_data_dir=TEST_DATA_DIRECTORY,
            weather_iteration="",
            hydro_iteration="",
            availability_iteration="",
            subproblem="",
            stage="",
        )

    def test_data_loaded_correctly(self):
        """
        Test components initialized with data as expected
        :return:
        """
        m, data = add_components_and_load_data(
            prereq_modules=IMPORTED_PREREQ_MODULES,
            module_to_test=MODULE_BEING_TESTED,
            test_data_dir=TEST_DATA_DIRECTORY,
            weather_iteration="",
            hydro_iteration="",
            availability_iteration="",
            subproblem="",
            stage="",
        )
        instance = m.create_instance(data)
        row = ("Gas_CCGT", "RPS", "RPSZone1")

        # Set: FUEL_ELIGIBLE_PROJECT_POLICY_ZONES
        self.assertListEqual([row], sorted(instance.FUEL_ELIGIBLE_PROJECT_POLICY_ZONES))

        # Set: FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS
        self.assertListEqual(
            [row + ("Blend_Fuel",)],
            sorted(instance.FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS),
        )

        # Set: INELIGIBLE_FUELS_BY_FUEL_ELIGIBLE_PRJ_POLICY_ZONE (Gas_CCGT
        # burns Gas and Blend_Fuel)
        self.assertListEqual(
            ["Gas"],
            list(instance.INELIGIBLE_FUELS_BY_FUEL_ELIGIBLE_PRJ_POLICY_ZONE[row]),
        )

        # Param: fuel_eligible_reference_heat_rate_mmbtu_per_mwh; the curve
        # is 506 MMBtu/MWh at half load and 256 at full load in both periods
        self.assertDictEqual(
            {("Gas_CCGT", 2020): 256.0, ("Gas_CCGT", 2030): 256.0},
            {
                k: instance.fuel_eligible_reference_heat_rate_mmbtu_per_mwh[k]
                for k in instance.FUEL_ELIGIBLE_PRJ_PRDS
            },
        )

        # Expression: output less the Gas burn at the reference heat rate,
        # scaled to the bulk-system basis; the Blend_Fuel burn doesn't enter
        dlf = instance.distribution_loss_adjustment_factor["Gas_CCGT"]
        tmps = [
            tmp
            for (prj, p, z, tmp) in instance.PRJ_POLICY_ZONE_OPR_TMPS
            if (prj, p, z) == row
        ]
        self.assertTrue(tmps)
        for tmp in tmps:
            repn = generate_standard_repn(
                instance.Policy_Contribution_in_Timepoint[row + (tmp,)].expr
            )
            coefs = {v.name: c for v, c in zip(repn.linear_vars, repn.linear_coefs)}
            self.assertAlmostEqual(
                -(1 + dlf) / 256.0,
                coefs[
                    instance.Project_Opr_Fuel_Burn_by_Fuel["Gas_CCGT", "Gas", tmp].name
                ],
            )
            self.assertNotIn(
                instance.Project_Opr_Fuel_Burn_by_Fuel[
                    "Gas_CCGT", "Blend_Fuel", tmp
                ].name,
                coefs,
            )
            bulk = generate_standard_repn(
                instance.Bulk_Power_Provision_MW["Gas_CCGT", tmp].expr
            )
            for v, c in zip(bulk.linear_vars, bulk.linear_coefs):
                self.assertAlmostEqual(c, coefs[v.name])

    def test_reference_heat_rate(self):
        """
        The lowest average heat rate on the curve, including full load when
        the curve stops short of it
        """
        # One point: constant heat rate
        self.assertEqual(
            10.0, reference_heat_rate("p", np.array([1.0]), np.array([10.0]))
        )
        # Falling average heat rate: lowest at the full-load point
        self.assertEqual(
            8.0,
            reference_heat_rate("p", np.array([0.5, 1.0]), np.array([10.0, 8.0])),
        )
        # Curve to 0.8 with a falling average: extrapolated to full load
        # (fuel burn 5 at 0.5 and 6.4 at 0.8 -> slope 14/3, intercept 8/3)
        self.assertAlmostEqual(
            14 / 3 + 8 / 3,
            reference_heat_rate("p", np.array([0.5, 0.8]), np.array([10.0, 8.0])),
        )
        # Rising average heat rate (negative intercept): lowest at the
        # lowest load point, below the full-load value
        self.assertEqual(
            8.0,
            reference_heat_rate("p", np.array([0.5, 1.0]), np.array([8.0, 9.0])),
        )

    def test_ineligible_fuels_init_refusals(self):
        """
        The configurations the formulation can't represent are refused at
        model build
        """

        def mock(sense="min", fuels=("Gas", "Bio"), eligible=("Bio",)):
            return SimpleNamespace(
                FUEL_ELIGIBLE_PRJ_POLICY_ZONE_FUELS=[
                    ("U", "RPS", "Z", f) for f in eligible
                ],
                POLICIES_ZONE_BLN_TYPE_HRZS_WITH_REQ=[("RPS", "Z", "year", 1)],
                policy_requirement_sense={("RPS", "Z", "year", 1): sense},
                FUEL_PRJS=["U"] if fuels else [],
                FUELS_BY_PRJ={"U": list(fuels)},
            )

        self.assertListEqual(["Gas"], ineligible_fuels_init(mock(), "U", "RPS", "Z"))
        for kwargs, msg in [
            ({"sense": "max"}, "'max' requirement"),
            ({"fuels": ()}, "requires a project with fuels"),
            ({"eligible": ("Bio", "Coal")}, "Coal are not fuels"),
            ({"eligible": ("Gas", "Bio")}, "at least one eligible and one"),
            ({"eligible": ()}, "at least one eligible and one"),
        ]:
            with self.assertRaisesRegex(ValueError, msg):
                ineligible_fuels_init(mock(**kwargs), "U", "RPS", "Z")

    def test_validate_fuel_eligible_rows(self):
        """
        The database validation reports each problem of a fuel_eligible row
        """
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        with open(DB_SCHEMA) as f:
            conn.executescript(f.read())
        c = conn.cursor()
        # Project, its fuels/heat rate subscenario IDs, eligible fuels ID
        units = [
            ("Ok", 1, 1, 1),
            ("No_Eligible_Fuels_Id", 1, 1, None),
            ("Unknown_Fuel", 1, 1, 2),
            ("All_Eligible", 2, 1, 1),
            ("No_Curve", 1, None, 1),
            ("Ok_In_Max_Zone", 1, 1, 1),
        ]
        for prj, fuel_id, hr_id, ef_id in units:
            zone = "MaxZone" if prj == "Ok_In_Max_Zone" else "Z"
            c.execute(
                "INSERT INTO inputs_project_portfolios "
                "(project_portfolio_scenario_id, project) VALUES (1, ?)",
                (prj,),
            )
            c.execute(
                "INSERT INTO inputs_project_operational_chars "
                "(project_operational_chars_scenario_id, project, "
                "project_fuel_scenario_id, heat_rate_curves_scenario_id) "
                "VALUES (1, ?, ?, ?)",
                (prj, fuel_id, hr_id),
            )
            c.execute(
                "INSERT INTO inputs_project_policy_zones "
                "(project_policy_zone_scenario_id, project, policy_name, "
                "policy_zone, compliance_type, eligible_fuels_scenario_id) "
                "VALUES (1, ?, 'RPS', ?, 'fuel_eligible', ?)",
                (prj, zone, ef_id),
            )
            fuels = ["Bio"] if fuel_id == 2 else ["Gas", "Bio"]
            for fuel in fuels:
                c.execute(
                    "INSERT INTO inputs_project_fuels "
                    "(project, project_fuel_scenario_id, fuel) VALUES (?, ?, ?)",
                    (prj, fuel_id, fuel),
                )
            c.execute(
                "INSERT INTO inputs_project_policy_eligible_fuels "
                "(project, eligible_fuels_scenario_id, fuel) VALUES (?, 1, 'Bio')",
                (prj,),
            )
            c.execute(
                "INSERT INTO inputs_project_policy_eligible_fuels "
                "(project, eligible_fuels_scenario_id, fuel) "
                "VALUES (?, 2, 'Coal')",
                (prj,),
            )
            c.execute(
                "INSERT INTO inputs_project_heat_rate_curves "
                "(project, heat_rate_curves_scenario_id, period, "
                "load_point_fraction, average_heat_rate_mmbtu_per_mwh) "
                "VALUES (?, 1, 0, 1, 10)",
                (prj,),
            )
        for zone, sense in [("Z", "min"), ("MaxZone", "min"), ("MaxZone", "max")]:
            c.execute(
                "INSERT INTO inputs_geography_policy_zones "
                "(policy_zone_scenario_id, policy_name, policy_zone) "
                "VALUES (1, 'RPS', ?) ON CONFLICT DO NOTHING",
                (zone,),
            )
            c.execute(
                "INSERT INTO inputs_system_policy_requirements "
                "(policy_requirement_scenario_id, policy_name, policy_zone, "
                "subproblem_id, stage_id, balancing_type_horizon, horizon, "
                "policy_requirement_sense) "
                "VALUES (1, 'RPS', ?, 1, 1, 'year', ?, ?)",
                (zone, 2020 if sense == "min" else 2030, sense),
            )
        conn.commit()

        subscenarios = SimpleNamespace(
            PROJECT_PORTFOLIO_SCENARIO_ID=1,
            PROJECT_OPERATIONAL_CHARS_SCENARIO_ID=1,
            PROJECT_POLICY_ZONE_SCENARIO_ID=1,
            POLICY_ZONE_SCENARIO_ID=1,
            POLICY_REQUIREMENT_SCENARIO_ID=1,
        )
        df = pd.DataFrame(
            [
                (prj, "RPS", "MaxZone" if prj == "Ok_In_Max_Zone" else "Z")
                for (prj, _, _, _) in units
            ]
            + [("Wind", "RPS", "Z")],
            columns=["project", "policy_name", "policy_zone"],
        )
        df["compliance_type"] = ["fuel_eligible"] * len(units) + ["f_output"]

        errors = validate_fuel_eligible_rows(
            conn=conn, subscenarios=subscenarios, subproblem=1, stage=1, df=df
        )
        projects_with_errors = sorted(
            e.split(",")[0].replace("project:", "") for e in errors
        )
        self.assertListEqual(
            [
                "All_Eligible",
                "No_Curve",
                "No_Eligible_Fuels_Id",
                "Ok_In_Max_Zone",
                "Unknown_Fuel",
            ],
            projects_with_errors,
        )
        for prj, msg in [
            ("All_Eligible", "at least one of the project's fuels to be ineligible"),
            ("No_Curve", "requires a heat rate curve"),
            ("No_Eligible_Fuels_Id", "eligible_fuels_scenario_id"),
            ("Ok_In_Max_Zone", "'max' requirement"),
            ("Unknown_Fuel", "Coal are not fuels of the project"),
        ]:
            self.assertTrue(
                any(e.startswith(f"project:{prj},") and msg in e for e in errors),
                msg=f"{prj}: {msg} not in {errors}",
            )


if __name__ == "__main__":
    unittest.main()
