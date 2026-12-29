import copy
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from shelfsignal.baseline import NightlyBaseline, nightly_wait_seconds
from shelfsignal.contracts import validate_event
from shelfsignal.generator import BASE_EPOCH, GeneratorConfig, generate
from shelfsignal.pipeline import (ShelfSignalPipeline, accuracy, fast_validate,
                                 iter_bronze_chunks)

T0 = BASE_EPOCH


def event(event_id, event_type, event_time, ingest_time=None, **fields):
    base = {
        "event_id": event_id, "event_type": event_type,
        "event_time_epoch": event_time,
        "ingest_time_epoch": ingest_time if ingest_time is not None else event_time + 60,
        "store_id": 1, "sku_id": 2, "region": "north",
        "source_system": "pos", "defect_type": None, "scenario_label": "normal",
        "original_event_id": None, "is_duplicate": False, "is_late": False,
        "ground_truth_stock_after": None,
    }
    base.update(fields)
    return base


def sale(eid, t, qty, **kw):
    return event(eid, "sale", t, quantity=qty, unit_price_cents=499,
                 transaction_id=f"txn-{eid}", channel="store", **kw)


def inventory(eid, t, reported, **kw):
    return event(eid, "inventory", t, reported_stock=reported,
                 count_method="cycle_count", **kw)


def delivery(eid, t, qty, **kw):
    return event(eid, "delivery", t, quantity=qty, supplier_id=7,
                 expected_time_epoch=t - 3600, purchase_order_id=f"po-{eid}", **kw)


class FastValidateTests(unittest.TestCase):
    def test_equivalent_to_contract_validator(self):
        cases = [
            sale("a", T0, 2),
            sale("b", T0, -1),
            inventory("c", T0, -5),
            inventory("d", T0, 10),
            delivery("e", T0, 50),
            event("f", "teleport", T0),
            event("g", "return", T0, quantity=1, reason_code="damaged"),
            event("h", "price_promo", T0, old_price_cents=100, new_price_cents=0),
        ]
        missing = sale("i", T0, 2)
        del missing["quantity"]
        cases.append(missing)
        bad_store = sale("j", T0, 2)
        bad_store["store_id"] = None
        cases.append(bad_store)
        bad_time = sale("k", T0, 2, ingest_time=T0 - 10)
        cases.append(bad_time)
        for case in cases:
            self.assertEqual(fast_validate(case) is None,
                             validate_event(case) == [], case)


class PipelineTests(unittest.TestCase):
    def test_dedupe_replay_idempotent(self):
        pipe = ShelfSignalPipeline(tracked_pairs=[(1, 2)])
        chunk = [inventory("i1", T0, 100), sale("s1", T0 + 3600, 10),
                 delivery("d1", T0 + 7200, 50)]
        for record in chunk:
            self.assertEqual(pipe.process_record(copy.deepcopy(record)), "applied")
        stock_before = pipe.gold_tracked_rows()[0]["estimated_stock"]
        self.assertEqual(stock_before, 140)
        # replay the exact same chunk: nothing applies twice
        outcomes = [pipe.process_record(copy.deepcopy(r)) for r in chunk]
        self.assertEqual(outcomes, ["duplicate_removed"] * 3)
        self.assertEqual(pipe.gold_tracked_rows()[0]["estimated_stock"], 140)
        self.assertEqual(pipe.metrics()["double_counted_duplicates"], 0)

    def test_quarantine_reason_codes(self):
        pipe = ShelfSignalPipeline()
        quarantined = []
        bad_qty = sale("b1", T0, -1)
        bad_qty["defect_type"] = "invalid"
        missing = sale("b2", T0, 2)
        del missing["quantity"]
        unknown = event("b3", "teleport", T0)
        for record in (bad_qty, missing, unknown):
            self.assertEqual(
                pipe.process_record(record, quarantine_sink=quarantined.append),
                "quarantined")
        reasons = [q["_quarantine_reason"] for q in quarantined]
        self.assertEqual(reasons, ["below_minimum", "missing_field",
                                   "unknown_event_type"])
        self.assertEqual(pipe.metrics()["quarantine_reasons"],
                         {"below_minimum": 1, "missing_field": 1,
                          "unknown_event_type": 1})

    def test_late_accepted_and_too_late_quarantined(self):
        pipe = ShelfSignalPipeline()
        # advance watermark to day 10
        pipe.process_record(sale("s1", T0 + 10 * 86400, 1))
        # 2 days late: flagged late, accepted (allowed lateness 7d)
        late = sale("s2", T0 + 8 * 86400, 1, ingest_time=T0 + 10 * 86400)
        late["is_late"] = True
        self.assertEqual(pipe.process_record(late), "applied")
        # 9 days behind watermark: too late, quarantined with reason
        ancient = sale("s3", T0 + 1 * 86400, 1, ingest_time=T0 + 10 * 86400)
        self.assertEqual(pipe.process_record(ancient), "too_late")
        metrics = pipe.metrics()
        self.assertEqual(metrics["late_accepted"], 1)
        self.assertEqual(metrics["too_late_quarantined"], 1)
        self.assertEqual(metrics["quarantine_reasons"], {"too_late": 1})

    def test_gold_stock_and_phantom_flag(self):
        pipe = ShelfSignalPipeline(tracked_pairs=[(1, 2)])
        pipe.process_record(inventory("i1", T0, 100))            # anchor 100
        pipe.process_record(sale("s1", T0 + 3600, 30))           # truth 70
        # phantom report: system claims 170, estimate says 70 -> flag, no anchor
        phantom = inventory("i2", T0 + 7200, 170)
        phantom["scenario_label"] = "phantom_inventory"
        pipe.process_record(phantom)
        pipe.process_record(delivery("d1", T0 + 10800, 20))      # truth 90
        row = pipe.gold_tracked_rows()[0]
        self.assertEqual(row["estimated_stock"], 90)
        self.assertEqual(row["phantom_suspected_flags"], 1)
        self.assertEqual(pipe.metrics()["recall"]["phantom_tracked_detected"], 1.0)

    def test_silver_strips_labels(self):
        pipe = ShelfSignalPipeline()
        silver = []
        record = sale("s1", T0, 2)
        record["ground_truth_stock_after"] = 98
        pipe.process_record(record, silver_sink=silver.append)
        self.assertEqual(len(silver), 1)
        for label in ("defect_type", "scenario_label", "ground_truth_stock_after",
                      "is_duplicate", "is_late"):
            self.assertNotIn(label, silver[0])
        self.assertIn("ingest_lag_seconds", silver[0])
        self.assertIn("is_late_arrival", silver[0])


class BaselineVsPipelineTests(unittest.TestCase):
    def test_baseline_double_counts_pipeline_does_not(self):
        records = [inventory("i1", T0, 100), sale("s1", T0 + 3600, 10)]
        duplicate = copy.deepcopy(records[1])
        duplicate["is_duplicate"] = True
        duplicate["original_event_id"] = "s1"
        duplicate["ingest_time_epoch"] += 600
        records.append(duplicate)
        # shelf truth after: 90; later phantom report claims 190
        phantom = inventory("i2", T0 + 7200, 190)
        phantom["scenario_label"] = "phantom_inventory"
        records.append(phantom)

        pipe = ShelfSignalPipeline(tracked_pairs=[(1, 2)])
        base = NightlyBaseline(tracked_pairs=[(1, 2)])
        for record in records:
            pipe.process_record(copy.deepcopy(record))
            base.process_record(copy.deepcopy(record))

        truth = {(1, 2): 90}
        pipe_acc = accuracy(
            {(r["store_id"], r["sku_id"]): r["estimated_stock"]
             for r in pipe.gold_tracked_rows()}, truth)
        base_acc = accuracy(base.estimates(), truth)
        self.assertEqual(pipe_acc["within_2_units_pct"], 100.0)
        self.assertEqual(base_acc["within_2_units_pct"], 0.0)
        self.assertEqual(base.metrics()["duplicates_applied_double_counted"], 1)
        self.assertEqual(pipe.metrics()["double_counted_duplicates"], 0)

    def test_nightly_wait(self):
        # ingest 01:00 -> visible 02:00 same day (1h); 03:00 -> next 02:00 (23h)
        self.assertEqual(nightly_wait_seconds(T0 + 3600), 3600)
        self.assertEqual(nightly_wait_seconds(T0 + 3 * 3600), 23 * 3600)


class EndToEndSmallTests(unittest.TestCase):
    def test_generated_bronze_pipeline_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            bronze = os.path.join(tmp, "bronze")
            summary = generate(
                GeneratorConfig(events=30_000, seed=11, chunk_size=10_000,
                                layout="ingest_day"), bronze)
            truth = {(int(k.split(":")[0]), int(k.split(":")[1])): v
                     for k, v in summary["tracked_final_stock"].items()}
            pipe = ShelfSignalPipeline(sorted(truth))
            base = NightlyBaseline(sorted(truth))
            seen = 0
            for chunk in iter_bronze_chunks(bronze):
                for record in chunk:
                    seen += 1
                    pipe.process_record(record)
                    base.process_record(record)
            self.assertEqual(seen, 30_000)
            metrics = pipe.metrics()
            self.assertEqual(metrics["double_counted_duplicates"], 0)
            self.assertEqual(metrics["recall"]["invalid_quarantined"], 1.0)
            self.assertGreater(metrics["recall"]["duplicate_not_applied"], 0.99)
            pipe_acc = accuracy(
                {(r["store_id"], r["sku_id"]): r["estimated_stock"]
                 for r in pipe.gold_tracked_rows()}, truth)
            base_acc = accuracy(base.estimates(), truth)
            self.assertGreater(pipe_acc["within_2_units_pct"],
                               base_acc["within_2_units_pct"])


if __name__ == "__main__":
    unittest.main()
