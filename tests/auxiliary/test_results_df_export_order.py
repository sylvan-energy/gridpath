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
Modules add results columns to shared data frames on the dynamic components
(``update_results_df(getattr(d, <DF>), ...)``) in ``export_results``, and a
consolidating module writes each data frame to a CSV with
``getattr(d, <DF>).to_csv(...)``. Modules run in the order of
``all_modules_list()``, so a module updating a data frame after the module
that writes it has its results silently dropped. This statically checks the
order.
"""

import ast
import os
import unittest

from gridpath.auxiliary.module_list import all_modules_list

GRIDPATH_DIRECTORY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "gridpath")
)


def module_source_path(module_name):
    path = os.path.join(GRIDPATH_DIRECTORY, *module_name.split("."))
    if os.path.isdir(path):
        return os.path.join(path, "__init__.py")
    return path + ".py"


def getattr_d_name(node):
    """
    The data frame name if the node is ``getattr(d, <NAME>)``, else None.
    """
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) == 2
        and isinstance(node.args[1], ast.Name)
    ):
        return node.args[1].id
    return None


def data_frames_written_and_updated(source):
    """
    :return: (names of data frames written to CSV, names of data frames
        updated) in the source
    """
    written, updated = set(), set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        # update_results_df(getattr(d, DF), ...)
        if isinstance(func, ast.Name) and func.id == "update_results_df":
            name = getattr_d_name(node.args[0]) if node.args else None
            if name:
                updated.add(name)
        # getattr(d, DF).to_csv(...) / getattr(d, DF).update(...)
        elif isinstance(func, ast.Attribute):
            name = getattr_d_name(func.value)
            if name and func.attr == "to_csv":
                written.add(name)
            elif name and func.attr == "update":
                updated.add(name)
    return written, updated


class TestResultsDataFrameExportOrder(unittest.TestCase):
    def test_no_module_updates_a_data_frame_after_it_is_written(self):
        writers = {}
        updates = []
        for position, module_name in enumerate(all_modules_list()):
            with open(module_source_path(module_name)) as f:
                written, updated = data_frames_written_and_updated(f.read())
            for name in written:
                writers.setdefault(name, []).append((position, module_name))
            for name in updated:
                updates.append((position, module_name, name))

        # The check finds the shared transmission-timepoint data frame
        self.assertIn("TX_TIMEPOINT_DF", writers)

        late_updates = [
            f"{module_name} updates {name} after {writer} writes it"
            for (position, module_name, name) in updates
            for (writer_position, writer) in writers.get(name, [])
            if position > writer_position
        ]
        self.assertEqual(late_updates, [])


if __name__ == "__main__":
    unittest.main()
