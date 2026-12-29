"""Chunked, deterministic synthetic retail event generator.

Synthetic Walmart-style data only -- never real Walmart data.
Events are generated and written in chunks; the full dataset is never
loaded into RAM, which is what makes the 10M / 100M / 1B tiers feasible
with the same code path. Same seed + same config => identical output
(chunk size only changes file splitting, never the event sequence).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

BASE_EPOCH = 1735689600  # 2025-01-01T00:00:00Z
REGIONS = ("north", "south", "east", "west", "central",
           "northeast", "southeast", "northwest", "southwest", "midwest")
CATEGORIES = ("grocery", "dairy", "produce", "meat", "bakery", "frozen",
              "beverages", "snacks", "household", "personal_care",
              "electronics", "apparel", "toys", "pharmacy", "pet", "auto")
RETURN_REASONS = ("damaged", "wrong_item", "changed_mind", "expired", "quality")
SOURCE_SYSTEMS = {
    "sale": "pos", "inventory": "store_inventory", "delivery": "supplier_edi",
    "return": "pos_returns", "price_promo": "pricing_service",
}


@dataclass
class GeneratorConfig:
    events: int = 100_000
    seed: int = 42
    stores: int = 5_000
    skus: int = 100_000
    days: int = 365
    chunk_size: int = 50_000
    duplicate_rate: float = 0.02
    late_rate: float = 0.05
    invalid_rate: float = 0.01
    phantom_rate: float = 0.03        # share of inventory events
    supplier_delay_rate: float = 0.10  # share of delivery events
    demand_spike_rate: float = 0.03    # share of sale events
    tracked_pairs: int = 500           # store-SKU pairs with ground-truth stock
    tracked_share: float = 0.02        # share of events aimed at tracked pairs
    layout: str = "event_type"         # or "ingest_day" (Phase 2 bronze landing);
                                       # layout changes files only, never records/hash


def store_format(store_id: int) -> str:
    r = store_id % 10
    return "supercenter" if r < 5 else "supermarket" if r < 8 else "express"


def sku_category(sku_id: int) -> str:
    return CATEGORIES[(sku_id // 6250) % len(CATEGORIES)]


def base_price_cents(sku_id: int) -> int:
    return 99 + (((sku_id * 1103515245 + 12345) >> 8) % 20000)


class _ChunkWriter:
    """Writes JSONL.gz partitioned by a caller-supplied label, per chunk.

    Phase 1 layout partitions by event_type; Phase 2 bronze landing
    partitions by ingest_day (like Event Hubs Capture into ADLS Gen2), so
    the pipeline can replay in ingest order. Records are identical either
    way; only file layout changes.
    """

    def __init__(self, out_dir: str, chunk_size: int):
        self.out_dir = out_dir
        self.chunk_size = chunk_size
        self.buffers: dict[str, list[bytes]] = defaultdict(list)
        self.chunk_index: Counter = Counter()
        self.files: list[dict] = []
        self.raw_bytes = 0
        self.buffered = 0  # total lines in RAM across partitions (bounded)

    def write(self, partition: str, line: bytes) -> None:
        self.raw_bytes += len(line)
        buf = self.buffers[partition]
        buf.append(line)
        self.buffered += 1
        if len(buf) >= self.chunk_size:
            self._flush(partition)
        elif self.buffered > 2 * self.chunk_size:
            # many partitions (ingest_day): flush the largest so total
            # buffered lines stay bounded regardless of partition count
            largest = max(self.buffers, key=lambda p: len(self.buffers[p]))
            self._flush(largest)

    def _flush(self, partition: str) -> None:
        buf = self.buffers[partition]
        if not buf:
            return
        part_dir = os.path.join(self.out_dir, partition)
        os.makedirs(part_dir, exist_ok=True)
        name = f"chunk-{self.chunk_index[partition]:05d}.jsonl.gz"
        path = os.path.join(part_dir, name)
        with gzip.open(path, "wb", compresslevel=6) as fh:
            fh.writelines(buf)
        self.files.append({
            "path": os.path.relpath(path, self.out_dir),
            "records": len(buf),
            "compressed_bytes": os.path.getsize(path),
        })
        self.chunk_index[partition] += 1
        self.buffered -= len(buf)
        self.buffers[partition] = []

    def close(self) -> None:
        for partition in list(self.buffers):
            self._flush(partition)


def _partition(config: GeneratorConfig, event: dict) -> str:
    if config.layout == "ingest_day":
        day = (event["ingest_time_epoch"] - BASE_EPOCH) // 86400
        return f"ingest_day={day:03d}"
    return f"event_type={event['event_type']}"


def generate(config: GeneratorConfig, out_dir: str) -> dict:
    """Generate `config.events` records into `out_dir`; return summary dict."""
    if config.events <= 0:
        raise ValueError("events must be positive")
    if config.layout not in ("event_type", "ingest_day"):
        raise ValueError(f"unknown layout: {config.layout!r}")
    os.makedirs(out_dir, exist_ok=True)
    rng = random.Random(config.seed)
    window = config.days * 86400

    # Tracked cohort: store-SKU pairs whose true stock we maintain exactly,
    # so inventory accuracy / phantom inventory can be measured, not guessed.
    cohort_rng = random.Random(config.seed + 999)
    tracked: dict[tuple[int, int], int] = {}
    tracked_keys: list[tuple[int, int]] = []
    while len(tracked_keys) < config.tracked_pairs:
        key = (cohort_rng.randint(1, config.stores),
               1 + int(config.skus * cohort_rng.random() ** 2.2))
        if key not in tracked:
            tracked[key] = cohort_rng.randint(50, 300)
            tracked_keys.append(key)
    tracked_initial = dict(tracked)

    writer = _ChunkWriter(out_dir, config.chunk_size)
    by_type: Counter = Counter()
    defects: Counter = Counter()
    scenarios: Counter = Counter()
    digest = hashlib.sha256()
    previous: dict | None = None
    started = time.perf_counter()

    for i in range(config.events):
        # --- duplicate injection: re-emit previous event, same event_id ---
        if previous is not None and rng.random() < config.duplicate_rate:
            event = dict(previous)
            event["is_duplicate"] = True
            event["original_event_id"] = previous["event_id"]
            event["defect_type"] = "duplicate"
            event["ingest_time_epoch"] = previous["ingest_time_epoch"] + rng.randint(30, 3600)
            defects["duplicate"] += 1
            by_type[event["event_type"]] += 1
            scenarios[event["scenario_label"]] += 1
            line = (json.dumps(event, separators=(",", ":")) + "\n").encode()
            digest.update(line)
            writer.write(_partition(config, event), line)
            continue

        # --- event type by target mix: 70/15/8/4/3 ---
        roll = rng.random()
        if roll < 0.70:
            event_type = "sale"
        elif roll < 0.85:
            event_type = "inventory"
        elif roll < 0.93:
            event_type = "delivery"
        elif roll < 0.97:
            event_type = "return"
        else:
            event_type = "price_promo"

        # --- store / SKU with popularity skew + assortment plausibility ---
        is_tracked = rng.random() < config.tracked_share
        if is_tracked:
            store_id, sku_id = tracked_keys[rng.randrange(len(tracked_keys))]
        else:
            store_id = 1 + int(config.stores * rng.random() ** 1.3)
            sku_id = 1 + int(config.skus * rng.random() ** 2.2)
            if store_format(store_id) == "express" and sku_id > 20_000:
                sku_id = 1 + sku_id % 20_000  # small stores carry popular SKUs only
            elif store_format(store_id) == "supermarket" and sku_id > 60_000:
                sku_id = 1 + sku_id % 60_000
        sku_id = min(sku_id, config.skus)
        store_id = min(store_id, config.stores)

        event_time = BASE_EPOCH + int(window * i / config.events) + rng.randint(-300, 300)
        event_time = max(event_time, BASE_EPOCH)
        is_late = rng.random() < config.late_rate
        delay = rng.randint(3600, 3 * 86400) if is_late else rng.randint(5, 600)
        is_invalid = rng.random() < config.invalid_rate
        scenario = "normal"
        defect = None
        if is_late:
            defects["late"] += 1
            defect = "late"
        if is_invalid:
            defects["invalid"] += 1
            defect = "invalid"

        event = {
            "event_id": f"evt-{config.seed}-{i:012d}",
            "event_type": event_type,
            "event_time_epoch": event_time,
            "ingest_time_epoch": event_time + delay,
            "store_id": store_id,
            "sku_id": sku_id,
            "region": REGIONS[store_id % len(REGIONS)],
            "source_system": SOURCE_SYSTEMS[event_type],
            "defect_type": defect,
            "scenario_label": scenario,
            "original_event_id": None,
            "is_duplicate": False,
            "is_late": is_late,
            "ground_truth_stock_after": None,
        }

        key = (store_id, sku_id)
        truth = tracked.get(key) if is_tracked else None

        if event_type == "sale":
            quantity = rng.randint(5, 30) if is_tracked else rng.randint(1, 5)
            if rng.random() < config.demand_spike_rate:
                scenario = "demand_spike"
                quantity *= rng.randint(5, 20)
            if truth is not None and not is_invalid:
                quantity = min(quantity, truth)  # cannot sell what is not there
                truth -= quantity
                tracked[key] = truth
            event.update(quantity=quantity,
                         unit_price_cents=base_price_cents(sku_id),
                         transaction_id=f"txn-{store_id}-{i}",
                         channel="store" if rng.random() < 0.9 else "online")
        elif event_type == "inventory":
            reported = truth if truth is not None else rng.randint(0, 500)
            if rng.random() < config.phantom_rate:
                scenario = "phantom_inventory"
                defects["phantom_inventory"] += 1
                if defect is None:
                    defect = "phantom_inventory"
                reported += rng.randint(20, 200)  # system thinks stock exists; shelf is emptier
            event.update(reported_stock=reported,
                         count_method="cycle_count" if rng.random() < 0.3 else "system_estimate")
        elif event_type == "delivery":
            quantity = rng.randint(20, 120) if is_tracked else rng.randint(50, 1000)
            expected = event_time - rng.randint(0, 3600)
            if rng.random() < config.supplier_delay_rate:
                scenario = "supplier_delay"
                expected = event_time - rng.randint(1, 5) * 86400
            if truth is not None and not is_invalid:
                truth += quantity
                tracked[key] = truth
            event.update(quantity=quantity,
                         supplier_id=rng.randint(1, 5000),
                         expected_time_epoch=expected,
                         purchase_order_id=f"po-{store_id}-{i}")
        elif event_type == "return":
            quantity = rng.randint(1, 3)
            if truth is not None and not is_invalid:
                truth += quantity
                tracked[key] = truth
            event.update(quantity=quantity,
                         reason_code=RETURN_REASONS[rng.randrange(len(RETURN_REASONS))],
                         original_transaction_id=f"txn-{store_id}-{max(0, i - rng.randint(1, 1000))}")
        else:  # price_promo
            old_price = base_price_cents(sku_id)
            on_promo = rng.random() < 0.7
            new_price = max(1, int(old_price * rng.uniform(0.6, 0.95))) if on_promo \
                else int(old_price * rng.uniform(1.0, 1.1))
            event.update(old_price_cents=old_price, new_price_cents=new_price,
                         promotion_id=f"promo-{rng.randint(1, 2000)}" if on_promo else None)

        event["scenario_label"] = scenario
        event["defect_type"] = defect
        if truth is not None:
            event["ground_truth_stock_after"] = truth

        if is_invalid:
            # Corrupt one required field; contract validation must reject this.
            if event_type == "inventory":
                event["reported_stock"] = -5
            elif event_type == "price_promo":
                event["new_price_cents"] = 0
            elif rng.random() < 0.5:
                event["quantity"] = -1
            else:
                event["store_id"] = None

        by_type[event_type] += 1
        scenarios[scenario] += 1
        line = (json.dumps(event, separators=(",", ":")) + "\n").encode()
        digest.update(line)
        writer.write(_partition(config, event), line)
        previous = event

    writer.close()
    elapsed = time.perf_counter() - started
    compressed = sum(f["compressed_bytes"] for f in writer.files)
    summary = {
        "synthetic_data": True,
        "note": "Synthetic Walmart-style data; not real Walmart data.",
        "config": asdict(config),
        "records": config.events,
        "elapsed_seconds": round(elapsed, 3),
        "events_per_second": round(config.events / elapsed) if elapsed else None,
        "raw_jsonl_bytes": writer.raw_bytes,
        "compressed_bytes": compressed,
        "compression_ratio": round(writer.raw_bytes / compressed, 2) if compressed else None,
        "by_event_type": dict(sorted(by_type.items())),
        "defect_counts": dict(sorted(defects.items())),
        "scenario_counts": dict(sorted(scenarios.items())),
        "tracked_pairs": len(tracked_keys),
        "tracked_initial_stock_total": sum(tracked_initial.values()),
        "tracked_final_stock_total": sum(tracked.values()),
        # per-pair ground truth for evaluation only (never a pipeline input
        # for stock values; Phase 2 gold cohort = these store-SKU pairs)
        "tracked_initial_stock": {f"{s}:{k}": v for (s, k), v in sorted(tracked_initial.items())},
        "tracked_final_stock": {f"{s}:{k}": v for (s, k), v in sorted(tracked.items())},
        "sha256_of_records": digest.hexdigest(),
        "files": writer.files,
    }
    with open(os.path.join(out_dir, "summary.json"), "w") as fh:
        json.dump(summary, fh, indent=2)
    return summary
