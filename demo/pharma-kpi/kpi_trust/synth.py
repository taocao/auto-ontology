# SPDX-License-Identifier: Apache-2.0
"""Synthetic source systems for a fictional company.

Nothing here describes a real company, product, supplier or performance level.
Three sources deliberately use three different identifiers for the same batch,
product and site, because joining them is the part an ontology has to get right.

``PLANTED`` is the answer key: what was put into the data, so the evaluation can
check whether the pipeline finds it.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

PERIOD = date(2026, 11, 1)
FIRST = date(2024, 1, 1)

# key: (SAP material, Veeva name, units per batch, units demanded per month,
#       unit price, standard conversion cost per batch)
PRODUCTS = {
    "Alder": ("000000000000410011", "ALD-tab", 20000, 210000, 9.0, 60000),
    "Birch": ("000000000000410027", "BIR-sol", 12000, 80000, 22.0, 95000),
    "Cedar": ("000000000000410035", "CED-inj", 5000, 38000, 85.0, 180000),
    "Dogwood": ("000000000000410048", "DOG-cap", 25000, 170000, 6.0, 48000),
    "Elm": ("000000000000410056", "ELM-lyo", 4000, 26000, 120.0, 210000),
}
# key: (SAP plant, Veeva site name, CMO code or None)
SITES = {
    "Arden": ("X101", "Arden Contract Mfg", "ARD"),
    "Brisco": ("X102", "Brisco Biologics", "BRI"),
    "Calder": ("X103", "Calder Pharma Services", "CAL"),
    "Dunmore": ("1000", "Dunmore Plant", None),
}
ROUTES = [
    ("Arden", "Alder", 7),
    ("Arden", "Birch", 8),
    ("Brisco", "Cedar", 8),
    ("Calder", "Dogwood", 8),
    ("Dunmore", "Elm", 7),
    ("Dunmore", "Alder", 5),
]

PLANTED = {
    "problems": {
        # KPI: (dimension, entity) that should lead the explanation
        "Q1": ("product", "Birch"),
        "Q4": ("product", "Birch"),
        "M3": ("product", "Birch"),
        "S1": ("product", "Birch"),
        "S2": ("product", "Birch"),
        "S3": ("product", "Birch"),
    },
    "early_warning": "Q6",
    "withheld": ["M1", "M2"],
}


def month_add(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


def months(a: date, b: date) -> list[date]:
    out = []
    while a <= b:
        out.append(a)
        a = month_add(a, 1)
    return out


def generate(seed: int = 6, scenario: str = "planted") -> dict[str, list[tuple]]:
    """Rows per raw table. ``scenario``: planted | clean."""
    if scenario not in ("planted", "clean"):
        raise ValueError(f"unknown scenario {scenario!r}")
    planted = scenario == "planted"
    rng = random.Random(seed)
    end = month_add(PERIOD, 1) - timedelta(days=1)
    t: dict[str, list[tuple]] = {k: [] for k in TABLES}

    def jitter(x: float, sd: float) -> float:
        return x * (1 + rng.gauss(0, sd))

    def severity(m: date) -> float:
        """0 before June 2026, rising to 1 by September."""
        k = (m.year - 2026) * 12 + m.month - 5
        return min(max(k, 0) / 4, 1.0) if planted else 0.0

    for p, (matnr, vname, _, _, price, std) in PRODUCTS.items():
        t["sap.material"].append((matnr, f"Product {p}", price, std))
        t["mdm.product_xref"].append((p, matnr, vname))
    for s, (werks, vname, code) in SITES.items():
        t["sap.plant"].append((werks, s))
        t["mdm.site_xref"].append(
            (s, werks, vname, code, "external" if code else "internal")
        )
    for m in months(FIRST, month_add(PERIOD, 3)):
        t["mdm.calendar"].append((m,))

    n = 0
    dev = oos = 0
    for m in months(date(2023, 9, 1), PERIOD):
        for site, prod, per_month in ROUTES:
            matnr, _, size, _, _, std = PRODUCTS[prod]
            werks, _, code = SITES[site]
            bad = severity(m) if (site, prod) == ("Arden", "Birch") else 0.0
            for _ in range(per_month):
                n += 1
                key = f"BK{n:05d}"
                charg = f"{n + 4100000:010d}"
                veeva_no = f"VB-{m:%y}-{n:05d}"
                mfg = m + timedelta(days=rng.randrange(0, 26))
                yld = min(max(rng.gauss(0.94 - 0.09 * bad, 0.012), 0.6), 0.995)
                units = round(size * yld)
                has_dev = rng.random() < 0.09 + 0.45 * bad
                rework = rng.random() < 0.02 + 0.10 * bad
                reject = rng.random() < 0.012 + 0.30 * bad
                lag = max(8, round(rng.gauss(24 + 14 * bad + 5 * has_dev, 3)))
                disp = mfg + timedelta(days=lag)
                cost = jitter(std * (1 + 0.10 * bad), 0.03)
                ref = f"{code}/{n:05d}" if code else None
                t["mdm.batch_xref"].append((key, charg, veeva_no, ref))
                t["sap.batch"].append((charg, matnr, werks, mfg, units, std, cost))
                if disp <= end:
                    t["veeva.batch_disposition"].append(
                        (
                            veeva_no,
                            "rejected" if reject else "accepted",
                            disp,
                            rework,
                        )
                    )
                if has_dev:
                    dev += 1
                    opened = mfg + timedelta(days=2)
                    closed = opened + timedelta(days=rng.randrange(12, 34))
                    t["veeva.deviation"].append(
                        (
                            f"DEV-{dev:05d}",
                            veeva_no,
                            opened,
                            closed if closed <= end else None,
                            rng.random() < 0.10 + 0.25 * bad,
                        )
                    )
                if rng.random() < 0.10 + 0.15 * bad:
                    oos += 1
                    t["veeva.oos"].append(
                        (
                            f"OOS-{oos:05d}",
                            veeva_no,
                            min(mfg + timedelta(days=9), end),
                            rng.random() < 0.16,
                        )
                    )
                if code:
                    due = mfg + timedelta(days=45)
                    late = rng.random() < 0.05 + 0.30 * bad
                    actual = due + timedelta(
                        days=rng.randrange(4, 20) if late else -rng.randrange(0, 6)
                    )
                    # The deliberate data fault: Calder's reporting-month file
                    # never arrived.
                    if planted and code == "CAL" and month_floor(due) == PERIOD:
                        continue
                    if due <= end:
                        t["cmo.batch_report"].append(
                            (
                                code,
                                ref,
                                due,
                                actual if actual <= end else None,
                                size,
                                units,
                            )
                        )

    # Demand, stock and customer orders. Forecast rows run past the period.
    fc: dict[tuple[str, date], float] = {}
    for m in months(FIRST, month_add(PERIOD, 3)):
        for p, (matnr, _, _, demand, _, _) in PRODUCTS.items():
            f = jitter(demand, 0.03)
            fc[p, m] = f
            actual = round(jitter(f, 0.13)) if m <= PERIOD else None
            t["sap.demand"].append((matnr, m, round(f), actual))
    line = 0
    comp = 0
    for m in months(FIRST, PERIOD):
        for p, (matnr, vname, _, demand, price, _) in PRODUCTS.items():
            bad = severity(m) if p == "Birch" else 0.0
            fwd = sum(fc[p, month_add(m, i)] for i in (1, 2, 3)) / 3
            stock = jitter(3.4 - 2.5 * bad, 0.05) * fwd
            value = stock * price * 0.35
            t["sap.stock"].append(
                (matnr, m, round(stock), value, value * jitter(0.006, 0.25))
            )
            for _ in range(40):
                line += 1
                qty = round(jitter(demand / 40, 0.2))
                req = m + timedelta(days=rng.randrange(0, 24))
                r = rng.random()
                p_late, p_short = 0.025 + 0.22 * bad, 0.012 + 0.22 * bad
                if r < p_short:
                    got, when = round(qty * rng.uniform(0.2, 0.7)), req
                elif r < p_short + p_late:
                    got, when = qty, req + timedelta(days=rng.randrange(2, 12))
                else:
                    got, when = qty, req - timedelta(days=rng.randrange(0, 3))
                t["sap.order_line"].append(
                    (f"SO{line:07d}", matnr, req, when, qty, got, qty * price)
                )
            for _ in range(round(rng.gauss(demand / 1e6 * 22, 0.5))):
                comp += 1
                t["veeva.complaint"].append(
                    (
                        f"CMP-{comp:05d}",
                        vname,
                        m + timedelta(days=rng.randrange(0, 28)),
                    )
                )

    # CAPAs run for 90 days. At Dunmore a growing share is finished late.
    capa = 0
    for i, m in enumerate(months(date(2023, 7, 1), PERIOD)):
        for site, (_, vname, _) in SITES.items():
            creep = max(0, i - 25) if planted and site == "Dunmore" else 0
            for j in range(10):
                capa += 1
                opened = m + timedelta(days=j * 2 + rng.randrange(0, 4))
                due = opened + timedelta(days=90)
                late = j < 0.45 * creep or rng.random() < 0.05
                closed = due + timedelta(
                    days=rng.randrange(60, 100) if late else -rng.randrange(0, 25)
                )
                t["veeva.capa"].append(
                    (
                        f"CAPA-{capa:05d}",
                        vname,
                        opened,
                        due,
                        closed if closed <= end else None,
                    )
                )
    return t


def month_floor(d: date) -> date:
    return d.replace(day=1)


# Table -> (comment, [(column, type, comment)])
TABLES: dict[str, tuple[str, list[tuple[str, str, str]]]] = {
    "sap.material": (
        "SAP material master, one row per finished product.",
        [
            ("matnr", "varchar", "SAP material number, 18 characters"),
            ("maktx", "varchar", "Material description"),
            ("unit_price", "double precision", "List price per unit"),
            ("std_conv_cost", "double precision", "Standard conversion cost per batch"),
        ],
    ),
    "sap.plant": (
        "SAP plants. External manufacturers are modelled as plants.",
        [
            ("werks", "varchar", "SAP plant code"),
            ("name", "varchar", "Plant name"),
        ],
    ),
    "sap.batch": (
        "Batches booked in SAP.",
        [
            ("charg", "varchar", "SAP batch number"),
            ("matnr", "varchar", "SAP material number"),
            ("werks", "varchar", "SAP plant that made the batch"),
            ("mfg_date", "date", "Manufacturing date"),
            ("units", "double precision", "Units booked into stock"),
            ("std_conv_cost", "double precision", "Standard conversion cost"),
            ("act_conv_cost", "double precision", "Actual conversion cost"),
        ],
    ),
    "sap.order_line": (
        "Customer order lines with their delivery.",
        [
            ("order_line", "varchar", "Order line id"),
            ("matnr", "varchar", "SAP material number"),
            ("requested_date", "date", "Date the customer asked for"),
            ("delivered_date", "date", "Date of the delivery"),
            ("ordered_units", "double precision", "Units ordered"),
            ("delivered_units", "double precision", "Units delivered"),
            ("order_value", "double precision", "Value of the ordered units"),
        ],
    ),
    "sap.demand": (
        "Monthly demand plan and actual demand.",
        [
            ("matnr", "varchar", "SAP material number"),
            ("month", "date", "First day of the month"),
            ("forecast_units", "double precision", "Forecast units"),
            ("actual_units", "double precision", "Actual units; empty for the future"),
        ],
    ),
    "sap.stock": (
        "Month-end unrestricted stock and write-offs.",
        [
            ("matnr", "varchar", "SAP material number"),
            ("month", "date", "First day of the month"),
            ("stock_units", "double precision", "Unrestricted units at month end"),
            ("stock_value", "double precision", "Value of that stock at cost"),
            ("writeoff_value", "double precision", "Value written off in the month"),
        ],
    ),
    "veeva.batch_disposition": (
        "Quality disposition decision per batch.",
        [
            ("veeva_batch_no", "varchar", "Quality system batch number"),
            ("disposition", "varchar", "accepted or rejected"),
            ("disposition_date", "date", "Date of the decision"),
            ("reworked", "boolean", "Batch needed rework"),
        ],
    ),
    "veeva.deviation": (
        "Deviations raised against batches.",
        [
            ("deviation_id", "varchar", "Deviation number"),
            ("veeva_batch_no", "varchar", "Quality system batch number"),
            ("opened", "date", "Date opened"),
            ("closed", "date", "Date closed; empty while open"),
            ("recurring", "boolean", "Repeats an earlier root cause"),
        ],
    ),
    "veeva.oos": (
        "Out-of-specification laboratory results.",
        [
            ("oos_id", "varchar", "OOS number"),
            ("veeva_batch_no", "varchar", "Quality system batch number"),
            ("test_date", "date", "Date of the test"),
            ("invalidated", "boolean", "Invalidated as a measurement error"),
        ],
    ),
    "veeva.capa": (
        "Corrective and preventive actions.",
        [
            ("capa_id", "varchar", "CAPA number"),
            ("site_name", "varchar", "Quality system site name"),
            ("opened", "date", "Date opened"),
            ("due", "date", "Due date"),
            ("closed", "date", "Date closed"),
        ],
    ),
    "veeva.complaint": (
        "Product quality complaints.",
        [
            ("complaint_id", "varchar", "Complaint number"),
            ("product_name", "varchar", "Quality system product name"),
            ("received", "date", "Date received"),
        ],
    ),
    "cmo.batch_report": (
        "Batch delivery file sent monthly by each external manufacturer.",
        [
            ("cmo_code", "varchar", "Manufacturer code"),
            ("cmo_batch_ref", "varchar", "The manufacturer's own batch reference"),
            ("planned_delivery", "date", "Agreed delivery date"),
            ("actual_delivery", "date", "Delivery date; empty if not delivered"),
            ("theoretical_units", "double precision", "Theoretical batch size"),
            ("delivered_units", "double precision", "Units delivered"),
        ],
    ),
    "mdm.product_xref": (
        "Which product key each system's identifier belongs to.",
        [
            ("product", "varchar", "Product key"),
            ("matnr", "varchar", "SAP material number"),
            ("veeva_name", "varchar", "Quality system product name"),
        ],
    ),
    "mdm.site_xref": (
        "Which site key each system's identifier belongs to.",
        [
            ("site", "varchar", "Site key"),
            ("werks", "varchar", "SAP plant code"),
            ("veeva_name", "varchar", "Quality system site name"),
            ("cmo_code", "varchar", "Manufacturer code; empty for own sites"),
            ("kind", "varchar", "internal or external"),
        ],
    ),
    "mdm.batch_xref": (
        "Which batch key each system's batch number belongs to.",
        [
            ("batch", "varchar", "Batch key"),
            ("charg", "varchar", "SAP batch number"),
            ("veeva_batch_no", "varchar", "Quality system batch number"),
            ("cmo_batch_ref", "varchar", "Manufacturer batch reference"),
        ],
    ),
    "mdm.calendar": (
        "Months covered by the review.",
        [("month", "date", "First day of the month")],
    ),
}
