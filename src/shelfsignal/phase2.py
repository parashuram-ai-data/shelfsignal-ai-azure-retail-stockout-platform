"""Phase 2 runner: generate bronze -> pipeline (Silver/Gold) + nightly baseline.

CLI:
  PYTHONPATH=src python3 -m shelfsignal.phase2 --events 10000000 --seed 42

Local only, synthetic Walmart-style data. Large generated data under the
workdir is deleted after measuring unless --keep-data is passed; the JSON
results and small Gold tables remain.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time

from .baseline import NightlyBaseline
from .generator import GeneratorConfig, _ChunkWriter, generate
from .pipeline import ShelfSignalPipeline, accuracy, dir_size_bytes, iter_bronze_chunks


def run_phase2(events: int = 10_000_000, seed: int = 42,
               workdir: str = "data/phase2",
               results_path: str = "results/phase2-results.json",
               keep_data: bool = False, chunk_size: int = 50_000) -> dict:
    bronze_dir = os.path.join(workdir, "bronze")
    silver_dir = os.path.join(workdir, "silver")
    quarantine_dir = os.path.join(workdir, "quarantine")
    gold_dir = os.path.join(workdir, "gold")
    for d in (bronze_dir, silver_dir, quarantine_dir, gold_dir):
        os.makedirs(d, exist_ok=True)

    total_started = time.perf_counter()

    # 1. Bronze landing (ingest_day partitions, like Event Hubs Capture)
    gen_summary = generate(
        GeneratorConfig(events=events, seed=seed, chunk_size=chunk_size,
                        layout="ingest_day"),
        bronze_dir)
    bronze_bytes = dir_size_bytes(bronze_dir)
    truth = {(int(k.split(":")[0]), int(k.split(":")[1])): v
             for k, v in gen_summary["tracked_final_stock"].items()}
    tracked_pairs = sorted(truth)

    # 2. Streaming-design pipeline: Silver + quarantine + Gold
    pipeline = ShelfSignalPipeline(tracked_pairs)
    silver_writer = _ChunkWriter(silver_dir, chunk_size)
    quarantine_writer = _ChunkWriter(quarantine_dir, chunk_size)

    def silver_sink(record: dict) -> None:
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        silver_writer.write(f"event_type={record['event_type']}", line)

    def quarantine_sink(record: dict) -> None:
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        quarantine_writer.write("quarantine", line)

    started = time.perf_counter()
    for chunk in iter_bronze_chunks(bronze_dir):
        for record in chunk:
            pipeline.process_record(record, silver_sink, quarantine_sink)
    silver_writer.close()
    quarantine_writer.close()
    pipeline_seconds = time.perf_counter() - started
    silver_bytes = dir_size_bytes(silver_dir)
    quarantine_bytes = dir_size_bytes(quarantine_dir)

    gold_rows = pipeline.gold_tracked_rows()
    pipeline_estimates = {(r["store_id"], r["sku_id"]): r["estimated_stock"]
                          for r in gold_rows}
    pipeline_accuracy = accuracy(pipeline_estimates, truth)

    gold_files = {}
    def write_gold(name: str, payload) -> None:
        path = os.path.join(gold_dir, name)
        with open(path, "w") as fh:
            json.dump(payload, fh, indent=2)
        gold_files[name] = os.path.getsize(path)

    write_gold("tracked_stock.json", gold_rows)
    write_gold("store_aggregates.json", [
        {"store_id": s, "sales_quantity": v[0], "sales_cents": v[1],
         "returns_quantity": v[2], "deliveries_quantity": v[3], "events": v[4]}
        for s, v in sorted(pipeline.store_agg.items())])
    write_gold("supplier_aggregates.json", [
        {"supplier_id": s, "deliveries": v[0],
         "avg_delay_days": round(v[1] / v[0], 3) if v[0] else None,
         "late_deliveries_over_1d": v[2]}
        for s, v in sorted(pipeline.supplier_agg.items())])
    top_skus = sorted(pipeline.sku_agg.items(), key=lambda kv: -kv[1][0])[:1000]
    write_gold("top1000_sku_aggregates.json", [
        {"sku_id": s, "sales_quantity": v[0], "events": v[1]} for s, v in top_skus])

    # 3. Nightly-batch baseline on the same bronze ground truth
    baseline = NightlyBaseline(tracked_pairs)
    started = time.perf_counter()
    for chunk in iter_bronze_chunks(bronze_dir):
        for record in chunk:
            baseline.process_record(record)
    baseline_seconds = time.perf_counter() - started
    baseline_accuracy = accuracy(baseline.estimates(), truth)

    total_seconds = time.perf_counter() - total_started
    pipe_metrics = pipeline.metrics()
    base_metrics = baseline.metrics()

    results = {
        "synthetic_data": True,
        "note": ("Synthetic Walmart-style data; not real Walmart data. Local "
                 "stdlib runner; Azure execution unmeasured."),
        "tier": f"{events} events (dev/eval tier)" if events == 10_000_000
                else f"{events} events",
        "seed": seed,
        "generation": {
            "records": gen_summary["records"],
            "elapsed_seconds": gen_summary["elapsed_seconds"],
            "events_per_second": gen_summary["events_per_second"],
            "raw_jsonl_bytes": gen_summary["raw_jsonl_bytes"],
            "bronze_compressed_bytes": bronze_bytes,
            "by_event_type": gen_summary["by_event_type"],
            "defect_counts": gen_summary["defect_counts"],
            "scenario_counts": gen_summary["scenario_counts"],
            "sha256_of_records": gen_summary["sha256_of_records"],
        },
        "pipeline": {
            **pipe_metrics,
            "elapsed_seconds": round(pipeline_seconds, 3),
            "events_per_second": round(events / pipeline_seconds),
            "silver_compressed_bytes": silver_bytes,
            "quarantine_compressed_bytes": quarantine_bytes,
            "inventory_accuracy_tracked_cohort": pipeline_accuracy,
        },
        "baseline_nightly_batch": {
            **base_metrics,
            "elapsed_seconds": round(baseline_seconds, 3),
            "events_per_second": round(events / baseline_seconds),
            "inventory_accuracy_tracked_cohort": baseline_accuracy,
        },
        "before_after_measured": {
            "inventory_accuracy_within_2_units_pct": {
                "before_baseline": baseline_accuracy["within_2_units_pct"],
                "after_pipeline": pipeline_accuracy["within_2_units_pct"],
                "target_after": 98.0,
            },
            "inventory_mean_abs_error_units": {
                "before_baseline": baseline_accuracy["mean_abs_error_units"],
                "after_pipeline": pipeline_accuracy["mean_abs_error_units"],
            },
            "double_counted_duplicates": {
                "before_baseline": base_metrics["duplicates_applied_double_counted"],
                "after_pipeline": pipe_metrics["double_counted_duplicates"],
                "target_after": 0,
            },
            "freshness_visible_after_ingest_p95_minutes_replay_derived": {
                "before_baseline":
                    base_metrics["freshness_replay_derived"]["visible_after_ingest_p95_minutes"],
                "after_pipeline_trigger_design":
                    pipe_metrics["freshness_replay_derived"]["available_after_ingest_minutes"],
                "target_after": 5.0,
            },
            "planted_defect_recall_after": pipe_metrics["recall"],
            "false_quarantines_after": pipe_metrics["false_quarantines"],
        },
        "still_targets_not_measured": [
            "stockout warning lead time (Phase 3 forecasting)",
            "stockout hours reduction (Phase 3 simulation)",
            "forecast WAPE (Phase 3)",
            "alert precision / false alerts (Phase 3/4)",
            "investigation time evidence pack (Phase 4 agent)",
            "unsafe automatic orders (Phase 4 agent; no agent yet)",
            "excess inventory / lost sales (modelled only)",
            "Azure throughput, freshness and cost at scale (no Azure deployment)",
        ],
        "gold_files_bytes": gold_files,
        "total_elapsed_seconds": round(total_seconds, 3),
        "data_deleted_after_measuring": not keep_data,
    }

    os.makedirs(os.path.dirname(results_path) or ".", exist_ok=True)
    with open(results_path, "w") as fh:
        json.dump(results, fh, indent=2)

    if not keep_data:
        for d in (bronze_dir, silver_dir, quarantine_dir):
            shutil.rmtree(d, ignore_errors=True)
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run ShelfSignal Phase 2 locally")
    parser.add_argument("--events", type=int, default=10_000_000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--workdir", default="data/phase2")
    parser.add_argument("--results", default="results/phase2-results.json")
    parser.add_argument("--keep-data", action="store_true")
    args = parser.parse_args(argv)
    results = run_phase2(events=args.events, seed=args.seed, workdir=args.workdir,
                         results_path=args.results, keep_data=args.keep_data)
    print(json.dumps({
        "tier": results["tier"],
        "generation_events_per_second": results["generation"]["events_per_second"],
        "pipeline_events_per_second": results["pipeline"]["events_per_second"],
        "baseline_events_per_second": results["baseline_nightly_batch"]["events_per_second"],
        "before_after_measured": results["before_after_measured"],
        "total_elapsed_seconds": results["total_elapsed_seconds"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
