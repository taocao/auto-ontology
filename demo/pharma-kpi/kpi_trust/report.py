# SPDX-License-Identifier: Apache-2.0
"""The executive page: one HTML file, no scripts, no external requests."""

from __future__ import annotations

from datetime import date
from html import escape

from kpi_trust.pipeline import Review
from kpi_trust.verify import TOKEN, Claim

ICON = {"red": "▼", "amber": "◆", "green": "●", "withheld": "○"}
LABEL = {
    "red": "Off target",
    "amber": "Watch",
    "green": "On target",
    "withheld": "Withheld",
}
CSS = """
:root{color-scheme:light dark;--bg:#fff;--panel:#f6f6f4;--ink:#191919;--soft:#5c5c5c;
--line:#dddcd8;--series:#257de0;--red:#dc3c3d;--amber:#fbb315;--green:#0aac23}
@media(prefers-color-scheme:dark){:root{--bg:#191919;--panel:#232323;--ink:#efefef;
--soft:#a8a8a8;--line:#3a3a3a;--series:#338ced}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.55 system-ui,sans-serif}main{max-width:1040px;margin:auto;padding:32px 20px 80px}
h1{font-size:30px;line-height:1.2;margin:0 0 4px}h2{font-size:21px;margin:44px 0 12px}
h3{font-size:16px;margin:0 0 6px}p{margin:0 0 8px;max-width:75ch}.soft{color:var(--soft)}
.banner{border:1px solid var(--line);border-left:4px solid var(--amber);padding:12px 16px;
margin:20px 0;background:var(--panel)}.banner.ok{border-left-color:var(--green)}
.item{border-top:1px solid var(--line);padding:16px 0}.item ul{margin:0;padding-left:20px}
.item li{margin:3px 0;max-width:75ch}.s{white-space:nowrap;font-weight:600}
.s i{font-style:normal;margin-right:5px}.red i{color:var(--red)}.amber i{color:var(--amber)}
.green i{color:var(--green)}.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;
font-size:14px}th,td{text-align:left;padding:9px 12px 9px 0;border-bottom:1px solid var(--line);
vertical-align:middle}th{color:var(--soft);font-weight:500}td.n{font-variant-numeric:tabular-nums;
white-space:nowrap}.group td{font-weight:600;padding-top:22px}a{color:inherit;
text-decoration-color:var(--series);text-underline-offset:3px}
details{margin:8px 0}summary{cursor:pointer}code{font-size:12px;overflow-wrap:anywhere}
tr:target{background:var(--panel);outline:2px solid var(--series)}
@media print{details{display:none}}
"""


def spark(kpi: dict, history: list[tuple[str, float]]) -> str:
    """Twelve months as a line, with the target dashed. Hover a point to read it."""
    pts = history[-12:]
    ys = [v for _, v in pts] + [kpi["target"]]
    lo, hi = min(ys), max(ys)
    span = (hi - lo) or 1
    w, h, pad = 150, 40, 5

    def y(v: float) -> float:
        return h - pad - (v - lo) / span * (h - 2 * pad)

    xs = [pad + i * (w - 2 * pad) / max(len(pts) - 1, 1) for i in range(len(pts))]
    line = " ".join(f"{x:.1f},{y(v):.1f}" for x, (_, v) in zip(xs, pts))
    hits = "".join(
        f'<rect x="{x - 6:.1f}" y="0" width="12" height="{h}" fill="transparent">'
        f"<title>{m}: {v:.1f}</title></rect>"
        for x, (m, v) in zip(xs, pts)
    )
    return (
        f'<svg width="{w}" height="{h}" role="img" aria-label="{escape(kpi["name"])}, '
        f'last 12 months, from {pts[0][1]:.1f} to {pts[-1][1]:.1f}">'
        f'<line x1="{pad}" x2="{w - pad}" y1="{y(kpi["target"]):.1f}" '
        f'y2="{y(kpi["target"]):.1f}" stroke="var(--soft)" stroke-dasharray="3 3"/>'
        f'<polyline points="{line}" fill="none" stroke="var(--series)" stroke-width="2"/>'
        f'<circle cx="{xs[-1]:.1f}" cy="{y(pts[-1][1]):.1f}" r="4" fill="var(--series)" '
        f'stroke="var(--bg)" stroke-width="2"/>{hits}</svg>'
    )


def html(
    rv: Review, approved: dict | None, log: list[dict], measured: dict | None
) -> str:
    run, specs = rv.run, {k["id"]: k for k in rv.config["kpis"]}

    def badge(status: str) -> str:
        return f'<span class="s {status}"><i>{ICON[status]}</i>{LABEL[status]}</span>'

    def say(text: str) -> str:
        out, at = "", 0
        for m in TOKEN.finditer(text):
            f = run.facts[m.group(1)]
            out += escape(text[at : m.start()])
            out += (
                f'<a href="#{f.id}" title="{escape(f.meaning)}">{escape(f.display)}</a>'
            )
            at = m.end()
        return out + escape(text[at:])

    claims: dict[str, list[Claim]] = {}
    for v in rv.accepted:
        claims.setdefault(v.claim.kpi, []).append(v.claim)
    order = {"red": 0, "amber": 1, "green": 2}
    title = f"{date.fromisoformat(run.period + '-01'):%B %Y}"
    counts = {s: sum(r.status == s for r in run.kpis.values()) for s in ICON}

    p = [
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>Technical operations review, {title}</title><style>{CSS}</style></head>",
        f"<body><main><h1>Technical operations review, {title}</h1>",
        '<p class="soft">Fictional company. All data is made up. '
        "Targets are illustrative.</p>",
    ]
    if approved:
        p.append(
            f'<div class="banner ok"><b>Approved</b> by {escape(approved["name"])}, '
            f"{escape(approved['role'])}, {escape(approved['at'])}.</div>"
        )
    else:
        p.append(
            '<div class="banner"><b>Draft, not approved.</b> '
            "Do not use for decisions until a named owner has signed it.</div>"
        )
    p.append(
        f"<p>{counts['red']} KPIs are off target, {counts['amber']} need watching, "
        f"{counts['green']} are on target and {counts['withheld']} are withheld because "
        "their data failed a check. Select any underlined number to see where it "
        "comes from.</p>"
    )

    p.append("<h2>What needs attention</h2>")
    for k in sorted(claims, key=lambda k: (order[run.kpis[k].status], k)):
        rows = [c for c in claims[k] if c.kind in ("observation", "driver", "forecast")]
        if rows:
            p.append(
                f'<div class="item"><h3>{escape(specs[k]["name"])} '
                f"{badge(run.kpis[k].status)}</h3><ul>"
                + "".join(f"<li>{say(c.text)}</li>" for c in rows)
                + "</ul></div>"
            )

    asks = [c for cs in claims.values() for c in cs if c.kind == "decision"]
    if asks:
        p.append("<h2>Decisions to make</h2><ul>")
        p += [f"<li>{say(c.text)}</li>" for c in asks]
        p.append("</ul>")
    links = [c for cs in claims.values() for c in cs if c.kind == "hypothesis"]
    if links:
        p.append(
            "<h2>Possible links to investigate</h2><p class='soft'>These KPIs worsened "
            "together at the same product or site. That does not show that one "
            "caused the other.</p><ul>"
        )
        p += [f"<li>{say(c.text)}</li>" for c in links]
        p.append("</ul>")

    held = [k for k, r in run.kpis.items() if r.status == "withheld"]
    if held:
        p.append("<h2>Withheld this month</h2><ul>")
        p += [
            f"<li><b>{escape(specs[k]['name'])}</b>: "
            f"{escape('; '.join(run.kpis[k].gate_reasons))}</li>"
            for k in held
        ]
        p.append("</ul>")

    p.append(
        "<h2>All 15 KPIs</h2><div class='wrap'><table><tr><th>KPI</th><th>Status</th>"
        "<th>This month</th><th>Target</th><th>Change</th><th>Last 12 months</th>"
        "<th>Owner</th></tr>"
    )
    group = None
    for spec in rv.config["kpis"]:
        k, r = spec["id"], run.kpis[spec["id"]]
        if spec["group"] != group:
            group = spec["group"]
            p.append(f'<tr class="group"><td colspan="7">{escape(group)}</td></tr>')
        if r.status == "withheld":
            cells = "<td>–</td>" * 4
        else:
            c = run.facts[f"{k}.change"]
            moved = "no real change" if c.direction == "flat" else c.direction
            low = ""
            if r.worst:
                worst = say("{" + f"{k}.product.{r.worst}" + "}")
                low = f'<br><span class="soft">{escape(r.worst)}: {worst}</span>'
            cells = (
                f'<td class="n">{say("{" + k + ".value}")}{low}</td>'
                f'<td class="n">{escape(run.facts[f"{k}.target"].display)}</td>'
                f'<td class="n">{escape(c.display)}<br><span class="soft">{moved}</span></td>'
                f"<td>{spark(spec, r.history)}</td>"
            )
        p.append(
            f'<tr><td><span title="{escape(spec["definition"])}">{escape(spec["name"])}'
            f"</span></td><td>{badge(r.status)}</td>{cells}<td>{escape(spec['owner'])}</td></tr>"
        )
    p.append(
        "</table></div><p class='soft'>Change compares with the average of 6 to 11 months "
        "ago. It is called better or worse only when it is larger than any such change "
        "in the earlier history. Stock cover takes its status from the worst product.</p>"
    )

    if log:
        p.append(
            "<h2>Earlier decisions</h2><div class='wrap'><table><tr><th>Decision</th>"
            "<th>Owner</th><th>Due</th><th>KPI then</th><th>KPI now</th></tr>"
        )
        for d in log:
            now = run.facts.get(f"{d['kpi']}.value")
            p.append(
                f"<tr><td>{escape(d['decision'])}</td><td>{escape(d['owner'])}</td>"
                f"<td>{escape(d['due'])}</td><td>{escape(d['value_then'])}</td>"
                f"<td>{escape(now.display if now else 'withheld')}</td></tr>"
            )
        p.append("</table></div>")

    failed = [c for c in run.checks if not c.passed]
    p.append("<h2>Can this page be trusted?</h2><ul>")
    p.append(
        f"<li>{len(run.checks) - len(failed)} of {len(run.checks)} data checks passed.</li>"
    )
    p.append(
        f"<li>{escape(rv.note)} {len(rv.accepted)} statements passed the claim rules "
        f"and {len(rv.rejected)} were rejected.</li>"
    )
    if measured:
        p.append(
            f"<li>In testing, {measured['lies_caught']} of {measured['lies']} deliberately "
            f"false statements were rejected, and {measured['problems_found']} of "
            f"{measured['problems_planted']} planted problems were found.</li>"
        )
    p.append(
        "<li>The rules cannot judge tone, advice or what was left out. That is what the "
        "approval is for.</li></ul>"
    )
    if rv.rejected:
        p.append("<details><summary>Rejected statements</summary><ul>")
        p += [
            f"<li>{escape(v.claim.text)}<br><span class='soft'>"
            f"{escape('; '.join(v.reasons))}</span></li>"
            for v in rv.rejected
        ]
        p.append("</ul></details>")
    p.append(
        "<h2>Evidence</h2><div class='wrap'><table><tr><th>Id</th><th>Meaning</th>"
        "<th>Value</th><th>SQL that gives this value</th></tr>"
    )
    for f in run.facts.values():
        sql = (
            f"<code>{escape(f.sql)}</code>"
            if f.sql
            else "calculated from the facts above"
        )
        if f.kind == "target":
            sql = "set in the KPI definition"
        p.append(
            f'<tr id="{f.id}"><td>{f.id}</td><td>{escape(f.meaning)}</td>'
            f'<td class="n">{escape(f.display)}</td><td>{sql}</td></tr>'
        )
    p.append(
        f"</table></div><p class='soft'>Run {run.run_id}. KPI definitions "
        f"{escape(run.config_version)}, {run.config_hash[:12]}. Data {run.data_hash[:12]}."
        "</p></main></body></html>"
    )
    return "\n".join(p)
