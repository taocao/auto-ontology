# Trusted KPI insights for pharma technical operations

A working example of agent-written insights that executives can check. It covers
15 technical operations KPIs, from order delivery to batch quality.

**All data is made up.** The company, products, sites and performance are
fictional, and every target is illustrative. This repository is public: do not
add real company data, supplier names or confidential targets.

## The idea

A language model may choose words. It may not choose numbers.

```mermaid
flowchart LR
  S[SAP, Veeva, CMO files] --> C[Data checks]
  C --> O[Ontology: one set of names and joins]
  O --> K[15 KPI definitions]
  K --> L[Evidence ledger: value, SQL, id]
  L --> M[Model or template writes claims<br/>with evidence ids, no numbers]
  M --> V[Claim rules]
  V -->|pass| R[Review page]
  V -->|fail| X[Rejected, with the reason]
  R --> H[Named owner signs]
  C -->|a check fails| W[KPI withheld]
```

## Run it

You need [uv](https://docs.astral.sh/uv/). No database, API key or model.

```bash
cd demo/pharma-kpi
uv run kpi-trust eval      # measure whether it can be trusted, about 15 seconds
uv run kpi-trust run       # write out/2026-11/review.html
open out/2026-11/review.html
```

| Command | What it does |
|---|---|
| `run --llm` | Lets a language model write the text. Default: Ollama on this machine |
| `verify 2026-11` | Repeats every calculation and check of a saved review |
| `approve 2026-11 --name "…" --role "…"` | Signs it. Any later change voids the signature |
| `decide 2026-11 --kpi S2 --text "…" --owner "…" --due 2027-01-31` | Records a decision to follow up |
| `export` | Writes the files for Postgres and Auto-Ontology |

For another model, set `KPI_LLM_BASE_URL`, `KPI_LLM_MODEL` and `KPI_LLM_API_KEY`
(any OpenAI-compatible endpoint). The facts are sent to that endpoint.

## Use it with Auto-Ontology

Auto-Ontology serves the same definitions to people and agents. Import the model
**before** you connect the database; the other order is refused as a conflict.

```bash
uv run kpi-trust export
docker compose up -d
```

1. Import `out/auto-ontology-model.yaml` with `POST /api/model/import`.
2. Add the connection
   `postgresql://kpi_reader:demo-only@host.docker.internal:5441/techops`.
3. Review and certify the 15 KPI definitions in the UI.

`./integration/run.sh` checks this hand-over against a throwaway Postgres: the
import, the connection, and that each stored KPI definition returns the number
in the ledger. It does not test answers from Auto-Ontology's chat.

## Where things are

| Path | Purpose |
|---|---|
| `kpi_trust/config/kpis.yaml` | KPI definitions, owners, targets, links between KPIs, data checks |
| `kpi_trust/config/canonical.sql` | The ontology's data side: three systems, one vocabulary |
| `kpi_trust/synth.py` | Made-up source data, with planted problems as the answer key |
| `kpi_trust/quality.py` | Data checks, and which KPIs they withhold |
| `kpi_trust/engine.py` | KPI values, change, drivers, projections, evidence ledger |
| `kpi_trust/narrate.py` | Templates, and the prompt for a model |
| `kpi_trust/verify.py` | The claim rules |
| `kpi_trust/evals.py` | The trust measurements |
| `kpi_trust/bridge.py` | Export to Auto-Ontology |

Tests: `uv run pytest -q`.

## What it does not do

- The claim rules cannot judge tone, advice, or what was left out. A person signs.
- Approval records a typed name. It is not an electronic signature under
  21 CFR Part 11.
- Missing records that leave valid data behind can pass the checks. The
  evaluation lists one such case.
- Projections from monthly totals are weak. The evaluation reports how often the
  early warning works.
- The data is far cleaner than real SAP or Veeva extracts, so the results here
  show that the method works, not how well it will do on real data.
- Not validated for GxP use.

## Sources for the KPI definitions

- FDA, *Submission of Quality Metrics Data*, revised draft guidance, 2016:
  <https://www.fda.gov/media/93012/download>
- *Benchmarking the Quality Practices of Global Pharmaceutical Manufacturing*,
  2022: <https://pmc.ncbi.nlm.nih.gov/articles/PMC9589742/>

`kpis.yaml` names the source of each KPI. Those without a public standard are
marked `PRACTICE`.
