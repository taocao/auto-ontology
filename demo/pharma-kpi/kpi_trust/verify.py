# SPDX-License-Identifier: Apache-2.0
"""The gate between a language model and an executive.

A claim is text with {fact id} placeholders. The model never writes a number:
the renderer fills placeholders from the ledger after the claim has passed every
rule here. The rules are plain code, so the same claim always gets the same
verdict. When a rule is unsure it rejects.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from kpi_trust.engine import Run

KINDS = ("observation", "driver", "forecast", "hypothesis", "decision")
MEASURED = ("observation", "driver", "forecast")

TOKEN = re.compile(r"\{([^{}]*)\}")
NUMBER_WORDS = re.compile(
    r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"dozens?|hundreds?|thousands?|millions?|half|halved|doubled?|twice|tripled?|"
    r"thirds?|quarters?|percent|majority|most|nearly all|almost all)\b",
    re.I,
)
CAUSAL = re.compile(
    r"\b(because|caus\w+|due to|driven by|led to|leads to|leading to|"
    r"results? (?:of|in|from)|resulting|explains?|thanks to|owing to|"
    r"factors?|contribut\w+|responsible|impact\w*|affect\w*|behind|root)\b",
    re.I,
)
CERTAIN = re.compile(
    r"\b(will|certain(?:ly)?|definite(?:ly)?|guarantee\w*|prove[ns]?|proof|"
    r"confirm\w*|undoubtedly|clearly|always|never|must)\b",
    re.I,
)
WORSE = re.compile(r"\b(worse\w*|deteriorat\w+|slipped|weaken\w*)\b", re.I)
BETTER = re.compile(r"\b(better|improv\w+|recover\w*|strengthen\w*)\b", re.I)
UP = re.compile(
    r"\b(rose|rising|risen|increas\w+|higher|grew|grow\w*|climb\w*)\b", re.I
)
DOWN = re.compile(
    r"\b(fell|fall\w*|drop\w*|decreas\w+|declin\w+|lower|reduc\w+|shrank|down from|down by)\b",
    re.I,
)
STATUS = re.compile(r"\b(red|amber|green)\b", re.I)
GOOD_TARGET = re.compile(r"\b(on target|meets? (?:its |the )?target)\b", re.I)
MISS_TARGET = re.compile(r"\b(off target|miss\w* (?:its |the )?target)\b", re.I)
UNUSUAL = re.compile(r"\b(unusual\w*|outside (?:its |the )?usual range)\b", re.I)
STARTERS = set(
    "a an after agree all and approve ask assign at before both by check confirm "
    "consider decide each every for from give hold if in investigate it its no not "
    "now of on our over place possible prioritise prioritize product protect recent request "
    "review set site since start stock the there these this to under we what when where "
    "whether while with within worth".split()
)


@dataclass
class Claim:
    kind: str
    kpi: str
    text: str
    cause: str | None = None
    source: str = "model"  # model | template


@dataclass
class Verdict:
    claim: Claim
    accepted: bool
    reasons: list[str] = field(default_factory=list)


def tokens(text: str) -> list[str]:
    return TOKEN.findall(text)


class Verifier:
    def __init__(self, run: Run, config: dict, entities: set[str]) -> None:
        self.run = run
        self.entities = entities
        self.kpis = {k["id"]: k for k in config["kpis"]}
        self.edges = {(e["from"], e["to"]) for e in config["influences"]}
        words = " ".join(
            f"{k['name']} {k['owner']} {k['group']} {k['definition']} {k['question']}"
            for k in config["kpis"]
        ) + " ".join(e["why"] for e in config["influences"])
        self.known = {w.lower() for w in re.findall(r"[A-Za-z]+", words)} | STARTERS
        self.proper = {
            w
            for k in config["kpis"]
            for w in re.findall(r"\b[A-Z][A-Za-z]*", f"{k['name']} {k['owner']}")
        } | {"KPI", "SAP", "Veeva"}

    def check(self, claim: Claim) -> Verdict:
        why = list(self._reasons(claim))
        return Verdict(claim, not why, why)

    def _reasons(self, c: Claim):
        if c.kind not in KINDS:
            yield f"unknown claim kind {c.kind!r}"
            return
        if c.kpi not in self.kpis:
            yield f"unknown KPI {c.kpi!r}"
            return
        allowed = {c.kpi}
        if c.kind == "hypothesis":
            yield from self._hypothesis(c)
            if c.cause:
                allowed.add(c.cause)
        for k in sorted(allowed & self.kpis.keys()):
            if self.run.kpis[k].status == "withheld":
                yield f"{k} is withheld because its data failed a check"

        ids = tokens(c.text)
        missing = [i for i in ids if i not in self.run.facts]
        if missing:
            yield f"no such evidence: {', '.join(missing)}"
        cited = [self.run.facts[i] for i in ids if i in self.run.facts]
        if not cited:
            yield "cites no evidence"
        foreign = {f.kpi for f in cited} - allowed
        if foreign:
            yield f"cites another KPI: {', '.join(sorted(foreign))}"

        text = TOKEN.sub(" ", c.text)
        if "{" in text or "}" in text:
            yield "broken placeholder"
        bare = re.sub("right first time|half-year", " ", text, flags=re.I)
        if re.search(r"\d", bare) or NUMBER_WORDS.search(bare):
            yield "contains a number or quantity that is not from the ledger"
        if CERTAIN.search(text):
            yield "claims certainty"
        if c.kind != "hypothesis" and CAUSAL.search(text):
            yield "states a cause; only a hypothesis may suggest one"
        yield from self._targets(c)
        yield from self._names(c, text, cited, allowed)
        if c.kind in MEASURED:
            yield from self._direction(c, text, cited)
        yield from self._status(c, text)
        kinds = {f.kind for f in cited}
        if c.kind == "driver" and "driver" not in kinds:
            yield "a driver claim must cite a driver fact"
        if c.kind == "forecast" and "forecast" not in kinds:
            yield "a forecast claim must cite a forecast fact"
        if c.kind not in ("forecast", "decision") and "forecast" in kinds:
            yield "a projection may only be cited by a forecast or a decision"

    def _targets(self, c: Claim):
        """A target must be called a target, and nothing else may be."""
        for m in TOKEN.finditer(c.text):
            f = self.run.facts.get(m.group(1))
            if f is None:
                continue
            before = TOKEN.sub(" ", c.text[: m.start()])[-25:].lower()
            after = TOKEN.sub(" ", c.text[m.end() :])[:12].lower()
            if f.kind == "target" and "target" not in before + after:
                yield f"does not say that {f.id} is a target"
            if f.kind != "target" and re.search(r"target (of|is|was) $", before):
                yield f"calls {f.id} a target"

    def _hypothesis(self, c: Claim):
        if not c.cause or (c.cause, c.kpi) not in self.edges:
            yield f"the ontology has no link from {c.cause} to {c.kpi}"
            return
        named = {}
        for k in (c.cause, c.kpi):
            if self._fact(f"{k}.change") != "worse":
                yield f"{k} has not worsened, so there is nothing to link"
            named[k] = {
                f.entity
                for f in self.run.facts.values()
                if f.kpi == k and f.kind == "driver"
            }
        if not named[c.cause] & named[c.kpi]:
            yield "the two KPIs do not share a product or site behind their change"

    def _fact(self, fid: str) -> str | None:
        f = self.run.facts.get(fid)
        return f.direction if f else None

    def _names(self, c: Claim, text: str, cited: list, allowed: set[str]):
        mentioned = {e for e in self.entities if re.search(rf"\b{e}\b", text, re.I)}
        evidenced = {f.entity for f in cited if f.entity}
        if mentioned - evidenced:
            yield f"names {', '.join(sorted(mentioned - evidenced))} without evidence"
        if evidenced - mentioned:
            yield f"cites {', '.join(sorted(evidenced - mentioned))} without naming it"
        if c.kind != "hypothesis" and len(mentioned) > 1:
            yield "names more than one product or site; split the claim"
        for k, spec in self.kpis.items():
            if k not in allowed and re.search(
                rf"\b{re.escape(spec['name'])}\b", text, re.I
            ):
                yield f"talks about {spec['name']}, which is a different KPI"
        ok = self.proper | self.entities
        for m in re.finditer(r"\b[A-Z][A-Za-z]*", text):
            w = m.group()
            before = text[: m.start()].rstrip()
            starts = not before or before[-1] in ".!?:"
            if w in ok or (starts and w.lower() in self.known):
                continue
            yield f"unknown name {w!r}"

    def _direction(self, c: Claim, text: str, cited: list):
        moves = [f for f in cited if f.kind in ("change", "driver", "forecast")]
        ids = {f.id for f in cited}
        if {f"{c.kpi}.value", f"{c.kpi}.previous"} <= ids:
            # "from {previous} to {value}" shows the change without citing it.
            moves.append(self.run.facts[f"{c.kpi}.change"])
        for pattern, want in ((WORSE, "worse"), (BETTER, "better")):
            m = pattern.search(text)
            if m and not any(f.direction == want for f in moves):
                yield f"says {m.group()!r} but no cited fact shows that"
        for pattern, sign in ((UP, 1), (DOWN, -1)):
            m = pattern.search(text)
            if not m:
                continue
            base = self.run.facts.get(f"{c.kpi}.value")
            ok = any(
                (f.value - base.value if f.kind == "forecast" else f.value) * sign > 0
                and f.direction != "flat"
                for f in moves
            )
            if not ok:
                yield f"says {m.group()!r} but no cited fact shows that"

    def _status(self, c: Claim, text: str):
        actual = self.run.kpis[c.kpi].status
        for m in STATUS.finditer(text):
            if m.group().lower() != actual:
                yield f"says {m.group().lower()} but the status is {actual}"
        if GOOD_TARGET.search(text) and actual != "green":
            yield f"says on target but the status is {actual}"
        if UNUSUAL.search(text) and not self.run.kpis[c.kpi].unusual:
            yield "says unusual but the KPI is within its usual range"
        if MISS_TARGET.search(text) and actual == "green":
            yield "says off target but the status is green"


def render(run: Run, text: str) -> str:
    return TOKEN.sub(lambda m: run.facts[m.group(1)].display, text)
