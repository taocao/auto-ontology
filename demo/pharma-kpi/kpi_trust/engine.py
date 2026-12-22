# SPDX-License-Identifier: Apache-2.0
"""Compute KPIs, signals and drivers, and write them to an evidence ledger.

No language model is involved here. Each fact in the ledger has an id, a display
string and, for measured values, the SQL that reproduces it.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from dataclasses import asdict, dataclass, field
from datetime import date

import duckdb

from kpi_trust.quality import CheckResult, gate
from kpi_trust.synth import FIRST, month_add

DIMS = ("product", "site")
HISTORY = 30
EARLIER = 6  # months in the comparison period, ending 6 months before
HORIZON = 2


@dataclass(frozen=True)
class Fact:
    id: str
    kpi: str
    kind: str  # value | target | previous | change | driver | forecast
    value: float
    display: str
    meaning: str
    entity: str | None = None
    direction: str | None = None  # better | worse | flat
    n: float | None = None
    sql: str | None = None


@dataclass
class KpiResult:
    id: str
    gate: str
    gate_reasons: list[str]
    status: str  # green | amber | red | withheld
    unusual: bool = False  # outside its usual range, on the bad side
    warning: bool = False
    worst: str | None = None  # the entity that decided the status, if one did
    history: list[tuple[str, float]] = field(default_factory=list)
    forecast_note: str = ""


@dataclass
class Run:
    period: str
    run_id: str
    config_version: str
    data_hash: str
    config_hash: str
    kpis: dict[str, KpiResult]
    facts: dict[str, Fact]
    checks: list[CheckResult]

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=1, sort_keys=True, default=str)


def fmt(value: float, unit: str, signed: bool = False) -> str:
    s = f"{value:+.1f}" if signed else f"{value:.1f}"
    if unit == "%":
        return s + (" points" if signed else "%")
    return f"{s} {unit}"


def value_sql(
    kpi: dict, period: date, entity: tuple[str, str] | None = None, window: int = 0
) -> str:
    """SQL returning one number: the KPI for a month, optionally one entity."""
    start = month_add(period, 1 - (window or kpi.get("window", 1)))
    where = f"month >= DATE '{start}' AND month <= DATE '{period}'"
    if entity:
        name = entity[1].replace("'", "''")
        where += f" AND {entity[0]} = '{name}'"
    return (
        f"SELECT {kpi['scale']}.0 * sum({kpi['num']}) / sum({kpi['den']}) AS value, "
        f"sum({kpi['den']}) AS denominator FROM {kpi['fact']} WHERE {where}"
    )


def _monthly(con: duckdb.DuckDBPyConnection, kpi: dict, dim: str | None) -> dict:
    """{(month, entity): (num, den)}"""
    d = dim or "NULL"
    rows = con.execute(
        f"SELECT month, {d}, sum({kpi['num']}), sum({kpi['den']}) "
        f"FROM {kpi['fact']} GROUP BY 1, 2"
    ).fetchall()
    # Rounded because parallel sums differ in the last digits from run to run, and
    # a rerun must give the identical ledger.
    return {
        (m, e): (round(float(a or 0), 6), round(float(b or 0), 6))
        for m, e, a, b in rows
    }


def _pool(cells: dict, entity: str | None, end: date, n: int) -> tuple[float, float]:
    got = [cells.get((month_add(end, -i), entity), (0.0, 0.0)) for i in range(n)]
    return sum(g[0] for g in got), sum(g[1] for g in got)


def status_of(kpi: dict, v: float) -> str:
    sign = 1 if kpi["better"] == "higher" else -1
    if sign * v < sign * kpi["red"]:
        return "red"
    return "green" if sign * v >= sign * kpi["target"] else "amber"


def _direction(kpi: dict, delta: float, dead_band: float) -> str:
    if abs(delta) <= dead_band:
        return "flat"
    return "better" if (delta > 0) == (kpi["better"] == "higher") else "worse"


def theil_sen(ys: list[float]) -> tuple[float, float]:
    slopes = [
        (ys[j] - ys[i]) / (j - i) for i in range(len(ys)) for j in range(i + 1, len(ys))
    ]
    slope = statistics.median(slopes)
    level = statistics.median(y - slope * i for i, y in enumerate(ys))
    return slope, level


def project(ys: list[float], horizon: int, fit: int = 6) -> float:
    tail = ys[-fit:]
    slope, level = theil_sen(tail)
    return level + slope * (len(tail) - 1 + horizon)


def backtest(ys: list[float], horizon: int, origins: int = 8) -> tuple[float, float]:
    """Mean absolute error of the trend, and of assuming nothing changes."""
    model, naive = [], []
    for end in range(len(ys) - horizon - origins + 1, len(ys) - horizon + 1):
        if end < 6:
            continue
        actual = ys[end + horizon - 1]
        model.append(abs(project(ys[:end], horizon) - actual))
        naive.append(abs(ys[end - 1] - actual))
    if len(model) < 5:
        return float("inf"), 0.0
    return statistics.fmean(model), statistics.fmean(naive)


def drivers(
    now: dict[str, tuple[float, float]], before: dict[str, tuple[float, float]]
) -> dict[str, float]:
    """Split a change in a ratio across entities. The parts add up exactly.

    An entity contributes its share of volume times its gap to the previous
    total, now minus before, so both a worse entity and a shift of volume
    towards a weak entity are counted.
    """
    den1 = sum(d for _, d in now.values())
    n0, den0 = (sum(x[i] for x in before.values()) for i in (0, 1))
    if not den1 or not den0:
        return {}
    r0 = n0 / den0
    out = {}
    for e in now.keys() | before.keys():
        a1, d1 = now.get(e, (0.0, 0.0))
        a0, d0 = before.get(e, (0.0, 0.0))
        out[e] = (a1 - r0 * d1) / den1 - (a0 - r0 * d0) / den0
    return out


def compute(
    con: duckdb.DuckDBPyConnection,
    config: dict,
    checks: list[CheckResult],
    period: date,
    data_hash: str,
    config_text: str,
) -> Run:
    kpis: dict[str, KpiResult] = {}
    facts: dict[str, Fact] = {}
    for kpi in config["kpis"]:
        state, failed = gate(kpi, checks)
        reasons = [f"{r.id} {r.table}: {r.detail}" for r in failed]
        if state == "withhold":
            kpis[kpi["id"]] = KpiResult(kpi["id"], state, reasons, "withheld")
            continue
        result, found = _one_kpi(con, kpi, period)
        result.gate, result.gate_reasons = state, reasons
        kpis[kpi["id"]] = result
        facts |= {f.id: f for f in found}
    config_hash = hashlib.sha256(config_text.encode()).hexdigest()
    run = Run(
        period=f"{period:%Y-%m}",
        run_id="",
        config_version=str(config["version"]),
        data_hash=data_hash,
        config_hash=config_hash,
        kpis=kpis,
        facts=facts,
        checks=checks,
    )
    run.run_id = hashlib.sha256(run.to_json().encode()).hexdigest()[:12]
    return run


def _one_kpi(
    con: duckdb.DuckDBPyConnection, kpi: dict, period: date
) -> tuple[KpiResult, list[Fact]]:
    k, unit, scale = kpi["id"], kpi["unit"], kpi["scale"]
    window = kpi.get("window", 1)
    total = _monthly(con, kpi, None)

    def rate(cells: dict, entity: str | None, end: date, n: int) -> float | None:
        a, b = _pool(cells, entity, end, n)
        return scale * a / b if b else None

    months = [month_add(period, -i) for i in range(HISTORY - 1, -1, -1)]
    history = [(m, rate(total, None, m, window)) for m in months]
    ys = [v for _, v in history if v is not None]
    value = history[-1][1]
    if value is None:
        raise ValueError(f"{k}: no data for {period}; add a data check for it")

    out = [
        Fact(
            f"{k}.value",
            k,
            "value",
            value,
            fmt(value, unit),
            f"{kpi['name']} this month",
            n=_pool(total, None, period, window)[1],
            sql=value_sql(kpi, period),
        ),
        Fact(
            f"{k}.target",
            k,
            "target",
            kpi["target"],
            fmt(kpi["target"], unit),
            f"Target for {kpi['name']}",
        ),
    ]
    res = KpiResult(k, "ok", [], status_of(kpi, value))
    res.history = [(f"{m:%Y-%m}", v) for m, v in history if v is not None]

    # Compare with the earlier half-year (6 to 11 months ago). A comparison with
    # last month goes quiet as soon as a problem has lasted a few months.
    prev_end = month_add(period, -6)
    prev = rate(total, None, prev_end, EARLIER)
    delta = value - prev
    baseline = ys[:-6]
    steps = [abs(b - a) for a, b in zip(baseline, baseline[1:])]
    # Control limits. A rolling window moves smoothly, so its month-to-month
    # steps understate the spread; use whichever limit is wider.
    limit = max(2.66 * statistics.fmean(steps), 3 * statistics.stdev(baseline))
    sign = 1 if kpi["better"] == "higher" else -1
    res.unusual = sign * (statistics.fmean(baseline) - value) > limit
    # Call it a change only if no past change of the same kind was as large.
    past = []
    for m in months[:-6]:
        then = rate(total, None, m, window)
        earlier = month_add(m, -6)
        if month_add(earlier, 1 - EARLIER) >= FIRST and then is not None:
            past.append(abs(then - rate(total, None, earlier, EARLIER)))
    usual = max(past)
    direction = _direction(kpi, delta, usual)
    out += [
        Fact(
            f"{k}.previous",
            k,
            "previous",
            prev,
            fmt(prev, unit),
            f"{kpi['name']} in the earlier half-year (6 to 11 months ago)",
            sql=value_sql(kpi, prev_end, window=EARLIER),
        ),
        Fact(
            f"{k}.change",
            k,
            "change",
            delta,
            fmt(delta, unit, signed=True),
            f"Change in {kpi['name']} against the earlier half-year",
            direction=direction,
        ),
    ]

    for dim in DIMS:
        cells = _monthly(con, kpi, dim)
        entities = sorted({e for _, e in cells if e})
        if not entities:
            continue
        now = {e: _pool(cells, e, period, window) for e in entities}
        before = {e: _pool(cells, e, prev_end, EARLIER) for e in entities}
        split = drivers(now, before)
        for e in entities:
            if now[e][1]:
                v = scale * now[e][0] / now[e][1]
                out.append(
                    Fact(
                        f"{k}.{dim}.{e}",
                        k,
                        "value",
                        v,
                        fmt(v, unit),
                        f"{kpi['name']} for {dim} {e}",
                        entity=e,
                        n=now[e][1],
                        sql=value_sql(kpi, period, (dim, e)),
                    )
                )
            if direction == "flat":
                continue
            part = scale * split[e]
            # Name a driver only if it explains at least 40% of the change.
            if part * delta > 0 and abs(part) >= 0.4 * abs(delta):
                out.append(
                    Fact(
                        f"{k}.driver.{dim}.{e}",
                        k,
                        "driver",
                        part,
                        fmt(part, unit, signed=True),
                        f"Part of the change in {kpi['name']} from {dim} {e}",
                        entity=e,
                        direction=direction,
                    )
                )
        if kpi.get("status_by") == f"worst_{dim}":
            pick = min if kpi["better"] == "higher" else max
            worst = pick(
                (f for f in out if f.id.startswith(f"{k}.{dim}.")),
                key=lambda f: f.value,
            )
            res.status = status_of(kpi, worst.value)
            res.worst = worst.entity

    model_err, naive_err = backtest(ys, HORIZON)
    slope, _ = theil_sen(ys[-6:])
    if model_err < naive_err:
        f = project(ys, HORIZON)
        res.warning = res.status != "red" and status_of(kpi, f) == "red"
        res.forecast_note = f"Trend error {model_err:.2f} against {naive_err:.2f} for assuming no change"
        out.append(
            Fact(
                f"{k}.forecast",
                k,
                "forecast",
                f,
                f"{fmt(f, unit)} (typical error {fmt(model_err, unit)})",
                f"Projection of {kpi['name']} in {HORIZON} months if the trend holds",
                direction=_direction(kpi, f - value, 0.0),
            )
        )
    else:
        res.forecast_note = (
            "No projection: on past months the trend was not clearly better "
            "than assuming no change"
        )
    return res, out
