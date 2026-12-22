# SPDX-License-Identifier: Apache-2.0
"""Data checks. They run before any KPI and decide which KPIs may be shown."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import duckdb

from kpi_trust.synth import month_add


@dataclass(frozen=True)
class CheckResult:
    id: str
    table: str
    kind: str
    passed: bool
    on_fail: str
    detail: str


def _one(con: duckdb.DuckDBPyConnection, sql: str, *args: object) -> object:
    return con.execute(sql, list(args)).fetchone()[0]


def run_checks(
    con: duckdb.DuckDBPyConnection, checks: list[dict], period: date
) -> list[CheckResult]:
    return [_run(con, c, period) for c in checks]


def _run(con: duckdb.DuckDBPyConnection, c: dict, period: date) -> CheckResult:
    table, nxt = c["table"], month_add(period, 1)
    match c["kind"]:
        case "unique":
            bad = _one(
                con,
                f"SELECT count(*) - count(DISTINCT {c['column']}) FROM {table}",
            )
            ok, detail = bad == 0, f"{bad} duplicate or empty {c['column']} values"
        case "mapped":
            bad = _one(
                con,
                f"SELECT count(*) FROM {table} t WHERE NOT EXISTS (SELECT 1 FROM "
                f"{c['to']} x WHERE x.{c['to_column']} = t.{c['column']})",
            )
            ok, detail = bad == 0, f"{bad} rows with no match in {c['to']}"
        case "senders":
            missing = con.execute(
                f"SELECT * FROM ({c['expected']}) EXCEPT SELECT {c['column']} FROM "
                f"{table} WHERE {c['date']} >= ? AND {c['date']} < ?",
                [period, nxt],
            ).fetchall()
            names = ", ".join(sorted(str(r[0]) for r in missing))
            ok = not missing
            detail = f"no rows this month from {names}" if names else "all present"
        case "volume":
            now = _one(
                con,
                f"SELECT count(*) FROM {table} WHERE {c['date']} >= ? AND {c['date']} < ?",
                period,
                nxt,
            )
            usual = (
                _one(
                    con,
                    f"SELECT count(*) FROM {table} WHERE {c['date']} >= ? AND {c['date']} < ?",
                    month_add(period, -6),
                    period,
                )
                / 6
            )
            ok = usual > 0 and 0.6 <= now / usual <= 1.6
            detail = f"{now} rows this month against {usual:.0f} in a usual month"
        case "range":
            bad = _one(con, f"SELECT count(*) FROM {table} WHERE {c['bad']}")
            ok, detail = bad == 0, f"{bad} rows with impossible values"
        case "reconcile":
            bad, n = con.execute(
                "SELECT count(*) FILTER (WHERE abs(r.delivered_units - b.units) > "
                "0.01 * b.units), count(*) FROM cmo.batch_report r "
                "JOIN mdm.batch_xref x ON x.cmo_batch_ref = r.cmo_batch_ref "
                "JOIN sap.batch b ON b.charg = x.charg"
            ).fetchone()
            ok = bad == 0
            detail = f"{bad} of {n} batches differ from SAP by more than 1%"
        case kind:
            raise ValueError(f"unknown check kind {kind!r}")
    return CheckResult(c["id"], table, c["kind"], bool(ok), c["on_fail"], detail)


def gate(kpi: dict, results: list[CheckResult]) -> tuple[str, list[CheckResult]]:
    """``ok``, ``caution`` or ``withhold`` for one KPI, with the failed checks."""
    failed = [r for r in results if not r.passed and r.table in kpi["depends_on"]]
    if any(r.on_fail == "withhold" for r in failed):
        return "withhold", failed
    return ("caution" if failed else "ok"), failed
