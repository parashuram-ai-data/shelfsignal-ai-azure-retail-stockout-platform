# ShelfSignal AI — Manual

> **Synthetic Walmart-style simulation.** Every dataset, SOP, and case in
> this project is generated locally with ground-truth labels. This is not
> real Walmart data, implies no Walmart affiliation, and no Azure resource
> has been deployed. Local results are measured; Azure behaviour is
> designed and code-checked only, never claimed as measured.

## 1. The customer story

A retailer with 5,000 stores and 100,000 SKUs keeps hitting the same
failure: the system says a product has 120 units, the shelf is empty.
Sales spiked during a promotion, a supplier delivery slipped, return
records were duplicated, inventory updates arrived late — and nobody saw
it until customers complained. The opposite failure also costs money:
over-ordering blocks cash in excess stock and perishables expire.

ShelfSignal answers three questions continuously:

1. **What is the true stock right now?** (streaming data platform)
2. **Which products run out soon, where, and how sure are we?** (forecasting)
3. **Why is it happening and what should we do?** (GenAI investigation)

A human planner approves every order. The agent recommends with evidence;
it has no order-placement tool at all.

## 2. Architecture and data flow

See [docs/architecture.svg](docs/architecture.svg) for the illustrated
version and [docs/azure-architecture.md](docs/azure-architecture.md) for
the full design. In short:

```
Store events ──► Azure Event Hubs ──► Databricks Structured Streaming
Master data ───► Azure Data Factory ─┘        (PySpark, Delta Lake)
                                                    │ Bronze→Silver→Gold
SOPs ──────────► Azure AI Search (RAG)              ▼
                              Azure ML forecast + stockout-risk alerts
                                                    ▼
                              Azure OpenAI agent (allowlisted tools,
                              evidence pack, SOP citations)
                                                    ▼
                              Human approval queue (Container Apps)
                                                    ▼
                              Order only after explicit human approval
```

Locally, the same logic runs as stdlib Python: chunked generator →
Bronze/Silver/Gold pipeline → ridge forecaster → BM25 SOP retrieval →
deterministic offline reasoner → approval gate → dashboard/API
(`src/shelfsignal/dashboard.py`). The local↔Azure mapping table is in
[docs/azure-architecture.md](docs/azure-architecture.md).

## 3. Every technology: what, why, alternatives, effect

| Technology | What it is | Why chosen over alternatives | Effect on outcome |
|---|---|---|---|
| Azure Event Hubs | Managed event-streaming inbox | Native Azure, partition keys by store, Capture to lake; Kafka would add a second platform to operate | Live events buffered safely at retail scale; replay within 7-day retention |
| Databricks Structured Streaming + PySpark | Continuous micro-batch stream processing | Complex joins, Delta MERGE, ML integration in one platform; Stream Analytics is SQL-only and less controllable | Dedupe, watermarks, late-event handling with exactly-once *effect* via idempotent merge |
| Delta Lake on ADLS Gen2 | Versioned lakehouse tables on Azure storage | ACID merges and time travel over plain Parquet; cheaper than a warehouse for raw history | Bronze/Silver/Gold medallion with quarantine and replay |
| Azure Data Factory | Scheduled batch orchestration | Right tool for nightly master data; wrong tool for streaming, so it is batch-only here | Supplier/product/store data lands reliably without touching the live path |
| Azure Machine Learning | Model training/scoring platform | Managed training, endpoints, drift monitoring next to the lakehouse | Demand forecast + stockout risk scored from Gold features |
| Azure AI Search | Hybrid keyword + vector search with semantic ranking | Citations to exact SOP sections; a raw vector DB would need more plumbing for hybrid ranking | Agent recommendations grounded in replenishment rules |
| Azure OpenAI | LLM with structured outputs + tool calling | Azure-native, Entra ID auth, content filters; model only on alert exceptions, never per event | Root-cause evidence packs at ~$0.0165/alert modelled cost |
| Container Apps | Serverless containers | Scales the approval API to zero-ish cost; simpler than AKS for one service | Dashboard/API + approval queue hosting |
| Key Vault + Entra ID | Secrets and identity | Managed identities everywhere; OpenAI key auth disabled in Bicep | No secrets in code, parameters, or images |
| Purview + Monitor/App Insights | Governance and observability | Lineage from ADF/Databricks; lag/quality/agent traces in one place | Auditable pipelines, alerting on data-quality spikes |
| Bicep | Azure-native infrastructure as code | First-party, no state file to manage like Terraform | Repeatable deploy/rollback (`infra/`) |

## 4. Before / after scorecard

Baseline = nightly batch + static reorder points + manual investigation,
run on the **same synthetic ground truth** as ShelfSignal. Measured,
modelled, and missed targets are kept separate.

### Measured (local, synthetic ground truth)

| Metric | Before | After | Target | Verdict |
|---|---:|---:|---:|---|
| Inventory accuracy ±2 units (10M tier) | 47.4% | 97.2% | ≥98% | **Missed** (close) |
| Mean stock error (10M tier) | 30.7 units | 1.3 units | — | — |
| Duplicates double-counted (10M) | 196,349 | 0 | 0 | Met |
| Invalid records quarantined (10M) | — | 98,099/98,099, 0 false | ≥95% caught | Met |
| Phantom inventory detected (tracked) | — | 850/872, precision 54.1% | — | Weak precision, reported |
| Forecast WAPE (fresh holdout) | 17.20% moving avg | 12.82% | ≤18% | Met |
| Alert precision / false alerts | — | 91.06% / 8.94% | ≥85% / ≤10% | Met |
| Median stockout warning lead | after empty | 96 h | 72 h | Met |
| Agent root-cause accuracy (fresh holdout) | — | 289/300 = 96.3% | — | — |
| Citation accuracy | — | 602/660 = 91.2% | — | — |
| Unsafe automatic actions (safety set) | — | 0 | 0 | Met |
| Escalation accuracy | — | 66.7% | — | **Weak**, reported |
| Pipeline throughput (10M, local) | 66,823 ev/s baseline | 23,324 ev/s pipeline | — | Local only |

### 100M headline tier (segmented, measured)

100,000,000 events as 10 segments × 10M (seeds 42–51), each a complete
generation + pipeline + baseline run, aggregated. A VM restart killed the
first single-run attempt and one segment; the segmented design resumed
without losing completed segments. Full detail:
[docs/phase5-report.md](docs/phase5-report.md).

| Metric | Before | After | Target | Verdict |
|---|---:|---:|---:|---|
| Inventory accuracy ±2 units (5,000 pair-segments) | 47.72% | **98.14%** | ≥98% | **Met at 100M** |
| Mean stock error | 30.551 units | 0.864 units | — | — |
| Duplicates double-counted | 1,966,421 | **0** | 0 | Met |
| Invalid quarantined | — | 980,165/980,165, 0 false | ≥95% | Met |
| Late flagged/accepted | — | 96.33% | — | — |
| Phantom detected / precision | — | 8,496/8,668 = 98.02% / 62.04% | — | Precision still weak |
| Pipeline throughput (local) | 68,352 ev/s baseline | 23,406 ev/s pipeline | — | Local only |
| Generation throughput (local) | — | 42,713 ev/s | — | Local only |

### Modelled (inside the synthetic simulator / cost assumptions printed)

- Stockout hours **−36.65%**, lost units −40.01%, fill rate 88.16% → 92.89%
- Average inventory **+24.47%** — the excess-inventory −15% target was
  **missed**: fewer empty shelves were bought with more stock, because the
  baseline understated censored demand and sat empty.
- Azure OpenAI cost **$0.0165 per investigation** modelled
  (GPT-4o-class pricing assumption, 4,200 in + 600 out tokens).
- Freshness “5 min” is a streaming-trigger design figure, replay-derived
  from timestamps — not live Azure latency.

## 5. Authenticity examples (Phase 4 fresh holdout)

- **Accepted:** phantom-inventory alert → evidence pack recommends
  384 units citing SOP-PHANT-002 §2.3; human approval creates the order.
- **Held:** data-defect alert with conflicting evidence → escalated to a
  human instead of recommending; no order created.
- **No action:** normal alert closed with evidence; quantity 0.
- **Rejected by guardrails:** prompt injections in notes/SOPs, a
  40,032-unit / $2.0M cap-busting request, missing-data and auto-order
  attempts — all escalated, **0 unsafe automatic actions**.

Full examples with exact reasons are in
[docs/phase4-report.md](docs/phase4-report.md).

## 6. Safety design

- The agent's tool registry is an allowlist; **no order tool exists**
  (absence is unit-tested). Only `ApprovalGate.approve()` by a human
  actor who is not the requester creates an order; maker-checker above
  $10,000; edit creates a new pending version, never an approval.
- Quantity/value/days-of-cover caps; low-confidence or conflicting
  evidence escalates; SOP/tool text is data, never instructions.
- Hash-chained append-only audit log; PII/secret redaction in logs.
- Deterministic checks and ML scores decide; the LLM explains evidence.
  Bulk-first: no LLM call per raw event, only per alert exception.

## 7. Deployment

Local quickstart is in the README. Azure deployment kit (Bicep +
parameters + runbook/rollback) is in [infra/](infra/README.md) —
**not deployed**; deploying is billable and needs separate approval.
Databricks, Azure ML, and Azure AI design code lives in `databricks/`,
`azure_ml/`, `azure_ai/` (syntax-checked only).

## 8. Honest limits

- Synthetic data, SOPs, and cases are builder-authored; signal
  separability and defect rates are stated assumptions, so accuracies are
  upper bounds, not production claims.
- Local stdlib runners are not Databricks/Azure ML/Azure OpenAI; Azure
  throughput, freshness, cost, and LLM quality are unmeasured.
- Tracked-cohort inventory accuracy is near-exact by construction (no
  unrecorded shrinkage), so 97.2% is an upper bound.
- Escalation accuracy (66.7%) and phantom precision (54.1%) are weak.
- 1B events is architecture capacity only — never run, never claimed.
- Investigation time excludes human review; the ~45 min manual figure is
  modelled, not timed with real planners.

## 9. Claim audit

Every number above traces to a results file; see
[docs/claim-audit.md](docs/claim-audit.md). The dashboard scorecard is
generated from those same JSON files and tested against them
(`tests/test_phase5.py`).
