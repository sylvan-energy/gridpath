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
Data link modules for *gridpath_iterate*.

A data link converts results of a (solved and imported) source scenario into
a new subscenario for a target scenario. Each module in this package
implements one link type and must define an *apply()* function with the
following signature::

    def apply(
        conn,                       # database connection
        source_scenario_id,         # the just-solved scenario's ID
        source_scenario_name,       # the just-solved scenario's name
        target_base_scenario_name,  # the target step's base scenario name
        target_current_overrides,   # dict; the scenarios-table column
                                    # overrides currently in effect for the
                                    # target step (from earlier cycles/links)
        run_name,                   # the iterate run's name (for naming)
        cycle,                      # the current cycle number (for naming);
                                    # None in a gridpath_pass_results call
        params,                     # dict; link-specific parameters from
                                    # the config file (may be empty)
        quiet,                      # boolean; suppress printing if True
    ):
        ...
        return {scenarios_table_column: new_subscenario_id, ...}

The function must (1) create any new subscenario(s) it needs (a row in the
relevant subscenarios_* table plus rows in the corresponding inputs_* table)
based on the source scenario's results and (2) return a dictionary of
scenarios-table column overrides pointing at the new subscenario(s). The
orchestrator merges these overrides into the target step's scenario the next
time that step runs; overrides persist across cycles, so returning an empty
dictionary means "no change" rather than "revert to base". A link that
builds on the target's inputs (e.g. laying capacities over its specified-capacity rows)
should start from the value in target_current_overrides when present --
that's the subscenario the target is actually using -- and fall back to the
base scenario's column value otherwise. The orchestrator commits the
connection after apply() returns, so modules do not need to commit
themselves.

In addition to scenarios-table columns, the returned dictionary may contain
two RESERVED KEYS (constants in this package, leading-underscore names that
can never collide with scenario columns) for links that affect how the
target is run rather than its scenario definition:

* E2E_ARGUMENTS_KEY ("_e2e_arguments"): a list of extra command-line
  arguments for the target's next gridpath_run_e2e call (e.g. a
  --temporal_structure_csv_overwrite pointing at a file this link wrote).
  Like column overrides these persist across cycles per link type: the
  link's previous argument list is replaced when the key is returned again
  and kept when it is not.
* SKIP_NEXT_RUN_KEY ("_skip_next_run"): True means the target step's next
  run is skipped entirely (no clone is created). One-shot: the skip is
  cleared after taking effect, so a link that wants to keep skipping must
  return the key each cycle. Use when the link's results mean there is
  nothing for the target to do (e.g. no unserved-energy conditions to
  re-run).

A link module may also define an optional *get_reuse_key()* function::

    def get_reuse_key(
        conn, target_base_scenario_name, target_current_overrides, params
    ):
        ...
        return hashable_value

It tells the orchestrator when two targets would get the same result from
the same source run: if the link was already applied after this run with
equal params and an equal reuse key, the orchestrator hands the earlier
return value to the new target instead of calling apply() again. Define it
when apply()'s result depends on the target only through something small
and nameable (e.g. the capacity links' base subscenario), so that one link
feeding many steps -- a capacity-expansion run feeding the production cost
runs of every study year -- creates one subscenario rather than an
identical copy per step. Links without the function are applied once per
target, as are links that return a reserved key.

A link module that creates subscenarios should also define an optional
*delete_run_subscenarios(conn, run_name)* function that deletes the ones it
created in earlier runs of the config and that no scenario uses any more
(name the subscenarios with
gridpath.iterate.common_functions.get_run_subscenario_name and use
delete_unused_run_subscenarios). The orchestrator calls it when a config is
re-run with --overwrite, so that re-runs do not pile up subscenarios.

A link module whose result builds on a base subscenario (the target's, by
default) should define *get_base_subscenario_id(conn,
target_base_scenario_name, target_current_overrides, params)*, which returns
its ID or None. *gridpath_pass_results --replace* uses it to refuse to
replace the very subscenario a pass builds on.

The same modules serve *gridpath_pass_results*
(:mod:`gridpath.iterate.pass_results`), which applies links once between two
existing scenarios without running anything. It calls apply() with the
user's label as run_name, cycle=None, and the overrides of the links applied
before it in the same call as target_current_overrides; name what the link
creates with get_run_subscenario_name and get_run_description so that both
cases are handled.

To add a new link type, add a module here implementing apply() and reference
its module name as the "type" of a data link in the iterate config file.
"""

# Reserved keys in the dictionary returned by apply() -- see the module
# docstring; the leading underscore guarantees no collision with
# scenarios-table column names
E2E_ARGUMENTS_KEY = "_e2e_arguments"
SKIP_NEXT_RUN_KEY = "_skip_next_run"
