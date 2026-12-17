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

import contextlib
import csv
import io
import math
import os
import sqlite3
import tempfile
import unittest

from gridpath.auxiliary import units_scaling
from gridpath.auxiliary.units_scaling import INPUT, RESULT, UnitsScalingError
from tests import scan_units_scaling

REPO_DIRECTORY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

FACTORS = {"power": 1000.0, "cost": 1e6, "fuel": 1.0, "emissions": 10.0, "water": 1.0}

# kind, file, column, unit, verified
TEST_REGISTRY = [
    (INPUT, "projects.tab", "project", "1", "0"),
    (INPUT, "projects.tab", "capacity_mw", "power", "1"),
    (INPUT, "projects.tab", "variable_cost_per_mwh", "cost/power", "1"),
    (INPUT, "projects.tab", "emissions_rate", "emissions/power", "1"),
    (INPUT, "projects.tab", "min_stable_level_fraction", "1", "1"),
    (INPUT, "projects.tab", "unverified_cost_per_mwh", "cost/power", "0"),
    (INPUT, "policy_zones.tab", "policy_name", "1", "0"),
    (INPUT, "policy_zones.tab", "policy_zone", "1", "0"),
    (INPUT, "policy_zones.tab", "violation_penalty_per_unit", "cost/policy", "1"),
    (INPUT, "policy_requirements.tab", "policy_name", "1", "0"),
    (INPUT, "policy_requirements.tab", "policy_requirement", "policy", "1"),
    (INPUT, "project_policy_zones.tab", "project", "1", "0"),
    (INPUT, "project_policy_zones.tab", "policy_name", "1", "0"),
    (INPUT, "project_policy_zones.tab", "compliance_type", "1", "0"),
    (RESULT, "project_timepoint.csv", "project", "1", "0"),
    (RESULT, "project_timepoint.csv", "power_mw", "power", "1"),
    (RESULT, "project_timepoint.csv", "variable_om_cost", "cost", "1"),
    (RESULT, "project_timepoint.csv", "dual", "cost/power", "0"),
]


def write_table(file_path, rows, delimiter="\t"):
    with open(file_path, "w", newline="") as f:
        csv.writer(f, delimiter=delimiter, lineterminator="\n").writerows(rows)


def read_table(file_path, delimiter="\t"):
    with open(file_path, "r", newline="") as f:
        return list(csv.reader(f, delimiter=delimiter))


class UnitsScalingTestCase(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.scenario_directory = self.temporary_directory.name
        self.inputs_directory = os.path.join(self.scenario_directory, "inputs")
        self.results_directory = os.path.join(self.scenario_directory, "results")
        os.makedirs(self.inputs_directory)
        os.makedirs(self.results_directory)
        registry_file = os.path.join(self.scenario_directory, "registry.csv")
        write_table(
            registry_file,
            [["kind", "file", "column", "unit", "verified"]] + TEST_REGISTRY,
            delimiter=",",
        )
        self.registry = units_scaling.load_units_registry(registry_file)

    def write_projects(self, unverified_cost="0"):
        self.projects_rows = [
            [
                "project",
                "capacity_mw",
                "variable_cost_per_mwh",
                "emissions_rate",
                "min_stable_level_fraction",
                "unverified_cost_per_mwh",
            ],
            ["Gas", "500", "30.0", "0.4", "0.4", unverified_cost],
            ["Wind", "250.5", ".", "0", ".", "."],
            ["Battery", "inf", "0.0", "", "1", "0.0"],
        ]
        write_table(
            os.path.join(self.inputs_directory, "projects.tab"), self.projects_rows
        )

    def rescale_inputs(self, **kwargs):
        units_scaling.rescale_inputs_directory(
            self.inputs_directory, FACTORS, registry=self.registry, **kwargs
        )


class TestScaleFactors(UnitsScalingTestCase):
    def test_validate_scale_factors(self):
        self.assertEqual(
            units_scaling.validate_scale_factors({"power": 1000}),
            {"power": 1000.0, "cost": 1.0, "fuel": 1.0, "emissions": 1.0, "water": 1.0},
        )
        for bad in [{"length": 10}, {"power": 0}, {"cost": -1}, {"fuel": math.inf}]:
            with self.assertRaises(UnitsScalingError):
                units_scaling.validate_scale_factors(bad)

    def test_scaling_is_active(self):
        self.assertFalse(units_scaling.scaling_is_active(None))
        self.assertFalse(
            units_scaling.scaling_is_active(units_scaling.validate_scale_factors({}))
        )
        self.assertTrue(units_scaling.scaling_is_active(FACTORS))

    def test_units_scaling_file(self):
        """
        The file round-trips the factors, is not written for an unscaled
        scenario, and a file left over from a previous run is removed.
        """
        units_scaling.write_units_scaling_file(self.scenario_directory, FACTORS)
        self.assertEqual(
            units_scaling.read_units_scaling_file(self.scenario_directory), FACTORS
        )
        units_scaling.write_units_scaling_file(self.scenario_directory, None)
        self.assertFalse(
            os.path.exists(
                os.path.join(
                    self.scenario_directory, units_scaling.UNITS_SCALING_FILENAME
                )
            )
        )
        self.assertIsNone(
            units_scaling.read_units_scaling_file(self.scenario_directory)
        )

    def test_get_scale_factors_from_database(self):
        conn = sqlite3.connect(":memory:")
        with open(os.path.join(REPO_DIRECTORY, "db", "db_schema.sql")) as f:
            conn.executescript(f.read())
        conn.executemany(
            "INSERT INTO scenarios (scenario_id, scenario_name, "
            "units_scaling_options_id) VALUES (?, ?, ?)",
            [(1, "native", None), (2, "scaled", 7), (3, "all_ones", 8)],
        )
        conn.executemany(
            "INSERT INTO inputs_options_units_scaling (units_scaling_options_id, "
            "metric, scale_factor) VALUES (?, ?, ?)",
            [(7, "power", 1000), (7, "cost", 1e6), (8, "power", 1)],
        )
        self.assertIsNone(units_scaling.get_scale_factors_from_database(conn, 1))
        self.assertEqual(
            units_scaling.get_scale_factors_from_database(conn, 2),
            {"power": 1000.0, "cost": 1e6, "fuel": 1.0, "emissions": 1.0, "water": 1.0},
        )
        self.assertIsNone(units_scaling.get_scale_factors_from_database(conn, 3))
        # The schema only accepts known metrics and positive factors
        for bad_row in [(9, "length", 10), (9, "power", 0), (9, "power", -1)]:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO inputs_options_units_scaling "
                    "(units_scaling_options_id, metric, scale_factor) "
                    "VALUES (?, ?, ?)",
                    bad_row,
                )
        conn.close()

    def test_get_scale_factors_from_database_without_units_scaling(self):
        """
        A database created before units scaling was added has no units
        scaling column in the scenarios table: its scenarios are not scaled.
        """
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE scenarios (scenario_id INTEGER PRIMARY KEY, "
            "scenario_name VARCHAR(64))"
        )
        conn.execute("INSERT INTO scenarios VALUES (1, 'native')")
        self.assertIsNone(units_scaling.get_scale_factors_from_database(conn, 1))
        conn.close()

    def test_objective_to_native(self):
        self.assertEqual(units_scaling.objective_to_native(2.5, FACTORS), 2.5e6)
        self.assertEqual(units_scaling.objective_to_native(2.5, None), 2.5)


class TestUnits(UnitsScalingTestCase):
    def test_parse_unit(self):
        self.assertEqual(units_scaling.parse_unit("1"), {})
        self.assertEqual(units_scaling.parse_unit("power"), {"power": 1})
        self.assertEqual(
            units_scaling.parse_unit("cost/power"), {"cost": 1, "power": -1}
        )
        self.assertEqual(units_scaling.parse_unit("1/water"), {"water": -1})
        self.assertEqual(units_scaling.parse_unit("power/power"), {})
        with self.assertRaises(UnitsScalingError):
            units_scaling.parse_unit("cost/")

    def test_native_to_scaled_multiplier(self):
        """
        2000 MW are 2 GW; $30/MWh are 0.03 million dollars per GWh.
        """
        self.assertAlmostEqual(
            units_scaling.native_to_scaled_multiplier({"power": 1}, FACTORS), 1e-3
        )
        self.assertAlmostEqual(
            units_scaling.native_to_scaled_multiplier(
                {"cost": 1, "power": -1}, FACTORS
            ),
            1e-3,
        )
        with self.assertRaises(UnitsScalingError):
            units_scaling.native_to_scaled_multiplier({"policy": 1}, FACTORS)

    def test_rescale_cell(self):
        for cell in ["", ".", "None", "0", "0.0", "inf", "-inf", "nan"]:
            self.assertEqual(units_scaling.rescale_cell(cell, 1e-3, "f", "c"), cell)
        self.assertEqual(units_scaling.rescale_cell("abc", 1, "f", "c"), "abc")
        self.assertEqual(float(units_scaling.rescale_cell("500", 1e-3, "f", "c")), 0.5)
        with self.assertRaises(UnitsScalingError):
            units_scaling.rescale_cell("abc", 1e-3, "f", "c")


class TestRegistry(unittest.TestCase):
    def test_registry_is_packaged(self):
        """
        The registry is a data file, which only ships with the package if
        MANIFEST.in lists it; without it, units scaling fails in an
        installed (not editable) GridPath.
        """
        registry_path = os.path.relpath(
            units_scaling.UNITS_REGISTRY_FILE,
            os.path.dirname(os.path.dirname(os.path.dirname(units_scaling.__file__))),
        ).replace(os.sep, "/")
        self.assertEqual(registry_path, "gridpath/auxiliary/units_registry.csv")
        with open(os.path.join(REPO_DIRECTORY, "MANIFEST.in")) as f:
            self.assertIn(f"include {registry_path}", f.read().splitlines())

    def test_registry_is_well_formed(self):
        """
        Every unit in the registry is a product of powers of the scaling
        metrics (or of the policy token, in a file that has a policy_name
        column to resolve it with), and the columns with units, and only
        those, are flagged as verified or not.
        """
        registry = units_scaling.load_units_registry()
        self.assertTrue(registry)
        with open(units_scaling.UNITS_REGISTRY_FILE, "r", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0]), ["kind", "file", "column", "unit", "verified"])
        for row in rows:
            self.assertIn(row["kind"], (INPUT, RESULT), msg=row)
            self.assertTrue(
                row["file"].endswith(".tab" if row["kind"] == INPUT else ".csv"),
                msg=row,
            )
            exponents = units_scaling.parse_unit(row["unit"])
            # Only columns with units are verified or not
            self.assertIn(row["verified"], ("0", "1") if exponents else ("",), msg=row)
            for token in exponents:
                self.assertIn(
                    token, units_scaling.SCALING_METRICS + ("policy",), msg=row
                )
            if "policy" in exponents:
                self.assertIn(
                    "policy_name", registry[row["kind"], row["file"]], msg=row
                )

    def test_duplicate_column(self):
        with tempfile.TemporaryDirectory() as directory:
            registry_file = os.path.join(directory, "registry.csv")
            write_table(
                registry_file,
                [
                    ["kind", "file", "column", "unit", "verified"],
                    [INPUT, "a.tab", "x", "power", "1"],
                    [INPUT, "a.tab", "x", "cost", "1"],
                ],
                delimiter=",",
            )
            with self.assertRaises(UnitsScalingError):
                units_scaling.load_units_registry(registry_file)


class TestRescaleInputs(UnitsScalingTestCase):
    def test_rescale_inputs_directory(self):
        self.write_projects()
        self.rescale_inputs(keep_native_inputs=True)

        header, gas, wind, battery = read_table(
            os.path.join(self.inputs_directory, "projects.tab")
        )
        self.assertEqual(header, self.projects_rows[0])
        # 500 MW are 0.5 GW; $30/MWh are 0.03 million dollars per GWh; 0.4
        # t/MWh are 40 x 10 t per GWh; the fraction is not rescaled
        self.assertEqual(gas[0], "Gas")
        self.assertAlmostEqual(float(gas[1]), 0.5, places=12)
        self.assertAlmostEqual(float(gas[2]), 0.03, places=12)
        self.assertAlmostEqual(float(gas[3]), 40, places=12)
        self.assertEqual(gas[4:], ["0.4", "0"])
        # Missing values, zeros and infinity are left as they are
        self.assertAlmostEqual(float(wind[1]), 0.2505, places=12)
        self.assertEqual(wind[2:], [".", "0", ".", "."])
        self.assertEqual(battery, self.projects_rows[3])

        # The scale factors are written next to the inputs directory
        self.assertEqual(
            units_scaling.read_units_scaling_file(self.scenario_directory), FACTORS
        )

        # The native files are kept next to the inputs directory
        native_directory = os.path.join(
            self.scenario_directory, units_scaling.NATIVE_INPUTS_DIRECTORY
        )
        self.assertEqual(
            read_table(os.path.join(native_directory, "projects.tab")),
            self.projects_rows,
        )

        # Without keep_native_inputs, a native copy from a previous run is
        # removed (it would no longer match the inputs)
        self.write_projects()
        self.rescale_inputs()
        self.assertFalse(os.path.exists(native_directory))

    def test_no_scaling(self):
        self.write_projects()
        # As if left over from a previous, scaled run
        units_scaling.write_units_scaling_file(self.scenario_directory, FACTORS)
        units_scaling.rescale_inputs_directory(
            self.inputs_directory, None, registry=self.registry
        )
        self.assertIsNone(
            units_scaling.read_units_scaling_file(self.scenario_directory)
        )
        self.assertEqual(
            read_table(os.path.join(self.inputs_directory, "projects.tab")),
            self.projects_rows,
        )

    def assert_refused_and_unchanged(self, message_part):
        # As if left over from a previous, scaled run
        units_scaling.write_units_scaling_file(self.scenario_directory, FACTORS)
        with self.assertRaises(UnitsScalingError) as error:
            self.rescale_inputs()
        self.assertIn(message_part, str(error.exception))
        self.assertEqual(
            read_table(os.path.join(self.inputs_directory, "projects.tab")),
            self.projects_rows,
        )
        self.assertEqual(
            [
                f
                for f in os.listdir(self.inputs_directory)
                if f.endswith(units_scaling.TEMPORARY_FILE_SUFFIX)
            ],
            [],
        )
        # Nothing says that the (native) inputs are in scaled units
        self.assertIsNone(
            units_scaling.read_units_scaling_file(self.scenario_directory)
        )

    def test_unregistered_file_is_refused(self):
        self.write_projects()
        write_table(
            os.path.join(self.inputs_directory, "new_feature.tab"),
            [["project", "limit_mw"], ["Gas", "10"]],
        )
        self.assert_refused_and_unchanged("new_feature.tab")

    def test_unregistered_column_is_refused(self):
        self.write_projects()
        write_table(
            os.path.join(self.inputs_directory, "policy_zones.tab"),
            [["policy_name", "policy_zone", "new_limit"], ["RPS", "Zone1", "10"]],
        )
        self.assert_refused_and_unchanged("new_limit")

    def test_unverified_column_with_values_is_refused(self):
        """
        A column with units that no example exercises can be in the inputs,
        but only without values to rescale.
        """
        self.write_projects(unverified_cost="12.5")
        self.assert_refused_and_unchanged("unverified_cost_per_mwh")
        # The registry scan itself turns the check off
        self.rescale_inputs(check_verified=False)
        self.assertAlmostEqual(
            float(
                read_table(os.path.join(self.inputs_directory, "projects.tab"))[1][5]
            ),
            0.0125,
            places=12,
        )

    def test_non_numeric_value_is_refused(self):
        """
        Files are rescaled all or none: an error in a later file leaves the
        earlier ones as they were.
        """
        self.write_projects()
        write_table(
            os.path.join(self.inputs_directory, "zzz_policy_requirements.tab"), []
        )
        os.remove(os.path.join(self.inputs_directory, "zzz_policy_requirements.tab"))
        write_table(
            os.path.join(self.inputs_directory, "policy_zones.tab"),
            [
                ["policy_name", "policy_zone", "violation_penalty_per_unit"],
                ["RPS", "Zone1", "lots"],
            ],
        )
        self.assert_refused_and_unchanged("lots")

    def test_unexpected_file_is_refused(self):
        self.write_projects()
        with open(os.path.join(self.inputs_directory, "notes.txt"), "w") as f:
            f.write("not an input file")
        self.assert_refused_and_unchanged("notes.txt")


class TestPolicyUnits(UnitsScalingTestCase):
    def write_policy_files(self, compliance_types):
        write_table(
            os.path.join(self.inputs_directory, "policy_zones.tab"),
            [
                ["policy_name", "policy_zone", "violation_penalty_per_unit"],
                ["RPS", "Zone1", "100"],
                ["CarbonCap", "Zone1", "100"],
            ],
        )
        write_table(
            os.path.join(self.inputs_directory, "policy_requirements.tab"),
            [
                ["policy_name", "policy_requirement"],
                ["RPS", "5000"],
                ["CarbonCap", "5000"],
            ],
        )
        write_table(
            os.path.join(self.inputs_directory, "project_policy_zones.tab"),
            [["project", "policy_name", "compliance_type"]]
            + [["Gas", policy, c] for policy, c in compliance_types],
        )

    def test_policy_unit_follows_contributions(self):
        """
        A policy that projects contribute emissions to is in emissions
        units; one with only output-based contributions is in power units.
        """
        self.write_policy_files([("RPS", "f_output"), ("CarbonCap", "emissions")])
        self.assertEqual(
            units_scaling.get_policy_metrics(self.inputs_directory),
            {"RPS": "power", "CarbonCap": "emissions"},
        )
        self.rescale_inputs()
        requirements = read_table(
            os.path.join(self.inputs_directory, "policy_requirements.tab")
        )
        self.assertAlmostEqual(float(requirements[1][1]), 5, places=12)
        self.assertAlmostEqual(float(requirements[2][1]), 500, places=12)
        penalties = read_table(os.path.join(self.inputs_directory, "policy_zones.tab"))
        # $100/MWh are 0.1 million dollars per GWh; $100/t are 0.001 million
        # dollars per 10 t
        self.assertAlmostEqual(float(penalties[1][2]), 0.1, places=12)
        self.assertAlmostEqual(float(penalties[2][2]), 0.001, places=12)

    def test_inconsistent_policy_is_refused(self):
        self.write_policy_files([("RPS", "emissions"), ("RPS", "stor_losses")])
        with self.assertRaises(UnitsScalingError) as error:
            self.rescale_inputs()
        self.assertIn("RPS", str(error.exception))


class TestConvertResults(UnitsScalingTestCase):
    def write_results(self, file_name="project_timepoint.csv", dual="0.02"):
        # Results of a solve in GW and millions of dollars
        write_table(
            os.path.join(self.results_directory, file_name),
            [
                ["project", "power_mw", "variable_om_cost", "dual"],
                ["Gas", "0.5", "0.000015", dual],
                ["Wind", "0.0", "", ""],
            ],
            delimiter=",",
        )

    def convert(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            unverified = units_scaling.convert_results_directory(
                self.results_directory,
                self.inputs_directory,
                FACTORS,
                registry=self.registry,
            )
        return unverified, output.getvalue()

    def test_convert_results_directory(self):
        self.write_results(dual="")
        unverified, output = self.convert()
        _, gas, wind = read_table(
            os.path.join(self.results_directory, "project_timepoint.csv"), ","
        )
        self.assertAlmostEqual(float(gas[1]), 500, places=9)
        self.assertAlmostEqual(float(gas[2]), 15, places=9)
        self.assertEqual(wind, ["Wind", "0.0", "", ""])
        self.assertEqual(unverified, [])
        self.assertEqual(output, "")

    def test_unverified_results_column_is_flagged(self):
        """
        Results columns whose unit no example has verified are converted,
        with a warning.
        """
        self.write_results()
        unverified, output = self.convert()
        gas = read_table(
            os.path.join(self.results_directory, "project_timepoint.csv"), ","
        )[1]
        # 0.02 million dollars per GW are $20/MW
        self.assertAlmostEqual(float(gas[3]), 20, places=9)
        self.assertEqual(unverified, [("project_timepoint.csv", "dual")])
        self.assertIn("WARNING", output)
        self.assertIn("dual", output)

    def test_stale_results_are_not_converted(self):
        """
        Results files left over from a previous run (which are in native
        units already) are marked before the export and left alone.
        """
        self.write_results()
        units_scaling.mark_stale_results(self.results_directory)
        stale = read_table(
            os.path.join(self.results_directory, "project_timepoint.csv"), ","
        )
        self.convert()
        self.assertEqual(
            read_table(
                os.path.join(self.results_directory, "project_timepoint.csv"), ","
            ),
            stale,
        )
        # A file written after the marking is converted
        self.write_results()
        self.convert()
        self.assertAlmostEqual(
            float(
                read_table(
                    os.path.join(self.results_directory, "project_timepoint.csv"), ","
                )[1][1]
            ),
            500,
            places=9,
        )

    def test_unregistered_results_file_is_refused(self):
        self.write_results()
        self.write_results(file_name="new_results.csv")
        with self.assertRaises(UnitsScalingError) as error:
            self.convert()
        self.assertIn("left in the scaled units", str(error.exception))
        self.assertEqual(
            read_table(
                os.path.join(self.results_directory, "project_timepoint.csv"), ","
            )[1][1],
            "0.5",
        )


class TestCompareProblems(unittest.TestCase):
    """
    The check behind the registry scan: the scaled problem must be a row and
    column scaling of the native problem.
    """

    FACTORS = scan_units_scaling.FACTOR_SETS[0]

    @staticmethod
    def problem(cost, demand, capacity, discrete=False):
        """
        min cost * x  s.t.  x >= demand, 0 <= x <= capacity
        """
        return {
            "rows": {
                scan_units_scaling.OBJECTIVE_ROW: (0, 0, {"x": cost}, {}),
                "Meet_Demand": (demand, None, {"x": 1.0}, {}),
            },
            "variables": {"x": (0, capacity, discrete)},
            "nonlinear_rows": [],
        }

    def scaled_problem(self, **changes):
        power, cost = self.FACTORS["power"], self.FACTORS["cost"]
        values = {
            "cost": 30.0 * power / cost,
            "demand": 100.0 / power,
            "capacity": 500.0 / power,
        }
        values.update(changes)
        return self.problem(**values)

    def compare(self, scaled, native=None):
        return scan_units_scaling.compare_problems(
            self.problem(30.0, 100.0, 500.0) if native is None else native,
            scaled,
            self.FACTORS,
        )

    def test_consistent_scaling_passes(self):
        self.assertEqual(self.compare(self.scaled_problem()), [])

    def test_unscaled_cost_is_caught(self):
        self.assertTrue(self.compare(self.scaled_problem(cost=30.0)))

    def test_unscaled_right_hand_side_is_caught(self):
        self.assertTrue(self.compare(self.scaled_problem(demand=100.0)))

    def test_unscaled_bound_is_caught(self):
        self.assertTrue(self.compare(self.scaled_problem(capacity=500.0)))

    def test_rescaled_integer_variable_is_caught(self):
        native = self.problem(30.0, 100.0, 500.0, discrete=True)
        scaled = self.scaled_problem()
        scaled["variables"]["x"] = scaled["variables"]["x"][:2] + (True,)
        failures = self.compare(scaled, native=native)
        self.assertTrue(any("integer" in f for f in failures), msg=failures)


if __name__ == "__main__":
    unittest.main()
