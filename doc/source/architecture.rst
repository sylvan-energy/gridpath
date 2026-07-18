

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


Iterative Multi-Scenario Runs
*****************************

gridpath.iterate.run_iterations
===============================
.. automodule:: gridpath.iterate.run_iterations

gridpath.iterate.data_links
===========================
.. automodule:: gridpath.iterate.data_links

.. automodule:: gridpath.iterate.data_links.project_specified_capacity

.. automodule:: gridpath.iterate.data_links.transmission_specified_capacity

.. automodule:: gridpath.iterate.data_links.unserved_energy_to_temporal

.. automodule:: gridpath.iterate.data_links.unserved_energy_to_temporal_structure_csv

gridpath.iterate.convergence
============================
.. automodule:: gridpath.iterate.convergence

.. automodule:: gridpath.iterate.convergence.project_capacity

.. automodule:: gridpath.iterate.convergence.transmission_capacity

.. automodule:: gridpath.iterate.convergence.unserved_energy

gridpath.iterate.iterate_configs
================================
.. automodule:: gridpath.iterate.iterate_configs


Input Validation
****************

gridpath.validate_inputs
========================
.. automodule:: gridpath.validate_inputs



