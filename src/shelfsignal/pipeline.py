"""Phase 2 local Bronze -> Silver -> Gold pipeline (synthetic data only).

Local equivalent of Azure Event Hubs -> Databricks Structured Streaming
(PySpark) -> Delta Lake on ADLS Gen2. The Databricks job code lives in
``databricks/`` and is mapped to this runner in docs/azure-architecture.md;
Azure execution is unmeasured (no Azure resources in Phase 2).

Streaming semantics implemented here:
- Records are replayed in ingest order (bronze partitioned by ingest_day,
  each chunk sorted by ingest_time) in bounded chunks; the full dataset is
  never loaded into RAM.
- Silver: contract validation with quarantine + reason codes, deduplication
  by event_id inside a bounded dedupe window (idempotent replay inside the
  window), late-arrival flagging, watermark + allowed-lateness policy.
- Gold: exact delta-accounting stock for the tracked store-SKU cohort
  (anchor = latest trusted inventory report, then sales/deliveries/returns
  deltas), phantom-inventory suspicion via reported-vs-estimated gap, sales
  velocity / days-of-cover inputs for Phase 3, and bounded aggregates by
  store / SKU / category / supplier for the broader estate.

Bounded state justification: dedupe ids are evicted after the dedupe window
(duplicates in this simulation arrive within 1 h; window is 2 days), tracked
cohort state is 500 pairs, aggregates are keyed by store (5k), SKU (100k),
category (16) and supplier (5k). Broader per-store-SKU state belongs in Delta
tables on Azure, not in driver RAM -- see honest limits in the Phase 2 report.

Label blindness: defect/scenario/ground-truth label fields are read ONLY by
the evaluator counters that score planted-defect recall. No pipeline decision
(validate / dedupe / late / anchor / phantom flag) uses them, and Silver
output strips them.
"""
from __future__ import annotations

import gzip
import json
import os
from collections import Counter, deque

from .contracts import COMMON_FIELDS, EVENT_TYPES, TYPE_FIELDS, _MINIMUMS
from .generator import BASE_EPOCH, sku_category

LABEL_FIELDS = ("defect_type", "scenario_label", "original_event_id",
                "is_duplicate", "is_late", "ground_truth_stock_after")

# Precomputed field specs for the fast validator (equivalent to
# contracts.validate_event; equivalence is unit-tested).
_FIELD_SPECS = {
    et: tuple({**COMMON_FIELDS, **TYPE_FIELDS[et]}.items()) for et in EVENT_TYPES
}
_COMMON_SPEC = tuple(COMMON_FIELDS.items())


def fast_validate(event: dict):
    """Return (reason_code, detail) or None if the event satisfies the contract."""
    event_type = event.get("event_type")
    if event_type not in _FIELD_SPECS:
        return ("unknown_event_type", f"event_type={event_type!r}")
    for name, (type_name, required) in _FIELD_SPECS[event_type]:
        value = event.get(name)
        if value is None:
            if required:
                return ("missing_field", name)
            continue
        if type_name == "int":
            if not isinstance(value, int) or isinstance(value, bool):
                return ("bad_type", name)
            minimum = _MINIMUMS.get(name)
            if minimum is not None and value < minimum:
                return ("below_minimum", f"{name}={value}")
        elif type_name == "str":
            if not isinstance(value, str) or value == "":
                return ("bad_type", name)
        elif type_name == "bool":
            if not isinstance(value, bool):
                return ("bad_type", name)
    if event["ingest_time_epoch"] < event["event_time_epoch"]:
        return ("time_order", "ingest_time_epoch before event_time_epoch")
    return None


def _percentile_from_minute_hist(hist: list[int], pct: float) -> float | None:
    total = sum(hist)
    if not total:
        return None
    target = total * pct / 100.0
    running = 0
    for minute, count in enumerate(hist):
        running += count
        if running >= target:
            return float(minute)
    return float(len(hist) - 1)


class _TrackedPair:
    __slots__ = ("anchor_stock", "anchor_time", "deltas", "sales",
                 "phantom_flags", "inventory_events", "last_reported",
                 "last_event_time", "supplier_delay_days", "deliveries")

    def __init__(self):
        self.anchor_stock = None
        self.anchor_time = None
        self.deltas = []          # (event_time, delta) sale-/delivery+/return+
        self.sales = []           # (event_time, quantity)
        self.phantom_flags = 0
        self.inventory_events = 0
        self.last_reported = None
        self.last_event_time = None
        self.supplier_delay_days = 0.0
        self.deliveries = 0

    def estimate_at(self, t: float):
        if self.anchor_stock is None:
            return None
        return self.anchor_stock + sum(
            d for et, d in self.deltas if self.anchor_time < et <= t)

    def estimate_final(self):
        if self.anchor_stock is None:
            return None
        return self.anchor_stock + sum(
            d for et, d in self.deltas if et > self.anchor_time)


class ShelfSignalPipeline:
    """Streaming-design Silver/Gold processor with bounded state."""

    def __init__(self, tracked_pairs=(), *,
                 late_threshold_seconds: int = 1800,
                 allowed_lateness_seconds: int = 7 * 86400,
                 dedupe_window_seconds: int = 2 * 86400,
                 phantom_gap_threshold: int = 15,
                 trigger_interval_seconds: int = 300):
        self.tracked = {tuple(p): _TrackedPair() for p in tracked_pairs}
        self.late_threshold = late_threshold_seconds
        self.allowed_lateness = allowed_lateness_seconds
        self.dedupe_window = dedupe_window_seconds
        self.phantom_gap_threshold = phantom_gap_threshold
        self.trigger_interval = trigger_interval_seconds

        self._seen: set[str] = set()
        self._seen_queue: deque = deque()  # (ingest_time, event_id)
        self.watermark = None              # max event_time applied/seen valid

        self.counters: Counter = Counter()
        self.quarantine_reasons: Counter = Counter()
        self.applied_by_type: Counter = Counter()
        # evaluator-only cross-tabs (labels never drive decisions)
        self.planted: Counter = Counter()
        self.duplicate_outcomes: Counter = Counter()
        self.invalid_outcomes: Counter = Counter()
        self.late_outcomes: Counter = Counter()
        self.phantom_tracked: Counter = Counter()  # detected / missed / false_flag

        self.store_agg: dict[int, list] = {}     # sales_qty, sales_cents, returns, deliveries, events
        self.sku_agg: dict[int, list] = {}       # sales_qty, events
        self.category_agg: dict[str, list] = {}  # sales_qty, events
        self.supplier_agg: dict[int, list] = {}  # deliveries, delay_days_total, late_deliveries
        self.delay_hist = [0] * (7 * 24 * 60 + 1)  # source delay, minute buckets to 7d

    # -- core -------------------------------------------------------------
    def process_record(self, event: dict, silver_sink=None, quarantine_sink=None) -> str:
        c = self.counters
        c["records_seen"] += 1
        is_dup_label = bool(event.get("is_duplicate"))
        is_late_label = bool(event.get("is_late"))
        is_invalid_label = event.get("defect_type") == "invalid"
        if is_dup_label:
            self.planted["duplicate"] += 1
        if is_late_label:
            self.planted["late"] += 1
        if is_invalid_label:
            self.planted["invalid"] += 1

        def outcome(name: str) -> str:
            if is_dup_label:
                self.duplicate_outcomes[name] += 1
            if is_invalid_label:
                self.invalid_outcomes[name] += 1
            if is_late_label:
                self.late_outcomes[name] += 1
            return name

        # 1. contract validation -> quarantine with reason code
        violation = fast_validate(event)
        if violation is not None:
            reason, detail = violation
            c["quarantined"] += 1
            self.quarantine_reasons[reason] += 1
            if event.get("event_type") == "sale" and event.get("quantity") == 0:
                # Generator emits quantity=0 when tracked stock is exhausted
                # (stockout-capped sale, unlabelled). It is a true contract
                # violation, not a pipeline false quarantine.
                c["quarantined_zero_quantity_stockout_capped"] += 1
            elif event.get("defect_type") is None and not is_dup_label:
                c["false_quarantines"] += 1
            if quarantine_sink is not None:
                quarantine_sink({**event, "_quarantine_reason": reason,
                                 "_quarantine_detail": detail})
            return outcome("quarantined")

        event_id = event["event_id"]
        ingest_time = event["ingest_time_epoch"]
        event_time = event["event_time_epoch"]

        # 2. deduplication by event_id (bounded window, idempotent replay)
        self._evict_seen(ingest_time)
        if event_id in self._seen:
            c["duplicates_removed"] += 1
            return outcome("duplicate_removed")
        self._seen.add(event_id)
        self._seen_queue.append((ingest_time, event_id))

        # 3. watermark + allowed lateness (too-late -> quarantine, never silent)
        if self.watermark is None or event_time > self.watermark:
            self.watermark = event_time
        delay = ingest_time - event_time
        if event_time < self.watermark - self.allowed_lateness:
            c["quarantined"] += 1
            c["too_late"] += 1
            self.quarantine_reasons["too_late"] += 1
            if quarantine_sink is not None:
                quarantine_sink({**event, "_quarantine_reason": "too_late",
                                 "_quarantine_detail":
                                 f"event_time {self.watermark - event_time}s behind watermark"})
            return outcome("too_late")

        is_late_arrival = delay > self.late_threshold
        if is_late_arrival:
            c["late_accepted"] += 1
        self.delay_hist[min(delay // 60, len(self.delay_hist) - 1)] += 1

        # 4. apply to Gold state
        c["applied"] += 1
        self.applied_by_type[event["event_type"]] += 1
        self._apply(event)

        # 5. Silver output: labels stripped, computed fields added
        if silver_sink is not None:
            silver = {k: v for k, v in event.items() if k not in LABEL_FIELDS}
            silver["ingest_lag_seconds"] = delay
            silver["is_late_arrival"] = is_late_arrival
            silver_sink(silver)
        return outcome("applied")

    def _evict_seen(self, ingest_time: int) -> None:
        cutoff = ingest_time - self.dedupe_window
        queue = self._seen_queue
        while queue and queue[0][0] < cutoff:
            _, old_id = queue.popleft()
            self._seen.discard(old_id)

    def _apply(self, event: dict) -> None:
        event_type = event["event_type"]
        store_id = event["store_id"]
        sku_id = event["sku_id"]
        event_time = event["event_time_epoch"]

        store = self.store_agg.get(store_id)
        if store is None:
            store = self.store_agg[store_id] = [0, 0, 0, 0, 0]
        store[4] += 1
        sku = self.sku_agg.get(sku_id)
        if sku is None:
            sku = self.sku_agg[sku_id] = [0, 0]
        sku[1] += 1
        category = sku_category(sku_id)
        cat = self.category_agg.get(category)
        if cat is None:
            cat = self.category_agg[category] = [0, 0]
        cat[1] += 1

        if event_type == "sale":
            qty = event["quantity"]
            store[0] += qty
            store[1] += qty * event["unit_price_cents"]
            sku[0] += qty
            cat[0] += qty
        elif event_type == "return":
            store[2] += event["quantity"]
        elif event_type == "delivery":
            store[3] += event["quantity"]
            supplier = self.supplier_agg.get(event["supplier_id"])
            if supplier is None:
                supplier = self.supplier_agg[event["supplier_id"]] = [0, 0.0, 0]
            delay_days = (event_time - event["expected_time_epoch"]) / 86400.0
            supplier[0] += 1
            supplier[1] += delay_days
            if delay_days > 1.0:
                supplier[2] += 1

        pair = self.tracked.get((store_id, sku_id))
        if pair is None:
            return
        pair.last_event_time = event_time
        if event_type == "sale":
            pair.deltas.append((event_time, -event["quantity"]))
            pair.sales.append((event_time, event["quantity"]))
        elif event_type == "delivery":
            pair.deltas.append((event_time, event["quantity"]))
            pair.deliveries += 1
            pair.supplier_delay_days += (
                event_time - event["expected_time_epoch"]) / 86400.0
        elif event_type == "return":
            pair.deltas.append((event_time, event["quantity"]))
        elif event_type == "inventory":
            pair.inventory_events += 1
            reported = event["reported_stock"]
            pair.last_reported = reported
            estimate = pair.estimate_at(event_time)
            is_phantom_label = event.get("scenario_label") == "phantom_inventory"
            if is_phantom_label:
                self.planted["phantom_tracked_inventory"] += 1
            if estimate is not None and reported - estimate > self.phantom_gap_threshold:
                # suspected phantom inventory: do not anchor to inflated
                # report; keep delta-accounting estimate, raise cycle-count flag
                pair.phantom_flags += 1
                self.counters["phantom_suspected"] += 1
                if is_phantom_label:
                    self.phantom_tracked["detected"] += 1
                else:
                    self.phantom_tracked["false_flag"] += 1
            else:
                if is_phantom_label:
                    self.phantom_tracked["missed"] += 1
                if pair.anchor_time is None or event_time >= pair.anchor_time:
                    pair.anchor_stock = reported
                    pair.anchor_time = event_time

    # -- outputs ----------------------------------------------------------
    def gold_tracked_rows(self) -> list[dict]:
        end = self.watermark or BASE_EPOCH
        rows = []
        for (store_id, sku_id), pair in sorted(self.tracked.items()):
            estimate = pair.estimate_final()
            vel7 = sum(q for t, q in pair.sales if t > end - 7 * 86400) / 7.0
            vel30 = sum(q for t, q in pair.sales if t > end - 30 * 86400) / 30.0
            rows.append({
                "store_id": store_id,
                "sku_id": sku_id,
                "estimated_stock": estimate,
                "last_reported_stock": pair.last_reported,
                "anchor_time_epoch": pair.anchor_time,
                "sales_velocity_7d_per_day": round(vel7, 3),
                "sales_velocity_30d_per_day": round(vel30, 3),
                "days_of_cover_at_30d_velocity": (
                    round(estimate / vel30, 2) if estimate is not None and vel30 > 0 else None),
                "phantom_suspected_flags": pair.phantom_flags,
                "inventory_events": pair.inventory_events,
                "deliveries": pair.deliveries,
                "avg_supplier_delay_days": (
                    round(pair.supplier_delay_days / pair.deliveries, 3)
                    if pair.deliveries else None),
            })
        return rows

    def metrics(self) -> dict:
        c = self.counters
        planted_dup = self.planted["duplicate"]
        planted_invalid = self.planted["invalid"]
        planted_late = self.planted["late"]
        phantom_planted = self.planted["phantom_tracked_inventory"]
        return {
            "records_seen": c["records_seen"],
            "applied": c["applied"],
            "applied_by_type": dict(sorted(self.applied_by_type.items())),
            "quarantined": c["quarantined"],
            "quarantine_reasons": dict(sorted(self.quarantine_reasons.items())),
            "false_quarantines": c["false_quarantines"],
            "quarantined_zero_quantity_stockout_capped":
                c["quarantined_zero_quantity_stockout_capped"],
            "duplicates_removed": c["duplicates_removed"],
            "double_counted_duplicates": self.duplicate_outcomes["applied"],
            "late_accepted": c["late_accepted"],
            "too_late_quarantined": c["too_late"],
            "phantom_suspected_flags": c["phantom_suspected"],
            "planted_defects_evaluator": dict(sorted(self.planted.items())),
            "duplicate_outcomes": dict(sorted(self.duplicate_outcomes.items())),
            "invalid_outcomes": dict(sorted(self.invalid_outcomes.items())),
            "late_outcomes": dict(sorted(self.late_outcomes.items())),
            "recall": {
                "duplicate_not_applied": _ratio(
                    planted_dup - self.duplicate_outcomes["applied"], planted_dup),
                "invalid_quarantined": _ratio(
                    self.invalid_outcomes["quarantined"], planted_invalid),
                "late_flagged_and_accepted": _ratio(
                    self.late_outcomes["applied"], planted_late),
                "phantom_tracked_detected": _ratio(
                    self.phantom_tracked["detected"], phantom_planted),
            },
            "phantom_tracked": dict(sorted(self.phantom_tracked.items())),
            "freshness_replay_derived": {
                "definition": ("available_time = ingest_time + trigger interval "
                               f"({self.trigger_interval}s design); source delay = "
                               "ingest_time - event_time from record timestamps. "
                               "Replay-derived, not live Azure latency."),
                "source_delay_p50_minutes": _percentile_from_minute_hist(self.delay_hist, 50),
                "source_delay_p95_minutes": _percentile_from_minute_hist(self.delay_hist, 95),
                "available_after_ingest_minutes": self.trigger_interval / 60.0,
                "available_after_event_p95_minutes": (
                    (_percentile_from_minute_hist(self.delay_hist, 95) or 0)
                    + self.trigger_interval / 60.0),
            },
            "gold_state_sizes": {
                "tracked_pairs": len(self.tracked),
                "stores": len(self.store_agg),
                "skus": len(self.sku_agg),
                "categories": len(self.category_agg),
                "suppliers": len(self.supplier_agg),
                "dedupe_ids_retained_at_end": len(self._seen),
            },
        }


def _ratio(num: int, den: int):
    return round(num / den, 4) if den else None


def accuracy(estimates: dict, truth: dict) -> dict:
    """Inventory accuracy of {(store,sku): estimate} vs ground-truth stock."""
    errors = []
    within2 = 0
    missing = 0
    for key, true_stock in truth.items():
        estimate = estimates.get(key)
        if estimate is None:
            missing += 1
            continue
        err = abs(estimate - true_stock)
        errors.append(err)
        if err <= 2:
            within2 += 1
    n = len(errors)
    return {
        "pairs_scored": n,
        "pairs_missing_estimate": missing,
        "within_2_units": within2,
        "within_2_units_pct": round(100.0 * within2 / n, 2) if n else None,
        "mean_abs_error_units": round(sum(errors) / n, 3) if n else None,
        "max_abs_error_units": max(errors) if errors else None,
    }


def iter_bronze_chunks(bronze_dir: str):
    """Yield lists of records, partition order, ingest-sorted within chunk.

    Bounded memory: one chunk file (<= chunk_size records) at a time.
    """
    partitions = sorted(
        d for d in os.listdir(bronze_dir)
        if os.path.isdir(os.path.join(bronze_dir, d)))
    for partition in partitions:
        part_dir = os.path.join(bronze_dir, partition)
        for name in sorted(os.listdir(part_dir)):
            if not name.endswith(".jsonl.gz"):
                continue
            records = []
            with gzip.open(os.path.join(part_dir, name), "rb") as fh:
                for line in fh:
                    records.append(json.loads(line))
            records.sort(key=lambda r: r["ingest_time_epoch"])
            yield records


def dir_size_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))
    return total
