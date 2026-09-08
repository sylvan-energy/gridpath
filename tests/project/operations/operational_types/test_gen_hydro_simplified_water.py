# Copyright 2016-2023 Blue Marble Analytics LLC.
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


from collections import OrderedDict
from importlib import import_module
import os.path
import sys
import unittest

from tests.common_functions import create_abstract_model, add_components_and_load_data
from tests.project.operations.common_functions import get_project_operational_timepoints

TEST_DATA_DIRECTORY = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "test_data"
)

# Import prerequisite modules
PREREQUISITE_MODULE_NAMES = [
    "temporal.operations.timepoints",
    "temporal.investment.periods",
    "temporal.operations.horizons",
    "geography.load_zones",
    "project",
    "project.capacity.capacity",
    "project.availability.availability",
    "project.fuels",
    "project.operations",
]
NAME_OF_MODULE_BEING_TESTED = (
    "project.operations.operational_types.gen_hydro_simplified_water"
)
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


class TestGenHydroSimplifiedWater(unittest.TestCase):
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

    def test_capacity_data_load_correctly(self):
        """
        Test that are data loaded are as expected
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

        # Sets: GEN_HYDRO_SIMPLIFIED_WATER
        expected_projects = ["Hydro_Simplified_Water"]
        actual_projects = [p for p in instance.GEN_HYDRO_SIMPLIFIED_WATER]
        self.assertListEqual(expected_projects, actual_projects)

        # Sets: GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS
        expected_operational_horizons = sorted(
            [
                ("Hydro_Simplified_Water", "day", 202001),
                ("Hydro_Simplified_Water", "day", 202002),
                ("Hydro_Simplified_Water", "day", 203001),
                ("Hydro_Simplified_Water", "day", 203002),
            ]
        )
        actual_operational_horizons = sorted(
            [p for p in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS]
        )
        self.assertListEqual(expected_operational_horizons, actual_operational_horizons)

        # Sets: GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET (horizon
        # 203002 has no average power fraction in the fixture, so no budget)
        expected_budget_horizons = sorted(
            [
                ("Hydro_Simplified_Water", "day", 202001),
                ("Hydro_Simplified_Water", "day", 202002),
                ("Hydro_Simplified_Water", "day", 203001),
            ]
        )
        actual_budget_horizons = sorted(
            [p for p in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET]
        )
        self.assertListEqual(expected_budget_horizons, actual_budget_horizons)

        # Param: gen_hydro_simplified_water_average_power_fraction
        expected_average_power = OrderedDict(
            sorted(
                {
                    ("Hydro_Simplified_Water", "day", 202001): 0.5,
                    ("Hydro_Simplified_Water", "day", 202002): 0.5,
                    ("Hydro_Simplified_Water", "day", 203001): 0.5,
                }.items()
            )
        )
        actual_average_power = OrderedDict(
            sorted(
                {
                    (
                        prj,
                        bt,
                        horizon,
                    ): instance.gen_hydro_simplified_water_average_power_fraction[
                        prj, bt, horizon
                    ]
                    for (
                        prj,
                        bt,
                        horizon,
                    ) in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS_W_ENERGY_BUDGET
                }.items()
            )
        )
        self.assertDictEqual(expected_average_power, actual_average_power)

        # Param: gen_hydro_simplified_water_min_power_fraction
        expected_min_power = OrderedDict(
            sorted(
                {
                    ("Hydro_Simplified_Water", "day", 202001): 0.15,
                    ("Hydro_Simplified_Water", "day", 202002): 0.15,
                    ("Hydro_Simplified_Water", "day", 203001): 0.15,
                    ("Hydro_Simplified_Water", "day", 203002): 0.15,
                }.items()
            )
        )
        actual_min_power = OrderedDict(
            sorted(
                {
                    (
                        prj,
                        bt,
                        horizon,
                    ): instance.gen_hydro_simplified_water_min_power_fraction[
                        prj, bt, horizon
                    ]
                    for (
                        prj,
                        bt,
                        horizon,
                    ) in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS
                }.items()
            )
        )
        self.assertDictEqual(expected_min_power, actual_min_power)

        # Param: gen_hydro_simplified_water_max_power_fraction
        expected_max_power = OrderedDict(
            sorted(
                {
                    ("Hydro_Simplified_Water", "day", 202001): 1,
                    ("Hydro_Simplified_Water", "day", 202002): 1,
                    ("Hydro_Simplified_Water", "day", 203001): 1,
                    ("Hydro_Simplified_Water", "day", 203002): 1,
                }.items()
            )
        )
        actual_max_power = OrderedDict(
            sorted(
                {
                    (
                        prj,
                        bt,
                        horizon,
                    ): instance.gen_hydro_simplified_water_max_power_fraction[
                        prj, bt, horizon
                    ]
                    for (
                        prj,
                        bt,
                        horizon,
                    ) in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_BT_HRZS
                }.items()
            )
        )
        self.assertDictEqual(expected_max_power, actual_max_power)

        # Per-timepoint gross power bounds (hydro_tmp_power_bounds.tab; "." =
        # no bound on that side)
        self.assertListEqual(
            sorted(
                [
                    ("Hydro_Simplified_Water", 20200101),
                    ("Hydro_Simplified_Water", 20200103),
                ]
            ),
            sorted(
                [
                    k
                    for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND
                ]
            ),
        )
        self.assertListEqual(
            sorted(
                [
                    ("Hydro_Simplified_Water", 20200102),
                    ("Hydro_Simplified_Water", 20200103),
                ]
            ),
            sorted(
                [
                    k
                    for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND
                ]
            ),
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", 20200101): 0.2,
                ("Hydro_Simplified_Water", 20200103): 0.1,
            },
            {
                k: instance.gen_hydro_simplified_water_min_gross_power_fraction[k]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MIN_POWER_BOUND
            },
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", 20200102): 0.9,
                ("Hydro_Simplified_Water", 20200103): 0.8,
            },
            {
                k: instance.gen_hydro_simplified_water_max_gross_power_fraction[k]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS_W_MAX_POWER_BOUND
            },
        )

        # Horizon energy bounds (hydro_bt_hrz_energy_bounds.tab; the year
        # horizon is a balancing type other than the project's own)
        self.assertListEqual(
            sorted(
                [
                    ("Hydro_Simplified_Water", "day", 202001),
                    ("Hydro_Simplified_Water", "year", 2020),
                ]
            ),
            sorted(
                [
                    k
                    for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND
                ]
            ),
        )
        self.assertListEqual(
            sorted(
                [
                    ("Hydro_Simplified_Water", "day", 203002),
                    ("Hydro_Simplified_Water", "year", 2020),
                ]
            ),
            sorted(
                [
                    k
                    for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND
                ]
            ),
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", "day", 202001): 0.3,
                ("Hydro_Simplified_Water", "year", 2020): 0.2,
            },
            {
                k: instance.gen_hydro_simplified_water_min_average_gross_power_fraction[
                    k
                ]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MIN_ENERGY_BOUND
            },
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", "day", 203002): 0.9,
                ("Hydro_Simplified_Water", "year", 2020): 0.8,
            },
            {
                k: instance.gen_hydro_simplified_water_max_average_gross_power_fraction[
                    k
                ]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_BT_HRZS_W_MAX_ENERGY_BOUND
            },
        )

        # Windowed ramp limits (hydro_ramp_limits.tab / hydro_ramp_limit_values.tab)
        self.assertListEqual(
            sorted(
                [
                    ("Hydro_Simplified_Water", "1hour_down"),
                    ("Hydro_Simplified_Water", "3hour_up"),
                ]
            ),
            sorted([k for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS]),
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", "1hour_down"): -1,
                ("Hydro_Simplified_Water", "3hour_up"): 1,
            },
            {
                k: instance.gen_hydro_simplified_water_ramp_limit_up_or_down[k]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS
            },
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", "1hour_down"): 1,
                ("Hydro_Simplified_Water", "3hour_up"): 3,
            },
            {
                k: instance.gen_hydro_simplified_water_ramp_limit_n_hours[k]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS
            },
        )
        self.assertDictEqual(
            {
                ("Hydro_Simplified_Water", "1hour_down", "day", 202001): 1.5,
                ("Hydro_Simplified_Water", "3hour_up", "day", 202001): 2,
                ("Hydro_Simplified_Water", "3hour_up", "day", 202002): 2.5,
                # "." in the tab file (a NULL delta) = no limit on that horizon
                ("Hydro_Simplified_Water", "1hour_down", "day", 202002): float("inf"),
            },
            {
                k: instance.gen_hydro_simplified_water_ramp_limit_bt_hrz_allowed_delta_mw[
                    k
                ]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMITS_BT_HRZ
            },
        )
        tmp_delta = instance.gen_hydro_simplified_water_ramp_limit_tmp_allowed_delta_mw
        self.assertEqual(
            tmp_delta["Hydro_Simplified_Water", "1hour_down", 20200101], 1.5
        )
        self.assertEqual(tmp_delta["Hydro_Simplified_Water", "3hour_up", 20200101], 2)
        self.assertEqual(
            tmp_delta["Hydro_Simplified_Water", "1hour_down", 20200201], float("inf")
        )
        # Windows: from 20200101 (1 hour) the 1-hour limit reaches the next
        # timepoint only; the 3-hour limit reaches 20200102 (3 hours long)
        # and the timepoint after it
        dep_arr = set(instance.GEN_HYDRO_SIMPLIFIED_WATER_RAMP_LIMIT_DEP_ARR_TMPS)
        self.assertIn(
            ("Hydro_Simplified_Water", "1hour_down", 20200101, 20200102), dep_arr
        )
        self.assertNotIn(
            ("Hydro_Simplified_Water", "1hour_down", 20200101, 20200103), dep_arr
        )
        self.assertIn(
            ("Hydro_Simplified_Water", "3hour_up", 20200101, 20200102), dep_arr
        )
        self.assertIn(
            ("Hydro_Simplified_Water", "3hour_up", 20200101, 20200103), dep_arr
        )
        self.assertNotIn(
            ("Hydro_Simplified_Water", "3hour_up", 20200101, 20200104), dep_arr
        )

        # Violation flags and penalties (optional projects.tab columns; only
        # the tmp-max and budget ones are set, the rest default to 0)
        self.assertEqual(
            instance.gen_hydro_simplified_water_allow_hydro_tmp_max_power_violation[
                "Hydro_Simplified_Water"
            ],
            1,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_hydro_tmp_max_power_violation_penalty_per_mwh[
                "Hydro_Simplified_Water"
            ],
            500,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_allow_hydro_energy_budget_violation[
                "Hydro_Simplified_Water"
            ],
            1,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_hydro_energy_budget_violation_penalty_per_mwh[
                "Hydro_Simplified_Water"
            ],
            1000,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_allow_hydro_tmp_min_power_violation[
                "Hydro_Simplified_Water"
            ],
            0,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_allow_hydro_hrz_min_energy_violation[
                "Hydro_Simplified_Water"
            ],
            0,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_allow_hydro_hrz_max_energy_violation[
                "Hydro_Simplified_Water"
            ],
            0,
        )
        self.assertEqual(
            instance.gen_hydro_simplified_water_hydro_hrz_min_energy_violation_penalty_per_mwh[
                "Hydro_Simplified_Water"
            ],
            0,
        )

        # GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS
        expected_tmps = sorted(get_project_operational_timepoints(expected_projects))
        actual_tmps = sorted(
            [tmp for tmp in instance.GEN_HYDRO_SIMPLIFIED_WATER_OPR_TMPS]
        )
        self.assertListEqual(expected_tmps, actual_tmps)

        # Param: gen_hydro_simplified_water_ramp_up_when_on_rate
        expected_ramp_up = OrderedDict(sorted({"Hydro_Simplified_Water": 0.5}.items()))
        actual_ramp_up = OrderedDict(
            sorted(
                {
                    prj: instance.gen_hydro_simplified_water_ramp_up_when_on_rate[prj]
                    for prj in instance.GEN_HYDRO_SIMPLIFIED_WATER
                }.items()
            )
        )
        self.assertDictEqual(expected_ramp_up, actual_ramp_up)

        # Param: gen_hydro_simplified_water_ramp_down_when_on_rate
        expected_ramp_down = OrderedDict(
            sorted({"Hydro_Simplified_Water": 0.5}.items())
        )
        actual_ramp_down = OrderedDict(
            sorted(
                {
                    prj: instance.gen_hydro_simplified_water_ramp_down_when_on_rate[prj]
                    for prj in instance.GEN_HYDRO_SIMPLIFIED_WATER
                }.items()
            )
        )
        self.assertDictEqual(expected_ramp_down, actual_ramp_down)

    def test_energy_storage_data_loaded_correctly(self):
        """
        Energy-storage state inputs (hydro_energy_storage.tab): the set of
        project-timepoints with a state, the inflow energy, the bounds with
        their defaults ("." = 0 min / no max) and the sparse start/end targets.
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
        prj = "Hydro_Simplified_Water"
        tmps = [20200101, 20200102, 20200103, 20200201, 20200202]
        self.assertListEqual(
            sorted([(prj, t) for t in tmps]),
            sorted(list(instance.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS)),
        )
        inflow = instance.gen_hydro_simplified_water_inflow_energy_mw
        self.assertDictEqual(
            {(prj, t): v for t, v in zip(tmps, [3, 3.5, 2, 4, 4])},
            {
                k: inflow[k]
                for k in instance.GEN_HYDRO_SIMPLIFIED_WATER_STORAGE_OPR_TMPS
            },
        )
        min_mwh = instance.gen_hydro_simplified_water_min_stored_energy_mwh
        max_mwh = instance.gen_hydro_simplified_water_max_stored_energy_mwh
        self.assertEqual(min_mwh[prj, 20200101], 0)  # "." -> default 0
        self.assertEqual(min_mwh[prj, 20200102], 1)
        self.assertEqual(max_mwh[prj, 20200102], 10)
        self.assertEqual(max_mwh[prj, 20200103], float("inf"))  # "." -> no max
        start = instance.gen_hydro_simplified_water_starting_stored_energy_mwh
        end = instance.gen_hydro_simplified_water_ending_stored_energy_mwh
        self.assertEqual(sorted(start.sparse_keys()), [(prj, 20200201)])
        self.assertEqual(start[prj, 20200201], 6)
        self.assertEqual(sorted(end.sparse_keys()), [(prj, 20200202)])
        self.assertEqual(end[prj, 20200202], 5)


if __name__ == "__main__":
    unittest.main()
