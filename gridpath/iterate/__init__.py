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
The *gridpath_iterate* feature: run a sequence of GridPath scenarios
end-to-end in a loop, feeding selected results from each run into the inputs
of the next run, until a convergence condition is met or a maximum number of
cycles is reached.

The canonical use case is passing the results of a capacity-expansion
scenario to production cost or resource-adequacy scenarios: the
capacity-expansion run passes its capacity decisions to those runs via a new
*project_specified_capacity_scenario_id*. Another is a base run over many
weather/hydro/availability iterations followed by a re-run, e.g. with a
different portfolio, of only the conditions that had unserved energy.

The package is organized as follows:

* :mod:`gridpath.iterate.run_iterations` -- the orchestrator and the
  *gridpath_iterate* command entry point
* :mod:`gridpath.iterate.pass_results` -- the *gridpath_pass_results*
  command: apply data links once between two existing scenarios, without
  running anything
* :mod:`gridpath.iterate.input_csvs` -- writing what
  *gridpath_pass_results* creates to the study's input CSVs as well
* :mod:`gridpath.iterate.data_links` -- pluggable "data link" modules, each
  of which knows how to convert results of a source scenario into a new
  subscenario for a target scenario
* :mod:`gridpath.iterate.convergence` -- pluggable convergence-criterion
  modules that compare the results of successive cycles
* :mod:`gridpath.iterate.common_functions` -- shared helpers (scenario
  cloning, subscenario creation, plugin loading)
"""
