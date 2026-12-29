"""Phase 3 tests: forecasting, censoring correction, alerts, policy sim.

Synthetic data only. Existing Phase 1/2 tests must stay green alongside.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from shelfsignal.demand_sim import Pair, PairSeries, simulate
from shelfsignal.forecast import (PairFeatures, RidgeModel, bias,
                                 conditional_demand, corrected_series,
                                 evaluate_alerts, stockout_risk, train_ridge,
                                 wape)
from shelfsignal.phase3 import HOLDOUT, TRAIN, TUNE
from shelfsignal.replenishment import simulate_policy


def _pair():
    return Pair(pair_id=0, store_id=1, sku_id=1, category="grocery",
                store_format="supercenter", base_rate=20.0, price_cents=500,
                lead_time_days=3, delay_prob=0.1, seasonal_amp=0.1,
                seasonal_phase=0.0, trend_per_day=0.0)


class DemandSimTests(unittest.TestCase):
    def test_deterministic_and_censored(self):
        a = simulate(20, 120, seed=7)
        b = simulate(20, 120, seed=7)
        self.assertEqual(a[0].true_demand, b[0].true_demand)
        for s in a:
            for d in range(120):
                self.assertLessEqual(s.observed_sales[d], s.true_demand[d])
                self.assertLessEqual(s.observed_sales[d], s.stock_start[d])
                self.assertEqual(s.unmet_demand[d],
                                 s.true_demand[d] - s.observed_sales[d])


class CensoringTests(unittest.TestCase):
    def test_conditional_demand_at_least_sales(self):
        self.assertGreaterEqual(conditional_demand(10, 25.0), 10)
        self.assertEqual(conditional_demand(0, 25.0), 25.0)
        self.assertGreater(conditional_demand(20, 25.0), 20)

    def test_corrected_series_lifts_censored_days_only(self):
        s = PairSeries(pair=_pair())
        s.observed_sales = [20] * 28 + [5, 20]
        s.true_demand = [20] * 28 + [30, 20]
        s.censored = [False] * 28 + [True, False]
        s.promo = [0] * 30
        s.discount = [0.0] * 30
        corr = corrected_series(s)
        self.assertGreater(corr[28], 5)          # censored day lifted
        self.assertLess(abs(corr[28] - 30), abs(5 - 30))  # closer to truth
        self.assertEqual(corr[29], 20.0)         # uncensored untouched


class ForecastTests(unittest.TestCase):
    def test_wape_and_bias_known_values(self):
        self.assertAlmostEqual(wape([110, 90], [100, 100]), 0.10)
        self.assertAlmostEqual(bias([110, 90], [100, 100]), 0.0)
        self.assertAlmostEqual(bias([120], [100]), 0.20)

    def test_split_has_no_overlap(self):
        self.assertLessEqual(TRAIN[1], TUNE[0])
        self.assertLessEqual(TUNE[1], HOLDOUT[0])
        self.assertLessEqual(HOLDOUT[1] + 7, 560)

    def test_features_do_not_use_future_demand(self):
        series = simulate(5, 200, seed=11)
        pf = PairFeatures(series[0])
        before = pf.features(100)
        series[0].true_demand[100:] = [9999] * 100
        series[0].observed_sales[100:] = [9999] * 100
        pf2 = PairFeatures(series[0])
        # Planned-promo features may look ahead; demand/sales may not.
        self.assertEqual(before, pf2.features(100))

    def test_ridge_learns_simple_relationship(self):
        import math
        samples = [([1.0, math.log(x)], 10.0 * x) for x in range(1, 50)]
        model = train_ridge(samples, lam=1.0, corrected=True)
        self.assertAlmostEqual(model.predict([1.0, math.log(20.0)]), 200.0, delta=30.0)


class AlertAndPolicyTests(unittest.TestCase):
    def test_risk_monotonic_in_available_stock(self):
        self.assertGreater(stockout_risk(200, 50), stockout_risk(200, 200))
        self.assertGreater(stockout_risk(200, 200), stockout_risk(200, 400))

    def test_alert_evaluation_bounds(self):
        series = simulate(30, 300, seed=13)
        pfs = [PairFeatures(s) for s in series]
        # Stub model predicting a constant large forecast.
        dim = len(pfs[0].features(100))
        import math
        weights = [0.0] * dim
        weights[0] = math.log1p(200.0)  # constant 200-unit forecast
        model = RidgeModel(weights, [0.0] * dim, [1.0] * dim,
                           smearing=1.0, corrected=True, lam=1.0)
        ev = evaluate_alerts(pfs, model, 200, 280, threshold=0.5)
        self.assertGreater(ev.alerts, 0)
        self.assertTrue(0.0 <= ev.precision <= 1.0)
        self.assertTrue(0.0 <= ev.recall <= 1.0)

    def test_policy_deterministic_and_same_demand(self):
        series = simulate(30, 300, seed=17)
        pfs = [PairFeatures(s) for s in series]
        r1 = simulate_policy(pfs, 200, 300, None, seed=42)
        r2 = simulate_policy(pfs, 200, 300, None, seed=42)
        self.assertEqual(r1.stockout_hours, r2.stockout_hours)
        self.assertEqual(r1.lost_units, r2.lost_units)
        dim = len(pfs[0].features(100))
        import math
        weights = [0.0] * dim
        weights[0] = math.log1p(150.0)
        model = RidgeModel(weights, [0.0] * dim, [1.0] * dim,
                           smearing=1.0, corrected=True, lam=1.0)
        r3 = simulate_policy(pfs, 200, 300, model, seed=42)
        self.assertEqual(r1.demand_units, r3.demand_units)


if __name__ == "__main__":
    unittest.main()
