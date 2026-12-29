"""Replenishment policy simulation: static vs forecast-driven (Phase 3).

Synthetic Walmart-style data only. Both policies face the identical true
demand stream, initial stock, lead times and supplier-delay draws are
policy-specific order timing only. Business outcomes are modelled inside
this simulator with assumptions printed in the Phase 3 report; they are
not real retailer savings.

Baseline: static order-up-to level from the pair's pre-period observed
mean demand (legacy master-data rate), fixed safety stock.
Forecast policy: daily order-up-to from the frozen forecast model scaled
to lead+review horizon plus safety stock. A human-approval gate sits on
top in the full system (Phase 4); this simulation measures the policy the
human would be approving, and emergency orders are counted, not hidden.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .forecast import HORIZON, PairFeatures, RidgeModel

SAFETY_Z = 1.65
REVIEW_DAYS = 1


@dataclass
class PolicyResult:
    stockout_hours: float
    lost_units: int
    demand_units: int
    avg_inventory_units: float
    avg_inventory_value_cents: float
    excess_inventory_units: float  # avg units above 7 days of cover
    orders: int
    emergency_orders: int

    @property
    def fill_rate(self) -> float:
        return 1.0 - self.lost_units / self.demand_units if self.demand_units else 1.0


def simulate_policy(pfs: list[PairFeatures], start: int, end: int,
                    model: RidgeModel | None, seed: int) -> PolicyResult:
    """model=None -> static baseline; otherwise forecast-driven policy."""
    rng = random.Random(seed + (1 if model else 0))
    stockout_hours = 0.0
    lost = demand_total = orders = emergency = 0
    inv_units_days = inv_value_days = excess_days = 0.0
    pair_days = 0
    for pf in pfs:
        s, p = pf.s, pf.s.pair
        # Legacy nominal rate: pre-period observed mean (censoring included).
        nominal = pf.window("obs", max(0, start - 84), start) / max(1, min(84, start))
        horizon = p.lead_time_days + REVIEW_DAYS
        stock = float(s.stock_start[start])
        arrivals: dict[int, float] = {}
        for day in range(start, end):
            stock += arrivals.pop(day, 0.0)
            on_order = sum(arrivals.values())
            # Same safety-stock formula for both policies (like-for-like):
            # only the demand estimate differs (static nominal vs forecast).
            if model is None:
                daily_rate = nominal
            else:
                forecast_7d = model.predict(pf.features(day, model.corrected))
                daily_rate = forecast_7d / HORIZON
            horizon_demand = daily_rate * horizon
            sigma = max(math.sqrt(max(horizon_demand, 1.0)),
                        0.18 * horizon_demand)
            order_up_to = horizon_demand + SAFETY_Z * sigma
            position = stock + on_order
            if position < order_up_to:
                qty = order_up_to - position
                delay = rng.randint(1, 4) if rng.random() < p.delay_prob else 0
                arrive = day + p.lead_time_days + delay
                arrivals[arrive] = arrivals.get(arrive, 0.0) + qty
                orders += 1
                on_order += qty
            # Emergency expedite: shelf empty/near-empty, nothing due tomorrow.
            due_tomorrow = arrivals.get(day + 1, 0.0)
            if stock <= daily_rate * 0.5 and due_tomorrow <= 0 and on_order > 0:
                qty = daily_rate * 3
                arrivals[day + 1] = arrivals.get(day + 1, 0.0) + qty
                emergency += 1
            demand = s.true_demand[day]
            sales = min(demand, stock)
            unmet = demand - sales
            if unmet > 0:
                # Shelf empties partway through the day (uniform demand).
                stockout_hours += 24.0 * (unmet / demand if demand else 1.0)
            lost += unmet
            demand_total += demand
            stock -= sales
            inv_units_days += stock
            inv_value_days += stock * p.price_cents
            excess_days += max(0.0, stock - 7.0 * max(daily_rate, 0.1))
            pair_days += 1
    return PolicyResult(
        stockout_hours=stockout_hours, lost_units=lost,
        demand_units=demand_total,
        avg_inventory_units=inv_units_days / pair_days,
        avg_inventory_value_cents=inv_value_days / pair_days,
        excess_inventory_units=excess_days / pair_days,
        orders=orders, emergency_orders=emergency,
    )
