# ShelfSignal AI — Phase 1 Report (29 Dec 2026)

Local only. Synthetic Walmart-style data with ground-truth labels; not real
Walmart data. No Azure resources created, nothing published.

## What was built

- Discovery brief, Azure architecture doc (Mermaid data flow), data contracts
- Chunked deterministic generator (`src/shelfsignal/generator.py`): seeded,
  never loads the dataset into RAM, partitioned `event_type=*/chunk-*.jsonl.gz`
  output + `summary.json`; CLI `python -m shelfsignal.generate`
- Contract validator (`contracts.py`) and exact inventory-reconciliation
  scenario (`reconciliation.py`: 120 + 350 receipts − 270 sales + 5 returns
  − 14 shrinkage = **191 true stock** vs 205 reported; phantom gap 14)
- Tracked cohort of 500 store-SKU pairs with exact ground-truth stock
  (initial total 86,997 → final 21,307 in the 1M run)

Environment note: Python 3.12.3; `pyarrow` and `pytest` are **not installed**,
so Phase 1 uses stdlib only (gzip JSONL instead of Parquet, `unittest`
instead of pytest). The writer is isolated (`_ChunkWriter`) so Phase 2 can
switch to Parquet/Delta without changing generation.

## Measured 1M-event benchmark (seed 42)

Machine-readable copy: `results/phase1-benchmark.json`.
SHA-256 of records: `541ee927a6671132f3a210ecf47145f4800cd71b4a52f42061096e1a8d7275fb`

| Measure | Result |
|---|---:|
| Records | 1,000,000 |
| Wall time | 21.916 s |
| Throughput | 45,629 events/sec (single local process) |
| Raw JSONL size | 415,914,207 bytes (415.9 MB) |
| Compressed size | 32,959,118 bytes (33.0 MB), 22 files |
| Compression ratio | 12.62× |

Event mix: sale 700,412 (70.0%) · inventory 149,746 (15.0%) ·
delivery 79,811 (8.0%) · return 40,068 (4.0%) · price_promo 29,963 (3.0%).

Planted defects injected: duplicate 20,051 (2.0%) · late 49,498 (4.9%) ·
invalid 9,861 (1.0%) · phantom inventory 4,390.
Scenario-labelled records emitted (including duplicate copies):
demand_spike 21,033 · supplier_delay 7,870 · phantom_inventory 4,493 ·
normal 966,604.

### Clearly-labelled linear projection (not measured)

At the measured single-process rate, generating 100M events would take
~37 minutes and ~3.3 GB compressed (~41.6 GB raw); 1B would take ~6.1 hours
and ~33 GB compressed. This projects **generation only**; Azure pipeline
processing throughput is a Phase 2 measurement, and parallel generation can
change these numbers.

## Tests

11/11 passing (`PYTHONPATH=src python3 -m unittest discover -s tests`):
record count/mix, same-seed determinism (identical SHA-256 across chunk
sizes), different-seed divergence, defect/scenario labels present and
counted, duplicate `original_event_id` linkage, late-event timing, contract
rejection of invalid records, tracked ground-truth presence, contract unit
cases, exact reconciliation arithmetic.

Quickstart smoke run verified: 10,000 events generated to
`/tmp/shelfsignal-smoke` with all five partitions + `summary.json`.

## Honest limits

- Generator benchmark ≠ pipeline processing; no streaming, dedupe-at-scale,
  forecast, or agent quality has been measured yet.
- Inventory accuracy at scale is not yet measured (tracked cohort exists for
  Phase 2 to measure it).
- Defect/scenario rates and demand patterns are stated assumptions.
- Before/after numbers in the brief remain **targets** until Phase 2+ runs
  replace them; modelled business impact stays separate from measured results.

## Disk state

Benchmark data under `data/benchmark-1m/` (33 MB) was deleted after
measuring; `results/phase1-benchmark.json` and this report remain.
Regenerate anytime with the README quickstart command.
