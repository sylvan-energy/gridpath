**************
Using GridPath
**************

Workflow
========

.. image:: ../graphics/gridpath_workflow.png

GridPath input and scenario data are managed via an SQLite database. GridPath
includes utilities to assist the user with importing raw data into the correct
database tables and data format. With the inputs loaded, the user can then
create scenarios by selecting subsets of the data (e.g. selecting a
particular load profile or a different portoflio of generators). In
GridPath's database, these subsets of data are called subscenarios. A
scenario generally consists of a list of subscenarios and GridPath includes
utilities to select the correct data for each scenario. The user also selects
desired features, which tells GridPath which database tables to look at.

See the :ref:`building-the-database-section-ref` section for more details on
how to set up and load inputs into the database, and create scenarios.

Scenario input files are written to disk in TAB files. The next step is for
the Python model (consisting of various modules that create the model
formulation) to read in the TAB-delimited input files and
create the optimization problem. The compiled model file is then sent to the
solver. GridPath is solver-agnostic and supports a wide range of solvers.

See the :ref:`running-gridpath-scenarios-section-ref` section below for how
to run a GridPath scenario.

Once the solver finds a solution, it returns the results to GridPath.
GridPath's modules then write CSV results files to disk. The user can select
to manually or automatically import these results into the database.

Finally, GridPath includes functionality to process the results and creates
various visualizations. See the :ref:`visualization-section-ref` section for
more details.


.. _running-gridpath-scenarios-section-ref:

Running GridPath Scenarios
==========================

The gridpath_run_e2e and gridpath_run commands
----------------------------------------------

Once you have loaded inputs into the database and created a scenario,
you can use the command :code:`gridpath_run_e2e` to run a scenario from any
directory -- as long as your GridPath Python environment is enabled -- as
follows::

    gridpath_run_e2e --database /PATH/TO/DATABASE --scenario SCENARIO_NAME
    --scenario_location /PATH/TO/SCENARIO

The above command runs GridPath end-to-end, i.e. gets inputs for the scenario
from the database, solves the scenario problem, imports the results into the
database, and processes them.

If you are not using the database (not recommended), you can use
the command :code:`gridpath_run` to point to a scenario for which input .tab files have
already been written::

    gridpath_run --scenario SCENARIO_NAME --scenario_location /PATH/TO/SCENARIO

To see usage and other optional arguments, e.g. how to specify a
solver, check the help menu, e.g.::

    gridpath_run_e2e --help

Running several scenarios in parallel
-------------------------------------

To run a set of scenarios against one database, solving several at a time,
use :code:`gridpath_run_e2e_parallel`::

    gridpath_run_e2e_parallel --database /PATH/TO/DATABASE
    --scenario_location /PATH/TO/SCENARIOS --scenarios SCENARIO_1 SCENARIO_2
    SCENARIO_3 --n_parallel_scenarios 2

Up to :code:`--n_parallel_scenarios` scenarios get their inputs and are
solved at once, each in its own process; their results are imported into
the database one scenario at a time, as each finishes solving, since the
SQLite database can only have one writer at a time. Every other argument is a
:code:`gridpath_run_e2e` argument applied to every scenario (e.g.
:code:`--log`, :code:`--quiet`, :code:`--n_parallel_solve`). Options that
differ by scenario can be given in a CSV passed with :code:`--scenarios_csv`
(scenario names across the top row after :code:`scenario`, one row per option
below). The number of scenarios to run at once is usually limited by the
memory each solve needs rather than by CPU cores.

A scenario that fails is marked :code:`run_error` in the database and the
run continues with the remaining scenarios; the command exits with a
non-zero status if any scenario failed. The database is switched to WAL
journal mode for the duration of the run, which is not supported on network
file systems.

If the inputs have already been written and you only want to solve several
scenarios at once without importing results, :code:`gridpath_run_parallel`
takes the same CSV format and calls :code:`gridpath_run` for each scenario.


.. _iterative-runs-section-ref:

Iterative Multi-Scenario Runs
=============================

The gridpath_iterate command
----------------------------

The :code:`gridpath_iterate` command runs a sequence of scenarios
end-to-end in a loop, feeding selected results from each run into the
inputs of the next run, until a convergence condition is met or a maximum
number of cycles is reached. Each run uses the full
:code:`gridpath_run_e2e` workflow. Typical uses include:

* **Capacity expansion to production cost**: a capacity-expansion run
  passes its capacity decisions (project and/or transmission) to one or
  more production cost or resource-adequacy runs -- e.g. one per study
  year -- via a new specified-capacity subscenario. In those runs, the
  capacity-expansion run's candidate projects are set up as fixed-capacity
  projects.
* **Base run plus targeted re-run**: a base run over many weather/hydro/
  availability iterations and subproblems, followed by a second run --
  set up with the same temporal structure -- that re-runs *only* the
  conditions in which the base run had unserved energy (via
  :code:`gridpath_run_e2e`'s temporal-structure CSV overwrite
  functionality).

*What data is fed between the runs* (data links) and *when the iteration
stops* (convergence criteria) are both modular and chosen by name in the
configuration. To see the menu of available types::

    gridpath_iterate --list_options

Configurations are stored in the database (the :code:`iterate_configs`
family of tables); a JSON file is the authoring format. Load a
configuration into the database, then run it by name::

    gridpath_iterate --database /PATH/TO/DATABASE --load_config /PATH/TO/CONFIG.json
    gridpath_iterate --database /PATH/TO/DATABASE --config_name MY_LOOP

Passing both flags loads and runs in one call. Use
:code:`--list_configs` to see the configurations in the database and
:code:`--delete_config` to remove one. The number of cycles can be
overridden per run without modifying the stored configuration::

    gridpath_iterate --database /PATH/TO/DATABASE --config_name MY_LOOP --max_cycles 1

Each cycle clones every step's base scenario (a template that is never
run itself) to a new scenario named
:code:`<base_scenario>_<config_name>_c<cycle>`, applies the latest
data-link outputs, and runs it end-to-end. Re-running a configuration
requires :code:`--overwrite`, which deletes the previous run's cloned
scenarios and their results (and, with :code:`--load_config`, replaces a
stored configuration of the same name).

To keep a study's input CSVs in sync with its database, add
:code:`--csv_location /PATH/TO/CSVS` (the directory the database is loaded
from): the subscenarios the data links create are then also written as
input CSVs, and the scenarios the run creates are added to the scenarios CSV
(:code:`--scenarios_csv`; by default :code:`scenarios.csv` in the CSV
directory). With :code:`--overwrite`, what is deleted from the database is
removed from the CSVs as well.

See :code:`gridpath.iterate.run_iterations` for the configuration format
and the full behavior, :code:`gridpath.iterate.data_links` and
:code:`gridpath.iterate.convergence` for how to add new data link and
convergence criterion types, and :code:`gridpath_iterate --help` for all
command-line arguments.

The gridpath_pass_results command
---------------------------------

The :code:`gridpath_pass_results` command does only the "pass" step of
:code:`gridpath_iterate`: it applies one or more data links once, from a
scenario whose results are already in the database to another scenario,
and runs nothing. Use it when the source scenario is already solved -- e.g.
a long capacity-expansion run -- and you want to run the receiving scenario
yourself::

    gridpath_pass_results --database /PATH/TO/DATABASE \
        --from_scenario CAPEX_SCENARIO --to_scenario PRODUCTION_COST_SCENARIO \
        --link project_specified_capacity \
        --params '{"capacity_types": ["gen_new_lin", "stor_new_lin"]}' \
        --link transmission_specified_capacity \
        --new_scenario PRODUCTION_COST_SCENARIO_W_CAPEX_BUILD

Neither scenario is modified. The links create new subscenarios (named
:code:`<name>_from_<source scenario>`; see :code:`--name`), and
:code:`--new_scenario` creates a copy of the receiving scenario that uses
them. Without :code:`--new_scenario`, the command prints the new
subscenario IDs for you to use in a scenario of your own. Each
:code:`--params` belongs to the :code:`--link` before it. For links that
change how the receiving scenario is run rather than its inputs (the
unserved-energy conditions re-run), the command prints the
:code:`gridpath_run_e2e` arguments to use.

To keep a study's input CSVs in sync with its database, add
:code:`--csv_location /PATH/TO/CSVS` (the directory the database is loaded
from). Each new subscenario is then also written as a CSV file where
:code:`gridpath_load_csvs` would load it from, under the same ID, and the
:code:`--new_scenario` is added as a column to the scenarios CSV
(:code:`--scenarios_csv`; by default :code:`scenarios.csv` in the CSV
directory), so that a database rebuilt from the CSVs has the same inputs and
scenario.

To repeat a pass after each new solve of the source, into a fixed set of
scenarios, use :code:`--update_scenario` and :code:`--replace`::

    gridpath_pass_results --database /PATH/TO/DATABASE --csv_location /PATH/TO/CSVS \
        --from_scenario CAPEX_SCENARIO --to_scenario PRODUCTION_COST_2030 \
        --link project_portfolio --params '{"exclude_unbuilt": true}' \
        --link project_specified_capacity \
        --params '{"base_project_specified_capacity_scenario_id": 1, "exclude_unbuilt": true}' \
        --replace \
        --update_scenario PRODUCTION_COST_2030 PRODUCTION_COST_2031 PRODUCTION_COST_2032

:code:`--update_scenario` points the existing scenarios given at the new
subscenarios, in the database and in the scenarios CSV. :code:`--replace`
puts the results in the subscenarios the previous pass of the same
:code:`--name` and source created, keeping their IDs, or creates them the
first time. The :code:`project_portfolio` link gives the receiving scenarios
the source's portfolio with the new-build projects as specified projects;
:code:`exclude_unbuilt` leaves out the ones that were not built. Name the
base subscenario when repeating a pass, as the default is the subscenario
the receiving scenario uses, i.e. that of the previous pass. See
:code:`gridpath.iterate.pass_results` and
:code:`gridpath_pass_results --help`.
