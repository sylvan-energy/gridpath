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
Convergence-criterion modules for *gridpath_iterate*.

A convergence criterion decides whether the iteration can stop, based on a
step's most recent run(s). Each module in this package implements one
criterion type and must define a *check()* function with the following
signature::

    def check(
        conn,                  # database connection
        current_scenario_id,   # the step's scenario ID in the current cycle
        previous_scenario_id,  # the step's scenario ID in the prior cycle
                               # (None for single-run criteria, see below)
        params,                # dict; criterion-specific parameters from
                               # the config file (may be empty)
    ):
        ...
        return converged, message  # boolean, str describing the metric

By default a criterion is assumed to compare the two most recent runs (a
run-to-run criterion, e.g. "capacities stopped changing"; no such
criterion is included yet) and is not
evaluated until the step has run twice. A module may instead declare::

    REQUIRES_PREVIOUS_RUN = False

in which case it is a single-run threshold criterion (e.g. "total unserved
energy below a limit"): it is evaluated from the step's first run on, and
check() is called with previous_scenario_id=None.

To add a new criterion type, add a module here implementing check() and
reference its module name as the "type" of a convergence criterion in the
iterate config file.
"""
