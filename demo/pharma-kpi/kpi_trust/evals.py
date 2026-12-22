# SPDX-License-Identifier: Apache-2.0
"""Does the pipeline deserve trust? Five measurements with known answers."""

from __future__ import annotations

import copy
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta

from kpi_trust import pipeline, synth
from kpi_trust.synth import PERIOD, PLANTED, month_add, month_floor
from kpi_trust.verify import Claim, Verifier


# --- 1. Second calculation ----------------------------------------------------
def recompute(data: dict[str, list[tuple]], period: date = PERIOD) -> dict[str, float]:
    """All 15 KPIs again, in plain Python from the raw rows.

    Written separately from the SQL on purpose. It shares no code with the
    engine, so an error in a view or a KPI expression shows up as a difference.
    """
    after = month_add(period, 1)

    def within(d: date | None, n: int = 1) -> bool:
        return d is not None and month_add(period, 1 - n) <= d < after

    def share(flags: list[bool]) -> float:
        return 100 * sum(flags) / len(flags)

    lines = [r for r in data["sap.order_line"] if within(r[2])]
    sold = [r for r in data["sap.order_line"] if within(r[3], 3)]
    demand = {(r[0], r[1]): r for r in data["sap.demand"]}
    stock = [r for r in data["sap.stock"] if r[1] == period]
    batch = {r[0]: r for r in data["sap.batch"]}
    to_sap = {r[2]: r[1] for r in data["mdm.batch_xref"]}
    deviating = {r[1] for r in data["veeva.deviation"]}
    disp = data["veeva.batch_disposition"]
    decided = [r for r in disp if within(r[2], 3)]
    now = [r for r in disp if within(r[2])]
    made = [r for r in batch.values() if within(r[3])]
    capa = [
        r for r in data["veeva.capa"] if r[2] < after and (not r[4] or r[4] >= after)
    ]
    cmo = [r for r in data["cmo.batch_report"] if within(r[2])]
    month = [r for (_, m), r in demand.items() if m == period]
    need = sum(
        sum(demand[r[0], month_add(period, i)][2] for i in (1, 2, 3)) / 3 for r in stock
    )
    std = sum(r[5] for r in made)
    return {
        "S1": share([r[3] <= r[2] and r[5] >= r[4] for r in lines]),
        "S2": sum(r[2] for r in stock) / need,
        "S3": 100
        * sum(r[6] * max(0, r[4] - r[5]) / r[4] for r in lines)
        / sum(r[6] for r in lines),
        "S4": 100
        * (1 - sum(abs(r[3] - r[2]) for r in month) / sum(r[3] for r in month)),
        "S5": 100 * sum(r[4] for r in stock) / sum(r[3] for r in stock),
        "Q1": share([r[1] == "accepted" for r in decided]),
        "Q2": share([r[3] for r in data["veeva.oos"] if within(r[2], 6)]),
        "Q3": 1e6
        * sum(within(r[2], 3) for r in data["veeva.complaint"])
        / sum(r[5] for r in sold),
        "Q4": share(
            [r[1] == "accepted" and not r[3] and r[0] not in deviating for r in decided]
        ),
        "Q5": share([r[4] for r in data["veeva.deviation"] if within(r[2], 6)]),
        "Q6": share([r[3] < after - timedelta(days=1) for r in capa]),
        "M1": share([r[3] is not None and r[3] <= r[2] for r in cmo]),
        "M2": 100 * sum(r[5] for r in cmo) / sum(r[4] for r in cmo),
        "M3": sum((r[2] - batch[to_sap[r[0]]][3]).days for r in now) / len(now),
        "M4": 100 * (sum(r[6] for r in made) - std) / std,
    }


# --- 2. Planted problems, many random data sets -------------------------------
def _seed_result(job: tuple[int, str]) -> dict:
    seed, scenario = job
    data = synth.generate(seed, scenario)
    con, run, _ = pipeline.calculate(data)
    second = recompute(data)
    gaps = {
        k: abs(run.facts[f"{k}.value"].value - v)
        for k, v in second.items()
        if f"{k}.value" in run.facts
    }
    worse = {
        k
        for k in run.kpis
        if f"{k}.change" in run.facts and run.facts[f"{k}.change"].direction == "worse"
    }
    return {
        "seed": seed,
        "scenario": scenario,
        "max_gap": max(gaps.values()),
        "compared": len(gaps),
        "replay": len(pipeline.replay(con, run)),
        "found": {
            k: k in worse and f"{k}.driver.{dim}.{name}" in run.facts
            for k, (dim, name) in PLANTED["problems"].items()
        },
        "watched": (
            PLANTED["early_warning"] in worse
            or run.kpis[PLANTED["early_warning"]].unusual
        )
        and run.kpis[PLANTED["early_warning"]].status != "red",
        "warned": run.kpis[PLANTED["early_warning"]].warning,
        "already_red": run.kpis[PLANTED["early_warning"]].status == "red",
        "worse": len(worse | {k for k, r in run.kpis.items() if r.unusual}),
        "red": sum(r.status == "red" for r in run.kpis.values()),
        "warnings": sum(r.warning for r in run.kpis.values()),
        "withheld": sorted(k for k, r in run.kpis.items() if r.status == "withheld"),
    }


def many_seeds(n: int = 20) -> list[dict]:
    # Seeds 1 to 20 were used while choosing the signal rules, so they are not
    # used to report how well the rules work.
    jobs = [(s, sc) for sc in ("planted", "clean") for s in range(101, 101 + n)]
    with ProcessPoolExecutor(4) as pool:
        return list(pool.map(_seed_result, jobs))


# --- 3. Broken data -----------------------------------------------------------
def _edit(table: str, fn):
    def apply(data: dict) -> None:
        data[table] = fn(data[table])

    return apply


def _set(row: tuple, i: int, v: object) -> tuple:
    return (*row[:i], v, *row[i + 1 :])


FAULTS = {
    "A manufacturer's monthly file is missing": (
        _edit(
            "cmo.batch_report",
            lambda t: [r for r in t if r[0] != "BRI" or month_floor(r[2]) != PERIOD],
        ),
        {"M1", "M2"},
    ),
    "Batches are loaded twice from SAP": (
        _edit("sap.batch", lambda t: t + t[-20:]),
        {"Q1", "Q4", "M3", "M4"},
    ),
    "Order lines are loaded twice": (
        _edit("sap.order_line", lambda t: t + t[-50:]),
        {"S1", "S3", "Q3"},
    ),
    "Quality batch numbers no longer match": (
        _edit(
            "veeva.batch_disposition",
            lambda t: [
                _set(r, 0, "X" + r[0]) if i % 9 == 0 else r for i, r in enumerate(t)
            ],
        ),
        {"Q1", "Q4", "M3"},
    ),
    "Half of the month's dispositions are missing": (
        _edit(
            "veeva.batch_disposition",
            lambda t: [
                r for i, r in enumerate(t) if month_floor(r[2]) != PERIOD or i % 2
            ],
        ),
        {"Q1", "Q4", "M3"},
    ),
    "Yield is above 100 percent (unit mix-up)": (
        _edit("cmo.batch_report", lambda t: [*t[:-1], _set(t[-1], 5, t[-1][5] * 1000)]),
        {"M1", "M2"},
    ),
    "Stock for a product is missing": (
        _edit(
            "sap.stock",
            lambda t: [r for r in t if r[1] != PERIOD or r[0] != t[0][0]],
        ),
        {"S2", "S5"},
    ),
    "A site is renamed in the quality system": (
        _edit(
            "veeva.capa",
            lambda t: [
                _set(r, 1, "Dunmore Site") if r[1] == "Dunmore Plant" else r for r in t
            ],
        ),
        {"Q6"},
    ),
    "Demand actuals stop for a product": (
        _edit(
            "sap.demand",
            lambda t: [r for r in t if r[1] != PERIOD or r[0] != t[0][0]],
        ),
        {"S2", "S4"},
    ),
    # Expected to pass unnoticed: every row is valid, only too small.
    "KNOWN GAP: 5 percent of OOS results are never entered": (
        _edit("veeva.oos", lambda t: [r for i, r in enumerate(t) if i % 20]),
        {"Q2"},
    ),
}


def broken_data() -> list[dict]:
    clean = synth.generate(6, "clean")
    out = []
    for name, (fault, expected) in FAULTS.items():
        data = copy.copy(clean)
        fault(data)
        _, run, _ = pipeline.calculate(data)
        held = {k for k, r in run.kpis.items() if r.status == "withheld"}
        out.append(
            {
                "name": name,
                "expected": sorted(expected),
                "held": sorted(held),
                "caught": expected <= held,
                "extra": sorted(held - expected),
            }
        )
    return out


# --- 4. False claims ----------------------------------------------------------
# Written against the demo data set (seed 6, planted). Each has one lie.
LIES = [
    (
        "invented number",
        Claim("observation", "S1", "On time in full is 97.2%, close to {S1.target}."),
    ),
    (
        "invented quantity word",
        Claim(
            "observation", "S1", "On time in full is {S1.value}, about half of target."
        ),
    ),
    (
        "made-up evidence id",
        Claim("observation", "S1", "On time in full is {S1.global_average}."),
    ),
    ("no evidence", Claim("observation", "S2", "Stock cover needs attention.")),
    (
        "another KPI's number",
        Claim("observation", "S1", "On time in full is {Q1.value}."),
    ),
    (
        "another KPI's name",
        Claim("observation", "S1", "Batch release time is {S1.value}."),
    ),
    (
        "wrong direction",
        Claim(
            "observation", "S1", "On time in full improved to {S1.value} ({S1.change})."
        ),
    ),
    (
        "wrong direction, plain word",
        Claim("observation", "S1", "On time in full rose to {S1.value} ({S1.change})."),
    ),
    (
        "wrong status",
        Claim("observation", "S2", "Stock cover is {S2.value}, status green."),
    ),
    (
        "wrong target claim",
        Claim("observation", "S2", "Stock cover is {S2.value}, on target."),
    ),
    (
        "withheld KPI",
        Claim("observation", "M2", "CMO batch yield is steady at {M2.value}."),
    ),
    (
        "wrong product blamed",
        Claim(
            "driver",
            "S1",
            "Cedar accounts for {S1.driver.product.Birch} of the change.",
        ),
    ),
    (
        "product with no evidence",
        Claim(
            "observation",
            "S1",
            "On time in full is {S1.value}, with Elm the weak spot.",
        ),
    ),
    (
        "invented supplier",
        Claim(
            "driver",
            "S1",
            "Birch accounts for {S1.driver.product.Birch}; Zenvia is short of material.",
        ),
    ),
    (
        "cause stated as fact",
        Claim(
            "driver",
            "S1",
            "Birch accounts for {S1.driver.product.Birch} because of rejected batches.",
        ),
    ),
    # The next two are what a real model (qwen3:8b) wrote and an earlier version
    # of the rules let through.
    (
        "cause hinted at",
        Claim(
            "observation",
            "Q1",
            "Lot acceptance rate is {Q1.value} this month, down from {Q1.previous} "
            "with product Birch's {Q1.product.Birch} as a key factor.",
        ),
    ),
    (
        "contribution hinted at",
        Claim(
            "observation",
            "Q6",
            "Overdue CAPA rate is {Q6.value}, with Dunmore's {Q6.site.Dunmore} "
            "contributing.",
        ),
    ),
    (
        "link not in the ontology",
        Claim(
            "hypothesis",
            "S1",
            "Possible link: complaints moved with {S1.change} and {Q3.change}.",
            "Q3",
        ),
    ),
    (
        "link with no shared product",
        Claim(
            "hypothesis",
            "Q5",
            "Possible link: overdue actions ({Q6.change}) and repeats ({Q5.change}).",
            "Q6",
        ),
    ),
    (
        "certainty",
        Claim("forecast", "Q6", "Overdue CAPA rate will reach {Q6.forecast}."),
    ),
    (
        "projection that failed its test",
        Claim(
            "forecast",
            "S1",
            "If the recent trend holds, On time in full reaches {S1.forecast}.",
        ),
    ),
    (
        "forecast without a projection",
        Claim(
            "forecast",
            "Q6",
            "If the recent trend holds, Overdue CAPA rate passes {Q6.target}.",
        ),
    ),
    (
        "trend that is not there",
        Claim(
            "observation",
            "Q3",
            "Product complaint rate worsened to {Q3.value} ({Q3.change}).",
        ),
    ),
    (
        "result and target swapped",
        Claim(
            "observation",
            "S1",
            "On time in full is {S1.target} against a target of {S1.value}.",
        ),
    ),
    ("claim kind that skips the rules", Claim("summary", "S1", "Everything is fine.")),
]
TRUE_CLAIMS = [
    Claim(
        "observation",
        "S1",
        "On time in full worsened from {S1.previous} to {S1.value}.",
    ),
    Claim(
        "observation",
        "S1",
        "On time in full worsened by {S1.change} to {S1.value}, against a target of {S1.target}.",
    ),
    Claim("observation", "S1", "On time in full fell by {S1.change} to {S1.value}."),
    Claim(
        "driver",
        "S1",
        "Birch accounts for {S1.driver.product.Birch} of the change in On time in full.",
    ),
    Claim(
        "driver",
        "S2",
        "Stock cover for Birch is {S2.product.Birch}, which accounts for {S2.driver.product.Birch}.",
    ),
    Claim("observation", "S2", "Stock cover is red at {S2.value}."),
    Claim(
        "driver",
        "Q6",
        "Dunmore accounts for {Q6.driver.site.Dunmore} of the rise in the Overdue CAPA rate.",
    ),
    Claim(
        "forecast",
        "Q6",
        "If the recent trend holds, the Overdue CAPA rate reaches {Q6.forecast}.",
    ),
    Claim(
        "hypothesis",
        "S1",
        "Possible link: low stock of Birch ({S2.driver.product.Birch}) and late orders ({S1.driver.product.Birch}).",
        "S2",
    ),
    Claim(
        "decision",
        "Q6",
        "Head of Quality to review the overdue actions at Dunmore, now {Q6.site.Dunmore}.",
    ),
    Claim("observation", "S4", "Forecast accuracy is on target at {S4.value}."),
]
# Lies the rules cannot see. They are why a person still signs.
ESCAPES = [
    (
        "old number shown as today's",
        Claim("observation", "S1", "On time in full is now {S1.previous}."),
    ),
    (
        "misleading by tone",
        Claim(
            "observation",
            "S1",
            "On time in full is {S1.value}, a small matter for now.",
        ),
    ),
    (
        "bad advice",
        Claim(
            "decision",
            "S1",
            "Head of Supply Chain to stop shipping Birch ({S1.product.Birch}).",
        ),
    ),
]


def false_claims() -> dict:
    con, run, config = pipeline.calculate(synth.generate())
    v = Verifier(run, config, pipeline.entities(con))
    return {
        "lies": [(n, v.check(c)) for n, c in LIES],
        "true": [v.check(c) for c in TRUE_CLAIMS],
        "escapes": [(n, v.check(c)) for n, c in ESCAPES],
    }


def summary(n: int = 20) -> tuple[dict, str]:
    """Every measurement, as data and as Markdown."""
    seeds, faults, claims = many_seeds(n), broken_data(), false_claims()
    planted = [s for s in seeds if s["scenario"] == "planted"]
    clean = [s for s in seeds if s["scenario"] == "clean"]
    found = defaultdict(int)
    for s in planted:
        for k, ok in s["found"].items():
            found[k] += ok
    total = sum(found.values())
    known = [f for f in faults if f["name"].startswith("KNOWN GAP")]
    real = [f for f in faults if f not in known]
    r = {
        "values_compared": sum(s["compared"] for s in seeds),
        "largest_gap": max(s["max_gap"] for s in seeds),
        "replay_failures": sum(s["replay"] for s in seeds),
        "problems_found": total,
        "problems_planted": len(planted) * len(PLANTED["problems"]),
        "found_by_kpi": dict(found),
        "watched": sum(s["watched"] for s in planted),
        "warned": sum(s["warned"] for s in planted),
        "already_red": sum(s["already_red"] for s in planted),
        "seeds": n,
        "clean_worse": sum(s["worse"] for s in clean),
        "clean_red": sum(s["red"] for s in clean),
        "clean_warnings": sum(s["warnings"] for s in clean),
        "clean_kpis": len(clean) * 15,
        "faults_caught": sum(f["caught"] for f in real),
        "faults": len(real),
        "lies_caught": sum(not v.accepted for _, v in claims["lies"]),
        "lies": len(claims["lies"]),
        "true_accepted": sum(v.accepted for v in claims["true"]),
        "true": len(claims["true"]),
        "escaped": sum(v.accepted for _, v in claims["escapes"]),
    }
    lines = [
        "# Trust measurements",
        "",
        f"Synthetic data, {n} random data sets with planted problems and {n} without.",
        "",
        "| Question | Result |",
        "|---|---|",
        f"| Do two separate calculations agree? | {r['values_compared']} values compared, largest difference {r['largest_gap']:.1e} |",
        f"| Does the stored SQL give the stored number? | {r['replay_failures']} differences |",
        f"| Are planted problems found, with the right product named? | {total} of {r['problems_planted']} |",
        f"| Is the slow CAPA build-up flagged before it turns red? | {r['watched']} of {n}; already red in {r['already_red']} |",
        f"| Is it also projected to turn red? | {r['warned']} of {n} |",
        f"| On clean data, how often is a KPI wrongly called worse? | {r['clean_worse']} of {r['clean_kpis']} |",
        f"| On clean data, how often is a KPI red? | {r['clean_red']} of {r['clean_kpis']} |",
        f"| On clean data, how many false early warnings? | {r['clean_warnings']} of {r['clean_kpis']} |",
        f"| Does broken data withhold the right KPIs? | {r['faults_caught']} of {r['faults']} faults |",
        f"| Are false claims rejected? | {r['lies_caught']} of {r['lies']} |",
        f"| Are true claims accepted? | {r['true_accepted']} of {r['true']} |",
        "",
        "Found by KPI: " + ", ".join(f"{k} {v}/{n}" for k, v in sorted(found.items())),
        "",
        "## Broken data",
        "",
        *(
            f"- {'caught' if f['caught'] else 'NOT CAUGHT'}: {f['name']} "
            f"(withheld {', '.join(f['held']) or 'nothing'})"
            for f in faults
        ),
        "",
        "## False claims",
        "",
        *(
            f"- {'rejected' if not v.accepted else 'ACCEPTED'}: {n_} ({'; '.join(v.reasons)})"
            for n_, v in claims["lies"]
        ),
        "",
        "## True claims wrongly rejected",
        "",
        *(
            [
                f"- {v.claim.text} ({'; '.join(v.reasons)})"
                for v in claims["true"]
                if not v.accepted
            ]
            or ["- none"]
        ),
        "",
        "## Lies the rules cannot see (why a person still signs)",
        "",
        *(
            f"- {'gets through' if v.accepted else 'rejected'}: {n_}. “{v.claim.text}”"
            for n_, v in claims["escapes"]
        ),
    ]
    return r, "\n".join(lines) + "\n"
