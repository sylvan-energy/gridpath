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

import contextlib
import csv
import io
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from gridpath.iterate.data_links import E2E_ARGUMENTS_KEY, SKIP_NEXT_RUN_KEY
from gridpath.iterate.run_iterations import (
    apply_data_link,
    append_to_iteration_log,
    check_convergence,
    load_config,
    parse_arguments,
    route_data_link_return,
    run_step_e2e,
    validate_config,
)
from tests.iterate.common_fixtures import DB_SCHEMA, add_scenario, build_schema_db

MINIMAL_CONFIG_JSON = {
    "run_name": "loop",
    "steps": [{"name": "capex", "base_scenario": "capex_base"}],
}


def write_json(directory, contents):
    path = os.path.join(directory, "config.json")
    with open(path, "w") as f:
        json.dump(contents, f)

    return path


class TestParseArguments(unittest.TestCase):
    def test_max_cycles_defaults_to_none(self):
        parsed = parse_arguments(["--config_name", "loop"])
        self.assertIsNone(parsed.max_cycles)

    def test_max_cycles_parsed_as_int(self):
        parsed = parse_arguments(["--config_name", "loop", "--max_cycles", "3"])
        self.assertEqual(parsed.max_cycles, 3)

    def test_max_cycles_must_be_a_positive_integer(self):
        # Invalid values make argparse exit with an error (stderr silenced)
        for bad_value in ["0", "-2", "two"]:
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    parse_arguments(["--max_cycles", bad_value])

    def test_unknown_argument_is_an_error(self):
        # A mistyped argument must not be silently ignored
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                parse_arguments(["--max_cycels", "1"])


class TestLoadConfig(unittest.TestCase):
    def test_defaults_applied(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            config = load_config(write_json(tmp_dir, MINIMAL_CONFIG_JSON))
        self.assertEqual(config["run_name"], "loop")
        self.assertEqual(config["max_cycles"], 1)
        self.assertEqual(config["e2e_arguments"], [])
        self.assertEqual(config["convergence"]["criteria"], [])
        self.assertTrue(config["convergence"]["require_all"])

    def test_missing_run_name_raises(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = write_json(tmp_dir, {"steps": []})
            with self.assertRaisesRegex(ValueError, "run_name"):
                load_config(path)


class TestValidateConfig(unittest.TestCase):
    def setUp(self):
        self.conn = build_schema_db()
        add_scenario(self.conn, "capex_base")
        add_scenario(self.conn, "ra_base")

    def tearDown(self):
        self.conn.close()

    def validate(self, config):
        # Apply the same defaults load_config would
        config.setdefault("convergence", {"criteria": [], "require_all": True})
        validate_config(
            conn=self.conn,
            config=config,
            data_link_modules={},
            convergence_modules={},
        )

    def test_valid_config_passes(self):
        self.validate(
            {
                "steps": [
                    {
                        "name": "capex",
                        "base_scenario": "capex_base",
                        "data_links": [{"type": "x", "to_step": "ra", "params": {}}],
                    },
                    {"name": "ra", "base_scenario": "ra_base"},
                ],
                "convergence": {
                    "criteria": [{"type": "y", "step": "capex"}],
                    "require_all": True,
                },
            }
        )

    def test_no_steps_raises(self):
        with self.assertRaisesRegex(ValueError, "at least one step"):
            self.validate({"steps": []})

    def test_duplicate_step_names_raise(self):
        with self.assertRaisesRegex(ValueError, "unique"):
            self.validate(
                {
                    "steps": [
                        {"name": "capex", "base_scenario": "capex_base"},
                        {"name": "capex", "base_scenario": "ra_base"},
                    ]
                }
            )

    def test_missing_base_scenario_raises(self):
        with self.assertRaisesRegex(ValueError, "not found"):
            self.validate(
                {"steps": [{"name": "capex", "base_scenario": "no_such_scenario"}]}
            )

    def test_data_link_to_unknown_step_raises(self):
        with self.assertRaisesRegex(ValueError, "unknown step"):
            self.validate(
                {
                    "steps": [
                        {
                            "name": "capex",
                            "base_scenario": "capex_base",
                            "data_links": [{"type": "x", "to_step": "nope"}],
                        }
                    ]
                }
            )

    def test_criterion_on_unknown_step_raises(self):
        with self.assertRaisesRegex(ValueError, "unknown step"):
            self.validate(
                {
                    "steps": [{"name": "capex", "base_scenario": "capex_base"}],
                    "convergence": {
                        "criteria": [{"type": "y", "step": "nope"}],
                        "require_all": True,
                    },
                }
            )


class TestCheckConvergence(unittest.TestCase):
    """
    check_convergence is tested with fake criterion modules
    (SimpleNamespace stands in for a module), so no results tables are
    needed -- only a database file for the connection.
    """

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        sqlite3.connect(self.db_path).close()

    def tearDown(self):
        self.tmp_dir.cleanup()

    @staticmethod
    def make_config(criteria, require_all=True):
        return {"convergence": {"criteria": criteria, "require_all": require_all}}

    def run_check(self, criteria_modules, criteria, history_lengths, require_all=True):
        """
        :param criteria_modules: {type: fake module}
        :param criteria: criteria config list
        :param history_lengths: {step: number of runs so far}
        """
        scenario_history = {
            step: [
                {"cycle": cycle, "scenario_id": cycle, "scenario_name": "s"}
                for cycle in range(1, n_runs + 1)
            ]
            for step, n_runs in history_lengths.items()
        }

        return check_convergence(
            db_path=self.db_path,
            config=self.make_config(criteria, require_all),
            convergence_modules=criteria_modules,
            scenario_history=scenario_history,
            quiet=True,
        )

    def test_no_criteria_never_converges(self):
        self.assertFalse(self.run_check({}, [], {"capex": 5}))

    def test_run_to_run_criterion_needs_two_runs(self):
        calls = []

        def fake_check(conn, current_scenario_id, previous_scenario_id, params):
            calls.append((current_scenario_id, previous_scenario_id))
            return True, "ok"

        module = SimpleNamespace(check=fake_check)  # no REQUIRES_PREVIOUS_RUN
        criteria = [{"type": "fake", "step": "capex"}]

        self.assertFalse(self.run_check({"fake": module}, criteria, {"capex": 1}))
        self.assertEqual(calls, [])  # not evaluated with a single run

        self.assertTrue(self.run_check({"fake": module}, criteria, {"capex": 2}))
        # Called with the two most recent runs
        self.assertEqual(calls, [(2, 1)])

    def test_single_run_criterion_evaluated_from_first_cycle(self):
        calls = []

        def fake_check(conn, current_scenario_id, previous_scenario_id, params):
            calls.append((current_scenario_id, previous_scenario_id))
            return True, "ok"

        module = SimpleNamespace(check=fake_check, REQUIRES_PREVIOUS_RUN=False)
        self.assertTrue(
            self.run_check(
                {"fake": module},
                [{"type": "fake", "step": "ra"}],
                {"ra": 1},
            )
        )
        # previous_scenario_id is None for single-run criteria
        self.assertEqual(calls, [(1, None)])

    def test_require_all_vs_any(self):
        met = SimpleNamespace(
            check=lambda **kwargs: (True, "met"), REQUIRES_PREVIOUS_RUN=False
        )
        not_met = SimpleNamespace(
            check=lambda **kwargs: (False, "not met"), REQUIRES_PREVIOUS_RUN=False
        )
        modules = {"met": met, "not_met": not_met}
        criteria = [
            {"type": "met", "step": "capex"},
            {"type": "not_met", "step": "capex"},
        ]
        self.assertFalse(
            self.run_check(modules, criteria, {"capex": 1}, require_all=True)
        )
        self.assertTrue(
            self.run_check(modules, criteria, {"capex": 1}, require_all=False)
        )


class TestRouteDataLinkReturn(unittest.TestCase):
    def setUp(self):
        self.pending_overrides = {"capex": {}, "ra": {}}
        self.pending_e2e_arguments = {"capex": {}, "ra": {}}
        self.pending_skip = {"capex": False, "ra": False}

    def route(self, returned, data_link_type="some_link", to_step="ra"):
        route_data_link_return(
            returned=returned,
            data_link_type=data_link_type,
            to_step=to_step,
            pending_overrides=self.pending_overrides,
            pending_e2e_arguments=self.pending_e2e_arguments,
            pending_skip=self.pending_skip,
        )

    def test_column_overrides_merged(self):
        self.route({"temporal_scenario_id": 7})
        self.route({"project_specified_capacity_scenario_id": 3})
        self.assertEqual(
            self.pending_overrides["ra"],
            {"temporal_scenario_id": 7, "project_specified_capacity_scenario_id": 3},
        )
        self.assertEqual(self.pending_e2e_arguments["ra"], {})
        self.assertFalse(self.pending_skip["ra"])

    def test_e2e_arguments_stored_per_link_type_and_replaced(self):
        self.route({E2E_ARGUMENTS_KEY: ["--flag", "a"]}, data_link_type="link1")
        self.route({E2E_ARGUMENTS_KEY: ["--flag", "b"]}, data_link_type="link2")
        self.assertEqual(
            self.pending_e2e_arguments["ra"],
            {"link1": ["--flag", "a"], "link2": ["--flag", "b"]},
        )
        # A link returning the key again replaces only its own contribution
        self.route({E2E_ARGUMENTS_KEY: ["--flag", "c"]}, data_link_type="link1")
        self.assertEqual(
            self.pending_e2e_arguments["ra"],
            {"link1": ["--flag", "c"], "link2": ["--flag", "b"]},
        )
        # A link returning nothing keeps its previous contribution
        self.route({}, data_link_type="link1")
        self.assertEqual(self.pending_e2e_arguments["ra"]["link1"], ["--flag", "c"])
        # No reserved keys leaked into the column overrides
        self.assertEqual(self.pending_overrides["ra"], {})

    def test_skip_signal_sets_flag_for_target_only(self):
        self.route({SKIP_NEXT_RUN_KEY: True})
        self.assertTrue(self.pending_skip["ra"])
        self.assertFalse(self.pending_skip["capex"])
        self.assertEqual(self.pending_overrides["ra"], {})

    def test_reserved_keys_combined_with_column_overrides(self):
        returned = {
            "temporal_scenario_id": 7,
            E2E_ARGUMENTS_KEY: ["--flag"],
        }
        self.route(returned)
        self.assertEqual(self.pending_overrides["ra"], {"temporal_scenario_id": 7})
        self.assertEqual(self.pending_e2e_arguments["ra"]["some_link"], ["--flag"])
        # The link's returned dictionary is not mutated
        self.assertIn(E2E_ARGUMENTS_KEY, returned)


class TestIterationLog(unittest.TestCase):
    def test_header_written_once_and_rows_appended(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = os.path.join(tmp_dir, "log.csv")
            row = {"run_name": "loop", "cycle": 1, "step": "capex"}
            append_to_iteration_log(log_path=log_path, row=row)
            append_to_iteration_log(log_path=log_path, row=dict(row, cycle=2))
            with open(log_path) as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["cycle"], "1")
        self.assertEqual(rows[1]["cycle"], "2")
        self.assertEqual(rows[1]["run_name"], "loop")

    def test_new_log_replaces_an_earlier_runs_rows(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = os.path.join(tmp_dir, "log.csv")
            row = {"run_name": "loop", "cycle": 1, "step": "capex"}
            append_to_iteration_log(log_path=log_path, row=row)
            append_to_iteration_log(log_path=log_path, row=dict(row, cycle=2))
            # A new run of the same config
            append_to_iteration_log(
                log_path=log_path, row=dict(row, step="pcm"), new_log=True
            )
            with open(log_path) as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["step"], "pcm")


class TestRunStepE2E(unittest.TestCase):
    """
    run_step_e2e(): an end-to-end run in which nothing solved finishes
    without an error, and must stop the iteration.
    """

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        conn = sqlite3.connect(self.db_path)
        conn.executescript(DB_SCHEMA)
        self.scenario_id = add_scenario(conn, "pcm_loop_c1")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.tmp_dir.cleanup()

    def run_step(self, results):
        conn = sqlite3.connect(self.db_path)
        conn.executemany(
            "INSERT INTO results_scenario (scenario_id, weather_iteration, "
            "hydro_iteration, availability_iteration, subproblem_id, "
            "stage_id, objective_function_value, "
            "solver_termination_condition) VALUES (?, 0, 0, 0, ?, 1, ?, ?);",
            [
                (self.scenario_id, subproblem, objective, condition)
                for subproblem, (objective, condition) in enumerate(results)
            ],
        )
        conn.commit()
        conn.close()
        with mock.patch(
            "gridpath.iterate.run_iterations.run_end_to_end.main"
        ) as e2e_main:
            run_step_e2e(
                db_path=self.db_path,
                scenario_name="pcm_loop_c1",
                config={"e2e_arguments": []},
                step={"name": "pcm"},
                data_link_arguments=[],
                quiet=True,
            )
        return e2e_main

    def test_solved_run_passes(self):
        e2e_main = self.run_step(results=[(100.0, "optimal")])
        e2e_main.assert_called_once()

    def test_run_with_some_subproblems_solved_passes(self):
        self.run_step(results=[(100.0, "optimal"), (None, "infeasible")])

    def test_run_with_nothing_solved_stops_the_iteration(self):
        with self.assertRaises(RuntimeError) as context:
            self.run_step(results=[(None, "infeasible"), (None, "error")])
        self.assertIn("did not solve", str(context.exception))
        self.assertIn("error, infeasible", str(context.exception))

    def test_failed_end_to_end_run_stops_the_iteration(self):
        with mock.patch(
            "gridpath.iterate.run_iterations.run_end_to_end.main",
            side_effect=SystemExit(1),
        ):
            with self.assertRaises(RuntimeError):
                run_step_e2e(
                    db_path=self.db_path,
                    scenario_name="pcm_loop_c1",
                    config={"e2e_arguments": []},
                    step={"name": "pcm"},
                    data_link_arguments=[],
                    quiet=True,
                )


class TestApplyDataLink(unittest.TestCase):
    """
    apply_data_link(): a link that defines get_reuse_key() is applied once
    for the targets that share a reuse key (and params).
    """

    def setUp(self):
        self.calls = []

        def apply(target_base_scenario_name, params, **kwargs):
            self.calls.append(target_base_scenario_name)
            if params.get("skip"):
                return {SKIP_NEXT_RUN_KEY: True}
            return {"some_scenario_id": 100 + len(self.calls)}

        self.reusable_module = SimpleNamespace(
            apply=apply,
            # Targets named alike share a result
            get_reuse_key=lambda target_base_scenario_name, **kwargs: (
                target_base_scenario_name[:3]
            ),
        )
        self.plain_module = SimpleNamespace(apply=apply)
        self.reusable_results = {}

    def apply_link(self, module, target, params=None):
        data_link = {"type": "some_link", "to_step": target}
        if params is not None:
            data_link["params"] = params
        return apply_data_link(
            conn=None,
            module=module,
            data_link=data_link,
            reusable_results=self.reusable_results,
            source_scenario_id=1,
            source_scenario_name="source",
            target_base_scenario_name=target,
            target_current_overrides={},
            run_name="testrun",
            cycle=1,
            quiet=True,
        )

    def test_result_reused_for_equal_reuse_key(self):
        first = self.apply_link(self.reusable_module, "pcm_2030")
        second = self.apply_link(self.reusable_module, "pcm_2031")
        self.assertEqual(second, first)
        self.assertEqual(self.calls, ["pcm_2030"])
        # The reused result is a copy
        self.assertIsNot(second, first)

    def test_not_reused_for_different_reuse_key_or_params(self):
        first = self.apply_link(self.reusable_module, "pcm_2030")
        other_key = self.apply_link(self.reusable_module, "ra_2030")
        other_params = self.apply_link(
            self.reusable_module, "pcm_2031", params={"capacity_types": ["x"]}
        )
        self.assertEqual(
            len(
                {
                    first["some_scenario_id"],
                    other_key["some_scenario_id"],
                    other_params["some_scenario_id"],
                }
            ),
            3,
        )
        self.assertEqual(self.calls, ["pcm_2030", "ra_2030", "pcm_2031"])

    def test_module_without_reuse_key_applied_per_target(self):
        self.apply_link(self.plain_module, "pcm_2030")
        self.apply_link(self.plain_module, "pcm_2031")
        self.assertEqual(self.calls, ["pcm_2030", "pcm_2031"])

    def test_reserved_key_results_not_reused(self):
        for target in ["pcm_2030", "pcm_2031"]:
            self.assertEqual(
                self.apply_link(self.reusable_module, target, params={"skip": True}),
                {SKIP_NEXT_RUN_KEY: True},
            )
        self.assertEqual(self.calls, ["pcm_2030", "pcm_2031"])


if __name__ == "__main__":
    unittest.main()
