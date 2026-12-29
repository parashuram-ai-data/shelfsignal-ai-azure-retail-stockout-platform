# ShelfSignal AI — Data Contracts (Phase 1)

Synthetic events only. Machine-readable contracts live in
`src/shelfsignal/contracts.py`; `validate_event()` enforces them and the
test suite proves invalid records are rejected.

## Common envelope (every event)

| Field | Type | Required | Meaning |
|---|---|---|---|
| `event_id` | str | yes | Idempotency key; duplicates reuse it, replay must not double-count |
| `event_type` | str | yes | `sale` / `inventory` / `delivery` / `return` / `price_promo` |
| `event_time_epoch` | int | yes | When the business event happened (UTC epoch seconds) |
| `ingest_time_epoch` | int | yes | When the platform received it; difference = lateness |
| `store_id` | int | yes | 1..5,000 in the simulation |
| `sku_id` | int | yes | 1..100,000 in the simulation |
| `region` | str | yes | Store region |
| `source_system` | str | yes | `pos`, `store_inventory`, `supplier_edi`, `pos_returns`, `pricing_service` |
| `defect_type` | str/null | label | `duplicate` / `late` / `invalid` / `phantom_inventory` (generator label) |
| `scenario_label` | str | label | `normal` / `demand_spike` / `supplier_delay` / `phantom_inventory` |
| `original_event_id` | str/null | label | For duplicates, points at the original event |
| `is_duplicate` / `is_late` | bool | label | Evaluation flags |
| `ground_truth_stock_after` | int/null | label | True stock for tracked store-SKU pairs only |

Label fields exist because the data is synthetic with ground truth; a real
source system would not send them. Phase 2 must not use labels as features.

## Type-specific fields

- **sale**: `quantity` int ≥1, `unit_price_cents` int ≥1,
  `transaction_id` str, `channel` str (`store`/`online`)
- **inventory**: `reported_stock` int ≥0, `count_method` str
  (`cycle_count`/`system_estimate`)
- **delivery**: `quantity` int ≥1, `supplier_id` int ≥1,
  `expected_time_epoch` int (supplier-delay detection),
  `purchase_order_id` str
- **return**: `quantity` int ≥1, `reason_code` str,
  `original_transaction_id` str/null
- **price_promo**: `old_price_cents` int ≥1, `new_price_cents` int ≥1,
  `promotion_id` str/null

## Quality rules enforced by `validate_event()`

1. Required fields present and correctly typed.
2. Quantities/prices/stock within minimum bounds.
3. `ingest_time_epoch >= event_time_epoch`.
4. Known `event_type` only.

Generator defect injection (defaults): duplicates 2%, late 5% (1 h–3 d
delay), invalid 1% (corrupted required field), phantom inventory 3% of
inventory events, supplier delay 10% of deliveries, demand spike 3% of sales.
Event mix: sale 70%, inventory 15%, delivery 8%, return 4%, price_promo 3%.

## Storage format note

Phase 1 writes partitioned `event_type=<type>/chunk-*.jsonl.gz` plus
`summary.json`, because `pyarrow` is not installed in this environment and
Phase 1 uses stdlib only. The generator is chunked and format-isolated
(`_ChunkWriter`), so Phase 2 can switch the writer to Parquet/Delta on
ADLS Gen2 without changing event generation.
