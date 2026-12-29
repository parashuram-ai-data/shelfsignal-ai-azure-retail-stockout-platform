"""Phase 3 runner: forecasting + stockout-risk + policy simulation.

Protocol (no leakage):
  - Time split on the main simulation: train origins [56,336), tune
    [336,448), time holdout [448,553) (weekly origins, 7-day horizon).
  - Hyperparameters (ridge lambda, censored-correction on/off, alert
    threshold) chosen on the tune split only, then the model is refit on
    train+tune and frozen.
  - Fresh-seed holdout simulation is generated only after freezing, with
    a different seed; its pairs' own history supplies features, the
    frozen coefficients supply predictions. Headline metrics = fresh
    holdout. Tuning numbers are reported separately, never headlined.
  - Forecasts train on observed/corrected sales; evaluation is against
    true-demand ground truth the model never sees as an input.

Synthetic Walmart-style data only; local stdlib model, Azure ML execution
unmeasured. Business/policy outcomes are modelled inside the simulator.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time

from .demand_sim import simulate
from .forecast import (HORIZON, PairFeatures, baseline_moving_average,
                       baseline_seasonal_naive, bias, evaluate_alerts,
                       train_ridge, wape)
from .replenishment import simulate_policy

TRAIN = (56, 336)
TUNE = (336, 448)
HOLDOUT = (448, 553)  # weekly origins; origin + HORIZON <= days
LAMBDAS = (0.1, 1.0, 10.0, 100.0, 1000.0)
ALERT_THRESHOLDS = (0.30, 0.40, 0.50, 0.60, 0.70, 0.80, 0.85, 0.90, 0.95)


def _samples(pfs, start, end, corrected):
    out = []
    for pf in pfs:
        for t in range(start, end, HORIZON):
            target = pf.target_corrected(t) if corrected else pf.target_observed(t)
            out.append((pf.features(t, corrected), target))
    return out


def _forecast_eval(pfs, model, start, end):
    preds, actuals, ma, sn = [], [], [], []
    by_cat: dict[str, tuple[list, list]] = {}
    for pf in pfs:
        cat_preds, cat_actuals = by_cat.setdefault(pf.s.pair.category, ([], []))
        for t in range(start, end, HORIZON):
            pred = model.predict(pf.features(t, model.corrected))
            actual = pf.actual_true(t)
            preds.append(pred)
            actuals.append(actual)
            cat_preds.append(pred)
            cat_actuals.append(actual)
            ma.append(baseline_moving_average(pf, t))
            sn.append(baseline_seasonal_naive(pf, t))
    return {
        "origins": len(preds),
        "model_wape": round(wape(preds, actuals), 4),
        "model_bias": round(bias(preds, actuals), 4),
        "moving_average_wape": round(wape(ma, actuals), 4),
        "moving_average_bias": round(bias(ma, actuals), 4),
        "seasonal_naive_wape": round(wape(sn, actuals), 4),
        "seasonal_naive_bias": round(bias(sn, actuals), 4),
        "by_category_wape": {
            c: round(wape(p, a), 4) for c, (p, a) in sorted(by_cat.items())
        },
    }


def _alert_summary(ev, pair_weeks: float) -> dict:
    return {
        "alerts": ev.alerts,
        "matched_alerts": ev.matched_alerts,
        "realised_stockout_episodes": ev.stockout_episodes,
        "detected_realised_episodes": ev.detected_episodes,
        "precision": round(ev.precision, 4),
        "recall": round(ev.recall, 4),
        "false_alert_rate": round(ev.false_alert_rate, 4),
        "false_alerts_per_pair_week": round(
            (ev.alerts - ev.matched_alerts) / pair_weeks, 4) if pair_weeks else None,
        "median_lead_hours": round(statistics.median(ev.lead_hours), 1)
        if ev.lead_hours else None,
        "mean_lead_hours": round(statistics.mean(ev.lead_hours), 1)
        if ev.lead_hours else None,
    }


def run(pairs: int = 600, days: int = 560, seed: int = 42) -> dict:
    started = time.perf_counter()
    series = simulate(pairs, days, seed)
    pfs = [PairFeatures(s) for s in series]
    censored_days = sum(sum(s.censored) for s in series)
    stockout_days = sum(1 for s in series for v in s.unmet_demand if v > 0)
    total_days = pairs * days
    # Censoring correction quality on the main simulation (ground truth).
    corr_err = obs_err = true_total = 0.0
    for pf in pfs:
        for d in range(days):
            corr_err += abs(pf.corrected[d] - pf.s.true_demand[d])
            obs_err += abs(pf.s.observed_sales[d] - pf.s.true_demand[d])
            true_total += pf.s.true_demand[d]

    # --- Tune on tune split only ---
    tune_results = []
    best = None
    for corrected in (True, False):
        train_samples = _samples(pfs, *TRAIN, corrected)
        for lam in LAMBDAS:
            model = train_ridge(train_samples, lam, corrected)
            ev = _forecast_eval(pfs, model, *TUNE)
            tune_results.append({"corrected": corrected, "lambda": lam,
                                 "tune_wape": ev["model_wape"]})
            if best is None or ev["model_wape"] < best[0]:
                best = (ev["model_wape"], corrected, lam)
    _, best_corrected, best_lam = best

    # Alert threshold tuned with the train-only model on the tune split.
    train_model = train_ridge(_samples(pfs, *TRAIN, best_corrected),
                              best_lam, best_corrected)
    threshold_rows = []
    chosen_threshold, chosen_key = None, None
    for thr in ALERT_THRESHOLDS:
        ev = evaluate_alerts(pfs, train_model, TUNE[0], TUNE[1], thr)
        f1 = (2 * ev.precision * ev.recall / (ev.precision + ev.recall)
              if ev.precision + ev.recall > 0 else 0.0)
        threshold_rows.append({"threshold": thr, "precision": round(ev.precision, 4),
                               "recall": round(ev.recall, 4), "f1": round(f1, 4),
                               "alerts": ev.alerts})
        # Prefer precision >= 0.85 (target), then best F1; else best F1.
        key = (1 if ev.precision >= 0.85 else 0, f1)
        if chosen_key is None or key > chosen_key:
            chosen_key, chosen_threshold = key, thr

    # --- Refit on train+tune, freeze, then generate fresh-seed holdout ---
    frozen = train_ridge(_samples(pfs, TRAIN[0], TUNE[1], best_corrected),
                         best_lam, best_corrected)
    fresh_series = simulate(pairs, days, seed + 20261229)
    fresh_pfs = [PairFeatures(s) for s in fresh_series]

    time_holdout = _forecast_eval(pfs, frozen, *HOLDOUT)
    fresh_holdout = _forecast_eval(fresh_pfs, frozen, *HOLDOUT)
    pair_weeks = pairs * (HOLDOUT[1] - HOLDOUT[0]) / 7.0
    alerts_time = evaluate_alerts(pfs, frozen, HOLDOUT[0], HOLDOUT[1],
                                  chosen_threshold)
    alerts_fresh = evaluate_alerts(fresh_pfs, frozen, HOLDOUT[0], HOLDOUT[1],
                                   chosen_threshold)

    # --- Policy simulation on fresh holdout true demand (modelled) ---
    pol_start, pol_end = HOLDOUT[0], days
    baseline_pol = simulate_policy(fresh_pfs, pol_start, pol_end, None, seed)
    forecast_pol = simulate_policy(fresh_pfs, pol_start, pol_end, frozen, seed)

    def pol_dict(r):
        return {
            "stockout_hours": round(r.stockout_hours, 1),
            "lost_units": round(r.lost_units),
            "demand_units": r.demand_units,
            "fill_rate": round(r.fill_rate, 4),
            "avg_inventory_units_per_pair": round(r.avg_inventory_units, 2),
            "avg_inventory_value_dollars_per_pair": round(
                r.avg_inventory_value_cents / 100.0, 2),
            "excess_inventory_units_per_pair": round(r.excess_inventory_units, 2),
            "orders": r.orders,
            "emergency_orders": r.emergency_orders,
        }

    def pct_change(new, old):
        return round(100.0 * (new - old) / old, 2) if old else None

    return {
        "synthetic_data": True,
        "note": ("Synthetic Walmart-style tracked-cohort demand simulation; "
                 "not real Walmart data. Local stdlib ridge model; Azure ML "
                 "execution unmeasured. Policy/business outcomes modelled "
                 "inside the simulator."),
        "config": {"pairs": pairs, "days": days, "seed": seed,
                   "fresh_holdout_seed": seed + 20261229,
                   "horizon_days": HORIZON,
                   "splits": {"train": TRAIN, "tune": TUNE, "holdout": HOLDOUT}},
        "simulation": {
            "pair_days": total_days,
            "censored_day_share": round(censored_days / total_days, 4),
            "stockout_day_share": round(stockout_days / total_days, 4),
            "daily_wape_observed_vs_true": round(obs_err / true_total, 4),
            "daily_wape_corrected_vs_true": round(corr_err / true_total, 4),
        },
        "tuning_reported_separately": {
            "grid": tune_results,
            "chosen": {"corrected": best_corrected, "lambda": best_lam,
                       "alert_threshold": chosen_threshold},
            "alert_threshold_grid": threshold_rows,
        },
        "time_holdout": time_holdout,
        "fresh_seed_holdout_headline": fresh_holdout,
        "alerts_time_holdout": _alert_summary(alerts_time, pair_weeks),
        "alerts_fresh_holdout_headline": _alert_summary(alerts_fresh, pair_weeks),
        "policy_simulation_modelled": {
            "window_days": [pol_start, pol_end],
            "baseline_static": pol_dict(baseline_pol),
            "forecast_driven": pol_dict(forecast_pol),
            "change_pct": {
                "stockout_hours": pct_change(forecast_pol.stockout_hours,
                                             baseline_pol.stockout_hours),
                "lost_units": pct_change(forecast_pol.lost_units,
                                         baseline_pol.lost_units),
                "avg_inventory_units": pct_change(
                    forecast_pol.avg_inventory_units,
                    baseline_pol.avg_inventory_units),
                # Near-zero base: a % change would mislead; see absolutes.
                "excess_inventory_units": pct_change(
                    forecast_pol.excess_inventory_units,
                    baseline_pol.excess_inventory_units)
                if baseline_pol.excess_inventory_units >= 1.0 else None,
                "emergency_orders": pct_change(forecast_pol.emergency_orders,
                                               baseline_pol.emergency_orders),
            },
        },
        "elapsed_seconds": round(time.perf_counter() - started, 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pairs", type=int, default=600)
    ap.add_argument("--days", type=int, default=560)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--results", default="results/phase3-results.json")
    args = ap.parse_args()
    results = run(args.pairs, args.days, args.seed)
    with open(args.results, "w") as fh:
        json.dump(results, fh, indent=2)
    fresh = results["fresh_seed_holdout_headline"]
    alerts = results["alerts_fresh_holdout_headline"]
    pol = results["policy_simulation_modelled"]
    print(f"fresh holdout WAPE model={fresh['model_wape']} "
          f"MA={fresh['moving_average_wape']} SN={fresh['seasonal_naive_wape']}")
    print(f"alerts precision={alerts['precision']} recall={alerts['recall']} "
          f"median_lead_h={alerts['median_lead_hours']}")
    print(f"policy stockout_hours change%={pol['change_pct']['stockout_hours']} "
          f"avg_inventory change%={pol['change_pct']['avg_inventory_units']}")
    print(f"wrote {args.results} in {results['elapsed_seconds']}s")


if __name__ == "__main__":
    main()
