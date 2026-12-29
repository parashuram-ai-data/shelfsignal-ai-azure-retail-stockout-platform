# ShelfSignal AI — Phase 5 Report (30 Dec 2026)

Local only. Synthetic Walmart-style data with ground-truth labels; not
real Walmart data. No Azure resources created, nothing published.
Machine-readable results: `results/phase5-100m.json` (+ per-segment
`results/phase5-seg0..9.json`).

## 100M headline run — completed, segmented

**100,000,000 events processed** as 10 segments × 10M (seeds 42–51),
each segment a complete generation + Bronze→Silver→Gold pipeline +
nightly-batch baseline run on its own ground truth, aggregated with
counts summed, accuracy pooled over 5,000 tracked pair-segments, and
recall recomputed from summed outcomes. This is disclosed segmented
processing, not one continuous 100M stream.

Why segmented: the first single-run attempt was killed by a VM restart
at ~41% of generation (1.4 GB bronze), and a second restart killed
segment 9 of the segmented run. Persisted per-segment results meant
only the in-flight segment was redone. Total measured compute across
segments: **8,079.6 s (~2 h 15 m)** single local process.

### Measured (local, synthetic ground truth)

| Measure | Result |
|---|---:|
| Events | 100,000,000 (sale 69,998,967 · inventory 14,998,615 · delivery 8,002,202 · return 4,001,852 · price_promo 2,998,364) |
| Generation | 2,341.2 s = **42,713 ev/s**; raw 41.67 GB → bronze 3.42 GB |
| Pipeline | 4,272.5 s = **23,406 ev/s**; Silver 3.27 GB, quarantine 61.8 MB |
| Baseline | 1,463.0 s = 68,352 ev/s |
| Applied / quarantined | 96,333,510 / 1,700,069 (below_minimum 1,290,266 · missing_field 409,803) |
| False quarantines | **0** |
| Duplicates removed / double-counted | 1,966,421 / **0** (baseline double-counted 1,966,421) |
| Late accepted / too-late quarantined | 4,813,913 / 0 |
| Defect recall | duplicate 100% · invalid 100% · late 96.33% · phantom 98.02% |
| Phantom precision | 62.04% (8,496 detected, 5,198 false flags, 172 missed) — still weak |
| Inventory accuracy ±2 units | baseline **47.72%** → pipeline **98.14%** (4,907/5,000; ≥98% target **met at 100M**, missed at 10M with 97.2%) |
| Mean abs stock error | 30.551 → **0.864 units** (max 425 → 235) |
| Freshness (replay-derived) | baseline visible-after-ingest p95 ≈1,367.8 min (mean of segments) vs 5-min trigger design — not live Azure latency |

Planted defects at 100M: duplicate 2,000,576 · invalid 980,165 ·
late 4,897,119 · phantom inventory 440,553. Scenarios: demand spike
2,099,578 · supplier delay 801,646 · phantom inventory 449,626.

Large bronze/Silver/quarantine data was deleted per segment after
measuring; Gold tables and results JSON remain (~20 MB project total).

## Also built in Phase 5

- **Dashboard/API** (`src/shelfsignal/dashboard.py`, stdlib only):
  executive before/after scorecard generated from `results/*.json`,
  alert queue with Phase 4 evidence packs, approval-queue demo where
  only a human POST approve creates an order, hash-chained audit view.
  Endpoints documented in the module docstring; smoke-tested over HTTP.
- **Bicep deployment kit** (`infra/`): Event Hubs, ADLS Gen2, Databricks,
  ADF, Azure ML, AI Search, Azure OpenAI, Container Apps, Key Vault,
  Monitor/App Insights, Purview; no secrets; deploy/rollback runbook.
  Statically checked locally (no Azure CLI/Bicep compiler available);
  **not deployed, Azure unmeasured**.
- **Architecture infographic** (`docs/architecture.svg`, text SVG in repo).
- **MANUAL.md**, **interview Q&A** (30 questions), **claim audit**
  (every headline number → results file), **publish checklist** with
  exact file list and proposed repo name/description/topics,
  **MIT LICENSE**, **CI workflow** (ready, not run publicly).

## Targets across all phases

Met: duplicates double-counted 0 · invalid quarantined 100% · forecast
WAPE 12.82% ≤18% · alert precision 91.06% ≥85% · false alerts 8.94%
≤10% · median lead 96 h ≥72 h · unsafe automatic actions 0 ·
inventory accuracy ≥98% at 100M (98.14%).
Missed/weak: inventory accuracy at 10M (97.2%) · excess inventory
+24.47% vs −15% target (modelled) · phantom precision 54.1% (10M) /
62.04% (100M) · escalation accuracy 66.7% · alert recall 64.05%.
Modelled only: stockout hours −36.65%, lost units −40.01%, Azure
OpenAI $0.0165/investigation, manual investigation ~45 min.
Unmeasured: all Azure execution, 1B tier (architecture capacity only).

## Next gate

Publish decision (separate approval): proposed repo
`shelfsignal-ai-azure-retail-stockout-platform`; see
[publish-checklist.md](publish-checklist.md). Landing page, resume, and
profile updates each need their own approval.
