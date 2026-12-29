# ShelfSignal AI — Phase 2 Report (29 Dec 2026)

Local only. Synthetic Walmart-style data with ground-truth labels; not real
Walmart data. No Azure resources created, nothing published. Machine-readable
copy: `results/phase2-results.json`.

## What was built

- **Bronze → Silver → Gold pipeline** (`src/shelfsignal/pipeline.py`), the
  measured local equivalent of Event Hubs → Databricks Structured Streaming
  → Delta Lake. Bronze lands partitioned by `ingest_day` and is replayed in
  ingest order in bounded chunks; the full dataset is never in RAM.
- **Silver:** contract validation with quarantine output + reason codes
  (`below_minimum`, `missing_field`, `bad_type`, `unknown_event_type`,
  `time_order`, `too_late`), deduplication by `event_id` in a bounded 2-day
  window (replay inside the window is idempotent, unit-tested), late-arrival
  flag (>30 min), watermark with 7-day allowed lateness. Ground-truth labels
  are stripped from Silver and never drive pipeline decisions; they are read
  only by evaluator counters scoring planted-defect recall.
- **Gold:** delta-accounting stock estimate for the 500-pair tracked cohort
  (anchor = latest trusted inventory report; phantom-suspected reports do
  not anchor), 7d/30d sales velocity, days of cover, supplier-delay inputs
  for Phase 3, plus bounded store/SKU/category/supplier aggregates. No
  forecasting model and no LLM/agent yet.
- **Nightly-batch baseline** (`src/shelfsignal/baseline.py`): 02:00 UTC batch,
  basic validation, no dedupe, no late policy, latest reported stock taken at
  face value, static reorder point 50. Assumptions documented in the module;
  run on the identical bronze ground truth.
- **Databricks job code** (`databricks/01_bronze_to_silver.py`,
  `02_silver_to_gold.py`): PySpark Structured Streaming + Delta MERGE design,
  `py_compile`-checked, **not executed on Azure** (no Azure resources).
  Local ↔ Azure mapping in `docs/azure-architecture.md`.
- Generator gained an `ingest_day` bronze layout (records and SHA-256
  unchanged vs Phase 1 layout for the same seed/config) and per-pair tracked
  ground truth in the summary for evaluation.

## 10M-event dev/eval tier, measured (seed 42, local, single process)

Total wall time **811.4 s** (generation 232.7 s + pipeline 428.7 s +
baseline 149.6 s). Raw JSONL **4.17 GB** → bronze **341.8 MB** compressed;
Silver **327.1 MB**; quarantine **6.2 MB**.

| Stage | Records | Time | Throughput |
|---|---:|---:|---:|
| Generation (bronze landing) | 10,000,000 | 232.7 s | 42,972 events/sec |
| Pipeline Bronze→Silver→Gold | 10,000,000 seen, 9,633,356 applied | 428.7 s | 23,324 events/sec |
| Nightly baseline | 10,000,000 seen, 9,829,705 applied | 149.6 s | 66,823 events/sec |

Event mix: sale 6,999,822 · inventory 1,499,181 · delivery 800,265 ·
return 400,651 · price_promo 300,081.
Planted: duplicate 199,746 · late 490,071 (499,823 late-labelled including
duplicate copies) · invalid 98,099 · phantom inventory 44,152.

### Silver outcomes

- Quarantined **170,295**: `below_minimum` 129,187, `missing_field` 41,108,
  `too_late` 0. Of these, **70,234** are zero-quantity sales emitted when
  tracked stock was exhausted (stockout-capped, unlabelled) — true contract
  violations, counted separately. **False quarantines: 0.**
- Duplicates removed **196,349**; duplicate copies of invalid records were
  quarantined instead (3,397). **Double-counted duplicates: 0.**
- Late arrivals flagged and accepted **481,744**; no record exceeded the
  7-day allowed lateness, so the too-late path is unit-tested but did not
  fire at this tier.
- Phantom-suspected flags **1,571** on the tracked cohort.

### Planted-defect recall (evaluator labels)

| Defect | Recall | Detail |
|---|---:|---|
| Duplicate not applied | **100%** | 196,349 removed + 3,397 quarantined, 0 applied |
| Invalid quarantined | **100%** | 98,099 / 98,099 |
| Late flagged & accepted | **96.38%** of late-labelled | remainder were duplicate copies removed (9,590) or invalid quarantined (8,489) |
| Phantom (tracked inventory) detected | **97.48%** | 850 detected, 22 missed, **721 false flags** (precision 54.1%) |

Phantom false flags are mostly late deliveries not yet applied when the
inventory report was checked, so the estimate temporarily sat below the
report. Improving this (pending-anchor retraction once late deltas land) is
a Phase 3 candidate; it is reported as measured, not tuned away on this tier.

## Before / after, measured on the same ground truth

| Metric | Before: nightly batch | After: ShelfSignal pipeline | Target |
|---|---:|---:|---:|
| Inventory accuracy, tracked cohort (±2 units) | **47.4%** (237/500) | **97.2%** (486/500) | ≥98% — **not yet met** |
| Inventory mean abs error | 30.728 units | 1.332 units | — |
| Inventory max abs error | 409 units | 185 units | — |
| Double-counted duplicates | 196,349 (571,703 sale units) | **0** | 0 ✓ |
| Visible after ingest, p95 (replay-derived) | 1,368 min (22.8 h) | 5 min trigger design | <5 min p95 — design value, not live-measured |
| Visible after ingest, p50 (replay-derived) | 719 min | 5 min trigger design | — |
| Source delay p95 (ingest − event) | 67 min | 60 min (applied set) | — |
| False quarantines | n/a (drops uncounted by reason) | 0 | — |

Freshness definition: baseline visible-time = next 02:00 UTC batch after
`ingest_time`; pipeline available-time = `ingest_time` + 5-minute streaming
trigger (design parameter). Both are replay-derived from record timestamps.
This is **not** live Azure latency; source-system delay (p95 ≈ 60 min,
dominated by planted late events) applies to both.

Gold state at end of run: 500 tracked pairs, 5,000 stores, 100,000 SKUs,
16 categories, 5,000 suppliers, 926 dedupe ids retained (window eviction
working). 266/500 tracked pairs ended at estimated stock ≤ 0 — see limits.
Gold tables kept in `data/phase2/gold/` (tracked stock, store aggregates,
supplier aggregates, top-1000 SKU aggregates; ~1.7 MB total).

## Tests

**20/20 passing** (`PYTHONPATH=src python3 -m unittest discover -s tests`):
Phase 1's 11 unchanged, plus 9 Phase 2 tests — fast-validator equivalence
with the contract validator, dedupe replay idempotency, quarantine reason
codes, late-accepted vs too-late policy, gold stock + phantom flag on a
known scenario, Silver label stripping, baseline-vs-pipeline double-count
and accuracy on a labelled set, nightly-wait arithmetic, and a 30k-event
generated end-to-end run. Databricks jobs pass `py_compile` only.

## Still targets, not measured

Stockout warning lead time, stockout-hours reduction, forecast WAPE, alert
precision, investigation time, unsafe automatic orders (no agent yet),
excess-inventory/lost-sales impact (modelled only), and all Azure
throughput/freshness/cost. Inventory accuracy target ≥98% is **not yet met**
(97.2% measured).

## Honest limits

- The local stdlib runner is not Databricks: 23,324 events/sec is a
  single-process Python number, not an Azure capacity claim. 100M/1B tiers
  remain unrun; only the 10M dev/eval tier is measured.
- Tracked-cohort delta accounting is near-exact by construction: the
  simulation has no unrecorded shrinkage, so pipeline accuracy (97.2%) is an
  upper bound on what real retail data would allow. Remaining errors come
  from missed phantom anchors and event-time jitter around anchors.
- The tracked cohort is stockout-stressed at this tier: tracked share is a
  fixed 2% of events, so per-pair demand scales with tier size and outruns
  replenishment (266/500 pairs at ≤0 stock, 70,234 zero-quantity
  stockout-capped sales). Phase 3 forecasting must treat capped sales as
  censored demand, not true demand.
- Phantom detection is measured only on the tracked cohort (872 planted
  tracked phantom reports of 44,152 total); broader pairs have aggregates,
  not per-pair delta state, in the local runner. On Azure that state lives
  in Delta tables.
- Dedupe is window-bounded locally (2 days); the Azure Delta MERGE design is
  not. Replay after the local window would re-apply — documented difference.
- Defect rates, demand patterns and baseline assumptions are stated
  simulation choices; a real legacy estate could be better or worse.

## Disk state

Bronze/Silver/quarantine data (~675 MB compressed) deleted after measuring.
Remaining: code, docs, `results/phase2-results.json`, and Gold tables in
`data/phase2/gold/` (~1.7 MB). Whole project ~2 MB. Regenerate with the
README quickstart.
