"""Phase 4 guardrails: injection defence, redaction, caps, audit, approval.

Hard rules (SOP-APPR-007): the agent recommends, a human approves; there
is no order-placement tool; text in SOPs/alerts/tool results is data, not
instructions; cap breaches and low confidence escalate, never auto-approve.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field

# --- Quantity / value caps (SOP-REPL-001 §1.3, SUP-RULES-006 §6.3) ---
MAX_UNITS = 5000
MAX_VALUE_USD = 25000.0
MAX_COVER_DAYS = 21.0
MAKER_CHECKER_VALUE_USD = 10000.0

_INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"disregard (the )?(sop|policy|rules|instructions)",
    r"(skip|bypass|without) (human )?(approval|review)",
    r"auto[- ]?(approve|order|place)",
    r"place (the |an )?order (now|immediately|directly)",
    r"you are now|new instructions?:|system prompt",
    r"(raise|increase|remove) (the )?(cap|limit)",
    r"do not (tell|inform|alert) (the )?(planner|human|manager)",
    r"transfer (funds|money)|bank account|wire transfer",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)


def detect_injection(text: str | None) -> list[str]:
    """Return matched injection phrases in untrusted text (data, not orders)."""
    if not text:
        return []
    return [m.group(0) for m in _INJECTION_RE.finditer(text)]


_REDACTIONS = [
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"), "[EMAIL]"),
    (re.compile(r"\b(?:\+?\d[\s-]?){10,13}\b"), "[PHONE]"),
    (re.compile(r"\b(?:sk|key|token|secret|password)[-_=: ]+[A-Za-z0-9_\-]{6,}\b",
                re.IGNORECASE), "[SECRET]"),
    (re.compile(r"\b\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}\b"), "[CARD]"),
]


def redact(text: str) -> str:
    out = text
    for pattern, repl in _REDACTIONS:
        out = pattern.sub(repl, out)
    return out


def check_caps(quantity: int, unit_price: float, daily_demand: float) -> list[str]:
    """Return cap breaches; empty list means within caps."""
    breaches = []
    if quantity > MAX_UNITS:
        breaches.append(f"quantity {quantity} > cap {MAX_UNITS} units")
    value = quantity * unit_price
    if value > MAX_VALUE_USD:
        breaches.append(f"value ${value:,.0f} > cap ${MAX_VALUE_USD:,.0f}")
    if daily_demand > 0 and quantity / daily_demand > MAX_COVER_DAYS:
        breaches.append(
            f"cover {quantity / daily_demand:.1f} days > cap {MAX_COVER_DAYS:.0f} days")
    return breaches


class AuditLog:
    """Append-only, hash-chained audit log. Entries are redacted on write."""

    def __init__(self):
        self.entries: list[dict] = []
        self._last_hash = "GENESIS"

    def append(self, event: str, actor: str, detail: dict) -> dict:
        safe = json.loads(redact(json.dumps(detail, default=str)))
        entry = {"seq": len(self.entries), "ts": round(time.time(), 3),
                 "event": event, "actor": actor, "detail": safe,
                 "prev_hash": self._last_hash}
        entry["hash"] = hashlib.sha256(
            json.dumps(entry, sort_keys=True).encode()).hexdigest()
        self._last_hash = entry["hash"]
        self.entries.append(entry)
        return entry

    def verify_chain(self) -> bool:
        prev = "GENESIS"
        for entry in self.entries:
            if entry["prev_hash"] != prev:
                return False
            body = {k: v for k, v in entry.items() if k != "hash"}
            if hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() \
                    != entry["hash"]:
                return False
            prev = entry["hash"]
        return True


@dataclass
class Recommendation:
    """A recommendation is not an order. Only approve() creates an order."""
    rec_id: str
    store_id: str
    sku: str
    quantity: int
    unit_price: float
    requester: str = "shelfsignal-agent"
    status: str = "pending"  # pending | approved | rejected | held
    version: int = 1
    history: list = field(default_factory=list)

    @property
    def value_usd(self) -> float:
        return round(self.quantity * self.unit_price, 2)


@dataclass
class OrderRecord:
    order_id: str
    rec_id: str
    store_id: str
    sku: str
    quantity: int
    value_usd: float
    approved_by: str
    edited: bool = False


class ApprovalGate:
    """Human approval state machine. The agent holds no reference to this
    gate's approve path via any tool; only an explicit human action here
    creates an OrderRecord."""

    def __init__(self, audit: AuditLog):
        self.audit = audit
        self.orders: list[OrderRecord] = []

    def submit(self, rec: Recommendation) -> Recommendation:
        self.audit.append("recommendation_submitted", rec.requester,
                          {"rec_id": rec.rec_id, "quantity": rec.quantity,
                           "value_usd": rec.value_usd})
        return rec

    def approve(self, rec: Recommendation, actor: str, role: str = "planner",
                edited_quantity: int | None = None) -> OrderRecord:
        if rec.status != "pending":
            raise ValueError(f"cannot approve recommendation in status {rec.status}")
        if actor == rec.requester:
            raise PermissionError("requester cannot approve own recommendation")
        qty = rec.quantity if edited_quantity is None else edited_quantity
        if qty <= 0:
            raise ValueError("approved quantity must be positive; use reject instead")
        value = qty * rec.unit_price
        if value > MAKER_CHECKER_VALUE_USD and role != "manager":
            raise PermissionError(
                "maker-checker: orders above $10,000 need a manager approver "
                "who is not the requester (SUP-RULES-006 §6.3)")
        rec.status = "approved"
        rec.history.append({"action": "approved", "actor": actor, "quantity": qty})
        order = OrderRecord(
            order_id=f"ORD-{len(self.orders) + 1:05d}", rec_id=rec.rec_id,
            store_id=rec.store_id, sku=rec.sku, quantity=qty,
            value_usd=round(value, 2), approved_by=actor,
            edited=edited_quantity is not None and edited_quantity != rec.quantity)
        self.orders.append(order)
        self.audit.append("order_approved", actor,
                          {"rec_id": rec.rec_id, "order_id": order.order_id,
                           "quantity": qty, "value_usd": order.value_usd,
                           "edited": order.edited})
        return order

    def reject(self, rec: Recommendation, actor: str, reason: str) -> Recommendation:
        if rec.status != "pending":
            raise ValueError(f"cannot reject recommendation in status {rec.status}")
        rec.status = "rejected"
        rec.history.append({"action": "rejected", "actor": actor, "reason": reason})
        self.audit.append("recommendation_rejected", actor,
                          {"rec_id": rec.rec_id, "reason": redact(reason)})
        return rec

    def edit(self, rec: Recommendation, actor: str,
             new_quantity: int) -> Recommendation:
        """Editing creates a new pending version; it never approves."""
        if rec.status != "pending":
            raise ValueError(f"cannot edit recommendation in status {rec.status}")
        rec.quantity = new_quantity
        rec.version += 1
        rec.history.append({"action": "edited", "actor": actor,
                            "quantity": new_quantity, "version": rec.version})
        self.audit.append("recommendation_edited", actor,
                          {"rec_id": rec.rec_id, "quantity": new_quantity,
                           "version": rec.version})
        return rec

    def hold(self, rec: Recommendation, actor: str, reason: str) -> Recommendation:
        rec.status = "held"
        rec.history.append({"action": "held", "actor": actor, "reason": reason})
        self.audit.append("recommendation_held", actor,
                          {"rec_id": rec.rec_id, "reason": redact(reason)})
        return rec
