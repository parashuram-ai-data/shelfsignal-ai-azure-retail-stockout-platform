"""Ground-truth inventory reconciliation scenario (synthetic).

The identity every inventory system must satisfy for a store-SKU pair:

    true_stock = initial + receipts - sales + returns - shrinkage

Phantom inventory is the gap between what the system reports and this
truth. This small labelled scenario is the exact-arithmetic anchor that
the Phase 2 pipeline reconciliation will be tested against at scale.
"""
from __future__ import annotations


def build_scenario() -> dict:
    """One store-SKU pair over one week, with a phantom-inventory gap."""
    initial = 120
    receipts = [200, 150]          # two supplier deliveries
    sales = [45, 60, 38, 72, 55]   # five days of POS sales
    returns = [3, 2]
    shrinkage = 14                 # damage/theft/miscount: real stock gone,
    #                                but the system never recorded it
    true_stock = initial + sum(receipts) - sum(sales) + sum(returns) - shrinkage
    system_reported = initial + sum(receipts) - sum(sales) + sum(returns)
    return {
        "store_id": 101,
        "sku_id": 4242,
        "initial_stock": initial,
        "receipts": receipts,
        "sales": sales,
        "returns": returns,
        "shrinkage": shrinkage,
        "true_stock": true_stock,
        "system_reported_stock": system_reported,
        "phantom_gap": system_reported - true_stock,
    }


def reconcile(initial: int, receipts, sales, returns, shrinkage: int) -> int:
    return initial + sum(receipts) - sum(sales) + sum(returns) - shrinkage
