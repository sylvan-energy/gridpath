###################
GridPath RA Toolkit
###################

.. automodule:: ra_toolkit

Using the GridPath RA Toolkit
#############################

RA Toolkit steps run from their own ``gridpath_run_ra_toolkit`` command
and settings CSV — the RA Toolkit counterpart to the GridPath Data
Toolkit's ``gridpath_run_data_toolkit`` (see :doc:`open_data_toolkit`); steps
are resolved from the ``gridpath.ra_toolkit_steps`` entry-point group. The
RA Toolkit works off its own raw data database, separate from the Data
Toolkit's: create it with the ``create_database`` step pointing
``db_schema`` at ``ra_toolkit/raw_data_db_schema.sql``, then load the
RA-related raw data (system load, unit-level variable generation and
availability profiles, hydro conditions, unit availability parameters, and
the user-defined weather bins and unit mappings) with the RA Toolkit's
``load_raw_data`` step before running the steps below.

.. automodule:: ra_toolkit.run_ra_toolkit
.. automodule:: ra_toolkit.load_raw_data

Stored data and per-run input CSVs
==================================

The raw database holds the data that the runs of a study share: load it once
with the ``load_raw_data`` step, and every step reads it from there by
default. A step's ``*_input_csv`` settings (e.g. ``load_profile_input_csv``,
``units_input_csv``, ``outage_params_input_csv``) take the place of the
corresponding tables' contents for that run only: the step reads the CSV,
which has the same columns as the table, instead of the stored rows, and
nothing is written to the database. Use them for data that differs from run
to run, such as each of several load forecasts for the same weather years,
and keep one settings CSV per such run. Data that several steps read, like
the historical profiles, are best stored, so that they are loaded and indexed
once.

The weather bins (``user_defined_weather_bins``) are always read from the
database: the weather draws stored there refer to them, and two steps read
them.

Note that the RA Toolkit steps take their project names from user-provided
mapping tables (e.g. ``raw_data_var_project_units``,
``user_defined_load_zone_units``) rather than from the Data Toolkit's
fleet-selection settings. When combining RA Toolkit inputs with
Data-Toolkit-generated project inputs in one scenario, those mappings must
use the same project and load zone names the Data Toolkit run generated —
including the effects of its aggregation and load-zone-level settings.

***************
Temporal Inputs
***************

.. automodule:: ra_toolkit.temporal.create_monte_carlo_weather_draws
.. automodule:: ra_toolkit.temporal.create_temporal_scenarios

***********
Load Inputs
***********

.. automodule:: ra_toolkit.load.create_sync_load_input_csvs
.. automodule:: ra_toolkit.load.create_monte_carlo_load_input_csvs

**************
Project Inputs
**************

.. automodule:: ra_toolkit.project.stochastic
.. automodule:: ra_toolkit.project.opchar.var_profiles.create_sync_var_gen_input_csvs
.. automodule:: ra_toolkit.project.opchar.var_profiles.create_monte_carlo_var_gen_input_csvs
.. automodule:: ra_toolkit.project.availability.weather_derates.create_sync_gen_weather_derate_input_csvs
.. automodule:: ra_toolkit.project.availability.weather_derates.create_monte_carlo_gen_weather_derate_input_csvs
.. automodule:: ra_toolkit.project.availability.outages.create_availability_iteration_input_csvs
.. automodule:: ra_toolkit.project.opchar.hydro.create_hydro_iteration_input_csvs
