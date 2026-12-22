# SPDX-License-Identifier: Apache-2.0
"""Hand the ontology and the KPI definitions to Auto-Ontology.

Writes an Auto-Ontology model document: the ``onto`` views as tables, one term
per business concept, and each KPI as a reviewed SQL attribute. Auto-Ontology
then serves the same definitions to people and agents over its UI, API and MCP.
"""

from __future__ import annotations

import duckdb

DATABASE = "techops"
# View -> (term, description)
TERMS = {
    "batch": ("Batch", "A finished batch with its quality decision."),
    "batch_cost": ("Batch Cost", "Standard and actual conversion cost of a batch."),
    "order_line": ("Customer Order Line", "A customer order line and its delivery."),
    "demand": ("Demand", "Forecast and actual monthly demand."),
    "stock": ("Stock", "Month-end unrestricted stock and write-offs."),
    "deviation": ("Deviation", "A departure from procedure, raised on a batch."),
    "lab_oos": ("Out-of-Specification Result", "A laboratory result outside limits."),
    "open_capa": ("Open CAPA", "A corrective action open at a month end."),
    "complaint": ("Product Complaint", "Complaints and units sent, per month."),
    "external_delivery": (
        "External Delivery",
        "A batch delivered by an external manufacturer.",
    ),
}
# The interchange format writes SQL types the way the catalog stores them.
PG_TYPES = {"VARCHAR": "text", "DOUBLE": "double precision", "HUGEINT": "numeric"}


def model_document(con: duckdb.DuckDBPyConnection, config: dict) -> dict:
    cols = con.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'onto' ORDER BY table_name, ordinal_position"
    ).fetchall()
    by_view: dict[str, list[tuple[str, str]]] = {}
    for table, column, kind in cols:
        by_view.setdefault(table, []).append((column, kind))
    if by_view.keys() != TERMS.keys():
        raise ValueError(f"views without a term: {by_view.keys() ^ TERMS.keys()}")

    tables, terms = [], []
    for view, (term, description) in TERMS.items():
        tables.append(
            {
                "id": f"techops.onto.{view}",
                "name": view,
                "description": description,
                "type": "view",
                "columns": [
                    {
                        "id": f"techops.onto.{view}.{c}",
                        "name": c,
                        "type": PG_TYPES.get(t, t.lower()),
                    }
                    for c, t in by_view[view]
                ],
            }
        )
        terms.append(
            {
                "id": f"term.{view}",
                "name": term,
                "description": description,
                "represents": [f"techops.onto.{view}"],
                "columns_attributes": [
                    {
                        "id": f"attr.{view}.{c}",
                        "name": c.replace("_", " "),
                        "column_id": f"techops.onto.{view}.{c}",
                    }
                    for c, _ in by_view[view]
                ],
            }
        )
    metrics = [
        {
            "id": f"kpi.{k['id']}",
            "name": k["name"],
            "description": (
                f"{k['definition']} Unit: {k['unit']}. Better when {k['better']}. "
                f"Owner: {k['owner']}. Definition {config['version']}, {config['status']}."
            ),
            "sql": (
                f"SELECT month, {k['scale']}.0 * sum({k['num']}) / sum({k['den']}) "
                f"AS value FROM {k['fact']} GROUP BY month"
                if k.get("window", 1) == 1
                else _rolling_sql(k)
            ),
            "term_id": f"term.{k['fact'].split('.')[1]}",
        }
        for k in config["kpis"]
    ]
    return {
        "data_layer": {
            "databases": [
                {
                    "id": "techops",
                    "dialect": "postgres",
                    "schemas": [
                        {
                            "id": "techops.onto",
                            "name": "onto",
                            "database_name": DATABASE,
                            "tables": tables,
                        }
                    ],
                }
            ]
        },
        "semantic_layer": {"terms": terms, "sql_attributes": {"manual": metrics}},
    }


def _rolling_sql(k: dict) -> str:
    # RANGE, not ROWS: a month with no events has no row, and ROWS would then
    # reach back too far.
    return (
        f"SELECT m.month, {k['scale']}.0 * sum(m.num) OVER w / sum(m.den) OVER w AS value "
        f"FROM (SELECT month, sum({k['num']}) AS num, sum({k['den']}) AS den "
        f"FROM {k['fact']} GROUP BY month) m "
        f"WINDOW w AS (ORDER BY m.month RANGE BETWEEN "
        f"INTERVAL '{k['window'] - 1} months' PRECEDING "
        "AND CURRENT ROW)"
    )
