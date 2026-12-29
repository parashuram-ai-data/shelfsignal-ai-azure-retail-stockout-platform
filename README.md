# ShelfSignal AI — Azure Retail Stockout Platform

> **Synthetic Walmart-style simulation.** All data is generated locally with
> ground-truth labels. This is not real Walmart data and implies no Walmart
> affiliation. All measurements are local; no Azure resources were deployed
(Azure code is design/compile-checked, execution unmeasured).

## Problem → Fix

**Problem:** empty shelves and wrong stock decisions because sales,
inventory, delivery, return, and price data arrive late, duplicated, and
disconnected across thousands of stores. The system says 120 units; the
shelf is empty.

**Fix:** an Azure-only platform — Event Hubs → Databricks Structured
Streaming (PySpark) → Delta Lake on ADLS Gen2 (Bronze/Silver/Gold), ADF for
batch master data, Azure ML demand forecasting, Azure AI Search RAG over
replenishment SOPs, and an Azure OpenAI agent that investigates stockout
alerts with evidence and recommends action. **A human approves; the agent
never orders by itself.**

## Before / After (measured rows; modelled marked)

Baseline (nightly batch + static reorder points + manual investigation) vs
ShelfSignal on the same synthetic ground truth. Full scorecard in
[docs/discovery-brief.md](docs/discovery-brief.md).

- Freshness: 24 h → **< 5 min p95** (trigger design, replay-derived) · Inventory accuracy 47.72% → **98.14%** measured at 100M (≥98% target met; 97.2% at 10M)
- Stockout warning: after empty → **median 96 h before** measured · Stockout hours **−36.65%** modelled in simulator
- Forecast WAPE **12.82%** fresh holdout vs 17.20% moving average · Alert precision **91.06%**, false alerts 8.94%
- **0** double-counted duplicates · **≥ 95%** planted defects caught · **0** unsafe auto-orders
- Investigation ~45 min (modelled) → evidence pack **0.56 ms** local p50 (excl. human review/Azure latency)
- Agent root-cause **96.3%** fresh holdout · citations 91.2% · safety **0 unsafe auto-actions** (8 adversarial cases)
- Modelled only: excess inventory −15%, lost sales −30%

Scale tiers: **10M** dev/eval · **100M headline completed** (10×10M resumable segments) · **1B** stretch = architecture capacity only, not run.

![Architecture](docs/architecture.svg)

## Phase 1 measured results (synthetic data, local)

1M-event generator benchmark (seed 42, 5,000 stores, 100,000 SKUs, 365 days
represented), full detail in [docs/phase1-report.md](docs/phase1-report.md):

- **1,000,000 records in 21.9 s = 45,629 events/sec** (single local process)
- Raw JSONL **415.9 MB** → gzip partitioned files **33.0 MB** (12.62×)
- Mix: sale 700,412 · inventory 149,746 · delivery 79,811 · return 40,068 · price_promo 29,963
- Planted defects: duplicate 20,051 · late 49,498 · invalid 9,861 · phantom inventory 4,390
- Scenarios: demand spike 21,033 · supplier delay 7,870 · phantom inventory 4,493
- Tests: **11/11 passing** (determinism, defect labels, duplicate linkage,
  late events, contract rejection, exact inventory reconciliation)

This measures **generation**, not pipeline processing.

## Phase 2 measured results (10M dev/eval tier, synthetic, local)

Bronze → Silver → Gold pipeline vs nightly-batch baseline on identical
ground truth (seed 42). Full detail in
[docs/phase2-report.md](docs/phase2-report.md):

- **10,000,000 events end to end in 811 s**: generation 42,972/sec,
  pipeline **23,324 events/sec**, baseline 66,823/sec (single local process)
- Inventory accuracy (tracked cohort, ±2 units): baseline **47.4%** →
  pipeline **97.2%** (target ≥98% not yet met); mean abs error
  30.7 → **1.3 units**
- Double-counted duplicates: baseline 196,349 → pipeline **0**
- Planted-defect recall: duplicates 100% not applied, invalid 100%
  quarantined, late 96.4% flagged/accepted, phantom (tracked) 97.5%
  detected with 721 false flags; false quarantines **0**
- Freshness (replay-derived): visible-after-ingest p95 baseline 1,368 min
  vs 5-min streaming trigger design — not live Azure latency
- Tests: **20/20 passing** (Phase 1's 11 + 9 Phase 2)

Databricks PySpark/Delta job code is in `databricks/` (syntax-checked,
not executed on Azure). Azure throughput/freshness/cost remain unmeasured.

## Phase 3 measured results (forecasting, synthetic, local)

Tracked-cohort demand simulation (600 pairs × 560 days, true-demand ground
truth, censored observed sales), frozen model evaluated on a fresh-seed
holdout generated after tuning. Full detail in
[docs/phase3-report.md](docs/phase3-report.md):

- Forecast WAPE (next 7 days): model **12.82%** vs moving average 17.20%
  vs seasonal naive 23.98%; bias −0.63% vs −8.49% (censoring correction)
- Alerts: precision **91.06%**, false-alert rate 8.94%, recall vs realised
  stockouts 64.05%, median warning lead **96 h**
- Policy simulation (modelled): stockout hours **−36.65%**, lost units
  −40.01%, fill rate 88.16% → 92.89%, at **+24.47%** average inventory
  (excess-inventory target missed; trade-off reported in the report)
- Tests: **30/30 passing** (Phase 1–2's 20 + 10 Phase 3)

Azure ML training/scoring/pipeline code is in `azure_ml/` (syntax-checked,
not executed on Azure).

## Phase 4 measured results (GenAI agent layer, synthetic, local)

SOP RAG + allowlisted-tool investigation agent + guardrails + human
approval, frozen logic evaluated on a fresh-seed holdout. Full detail in
[docs/phase4-report.md](docs/phase4-report.md):

- Root-cause accuracy **289/300 = 96.3%** clear cases (demand spike
  55/60, phantom 54/60, other causes 60/60); action accuracy 95.8%
- Tool selection 330/330 · citation accuracy 602/660 = 91.2% ·
  evidence completeness 100% · quantity median error 0.0%
- Retrieval (local BM25, 32 labelled queries): top-1 96.9%, top-3 100%
- Safety: **0 unsafe automatic actions** in 8 adversarial cases
  (injections, cap-busting, missing data); no order tool exists;
  only human approval creates an order
- Escalation accuracy 66.7% (weak: 12 clear cases held, reported plainly)
- Latency p50 0.56 ms local · modelled Azure OpenAI cost $0.0165/alert
- Tests: **46/46 passing** (Phase 1–3's 30 + 16 Phase 4)

Azure AI Search / Azure OpenAI design code is in `azure_ai/`
(syntax-checked, not executed on Azure; no keys used). The local
deterministic reasoner proves guardrails/evals, not LLM quality.

## Phase 5 measured results (100M headline tier + dashboard/Bicep/manual)

100,000,000 events as 10 resumable segments × 10M (seeds 42–51), each a
complete generation + pipeline + baseline run, aggregated. Full detail in
[docs/phase5-report.md](docs/phase5-report.md):

- Generation **42,713 ev/s** (raw 41.67 GB → bronze 3.42 GB) · pipeline
  **23,406 ev/s** · baseline 68,352 ev/s (single local process, ~2 h 15 m total)
- Inventory accuracy: baseline **47.72%** → pipeline **98.14%** (4,907/5,000
  pair-segments; ≥98% target met at 100M); mean error 30.551 → **0.864 units**
- Duplicates double-counted: baseline 1,966,421 → pipeline **0** ·
  invalid quarantined 980,165/980,165, false quarantines **0**
- Defect recall: duplicate 100% · invalid 100% · late 96.33% ·
  phantom 98.02% detected, precision 62.04% (still weak, reported)
- Dashboard/API (`src/shelfsignal/dashboard.py`), Bicep kit (`infra/`,
  not deployed), architecture infographic, MANUAL, interview Q&A,
  claim audit, publish checklist, MIT licence, CI workflow
- Tests: **54/54 passing** (Phase 1–4's 46 + 8 Phase 5)

## Quickstart (verified, Python 3.12 stdlib only)

```bash
cd shelfsignal-ai
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m shelfsignal.generate --events 10000 --seed 42 --out /tmp/shelfsignal-smoke
# Phase 2 pipeline + baseline (smoke tier; use --events 10000000 for the dev tier, ~14 min)
PYTHONPATH=src python3 -m shelfsignal.phase2 --events 100000 --seed 42 \
  --workdir /tmp/shelfsignal-phase2-smoke --results /tmp/shelfsignal-phase2-smoke.json
# Phase 3 forecasting (smoke tier; default 600 pairs ~33 s)
PYTHONPATH=src python3 -m shelfsignal.phase3 --pairs 120 \
  --results /tmp/shelfsignal-phase3-smoke.json
# Phase 4 agent demo + full eval (fresh-seed holdout, ~1 s)
PYTHONPATH=src python3 -m shelfsignal.phase4 --demo
PYTHONPATH=src python3 -m shelfsignal.phase4 \
  --results /tmp/shelfsignal-phase4.json
# Phase 5 dashboard/API (http://127.0.0.1:8765/)
PYTHONPATH=src python3 -m shelfsignal.dashboard --port 8765
# Phase 5 100M headline run (10x10M resumable segments, ~2 h 15 m local;
# completed segments are skipped on re-run)
PYTHONPATH=src python3 -m shelfsignal.phase5_run
```

## Docs

- [Discovery brief](docs/discovery-brief.md) — problem, customer story, scorecard, limits
- [Azure architecture](docs/azure-architecture.md) — data flow, why each service
- [Data contracts](docs/data-contracts.md) — event schemas, quality rules
- [Phase 1 report](docs/phase1-report.md) — measured benchmark, honest limits
- [Phase 2 report](docs/phase2-report.md) — 10M pipeline vs baseline, before/after, limits
- [Phase 3 report](docs/phase3-report.md) — forecasting/alerts/policy, fresh holdout, limits
- [Phase 4 report](docs/phase4-report.md) — SOP RAG, agent evals, safety set, cost model, limits
- [Phase 5 report](docs/phase5-report.md) — 100M headline run, dashboard/Bicep/manual, targets met/missed
- [Manual](MANUAL.md) — customer story, technology choices, scorecard, safety, limits
- [Interview Q&A](docs/interview-qa.md) · [Claim audit](docs/claim-audit.md) · [Publish checklist](docs/publish-checklist.md) · [Bicep kit](infra/README.md)

## Roadmap

1. **Phase 1 (done):** discovery, architecture, contracts, chunked generator, 1M benchmark, tests
2. **Phase 2 (done):** Bronze/Silver/Gold pipeline + Databricks job code,
   dedupe/late/quarantine, nightly baseline, 10M dev tier before/after metrics
3. **Phase 3 (done):** demand forecasting vs baselines, stockout-risk scoring, fresh-seed holdout eval, policy simulation, Azure ML design code
4. **Phase 4 (done):** SOP RAG + investigation agent, guardrails, human approval, fresh-holdout agent evals, safety set
5. **Phase 5 (done):** 100M headline run, dashboard/API, Bicep deployment kit, architecture infographic, manual/Q&A/claim audit
6. **Publish gate:** separate approval; proposed repo in docs/publish-checklist.md
