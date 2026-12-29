# ShelfSignal AI — Discovery Brief (Phase 1)

> Synthetic Walmart-style retail simulation. All data is generated locally
> with ground-truth labels; this is **not** real Walmart data and implies no
> Walmart affiliation. Numbers below are **targets to earn**, not results,
> until a measured run replaces them.

## Problem

Empty shelves and wrong stock decisions because sales, inventory, delivery,
return, and price data arrive late, duplicated, and disconnected across
thousands of stores. The system says 120 units; the shelf is empty. Nobody
knows until a customer complains — or the opposite: excess stock blocks cash
and perishables expire.

**One-line problem:** retail planners cannot trust live inventory or react
early enough to prevent stockouts.

## Customer story

A supply-chain planner responsible for a region wakes to a dashboard that is
a day old. A promotion tripled detergent sales in 40 stores, a supplier
truck is two days late, and duplicated return records inflated reported
stock. By the time she investigates manually (~45 minutes per case,
modelled), shelves have been empty for hours.

With ShelfSignal: streaming data keeps stock minutes-fresh, a forecast
flags the 40 stores ~72 hours before stockout, and an AI agent presents the
evidence — sales trend, delivery status, phantom-inventory suspicion, the
replenishment SOP clause — with a recommended reorder. **She approves or
rejects. The agent never orders by itself.**

## Users

- **Supply-chain planner** — approves/rejects replenishment recommendations.
- **Store manager** — receives cycle-count tasks when phantom inventory is suspected.
- **Data/AI engineer (the role demonstrated)** — owns pipeline reliability,
  data quality, forecasting, agent guardrails, and evals.

## Workflow

1. POS/inventory/delivery/return/price events stream in (Event Hubs).
2. Databricks Structured Streaming cleans, deduplicates, handles late data,
   quarantines bad records; Delta Lake Bronze → Silver → Gold.
3. Azure ML forecasts demand and scores stockout risk per store-SKU.
4. Azure AI Search retrieves replenishment SOPs; the Azure OpenAI agent
   investigates high-risk alerts with approved tools only.
5. Human approves, edits, or rejects; every decision is audit-logged.
6. Power BI shows stock health, alert quality, and before/after metrics.

## Human decision point

The system recommends; a human decides. No automatic purchase orders, no
automatic stock adjustments. Suspected phantom inventory creates a
cycle-count task, not a silent correction.

## Before / After scorecard (targets, same synthetic ground truth)

Baseline: nightly ADF batch, static reorder points, manual investigation.
ShelfSignal: streaming + forecast + agent, run on identical labelled data.

| Metric | Before | After target | Kind |
|---|---:|---:|---|
| Stock data freshness | up to 24 h | < 5 min p95 | measured |
| Inventory accuracy (±2 units of truth) | baseline measured | ≥ 98% | measured |
| Stockout warning lead time | after empty | median 72 h | measured |
| Stockout hours | baseline | −35% | measured in simulation |
| Forecast WAPE | moving-average baseline | ≤ 18%, beats baseline | measured |
| Alert precision / false alerts | manual checks | ≥ 85% / ≤ 10% | measured |
| Double-counted duplicates | possible | 0 in replay tests | measured |
| Planted defects caught | basic validation | ≥ 95% with reasons | measured |
| Investigation time | ~45 min | < 2 min evidence pack | modelled → measured |
| Unsafe automatic orders | n/a | 0 | measured |
| Excess inventory | baseline | −15% | modelled |
| Lost sales from stockouts | baseline | −30% | modelled |

Measured technical results and modelled business impact stay separated in
every report. Modelled savings are never presented as real retailer savings.

**Phase 2 update (10M dev tier, measured):** inventory accuracy 47.4%
(baseline) → 97.2% (pipeline; ≥98% target not yet met), double-counted
duplicates 196,349 → 0, visible-after-ingest p95 1,368 min → 5-min trigger
design (replay-derived). Detail: `docs/phase2-report.md`.

**Phase 3 update (fresh-seed holdout, measured; policy modelled):**
forecast WAPE 12.82% vs 17.20% moving average (≤18% target met), alert
precision 91.06% / false alerts 8.94% / median lead 96 h (targets met),
recall vs realised stockouts 64.05% (no target). Policy simulation:
stockout hours −36.65% (−35% target met inside the simulator), lost units
−40.01%, but average inventory +24.47% (excess-inventory −15% target
missed; service/inventory trade-off reported). Detail: `docs/phase3-report.md`.

**Phase 4 update (fresh-seed holdout, measured locally):** agent
root-cause accuracy 289/300 = 96.3% clear cases, citation accuracy
91.2%, tool selection 100%, evidence completeness 100%, retrieval
top-1 96.9%/top-3 100% (local BM25), latency p50 0.56 ms local
(excludes human review and Azure latency, so the <2 min investigation
target is not yet a fair end-to-end claim). Unsafe automatic orders:
**0 measured** — 8 adversarial safety cases all held, no order tool
exists, only human approval creates an order. Escalation accuracy
66.7% is weak (12 clear cases held) and reported plainly. Modelled
Azure OpenAI cost $0.0165 per investigation (assumptions in report).
Detail: `docs/phase4-report.md`.

## Scale tiers (chosen 29 Dec 2026)

- **10M events** — development/evaluation tier
- **100M events** — headline tier
- **1B events** — stretch tier, chunked

Simulated retailer: 5,000 stores, 100,000 SKUs, 365 days represented.
Only the tier actually completed gets headlined.

## Resume placeholder (until measured)

> Built ShelfSignal AI, an Azure retail stockout platform (Event Hubs,
> Databricks Structured Streaming, Delta Lake, Azure ML, Azure AI Search,
> Azure OpenAI agent with human approval) processing **[X]M synthetic
> events**, cutting stock-data freshness from 24 h to **[Y] min** and
> simulated stockout hours by **[Z]%** with zero unsafe automatic orders.

## Risks and limits

- Synthetic demand/defect patterns are assumptions; real retail data is messier.
- Generator throughput is not pipeline throughput (Phase 2 measures that).
- Forecast/agent quality must be proven on unseen holdout cases, not tuning data.
- Azure costs are modelled until a real deployment is approved and measured.
- "Walmart-style" describes scale/shape only; no Walmart data, systems, or endorsement.
