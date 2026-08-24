# Copyright 2016-2025 Blue Marble Analytics LLC.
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

import os.path
import sys
import warnings

from argparse import ArgumentParser

import numpy as np
import pandas as pd

from version import __version__


def get_version_parser():
    """
    Create a parser for the --version argument, which prints the GridPath
    version and exits. Include this in the parents of every GridPath
    command-line entry point's parser.
    """
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--version", action="version", version=f"GridPath {__version__}"
    )

    return parser


def determine_scenario_directory(scenario_location, scenario_name):
    """
    :param scenario_location: string, the base directory
    :param scenario_name: string, the scenario name
    :return: the scenario directory (string)

    Determine the scenario directory given a base directory and the scenario
    name. If no base directory is specified, use a directory named
    'scenarios' in the root directory (one level down from the current
    working directory).
    """
    if scenario_location is None:
        main_directory = os.path.join(os.getcwd(), "..", "scenarios")
    else:
        main_directory = scenario_location

    scenario_directory = os.path.join(main_directory, str(scenario_name))

    return scenario_directory


def create_directory_if_not_exists(directory):
    """
    :param directory: string; the directory path

    Check if a directory exists and create it if not.
    """
    if not os.path.exists(directory):
        os.makedirs(directory)


def get_required_e2e_arguments_parser():
    """
    :return: the common parser for all e2e arguments

    Create ArgumentParser object which has the common set of arguments all
    end-to-end scripts. This includes the information for accessing local
    scenario data and whether to print run output.

    We can then simply add 'parents=[get_required_e2e_arguments_parser()]'
    when we create a parser for a script to inherit these common arguments.

    Note that 'add_help' is set to 'False' to avoid multiple `-h/--help` options
    (one for parent and one for each child), which will throw an error.
    """

    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--scenario_location",
        default="../scenarios",
        help="The path to the directory in which to create "
        "the scenario directory. Defaults to "
        "'../scenarios' if not specified.",
    )
    parser.add_argument(
        "--quiet", default=False, action="store_true", help="Don't print run output."
    )

    parser.add_argument(
        "--verbose",
        default=False,
        action="store_true",
        help="Print extra output, e.g. current module info.",
    )

    return parser


def get_scenario_name_parser():
    """
    Create ArgumentParser object which has the common set of arguments for
    getting the scenario name

    We can then simply add 'parents=[get_scenario_names_parser()]' when we
    create a parser for a script to inherit these common arguments.

    Note that 'add_help' is set to 'False' to avoid multiple `-h/--help` options
    (one for parent and one for each child), which will throw an error.
    :return:
    """

    parser = ArgumentParser(add_help=False)
    required = parser.add_argument_group("required arguments")
    required.add_argument(
        "--scenario",
        required=True,
        type=str,
        help="Name of the scenario problem to solve.",
    )

    return parser


def get_db_parser():
    """
    Create ArgumentParser object which has the common set of arguments for
    accessing scenario data from the database.

    We can then simply add 'parents=[get_db_parser()]' when we create a
    parser for a script to inherit these common arguments.

    Note that 'add_help' is set to 'False' to avoid multiple `-h/--help` options
    (one for parent and one for each child), which will throw an error.
    :return:
    """

    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--database",
        default="../db/io.db",
        help="The database file path relative to the current "
        "working directory. Defaults to ../db/io.db ",
    )
    parser.add_argument(
        "--scenario_id",
        type=int,
        help="The scenario_id from the database. Not needed "
        "if scenario is specified.",
    )
    parser.add_argument(
        "--scenario",
        type=str,
        help="The scenario_name from the database. Not "
        "needed if scenario_id is specified.",
    )

    return parser


def get_temporal_structure_csv_overwrite_parser():
    """ """
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--temporal_structure_csv_overwrite",
        default=False,
        action="store_true",
        help="Overwrite the temporal structure from the database with the "
        "provided CSV file: only the iteration/subproblem/stage combinations "
        "listed in the CSV are processed. Every listed combination must "
        "exist in the scenario's structure. To process a single iteration "
        "draw, --single_draw is the alternative.",
    )
    parser.add_argument(
        "--temporal_structure_csv_path",
        help="Path to the CSV where the temporal structure is defined "
        "(columns: weather_iteration, hydro_iteration, "
        "availability_iteration, subproblem, stage; one row per "
        "subproblem/stage).",
    )

    return parser


def get_get_inputs_parser():
    """ """

    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--n_parallel_get_inputs",
        default=1,
        help="Get inputs for n subproblems in parallel.",
    )

    return parser


def get_run_scenario_parser():
    """
    Create ArgumentParser object which has the common set of arguments for
    solving a scenario (see run_scenario.py and run_end_to_end.py).

    We can then simply add 'parents=[get_solve_parser()]' when we create a
    parser for a script to inherit these common arguments.

    Note that 'add_help' is set to 'False' to avoid multiple `-h/--help` options
    (one for parent and one for each child), which will throw an error.
    :return:
    """

    parser = ArgumentParser(add_help=False)

    # Output options
    parser.add_argument(
        "--log",
        default=False,
        action="store_true",
        help="Log output to a file in the scenario's 'logs' "
        "directory as well as the terminal.",
    )
    # Problem files and solutions
    parser.add_argument(
        "--create_lp_problem_file_only",
        default=False,
        action="store_true",
        help="Create and save the problem file, but don't solve yet. This "
        "works with any solver, including the solvers that don't write "
        "problem files themselves; use --symbolic to name the problem "
        "file's variables and constraints after the Pyomo components they "
        "come from.",
    )
    parser.add_argument(
        "--load_cplex_solution",
        default=False,
        action="store_true",
        help="Skip solve and load results from a CPLEX solution file instead.",
    )
    parser.add_argument(
        "--load_gurobi_solution",
        default=False,
        action="store_true",
        help="Skip solve and load results from a Gurobi solution file instead.",
    )
    parser.add_argument(
        "--load_highs_solution",
        default=False,
        action="store_true",
        help="Skip solve and load results from a HiGHS solution file instead.",
    )
    # Duals
    parser.add_argument(
        "--skip_duals",
        default=False,
        action="store_true",
        help="Don't import or save constraint duals. Duals are imported "
        "for every constraint in the model, which adds significant memory "
        "and solution-load time; skip them if you don't need shadow prices "
        "(e.g. LMPs). Dual-based results files will not be written.",
    )
    # Solver options
    parser.add_argument(
        "--solver",
        help="Name of the solver to use. "
        "GridPath will use HiGHS if solver is "
        "not specified here and a "
        "'solver_options.csv' file does not "
        "exist in the scenario directory.",
    )
    parser.add_argument(
        "--solver_executable",
        help="The path to the solver executable to use. This "
        "is optional; if you don't specify it, "
        "Pyomo will look for the solver executable in "
        "your PATH. The solver specified with the "
        "--solver option must be the same as the solver "
        "for which you are providing an executable.",
    )
    parser.add_argument(
        "--mute_solver_output",
        default=False,
        action="store_true",
        help="Don't print solver output.",
    )
    parser.add_argument(
        "--write_solver_files_to_logs_dir",
        default=False,
        action="store_true",
        help="Write the solver files to the scenario's logs directory "
        "instead of a temporary directory. This only applies to solvers "
        "that exchange the problem and solution with GridPath through "
        "files; solvers on Pyomo's persistent interfaces, including the "
        "default HiGHS, pass the model to the solver in memory and don't "
        "create any solver files (use --create_lp_problem_file_only to get "
        "a problem file from those).",
    )
    parser.add_argument(
        "--keepfiles",
        default=False,
        action="store_true",
        help="Save the temporary solver files. This only applies to solvers "
        "on Pyomo's legacy interfaces (e.g. Cbc, CPLEX), which delete their "
        "files after the solve; solvers on Pyomo's new interfaces keep the "
        "files they write and only need --write_solver_files_to_logs_dir to "
        "say where.",
    )
    parser.add_argument(
        "--symbolic",
        default=False,
        action="store_true",
        help="Name the variables and constraints in the solver files and in "
        "the problem file written by --create_lp_problem_file_only after the "
        "Pyomo components they come from, instead of using generic labels "
        "(e.g. x1). Ignored by solvers that don't write solver files (e.g. "
        "HiGHS).",
    )
    parser.add_argument(
        "--report_timing",
        default=False,
        action="store_true",
    )
    # Flag for test runs (various changes in behavior)
    parser.add_argument(
        "--testing",
        default=False,
        action="store_true",
        help="Flag for test suite runs.",
    )

    # Parallel solve
    parser.add_argument(
        "--n_parallel_solve",
        default=1,
        help="Solve n subproblems in parallel.",
    )

    # Solve only incomplete subproblems
    parser.add_argument(
        "--incomplete_only",
        default=False,
        action="store_true",
        help="Solve only incomplete subproblems, i.e. do not re-solve if "
        "complete results are found. The subproblem counts as complete if "
        "its results-export-complete file is found, which the results "
        "export writes last -- an interrupted export therefore re-solves.",
    )

    # Results export rule name
    parser.add_argument(
        "--results_export_rule",
        help="The name of the rule to use to decide whether to export results.",
    )

    parser.add_argument(
        "--results_export_summary_rule",
        help="The name of the rule to use to decide whether to export "
        "summary results.",
    )

    parser.add_argument(
        "--skip_quick_summary",
        default=False,
        action="store_true",
        help="Skip quick summary text file",
    )

    return parser


def get_import_results_parser():
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--results_import_rule",
        help="The name of the rule to use to decide whether to import results.",
    )
    parser.add_argument(
        "--ignore_incomplete",
        default=False,
        action="store_true",
        help="Ignore problems with no results. Can be used to import results "
        "for subproblems before all other subproblems have been solved. "
        "Proceed with caution.",
    )

    return parser


def get_per_draw_parser():
    """
    Create ArgumentParser object with the per-draw E2E mode arguments (see
    run_end_to_end_per_draw).
    """
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--per_draw_lifecycle",
        default=False,
        action="store_true",
        help="Run the scenario one iteration draw at a time: write a draw's "
        "inputs, solve it, and import it (can be concurrent with other draws' "
        "solves) before moving on, instead of running each E2E step for the "
        "whole scenario. Combine with --cleanup_after_import or "
        "--archive_after_import to also reclaim each draw's directory as "
        "soon as its results are imported, bounding the scenario's on-disk "
        "footprint. Not compatible with linked subproblems or with "
        "skipping/isolating the get_inputs/run_scenario/import_results "
        "steps.",
    )
    parser.add_argument(
        "--max_draws_pending_import",
        type=int,
        default=2,
        help="In --per_draw_lifecycle mode, how many solved draw batches "
        "may await import before solving pauses (bounds the on-disk "
        "footprint when importing falls behind).",
    )
    parser.add_argument(
        "--n_draws_per_solve_batch",
        type=int,
        default=1,
        help="In --per_draw_lifecycle mode, solve this many draws per "
        "run_scenario call, so --n_parallel_solve can parallelize ACROSS "
        "the batch's draws as well as within them: --n_parallel_solve "
        "parallelizes over the batch's draws x subproblems. Draws with "
        "many subproblems don't need this (the default of 1 already "
        "parallelizes within the draw); for single-subproblem draws, set "
        "it to about --n_parallel_solve, since with the default there is "
        "nothing to parallelize over. Import/cleanup and the on-disk "
        "footprint bound then operate per batch: peak footprint is about "
        "(1 + --max_draws_pending_import) x this many draws.",
    )

    return parser


def get_single_draw_parser(context_help=""):
    """
    Create ArgumentParser object with the --single_draw argument, shared by
    gridpath_run_e2e (where it selects the draw for --per_draw_lifecycle)
    and gridpath_get_inputs (where it restricts input-writing to one draw).

    :param context_help: entry-point-specific guidance appended to the
        shared help text
    """
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--single_draw",
        nargs=3,
        type=int,
        default=None,
        metavar=("WEATHER_ITERATION", "HYDRO_ITERATION", "AVAILABILITY_ITERATION"),
        help="Restrict the run to a single iteration draw, given as the "
        "draw's weather, hydro, and availability iteration values -- with "
        "0 for iteration levels the scenario doesn't use, matching how "
        "unused levels are stored in inputs_temporal_iterations. E.g. "
        "'--single_draw 812 0 1' for a scenario with weather and "
        "availability iterations but no hydro iterations. " + context_help,
    )

    return parser


def get_scenario_directory_cleanup_parser():
    """
    Create ArgumentParser object with the post-import scenario-directory
    cleanup/archiving arguments (see scenario_directory_cleanup).
    """
    parser = ArgumentParser(add_help=False)
    parser.add_argument(
        "--cleanup_after_import",
        default=False,
        action="store_true",
        help="After the other E2E steps complete, delete the "
        "inputs/results directories of every iteration draw whose results "
        "were all successfully imported into the database (scenario-level "
        "files and logs are retained). Draws with skipped or failed "
        "subproblems are left intact.",
    )
    parser.add_argument(
        "--archive_after_import",
        nargs="?",
        const="tar",
        choices=["tar", "tar.gz"],
        default=None,
        help="Like --cleanup_after_import, but first write one tarball per "
        "cleaned iteration draw to the scenario's 'archive' directory "
        "(default format 'tar').",
    )
    parser.add_argument(
        "--cleanup_granularity",
        choices=["draw", "subproblem"],
        default="draw",
        help="With --cleanup_after_import/--archive_after_import: 'draw' "
        "(the default) retains a draw fully if any of its subproblems was "
        "not imported; 'subproblem' additionally cleans the imported "
        "subproblems within such partially imported draws, retaining only "
        "the not-imported subproblems -- useful when a single stuck "
        "subproblem would otherwise strand a large draw on disk. Fully "
        "imported draws are cleaned as whole draws either way.",
    )

    return parser


def ensure_empty_string(string):
    empty_string_ensured = "" if string == "empty_string" else string

    return empty_string_ensured


# Written as the very last step of saving a subproblem/stage's results, so
# its presence guarantees the results files on disk are complete; a crash or
# kill during results export leaves the termination/status files behind but
# not this file
RESULTS_EXPORT_COMPLETE_FILENAME = "results_export_complete.txt"

# Fixed contents: presence is the signal (the file's modification time
# provides the timestamp), and deterministic contents keep the committed
# example scenario directories byte-identical across test-suite runs
RESULTS_EXPORT_COMPLETE_FILE_CONTENTS = (
    "Written by GridPath after all of this subproblem/stage's results files "
    "were completely exported. Its presence tells --incomplete_only and the "
    "results import that the export was not interrupted. Do not create "
    "manually.\n"
)


def get_results_export_complete_file_path(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    return os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "results",
        RESULTS_EXPORT_COMPLETE_FILENAME,
    )


def write_results_export_complete_file(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    """
    Mark the subproblem/stage's results as completely written. Must be
    called only after ALL results files have been written. Written via a
    temporary name and an atomic rename, so a partially written marker
    can't exist.
    """
    complete_file_path = get_results_export_complete_file_path(
        scenario_directory=scenario_directory,
        weather_iteration=weather_iteration,
        hydro_iteration=hydro_iteration,
        availability_iteration=availability_iteration,
        subproblem=subproblem,
        stage=stage,
    )
    with open(complete_file_path + ".part", "w", newline="") as f:
        f.write(RESULTS_EXPORT_COMPLETE_FILE_CONTENTS)
    os.replace(complete_file_path + ".part", complete_file_path)


def results_export_complete(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    """
    Whether the subproblem/stage's results were completely written (its
    results-export-complete file is present).
    """
    return os.path.isfile(
        get_results_export_complete_file_path(
            scenario_directory=scenario_directory,
            weather_iteration=weather_iteration,
            hydro_iteration=hydro_iteration,
            availability_iteration=availability_iteration,
            subproblem=subproblem,
            stage=stage,
        )
    )


def create_logs_directory_if_not_exists(
    scenario_directory,
    weather_iteration,
    hydro_iteration,
    availability_iteration,
    subproblem,
    stage,
):
    """
    Create a logs directory if it doesn't exist already
    :param scenario_directory:
    :param subproblem:
    :param stage:
    :return:
    """
    logs_directory = os.path.join(
        scenario_directory,
        weather_iteration,
        hydro_iteration,
        availability_iteration,
        subproblem,
        stage,
        "logs",
    )
    if not os.path.exists(logs_directory):
        os.makedirs(logs_directory)
    return logs_directory


class Logging(object):
    """
    Log output to both standard output and a log file. This will be
    accomplished by assigning this class to sys.stdout.
    """

    def __init__(self, logs_dir, start_time, e2e, process_id):
        """
        Assign sys.stdout and a log file as output destinations

        :param logs_dir:
        """
        self.terminal = sys.stdout

        # If logging only run_scenario, print to a file starting with opt_
        # and the datetime
        # If logging run_e2e, print to a file starting with e2e_, with the
        # datetime, and the process ID
        if not e2e:
            self.log_file_path = os.path.join(
                logs_dir, "opt_{}.log".format(string_from_time(start_time))
            )
        else:
            self.log_file_path = os.path.join(
                logs_dir,
                "e2e_{}_pid_{}.log".format(
                    string_from_time(start_time), str(process_id)
                ),
            )

        self.log_file = open(self.log_file_path, "a", buffering=1)

    def __getattr__(self, attr):
        """
        Default to sys.stdout when calling attributes for this class

        :param attr:
        :return:
        """
        return getattr(self.terminal, attr)

    def write(self, message):
        """
        Output to both terminal and a log file. The print statement will
        call the write() method of any object you assign to sys.stdout
        (in this case the Logging object)

        :param message:
        :return:
        """
        self.terminal.write(message)
        self.log_file.write(message)

        # Find a print statement
        # import collections
        # import inspect

        # if message.strip():
        #     Record = collections.namedtuple(
        #         'Record',
        #         'frame filename line_number function_name lines index')
        #
        #     record = Record(*inspect.getouterframes(inspect.currentframe())[1])
        #     self.terminal.write(
        #         '{f} {n}: '.format(f=record.filename, n=record.line_number))
        # self.terminal.write(message)

    def flush(self):
        """
        Flush both the terminal and the log file

        :return:
        """
        self.terminal.flush()
        self.log_file.flush()

    def close(self):
        """
        Close the log file to release the file descriptor.
        Critical for preventing "too many open files" errors.
        """
        if hasattr(self, "log_file") and self.log_file and not self.log_file.closed:
            self.log_file.close()

    def __del__(self):
        """
        Ensure log file is closed when object is garbage collected
        """
        self.close()

    def __enter__(self):
        """
        Support context manager protocol
        """
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """
        Close log file when exiting context manager
        """
        self.close()
        return False


def string_from_time(datetime_string):
    """
    :param datetime_string: datetime string
    :return: formatted time string
    """
    return datetime_string.strftime("%Y-%m-%d_%H-%M-%S")


def append_to_timing_summary_file(timing_summary_file_path, line):
    """
    :param timing_summary_file_path: the timing summary file path; None if
        no summary file is being kept (i.e. when not logging)
    :param line: the line to append
    :return:

    Append a line to the timing summary file. The summary is written as we
    go, so that it is available (with the steps completed so far) even if
    the run fails or is interrupted.
    """
    if timing_summary_file_path is not None:
        with open(timing_summary_file_path, "a") as summary_file:
            summary_file.write(line + "\n")


def create_results_df(index_columns, results_columns, data):
    df = pd.DataFrame(
        columns=index_columns + results_columns,
        data=data,
    ).set_index(index_columns)

    return df


def update_results_df(target_df, results_df):
    """
    Add :code:`results_df`'s columns to :code:`target_df` (if not already
    present) and fill in its values; rows of :code:`target_df` not covered
    by :code:`results_df` are left as NaN.

    New columns are created with the source column's dtype. Avoids creating
    them as object columns (e.g. by first assigning None), as it would make
    numeric results columns store boxed Python floats (much higher memory
    requirements).
    """
    for c in results_df.columns:
        if c not in target_df.columns:
            target_df[c] = pd.Series(dtype=results_df[c].dtype)
    target_df.update(results_df)


def duals_wrapper(m, component, verbose=False):
    # AttributeError: no dual Suffix on the instance (--skip_duals);
    # KeyError: suffix present but no dual for this constraint
    if not hasattr(m, "dual"):
        return None
    try:
        return m.dual[component]
    except KeyError:
        if verbose:
            warnings.warn(f"""
                KeyError caught when saving duals for {component}. Duals were 
                not exported. This is expected if solving a MIP with CPLEX (and 
                possibly other solvers), not otherwise.
                """)
        return None


def none_dual_type_error_wrapper(component, coefficient):
    try:
        return component / coefficient
    except TypeError:
        return None


def load_tab_file_into_data_portal(
    data_portal,
    filename,
    index=None,
    param=None,
    select=None,
):
    """
    :param data_portal: the Pyomo DataPortal to populate
    :param filename: string, path to the tab-delimited input file
    :param index: the Pyomo Set component the file's index columns populate;
        None if the param is indexed by a set loaded elsewhere
    :param param: a Pyomo Param component or a tuple/list of them, in the
        order their columns appear in the file
    :param select: optional tuple/list of column names to use, in index-then-
        param order; defaults to every column in the file
    :return: None (the DataPortal is modified in place)

    Drop-in replacement for the "table"-format call

        data_portal.load(filename=..., index=..., param=...)

    that reads the file with pandas and assigns native Python dicts to the
    DataPortal, bypassing Pyomo's data-command interpreter
    (:code:`pyomo.dataportal.process_data`). That interpreter reconstructs an
    AMPL-style :code:`param ... :=` token stream from the table and re-parses
    it token by token, which dominates load time for the large
    timepoint-indexed files and cannot represent infinite values.

    The column convention matches Pyomo's: the trailing columns hold the
    params, in the order given, and every column before them is part of the
    index. As in Pyomo, an index row is added to the index Set even when a
    param value on that row is missing ("." or empty), so that the Param's
    default applies at that index.

    Two deliberate differences from Pyomo's reader, both cases it cannot
    handle at all:

    * an infinite value loads as a float, where Pyomo returns the *string*
      "inf" (which then fails the Param's domain validation) or raises
      OverflowError on "9e999";
    * an empty cell counts as missing, where Pyomo raises IndexError.

    Note also that this reads strictly tab-delimited files -- which is what
    GridPath writes -- while Pyomo's reader splits on runs of tabs *or*
    spaces.
    """
    param_components = (
        () if param is None else param if isinstance(param, (tuple, list)) else (param,)
    )
    param_names = [p.local_name for p in param_components]

    columns = list(select) if select is not None else None
    if columns is None:
        columns = pd.read_csv(filename, sep="\t", nrows=0).columns.tolist()

    n_index_columns = len(columns) - len(param_names)
    if n_index_columns < 1:
        raise ValueError(
            f"{filename} has {len(columns)} column(s) but {len(param_names)} "
            f"param(s) were requested; at least one index column is required."
        )
    index_columns = columns[:n_index_columns]
    param_columns = columns[n_index_columns:]

    # Index columns can be read with pandas' inferred (C-parsed) dtypes,
    # which already match Pyomo's token conversion: an all-integer column
    # such as timepoint loads as ints and a label column as strings. Param
    # columns are read as raw text because Pyomo's int-vs-float rule is
    # textual and the distinction is preserved in the model (see
    # _tab_column_values).
    df = pd.read_csv(
        filename,
        sep="\t",
        usecols=columns,
        dtype={c: str for c in param_columns},
    )
    df = df[columns]

    if n_index_columns == 1:
        keys = df[index_columns[0]].tolist()
    else:
        keys = list(zip(*(df[c].tolist() for c in index_columns)))

    if index is not None:
        data_portal[index.local_name] = {None: keys}

    for name, column in zip(param_names, param_columns):
        values = _tab_column_values(df[column])
        data_portal[name] = {k: v for k, v in zip(keys, values) if v is not None}


def _tab_column_values(column):
    """
    :param column: a pandas Series of the raw strings in one param column
    :return: a list of Python values, with missing entries as None (never as
        NaN, so that callers can drop them with an identity check)

    Convert a tab-file param column exactly the way Pyomo's reader does, so
    that switching a module to load_tab_file_into_data_portal cannot change
    what lands in the model:

    * a dot-free numeric token becomes an int and any other numeric token
      becomes a float -- Pyomo's rule is textual, and the distinction
      matters because Pyomo stores the value at the type given, so an int
      loaded as a float would change what gets exported to results;
    * any non-numeric token stays a string (some GridPath params take string
      values, e.g. load_level_default's "undefined");
    * the "." null sentinel and empty cells become None, which the caller
      drops so that the Param's default applies at that index.

    Note that values are *not* stripped of surrounding whitespace: Pyomo's
    reader tokenizes on runs of tabs or spaces, so a padded value would not
    load through it either.
    """
    missing = column.isna() | column.eq(".")
    values = column.mask(missing)

    # A column of labels (e.g. "undefined") needs no numeric conversion at
    # all; checking the first non-null value is enough to tell, because a
    # mixed column still goes down the numeric path below.
    non_null = values[values.notna()]
    if non_null.empty:
        return [None] * len(column)
    if (
        pd.to_numeric(non_null.iloc[:1], errors="coerce").isna().all()
        and pd.to_numeric(non_null, errors="coerce").isna().all()
    ):
        return [None if m else v for m, v in zip(missing.tolist(), values.tolist())]

    numeric = pd.to_numeric(values, errors="coerce")
    numeric_array = numeric.to_numpy(dtype=float, na_value=np.nan)

    # Pyomo returns an int only for a dot-free numeric token whose value
    # survives the round trip (it guards with `int(x) == x`), so infinities
    # and non-integral exponent tokens such as "1e-3" stay floats
    with np.errstate(invalid="ignore"):
        integral = np.isfinite(numeric_array) & (numeric_array % 1 == 0)
    as_int = (
        numeric.notna().to_numpy()
        & ~column.str.contains(".", regex=False).fillna(False).to_numpy()
        & integral
    )

    out = numeric.tolist()
    for i in np.flatnonzero(as_int):
        out[i] = int(out[i])
    # Non-numeric tokens keep their string value; missing entries become None
    unconverted = np.flatnonzero(numeric.isna().to_numpy())
    if len(unconverted):
        raw = values.tolist()
        missing_list = missing.tolist()
        for i in unconverted:
            out[i] = None if missing_list[i] else raw[i]
    return out
