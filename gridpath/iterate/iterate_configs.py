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
Database storage for *gridpath_iterate* configurations.

Configurations live in four database tables (iterate_configs,
iterate_config_steps, iterate_config_data_links,
iterate_config_convergence_criteria); JSON files are the authoring format
and are loaded into the database with *gridpath_iterate --load_config*.
This module holds the table DDL (mirrored in db/db_schema.sql for freshly
created databases; here as CREATE TABLE IF NOT EXISTS so pre-existing
databases get the tables on first use -- keep the two in sync), the JSON
<-> database round-trip, and the config list/delete helpers.

Type-specific data link and convergence criterion *params* are stored as
JSON strings, since each plugin type defines its own parameters; the
*e2e_arguments* columns hold JSON arrays of command-line arguments.
"""

import json

# Mirrored in db/db_schema.sql -- keep in sync
ITERATE_CONFIG_TABLES_DDL = """
CREATE TABLE IF NOT EXISTS iterate_configs
(
    iterate_config_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    VARCHAR(64) UNIQUE,
    description             VARCHAR(256),
    max_cycles              INTEGER DEFAULT 5,
    convergence_require_all INTEGER DEFAULT 1,
    e2e_arguments           VARCHAR(512)
);

CREATE TABLE IF NOT EXISTS iterate_config_steps
(
    iterate_config_id INTEGER,
    step_order        INTEGER     NOT NULL,
    step              VARCHAR(64) NOT NULL,
    base_scenario     VARCHAR(64) NOT NULL,
    e2e_arguments     VARCHAR(512),
    PRIMARY KEY (iterate_config_id, step),
    UNIQUE (iterate_config_id, step_order),
    FOREIGN KEY (iterate_config_id) REFERENCES iterate_configs
        (iterate_config_id)
);

CREATE TABLE IF NOT EXISTS iterate_config_data_links
(
    iterate_config_id INTEGER,
    from_step         VARCHAR(64) NOT NULL,
    data_link_order   INTEGER     NOT NULL,
    data_link_type    VARCHAR(64) NOT NULL,
    to_step           VARCHAR(64) NOT NULL,
    params            VARCHAR(1024),
    PRIMARY KEY (iterate_config_id, from_step, data_link_order),
    FOREIGN KEY (iterate_config_id, from_step) REFERENCES
        iterate_config_steps (iterate_config_id, step)
);

CREATE TABLE IF NOT EXISTS iterate_config_convergence_criteria
(
    iterate_config_id INTEGER,
    criterion_order   INTEGER     NOT NULL,
    criterion_type    VARCHAR(64) NOT NULL,
    step              VARCHAR(64) NOT NULL,
    params            VARCHAR(1024),
    PRIMARY KEY (iterate_config_id, criterion_order),
    FOREIGN KEY (iterate_config_id, step) REFERENCES
        iterate_config_steps (iterate_config_id, step)
);
"""


def create_iterate_config_tables_if_not_exist(conn):
    """
    Create the iterate-config tables if the database predates them (they
    are part of db_schema.sql, so freshly created databases already have
    them).
    """
    conn.executescript(ITERATE_CONFIG_TABLES_DDL)
    conn.commit()


def get_iterate_config_id(conn, config_name):
    """
    :return: the iterate_config_id for the named config, or None
    """
    row = conn.execute(
        "SELECT iterate_config_id FROM iterate_configs WHERE name = ?;",
        (config_name,),
    ).fetchone()

    return None if row is None else row[0]


def delete_config_from_db(conn, config_name):
    """
    Delete the named config from all iterate-config tables. Raises if the
    config does not exist. Scenarios and subscenarios created by runs of
    the config are not touched.
    """
    iterate_config_id = get_iterate_config_id(conn=conn, config_name=config_name)
    if iterate_config_id is None:
        raise ValueError(
            "No iterate config named '{}' in the database.".format(config_name)
        )

    c = conn.cursor()
    for table in [
        "iterate_config_convergence_criteria",
        "iterate_config_data_links",
        "iterate_config_steps",
        "iterate_configs",
    ]:
        c.execute(
            "DELETE FROM {} WHERE iterate_config_id = ?;".format(table),
            (iterate_config_id,),
        )
    conn.commit()


def load_config_into_db(conn, config, overwrite=False):
    """
    :param conn: the database connection object
    :param config: the configuration dictionary (parsed JSON, with the
        defaults already applied -- see run_iterations.load_config)
    :param overwrite: boolean; replace an existing config with the same name
    :return: the config's name

    Write a configuration dictionary to the iterate-config tables.
    """
    config_name = config["run_name"]

    if get_iterate_config_id(conn=conn, config_name=config_name) is not None:
        if overwrite:
            delete_config_from_db(conn=conn, config_name=config_name)
        else:
            raise ValueError(
                "An iterate config named '{}' already exists in the "
                "database. Use --overwrite to replace it.".format(config_name)
            )

    c = conn.cursor()
    c.execute(
        """
        INSERT INTO iterate_configs
        (name, description, max_cycles, convergence_require_all,
         e2e_arguments)
        VALUES (?, ?, ?, ?, ?);
        """,
        (
            config_name,
            config.get("description"),
            config["max_cycles"],
            1 if config["convergence"]["require_all"] else 0,
            json.dumps(config["e2e_arguments"]),
        ),
    )
    iterate_config_id = c.lastrowid

    for step_order, step in enumerate(config["steps"], start=1):
        c.execute(
            """
            INSERT INTO iterate_config_steps
            (iterate_config_id, step_order, step, base_scenario,
             e2e_arguments)
            VALUES (?, ?, ?, ?, ?);
            """,
            (
                iterate_config_id,
                step_order,
                step["name"],
                step["base_scenario"],
                (
                    json.dumps(step["e2e_arguments"])
                    if step.get("e2e_arguments")
                    else None
                ),
            ),
        )
        # A data link with a list of target steps is stored as one row per
        # target, in the order given
        expanded_data_links = [
            dict(data_link, to_step=to_step)
            for data_link in step.get("data_links", [])
            for to_step in (
                data_link["to_step"]
                if isinstance(data_link["to_step"], list)
                else [data_link["to_step"]]
            )
        ]
        for data_link_order, data_link in enumerate(expanded_data_links, start=1):
            c.execute(
                """
                INSERT INTO iterate_config_data_links
                (iterate_config_id, from_step, data_link_order,
                 data_link_type, to_step, params)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    iterate_config_id,
                    step["name"],
                    data_link_order,
                    data_link["type"],
                    data_link["to_step"],
                    (
                        json.dumps(data_link["params"])
                        if data_link.get("params")
                        else None
                    ),
                ),
            )

    for criterion_order, criterion in enumerate(
        config["convergence"]["criteria"], start=1
    ):
        c.execute(
            """
            INSERT INTO iterate_config_convergence_criteria
            (iterate_config_id, criterion_order, criterion_type, step,
             params)
            VALUES (?, ?, ?, ?, ?);
            """,
            (
                iterate_config_id,
                criterion_order,
                criterion["type"],
                criterion["step"],
                json.dumps(criterion["params"]) if criterion.get("params") else None,
            ),
        )

    conn.commit()

    return config_name


def read_config_from_db(conn, config_name):
    """
    :param conn: the database connection object
    :param config_name: str
    :return: the configuration dictionary, in the same shape load_config
        produces from a JSON file

    Read a configuration from the iterate-config tables.
    """
    c = conn.cursor()

    config_row = c.execute(
        """
        SELECT iterate_config_id, max_cycles, convergence_require_all,
            e2e_arguments
        FROM iterate_configs WHERE name = ?;
        """,
        (config_name,),
    ).fetchone()
    if config_row is None:
        available = [
            row[0]
            for row in c.execute("SELECT name FROM iterate_configs ORDER BY name;")
        ]
        raise ValueError(
            "No iterate config named '{}' in the database. Available "
            "configs: {}. Load one from a JSON file with "
            "--load_config.".format(config_name, available if available else "none")
        )
    iterate_config_id, max_cycles, require_all, e2e_arguments = config_row

    config = {
        "run_name": config_name,
        "max_cycles": max_cycles,
        "e2e_arguments": json.loads(e2e_arguments) if e2e_arguments else [],
        "steps": [],
        "convergence": {
            "require_all": bool(require_all),
            "criteria": [],
        },
    }

    for step, base_scenario, step_e2e_arguments in c.execute(
        """
        SELECT step, base_scenario, e2e_arguments
        FROM iterate_config_steps
        WHERE iterate_config_id = ?
        ORDER BY step_order;
        """,
        (iterate_config_id,),
    ).fetchall():
        config["steps"].append(
            {
                "name": step,
                "base_scenario": base_scenario,
                "e2e_arguments": (
                    json.loads(step_e2e_arguments) if step_e2e_arguments else []
                ),
                "data_links": [
                    {
                        "type": data_link_type,
                        "to_step": to_step,
                        "params": json.loads(params) if params else {},
                    }
                    for data_link_type, to_step, params in c.execute(
                        """
                        SELECT data_link_type, to_step, params
                        FROM iterate_config_data_links
                        WHERE iterate_config_id = ? AND from_step = ?
                        ORDER BY data_link_order;
                        """,
                        (iterate_config_id, step),
                    ).fetchall()
                ],
            }
        )

    for criterion_type, step, params in c.execute(
        """
        SELECT criterion_type, step, params
        FROM iterate_config_convergence_criteria
        WHERE iterate_config_id = ?
        ORDER BY criterion_order;
        """,
        (iterate_config_id,),
    ).fetchall():
        config["convergence"]["criteria"].append(
            {
                "type": criterion_type,
                "step": step,
                "params": json.loads(params) if params else {},
            }
        )

    return config


def list_configs_in_db(conn):
    """
    Print the iterate configs in the database with their steps.
    """
    c = conn.cursor()
    configs = c.execute(
        "SELECT iterate_config_id, name, description, max_cycles "
        "FROM iterate_configs ORDER BY name;"
    ).fetchall()

    if not configs:
        print(
            "No iterate configs in the database. Load one from a JSON file "
            "with --load_config."
        )
        return

    print("Iterate configs in the database:")
    for iterate_config_id, name, description, max_cycles in configs:
        print(
            "\n  * {} (max_cycles {}){}".format(
                name, max_cycles, ": {}".format(description) if description else ""
            )
        )
        for step, base_scenario in c.execute(
            "SELECT step, base_scenario FROM iterate_config_steps "
            "WHERE iterate_config_id = ? ORDER BY step_order;",
            (iterate_config_id,),
        ).fetchall():
            print("      step '{}' (base scenario '{}')".format(step, base_scenario))
