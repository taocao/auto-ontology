# SPDX-License-Identifier: Apache-2.0
"""kpi-trust run | eval | verify | approve | decide | export"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from kpi_trust import bridge, evals, pipeline, report, synth, warehouse


def _write_page(out: Path, rv: pipeline.Review) -> Path:
    folder = out / rv.run.period
    measured = out / "eval.json"
    page = folder / "review.html"
    page.write_text(
        report.html(
            rv,
            pipeline.approval(folder),
            pipeline.decisions(out / "decisions.jsonl"),
            json.loads(measured.read_text()) if measured.exists() else None,
        )
    )
    return page


def _saved(out: Path, period: str) -> pipeline.Review:
    """The saved review, rebuilt and compared with what is on disk."""
    folder = out / period
    con, run, config = pipeline.calculate(synth.generate())
    if run.to_json() != (folder / "run.json").read_text():
        raise SystemExit(
            f"{folder}/run.json does not match a fresh calculation. "
            "The data, the definitions or the file changed; run again."
        )
    bad = pipeline.replay(con, run)
    if bad:
        raise SystemExit(f"stored SQL no longer gives: {', '.join(bad)}")
    verifier = pipeline.Verifier(run, config, pipeline.entities(con))
    saved = json.loads((folder / "insights.json").read_text())

    def load(rows: list[dict]) -> list:
        return [verifier.check(pipeline.narrate.Claim(**r["claim"])) for r in rows]

    accepted = load(saved["accepted"])
    if any(not v.accepted for v in accepted):
        raise SystemExit("a saved statement no longer passes the claim rules")
    return pipeline.Review(
        run, accepted, load(saved["rejected"]), saved["note"], config
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="kpi-trust", description=__doc__)
    ap.add_argument("--out", type=Path, default=Path("out"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("run", help="calculate, write and check the monthly review")
    c.add_argument("--llm", action="store_true", help="let a model write the text")
    c = sub.add_parser("eval", help="measure whether the pipeline can be trusted")
    c.add_argument("--seeds", type=int, default=20)
    sub.add_parser("export", help="files for Auto-Ontology and Postgres")
    for name, text in (
        ("verify", "repeat every calculation and check of a saved review"),
        ("approve", "sign a review; any later change voids the signature"),
        ("decide", "record a decision and follow it up next month"),
    ):
        c = sub.add_parser(name, help=text)
        c.add_argument("period", help="for example 2026-11")
        if name == "approve":
            c.add_argument("--name", required=True)
            c.add_argument("--role", required=True)
        if name == "decide":
            c.add_argument("--kpi", required=True)
            c.add_argument("--text", required=True)
            c.add_argument("--owner", required=True)
            c.add_argument("--due", required=True, help="YYYY-MM-DD")
    a = ap.parse_args(argv)
    out: Path = a.out
    out.mkdir(parents=True, exist_ok=True)

    if a.cmd == "run":
        con, rv = pipeline.review(synth.generate(), a.llm, str(out / "techops.duckdb"))
        con.close()
        pipeline.save(rv, out / rv.run.period)
        page = _write_page(out, rv)
        for k, r in rv.run.kpis.items():
            f = rv.run.facts.get(f"{k}.value")
            print(f"{k}  {r.status:<9}{f.display if f else '; '.join(r.gate_reasons)}")
        print(f"\n{rv.note}")
        print(f"{len(rv.accepted)} statements accepted, {len(rv.rejected)} rejected")
        print(f"Page: {page}")
    elif a.cmd == "eval":
        data, text = evals.summary(a.seeds)
        (out / "eval.json").write_text(json.dumps(data, indent=1))
        (out / "eval.md").write_text(text)
        print(text)
        ok = (
            data["largest_gap"] < 1e-6
            and data["replay_failures"] == 0
            and data["faults_caught"] == data["faults"]
            and data["lies_caught"] == data["lies"]
        )
        return 0 if ok else 1
    elif a.cmd == "export":
        data = synth.generate()
        con, _, config = pipeline.calculate(data)
        (out / "postgres").mkdir(exist_ok=True)
        (out / "postgres" / "techops.sql").write_text(warehouse.postgres_script(data))
        doc = bridge.model_document(con, config)
        (out / "auto-ontology-model.yaml").write_text(
            yaml.safe_dump(doc, sort_keys=False)
        )
        print(f"{out}/postgres/techops.sql\n{out}/auto-ontology-model.yaml")
    else:
        rv = _saved(out, a.period)
        folder = out / a.period
        if a.cmd == "approve":
            pipeline.approve(folder, a.name, a.role)
            print(f"Approved by {a.name}, {a.role}")
        elif a.cmd == "decide":
            pipeline.add_decision(
                out / "decisions.jsonl", rv.run, a.kpi, a.text, a.owner, a.due
            )
            print("Decision recorded")
        else:
            print(
                f"{len(rv.run.facts)} facts and {len(rv.accepted)} statements still hold. "
                + ("Approved." if pipeline.approval(folder) else "Not approved.")
            )
        _write_page(out, rv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
