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
Unit tests for dispatch_plot CLI batch_size parsing and query batching.
"""

import contextlib
import io
import math
import re
import sqlite3
import unittest
from unittest import mock

import pandas as pd

from viz import dispatch_plot

BASE_ARGS = ["--load_zone", "Zone1"]
TIMEPOINTS = [101, 102, 103, 104, 105]
IN_CLAUSE_RE = re.compile(r"timepoint\s+IN\s*\(([^)]*)\)", re.IGNORECASE)


def _create_dispatch_test_db():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE scenarios (
            scenario_id INTEGER PRIMARY KEY,
            scenario_name TEXT,
            temporal_scenario_id INTEGER
        );
        CREATE TABLE inputs_temporal (
            temporal_scenario_id INTEGER,
            stage_id INTEGER,
            timepoint INTEGER
        );
        CREATE TABLE results_project_dispatch_by_technology (
            scenario_id INTEGER,
            load_zone TEXT,
            weather_iteration INTEGER,
            hydro_iteration INTEGER,
            availability_iteration INTEGER,
            stage_id INTEGER,
            timepoint INTEGER,
            technology TEXT,
            power_mw REAL
        );
        CREATE TABLE results_project_curtailment_variable_periodagg (
            scenario_id INTEGER,
            load_zone TEXT,
            weather_iteration INTEGER,
            hydro_iteration INTEGER,
            availability_iteration INTEGER,
            stage_id INTEGER,
            timepoint INTEGER,
            scheduled_curtailment_mw REAL
        );
        CREATE TABLE results_project_curtailment_hydro_periodagg (
            scenario_id INTEGER,
            load_zone TEXT,
            weather_iteration INTEGER,
            hydro_iteration INTEGER,
            availability_iteration INTEGER,
            stage_id INTEGER,
            timepoint INTEGER,
            scheduled_curtailment_mw REAL
        );
        CREATE TABLE results_system_load_zone_timepoint (
            scenario_id INTEGER,
            load_zone TEXT,
            weather_iteration INTEGER,
            hydro_iteration INTEGER,
            availability_iteration INTEGER,
            stage_id INTEGER,
            timepoint INTEGER,
            net_imports_mw REAL,
            net_market_purchases_mw REAL,
            static_load_mw REAL,
            unserved_energy_mw REAL
        );
        """)

    conn.execute("INSERT INTO scenarios VALUES (1, 'test_scen', 10)")
    for idx, tmp in enumerate(TIMEPOINTS):
        conn.execute("INSERT INTO inputs_temporal VALUES (10, 1, ?)", (tmp,))
        conn.execute(
            """
            INSERT INTO results_project_dispatch_by_technology
            VALUES (1, 'Zone1', 0, 0, 0, 1, ?, 'Solar', ?)
            """,
            (tmp, 100.0 + idx * 10.0),
        )
        conn.execute(
            """
            INSERT INTO results_project_dispatch_by_technology
            VALUES (1, 'Zone1', 0, 0, 0, 1, ?, 'Battery', ?)
            """,
            (tmp, -15.0 if idx % 2 == 0 else 25.0),
        )
        conn.execute(
            """
            INSERT INTO results_project_curtailment_variable_periodagg
            VALUES (1, 'Zone1', 0, 0, 0, 1, ?, ?)
            """,
            (tmp, float(idx * 2)),
        )
        conn.execute(
            """
            INSERT INTO results_project_curtailment_hydro_periodagg
            VALUES (1, 'Zone1', 0, 0, 0, 1, ?, ?)
            """,
            (tmp, float(idx)),
        )
        net_imports = 12.0 if idx % 2 == 0 else -8.0
        net_market = 5.0 if idx < 2 else (-6.0 if idx > 2 else 0.0)
        conn.execute(
            """
            INSERT INTO results_system_load_zone_timepoint
            VALUES (1, 'Zone1', 0, 0, 0, 1, ?, ?, ?, ?, ?)
            """,
            (tmp, net_imports, net_market, 120.0 + idx * 5.0, float(idx == 4)),
        )
    conn.commit()
    return conn


def _extract_timepoint_in_sizes(traced_sql):
    sizes = []
    for sql in traced_sql:
        match = IN_CLAUSE_RE.search(sql)
        if match:
            items = [part.strip() for part in match.group(1).split(",") if part.strip()]
            sizes.append(len(items))
    return sizes


class TestDispatchPlotBatchSize(unittest.TestCase):
    def assert_parse_rejected(self, extra_args):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                dispatch_plot.parse_arguments(BASE_ARGS + extra_args)

    def test_parse_arguments_batch_size_default_and_custom(self):
        parsed_default = dispatch_plot.parse_arguments(BASE_ARGS)
        self.assertEqual(parsed_default.batch_size, dispatch_plot.DEFAULT_BATCH_SIZE)
        self.assertEqual(parsed_default.batch_size, 1000)

        parsed_custom = dispatch_plot.parse_arguments(
            BASE_ARGS + ["--batch_size", "250"]
        )
        self.assertEqual(parsed_custom.batch_size, 250)

    def test_parse_arguments_rejects_invalid_batch_size(self):
        for bad_value in ["0", "-1", "-50", "abc", "1.5"]:
            with self.subTest(bad_value=bad_value):
                self.assert_parse_rejected(["--batch_size", bad_value])

    def test_batch_helpers_reject_invalid_batch_size(self):
        conn = _create_dispatch_test_db()
        try:
            cursor = conn.cursor()
            query_template = (
                "SELECT timepoint FROM inputs_temporal "
                "WHERE timepoint IN ({timepoints_str});"
            )
            for bad_value in [0, -1, -100, False, True, 1.5, "10", None]:
                with self.subTest(bad_value=bad_value):
                    with self.assertRaises(ValueError):
                        dispatch_plot._batch_query_with_timepoints(
                            query_template, conn, [], batch_size=bad_value
                        )
                    with self.assertRaises(ValueError):
                        dispatch_plot._batch_execute_query(
                            query_template, cursor, [], batch_size=bad_value
                        )
                    with self.assertRaises(ValueError):
                        dispatch_plot.get_plotting_data(
                            conn=conn,
                            scenario_id=1,
                            load_zone="Zone1",
                            weather_iteration=0,
                            hydro_iteration=0,
                            availability_iteration=0,
                            starting_tmp=None,
                            ending_tmp=None,
                            stage=1,
                            batch_size=bad_value,
                        )
        finally:
            conn.close()

    def test_batch_helpers_respect_batch_size_and_empty_timepoints(self):
        conn = _create_dispatch_test_db()
        try:
            query_template = (
                "SELECT timepoint, technology, power_mw "
                "FROM results_project_dispatch_by_technology "
                "WHERE scenario_id = 1 AND timepoint IN ({timepoints_str});"
            )
            baseline_df = dispatch_plot._batch_query_with_timepoints(
                query_template, conn, TIMEPOINTS
            )
            baseline_rows = dispatch_plot._batch_execute_query(
                query_template, conn.cursor(), TIMEPOINTS
            )

            for batch_size in [1, 2, 3, 5, 1000]:
                expected_batches = math.ceil(len(TIMEPOINTS) / batch_size)
                with self.subTest(batch_size=batch_size):
                    traced_df = []
                    conn.set_trace_callback(traced_df.append)
                    df = dispatch_plot._batch_query_with_timepoints(
                        query_template, conn, TIMEPOINTS, batch_size=batch_size
                    )
                    conn.set_trace_callback(None)
                    df_sizes = _extract_timepoint_in_sizes(traced_df)
                    self.assertEqual(len(df_sizes), expected_batches)
                    self.assertTrue(all(size <= batch_size for size in df_sizes))
                    pd.testing.assert_frame_equal(df, baseline_df)

                    traced_exec = []
                    conn.set_trace_callback(traced_exec.append)
                    rows = dispatch_plot._batch_execute_query(
                        query_template,
                        conn.cursor(),
                        TIMEPOINTS,
                        batch_size=batch_size,
                    )
                    conn.set_trace_callback(None)
                    exec_sizes = _extract_timepoint_in_sizes(traced_exec)
                    self.assertEqual(len(exec_sizes), expected_batches)
                    self.assertTrue(all(size <= batch_size for size in exec_sizes))
                    self.assertEqual(rows, baseline_rows)

            empty_df = dispatch_plot._batch_query_with_timepoints(
                query_template, conn, [], batch_size=2
            )
            self.assertTrue(empty_df.empty)
            empty_rows = dispatch_plot._batch_execute_query(
                query_template, conn.cursor(), [], batch_size=2
            )
            self.assertEqual(empty_rows, [])
        finally:
            conn.close()

    def test_get_plotting_data_matches_across_batch_sizes(self):
        conn = _create_dispatch_test_db()
        try:
            default_traced = []
            conn.set_trace_callback(default_traced.append)
            df_default = dispatch_plot.get_plotting_data(
                conn=conn,
                scenario_id=1,
                load_zone="Zone1",
                weather_iteration=0,
                hydro_iteration=0,
                availability_iteration=0,
                starting_tmp=None,
                ending_tmp=None,
                stage=1,
            )
            conn.set_trace_callback(None)
            default_sizes = _extract_timepoint_in_sizes(default_traced)
            # Six batched timepoint queries, each running in one batch of 5
            self.assertEqual(default_sizes, [5] * 6)

            for batch_size in [1, 2, 3]:
                expected_per_query = []
                for start in range(0, len(TIMEPOINTS), batch_size):
                    expected_per_query.append(
                        len(TIMEPOINTS[start : start + batch_size])
                    )

                with self.subTest(batch_size=batch_size):
                    traced = []
                    conn.set_trace_callback(traced.append)
                    df_batched = dispatch_plot.get_plotting_data(
                        conn=conn,
                        scenario_id=1,
                        load_zone="Zone1",
                        weather_iteration=0,
                        hydro_iteration=0,
                        availability_iteration=0,
                        starting_tmp=None,
                        ending_tmp=None,
                        stage=1,
                        batch_size=batch_size,
                    )
                    conn.set_trace_callback(None)
                    sizes = _extract_timepoint_in_sizes(traced)
                    self.assertEqual(sizes, expected_per_query * 6)
                    pd.testing.assert_frame_equal(df_batched, df_default)
        finally:
            conn.close()

    def test_main_forwards_batch_size_to_get_plotting_data(self):
        fake_conn = mock.MagicMock()
        sample_df = pd.DataFrame(
            {"x": [0], "Solar": [10.0], "Load": [10.0], "Storage_Charging": [0.0]}
        )
        with (
            mock.patch.object(
                dispatch_plot, "connect_to_database", return_value=fake_conn
            ),
            mock.patch.object(
                dispatch_plot,
                "get_scenario_id_and_name",
                return_value=(1, "test_scen"),
            ),
            mock.patch.object(dispatch_plot, "get_tech_colors", return_value={}),
            mock.patch.object(
                dispatch_plot, "get_tech_plotting_order", return_value={"Load": 1}
            ),
            mock.patch.object(dispatch_plot, "get_unit", return_value="MW"),
            mock.patch.object(
                dispatch_plot, "get_plotting_data", return_value=sample_df
            ) as mock_get_plotting_data,
            mock.patch.object(
                dispatch_plot, "create_plot", return_value=(mock.MagicMock(), None)
            ),
        ):
            dispatch_plot.main(
                [
                    "--database",
                    "dummy.db",
                    "--scenario",
                    "test_scen",
                    "--load_zone",
                    "Zone1",
                    "--batch_size",
                    "42",
                ]
            )

        mock_get_plotting_data.assert_called_once()
        self.assertEqual(mock_get_plotting_data.call_args.kwargs["batch_size"], 42)
        fake_conn.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
