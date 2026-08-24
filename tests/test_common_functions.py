# Copyright 2026 Sylvan Energy Analytics LLC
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

import os
import tempfile
import unittest
import warnings

import numpy as np
import pandas as pd

from pyomo.environ import AbstractModel, Any, DataPortal, Param, Set

from gridpath.common_functions import (
    create_results_df,
    get_results_export_complete_file_path,
    load_tab_file_into_data_portal,
    results_export_complete,
    update_results_df,
    write_results_export_complete_file,
)


class TestUpdateResultsDf(unittest.TestCase):
    """
    update_results_df must add results columns to the consolidated results
    dataframes at the *source* column's dtype. Creating the columns as
    object dtype (e.g. by assigning None first) makes numeric columns store
    boxed Python floats -- roughly an order of magnitude more memory on the
    multi-million-row production-scale results dataframes.
    """

    def setUp(self):
        self.index = pd.MultiIndex.from_tuples(
            [("p1", 1), ("p1", 2), ("p2", 1)], names=["project", "timepoint"]
        )
        self.target = pd.DataFrame(index=self.index)

    def test_numeric_columns_stay_float64(self):
        results_df = pd.DataFrame({"power_mw": [1.5, 2.5]}, index=self.index[:2])
        update_results_df(self.target, results_df)

        self.assertEqual(str(self.target["power_mw"].dtype), "float64")
        self.assertEqual(self.target["power_mw"].tolist()[:2], [1.5, 2.5])
        # rows not covered by the results are NaN
        self.assertTrue(np.isnan(self.target["power_mw"].iloc[2]))

    def test_none_values_coerce_to_float64_nan(self):
        # Duals can be None (e.g. duals_wrapper on a MIP); pandas coerces
        # [float, None] to float64 with NaN at DataFrame construction
        results_df = create_results_df(
            index_columns=["project", "timepoint"],
            results_columns=["dual"],
            data=[["p1", 1, 100.0], ["p1", 2, None]],
        )
        update_results_df(self.target, results_df)

        self.assertEqual(str(self.target["dual"].dtype), "float64")
        self.assertEqual(self.target["dual"].iloc[0], 100.0)
        self.assertTrue(np.isnan(self.target["dual"].iloc[1]))

    def test_string_columns_keep_source_dtype_without_warnings(self):
        # str dtype under pandas 3, object under pandas 2
        results_df = pd.DataFrame({"ba": ["Zone1", "Zone2"]}, index=self.index[:2])
        with warnings.catch_warnings():
            # a float-initialized target column would raise a pandas
            # FutureWarning on string update; the source-dtype
            # initialization must not
            warnings.simplefilter("error")
            update_results_df(self.target, results_df)

        self.assertEqual(self.target["ba"].dtype, results_df["ba"].dtype)
        self.assertEqual(self.target["ba"].tolist()[:2], ["Zone1", "Zone2"])

    def test_existing_column_values_are_merged_not_wiped(self):
        # Multiple modules (e.g. operational types) can write disjoint row
        # subsets of the same column; a later write must not wipe an
        # earlier one
        update_results_df(
            self.target, pd.DataFrame({"committed_mw": [5.0]}, index=self.index[:1])
        )
        update_results_df(
            self.target, pd.DataFrame({"committed_mw": [7.0]}, index=self.index[2:])
        )

        self.assertEqual(self.target["committed_mw"].iloc[0], 5.0)
        self.assertTrue(np.isnan(self.target["committed_mw"].iloc[1]))
        self.assertEqual(self.target["committed_mw"].iloc[2], 7.0)


class TestResultsExportCompleteFile(unittest.TestCase):
    def test_write_and_check(self):
        with tempfile.TemporaryDirectory() as scenario_directory:
            cell_args = {
                "scenario_directory": scenario_directory,
                "weather_iteration": "weather_iteration_1",
                "hydro_iteration": "",
                "availability_iteration": "",
                "subproblem": "1",
                "stage": "",
            }
            os.makedirs(
                os.path.dirname(get_results_export_complete_file_path(**cell_args))
            )

            self.assertFalse(results_export_complete(**cell_args))
            write_results_export_complete_file(**cell_args)
            self.assertTrue(results_export_complete(**cell_args))
            # Written atomically: no temporary file left behind
            self.assertFalse(
                os.path.exists(
                    get_results_export_complete_file_path(**cell_args) + ".part"
                )
            )


class TestLoadTabFileIntoDataPortal(unittest.TestCase):
    """
    load_tab_file_into_data_portal replaces DataPortal.load() for the
    "table" format, so it must put exactly the same components, keys, values,
    and Python types into the DataPortal -- except for the cases it
    deliberately handles better (infinite values and empty cells, both of
    which the Pyomo reader cannot represent).
    """

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

    def write_tab_file(self, text):
        path = os.path.join(self.tmp_dir.name, "inputs.tab")
        with open(path, "w") as f:
            f.write(text)
        return path

    @staticmethod
    def build_model(dimen, n_params):
        model = AbstractModel()
        model.IDX = Set(dimen=dimen, within=Any)
        params = []
        for i in range(n_params):
            setattr(model, "param{}".format(i), Param(model.IDX, within=Any))
            params.append(getattr(model, "param{}".format(i)))
        return model, params

    def load_both_ways(self, path, dimen=2, n_params=1):
        """Return (data from DataPortal.load, data from the helper)."""
        results = []
        for use_helper in (False, True):
            model, params = self.build_model(dimen, n_params)
            param_arg = tuple(params) if n_params > 1 else params[0]
            data_portal = DataPortal()
            if use_helper:
                load_tab_file_into_data_portal(
                    data_portal=data_portal,
                    filename=path,
                    index=model.IDX,
                    param=param_arg,
                )
            else:
                data_portal.load(filename=path, index=model.IDX, param=param_arg)
            results.append(data_portal.data())
        return results

    def assert_same_as_pyomo(self, text, dimen=2, n_params=1):
        path = self.write_tab_file(text)
        pyomo_data, helper_data = self.load_both_ways(path, dimen, n_params)
        self.assertEqual(sorted(pyomo_data.keys()), sorted(helper_data.keys()))
        self.assertEqual(list(pyomo_data["IDX"][None]), list(helper_data["IDX"][None]))
        self.assertEqual(
            [type(k) for k in pyomo_data["IDX"][None]],
            [type(k) for k in helper_data["IDX"][None]],
        )
        for name in pyomo_data:
            if name == "IDX":
                continue
            self.assertEqual(pyomo_data[name], helper_data[name], name)
            self.assertEqual(
                {type(v) for v in pyomo_data[name].values()},
                {type(v) for v in helper_data[name].values()},
                name,
            )

    def test_numeric_values_match_pyomo(self):
        self.assert_same_as_pyomo("z\tc\tv\nZone1\tall\t1\nZone2\tall\t2.5\n")

    def test_null_sentinel_matches_pyomo(self):
        """A "." value is skipped, but its index still enters the Set."""
        self.assert_same_as_pyomo("z\tc\tv\nZone1\tall\t.\nZone2\tall\t5\n")

    def test_string_values_match_pyomo(self):
        """Some GridPath params take strings, e.g. load_level_default."""
        self.assert_same_as_pyomo(
            "z\tc\tv\nZone1\tall\tundefined\nZone2\tall\tundefined\n"
        )

    def test_mixed_string_and_numeric_values_match_pyomo(self):
        """Pyomo converts token by token, so one column can hold both."""
        self.assert_same_as_pyomo(
            "z\tc\tv\nZone1\tall\tundefined\nZone2\tall\t5\nZone3\tall\t.\n"
        )

    def test_one_dimensional_index_matches_pyomo(self):
        """A dimen-1 index gives scalar keys, not one-tuples."""
        self.assert_same_as_pyomo("z\tv\nZone1\t1.5\nZone2\t.\n", dimen=1, n_params=1)

    def test_multiple_params_match_pyomo(self):
        self.assert_same_as_pyomo(
            "z\tc\tv1\tv2\nZone1\tall\t1\t.\nZone2\tall\t.\t2.5\n",
            n_params=2,
        )

    def test_integer_and_string_index_types_match_pyomo(self):
        """Timepoint columns must load as ints, as they do through Pyomo."""
        path = self.write_tab_file("z\tt\tv\nZone1\t20200101\t1.0\n")
        pyomo_data, helper_data = self.load_both_ways(path)
        self.assertEqual([("Zone1", 20200101)], list(helper_data["IDX"][None]))
        self.assertEqual(list(pyomo_data["IDX"][None]), list(helper_data["IDX"][None]))

    def test_infinite_values_are_loaded_as_floats(self):
        """
        Pyomo's reader cannot represent infinity: "inf" comes back as the
        *string* 'inf' (which then fails Param domain validation), and
        "9e999" raises OverflowError. The helper loads all the spellings as
        floats.
        """
        path = self.write_tab_file(
            "z\tc\tv\nZone1\tall\tinf\nZone2\tall\t1.0e999\n"
            "Zone3\tall\t-inf\nZone4\tall\tInfinity\n"
        )
        model, params = self.build_model(dimen=2, n_params=1)
        data_portal = DataPortal()
        load_tab_file_into_data_portal(
            data_portal=data_portal,
            filename=path,
            index=model.IDX,
            param=params[0],
        )
        self.assertEqual(
            {
                ("Zone1", "all"): float("inf"),
                ("Zone2", "all"): float("inf"),
                ("Zone3", "all"): float("-inf"),
                ("Zone4", "all"): float("inf"),
            },
            data_portal.data()["param0"],
        )

    def test_empty_cell_is_treated_as_missing(self):
        """
        Pyomo's reader raises IndexError on an empty trailing cell (it splits
        on runs of whitespace, so the empty field disappears). The helper
        treats it as missing, i.e. the same as the "." sentinel.
        """
        path = self.write_tab_file("z\tc\tv\nZone1\tall\t\nZone2\tall\t7\n")
        model, params = self.build_model(dimen=2, n_params=1)
        data_portal = DataPortal()
        with self.assertRaises(IndexError):
            DataPortal().load(filename=path, index=model.IDX, param=params[0])
        load_tab_file_into_data_portal(
            data_portal=data_portal,
            filename=path,
            index=model.IDX,
            param=params[0],
        )
        self.assertEqual(
            [("Zone1", "all"), ("Zone2", "all")],
            list(data_portal.data()["IDX"][None]),
        )
        self.assertEqual({("Zone2", "all"): 7.0}, data_portal.data()["param0"])

    def test_too_few_columns_raises(self):
        path = self.write_tab_file("v\n1.0\n")
        model, params = self.build_model(dimen=1, n_params=1)
        with self.assertRaises(ValueError):
            load_tab_file_into_data_portal(
                data_portal=DataPortal(),
                filename=path,
                index=model.IDX,
                param=params[0],
            )


if __name__ == "__main__":
    unittest.main()
