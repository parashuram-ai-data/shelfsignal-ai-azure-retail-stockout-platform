import gzip
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from shelfsignal.contracts import validate_event
from shelfsignal.generator import GeneratorConfig, generate
from shelfsignal.reconciliation import build_scenario, reconcile


def read_records(out_dir):
    records = []
    for root, _dirs, files in os.walk(out_dir):
        for name in sorted(files):
            if name.endswith(".jsonl.gz"):
                with gzip.open(os.path.join(root, name), "rt") as fh:
                    records.extend(json.loads(line) for line in fh)
    return records


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "run")
        cls.summary = generate(
            GeneratorConfig(events=20_000, seed=7, chunk_size=5_000), cls.out)
        cls.records = read_records(cls.out)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_record_count_and_mix(self):
        self.assertEqual(len(self.records), 20_000)
        self.assertEqual(sum(self.summary["by_event_type"].values()), 20_000)
        # sales dominate the mix (70% target, generous band)
        share = self.summary["by_event_type"]["sale"] / 20_000
        self.assertTrue(0.62 < share < 0.78, share)

    def test_determinism_same_seed_same_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            again = generate(
                GeneratorConfig(events=20_000, seed=7, chunk_size=3_333),
                os.path.join(tmp, "again"))
        self.assertEqual(again["sha256_of_records"],
                         self.summary["sha256_of_records"])
        self.assertEqual(again["defect_counts"], self.summary["defect_counts"])

    def test_different_seed_differs(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = generate(GeneratorConfig(events=2_000, seed=8),
                             os.path.join(tmp, "other"))
            base = generate(GeneratorConfig(events=2_000, seed=7),
                            os.path.join(tmp, "base"))
        self.assertNotEqual(other["sha256_of_records"], base["sha256_of_records"])

    def test_defect_labels_present_and_counted(self):
        for defect in ("duplicate", "late", "invalid", "phantom_inventory"):
            self.assertGreater(self.summary["defect_counts"].get(defect, 0), 0, defect)
        for scenario in ("demand_spike", "supplier_delay", "phantom_inventory"):
            self.assertGreater(self.summary["scenario_counts"].get(scenario, 0), 0, scenario)

    def test_duplicate_linkage(self):
        by_id = {}
        duplicates = [r for r in self.records if r["is_duplicate"]]
        self.assertGreater(len(duplicates), 0)
        for r in self.records:
            if not r["is_duplicate"]:
                by_id[r["event_id"]] = r
        for dup in duplicates:
            self.assertEqual(dup["original_event_id"], dup["event_id"])
            self.assertIn(dup["original_event_id"], by_id)

    def test_late_events_arrive_after_event_time(self):
        late = [r for r in self.records if r["is_late"]]
        self.assertGreater(len(late), 0)
        for r in late:
            self.assertGreaterEqual(r["ingest_time_epoch"] - r["event_time_epoch"], 3600)
        for r in self.records:
            self.assertGreaterEqual(r["ingest_time_epoch"], r["event_time_epoch"])

    def test_invalid_records_rejected_by_contract(self):
        invalid = [r for r in self.records if r["defect_type"] == "invalid"]
        self.assertGreater(len(invalid), 0)
        for r in invalid:
            self.assertTrue(validate_event(r), r)
        clean = [r for r in self.records
                 if r["defect_type"] in (None, "late", "duplicate", "phantom_inventory")]
        for r in clean[:500]:
            self.assertEqual(validate_event(r), [], r)

    def test_tracked_ground_truth_present(self):
        tracked = [r for r in self.records
                   if r["ground_truth_stock_after"] is not None]
        self.assertGreater(len(tracked), 0)
        for r in tracked:
            self.assertGreaterEqual(r["ground_truth_stock_after"], 0)


class ContractTests(unittest.TestCase):
    def _sale(self):
        return {
            "event_id": "evt-x-1", "event_type": "sale",
            "event_time_epoch": 1735689600, "ingest_time_epoch": 1735689900,
            "store_id": 1, "sku_id": 2, "region": "north",
            "source_system": "pos", "quantity": 2, "unit_price_cents": 499,
            "transaction_id": "txn-1-1", "channel": "store",
        }

    def test_valid_sale_passes(self):
        self.assertEqual(validate_event(self._sale()), [])

    def test_missing_and_bad_fields_rejected(self):
        bad = self._sale()
        del bad["quantity"]
        self.assertTrue(any("quantity" in e for e in validate_event(bad)))
        bad = self._sale()
        bad["quantity"] = -1
        self.assertTrue(validate_event(bad))
        bad = self._sale()
        bad["ingest_time_epoch"] = bad["event_time_epoch"] - 10
        self.assertTrue(validate_event(bad))
        bad = self._sale()
        bad["event_type"] = "teleport"
        self.assertTrue(validate_event(bad))


class ReconciliationTests(unittest.TestCase):
    def test_scenario_reconciles_exactly(self):
        s = build_scenario()
        self.assertEqual(
            reconcile(s["initial_stock"], s["receipts"], s["sales"],
                      s["returns"], s["shrinkage"]),
            s["true_stock"])
        self.assertEqual(s["true_stock"], 191)
        self.assertEqual(s["system_reported_stock"], 205)
        self.assertEqual(s["phantom_gap"], 14)
        self.assertEqual(s["phantom_gap"], s["shrinkage"])


if __name__ == "__main__":
    unittest.main()
