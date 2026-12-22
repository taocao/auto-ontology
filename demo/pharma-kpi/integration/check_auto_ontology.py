# SPDX-License-Identifier: Apache-2.0
"""Does Auto-Ontology accept the model, and does Postgres give the same KPIs?

Run from the repository root with the root environment, against a throwaway
Postgres. See integration/run.sh, which sets all of this up.

1. The exported warehouse runs in Postgres, and every KPI matches the DuckDB run.
2. Auto-Ontology's own connector reads the tables and views as a read-only user.
3. Auto-Ontology's own importer accepts the model, twice, without duplicates.
4. Connecting the database afterwards reuses the imported tables.
5. Every KPI definition stored in Auto-Ontology returns the ledger's number.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from sqlalchemy import func, select

from auto_ontology.catalog.ingest import ingest_catalog
from auto_ontology.connectors.postgres import PostgresDatabase
from auto_ontology.dal import schema as s
from auto_ontology.dal.session import store
from auto_ontology.server.model_interchange import service

out, dsn = Path(sys.argv[1]), sys.argv[2]
run = json.loads((out / "2026-11" / "run.json").read_text())


def same(a: float, b: float) -> bool:
    return abs(float(a) - b) <= 1e-6 * max(1.0, abs(b))


with PostgresDatabase(dsn) as db:
    tables = db.get_tables()
    print(f"connector sees {len(tables)} tables and views")
    checked = 0
    for f in run["facts"].values():
        if f["sql"]:
            got = db.execute(f["sql"]).iloc[0, 0]
            assert same(got, f["value"]), (f["id"], got, f["value"])
            checked += 1
    print(f"{checked} facts give the same value in Postgres as in DuckDB")

    text = (out / "auto-ontology-model.yaml").read_text()
    first = service.import_model(text, embed=False)
    again = service.import_model(text, embed=False)
    print("first import:", first["created"])
    assert first["created"]["sql_attributes"] == 15, first
    assert not any(again["created"].values()), again

    ingest_catalog(db)
    total = store().query_read(
        select(func.count().label("n")).select_from(s.catalog_table)
    )
    print(f"after connecting the database: {total[0]['n']} tables in the catalog")
    assert total[0]["n"] == len(tables), "imported tables were duplicated"
    service.import_model(text, embed=False)

    rows = store().query_read(
        select(s.sql_attribute.c.name, s.sql_attribute.c.expression)
    )
    names = {v["meaning"].removesuffix(" this month"): v for v in run["facts"].values()}
    matched = 0
    for row in rows:
        frame = db.execute(
            f"SELECT value FROM ({row['expression']}) q WHERE month = DATE '2026-11-01'"
        )
        fact = names.get(row["name"])
        if fact is None:
            print(f"  {row['name']}: withheld in the review, not compared")
            continue
        assert same(frame.iloc[0, 0], fact["value"]), row["name"]
        matched += 1
    print(f"{matched} KPI definitions served by Auto-Ontology give the ledger's number")

# The other order, database first and model second, is refused rather than
# merged. The README therefore says to import first.
