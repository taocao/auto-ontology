# SPDX-License-Identifier: Apache-2.0
import json

import pytest

from kpi_trust import cli, engine, evals, narrate, pipeline, synth, warehouse
from kpi_trust.verify import Claim, Verifier


@pytest.fixture(scope="module")
def ctx():
    con, rv = pipeline.review(synth.generate())
    return con, rv, Verifier(rv.run, rv.config, pipeline.entities(con))


def test_config_is_complete():
    config = warehouse.load_config()
    ids = {k["id"] for k in config["kpis"]}
    assert len(config["kpis"]) == len(ids) == 15
    checked = {c["table"] for c in config["checks"]}
    for k in config["kpis"]:
        assert set(k["basis"]) <= config["sources"].keys(), k["id"]
        assert set(k["depends_on"]) <= synth.TABLES.keys(), k["id"]
        assert k["owner"] and k["definition"] and k["question"]
        # The two thresholds must be on the right side of each other.
        assert (k["target"] > k["red"]) == (k["better"] == "higher"), k["id"]
    for e in config["influences"]:
        assert {e["from"], e["to"]} <= ids
    unchecked = {t for k in config["kpis"] for t in k["depends_on"] if t not in checked}
    # OOS results have no completeness check; the evaluation lists it as a gap.
    assert unchecked == {"veeva.oos"}


def test_second_calculation_agrees(ctx):
    _, rv, _ = ctx
    for k, v in evals.recompute(synth.generate()).items():
        if f"{k}.value" in rv.run.facts:
            assert rv.run.facts[f"{k}.value"].value == pytest.approx(v), k


def test_rerun_is_identical():
    a = pipeline.calculate(synth.generate())[1]
    b = pipeline.calculate(synth.generate())[1]
    assert a.to_json() == b.to_json()


def test_stored_sql_reproduces_every_fact(ctx):
    con, rv, _ = ctx
    assert pipeline.replay(con, rv.run) == []


def test_driver_parts_add_up_exactly():
    now = {"a": (10.0, 40.0), "b": (30.0, 50.0), "new": (1.0, 5.0)}
    before = {"a": (20.0, 40.0), "b": (25.0, 50.0), "gone": (2.0, 9.0)}
    parts = engine.drivers(now, before)
    total = 41 / 95 - 47 / 99
    assert sum(parts.values()) == pytest.approx(total)


def test_missing_file_withholds_and_is_never_described(ctx):
    _, rv, _ = ctx
    held = {k for k, r in rv.run.kpis.items() if r.status == "withheld"}
    assert held == set(synth.PLANTED["withheld"])
    assert not any(f.kpi in held for f in rv.run.facts.values())
    assert not any({v.claim.kpi, v.claim.cause} & held for v in rv.accepted)


@pytest.mark.parametrize("name", evals.FAULTS)
def test_broken_data(name):
    data = synth.generate(6, "clean")
    fault, expected = evals.FAULTS[name]
    fault(data)
    run = pipeline.calculate(data)[1]
    held = {k for k, r in run.kpis.items() if r.status == "withheld"}
    if name.startswith("KNOWN GAP"):
        assert not held  # if this fails the gap is closed: move it to the real list
    else:
        assert held == expected


@pytest.mark.parametrize("name,claim", evals.LIES, ids=[n for n, _ in evals.LIES])
def test_false_claims_are_rejected(ctx, name, claim):
    assert not ctx[2].check(claim).accepted


@pytest.mark.parametrize("claim", evals.TRUE_CLAIMS, ids=lambda c: c.text[:40])
def test_true_claims_are_accepted(ctx, claim):
    assert ctx[2].check(claim).reasons == []


def test_templates_pass_their_own_rules(ctx):
    _, rv, _ = ctx
    assert rv.rejected == []
    told = {v.claim.kpi for v in rv.accepted if v.claim.kind == "observation"}
    assert told == set(narrate.notable(rv.run))


def test_model_lies_are_dropped_and_gaps_filled(ctx, monkeypatch):
    _, rv, verifier = ctx
    reply = {
        "claims": [
            {"kind": "observation", "kpi": "S1", "text": "On time in full is 99%."},
            {
                "kind": "observation",
                "kpi": "Q1",
                "text": "Lot acceptance rate is {Q1.value}.",
            },
        ]
    }
    monkeypatch.setattr(narrate, "chat", lambda _: json.dumps(reply))
    ok, bad, _ = narrate.write_insights(rv.run, rv.config, verifier, True)
    assert all("99%" not in v.claim.text for v in ok)
    assert any("99%" in v.claim.text for v in bad)
    by_kpi = {v.claim.kpi: v.claim.source for v in ok if v.claim.kind == "observation"}
    # The model gave no decisions, projections or worst product, so they are added.
    kinds = {(v.claim.kpi, v.claim.kind) for v in ok}
    assert {("Q1", "decision"), ("Q6", "forecast"), ("Q1", "driver")} <= kinds
    assert any("{S2.product.Birch}" in v.claim.text for v in ok)
    assert by_kpi["Q1"] == "model" and by_kpi["S1"] == "template"


@pytest.mark.parametrize("reply", ["sorry", '{"claims": 3}', "{broken", "[]"])
def test_unusable_model_reply_falls_back(ctx, monkeypatch, reply):
    _, rv, verifier = ctx
    monkeypatch.setattr(narrate, "chat", lambda _: reply)
    ok, _, note = narrate.write_insights(rv.run, rv.config, verifier, True)
    assert ok and "templates used" in note


def test_approval_is_void_after_any_change(tmp_path, capsys):
    out = ["--out", str(tmp_path)]
    folder = tmp_path / "2026-11"
    cli.main([*out, "run"])
    assert "Draft, not approved" in (folder / "review.html").read_text()
    cli.main([*out, "approve", "2026-11", "--name", "A. Person", "--role", "Head"])
    assert "Approved</b> by A. Person" in (folder / "review.html").read_text()
    cli.main([*out, "verify", "2026-11"])
    f = folder / "insights.json"
    f.write_text(f.read_text().replace("Birch accounts", "Birch  accounts"))
    assert pipeline.approval(folder) is None
    run = folder / "run.json"
    run.write_text(run.read_text().replace('"value": 9', '"value": 8', 1))
    with pytest.raises(SystemExit, match="does not match"):
        cli.main([*out, "verify", "2026-11"])


def test_decisions_are_followed_up(tmp_path):
    out = ["--out", str(tmp_path)]
    cli.main([*out, "run"])
    cli.main(
        [*out, "decide", "2026-11", "--kpi", "S2", "--text", "Add a <second> source"]
        + ["--owner", "Head of Supply Chain", "--due", "2027-01-31"]
    )
    page = (tmp_path / "2026-11" / "review.html").read_text()
    assert "Add a &lt;second&gt; source" in page


def test_model_document_metrics_match_the_ledger(ctx):
    from kpi_trust import bridge

    con, rv, _ = ctx
    doc = bridge.model_document(con, rv.config)
    metrics = doc["semantic_layer"]["sql_attributes"]["manual"]
    assert len(metrics) == 15
    for m in metrics:
        fact = rv.run.facts.get(m["id"].removeprefix("kpi.") + ".value")
        if fact:
            sql = f"SELECT value FROM ({m['sql']}) WHERE month = DATE '2026-11-01'"
            assert con.execute(sql).fetchone()[0] == pytest.approx(fact.value), m["id"]


def test_unknown_kind_is_rejected(ctx):
    assert not ctx[2].check(Claim("poem", "S1", "{S1.value}")).accepted
