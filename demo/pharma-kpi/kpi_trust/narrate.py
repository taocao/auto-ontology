# SPDX-License-Identifier: Apache-2.0
"""Write claims about a run: from templates, or with a language model."""

from __future__ import annotations

import json
import os
import re
import urllib.request

from kpi_trust.engine import Run
from kpi_trust.verify import Claim, Verdict, Verifier

SYSTEM = """You write short insights for a monthly executive review of pharma
technical operations. You receive facts that were already calculated.

Reply with JSON only: {"claims": [{"kind": ..., "kpi": ..., "text": ..., "cause": ...}]}

Rules. A program checks each one and rejects the claim if it is broken.
- Never write a number, a quantity word or a percentage. Put the fact id in braces
  where the number goes, for example: Lot acceptance is {Q1.value}.
- Only use fact ids from the list. Cite only facts of the KPI in "kpi" (a
  hypothesis may also cite facts of "cause").
- kind is one of:
  observation: what the KPI shows.
  driver: which product or site is behind the change; cite its driver fact.
  forecast: cite the forecast fact and say "if the recent trend holds".
  hypothesis: a possible link; "cause" is a KPI id and the pair must be in the
    list of links; start with "Possible link:".
  decision: what the owner should decide or investigate.
- Name at most one product or site in a claim, and only one whose fact you cite.
- Do not state causes outside a hypothesis: no because, due to, driven by, factor,
  contributing. Say "accounts for" with a driver fact instead.
- Do not say will, clearly or confirmed. Do not write KPI ids in the text.
- Say worsened or improved only if the cited change says so.
- Do not name any company, person, product or site that is not in the facts.
- Use the word target next to a target fact, and only there.
- Plain English, one or two sentences.

Examples of the form, with ids that may not exist in your list:
{"kind": "observation", "kpi": "X1", "text": "Scrap rate worsened from {X1.previous} to {X1.value}, against a target of {X1.target}."}
{"kind": "driver", "kpi": "X1", "text": "Ash accounts for {X1.driver.product.Ash} of the change."}
{"kind": "forecast", "kpi": "X1", "text": "If the recent trend holds, Scrap rate reaches {X1.forecast}."}
{"kind": "hypothesis", "kpi": "X2", "cause": "X1", "text": "Possible link: more scrap at Ash ({X1.driver.product.Ash}) and later deliveries ({X2.driver.product.Ash})."}
Give an observation for every KPI in the list, then drivers, forecasts,
hypotheses and decisions."""


def notable(run: Run) -> list[str]:
    """KPIs an executive must hear about."""
    out = []
    for k, r in run.kpis.items():
        change = run.facts.get(f"{k}.change")
        worse = change is not None and change.direction == "worse"
        if r.status == "red" or r.warning or r.unusual or worse:
            out.append(k)
    return out


def template_claims(run: Run, config: dict) -> list[Claim]:
    specs = {k["id"]: k for k in config["kpis"]}
    out: list[Claim] = []

    def add(kind: str, kpi: str, text: str, cause: str | None = None) -> None:
        out.append(Claim(kind, kpi, text, cause, "template"))

    todo = notable(run)
    for k in todo:
        name, r = specs[k]["name"], run.kpis[k]
        d = run.facts[f"{k}.change"].direction
        moved = {
            "worse": f" It worsened by {{{k}.change}} against the earlier half-year.",
            "better": f" It improved by {{{k}.change}} against the earlier half-year.",
        }.get(d, "")
        add(
            "observation",
            k,
            f"{name} is {{{k}.value}} against a target of {{{k}.target}}."
            f"{moved}" + (" It is outside its usual range." if r.unusual else ""),
        )
        lead = {}
        for dim in ("product", "site"):
            parts = [
                f for f in run.facts.values() if f.id.startswith(f"{k}.driver.{dim}.")
            ]
            if parts:
                lead[dim] = max(parts, key=lambda f: abs(f.value))
                f = lead[dim]
                add(
                    "driver",
                    k,
                    f"{dim.capitalize()} {f.entity} accounts for {{{f.id}}} of that change and is at "
                    f"{{{k}.{dim}.{f.entity}}}.",
                )
        if r.warning:
            add(
                "forecast",
                k,
                f"If the recent trend holds, {name} reaches {{{k}.forecast}}, "
                "beyond its limit.",
            )
        if r.worst:
            add(
                "observation",
                k,
                f"The status comes from {r.worst}, at {{{k}.product.{r.worst}}}; "
                "the total hides it.",
            )
        if r.status == "red" or r.warning:
            f = next(iter(lead.values()), None)
            where = f" for {f.entity} ({{{f.id}}})" if f else ""
            add(
                "decision",
                k,
                f"{name}: {specs[k]['owner']} to agree a recovery plan{where} and a "
                f"date for returning to the target of {{{k}.target}}.",
            )
    for e in config["influences"]:
        a, b = e["from"], e["to"]
        if a in todo and b in todo:
            shared = {
                f.entity
                for f in run.facts.values()
                if f.kpi == a and f.kind == "driver"
            } & {
                f.entity
                for f in run.facts.values()
                if f.kpi == b and f.kind == "driver"
            }
            if shared:
                s = sorted(shared)[0]
                fa, fb = (
                    next(
                        i
                        for i in run.facts
                        if i.startswith(f"{k}.driver") and i.endswith(f".{s}")
                    )
                    for k in (a, b)
                )
                add(
                    "hypothesis",
                    b,
                    f"Possible link: {specs[a]['name']} and {specs[b]['name']} both "
                    f"worsened for {s} ({{{fa}}} and {{{fb}}}). {e['why']}.",
                    a,
                )
    return out


def facts_for_model(run: Run, config: dict) -> str:
    specs = {k["id"]: k for k in config["kpis"]}
    focus = notable(run)
    lines = []
    for k in focus:
        r = run.kpis[k]
        lines.append(
            f"\n{k} {specs[k]['name']} (owner: {specs[k]['owner']}; better when "
            f"{specs[k]['better']}; status {r.status}"
            + ("; outside its usual range)" if r.unusual else ")")
        )
        for f in run.facts.values():
            if f.kpi != k or (
                f.entity and f.kind == "value" and not _has_driver(run, f)
            ):
                continue
            d = f"; {f.direction}" if f.direction else ""
            lines.append(f"  {f.id} = {f.display}: {f.meaning}{d}")
    lines.append("\nLinks that may be used in a hypothesis (cause -> kpi):")
    lines += [
        f"  {e['from']} -> {e['to']}: {e['why']}"
        for e in config["influences"]
        if e["from"] in focus and e["to"] in focus
    ]
    held = [k for k, r in run.kpis.items() if r.status == "withheld"]
    lines.append(f"\nWithheld, do not discuss: {', '.join(held) or 'none'}")
    return "\n".join(lines)


def _has_driver(run: Run, f) -> bool:
    return any(
        g.kpi == f.kpi and g.kind == "driver" and g.entity == f.entity
        for g in run.facts.values()
    )


def chat(messages: list[dict], timeout: float = 180) -> str:
    """One call to any OpenAI-compatible endpoint (NVIDIA, Ollama, a gateway)."""
    base = os.environ.get("KPI_LLM_BASE_URL", "http://localhost:11434/v1")
    body = {
        "model": os.environ.get("KPI_LLM_MODEL", "qwen3:8b"),
        "messages": messages,
        "temperature": 0,
    }
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        json.dumps(body).encode(),
        {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ.get('KPI_LLM_API_KEY', 'none')}",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["choices"][0]["message"]["content"] or ""


def parse(reply: str) -> list[Claim]:
    """Claims from a model reply. Raises ValueError if it is not usable JSON."""
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the model did not return JSON")
    rows = json.loads(reply[start : end + 1]).get("claims")
    if not isinstance(rows, list):
        raise ValueError("the model returned no list of claims")
    out = []
    for r in rows:
        if isinstance(r, dict):
            cause = r.get("cause")
            out.append(
                Claim(
                    str(r.get("kind")),
                    str(r.get("kpi")),
                    str(r.get("text", "")),
                    str(cause) if cause else None,
                )
            )
    return out


def write_insights(
    run: Run, config: dict, verifier: Verifier, use_llm: bool
) -> tuple[list[Verdict], list[Verdict], str]:
    """Accepted verdicts, rejected verdicts, and a note on how they were made."""
    accepted: list[Verdict] = []
    rejected: list[Verdict] = []
    note = "Written from templates; no language model was used."
    if use_llm:
        model = os.environ.get("KPI_LLM_MODEL", "qwen3:8b")
        messages = [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": facts_for_model(run, config)},
        ]
        try:
            for attempt in range(2):
                reply = chat(messages)
                bad = []
                for v in map(verifier.check, parse(reply)):
                    if v.accepted:
                        if all(v.claim.text != a.claim.text for a in accepted):
                            accepted.append(v)
                    else:
                        bad.append(v)
                rejected += bad
                if not bad or attempt:
                    break
                fixes = "\n".join(
                    f"- {v.claim.text}\n  rejected: {'; '.join(v.reasons)}" for v in bad
                )
                messages += [
                    {"role": "assistant", "content": reply},
                    {
                        "role": "user",
                        "content": "These claims were rejected. Return JSON with "
                        f"corrected versions of only these:\n{fixes}",
                    },
                ]
            note = f"Written by {model}, then checked."
        except (OSError, ValueError, KeyError, TypeError) as exc:
            # The review must still go out when the model is down.
            note = f"{model} failed ({type(exc).__name__}: {exc}); templates used."
    # Nothing important may be missing just because the model left it out: add
    # each kind of statement the model did not get accepted for a KPI.
    have = {(v.claim.kpi, v.claim.kind) for v in accepted}
    filled = 0
    for v in map(verifier.check, template_claims(run, config)):
        c = v.claim
        hidden = run.kpis[c.kpi].worst  # a total that hides the entity behind it
        needed = hidden and f"product.{hidden}}}" in c.text and c.kind == "observation"
        if (c.kpi, c.kind) not in have or needed:
            (accepted if v.accepted else rejected).append(v)
            filled += v.accepted
    if use_llm:
        note += f" Templates added {filled} statements it left out."
    return accepted, rejected, note
