# Publish checklist

Published 30 Dec 2026 with Parashuram's explicit approval.

## Proposed repo

- **Name:** `shelfsignal-ai-azure-retail-stockout-platform`
- **Description:** Azure retail stockout platform (synthetic Walmart-style
  data): Event Hubs → Databricks Structured Streaming → Delta Lake,
  Azure ML forecasting, Azure AI Search RAG + Azure OpenAI agent with
  human approval. Measured before/after; 100M-event headline tier.
- **Topics:** azure, azure-databricks, pyspark, delta-lake, event-hubs,
  azure-data-factory, azure-machine-learning, azure-openai, rag,
  ai-agents, data-engineering, forecasting, human-in-the-loop

## Pre-publish gates

- [x] Parashuram approves publishing (separate gate)
- [x] Repo name availability checked live on GitHub
- [x] README numbers re-audited against results/*.json (claim-audit.md)
- [x] Synthetic-data labelling present in README, MANUAL, dashboard, SVG
- [x] No secrets anywhere (grep + infra tests green)
- [x] Generated data excluded via .gitignore; only reports/Gold kept
- [x] CI workflow present (.github/workflows/ci.yml), first run verified live
- [x] Architecture SVG renders in README
- [x] MIT LICENSE present
- [ ] Landing page / resume / profile updates approved separately

## Exact file list

- `.github/workflows/ci.yml`
- `.gitignore`
- `LICENSE`
- `MANUAL.md`
- `README.md`
- `azure_ai/openai_agent.py`
- `azure_ai/search_index.py`
- `azure_ai/search_query.py`
- `azure_ml/pipeline.py`
- `azure_ml/score_forecast.py`
- `azure_ml/train_forecast.py`
- `databricks/01_bronze_to_silver.py`
- `databricks/02_silver_to_gold.py`
- `docs/architecture.svg`
- `docs/azure-architecture.md`
- `docs/claim-audit.md`
- `docs/data-contracts.md`
- `docs/discovery-brief.md`
- `docs/interview-qa.md`
- `docs/phase1-report.md`
- `docs/phase2-report.md`
- `docs/phase3-report.md`
- `docs/phase4-report.md`
- `docs/phase5-report.md`
- `docs/publish-checklist.md`
- `infra/README.md`
- `infra/main.bicep`
- `infra/main.parameters.json`
- `pyproject.toml`
- `results/phase1-benchmark.json`
- `results/phase2-results.json`
- `results/phase3-results.json`
- `results/phase4-results.json`
- `results/phase5-100m.json`
- `results/phase5-seg0.json`
- `results/phase5-seg1.json`
- `results/phase5-seg2.json`
- `results/phase5-seg3.json`
- `results/phase5-seg4.json`
- `results/phase5-seg5.json`
- `results/phase5-seg6.json`
- `results/phase5-seg7.json`
- `results/phase5-seg8.json`
- `results/phase5-seg9.json`
- `src/shelfsignal/__init__.py`
- `src/shelfsignal/agent.py`
- `src/shelfsignal/agent_cases.py`
- `src/shelfsignal/baseline.py`
- `src/shelfsignal/contracts.py`
- `src/shelfsignal/dashboard.py`
- `src/shelfsignal/demand_sim.py`
- `src/shelfsignal/forecast.py`
- `src/shelfsignal/generate.py`
- `src/shelfsignal/generator.py`
- `src/shelfsignal/guardrails.py`
- `src/shelfsignal/phase2.py`
- `src/shelfsignal/phase3.py`
- `src/shelfsignal/phase4.py`
- `src/shelfsignal/phase5_run.py`
- `src/shelfsignal/pipeline.py`
- `src/shelfsignal/reconciliation.py`
- `src/shelfsignal/replenishment.py`
- `src/shelfsignal/sops.py`
- `tests/test_phase2.py`
- `tests/test_phase3.py`
- `tests/test_phase4.py`
- `tests/test_phase5.py`
- `tests/test_shelfsignal.py`

Excluded: `data/` (generated, gitignored), progress/log files, caches.
