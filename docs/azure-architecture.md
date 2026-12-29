# ShelfSignal AI — Azure Architecture (Phases 1–4 local, Azure design code)

Azure-only. Phase 1 built the local data foundation; Phase 2 built the
Bronze → Silver → Gold pipeline locally plus Databricks job code
(`databricks/`); Phase 3 built forecasting/stockout-risk locally plus
Azure ML design code (`azure_ml/`); Phase 4 built the SOP RAG +
investigation agent locally plus Azure AI design code (`azure_ai/`). No Azure resources exist yet and none
will be created
without separate approval. Azure execution, throughput, freshness and cost
are **unmeasured**; only the local runner is measured (Phase 2 report).

## Complete data flow

```mermaid
flowchart LR
    POS[Store POS / inventory / returns] --> EH[Azure Event Hubs]
    SUP[Supplier deliveries] --> EH
    PRICE[Pricing service] --> EH
    MASTER[Product / store / supplier master files] --> ADF[Azure Data Factory<br/>batch only]
    EH --> DBX[Azure Databricks<br/>Structured Streaming, PySpark]
    ADF --> ADLS[(ADLS Gen2)]
    DBX --> BRONZE[Bronze Delta<br/>raw events]
    BRONZE --> SILVER[Silver Delta<br/>clean, deduped, late-handled]
    SILVER --> GOLD[Gold Delta<br/>stock, velocity, risk features]
    SILVER --> QUAR[Quarantine table<br/>bad records + reasons]
    GOLD --> AML[Azure ML<br/>demand forecast, stockout risk]
    AML --> ALERTS[High-risk alerts]
    SOP[Replenishment SOPs / supplier rules] --> SEARCH[Azure AI Search<br/>RAG with citations]
    ALERTS --> AGENT[Azure OpenAI agent<br/>approved tools only]
    SEARCH --> AGENT
    GOLD --> AGENT
    AGENT --> HUMAN{Human planner<br/>approve / edit / reject}
    HUMAN --> ACTION[Replenishment task<br/>+ audit log]
    GOLD --> PBI[Power BI dashboard]
    PURVIEW[Microsoft Purview: lineage/governance] -.-> ADLS
    MONITOR[Azure Monitor / App Insights] -.-> DBX
    MONITOR -.-> AGENT
```

## Why each service (plain words)

- **Azure Event Hubs** — the high-speed inbox for live events. It absorbs
  bursts from thousands of stores so nothing is lost when sales spike.
  Partitioned by store for scale and store-level ordering.
- **Azure Databricks Structured Streaming (PySpark)** — the worker that
  continuously reads events in micro-batches, cleans them, removes
  duplicates by `event_id`, applies watermarks for late events, and merges
  into Delta tables idempotently, so replays never double-count.
- **Delta Lake on ADLS Gen2** — reliable lakehouse storage. Bronze keeps raw
  truth, Silver is trusted/clean, Gold is planner-ready aggregates.
  Time travel makes every number auditable.
- **Azure Data Factory** — batch only: product/store/supplier master files
  and scheduled loads. It is deliberately *not* the streaming engine.
- **Azure ML** — demand forecasting and stockout-risk scoring on Gold
  features; evaluated against a moving-average baseline (WAPE).
- **Azure AI Search** — RAG over replenishment SOPs and supplier rules so
  agent recommendations cite the actual policy clause.
- **Azure OpenAI agent** — investigates only high-risk exceptions (thousands
  of alerts, not 100M LLM calls) using approved read-only tools; outputs
  root cause, evidence, recommendation, confidence. Human approval gates
  every action; unsafe automatic orders target is zero.
- **Azure Container Apps + FastAPI** — hosts the agent/API layer.
- **Power BI** — store/supply-chain dashboard and before/after scorecard.
- **Microsoft Purview** — catalog, lineage, governance.
- **Entra ID, Key Vault, Private Endpoints** — identity, secrets, network isolation.
- **Azure Monitor + Application Insights** — pipeline lag, data-quality,
  model, and agent observability/alerting.
- **Bicep** — infrastructure as code (Phase 5 deployment kit).

## Why Event Hubs + Databricks, not Azure Stream Analytics

Stream Analytics is simpler SQL streaming, but Databricks gives PySpark
control for complex joins, stateful deduplication, Delta MERGE, forecasting
feature pipelines, and AI integration in one platform — the senior-level
depth this project demonstrates. Stream Analytics remains the documented
alternative for simple aggregations.

## Streaming correctness design

- Idempotency key: `event_id`; Delta `MERGE` makes replay safe.
- Watermark on `event_time_epoch` for late events; too-late events go to a
  late-data table with reasons, never silently dropped.
- Checkpointing in ADLS Gen2 for safe restart.
- Schema/contract validation at Silver; failures quarantined with reasons.
- Dead-letter path for poison records so one bad event cannot stall a partition.

## Phase 2 local ↔ Azure mapping

| Concern | Azure target (design code) | Local Phase 2 runner (measured) |
|---|---|---|
| Live ingestion | Azure Event Hubs, partitioned by `store_id` | Bronze landing partitioned by `ingest_day`, replayed in ingest order |
| Streaming engine | Databricks Structured Streaming (PySpark), 5-min trigger (`databricks/01_bronze_to_silver.py`) | `src/shelfsignal/pipeline.py`, chunked micro-batch replay, same 5-min trigger design for freshness accounting |
| Bronze | Delta Lake on ADLS Gen2, raw events | gzip JSONL partitions (stdlib only; no Parquet locally) |
| Contract validation | Spark expressions mirroring `contracts.py`, quarantine Delta table | `fast_validate` (equivalence-tested vs `contracts.validate_event`), quarantine JSONL + reason codes |
| Deduplication | `dropDuplicatesWithinWatermark(["event_id"])` + Delta `MERGE` on `event_id` | Bounded 2-day dedupe window by `event_id`; replay inside the window is idempotent (unit-tested). Azure MERGE is not window-bounded — a real difference, documented |
| Late data | `withWatermark("event_time", "7 days")` | Watermark = max event_time seen; allowed lateness 7 days; too-late → quarantine `too_late`, never silently dropped |
| Silver | Delta, partitioned by `event_type`, labels absent | gzip JSONL by `event_type`, ground-truth labels stripped, `ingest_lag_seconds`/`is_late_arrival` added |
| Gold stock | Delta `MERGE` upsert per store-SKU (`databricks/02_silver_to_gold.py`) | Delta-accounting estimate for the 500-pair tracked cohort + bounded store/SKU/category/supplier aggregates |
| Gold velocity/risk inputs | 7d/30d velocity, days of cover, supplier delay tables | Same features computed for tracked cohort; supplier aggregates global. No forecast model yet (Phase 3) |
| Batch master data | ADF (batch only) | Not in Phase 2 local scope; baseline module models the nightly ADF-style batch |
| Checkpointing | ADLS Gen2 checkpoints | Deterministic replay from bronze partitions; dedupe window makes reprocessing safe |

## Phase 2 streaming policy (implemented locally, mirrored in Databricks code)

- **Late-arrival flag:** `ingest_time - event_time > 30 min`.
- **Allowed lateness:** 7 days behind the watermark; later than that is
  quarantined as `too_late` with the gap recorded.
- **Dedupe window:** 2 days of ingest time (simulated duplicates arrive
  within 1 hour). State is evicted continuously, so memory stays bounded.
- **Phantom suspicion:** inventory report exceeding the delta-accounting
  estimate by more than 15 units does not become the new anchor; it raises a
  cycle-count flag. The system never silently corrects stock.
- **Freshness accounting:** pipeline available-time = ingest_time + 5-minute
  trigger (design); baseline visible-time = next 02:00 UTC batch. Both are
  replay-derived from record timestamps, not live Azure latency.

## Phase 3 local ↔ Azure ML mapping

| Concern | Azure target (design code) | Local Phase 3 runner (measured) |
|---|---|---|
| Training data | Gold Delta features via Azure ML feature store (`azure_ml/train_forecast.py`) | Tracked-cohort demand simulation, Gold-style features (`src/shelfsignal/demand_sim.py`, `forecast.py`) |
| Model | Registered Azure ML model; ridge now, GBM swap only after holdout comparison | Stdlib log-linear ridge, censored-demand correction, frozen after tune split |
| Evaluation gate | Pipeline fails if holdout WAPE does not beat moving-average baseline (`azure_ml/pipeline.py`) | Time split + fresh-seed holdout generated after freezing; headline = fresh holdout |
| Scoring | Azure ML batch scoring into alerts Delta table (`azure_ml/score_forecast.py`) | Daily alert scoring, horizon = lead time + 3 days, threshold frozen from tune split |
| Serving | Alerts to Phase 4 agent / human approval queue; Power BI | Alert + policy simulation reports; no orders placed |
| Monitoring | Azure Monitor drift/WAPE/alert-precision monitors, weekly retrain trigger | Not yet; Phase 5 deployment kit |

Azure ML execution, throughput and cost are unmeasured; only the local
model's forecast/alert/policy numbers in `docs/phase3-report.md` are
measured, on synthetic data.

## Phase 4 local ↔ Azure AI mapping

| Concern | Azure target (design code) | Local Phase 4 runner (measured) |
|---|---|---|
| SOP index | Azure AI Search index, chunk fields + vector field (`azure_ai/search_index.py`) | 29 synthetic SOP section chunks in memory (`src/shelfsignal/sops.py`) |
| Embeddings | Azure OpenAI embeddings at ingestion | None; BM25 keyword retrieval only |
| Retrieval | Hybrid keyword + vector + semantic ranker (`azure_ai/search_query.py`) | Stdlib BM25, heading-boosted; top-1 96.9% / top-3 100% on 32 labelled queries |
| Agent reasoning | Azure OpenAI structured outputs + tool calling (`azure_ai/openai_agent.py`) | Deterministic offline reasoner, same tool schemas/evidence-pack contract |
| Tools | Allowlisted typed tools over Gold/alerts; no order tool | Same allowlist over simulated case data; forbidden-tool absence unit-tested |
| Hosting | Azure Container Apps + FastAPI, Entra ID, Key Vault, App Insights | Local Python process; hash-chained audit log; redaction before logging |
| Human gate | Planner approval queue; maker-checker above $10k | `ApprovalGate` state machine; only human `approve()` creates an order |
| Cost | Modelled $0.0165/investigation (assumptions in Phase 4 report) | $0 local; latency p50 0.56 ms measured |

Azure AI Search / Azure OpenAI execution, latency and cost are
unmeasured; only the local reasoner/retrieval numbers in
`docs/phase4-report.md` are measured, on synthetic data. Bulk-first
principle: the LLM runs on alert exceptions only, never per raw event.
