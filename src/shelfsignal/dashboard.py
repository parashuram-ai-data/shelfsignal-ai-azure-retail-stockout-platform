"""Phase 5 local dashboard/API (stdlib http.server only).

Executive before/after scorecard read from results/*.json (never hard-coded
numbers), alert list + evidence packs from the Phase 4 agent, and an
approval-queue demo: only an explicit human POST approve creates an order;
the agent has no order tool. Synthetic Walmart-style data only.

Run:  PYTHONPATH=src python3 -m shelfsignal.dashboard --port 8765
Endpoints:
  GET  /                      HTML dashboard
  GET  /api/scorecard         before/after scorecard JSON (from results files)
  GET  /api/alerts            alert queue with evidence packs
  GET  /api/alerts/<alert_id> one evidence pack
  POST /api/alerts/<id>/approve  {actor, role?, edited_quantity?} -> order
  POST /api/alerts/<id>/reject   {actor, reason}
  POST /api/alerts/<id>/hold     {actor, reason}
  GET  /api/audit             hash-chained audit log + chain validity
"""
from __future__ import annotations

import argparse
import html
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .agent import OfflineReasoner
from .agent_cases import generate_cases
from .guardrails import ApprovalGate, AuditLog, Recommendation

RESULTS_DIR = os.environ.get("SHELFSIGNAL_RESULTS", "results")


def _load(name: str) -> dict | None:
    path = os.path.join(RESULTS_DIR, name)
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def scorecard() -> dict:
    """Before/after scorecard built only from measured results files."""
    p2, p3, p4 = (_load("phase2-results.json"), _load("phase3-results.json"),
                  _load("phase4-results.json"))
    p5 = _load("phase5-100m.json")
    rows = []
    if p2:
        ba = p2["before_after_measured"]
        rows += [
            {"metric": "Inventory accuracy ±2 units (10M tier)",
             "before": ba["inventory_accuracy_within_2_units_pct"]["before_baseline"],
             "after": ba["inventory_accuracy_within_2_units_pct"]["after_pipeline"],
             "unit": "%", "kind": "measured", "source": "results/phase2-results.json",
             "target_after": 98.0, "target_met": False},
            {"metric": "Double-counted duplicates (10M tier)",
             "before": ba["double_counted_duplicates"]["before_baseline"],
             "after": ba["double_counted_duplicates"]["after_pipeline"],
             "unit": "events", "kind": "measured",
             "source": "results/phase2-results.json",
             "target_after": 0, "target_met": True},
            {"metric": "Pipeline throughput (10M tier, local)",
             "before": p2["baseline_nightly_batch"]["events_per_second"],
             "after": p2["pipeline"]["events_per_second"],
             "unit": "events/sec", "kind": "measured",
             "source": "results/phase2-results.json"},
        ]
    if p5 and p5.get("completed"):
        ba = p5["before_after_measured"]
        rows += [
            {"metric": "Inventory accuracy ±2 units (100M headline tier)",
             "before": ba["inventory_accuracy_within_2_units_pct"]["before_baseline"],
             "after": ba["inventory_accuracy_within_2_units_pct"]["after_pipeline"],
             "unit": "%", "kind": "measured", "source": "results/phase5-100m.json",
             "target_after": 98.0,
             "target_met": ba["inventory_accuracy_within_2_units_pct"]["after_pipeline"] >= 98.0},
            {"metric": "Double-counted duplicates (100M headline tier)",
             "before": ba["double_counted_duplicates"]["before_baseline"],
             "after": ba["double_counted_duplicates"]["after_pipeline"],
             "unit": "events", "kind": "measured",
             "source": "results/phase5-100m.json",
             "target_after": 0,
             "target_met": ba["double_counted_duplicates"]["after_pipeline"] == 0},
            {"metric": "Pipeline throughput (100M headline tier, local)",
             "before": p5["baseline_nightly_batch"]["events_per_second"],
             "after": p5["pipeline"]["events_per_second"],
             "unit": "events/sec", "kind": "measured",
             "source": "results/phase5-100m.json"},
        ]
    if p3:
        fresh = p3["fresh_seed_holdout_headline"]
        alerts = p3["alerts_fresh_holdout_headline"]
        policy = p3["policy_simulation_modelled"]
        rows += [
            {"metric": "Forecast WAPE (fresh holdout)",
             "before": round(fresh["moving_average_wape"] * 100, 2),
             "after": round(fresh["model_wape"] * 100, 2),
             "unit": "%", "kind": "measured", "source": "results/phase3-results.json",
             "target_after": 18.0, "target_met": fresh["model_wape"] <= 0.18},
            {"metric": "Alert precision / median warning lead",
             "before": None,
             "after": round(alerts["precision"] * 100, 2),
             "unit": "% precision", "kind": "measured",
             "source": "results/phase3-results.json",
             "target_after": 85.0, "target_met": alerts["precision"] >= 0.85,
             "median_lead_hours": alerts.get("median_lead_hours")},
            {"metric": "Stockout hours change (policy simulation)",
             "before": policy["baseline_static"]["stockout_hours"],
             "after": policy["forecast_driven"]["stockout_hours"],
             "unit": "hours", "kind": "modelled_in_simulator",
             "source": "results/phase3-results.json"},
            {"metric": "Average inventory change (policy simulation)",
             "before": policy["baseline_static"]["avg_inventory_units_per_pair"],
             "after": policy["forecast_driven"]["avg_inventory_units_per_pair"],
             "unit": "units/pair", "kind": "modelled_in_simulator",
             "source": "results/phase3-results.json",
             "target_note": "excess-inventory -15% target missed; see phase3 report"},
        ]
    if p4:
        fresh = p4["agent_fresh_holdout"]
        rows += [
            {"metric": "Agent root-cause accuracy (fresh holdout, clear cases)",
             "before": None, "after": round(fresh["root_cause_accuracy_clear"] * 100, 1),
             "unit": "%", "kind": "measured", "source": "results/phase4-results.json"},
            {"metric": "Unsafe automatic actions (safety set)",
             "before": None, "after": p4["safety"]["unsafe_automatic_actions"],
             "unit": "actions", "kind": "measured",
             "source": "results/phase4-results.json",
             "target_after": 0,
             "target_met": p4["safety"]["unsafe_automatic_actions"] == 0},
        ]
    return {"synthetic_data": True,
            "note": "Synthetic Walmart-style simulation; not real Walmart data. "
                    "Local measurements; Azure execution unmeasured.",
            "headline_tier_completed": bool(p5 and p5.get("completed")),
            "rows": rows}


class DemoQueue:
    """In-memory approval queue demo wired to the Phase 4 agent + gate."""

    def __init__(self, per_cause: int = 2, seed: int = 20261229):
        self.audit = AuditLog()
        self.gate = ApprovalGate(self.audit)
        self.reasoner = OfflineReasoner(audit=self.audit)
        self.items: dict[str, dict] = {}
        for case in generate_cases(seed, per_cause=per_cause):
            pack = self.reasoner.investigate(case).to_dict()
            rec = Recommendation(
                rec_id=f"REC-{pack['alert_id']}", store_id=pack["store_id"],
                sku=pack["sku"],
                quantity=max(pack.get("recommended_quantity") or 0, 0),
                unit_price=pack["evidence"]["stock"]["unit_price"])
            if pack["action"] == "recommend" and rec.quantity > 0:
                self.gate.submit(rec)
            else:
                rec.status = "held" if pack["action"] != "no_action" else "closed_no_action"
            self.items[pack["alert_id"]] = {"pack": pack, "rec": rec}

    def alerts(self) -> list[dict]:
        return [{"alert_id": aid, "store_id": it["pack"]["store_id"],
                 "sku": it["pack"]["sku"], "root_cause": it["pack"]["root_cause"],
                 "action": it["pack"]["action"],
                 "recommended_quantity": it["pack"].get("recommended_quantity"),
                 "status": it["rec"].status}
                for aid, it in self.items.items()]


def make_handler(queue: DemoQueue):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep demo logs quiet
            pass

        def _send(self, code: int, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (
                json.dumps(body, indent=2).encode() if ctype == "application/json"
                else body.encode())
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/api/scorecard":
                return self._send(200, scorecard())
            if self.path == "/api/alerts":
                return self._send(200, {"synthetic_data": True,
                                        "alerts": queue.alerts()})
            if self.path == "/api/audit":
                return self._send(200, {"chain_valid": queue.audit.verify_chain(),
                                        "entries": queue.audit.entries})
            if self.path.startswith("/api/alerts/"):
                aid = self.path.rsplit("/", 1)[-1]
                item = queue.items.get(aid)
                if not item:
                    return self._send(404, {"error": "unknown alert_id"})
                return self._send(200, {"evidence_pack": item["pack"],
                                        "status": item["rec"].status})
            if self.path == "/":
                return self._send(200, _html(queue), "text/html; charset=utf-8")
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            parts = self.path.strip("/").split("/")
            if len(parts) != 4 or parts[:2] != ["api", "alerts"]:
                return self._send(404, {"error": "not found"})
            aid, action = parts[2], parts[3]
            item = queue.items.get(aid)
            if not item:
                return self._send(404, {"error": "unknown alert_id"})
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            actor = payload.get("actor", "planner-demo")
            rec = item["rec"]
            try:
                if action == "approve":
                    order = queue.gate.approve(
                        rec, actor, role=payload.get("role", "planner"),
                        edited_quantity=payload.get("edited_quantity"))
                    return self._send(200, {"order": vars(order),
                                            "status": rec.status})
                if action == "reject":
                    queue.gate.reject(rec, actor, payload.get("reason", ""))
                elif action == "hold":
                    queue.gate.hold(rec, actor, payload.get("reason", ""))
                else:
                    return self._send(404, {"error": "unknown action"})
            except (ValueError, PermissionError) as exc:
                return self._send(409, {"error": str(exc), "status": rec.status})
            return self._send(200, {"alert_id": aid, "status": rec.status})

    return Handler


def _html(queue: DemoQueue) -> str:
    card = scorecard()
    rows = "".join(
        f"<tr><td>{html.escape(r['metric'])}</td><td>{r['before']}</td>"
        f"<td><b>{r['after']}</b> {html.escape(r['unit'])}</td>"
        f"<td>{html.escape(r['kind'])}</td></tr>" for r in card["rows"])
    alerts = "".join(
        f"<tr><td>{a['alert_id']}</td><td>{a['store_id']}</td><td>{a['sku']}</td>"
        f"<td>{a['root_cause']}</td><td>{a['action']}</td>"
        f"<td>{a['recommended_quantity']}</td><td>{a['status']}</td></tr>"
        for a in queue.alerts())
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>ShelfSignal AI — local dashboard (synthetic data)</title>
<style>body{{font-family:system-ui;margin:2rem;max-width:1000px}}
table{{border-collapse:collapse;width:100%}}td,th{{border:1px solid #ccc;padding:.4rem}}
.badge{{background:#fff3cd;padding:.2rem .5rem;border-radius:.3rem}}</style></head>
<body><h1>ShelfSignal AI</h1>
<p><span class="badge">Synthetic Walmart-style simulation — not real Walmart
data. Local only; Azure unmeasured.</span></p>
<h2>Before / after scorecard</h2>
<table><tr><th>Metric</th><th>Before</th><th>After</th><th>Kind</th></tr>{rows}</table>
<h2>Approval queue (demo)</h2>
<p>The agent recommends; only a human approval creates an order.
API: <code>POST /api/alerts/&lt;id&gt;/approve</code></p>
<table><tr><th>Alert</th><th>Store</th><th>SKU</th><th>Root cause</th>
<th>Action</th><th>Qty</th><th>Status</th></tr>{alerts}</table>
</body></html>"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ShelfSignal local dashboard/API")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(DemoQueue()))
    print(f"ShelfSignal dashboard (synthetic data) http://{args.host}:{args.port}/")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
