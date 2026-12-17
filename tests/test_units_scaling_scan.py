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
Tests of the units scaling scan (tests/scan_units_scaling.py) and of the
numerics report on a small example.

The scan is what the units registry is trusted on, so the tests here check
that the scan itself can be trusted: that it passes on an example with the
registry as is, and that it fails when a unit in the registry is wrong.
The examples are written to a temporary directory from the test examples
database, so the tests do not depend on the state of the examples directory.
"""

import contextlib
import csv
import io
import logging
import os
import shutil
import tempfile
import unittest
import warnings
from unittest import mock

from db import create_database
from db.utilities import port_csvs_to_db, scenario
from gridpath import get_scenario_inputs, numerics_report, run_scenario
from gridpath.auxiliary import units_scaling
from gridpath.auxiliary.units_scaling import INPUT, RESULT
from gridpath.numerics_report import OBJECTIVE, RIGHT_HAND_SIDE
from tests import scan_units_scaling

DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"
REPO_DIRECTORY = os.path.join(os.path.dirname(__file__), "..")
EXAMPLE = "test"
NATIVE_TWIN = "2periods_new_build_2zones_new_build_transmission"
SCALED_EXAMPLE = NATIVE_TWIN + "_units_scaling"
FACTORS = scan_units_scaling.FACTOR_SETS[0]
LOAD_BALANCE_CONSTRAINT = "Meet_Load_Constraint"
NEW_BUILD_VARIABLE = "GenNewLin_Build_MW"


def registry_with_unit(kind, file_name, column, unit):
    """
    :return: the units registry with the unit of a column replaced
    """
    registry = units_scaling.load_units_registry()
    assert registry[(kind, file_name)][column] != unit
    registry[(kind, file_name)][column] = unit

    return registry


class ExamplesTestCase(unittest.TestCase):
    """
    Writes the inputs of SCENARIOS to a temporary scenario location and
    solves the SOLVED_SCENARIOS.
    """

    SCENARIOS = []
    SOLVED_SCENARIOS = []

    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = os.path.join(cls.tmp_dir.name, "examples.db")
        cls.scenario_location = os.path.join(cls.tmp_dir.name, "scenarios")
        os.makedirs(cls.scenario_location)

        template_path = os.environ.get(DB_TEMPLATE_ENV_VAR)
        if template_path and os.path.exists(template_path):
            shutil.copyfile(template_path, cls.db_path)
        else:
            csv_path = os.path.join(REPO_DIRECTORY, "db", "csvs_test_examples")
            create_database.main(
                [
                    "--database",
                    cls.db_path,
                    "--db_schema",
                    os.path.join(REPO_DIRECTORY, "db", "db_schema.sql"),
                    "--data_directory",
                    os.path.join(REPO_DIRECTORY, "db", "data"),
                ]
            )
            port_csvs_to_db.main(
                ["--database", cls.db_path, "--csv_location", csv_path, "--quiet"]
            )
            scenario.main(
                [
                    "--database",
                    cls.db_path,
                    "--csv_path",
                    os.path.join(csv_path, "scenarios.csv"),
                    "--quiet",
                ]
            )

        for scenario_name in cls.SCENARIOS:
            get_scenario_inputs.main(
                [
                    "--database",
                    cls.db_path,
                    "--scenario",
                    scenario_name,
                    "--scenario_location",
                    cls.scenario_location,
                    "--quiet",
                ]
            )
        for scenario_name in cls.SOLVED_SCENARIOS:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                run_scenario.main(
                    [
                        "--scenario",
                        scenario_name,
                        "--scenario_location",
                        cls.scenario_location,
                        "--quiet",
                        "--mute_solver_output",
                    ]
                )

    @classmethod
    def tearDownClass(cls):
        cls.tmp_dir.cleanup()


class TestUnitsScalingScan(ExamplesTestCase):
    SCENARIOS = [EXAMPLE, NATIVE_TWIN, SCALED_EXAMPLE]
    # The native results that the solve mode compares with
    SOLVED_SCENARIOS = [EXAMPLE]

    def setUp(self):
        # The scan silences the warnings and the logging of the process it
        # runs in; do not let that leak into the other tests
        self.enterContext(warnings.catch_warnings())
        self.addCleanup(logging.disable, logging.NOTSET)

    def run_scan(self, *arguments):
        """
        :return: the exit code of the scan and what it printed
        """
        output = io.StringIO()
        exit_code = 0
        with contextlib.redirect_stdout(output):
            try:
                scan_units_scaling.main(
                    [
                        "--scenario_location",
                        self.scenario_location,
                        "--n_parallel",
                        "1",
                    ]
                    + list(arguments)
                )
            except SystemExit as e:
                exit_code = e.code

        return exit_code, output.getvalue()

    def test_list_scenarios(self):
        """
        Scenarios whose inputs are already in scaled units are not scanned.
        """
        self.assertEqual(
            scan_units_scaling.list_scenarios(self.scenario_location),
            sorted([EXAMPLE, NATIVE_TWIN]),
        )
        self.assertEqual(
            scan_units_scaling.list_scenarios(self.scenario_location, [EXAMPLE]),
            [EXAMPLE],
        )

    def test_structural_check_passes(self):
        outcome = scan_units_scaling.structural_check_scenario(
            (self.scenario_location, EXAMPLE, FACTORS)
        )
        self.assertEqual(outcome["failures"], [])
        self.assertEqual(outcome["built"], 1)
        self.assertEqual(outcome["not_built"], [])
        self.assertGreater(outcome["size"], 0)
        self.assertIn(("projects.tab", "variable_om_cost_per_mwh"), outcome["columns"])

    def test_structural_check_fails_on_wrong_input_unit(self):
        """
        A cost per unit of energy registered as, e.g., a cost is rescaled by
        the wrong factor, which the structural check must see, whichever the
        metric that is wrong.
        """
        for column, wrong_unit in [
            ("variable_om_cost_per_mwh", "cost"),
            ("variable_om_cost_per_mwh", "1/power"),
            ("variable_om_cost_per_mwh", "1"),
        ]:
            with self.subTest(column=column, wrong_unit=wrong_unit):
                registry = registry_with_unit(INPUT, "projects.tab", column, wrong_unit)
                with mock.patch.object(
                    units_scaling, "load_units_registry", return_value=registry
                ):
                    outcome = scan_units_scaling.structural_check_scenario(
                        (self.scenario_location, EXAMPLE, FACTORS)
                    )
                self.assertNotEqual(outcome["failures"], [])

    def test_structural_check_fails_on_unregistered_column(self):
        registry = units_scaling.load_units_registry()
        del registry[(INPUT, "projects.tab")]["variable_om_cost_per_mwh"]
        with mock.patch.object(
            units_scaling, "load_units_registry", return_value=registry
        ):
            outcome = scan_units_scaling.structural_check_scenario(
                (self.scenario_location, EXAMPLE, FACTORS)
            )
        self.assertEqual(len(outcome["failures"]), 1)
        self.assertIn("variable_om_cost_per_mwh", outcome["failures"][0])

    def test_perturbation_check(self):
        """
        A column is verified only if its values make it into the problem:
        the variable O&M cost does; the unit size is only used when the
        results are exported.
        """
        columns = [
            ("projects.tab", "variable_om_cost_per_mwh"),
            ("projects.tab", "unit_size_mw"),
        ]
        self.assertEqual(
            scan_units_scaling.perturbation_check(
                (self.scenario_location, EXAMPLE, columns)
            ),
            [("projects.tab", "variable_om_cost_per_mwh")],
        )

    def test_check_registry_verified(self):
        registry_file = os.path.join(self.tmp_dir.name, "registry.csv")
        rows = [
            ["kind", "file", "column", "unit", "verified"],
            [INPUT, "projects.tab", "project", "1", ""],
            [INPUT, "projects.tab", "cost_a", "cost/power", "1"],
            [INPUT, "projects.tab", "cost_b", "cost/power", "1"],
            [INPUT, "projects.tab", "cost_c", "cost/power", "0"],
            [RESULT, "project_timepoint.csv", "power_mw", "power", "0"],
        ]
        with open(registry_file, "w", newline="") as f:
            csv.writer(f, lineterminator="\n").writerows(rows)
        verified = {("projects.tab", "cost_a"), ("projects.tab", "cost_c")}

        with mock.patch.object(
            scan_units_scaling, "UNITS_REGISTRY_FILE", registry_file
        ):
            # Up to date
            self.assertEqual(
                scan_units_scaling.check_registry_verified(
                    INPUT,
                    {("projects.tab", "cost_a"), ("projects.tab", "cost_b")},
                    False,
                ),
                [],
            )
            # Out of date: reported, and the file is not touched
            out_of_date = scan_units_scaling.check_registry_verified(
                INPUT, verified, False
            )
            self.assertEqual(len(out_of_date), 2)
            self.assertIn("cost_b", out_of_date[0])
            self.assertIn("cost_c", out_of_date[1])
            with open(registry_file, "r", newline="") as f:
                self.assertEqual(list(csv.reader(f)), rows)
            # Updated: only the rows of the kind
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    scan_units_scaling.check_registry_verified(INPUT, verified, True),
                    [],
                )
            with open(registry_file, "r", newline="") as f:
                updated_rows = list(csv.reader(f))
        self.assertEqual([row[4] for row in updated_rows[1:]], ["", "1", "0", "1", "0"])
        self.assertEqual([row[:4] for row in updated_rows], [row[:4] for row in rows])

    def test_structural_scan(self):
        exit_code, output = self.run_scan("--quiet")
        self.assertEqual(exit_code, 0, output)
        self.assertIn(
            "Structural check of 2 scenarios: 2 problems built in native and "
            "scaled units (0 not built), 0 nonlinear rows not checked, 0 "
            "failure(s).",
            output,
        )

    def test_structural_scan_fails(self):
        """
        The scan exits with an error on a wrong unit, and when the verified
        column of the registry does not match what the scan finds (two
        examples do not use all the columns that the registry has as
        verified).
        """
        registry = registry_with_unit(
            INPUT, "projects.tab", "variable_om_cost_per_mwh", "cost"
        )
        with mock.patch.object(
            units_scaling, "load_units_registry", return_value=registry
        ):
            exit_code, output = self.run_scan("--scenarios", EXAMPLE)
        self.assertEqual(exit_code, 1, output)
        self.assertIn("FAILED " + EXAMPLE, output)

        exit_code, output = self.run_scan("--quiet", "--check_verified")
        self.assertEqual(exit_code, 1, output)
        self.assertIn("0 failure(s)", output)
        self.assertIn(
            "the verified column of the units registry is out of date", output
        )

        exit_code, output = self.run_scan("--quiet", "--scenarios", "no_such_scenario")
        self.assertEqual(exit_code, 1, output)
        self.assertIn("no problem was built", output)

    def test_solve_scan(self):
        """
        Solved in scaled units, the example has the objective function value
        and the results of the native solve, and the scenario without native
        results is skipped.
        """
        outcome = scan_units_scaling.solve_check_scenario(
            (self.scenario_location, EXAMPLE)
        )
        self.assertEqual(outcome["failures"], [])
        self.assertIsNone(outcome["skipped"])
        self.assertEqual(outcome["attempts"], 1)
        self.assertIn(
            ("project_timepoint.csv", "power_mw"), outcome["matching_columns"]
        )

        exit_code, output = self.run_scan("--solve")
        self.assertEqual(exit_code, 0, output)
        self.assertIn(
            "Solve check of 2 scenarios: 1 match the native results (0 needed "
            "another set of scale factors), 1 skipped, 0 failure(s).",
            output,
        )
        self.assertIn(f"SKIPPED {NATIVE_TWIN}: no native results", output)

    def test_solve_check_fails_on_wrong_objective(self):
        scenario_location = os.path.join(self.tmp_dir.name, "wrong_objective")
        shutil.copytree(
            os.path.join(self.scenario_location, EXAMPLE),
            os.path.join(scenario_location, EXAMPLE),
        )
        objective_file = os.path.join(
            scenario_location, EXAMPLE, "results", "objective_function_value.txt"
        )
        with open(objective_file) as f:
            objective = float(f.read())
        with open(objective_file, "w") as f:
            f.write(str(objective * FACTORS["cost"]))
        outcome = scan_units_scaling.solve_check_scenario((scenario_location, EXAMPLE))
        self.assertEqual(len(outcome["failures"]), 1)
        self.assertIn("objective function value", outcome["failures"][0])

    def test_compare_results_file(self):
        """
        A results column that is off by the same power of the scale factors
        in its rows is a mismatch; one that differs otherwise (another
        solution of a degenerate problem) is not.
        """
        native_file = os.path.join(self.tmp_dir.name, "native.csv")
        scaled_file = os.path.join(self.tmp_dir.name, "scaled.csv")
        header = ["project", "power_mw", "cost", "other_cost", "degenerate", "zero"]
        native_rows = [
            ["Gas", "10", "100", "5", "3", "0"],
            ["Coal", "20", "300", "6", "4", "0"],
            ["Wind", "0", "0", "7", "5", "0"],
        ]
        k_power, k_cost = FACTORS["power"], FACTORS["cost"]
        scaled_rows = [
            ["Gas", "10.0", str(100 * k_cost / k_power), str(5 / k_cost), "4", "0"],
            ["Coal", "20.0", str(300 * k_cost / k_power), str(6 / k_cost), "3", "0"],
            ["Wind", "0.0", "0", str(7 / k_cost), "5", "0"],
        ]
        for file_path, rows in [(native_file, native_rows), (scaled_file, scaled_rows)]:
            with open(file_path, "w", newline="") as f:
                csv.writer(f).writerows([header] + rows)

        mismatches, matching_columns = scan_units_scaling.compare_results_file(
            native_file, scaled_file, FACTORS
        )
        self.assertEqual(sorted(mismatches), ["cost", "other_cost"])
        self.assertEqual(
            mismatches["cost"],
            "2 of 2 differing values are the native value x power^-1*cost",
        )
        self.assertEqual(
            mismatches["other_cost"],
            "3 of 3 differing values are the native value x cost^-1",
        )
        self.assertEqual(matching_columns, {"power_mw", "degenerate"})

        # Different columns; a different number of rows is not compared
        with open(scaled_file, "w", newline="") as f:
            csv.writer(f).writerows([header[:-1]] + [r[:-1] for r in scaled_rows])
        self.assertEqual(
            scan_units_scaling.compare_results_file(native_file, scaled_file, FACTORS),
            ({"(header)": "the columns differ"}, set()),
        )
        with open(scaled_file, "w", newline="") as f:
            csv.writer(f).writerows([header] + scaled_rows[:-1])
        self.assertEqual(
            scan_units_scaling.compare_results_file(native_file, scaled_file, FACTORS),
            ({}, set()),
        )


class TestNumericsReport(ExamplesTestCase):
    SCENARIOS = [NATIVE_TWIN, SCALED_EXAMPLE]

    def report(self, scenario_name, *arguments):
        """
        :return: the numerics by problem and what the report printed
        """
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            numerics = numerics_report.main(
                [
                    "--scenario",
                    scenario_name,
                    "--scenario_location",
                    self.scenario_location,
                ]
                + list(arguments)
            )

        return numerics, output.getvalue()

    def test_range(self):
        value_range = numerics_report.Range()
        self.assertEqual(str(value_range), "no nonzero values")
        self.assertEqual(value_range.orders_of_magnitude, 0)
        for value in [None, 0, float("inf"), -200, 0.002, 5]:
            value_range.add(value)
        self.assertEqual(
            (value_range.count, value_range.minimum, value_range.maximum),
            (3, 0.002, 200),
        )
        self.assertAlmostEqual(value_range.orders_of_magnitude, 5)
        self.assertEqual(str(value_range), "[0.002, 200] (5.0 orders of magnitude)")
        other_range = numerics_report.Range()
        other_range.add(3000)
        value_range.merge(other_range)
        self.assertEqual(
            (value_range.count, value_range.minimum, value_range.maximum),
            (4, 0.002, 3000),
        )

    def test_report(self):
        """
        The report of the example in scaled units says so, and has the
        ranges of the native twin's problem rescaled.
        """
        native, native_output = self.report(NATIVE_TWIN)
        output_file = os.path.join(self.tmp_dir.name, "numerics.csv")
        scaled, scaled_output = self.report(
            SCALED_EXAMPLE, "--n_extremes", "0", "--output", output_file
        )

        self.assertEqual(list(native), ["(single)"])
        scaled_problem = (
            "(single) (in scaled units: power x 1000, cost x 1e+06, fuel x 1000)"
        )
        self.assertEqual(list(scaled), [scaled_problem])
        native, scaled = native["(single)"], scaled[scaled_problem]

        self.assertIn(f"Scenario: {NATIVE_TWIN}\nProblem: (single)\n", native_output)
        self.assertIn(f"Problem: {scaled_problem}\n", scaled_output)
        for quantity in numerics_report.QUANTITIES:
            self.assertIn(f"  {quantity}: ", native_output)
            self.assertIn(f"  {quantity}: ", scaled_output)
            self.assertEqual(sorted(native[quantity]), sorted(scaled[quantity]))
        self.assertIn("    smallest: ", native_output)
        self.assertIn("    largest: ", native_output)
        self.assertNotIn("smallest", scaled_output)

        # The load (MW) is in GW in the scaled problem, and the cost of new
        # capacity (USD per MW) in million USD per GW
        for value in ["minimum", "maximum"]:
            self.assertAlmostEqual(
                getattr(native[RIGHT_HAND_SIDE][LOAD_BALANCE_CONSTRAINT], value),
                1e3 * getattr(scaled[RIGHT_HAND_SIDE][LOAD_BALANCE_CONSTRAINT], value),
            )
            self.assertAlmostEqual(
                getattr(native[OBJECTIVE][NEW_BUILD_VARIABLE], value),
                1e6 / 1e3 * getattr(scaled[OBJECTIVE][NEW_BUILD_VARIABLE], value),
            )

        with open(output_file, "r", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual({row["problem"] for row in rows}, {scaled_problem})
        self.assertEqual(
            {row["quantity"] for row in rows},
            {
                quantity
                for quantity in numerics_report.QUANTITIES
                if any(r.count > 0 for r in scaled[quantity].values())
            },
        )
        csv_row = [
            row
            for row in rows
            if row["quantity"] == RIGHT_HAND_SIDE
            and row["component"] == LOAD_BALANCE_CONSTRAINT
        ]
        self.assertEqual(len(csv_row), 1)
        self.assertEqual(
            float(csv_row[0]["maximum"]),
            scaled[RIGHT_HAND_SIDE][LOAD_BALANCE_CONSTRAINT].maximum,
        )

    def test_missing_scenario(self):
        with self.assertRaises(OSError):
            self.report("no_such_scenario")
