"""Demand forecasting + stockout-risk scoring (Phase 3, local stdlib model).

Synthetic Walmart-style data only. The local model is a log-linear ridge
regression on Gold-style features (velocity, seasonality, planned
promotions, category/store effects, supplier lead time/delay, days of
cover). It is the locally measurable stand-in for the Azure ML design in
docs/azure-architecture.md and azure_ml/; it is not Azure ML AutoML/GBM
and Azure execution is unmeasured.

Censored demand: on days stock hits zero, observed sales understate true
demand. Corrected demand replaces censored sales with the Poisson
conditional expectation E[demand | demand >= sales] using a trailing
28-day mean as the prior rate. Training targets and velocity features use
corrected demand; evaluation is always against true demand ground truth.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .demand_sim import PairSeries
from .generator import CATEGORIES

HORIZON = 7  # forecast next-7-days demand


# --------------------------------------------------------------------------
# Censored-demand correction
# --------------------------------------------------------------------------

def _poisson_sf(k: int, mu: float) -> float:
    """P(X >= k) for Poisson(mu), stable recurrence for our ranges."""
    if k <= 0:
        return 1.0
    # Sum pmf(0..k-1) via recurrence.
    term = math.exp(-mu)
    total = term
    for i in range(1, k):
        term *= mu / i
        total += term
        if total >= 1.0:
            return 0.0
    return max(0.0, 1.0 - total)


def conditional_demand(sales: int, mu: float) -> float:
    """E[demand | demand >= sales] for Poisson(mu); >= sales by construction."""
    if mu <= 0:
        return float(sales)
    if sales == 0:
        return mu  # shelf empty all day: expected demand is the prior rate
    sf_k = _poisson_sf(sales, mu)
    if sf_k <= 1e-12:
        return float(sales)
    # E[X * 1(X>=k)] = mu * P(X >= k-1)
    return max(float(sales), mu * _poisson_sf(sales - 1, mu) / sf_k)


def corrected_series(s: PairSeries) -> list[float]:
    """Observed sales with censored (stockout) days corrected upward."""
    out: list[float] = []
    window_sum = 0.0
    for day in range(len(s.observed_sales)):
        sales = s.observed_sales[day]
        if s.censored[day]:
            n = min(day, 28)
            mu = (window_sum / n) if n else float(sales)
            if s.promo[day]:
                mu *= 1.0 + 2.2 * s.discount[day]
            corr = conditional_demand(sales, mu)
            corr = min(corr, max(sales * 3.0, mu * 2.5, float(sales)))
            out.append(corr)
        else:
            out.append(float(sales))
        window_sum += out[-1]
        if day >= 28:
            window_sum -= out[day - 28]
    return out


# --------------------------------------------------------------------------
# Features (Gold-style; only information available before the origin day,
# plus the planned promotion calendar for the horizon, as in real retail)
# --------------------------------------------------------------------------

class PairFeatures:
    """Prefix sums so each forecast origin is O(features), not O(history)."""

    def __init__(self, s: PairSeries):
        self.s = s
        self.corrected = corrected_series(s)
        self._prefix: dict[str, list[float]] = {}
        for name, values in (
            ("corr", self.corrected),
            ("obs", [float(v) for v in s.observed_sales]),
            ("true", [float(v) for v in s.true_demand]),
            ("promo", [float(v) for v in s.promo]),
            ("discount", list(s.discount)),
            ("censored", [1.0 if v else 0.0 for v in s.censored]),
            ("stockout", [1.0 if v > 0 else 0.0 for v in s.unmet_demand]),
        ):
            pref = [0.0]
            for v in values:
                pref.append(pref[-1] + v)
            self._prefix[name] = pref

    def window(self, name: str, start: int, end: int) -> float:
        """Sum over [start, end), clamped to available range."""
        pref = self._prefix[name]
        start = max(0, min(start, len(pref) - 1))
        end = max(start, min(end, len(pref) - 1))
        return pref[end] - pref[start]

    def features(self, t: int, corrected: bool = True) -> list[float]:
        """Feature vector for forecasting days [t, t+HORIZON). History < t."""
        s, p = self.s, self.s.pair
        vel_src = "corr" if corrected else "obs"
        vel7 = self.window(vel_src, t - 7, t) / 7.0
        vel28 = self.window(vel_src, t - 28, t) / 28.0
        vel28_obs = self.window("obs", t - 28, t) / 28.0
        ratio = min(3.0, vel7 / vel28) if vel28 > 0 else 1.0
        promo_next = self.window("promo", t, t + HORIZON) / HORIZON
        disc_next = self.window("discount", t, t + HORIZON) / HORIZON
        promo_last = self.window("promo", t - 28, t) / 28.0
        cens_share = self.window("censored", t - 28, t) / 28.0
        stockout_share = self.window("stockout", t - 28, t) / 28.0
        angle = 2 * math.pi * t / 365.0
        days_cover = s.stock_start[t] / vel28 if vel28 > 0 else 30.0
        feats = [
            1.0,
            math.log1p(vel7), math.log1p(vel28), ratio, math.log1p(vel28_obs),
            cens_share, stockout_share, promo_next, disc_next, promo_last,
            math.sin(angle), math.cos(angle), t / 365.0,
            math.log(p.price_cents), float(p.lead_time_days), p.delay_prob,
            min(30.0, days_cover),
            1.0 if p.store_format == "supermarket" else 0.0,
            1.0 if p.store_format == "express" else 0.0,
        ]
        feats += [1.0 if p.category == c else 0.0 for c in CATEGORIES[1:]]
        return feats

    def target_corrected(self, t: int) -> float:
        return self.window("corr", t, t + HORIZON)

    def target_observed(self, t: int) -> float:
        return self.window("obs", t, t + HORIZON)

    def actual_true(self, t: int) -> float:
        return self.window("true", t, t + HORIZON)


FEATURE_NAMES = (
    ["bias", "log_vel7", "log_vel28", "vel_ratio", "log_vel28_obs",
     "censored_share28", "stockout_share28", "promo_next7", "discount_next7",
     "promo_last28", "sin_annual", "cos_annual", "trend_years", "log_price",
     "lead_time_days", "supplier_delay_prob", "days_of_cover",
     "fmt_supermarket", "fmt_express"]
    + [f"cat_{c}" for c in CATEGORIES[1:]]
)


# --------------------------------------------------------------------------
# Ridge regression (stdlib; normal equations + Gaussian elimination)
# --------------------------------------------------------------------------

@dataclass
class RidgeModel:
    weights: list[float]
    means: list[float]
    stds: list[float]
    smearing: float  # exp-residual mean correction, estimated on train only
    corrected: bool
    lam: float

    def predict(self, feats: list[float]) -> float:
        z = sum(w * ((f - m) / sd if sd > 0 else 0.0)
                for w, f, m, sd in zip(self.weights, feats, self.means, self.stds))
        return max(0.0, math.expm1(z) * self.smearing)


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        pivot = m[col][col]
        if abs(pivot) < 1e-12:
            continue
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                factor = m[r][col] / pivot
                for c in range(col, n + 1):
                    m[r][c] -= factor * m[col][c]
    return [m[i][n] / m[i][i] if abs(m[i][i]) > 1e-12 else 0.0 for i in range(n)]


def train_ridge(samples: list[tuple[list[float], float]], lam: float,
                corrected: bool) -> RidgeModel:
    """samples: (features, next-7d demand target). Log-target ridge."""
    dim = len(samples[0][0])
    means = [0.0] * dim
    for feats, _ in samples:
        for j, f in enumerate(feats):
            means[j] += f
    means = [v / len(samples) for v in means]
    var = [0.0] * dim
    for feats, _ in samples:
        for j, f in enumerate(feats):
            var[j] += (f - means[j]) ** 2
    stds = [math.sqrt(v / len(samples)) or 1.0 for v in var]
    means[0], stds[0] = 0.0, 1.0  # bias term unstandardised

    xtx = [[0.0] * dim for _ in range(dim)]
    xty = [0.0] * dim
    for feats, target in samples:
        z = [(f - means[j]) / stds[j] for j, f in enumerate(feats)]
        y = math.log1p(target)
        for i in range(dim):
            if z[i] == 0.0:
                continue
            xty[i] += z[i] * y
            row = xtx[i]
            zi = z[i]
            for j in range(i, dim):
                row[j] += zi * z[j]
    for i in range(dim):
        for j in range(i):
            xtx[i][j] = xtx[j][i]
        if i > 0:
            xtx[i][i] += lam
    weights = _solve(xtx, xty)
    model = RidgeModel(weights, means, stds, 1.0, corrected, lam)
    # Smearing correction from train residuals only (no holdout leakage).
    ratios = []
    for feats, target in samples:
        pred = model.predict(feats)
        if pred > 0:
            ratios.append((target + 1.0) / (pred + 1.0))
    model.smearing = sum(ratios) / len(ratios) if ratios else 1.0
    return model


# --------------------------------------------------------------------------
# Baselines + metrics
# --------------------------------------------------------------------------

def baseline_moving_average(pf: PairFeatures, t: int) -> float:
    """Legacy: 28-day mean observed sales x 7 (censoring ignored)."""
    return pf.window("obs", t - 28, t) / 28.0 * HORIZON


def baseline_seasonal_naive(pf: PairFeatures, t: int) -> float:
    """Same 7 days last year (observed); falls back to last 7 days."""
    if t >= 364:
        return pf.window("obs", t - 364, t - 357)
    return pf.window("obs", t - 7, t)


def wape(preds: list[float], actuals: list[float]) -> float:
    denom = sum(actuals)
    return sum(abs(p - a) for p, a in zip(preds, actuals)) / denom if denom else float("nan")


def bias(preds: list[float], actuals: list[float]) -> float:
    denom = sum(actuals)
    return sum(p - a for p, a in zip(preds, actuals)) / denom if denom else float("nan")


# --------------------------------------------------------------------------
# Stockout-risk alerts
# --------------------------------------------------------------------------

def _norm_sf(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def stockout_risk(forecast_horizon: float, available: float) -> float:
    """P(horizon demand > available stock + scheduled arrivals)."""
    sigma = max(math.sqrt(max(forecast_horizon, 1.0)), 0.18 * forecast_horizon)
    return _norm_sf((available - forecast_horizon) / sigma)


@dataclass
class AlertEval:
    alerts: int
    matched_alerts: int
    stockout_episodes: int
    detected_episodes: int
    lead_hours: list[float]

    @property
    def precision(self) -> float:
        return self.matched_alerts / self.alerts if self.alerts else 0.0

    @property
    def recall(self) -> float:
        return self.detected_episodes / self.stockout_episodes if self.stockout_episodes else 0.0

    @property
    def false_alert_rate(self) -> float:
        return 1.0 - self.precision if self.alerts else 0.0


def _shortfall(pf: PairFeatures, t: int, horizon: int) -> tuple[bool, int | None]:
    """Ground truth: does true demand over [t, t+horizon) exceed stock plus
    arrivals already scheduled at t? Returns (shortfall, depletion_day).
    This is the planner-alert ground truth: supply already in the pipeline
    will not cover demand, so a human decision is needed. (Realised shelf
    stockouts are fewer because the historical policy keeps reordering;
    counting those rescues as false alerts would punish correct warnings.)
    """
    s = pf.s
    available = float(s.stock_start[t])
    arrivals = dict(s.scheduled_arrivals[t])
    cumulative = 0.0
    for offset in range(horizon):
        day = t + offset
        if day >= len(s.true_demand):
            break
        if offset > 0:
            available += arrivals.get(offset, 0)
        cumulative += s.true_demand[day]
        if cumulative > available:
            return True, day
    return False, None


def evaluate_alerts(pfs: list[PairFeatures], model: RidgeModel,
                    start: int, end: int, threshold: float) -> AlertEval:
    """Daily alert origins in [start, end), horizon = lead time + 3 days
    (cover until a replenishment ordered today can arrive, plus buffer).
    7-day suppression per pair for alerts and shortfall episodes.
    Precision: share of alerts where a true supply shortfall exists over
    the horizon. Recall/lead: against realised shelf-stockout episodes
    (unmet demand > 0) with an alert in the preceding 7 days; lead time is
    alert day to realised stockout day.
    """
    alerts = matched = episodes = detected = 0
    lead_hours: list[float] = []
    for pf in pfs:
        s = pf.s
        horizon = s.pair.lead_time_days + 3
        alert_days: list[int] = []
        last_alert = -10**9
        for t in range(start, end):
            if t - last_alert < HORIZON:
                continue
            forecast_h = model.predict(pf.features(t, model.corrected)) \
                * horizon / HORIZON
            available = s.stock_start[t] + sum(
                qty for offset, qty in s.scheduled_arrivals[t]
                if offset <= horizon)
            if stockout_risk(forecast_h, available) >= threshold:
                alert_days.append(t)
                last_alert = t
        alerts += len(alert_days)
        for t in alert_days:
            shortfall, _ = _shortfall(pf, t, horizon)
            if shortfall:
                matched += 1
        # Recall / lead time against realised shelf-stockout episodes
        # (unmet demand > 0), 7-day suppression. Precision above uses the
        # supply-shortfall ground truth; the two are reported separately
        # and never blended into one number.
        last_ep = -10**9
        for t in range(start, end):
            if s.unmet_demand[t] > 0 and t - last_ep >= HORIZON:
                episodes += 1
                last_ep = t
                prior = [a for a in alert_days if t - HORIZON < a <= t]
                if prior:
                    detected += 1
                    lead_hours.append((t - prior[0]) * 24.0)
    return AlertEval(alerts, matched, episodes, detected, lead_hours)
