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

"""
Report the numerical ranges of a scenario's optimization problems, to help
decide whether the scenario would benefit from scaling (and of what).

Solvers work best when the nonzero numbers of a problem are within a few
orders of magnitude of each other and of 1. This script builds each of the
problems of a scenario from its input .tab files (nothing is solved) and
reports, for each problem, the smallest and largest magnitude of

* the constraint matrix coefficients,
* the objective function coefficients,
* the constraint right-hand sides, and
* the variable bounds,

along with the constraints (for the matrix and the right-hand sides) and the
variables (for the objective function and the bounds) that the extreme values
come from. Wide ranges of the objective function coefficients and of the
right-hand sides are what the scale factors of the solver (e.g., the
*user_objective_scale* and *user_bound_scale* options of HiGHS) and GridPath's
units scaling (see :code:`gridpath.auxiliary.units_scaling`) can narrow; a
wide range of matrix coefficients within a constraint usually comes from the
inputs themselves (e.g., a very small heat rate or loss factor).

Usage::

    gridpath_numerics_report --scenario SCENARIO_NAME
        --scenario_location /PATH/TO/SCENARIOS [--n_extremes 5]
        [--output numerics.csv]

For a scenario that is solved in scaled units, the report is for the scaled
problem.
"""

import argparse
import csv
import logging
import math
import os
import sys
import warnings
from argparse import ArgumentParser

from gridpath.common_functions import (
    determine_scenario_directory,
    get_required_e2e_arguments_parser,
    get_scenario_name_parser,
)

MATRIX = "matrix coefficients"
OBJECTIVE = "objective function coefficients"
RIGHT_HAND_SIDE = "right-hand sides"
BOUNDS = "variable bounds"
QUANTITIES = (MATRIX, OBJECTIVE, RIGHT_HAND_SIDE, BOUNDS)


def parse_arguments(args):
    """
    :param args: the script arguments specified by the user
    :return: the parsed known argument values (<class 'argparse.Namespace'>
        Python object)
    """
    parser = ArgumentParser(
        add_help=True,
        description=__doc__.split("Usage::")[0],
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[get_scenario_name_parser(), get_required_e2e_arguments_parser()],
    )
    parser.add_argument(
        "--n_extremes",
        type=int,
        default=5,
        help="How many of the constraints/variables with the smallest and "
        "largest values to list for each quantity (default 5).",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write the ranges by constraint/variable to this CSV file "
        "(default: print the summary only).",
    )

    return parser.parse_known_args(args=args)[0]


class Range(object):
    """
    The smallest and largest magnitude of the nonzero, finite values added.
    """

    def __init__(self):
        self.count = 0
        self.minimum = math.inf
        self.maximum = 0.0

    def add(self, value):
        if value is None:
            return
        magnitude = abs(value)
        if magnitude == 0 or not math.isfinite(magnitude):
            return
        self.count += 1
        self.minimum = min(self.minimum, magnitude)
        self.maximum = max(self.maximum, magnitude)

    def merge(self, other):
        self.count += other.count
        self.minimum = min(self.minimum, other.minimum)
        self.maximum = max(self.maximum, other.maximum)

    @property
    def orders_of_magnitude(self):
        if self.count == 0:
            return 0.0
        return math.log10(self.maximum / self.minimum)

    def __str__(self):
        if self.count == 0:
            return "no nonzero values"
        return "[{:.3g}, {:.3g}] ({:.1f} orders of magnitude)".format(
            self.minimum, self.maximum, self.orders_of_magnitude
        )


def get_problem_numerics(instance):
    """
    :param instance: the Pyomo problem instance
    :return: dictionary {quantity: {component name: Range}}; the components
        are the constraints for the matrix coefficients and the right-hand
        sides, and the variables for the objective function coefficients and
        the bounds

    Rows that are not linear are left out.
    """
    from pyomo.environ import Constraint, Objective, value
    from pyomo.repn import generate_standard_repn

    numerics = {quantity: {} for quantity in QUANTITIES}
    variables_seen = set()

    def component_range(quantity, component_name):
        return numerics[quantity].setdefault(component_name, Range())

    def add_variables(variables):
        for variable in variables:
            if id(variable) in variables_seen:
                continue
            variables_seen.add(id(variable))
            bounds_range = component_range(BOUNDS, variable.parent_component().name)
            bounds_range.add(variable.lb)
            bounds_range.add(variable.ub)

    for constraint in instance.component_data_objects(Constraint, active=True):
        repn = generate_standard_repn(
            constraint.body, compute_values=True, quadratic=False
        )
        if repn.nonlinear_expr is not None:
            continue
        constraint_name = constraint.parent_component().name
        matrix_range = component_range(MATRIX, constraint_name)
        for coefficient in repn.linear_coefs:
            matrix_range.add(coefficient)
        add_variables(repn.linear_vars)
        right_hand_side_range = component_range(RIGHT_HAND_SIDE, constraint_name)
        for bound in (constraint.lower, constraint.upper):
            if bound is not None:
                right_hand_side_range.add(value(bound) - repn.constant)

    for objective in instance.component_data_objects(Objective, active=True):
        repn = generate_standard_repn(
            objective.expr, compute_values=True, quadratic=False
        )
        if repn.nonlinear_expr is not None:
            continue
        for coefficient, variable in zip(repn.linear_coefs, repn.linear_vars):
            component_range(OBJECTIVE, variable.parent_component().name).add(
                coefficient
            )
        add_variables(repn.linear_vars)

    return numerics


def total_range(component_ranges):
    """
    :param component_ranges: dictionary {component name: Range}
    :return: the Range over all components
    """
    total = Range()
    for component_range in component_ranges.values():
        total.merge(component_range)

    return total


def print_problem_numerics(problem_name, numerics, n_extremes):
    """
    :param problem_name: string describing the problem (subproblem, stage)
    :param numerics: dictionary {quantity: {component name: Range}}
    :param n_extremes: how many components to list at each end
    """
    print("Problem: {}".format(problem_name))
    for quantity in QUANTITIES:
        component_ranges = {
            name: component_range
            for name, component_range in numerics[quantity].items()
            if component_range.count > 0
        }
        print("  {}: {}".format(quantity, total_range(component_ranges)))
        if not component_ranges or n_extremes <= 0:
            continue
        smallest = sorted(component_ranges.items(), key=lambda item: item[1].minimum)
        largest = sorted(component_ranges.items(), key=lambda item: -item[1].maximum)
        print(
            "    smallest: "
            + ", ".join(
                "{} ({:.3g})".format(name, component_range.minimum)
                for name, component_range in smallest[:n_extremes]
            )
        )
        print(
            "    largest: "
            + ", ".join(
                "{} ({:.3g})".format(name, component_range.maximum)
                for name, component_range in largest[:n_extremes]
            )
        )


def main(args=None):
    """
    Build the scenario's problems and report their numerical ranges.

    :return: dictionary {problem name: {quantity: {component name: Range}}}
    """
    if args is None:
        args = sys.argv[1:]
    parsed_arguments = parse_arguments(args)

    # Import here, so that --help does not need to load the model
    from gridpath import run_scenario
    from gridpath.auxiliary.scenario_chars import (
        ScenarioDirectoryStructure,
        get_scenario_structure_from_disk,
        iterate_directory_structure,
    )
    from gridpath.auxiliary.units_scaling import read_units_scaling_file

    scenario_directory = determine_scenario_directory(
        scenario_location=parsed_arguments.scenario_location,
        scenario_name=parsed_arguments.scenario,
    )
    if not os.path.isdir(scenario_directory):
        raise OSError(
            "Scenario directory {} does not exist.".format(scenario_directory)
        )

    scenario_structure = get_scenario_structure_from_disk(scenario_directory)
    directory_structure = ScenarioDirectoryStructure(
        scenario_structure
    ).SCENARIO_DIRECTORY_STRUCTURE
    build_arguments = argparse.Namespace(
        quiet=True, skip_duals=True, report_timing=False
    )

    print("Scenario: {}".format(parsed_arguments.scenario))

    all_numerics = {}
    # Pyomo warns about, e.g., param defaults at the logging level when the
    # problem is built; keep the report readable
    logging.disable(logging.WARNING)
    try:
        for cell in iterate_directory_structure(directory_structure):
            problem_directories = (
                cell.weather_iteration_str,
                cell.hydro_iteration_str,
                cell.availability_iteration_str,
                cell.subproblem_str,
                cell.stage_str,
            )
            problem_name = "/".join(d for d in problem_directories if d) or "(single)"
            units_scale_factors = read_units_scaling_file(
                os.path.join(scenario_directory, *problem_directories)
            )
            if units_scale_factors is not None:
                problem_name += " (in scaled units: {})".format(
                    ", ".join(
                        "{} x {:g}".format(metric, factor)
                        for metric, factor in units_scale_factors.items()
                        if factor != 1
                    )
                )
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    _, instance = run_scenario.create_problem(
                        scenario_directory,
                        *problem_directories,
                        scenario_structure.STAGE_FLAG,
                        build_arguments,
                    )
            except Exception as e:
                # E.g., a stage that needs the pass-through inputs written
                # when the previous stage is solved
                print(
                    "Problem: {}\n  could not be built from the inputs on disk "
                    "({}: {})".format(
                        problem_name, type(e).__name__, " ".join(str(e).split())[:200]
                    )
                )
                continue
            all_numerics[problem_name] = get_problem_numerics(instance)
            print_problem_numerics(
                problem_name, all_numerics[problem_name], parsed_arguments.n_extremes
            )
    finally:
        logging.disable(logging.NOTSET)

    if parsed_arguments.output is not None:
        with open(parsed_arguments.output, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(
                ["problem", "quantity", "component", "n_values", "minimum", "maximum"]
            )
            for problem_name, numerics in all_numerics.items():
                for quantity in QUANTITIES:
                    for name, component_range in sorted(numerics[quantity].items()):
                        if component_range.count > 0:
                            writer.writerow(
                                [
                                    problem_name,
                                    quantity,
                                    name,
                                    component_range.count,
                                    component_range.minimum,
                                    component_range.maximum,
                                ]
                            )

    return all_numerics


def cli():
    """
    Entry point for the gridpath_numerics_report command.
    """
    main()


if __name__ == "__main__":
    cli()
