# Copyright 2016-2023 Blue Marble Analytics LLC. All rights reserved.

"""
**Relevant tables:**

+-------------------------------+----------------------------------------------+
|:code:`scenarios` table column |:code:`load_balance_scenario_id`              |
+-------------------------------+----------------------------------------------+
|:code:`scenario` table feature |N/A                                           |
+-------------------------------+----------------------------------------------+
|:code:`subscenario_` table     |:code:`subscenarios_geography_load_balance`   |
+-------------------------------+----------------------------------------------+
|:code:`input_` tables          |:code:`inputs_geography_load_balance`         |
+-------------------------------+----------------------------------------------+

Register a set of load balance parameters in
:code:`subscenarios_geography_load_balance`. In
:code:`inputs_geography_load_balance`, provide one row per
:code:`load_balance_scenario_id` and :code:`load_zone` with the following
parameters:

* Overgeneration: :code:`allow_overgeneration` and
  :code:`overgeneration_penalty_per_mw`.
* Unserved energy: :code:`allow_unserved_energy`,
  :code:`unserved_energy_penalty_per_mwh` and :code:`unserved_energy_limit_mwh`.
* Unserved load: :code:`max_unserved_load_penalty_per_mw`,
  :code:`max_unserved_load_limit_mw` and :code:`avg_unserved_load_penalty_per_mwa`.
* Export penalty: :code:`export_penalty_cost_per_mwh`.
* Statistics threshold: :code:`unserved_energy_stats_threshold_mw`.

Set both IDs in :code:`scenarios`. GridPath reads only rows for the selected
:code:`load_balance_scenario_id` whose :code:`load_zone` belongs to the
selected :code:`load_zone_scenario_id`. Provide a matching row for every
selected zone. To compare penalties for the same zones, keep the
:code:`load_zone_scenario_id` and select a different
:code:`load_balance_scenario_id`.

.. note:: GridPath v2025.9.0 split these tables. When migrating from
   v2025.8.0, keep the zone list in :code:`inputs_geography_load_zones`
   and move the per-zone parameters to :code:`inputs_geography_load_balance`
   under a new :code:`load_balance_scenario_id`.
"""
