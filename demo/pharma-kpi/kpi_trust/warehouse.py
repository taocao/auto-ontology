# SPDX-License-Identifier: Apache-2.0
"""Load raw tables into DuckDB, build the ontology views, export to Postgres."""

from __future__ import annotations

import hashlib
from datetime import date
from importlib.resources import files
from pathlib import Path

import duckdb
import yaml

from kpi_trust.synth import TABLES

CONFIG = files("kpi_trust") / "config"


def load_config() -> dict:
    return yaml.safe_load((CONFIG / "kpis.yaml").read_text())


def canonical_sql() -> str:
    return (CONFIG / "canonical.sql").read_text()


def _ddl() -> list[str]:
    out = [f"CREATE SCHEMA {s}" for s in dict.fromkeys(t.split(".")[0] for t in TABLES)]
    for table, (_, cols) in TABLES.items():
        body = ", ".join(f"{c} {ty}" for c, ty, _ in cols)
        out.append(f"CREATE TABLE {table} ({body})")
    return [*out, "CREATE SCHEMA onto"]


def build(
    data: dict[str, list[tuple]], path: str = ":memory:"
) -> duckdb.DuckDBPyConnection:
    if path != ":memory:":
        Path(path).unlink(missing_ok=True)
    con = duckdb.connect(path)
    for stmt in _ddl():
        con.execute(stmt)
    for table, rows in data.items():
        if rows:
            marks = ", ".join("?" * len(TABLES[table][1]))
            # One multi-row insert per chunk; executemany is slow in DuckDB.
            for i in range(0, len(rows), 500):
                chunk = rows[i : i + 500]
                con.execute(
                    f"INSERT INTO {table} VALUES "
                    + ", ".join([f"({marks})"] * len(chunk)),
                    [v for r in chunk for v in r],
                )
    con.execute(canonical_sql())
    return con


def fingerprint(data: dict[str, list[tuple]]) -> str:
    """Hash of every input row, independent of row order."""
    h = hashlib.sha256()
    for table in sorted(data):
        h.update(table.encode())
        for row in sorted(repr(r) for r in data[table]):
            h.update(row.encode())
    return h.hexdigest()


def _literal(v: object) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, date):
        return f"DATE '{v.isoformat()}'"
    return "'" + str(v).replace("'", "''") + "'"


def postgres_script(data: dict[str, list[tuple]]) -> str:
    """The same database as a SQL script, for Auto-Ontology to connect to."""
    out = ["BEGIN;", *(s + ";" for s in _ddl())]
    for table, (comment, cols) in TABLES.items():
        out.append(f"COMMENT ON TABLE {table} IS {_literal(comment)};")
        out += [
            f"COMMENT ON COLUMN {table}.{c} IS {_literal(text)};" for c, _, text in cols
        ]
        rows = data[table]
        for i in range(0, len(rows), 500):
            values = ",\n".join(
                "(" + ", ".join(map(_literal, r)) + ")" for r in rows[i : i + 500]
            )
            out.append(f"INSERT INTO {table} VALUES\n{values};")
    out += [
        canonical_sql(),
        "CREATE ROLE kpi_reader LOGIN PASSWORD 'demo-only';",
        *(
            f"GRANT USAGE ON SCHEMA {s} TO kpi_reader; "
            f"GRANT SELECT ON ALL TABLES IN SCHEMA {s} TO kpi_reader;"
            for s in ("sap", "veeva", "cmo", "mdm", "onto")
        ),
        "COMMIT;",
    ]
    return "\n".join(out) + "\n"
