"""Tracked-cohort daily demand simulation for Phase 3 forecasting.

Synthetic Walmart-style data only -- never real Walmart data.

Why a separate simulation: the Phase 1/2 event generator caps tracked sales
at available stock and does not expose uncensored true demand, and changing
its record stream would invalidate Phase 1/2 hashes and results. Phase 3
therefore simulates daily demand for a tracked store-SKU cohort with exact
true-demand ground truth, a historical replenishment policy, and observed
sales censored by stockouts (sales = min(true demand, stock available)).
Forecasts are trained on observed/corrected sales only and evaluated
against true demand, which the model never sees as an input.

Demand patterns (weekly/annual seasonality, promotion lift, spikes,
overdispersion, supplier delays) are stated simulation assumptions, not
measurements of any real retailer.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from .generator import CATEGORIES, base_price_cents, store_format

# Monday..Sunday multipliers (assumption).
DOW_FACTORS = (0.92, 0.90, 0.95, 1.00, 1.08, 1.25, 1.15)
# Categories with stronger weekend demand (assumption).
WEEKEND_HEAVY = {"grocery", "meat", "bakery", "beverages", "snacks", "toys"}


@dataclass
class Pair:
    pair_id: int
    store_id: int
    sku_id: int
    category: str
    store_format: str
    base_rate: float          # nominal mean daily demand before factors
    price_cents: int
    lead_time_days: int       # supplier lead time, 2..5
    delay_prob: float         # probability a delivery arrives 1-4 days late
    seasonal_amp: float
    seasonal_phase: float     # radians
    trend_per_day: float


@dataclass
class PairSeries:
    pair: Pair
    true_demand: list[int] = field(default_factory=list)
    observed_sales: list[int] = field(default_factory=list)
    stock_start: list[int] = field(default_factory=list)
    stock_end: list[int] = field(default_factory=list)
    on_order_start: list[int] = field(default_factory=list)
    unmet_demand: list[int] = field(default_factory=list)
    promo: list[int] = field(default_factory=list)          # 1 if on promotion
    discount: list[float] = field(default_factory=list)     # 0..0.35
    censored: list[bool] = field(default_factory=list)      # stock hit zero; demand may exceed sales
    deliveries: list[int] = field(default_factory=list)     # units received that day
    # Snapshot at start of day (after that day's order decision): scheduled
    # arrivals as (offset_days, qty) for offset 1..7. Known-at-the-time
    # information only; orders placed later are not in earlier snapshots.
    scheduled_arrivals: list[tuple] = field(default_factory=list)


def _poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam < 30:
        limit = math.exp(-lam)
        k, p = 0, 1.0
        while True:
            p *= rng.random()
            if p <= limit:
                return k
            k += 1
    # Normal approximation is accurate at these rates and much faster.
    return max(0, round(rng.gauss(lam, math.sqrt(lam))))


def make_pairs(n_pairs: int, seed: int) -> list[Pair]:
    rng = random.Random(seed + 31337)
    pairs = []
    for i in range(n_pairs):
        store_id = rng.randint(1, 5000)
        sku_id = 1 + int(100_000 * rng.random() ** 2.2)
        category = CATEGORIES[i % len(CATEGORIES)]
        fmt = store_format(store_id)
        fmt_mult = {"express": 0.55, "supermarket": 0.85, "supercenter": 1.15}[fmt]
        base = math.exp(rng.gauss(math.log(28.0), 0.55)) * fmt_mult
        base = min(110.0, max(6.0, base))
        pairs.append(Pair(
            pair_id=i, store_id=store_id, sku_id=sku_id, category=category,
            store_format=fmt, base_rate=base,
            price_cents=base_price_cents(sku_id),
            lead_time_days=rng.randint(2, 5),
            delay_prob=rng.uniform(0.05, 0.30),
            seasonal_amp=rng.uniform(0.05, 0.20),
            seasonal_phase=rng.uniform(0, 2 * math.pi),
            trend_per_day=rng.uniform(-0.0004, 0.0008),
        ))
    return pairs


def _demand_mean(pair: Pair, day: int, promo: int, discount: float,
                 rng: random.Random) -> float:
    dow = DOW_FACTORS[day % 7]
    if pair.category in WEEKEND_HEAVY and day % 7 >= 5:
        dow *= 1.12
    annual = 1.0 + pair.seasonal_amp * math.sin(
        2 * math.pi * day / 365.0 + pair.seasonal_phase)
    trend = (1.0 + pair.trend_per_day) ** day
    promo_lift = 1.0 + 2.2 * discount if promo else 1.0
    spike = rng.uniform(2.0, 4.0) if rng.random() < 0.01 else 1.0
    return pair.base_rate * dow * annual * trend * promo_lift * spike


def simulate(n_pairs: int = 600, days: int = 560, seed: int = 42) -> list[PairSeries]:
    """Simulate daily true demand, historical replenishment, censored sales.

    Historical policy (the "before" world the training data comes from):
    daily review, static reorder point = nominal rate x (lead + 3 days),
    order up to nominal rate x (lead + 9 days); deliveries arrive after the
    supplier lead time plus a random delay with the pair's delay probability.
    """
    rng = random.Random(seed + 777_000)
    series_list: list[PairSeries] = []
    for pair in make_pairs(n_pairs, seed):
        s = PairSeries(pair=pair)
        # Promotion calendar: blocks of 3-7 days, roughly 12% of days.
        promo_days: dict[int, float] = {}
        day = rng.randint(0, 20)
        while day < days:
            length = rng.randint(3, 7)
            discount = rng.uniform(0.10, 0.35)
            for d in range(day, min(days, day + length)):
                promo_days[d] = discount
            day += length + rng.randint(18, 55)

        stock = round(pair.base_rate * 8)
        arrivals: dict[int, int] = {}
        reorder_point = pair.base_rate * (pair.lead_time_days + 3)
        order_up_to = pair.base_rate * (pair.lead_time_days + 9)
        for day in range(days):
            received = arrivals.pop(day, 0)
            stock += received
            on_order = sum(arrivals.values())
            # Historical replenishment decision at start of day.
            if stock + on_order <= reorder_point:
                qty = max(0, round(order_up_to - stock - on_order))
                if qty > 0:
                    delay = rng.randint(1, 4) if rng.random() < pair.delay_prob else 0
                    arrive_day = day + pair.lead_time_days + delay
                    arrivals[arrive_day] = arrivals.get(arrive_day, 0) + qty
                    on_order += qty
            s.scheduled_arrivals.append(tuple(sorted(
                (arrive - day, qty) for arrive, qty in arrivals.items()
                if 1 <= arrive - day <= 7)))
            discount = promo_days.get(day, 0.0)
            promo = 1 if discount > 0 else 0
            mean = _demand_mean(pair, day, promo, discount, rng)
            # Overdispersed demand: gamma mixing (shape 12) around the mean.
            lam = rng.gammavariate(12.0, mean / 12.0)
            demand = _poisson(rng, lam)
            sales = min(demand, stock)
            s.true_demand.append(demand)
            s.observed_sales.append(sales)
            s.stock_start.append(stock)
            s.on_order_start.append(on_order)
            s.deliveries.append(received)
            stock -= sales
            s.stock_end.append(stock)
            s.unmet_demand.append(demand - sales)
            s.promo.append(promo)
            s.discount.append(discount)
            s.censored.append(stock == 0)
        series_list.append(s)
    return series_list
