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
Run the GridPath test suite in three concurrent lanes, after building the
examples testing database once as a template (which the test classes then
copy instead of each rebuilding it; see set_up_test_database in
tests/test_examples.py):

- Lane 1 (pytest-xdist): everything that is safe to run concurrently.
  Each worker gets its own copy of the unittest_examples database (see
  the PYTEST_XDIST_WORKER handling in tests/test_examples.py).
- Lane 2 (serial): tests/test_open_data_toolkit, tests/test_ra_toolkit,
  tests/test_run_data_toolkit.py, and tests/test_run_ra_toolkit.py, which
  regenerate committed fixture CSVs
  under db/csvs_test_examples/, some of which several of these file sets
  write — so they must not overlap each other. Nothing else reads those
  CSVs while tests run (the testing database is built from them
  beforehand).
- Lane 3 (serial): tests/test_viz.py, which solves several example
  scenarios in one setUpClass. It is self-contained (template-database
  copy plus a temporary copy of the scenario directories) but gets its
  own serial lane because worksteal scheduling in lane 1 would re-run
  that expensive setUpClass on every worker that picks up one of its
  tests.

The three lanes touch disjoint sets of files, so they run concurrently —
except under --coverage, where they run sequentially because they would
otherwise race on the .coverage data file.

Once the lanes have passed (and so regenerated every example under
examples/), tests/scan_unbounded_constraint_rows.py builds each
single-subproblem example model and fails the run if any constraint row has
an infinite bound or a constant body — rows a rule should have skipped (see
that module). --skip_row_scan omits this step. tests/scan_units_scaling.py
then rebuilds each example model from inputs rescaled per the units registry
and fails the run if a scaled model is not an exact rescaling of the native
one (see that module). --skip_units_scaling_scan omits this step.

Usage:
    python scripts/run_tests_parallel.py [--coverage] [--skip_row_scan]
        [--skip_units_scaling_scan]

Requires the "parallel_tests" extra (pip install -e .[parallel_tests]);
--coverage additionally requires the "coverage" extra and leaves a
combined .coverage file at the repo root covering the lanes and the
template-database build (pytest-cov measures the xdist worker processes,
which a plain "coverage run -m pytest" would miss).
"""

import argparse
import os
import sqlite3
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Tests that regenerate committed fixture CSVs under db/csvs_test_examples/
# (lane 2) and the self-contained but expensive-setup viz tests (lane 3);
# both excluded from the pytest-xdist lane (see module docstring)
TOOLKIT_TEST_PATHS = [
    "tests/test_open_data_toolkit",
    "tests/test_ra_toolkit",
    "tests/test_run_data_toolkit.py",
    "tests/test_run_ra_toolkit.py",
]
VIZ_TEST_PATH = "tests/test_viz.py"


# Where to pre-build the examples testing database that the test classes
# then copy instead of each rebuilding it from the CSVs; the path is passed
# to the test processes via this environment variable (see
# set_up_test_database in tests/test_examples.py)
DB_TEMPLATE_ENV_VAR = "GRIDPATH_TEST_EXAMPLES_DB_TEMPLATE"
DB_TEMPLATE_PATH = os.path.join(REPO_ROOT, "db", "unittest_examples_template.db")


def remove_template_files(sidecars_only=False):
    paths = [f"{DB_TEMPLATE_PATH}-shm", f"{DB_TEMPLATE_PATH}-wal"]
    if not sidecars_only:
        paths.append(DB_TEMPLATE_PATH)
    for path in paths:
        if os.path.exists(path):
            os.remove(path)


def run_sequentially(lanes, env):
    for name, cmd in lanes:
        print(f"=== {name} ===", flush=True)
        returncode = subprocess.run(cmd, cwd=REPO_ROOT, env=env).returncode
        if returncode != 0:
            sys.exit(returncode)


def run_concurrently(lanes, env):
    processes = [
        (
            name,
            subprocess.Popen(
                cmd,
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            ),
        )
        for name, cmd in lanes
    ]
    print(
        "Running concurrently: " + ", ".join(name for name, _ in processes),
        flush=True,
    )
    failed = False
    for name, process in processes:
        output = process.communicate()[0]
        print(f"=== {name} ===\n{output}", flush=True)
        if process.returncode != 0:
            failed = True
    if failed:
        sys.exit(1)


def main(args=None):
    if args is None:
        args = sys.argv[1:]
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--skip_row_scan",
        action="store_true",
        help="skip the post-lane scan of the example models for constraint rows "
        "with an infinite bound or a constant body",
    )
    parser.add_argument(
        "--skip_units_scaling_scan",
        action="store_true",
        help="skip the post-lane check of the units registry against the "
        "example models",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="measure test coverage via pytest-cov (combined .coverage "
        "file at the repo root)",
    )
    parser.add_argument(
        "--build_template_db",
        action="store_true",
        help="only build the testing-database template and exit (used by "
        "this script itself, so that the build can be run under coverage)",
    )
    parsed_args = parser.parse_args(args)

    if parsed_args.build_template_db:
        sys.path.insert(0, REPO_ROOT)
        from tests.test_examples import create_test_database

        create_test_database(DB_TEMPLATE_PATH)
        return

    xdist_cmd = [sys.executable, "-m", "pytest", "tests", "-n", "auto"]
    xdist_cmd += ["--dist", "worksteal", "-q"]
    # The --ignore paths must be absolute: some test modules os.chdir at
    # import time, which happens mid-collection, and pytest resolves
    # relative --ignore paths against the current working directory when
    # it visits each directory — so relative ignores stop matching after
    # the chdir
    for path in TOOLKIT_TEST_PATHS + [VIZ_TEST_PATH]:
        xdist_cmd.append("--ignore=" + os.path.join(REPO_ROOT, *path.split("/")))

    # The serial lanes disable the pytest cache plugin so that they don't
    # race the xdist lane on writing .pytest_cache
    toolkit_cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    toolkit_cmd += TOOLKIT_TEST_PATHS
    viz_cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    viz_cmd += [VIZ_TEST_PATH]

    if parsed_args.coverage:
        # All lanes append: the .coverage data file already holds the
        # template-database build's coverage by the time they run (any
        # stale data file is erased before the build). --cov-report=
        # suppresses the terminal report; the .coverage data file is what
        # downstream tools (coveralls) consume
        xdist_cmd += ["--cov", "--cov-append", "--cov-report="]
        toolkit_cmd += ["--cov", "--cov-append", "--cov-report="]
        viz_cmd += ["--cov", "--cov-append", "--cov-report="]

    lanes = [
        ("Lane 1: pytest-xdist", xdist_cmd),
        ("Lane 2: data toolkit (serial)", toolkit_cmd),
        ("Lane 3: viz (serial)", viz_cmd),
    ]

    # Build the examples testing database once; the test classes copy it
    # instead of each xdist worker rebuilding it from the CSVs. Under
    # --coverage, erase any stale data file and run the build under
    # coverage — the build used to happen inside the measured test
    # processes, and losing it understates the coverage of the
    # database-porting code
    build_cmd = [sys.executable]
    if parsed_args.coverage:
        run_sequentially(
            [
                (
                    "Clearing stale coverage data",
                    [sys.executable, "-m", "coverage", "erase"],
                )
            ],
            env=None,
        )
        # Omit this orchestration script itself from the measurement: only
        # its --build_template_db branch runs under coverage, so including
        # it would report the rest of the file as missed lines
        build_cmd += ["-m", "coverage", "run", "--append", "--omit=scripts/*"]
    build_cmd += [os.path.abspath(__file__), "--build_template_db"]
    run_sequentially(
        [("Building the testing-database template", build_cmd)],
        env=None,
    )
    # Copying only the .db file would silently lose any pages still sitting
    # in a write-ahead log, so checkpoint the WAL into the main file and
    # remove the sidecar files before anything copies the template
    conn = sqlite3.connect(DB_TEMPLATE_PATH)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    remove_template_files(sidecars_only=True)

    env = os.environ.copy()
    env[DB_TEMPLATE_ENV_VAR] = DB_TEMPLATE_PATH

    try:
        if parsed_args.coverage:
            # Sequential: concurrent lanes would race on the .coverage
            # data file
            run_sequentially(lanes, env=env)
        else:
            run_concurrently(lanes, env=env)
    finally:
        remove_template_files()

    if not parsed_args.skip_row_scan:
        # The lanes have just regenerated every example, so the scan sees
        # inputs written by the code under test
        run_sequentially(
            [
                (
                    "Scanning the example models for unbounded constraint rows",
                    [
                        sys.executable,
                        "-m",
                        "tests.scan_unbounded_constraint_rows",
                        "--quiet",
                        "--fail_on_unbounded",
                    ],
                )
            ],
            env=None,
        )
    if not parsed_args.skip_units_scaling_scan:
        # Likewise on the regenerated examples: every example problem built
        # from inputs rescaled per the units registry must be an exact
        # rescaling of the problem built from the native inputs
        run_sequentially(
            [
                (
                    "Checking the units registry against the example models",
                    [sys.executable, "-m", "tests.scan_units_scaling", "--quiet"],
                )
            ],
            env=None,
        )
    print("=== All tests passed ===")


if __name__ == "__main__":
    main()
