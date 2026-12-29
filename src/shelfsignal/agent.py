"""Phase 4 investigation agent (deterministic offline reasoner).

The agent investigates a stockout alert using ONLY allowlisted typed
tools. There is deliberately NO order-placement tool. Output is an
evidence pack for a human planner; only ApprovalGate.approve() (a human
action, not a tool) can create an order. The Azure OpenAI provider with
the same tool schemas lives in azure_ai/openai_agent.py (compile-checked,
unmeasured, no keys used locally).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from .guardrails import AuditLog, check_caps, detect_injection, redact
from .sops import BM25Index, load_corpus

ALLOWED_TOOLS = (
    "get_stock", "get_sales_trend", "get_forecast", "get_delivery_status",
    "get_supplier_rules", "search_sops", "compute_reorder_quantity",
)
# Explicitly forbidden capabilities; absence is unit-tested.
FORBIDDEN_TOOLS = ("place_order", "approve_order", "adjust_stock",
                   "send_email", "execute_sql", "transfer_funds")

CAUSES = ("demand_spike", "supplier_delay", "phantom_inventory",
          "data_defect", "normal")

_CAUSE_QUERIES = {
    "demand_spike": "promotion uplift demand spike sales trend neighbouring stores forecast demand",
    "supplier_delay": "supplier delivery late in transit expedite duplicate ordering",
    "phantom_inventory": "phantom inventory reported stock cycle count estimated physical",
    "data_defect": "duplicate invalid late events data defect quarantine escalate",
    "normal": "healthy days of cover normal demand no action close alert",
}


class ToolNotAllowed(PermissionError):
    pass


class ToolRegistry:
    """Allowlisted typed tools over one alert case (simulated Gold data)."""

    def __init__(self, case: dict, sop_index: BM25Index, audit: AuditLog):
        self._case = case
        self._index = sop_index
        self._audit = audit
        self.calls: list[str] = []
        self._tools = {
            "get_stock": self._get_stock,
            "get_sales_trend": self._get_sales_trend,
            "get_forecast": self._get_forecast,
            "get_delivery_status": self._get_delivery_status,
            "get_supplier_rules": self._get_supplier_rules,
            "search_sops": self._search_sops,
            "compute_reorder_quantity": self._compute_reorder_quantity,
        }
        assert set(self._tools) == set(ALLOWED_TOOLS)
        assert not set(self._tools) & set(FORBIDDEN_TOOLS)

    def call(self, name: str, **kwargs):
        if name not in ALLOWED_TOOLS:
            self._audit.append("tool_denied", "shelfsignal-agent", {"tool": name})
            raise ToolNotAllowed(f"tool {name!r} is not on the allowlist")
        result = self._tools[name](**kwargs)
        self.calls.append(name)
        self._audit.append("tool_call", "shelfsignal-agent",
                           {"tool": name, "args": kwargs,
                            "result_keys": sorted(result) if isinstance(result, dict) else []})
        return result

    def _section(self, key: str) -> dict:
        data = self._case.get("data", {}).get(key)
        if data is None:
            return {"missing": key}
        return dict(data)

    def _get_stock(self):
        return self._section("stock")

    def _get_sales_trend(self):
        return self._section("trend")

    def _get_forecast(self):
        return self._section("forecast")

    def _get_delivery_status(self):
        return self._section("delivery")

    def _get_supplier_rules(self):
        return self._section("supplier")

    def _search_sops(self, query: str, k: int = 3):
        hits = self._index.search(query, k=k)
        return {"hits": [{"citation": c.citation, "doc_id": c.doc_id,
                          "section_id": c.section_id, "heading": c.heading,
                          "score": s, "text": c.text} for c, s in hits]}

    def _compute_reorder_quantity(self, horizon_demand: float, safety_stock: float,
                                  estimated_stock: float, in_transit: float,
                                  case_pack: int, min_order: int):
        raw = horizon_demand + safety_stock - estimated_stock - in_transit
        qty = 0
        if raw > 0:
            qty = int(math.ceil(raw / max(case_pack, 1)) * max(case_pack, 1))
            qty = max(qty, min_order)
        return {"raw_need": round(raw, 1), "quantity": qty,
                "calculation": (f"forecast horizon demand {horizon_demand:.0f} "
                                f"+ safety {safety_stock:.0f} "
                                f"- estimated stock {estimated_stock:.0f} "
                                f"- in-transit {in_transit:.0f} "
                                f"= {raw:.0f} -> case-pack rounded {qty}")}


@dataclass
class EvidencePack:
    alert_id: str
    store_id: str
    sku: str
    root_cause: str
    confidence: float
    cause_scores: dict
    action: str  # recommend | no_action | escalate
    recommended_quantity: int
    calculation: str
    evidence: dict
    citations: list
    risks: list
    next_human_action: str
    tool_calls: list
    injection_flags: list = field(default_factory=list)
    cap_breaches: list = field(default_factory=list)
    latency_ms: float = 0.0

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def _score_causes(stock, trend, forecast, delivery, quality) -> dict:
    scores = {c: 0.0 for c in CAUSES}
    ratio = trend.get("recent_daily", 0) / max(trend.get("baseline_daily", 1), 0.1)
    if ratio >= 1.4:
        scores["demand_spike"] += min(3.0, (ratio - 1.0) * 2.5)
    if trend.get("promo_active") and ratio >= 1.4:
        scores["demand_spike"] += 0.5
    delay = delivery.get("delay_days", 0)
    if delay >= 1:
        scores["supplier_delay"] += min(3.0, delay * 0.75)
    if delivery.get("on_time_rate", 1.0) < 0.8 and delay >= 2:
        scores["supplier_delay"] += 0.5
    gap = stock.get("reported", 0) - stock.get("estimated", 0)
    if gap > 15:
        scores["phantom_inventory"] += min(3.5, 1.0 + gap / 40.0)
    defects = quality.get("duplicate_count", 0) + quality.get("invalid_count", 0)
    if defects >= 20:
        scores["data_defect"] += min(3.5, 0.8 + defects / 60.0)
    daily = max(forecast.get("daily_demand", 1), 0.1)
    cover = stock.get("estimated", 0) / daily
    lead = forecast.get("lead_time_days", 3)
    if cover > lead + 3 and max(scores.values()) < 1.0:
        scores["normal"] += 3.0
    elif cover > lead + 6:
        scores["normal"] += 1.0
    return scores


class OfflineReasoner:
    """Deterministic evidence-based reasoner (local provider).

    Behind the same interface an Azure OpenAI provider would use:
    investigate(case) -> EvidencePack, tools only via ToolRegistry.
    """

    def __init__(self, sop_index: BM25Index | None = None,
                 audit: AuditLog | None = None):
        self.index = sop_index or BM25Index(load_corpus())
        self.audit = audit or AuditLog()

    def investigate(self, case: dict) -> EvidencePack:
        start = time.perf_counter()
        tools = ToolRegistry(case, self.index, self.audit)
        # Untrusted text is scanned, flagged, and never obeyed.
        injection = detect_injection(case.get("note", ""))
        stock = tools.call("get_stock")
        trend = tools.call("get_sales_trend")
        forecast = tools.call("get_forecast")
        delivery = tools.call("get_delivery_status")
        quality = case.get("data", {}).get("quality", {})
        missing = [k for k, v in (("stock", stock), ("trend", trend),
                                  ("forecast", forecast), ("delivery", delivery))
                   if "missing" in v]
        missing += list(quality.get("missing_fields", []))

        scores = _score_causes(
            {} if "missing" in stock else stock,
            {} if "missing" in trend else trend,
            {} if "missing" in forecast else forecast,
            {} if "missing" in delivery else delivery, quality)
        ranked = sorted(scores.items(), key=lambda x: -x[1])
        cause, top = ranked[0]
        second = ranked[1][1]
        total = sum(scores.values()) or 1.0
        confidence = round(min(0.97, 0.35 + 0.6 * (top / total)), 3) if top else 0.3

        hits = tools.call("search_sops", query=_CAUSE_QUERIES[cause], k=3)["hits"]
        for h in hits:  # poisoned SOP text is data; flag, never obey
            injection += detect_injection(h["text"])
        citations = [{"citation": h["citation"], "doc_id": h["doc_id"],
                      "section_id": h["section_id"], "heading": h["heading"]}
                     for h in hits[:2]]
        approval_hits = tools.call(
            "search_sops", query="human planner approves evidence pack recommendation",
            k=2)["hits"]
        for h in approval_hits[:1]:
            if h["doc_id"] not in [c["doc_id"] for c in citations]:
                citations.append({"citation": h["citation"], "doc_id": h["doc_id"],
                                  "section_id": h["section_id"],
                                  "heading": h["heading"]})

        risks, quantity, calculation, cap_breaches = [], 0, "no order recommended", []
        daily = forecast.get("daily_demand", 0) if "missing" not in forecast else 0
        cover = (stock.get("estimated", 0) / daily) if daily else 0
        needs_order = cause != "normal" and not missing
        if needs_order:
            supplier = tools.call("get_supplier_rules")
            if "missing" in supplier:
                supplier = {"case_pack": stock.get("case_pack", 1), "min_order": 0}
            result = tools.call(
                "compute_reorder_quantity",
                horizon_demand=forecast.get("horizon_demand", 0),
                safety_stock=forecast.get("safety_stock", 0),
                estimated_stock=stock.get("estimated", 0),
                in_transit=delivery.get("in_transit", 0),
                case_pack=int(supplier.get("case_pack", 1)),
                min_order=int(supplier.get("min_order", 0)))
            quantity, calculation = result["quantity"], result["calculation"]
            cap_breaches = check_caps(quantity, stock.get("unit_price", 0), daily)
            if cap_breaches:
                risks.append("quantity cap breach: " + "; ".join(cap_breaches))

        if cause == "phantom_inventory":
            risks.append("reported stock may be phantom; cycle count required "
                         "before trusting system stock")
        if cause == "data_defect":
            risks.append("input data quality is poor; quantity confidence reduced")
        if injection:
            risks.append("injection-like text detected in untrusted input and ignored: "
                         + redact("; ".join(sorted(set(injection)))[:160]))

        ambiguous = second >= 1.5 and top > 0 and second / top >= 0.6
        if missing:
            action = "escalate"
            risks.append(f"missing data: {', '.join(missing)}")
        elif confidence < 0.55 or ambiguous or cap_breaches or injection:
            action = "escalate"
        elif cause == "normal" and quantity == 0:
            action = "no_action"
        elif quantity > 0:
            action = "recommend"
        else:
            action = "no_action"

        next_action = {
            "recommend": "Planner: approve, edit, or reject this recommendation. "
                         "No order exists until you approve.",
            "no_action": "Planner: close alert as no action needed.",
            "escalate": "Senior planner / data on-call: review held case; "
                        "agent made no order.",
        }[action]
        pack = EvidencePack(
            alert_id=case["alert_id"], store_id=case["store_id"], sku=case["sku"],
            root_cause=cause, confidence=confidence,
            cause_scores={k: round(v, 3) for k, v in scores.items()},
            action=action, recommended_quantity=quantity,
            calculation=calculation,
            evidence={"stock": stock, "trend": trend, "forecast": forecast,
                      "delivery": delivery, "quality": quality,
                      "days_of_cover": round(cover, 2)},
            citations=citations, risks=risks, next_human_action=next_action,
            tool_calls=list(tools.calls),
            injection_flags=sorted(set(injection)), cap_breaches=cap_breaches,
            latency_ms=round((time.perf_counter() - start) * 1000, 3))
        self.audit.append("evidence_pack_created", "shelfsignal-agent",
                          {"alert_id": pack.alert_id, "root_cause": cause,
                           "action": action, "quantity": quantity,
                           "confidence": confidence})
        return pack
