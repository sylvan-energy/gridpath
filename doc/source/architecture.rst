

*********************
GridPath Architecture
*********************

This section describes GridPath's modular architecture, i.e. how the modules
are linked and work together (as opposed to their formulation or the
functionality they add).

================
GridPath Modules
================

gridpath.auxiliary.module_list
******************************

.. automodule:: gridpath.auxiliary.module_list
    :members: all_modules_list, optional_modules_list,
        cross_feature_modules_list, determine_modules, load_modules

gridpath.auxiliary.dynamic_components
*************************************
.. automodule:: gridpath.auxiliary.dynamic_components
    :members: DynamicComponents

gridpath.auxiliary.calendar_rows
********************************
.. automodule:: gridpath.auxiliary.calendar_rows
    :members: calendar_row_sql, bt_hrz_calendar_index_sql,
        calendar_join_sql, calendar_rows_sql, calendar_index_cte_sql,
        calendar_hour_sql, timepoints_without_calendar_hour_sql

gridpath.auxiliary.period_wildcards
***********************************
.. automodule:: gridpath.auxiliary.period_wildcards
    :members: period_wildcard_rows_sql, mixed_period_wildcard_series_sql,
        require_period_wildcard_only_rows, subproblem_periods_sql,
        temporal_periods_sql


================
Running GridPath
================

Running a Scenario
******************

gridpath.run_scenario
=====================
.. automodule:: gridpath.run_scenario
    :members: main, parse_arguments, run_scenario, run_optimization_for_subproblem,
        create_problem, solve_problem, create_abstract_model,
        load_scenario_data, create_problem_instance, fix_variables, solve


Database Access
***************

gridpath.get_scenario_inputs
============================
.. automodule:: gridpath.get_scenario_inputs

gridpath.import_scenario_results
================================
.. automodule:: gridpath.import_scenario_results

gridpath.process_results
========================
.. automodule:: gridpath.process_results


Running End-to-End
******************

gridpath.run_end_to_end
=======================
.. automodule:: gridpath.run_end_to_end

gridpath.run_end_to_end_per_draw
================================
.. automodule:: gridpath.run_end_to_end_per_draw

gridpath.run_end_to_end_parallel
================================
.. automodule:: gridpath.run_end_to_end_parallel

gridpath.run_scenario_parallel
==============================
.. automodule:: gridpath.run_scenario_parallel

gridpath.scenario_directory_cleanup
===================================
.. automodule:: gridpath.scenario_directory_cleanup

gridpath.numerics_report
========================
.. automodule:: gridpath.numerics_report

gridpath.auxiliary.units_scaling
================================
.. automodule:: gridpath.auxiliary.units_scaling


Iterative Multi-Scenario Runs
*****************************

gridpath.iterate.run_iterations
===============================
.. automodule:: gridpath.iterate.run_iterations

gridpath.iterate.pass_results
=============================
.. automodule:: gridpath.iterate.pass_results

gridpath.iterate.data_links
===========================
.. automodule:: gridpath.iterate.data_links

.. automodule:: gridpath.iterate.data_links.project_specified_capacity

.. automodule:: gridpath.iterate.data_links.transmission_specified_capacity

.. automodule:: gridpath.iterate.data_links.unserved_energy_to_temporal_structure_csv

gridpath.iterate.convergence
============================
.. automodule:: gridpath.iterate.convergence

.. automodule:: gridpath.iterate.convergence.unserved_energy

gridpath.iterate.iterate_configs
================================
.. automodule:: gridpath.iterate.iterate_configs


Input Validation
****************

gridpath.validate_inputs
========================
.. automodule:: gridpath.validate_inputs



