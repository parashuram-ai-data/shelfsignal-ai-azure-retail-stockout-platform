# ShelfSignal AI — Phase 3 Report (29 Dec 2026)

Local only. Synthetic Walmart-style data with ground-truth labels; not real
Walmart data. No Azure resources created, nothing published, no LLM/agent
(that is Phase 4). Machine-readable copy: `results/phase3-results.json`.

## What was built

- **Tracked-cohort demand simulation** (`src/shelfsignal/demand_sim.py`):
  600 store-SKU pairs × 560 days with exact true-demand ground truth,
  weekly/annual seasonality, promotion lift, demand spikes, overdispersion,
  supplier lead times/delays, and a historical replenishment policy.
  Observed sales are censored by stockouts (`sales = min(demand, stock)`).
  This is a separate, clearly-labelled simulation because the Phase 1/2
  event generator does not expose uncensored true demand; extending it
  would have changed Phase 1/2 records and hashes, which were preserved.
- **Forecast model** (`src/shelfsignal/forecast.py`): log-linear ridge
  regression (stdlib only) on Gold-style features — corrected 7d/30d
  velocity, velocity ratio, censored/stockout share, planned promotions,
  annual seasonality, trend, price, category/store-format effects, supplier
  lead time/delay, days of cover. Target: next-7-days demand.
- **Censored-demand correction:** stockout days replace observed sales with
  the Poisson conditional expectation `E[demand | demand >= sales]` using a
  trailing-28-day prior rate. Training targets/features use corrected
  demand; evaluation is always against true demand.
- **Stockout-risk alerts:** daily scoring, horizon = lead time + 3 days,
  risk = P(horizon demand > stock + already-scheduled arrivals).
- **Policy simulation** (`src/shelfsignal/replenishment.py`): static
  order-up-to (nominal rate from pre-period observed sales) vs
  forecast-driven order-up-to, identical safety-stock formula, identical
  true-demand stream. Business outcomes are modelled inside the simulator.
- **Azure ML design code** (`azure_ml/`): training, batch scoring, and
  pipeline definitions. Compile-checked only; **not executed on Azure**.

## Evaluation protocol (no leakage)

Time split: train origins days [56,336), tune [336,448), time holdout
[448,553), weekly origins, 7-day horizon. Hyperparameters (ridge λ,
correction on/off, alert threshold) chosen on the tune split only
(chosen: correction on, λ=1000, alert threshold 0.80; tune WAPE 13.12%
corrected vs 14.61% uncorrected — tuning numbers reported separately in
the JSON, never headlined). Model refit on train+tune and frozen; the
fresh-seed holdout simulation (different seed, redrawn pair rates) was
generated only after freezing. **Headline = fresh-seed holdout.**

Simulation censoring: 7.59% of pair-days censored, 7.40% stockout days.
Daily demand estimate error vs truth: observed sales WAPE 6.43% →
corrected 2.80%.

## Forecast results, measured (next-7-days demand vs true demand)

| Split | Model WAPE | Model bias | Moving-avg WAPE | Seasonal-naive WAPE |
|---|---:|---:|---:|---:|
| Time holdout (9,000 origins) | **12.96%** | −0.22% | 16.97% | 23.78% |
| **Fresh-seed holdout (headline)** | **12.82%** | −0.63% | 17.20% | 23.98% |

Target WAPE ≤18% and beats baseline: **met** on both holdouts. Baselines
use observed (censored) sales, so part of the gap is censoring correction
(moving-average bias −8.49% fresh holdout vs model −0.63%). Fresh-holdout
WAPE by category ranges 11.44% (household) to 14.00% (auto); full table in
the JSON.

## Alert results, measured (threshold 0.80, frozen from tune split)

Definitions, kept separate: **precision** = share of alerts where true
horizon demand exceeds stock + already-scheduled arrivals (a real supply
shortfall needing a planner decision; later reactive reordering rescuing
the shelf does not make the warning false). **Recall/lead** = against
realised shelf-stockout episodes (unmet demand > 0, 7-day suppression).

| Split | Alerts | Precision | False-alert rate | Recall (realised) | Median lead |
|---|---:|---:|---:|---:|---:|
| Time holdout | 3,444 | 92.25% | 7.75% | 66.10% | 96 h |
| **Fresh holdout** | 3,346 | **91.06%** | **8.94%** | 64.05% | **96 h** |

Targets precision ≥85%, false alerts ≤10%, median lead 72 h: **met** on
the fresh holdout. Recall has no target; 64.05% is reported as measured —
roughly a third of realised stockout episodes arrive without a prior
high-confidence alert (spikes and supplier delays dominate those).

## Policy simulation, modelled inside the simulator (fresh holdout, 112 days)

Same true demand (2,660,368 units), same initial stock, same safety-stock
formula; only the demand estimate differs. Assumptions: daily review,
lead times 2–5 days plus random supplier delays, emergency expedite rule
identical for both, no human-approval friction modelled.

| Metric | Before: static | After: forecast-driven | Change |
|---|---:|---:|---:|
| Stockout hours | 132,959 | 84,234 | **−36.65%** |
| Lost units | 315,101 | 189,032 | −40.01% |
| Fill rate | 88.16% | 92.89% | +4.73 pts |
| Emergency orders | 522 | 390 | −25.29% |
| Avg inventory / pair | 41.86 units ($4,197) | 52.11 units ($5,245) | **+24.47%** |
| Excess inventory (>7d cover) | 0.05 units/pair | 0.06 units/pair | ~0 both |

Stockout-hours target −35%: **met inside the simulator** (−36.65%).
Excess-inventory target −15%: **missed** — the forecast policy buys its
service improvement with +24.47% average inventory, because the static
baseline's nominal rate is understated by censored sales and it spends
more time empty (low average stock, poor fill rate). This trade-off is
reported, not tuned away; a service-level-matched comparison and
cost-optimised safety stock are Phase 4/5 candidates. These are modelled
simulator outcomes, not real retailer savings.

## Tests

**30/30 passing** (Phase 1's 11 + Phase 2's 9 + 10 Phase 3): simulation
determinism and censoring invariants, conditional-demand correction,
corrected-series behaviour, WAPE/bias known values, split non-overlap,
features ignore future demand, ridge learning, risk monotonicity, alert
evaluation bounds, policy determinism and identical demand across
policies. Azure ML and Databricks code pass `py_compile` only.
Quickstart verified, including a 120-pair Phase 3 smoke run; the full
600-pair run takes ~33 s locally.

## Honest limits

- The local stdlib ridge model is not Azure ML AutoML/GBM at scale; Azure
  training/scoring throughput, freshness and cost remain unmeasured.
- Synthetic demand patterns (seasonality, promo lift 2.2×discount, spike
  rate, overdispersion, delay rates) are assumptions. Real retail demand
  has weather, local events, competitor and assortment effects absent here.
- The tracked cohort is stockout-stressed by design (7.40% stockout days,
  baseline fill rate 88.16%) to create measurable censoring; a well-run
  real estate would stock out less and censor less.
- Alert precision uses the supply-shortfall ground truth defined above;
  against realised shelf stockouts only, precision would read lower
  because reactive reordering rescues some warned shelves.
- Forecast features assume the planned promotion calendar is known, as in
  real retail planning; unplanned spikes remain unforecastable.
- 100M/1B event tiers remain unrun; Phase 3 measures 600 pairs × 560 days
  (336,000 pair-days) plus a fresh-seed replica, not event-scale volume.
- Policy simulation has no human-approval delay, order minimums, case
  packs, capacity constraints, or perishability.

## Disk state

No large generated data retained: simulations run in memory and are
discarded. Remaining: code, docs, `results/phase3-results.json`, Phase 2
Gold tables. Whole project ~2 MB. Regenerate with the README quickstart.
