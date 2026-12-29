"""Nightly-batch baseline (the 'before' system), synthetic data only.

Fair legacy assumptions, documented so the comparison is not a strawman:
- ADF-style nightly batch lands the day's files and loads them at 02:00 UTC;
  a record becomes visible at the next 02:00 after its ingest_time.
- Basic validation only: identifiers present and quantities/stock
  non-negative; malformed rows are dropped and counted.
- No deduplication (duplicate POS/return records are applied again), no
  late-event policy (late rows simply land in a later batch), no phantom
  detection (latest reported stock is taken at face value), static reorder
  point of 50 units for the tracked cohort.
- Stock per store-SKU = latest reported_stock by event_time; sales/delivery
  deltas between inventory reports are not reconciled into stock.
"""
from __future__ import annotations

from collections import Counter

from .generator import BASE_EPOCH
from .pipeline import _percentile_from_minute_hist

BATCH_HOUR_UTC = 2
REORDER_POINT = 50


def _basic_valid(event: dict) -> bool:
    if not isinstance(event.get("store_id"), int) or event["store_id"] < 1:
        return False
    if not isinstance(event.get("sku_id"), int) or event["sku_id"] < 1:
        return False
    if not isinstance(event.get("event_time_epoch"), int):
        return False
    if not isinstance(event.get("ingest_time_epoch"), int):
        return False
    event_type = event.get("event_type")
    if event_type in ("sale", "delivery", "return"):
        qty = event.get("quantity")
        if not isinstance(qty, int) or qty < 1:
            return False
    elif event_type == "inventory":
        reported = event.get("reported_stock")
        if not isinstance(reported, int) or reported < 0:
            return False
    elif event_type == "price_promo":
        price = event.get("new_price_cents")
        if not isinstance(price, int) or price < 1:
            return False
    else:
        return False
    return True


def nightly_wait_seconds(ingest_time: int) -> int:
    """Seconds from ingest until the next 02:00 UTC batch load."""
    tod = (ingest_time - BASE_EPOCH) % 86400
    batch_tod = BATCH_HOUR_UTC * 3600
    if tod < batch_tod:
        return batch_tod - tod
    return 86400 - (tod - batch_tod)


class NightlyBaseline:
    def __init__(self, tracked_pairs=()):
        self.tracked = {tuple(p): {"stock": None, "anchor_time": None}
                        for p in tracked_pairs}
        self.counters: Counter = Counter()
        self.wait_hist = [0] * (24 * 60 + 1)       # ingest -> visible, minutes
        self.delay_hist = [0] * (7 * 24 * 60 + 1)  # source delay, minutes
        self.sales_qty_total = 0
        self.duplicate_sales_qty = 0

    def process_record(self, event: dict) -> str:
        c = self.counters
        c["records_seen"] += 1
        if not _basic_valid(event):
            c["dropped_basic_validation"] += 1
            return "dropped"
        c["applied"] += 1
        ingest = event["ingest_time_epoch"]
        delay = ingest - event["event_time_epoch"]
        if delay >= 0:
            self.delay_hist[min(delay // 60, len(self.delay_hist) - 1)] += 1
        wait_min = nightly_wait_seconds(ingest) // 60
        self.wait_hist[min(wait_min, len(self.wait_hist) - 1)] += 1

        if event.get("is_duplicate"):  # evaluator label only
            c["duplicates_applied"] += 1
            if event["event_type"] == "sale":
                self.duplicate_sales_qty += event["quantity"]
        if event["event_type"] == "sale":
            self.sales_qty_total += event["quantity"]

        pair = self.tracked.get((event["store_id"], event["sku_id"]))
        if pair is not None and event["event_type"] == "inventory":
            if pair["anchor_time"] is None or \
                    event["event_time_epoch"] >= pair["anchor_time"]:
                pair["stock"] = event["reported_stock"]
                pair["anchor_time"] = event["event_time_epoch"]
        return "applied"

    def estimates(self) -> dict:
        return {key: v["stock"] for key, v in self.tracked.items()}

    def metrics(self) -> dict:
        c = self.counters
        below = sum(1 for v in self.tracked.values()
                    if v["stock"] is not None and v["stock"] < REORDER_POINT)
        return {
            "records_seen": c["records_seen"],
            "applied": c["applied"],
            "dropped_basic_validation": c["dropped_basic_validation"],
            "duplicates_applied_double_counted": c["duplicates_applied"],
            "duplicate_sales_quantity_double_counted": self.duplicate_sales_qty,
            "sales_quantity_total_incl_duplicates": self.sales_qty_total,
            "tracked_pairs_below_static_reorder_point_50": below,
            "freshness_replay_derived": {
                "definition": ("visible at next 02:00 UTC batch after ingest_time; "
                               "source delay = ingest_time - event_time. "
                               "Replay-derived from timestamps."),
                "visible_after_ingest_p50_minutes":
                    _percentile_from_minute_hist(self.wait_hist, 50),
                "visible_after_ingest_p95_minutes":
                    _percentile_from_minute_hist(self.wait_hist, 95),
                "visible_after_ingest_max_minutes": 24 * 60,
                "source_delay_p95_minutes":
                    _percentile_from_minute_hist(self.delay_hist, 95),
            },
        }
