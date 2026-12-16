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


.. _problem-scaling-section-ref:

Problem Scaling
===============

GridPath's inputs are in MW and MWh, dollars, MMBtu and tonnes of CO2, so a
problem can have numbers that are many orders of magnitude apart: e.g.,
capital costs of millions of dollars per MW and penalties of billions of
dollars in the objective function next to constraint coefficients close to 1.
Solvers are slower and less reliable on such problems. There are three tools
for dealing with this, to be tried in this order.

Checking the numerics of a problem
----------------------------------

The :code:`gridpath_numerics_report` command builds the problems of a
scenario from its input files, without solving them, and reports the ranges
of the constraint matrix coefficients, the objective function coefficients,
the right-hand sides and the variable bounds, along with the constraints and
variables that the smallest and largest values come from::

    gridpath_numerics_report --scenario SCENARIO_NAME
    --scenario_location /PATH/TO/SCENARIO

As a rule of thumb, ranges of more than about six orders of magnitude are
worth a look. Very large penalty costs (e.g., for unserved energy) are a
common cause and are often larger than they need to be.

Scaling options of the solver
-----------------------------

Solvers scale the problem internally, and some let the user scale the
objective function and the bounds on top of that. This does not change the
GridPath inputs or results, so try it first. With HiGHS, the
:code:`user_objective_scale` and :code:`user_bound_scale` options multiply the
objective function and the right-hand sides and bounds by 2 to the power of
the option's value; e.g., a :code:`user_objective_scale` of -20 is close to
expressing all costs in millions of dollars. The options are given like any
other solver option, in the scenario's solver options
(:code:`inputs_options_solver` table). In our tests on a multi-period
capacity-expansion problem, an objective scale between -8 and -20 reduced the
number of simplex iterations by about as much as rescaling the inputs did,
while a bound scale did not help.

Units scaling
-------------

If the solver's own options are not enough, GridPath can write the scenario's
inputs in units other than the native ones, e.g., in GW and millions of
dollars, so that the problem the solver gets is in those units. The scale is
part of the scenario definition: select a :code:`units_scaling_options_id`
for the scenario and give a scale factor for one or more of the scaling
metrics in the :code:`inputs_options_units_scaling` table:

+-------------------+-------------------------------------------------------+
| Metric            | What it scales                                        |
+===================+=======================================================+
| :code:`power`     | Power and energy (MW, MWh, MWs). Time is never        |
|                   | rescaled, so power and energy share a scale factor.   |
+-------------------+-------------------------------------------------------+
| :code:`cost`      | Costs and revenues (dollars).                         |
+-------------------+-------------------------------------------------------+
| :code:`fuel`      | Fuel energy (MMBtu or the fuel unit).                 |
+-------------------+-------------------------------------------------------+
| :code:`emissions` | Carbon emissions and carbon credits (tonnes of CO2).  |
+-------------------+-------------------------------------------------------+
| :code:`water`     | Water volume (and flows, which are volume per         |
|                   | second).                                              |
+-------------------+-------------------------------------------------------+

A scale factor of 1000 for :code:`power` means the problem is solved in units
of 1000 MW. Metrics that are not given a factor are left in native units. A
quantity is rescaled according to its unit, e.g., a heat rate in MMBtu per
MWh by the :code:`fuel` and :code:`power` factors, so scaling
:code:`power` without scaling :code:`fuel` by a similar factor makes the heat
rate coefficients larger; :code:`gridpath_numerics_report` shows the effect of
a choice of factors on the scaled problem.

Nothing about the scaling is hidden inside the solve:

#. :code:`gridpath_get_inputs` (and :code:`gridpath_run_e2e`) write the input
   .tab files in the scaled units and write the scale factors to a
   :code:`units_scaling.csv` file next to each :code:`inputs` directory (i.e.,
   in the scenario directory if the scenario is a single problem). With the
   :code:`--keep_native_inputs` option, the native-units files are also kept,
   in an :code:`inputs_native` directory next to each :code:`inputs`
   directory, so that the two can be compared.
#. The problem is built from the .tab files as usual, so the problem files
   and the solver log are in the scaled units too.
#. When the results of a problem that has a :code:`units_scaling.csv` file
   are saved, the results CSV files and the objective function value are
   converted back to native units. The results that are
   imported into the database are therefore always in native units and can be
   compared directly with those of an unscaled scenario.

How a column is rescaled is determined by the units registry
(:code:`gridpath/auxiliary/units_registry.csv`), which gives the unit of
every column of every input and results file as a product of powers of the
scaling metrics. Because a wrong or missing unit would silently change the
problem that is solved, GridPath refuses to scale a scenario, with an error
that names the file or column, if

* an input file, a results file or one of their columns is not in the
  registry; or
* an input column has values to rescale but its unit has not been *verified*:
  the registry scan (:code:`tests/scan_units_scaling.py`) builds every example
  problem in native and in scaled units and checks that the scaled problem is
  an exact rescaling of the native one, and a column's unit is only verified
  if the column's values make it into one of those problems.

Functionality that is not in the registry yet can be added by adding its
columns to the registry and an example that uses them. Results columns whose
unit could not be verified by comparing the examples' results in native and
in scaled units (those that are zero or empty in all the examples) are
converted with the unit in the registry, with a warning.

Other things to be aware of:

* The unit of a generic policy requirement depends on what contributes to
  the policy: it is taken to be an emissions unit if projects contribute
  their emissions or transmission lines or markets their import emissions,
  and a power/energy unit otherwise. A policy with contributions of both
  kinds cannot be rescaled.
* Scale factors that are powers of 10 change the last digits of the inputs
  (0.1 is not a binary fraction), so solutions of a scaled and an unscaled
  scenario can differ within the solver's tolerances; where the problem has
  several optimal solutions, the solver may return a different one.
* The pass-through inputs that a stage writes for the next stage are in the
  scaled units, like the other inputs.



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
:code:`gridpath_run_e2e` arguments to use. See
:code:`gridpath.iterate.pass_results` and
:code:`gridpath_pass_results --help`.
