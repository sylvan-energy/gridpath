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
Tests of what gridpath_run_e2e records about a run in the scenarios table
(process ID, start and end times, run status), whether the scenario is
given by name or by ID, and of how a stop request (SIGTERM/SIGINT) sets the
run status -- including when the signal handler's SystemExit is discarded
because the signal arrived inside an object finalizer. The E2E steps are
replaced with stand-ins, so no scenario is actually run.

Signals are sent with signal.raise_signal, which runs the handler on every
platform: on Windows, os.kill(os.getpid(), SIGTERM or SIGINT) does not send
a signal but terminates the process.
"""

import contextlib
import io
import os
import signal
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from db import create_database
from gridpath import run_end_to_end

TESTS_DIRECTORY = os.path.dirname(os.path.abspath(__file__))
REPO_DIRECTORY = os.path.join(TESTS_DIRECTORY, "..")
DB_SCHEMA = os.path.join(REPO_DIRECTORY, "db", "db_schema.sql")
DATA_DIRECTORY = os.path.join(REPO_DIRECTORY, "db", "data")

SCENARIO_ID = 1
SCENARIO_NAME = "bookkeeping_test"

STEP_FUNCTIONS = {
    "get_inputs": (run_end_to_end.get_scenario_inputs, "main"),
    "run_scenario": (run_end_to_end.run_scenario, "main"),
    "import_results": (run_end_to_end.import_scenario_results, "main"),
    "process_results": (run_end_to_end.process_results, "main"),
}


class SignalsSelfWhenFinalized:
    """
    Sends a signal to this process from its finalizer. The handler runs
    there, inside signal.raise_signal, so the SystemExit it raises is discarded by
    Python ("Exception ignored in ...") and the run carries on -- the way a
    stop can be lost when it arrives during garbage collection or in a
    callback called from C code.
    """

    def __init__(self, signal_number):
        self.signal_number = signal_number

    def __del__(self):
        signal.raise_signal(self.signal_number)


def send_signal_inside_finalizer(signal_number):
    """
    Send the signal from inside a finalizer and check that the handler's
    SystemExit was indeed discarded (captured here rather than reported).
    """
    discarded = []
    prior_hook = sys.unraisablehook
    sys.unraisablehook = discarded.append
    try:
        finalized = SignalsSelfWhenFinalized(signal_number)
        del finalized
    finally:
        sys.unraisablehook = prior_hook
    assert [d.exc_type for d in discarded] == [SystemExit], discarded


class TestRunBookkeeping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.class_tmp_dir = tempfile.TemporaryDirectory()
        cls.template_db = os.path.join(cls.class_tmp_dir.name, "template.db")
        with contextlib.redirect_stdout(io.StringIO()):
            create_database.main(
                [
                    "--database",
                    cls.template_db,
                    "--db_schema",
                    DB_SCHEMA,
                    "--data_directory",
                    DATA_DIRECTORY,
                ]
            )
        # Checkpoint so that the template's file holds every write (the
        # database is in WAL mode) before it is copied
        conn = sqlite3.connect(cls.template_db)
        conn.execute(
            "INSERT INTO scenarios (scenario_id, scenario_name) VALUES (?, ?);",
            (SCENARIO_ID, SCENARIO_NAME),
        )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.close()

    @classmethod
    def tearDownClass(cls):
        cls.class_tmp_dir.cleanup()

    def setUp(self):
        # main() installs its own handlers; restore the test process's
        self.prior_handlers = {
            s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)
        }
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        with open(self.template_db, "rb") as src, open(self.db_path, "wb") as dst:
            dst.write(src.read())
        self.scenario_location = os.path.join(self.tmp_dir.name, "scenarios")
        os.makedirs(self.scenario_location)

        self.step_mocks = {}
        for step, (module, name) in STEP_FUNCTIONS.items():
            patcher = mock.patch.object(module, name, return_value=None)
            self.step_mocks[step] = patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        for s, handler in self.prior_handlers.items():
            signal.signal(s, handler)
        self.tmp_dir.cleanup()

    def run_e2e(self, scenario_args, extra_args=()):
        args = (
            ["--database", self.db_path]
            + list(scenario_args)
            + ["--scenario_location", self.scenario_location, "--quiet"]
            + list(extra_args)
        )
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return run_end_to_end.main(args)

    def get_run_record(self):
        # A fresh connection, so only committed writes are seen
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(
                """SELECT run_status_id, run_process_id, run_start_time,
                run_end_time
                FROM scenarios WHERE scenario_id = ?;""",
                (SCENARIO_ID,),
            ).fetchone()
        finally:
            conn.close()

    def assert_run_recorded(self, run_status_id):
        status, process_id, start_time, end_time = self.get_run_record()
        self.assertEqual(status, run_status_id)
        self.assertEqual(process_id, os.getpid())
        self.assertIsNotNone(start_time)
        self.assertIsNotNone(end_time)

    # Process ID and times
    def test_run_by_name_records_process_id_and_times(self):
        self.run_e2e(["--scenario", SCENARIO_NAME])
        self.assert_run_recorded(run_status_id=2)

    def test_run_by_id_records_process_id_and_times(self):
        self.run_e2e(["--scenario_id", str(SCENARIO_ID)])
        self.assert_run_recorded(run_status_id=2)

    def test_run_by_id_logs_to_the_scenario_directory(self):
        self.run_e2e(["--scenario_id", str(SCENARIO_ID)], extra_args=["--log"])
        self.assertEqual(os.listdir(self.scenario_location), [SCENARIO_NAME])
        self.assertTrue(
            os.listdir(os.path.join(self.scenario_location, SCENARIO_NAME, "logs"))
        )

    # Stop requests
    def test_stop_during_a_step(self):
        self.step_mocks["get_inputs"].side_effect = (
            lambda **kwargs: signal.raise_signal(signal.SIGTERM)
        )
        with self.assertRaises(SystemExit):
            self.run_e2e(["--scenario_id", str(SCENARIO_ID)])
        self.assert_run_recorded(run_status_id=4)
        self.step_mocks["run_scenario"].assert_not_called()

    def assert_discarded_stop_still_stops_the_run(self, signal_number):
        self.step_mocks["get_inputs"].side_effect = (
            lambda **kwargs: send_signal_inside_finalizer(signal_number)
        )
        with self.assertRaises(SystemExit):
            self.run_e2e(["--scenario", SCENARIO_NAME])
        self.assert_run_recorded(run_status_id=4)
        for step in ("run_scenario", "import_results", "process_results"):
            self.step_mocks[step].assert_not_called()

    def test_sigterm_whose_exit_is_discarded_still_stops_the_run(self):
        self.assert_discarded_stop_still_stops_the_run(signal.SIGTERM)

    def test_sigint_whose_exit_is_discarded_still_stops_the_run(self):
        self.assert_discarded_stop_still_stops_the_run(signal.SIGINT)

    def test_stop_during_the_last_step_is_not_overwritten(self):
        self.step_mocks["process_results"].side_effect = (
            lambda **kwargs: send_signal_inside_finalizer(signal.SIGTERM)
        )
        with self.assertRaises(SystemExit):
            self.run_e2e(["--scenario", SCENARIO_NAME])
        self.assert_run_recorded(run_status_id=4)

    def test_stop_with_a_failing_step_is_recorded_as_stopped(self):
        def stop_then_fail(**kwargs):
            send_signal_inside_finalizer(signal.SIGTERM)
            raise RuntimeError("the step failed after the stop request")

        self.step_mocks["run_scenario"].side_effect = stop_then_fail
        with self.assertRaises(SystemExit):
            self.run_e2e(["--scenario", SCENARIO_NAME])
        self.assert_run_recorded(run_status_id=4)

    def test_stop_after_the_run_completed_leaves_it_complete(self):
        self.run_e2e(["--scenario", SCENARIO_NAME])
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                signal.raise_signal(signal.SIGTERM)
        self.assert_run_recorded(run_status_id=2)

    def test_stop_after_the_run_ended_inside_main_leaves_it_complete(self):
        # The run is marked complete before the log is closed; close it for
        # real (an open log file cannot be deleted on Windows), then stop
        stop_e2e_logging = run_end_to_end.stop_e2e_logging

        def stop_while_closing_the_log(e2e_logging):
            stop_e2e_logging(e2e_logging)
            signal.raise_signal(signal.SIGTERM)

        with mock.patch.object(
            run_end_to_end, "stop_e2e_logging", side_effect=stop_while_closing_the_log
        ):
            with self.assertRaises(SystemExit):
                self.run_e2e(["--scenario", SCENARIO_NAME], extra_args=["--log"])
        self.assert_run_recorded(run_status_id=2)

    def test_stop_request_does_not_carry_over_to_the_next_run(self):
        self.step_mocks["get_inputs"].side_effect = (
            lambda **kwargs: signal.raise_signal(signal.SIGTERM)
        )
        with self.assertRaises(SystemExit):
            self.run_e2e(["--scenario", SCENARIO_NAME])
        self.step_mocks["get_inputs"].side_effect = None
        self.run_e2e(["--scenario", SCENARIO_NAME])
        self.assert_run_recorded(run_status_id=2)


if __name__ == "__main__":
    unittest.main()
