"""Phase 5 tests: dashboard/API smoke, claim audit, Bicep kit hygiene."""
import json
import os
import re
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

from shelfsignal.dashboard import DemoQueue, make_handler, scorecard

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(*parts):
    with open(os.path.join(ROOT, *parts)) as fh:
        return fh.read()


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.queue = DemoQueue()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.queue))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def _get(self, path):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
            return r.status, r.read().decode()

    def _post(self, path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_home_and_scorecard_serve(self):
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("Synthetic Walmart-style", body)
        status, body = self._get("/api/scorecard")
        card = json.loads(body)
        self.assertTrue(card["synthetic_data"])
        self.assertGreaterEqual(len(card["rows"]), 9)

    def test_alerts_and_evidence_pack(self):
        _, body = self._get("/api/alerts")
        alerts = json.loads(body)["alerts"]
        self.assertTrue(alerts)
        _, body = self._get(f"/api/alerts/{alerts[0]['alert_id']}")
        self.assertIn("evidence_pack", json.loads(body))

    def test_only_human_approval_creates_order(self):
        pending = [a for a in self.queue.alerts() if a["status"] == "pending"]
        self.assertTrue(pending)
        self.assertEqual(len(self.queue.gate.orders), 0)
        status, body = self._post(
            f"/api/alerts/{pending[0]['alert_id']}/approve",
            {"actor": "planner-test"})
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "approved")
        self.assertEqual(len(self.queue.gate.orders), 1)
        # Approving again must conflict, not create a second order.
        status, _ = self._post(
            f"/api/alerts/{pending[0]['alert_id']}/approve",
            {"actor": "planner-test"})
        self.assertEqual(status, 409)
        self.assertEqual(len(self.queue.gate.orders), 1)

    def test_audit_chain_valid(self):
        _, body = self._get("/api/audit")
        self.assertTrue(json.loads(body)["chain_valid"])


class ClaimAuditTests(unittest.TestCase):
    """Scorecard numbers must trace to results JSON, not hard-coded claims."""

    def test_scorecard_matches_results_files(self):
        card = scorecard()
        by_metric = {r["metric"]: r for r in card["rows"]}
        p2 = json.loads(_read("results", "phase2-results.json"))
        row = by_metric["Inventory accuracy ±2 units (10M tier)"]
        self.assertEqual(row["after"], p2["before_after_measured"]
                         ["inventory_accuracy_within_2_units_pct"]["after_pipeline"])
        p3 = json.loads(_read("results", "phase3-results.json"))
        row = by_metric["Forecast WAPE (fresh holdout)"]
        self.assertEqual(row["after"],
                         round(p3["fresh_seed_holdout_headline"]["model_wape"] * 100, 2))
        p4 = json.loads(_read("results", "phase4-results.json"))
        row = by_metric["Unsafe automatic actions (safety set)"]
        self.assertEqual(row["after"], p4["safety"]["unsafe_automatic_actions"])
        for r in card["rows"]:
            self.assertTrue(os.path.exists(os.path.join(ROOT, r["source"])), r)

    def test_headline_row_only_when_100m_completed(self):
        card = scorecard()
        path = os.path.join(ROOT, "results", "phase5-100m.json")
        completed = os.path.exists(path) and json.loads(_read(
            "results", "phase5-100m.json")).get("completed")
        self.assertEqual(card["headline_tier_completed"], bool(completed))
        has_row = any("100M headline" in r["metric"] for r in card["rows"])
        self.assertEqual(has_row, bool(completed))


class BicepKitTests(unittest.TestCase):
    def test_bicep_resources_present_and_balanced(self):
        bicep = _read("infra", "main.bicep")
        for resource in ("Microsoft.EventHub/namespaces",
                         "Microsoft.Storage/storageAccounts",
                         "Microsoft.Databricks/workspaces",
                         "Microsoft.DataFactory/factories",
                         "Microsoft.MachineLearningServices/workspaces",
                         "Microsoft.Search/searchServices",
                         "Microsoft.CognitiveServices/accounts",
                         "Microsoft.App/containerApps",
                         "Microsoft.KeyVault/vaults",
                         "Microsoft.Purview/accounts",
                         "Microsoft.Insights/components"):
            self.assertIn(resource, bicep)
        self.assertEqual(bicep.count("{"), bicep.count("}"))
        self.assertIn("isHnsEnabled: true", bicep)
        self.assertIn("disableLocalAuth: true", bicep)

    def test_no_secrets_in_infra(self):
        for name in ("main.bicep", "main.parameters.json", "README.md"):
            text = _read("infra", name)
            self.assertIsNone(re.search(
                r"(password|api[_-]?key|secret)\s*[:=]\s*['\"][^'\"]+['\"]",
                text, re.IGNORECASE), name)
        params = json.loads(_read("infra", "main.parameters.json"))
        self.assertNotIn("password", json.dumps(params).lower())


if __name__ == "__main__":
    unittest.main()
