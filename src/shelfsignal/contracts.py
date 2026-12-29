"""Data contracts for ShelfSignal AI retail events (synthetic data only).

Every event carries common envelope fields plus type-specific fields.
`event_time_epoch` is when the business event happened (UTC epoch seconds);
`ingest_time_epoch` is when the platform received it. Their difference is
the event's lateness. `event_id` is the idempotency key: replaying the same
event_id must never double-count (Phase 2 enforces this with a Delta MERGE).
"""
from __future__ import annotations

EVENT_TYPES = ("sale", "inventory", "delivery", "return", "price_promo")

# field -> (python type name, required)
COMMON_FIELDS = {
    "event_id": ("str", True),
    "event_type": ("str", True),
    "event_time_epoch": ("int", True),
    "ingest_time_epoch": ("int", True),
    "store_id": ("int", True),
    "sku_id": ("int", True),
    "region": ("str", True),
    "source_system": ("str", True),
    # ground-truth / evaluation labels (synthetic generator only;
    # a real source system would not send these)
    "defect_type": ("str", False),
    "scenario_label": ("str", False),
    "original_event_id": ("str", False),
    "is_duplicate": ("bool", False),
    "is_late": ("bool", False),
    "ground_truth_stock_after": ("int", False),
}

TYPE_FIELDS = {
    "sale": {
        "quantity": ("int", True),
        "unit_price_cents": ("int", True),
        "transaction_id": ("str", True),
        "channel": ("str", True),
    },
    "inventory": {
        "reported_stock": ("int", True),
        "count_method": ("str", True),
    },
    "delivery": {
        "quantity": ("int", True),
        "supplier_id": ("int", True),
        "expected_time_epoch": ("int", True),
        "purchase_order_id": ("str", True),
    },
    "return": {
        "quantity": ("int", True),
        "reason_code": ("str", True),
        "original_transaction_id": ("str", False),
    },
    "price_promo": {
        "old_price_cents": ("int", True),
        "new_price_cents": ("int", True),
        "promotion_id": ("str", False),
    },
}

_TYPE_CHECKS = {
    "str": lambda v: isinstance(v, str) and v != "",
    "int": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "bool": lambda v: isinstance(v, bool),
}

# numeric quality rules: field -> minimum allowed value
_MINIMUMS = {
    "store_id": 1,
    "sku_id": 1,
    "quantity": 1,
    "unit_price_cents": 1,
    "reported_stock": 0,
    "old_price_cents": 1,
    "new_price_cents": 1,
    "supplier_id": 1,
}


def validate_event(event: dict) -> list[str]:
    """Return a list of contract violations; empty list means valid."""
    errors: list[str] = []
    event_type = event.get("event_type")
    if event_type not in EVENT_TYPES:
        errors.append(f"event_type must be one of {EVENT_TYPES}, got {event_type!r}")
        fields = dict(COMMON_FIELDS)
    else:
        fields = {**COMMON_FIELDS, **TYPE_FIELDS[event_type]}

    for name, (type_name, required) in fields.items():
        value = event.get(name)
        if value is None:
            if required:
                errors.append(f"missing required field: {name}")
            continue
        if not _TYPE_CHECKS[type_name](value):
            errors.append(f"field {name} must be {type_name}, got {type(value).__name__}")
            continue
        minimum = _MINIMUMS.get(name)
        if minimum is not None and isinstance(value, int) and value < minimum:
            errors.append(f"field {name}={value} below minimum {minimum}")

    event_time = event.get("event_time_epoch")
    ingest_time = event.get("ingest_time_epoch")
    if isinstance(event_time, int) and isinstance(ingest_time, int):
        if ingest_time < event_time:
            errors.append("ingest_time_epoch before event_time_epoch")
    return errors


def is_valid(event: dict) -> bool:
    return not validate_event(event)
