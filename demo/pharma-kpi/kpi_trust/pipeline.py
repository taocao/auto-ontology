# SPDX-License-Identifier: Apache-2.0
"""The monthly run, end to end, and the checks that repeat it."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

from kpi_trust import engine, narrate, quality, synth, warehouse
from kpi_trust.verify import Verdict, Verifier


@dataclass
class Review:
    run: engine.Run
    accepted: list[Verdict]
    rejected: list[Verdict]
    note: str
    config: dict


def entities(con: duckdb.DuckDBPyConnection) -> set[str]:
    rows = con.execute(
        "SELECT product FROM mdm.product_xref UNION SELECT site FROM mdm.site_xref"
    ).fetchall()
    return {r[0] for r in rows}


def calculate(
    data: dict[str, list[tuple]],
    period: date = synth.PERIOD,
    path: str = ":memory:",
) -> tuple[duckdb.DuckDBPyConnection, engine.Run, dict]:
    config = warehouse.load_config()
    con = warehouse.build(data, path)
    checks = quality.run_checks(con, config["checks"], period)
    text = (warehouse.CONFIG / "kpis.yaml").read_text() + warehouse.canonical_sql()
    run = engine.compute(con, config, checks, period, warehouse.fingerprint(data), text)
    return con, run, config


def review(
    data: dict[str, list[tuple]], use_llm: bool = False, path: str = ":memory:"
) -> tuple[duckdb.DuckDBPyConnection, Review]:
    con, run, config = calculate(data, path=path)
    verifier = Verifier(run, config, entities(con))
    accepted, rejected, note = narrate.write_insights(run, config, verifier, use_llm)
    return con, Review(run, accepted, rejected, note, config)


def replay(con: duckdb.DuckDBPyConnection, run: engine.Run) -> list[str]:
    """Run the SQL stored with every fact again. Returns the ids that differ."""
    bad = []
    for f in run.facts.values():
        if f.sql:
            got = con.execute(f.sql).fetchone()[0]
            if got is None or abs(got - f.value) > 1e-6 * max(1.0, abs(f.value)):
                bad.append(f.id)
    return bad


def save(rv: Review, folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(rv.run.to_json())
    (folder / "insights.json").write_text(
        json.dumps(
            {
                "note": rv.note,
                "accepted": [asdict(v) for v in rv.accepted],
                "rejected": [asdict(v) for v in rv.rejected],
            },
            indent=1,
        )
    )
    return pack_hash(folder)


def pack_hash(folder: Path) -> str:
    h = hashlib.sha256()
    for name in ("run.json", "insights.json"):
        h.update((folder / name).read_bytes())
    return h.hexdigest()


def approval(folder: Path) -> dict | None:
    """The approval, only if it was given for exactly this content."""
    f = folder / "approval.json"
    if not f.exists():
        return None
    a = json.loads(f.read_text())
    return a if a.get("pack_hash") == pack_hash(folder) else None


def approve(folder: Path, name: str, role: str) -> dict:
    a = {
        "name": name,
        "role": role,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pack_hash": pack_hash(folder),
    }
    (folder / "approval.json").write_text(json.dumps(a, indent=1))
    return a


def add_decision(log: Path, run: engine.Run, kpi: str, text: str, owner: str, due: str):
    if kpi not in run.kpis:
        raise ValueError(f"unknown KPI {kpi!r}")
    date.fromisoformat(due)
    value = run.facts.get(f"{kpi}.value")
    row = {
        "period": run.period,
        "run_id": run.run_id,
        "kpi": kpi,
        "decision": text,
        "owner": owner,
        "due": due,
        "value_then": value.display if value else "withheld",
    }
    with log.open("a") as f:
        f.write(json.dumps(row) + "\n")
    return row


def decisions(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
