"""Phase 5 headline run: 100M events, resumable segmented design.

Runs 10 segments x 10M events (seeds 42..51), each segment a complete
generation + Bronze->Silver->Gold pipeline + nightly-baseline run on its
own ground truth (same code path as Phase 2). Each segment's results JSON
is persisted, so an interruption (e.g. VM restart) loses at most one
segment; re-running skips completed segments. Segment results are then
aggregated into results/phase5-100m.json with counts summed, accuracy
pooled over 5,000 tracked pair-segments, and recall recomputed from
summed outcomes. This segmented method is disclosed in the results file
and report; it is not a single continuous 100M stream.

Local only, synthetic Walmart-style data. Large data deleted per segment
after measuring; Gold tables and results remain.

CLI:
  PYTHONPATH=src python3 -m shelfsignal.phase5_run
  PYTHONPATH=src python3 -m shelfsignal.phase5_run --segments 2 --segment-events 20000  # smoke
"""
from __future__ import annotations

import argparse
import json
import os
import time

from .phase2 import run_phase2

PROGRESS_PATH = "results/phase5-progress.json"


def _sum_dicts(dicts):
    out = {}
    for d in dicts:
        for k, v in d.items():
            out[k] = out.get(k, 0) + v
    return out


def _accuracy(accs):
    pairs = sum(a["pairs_scored"] for a in accs)
    within = sum(a["within_2_units"] for a in accs)
    return {
        "pairs_scored": pairs,
        "pairs_missing_estimate": sum(a["pairs_missing_estimate"] for a in accs),
        "within_2_units": within,
        "within_2_units_pct": round(100 * within / pairs, 2) if pairs else None,
        "mean_abs_error_units": round(
            sum(a["mean_abs_error_units"] * a["pairs_scored"] for a in accs) / pairs, 3),
        "max_abs_error_units": max(a["max_abs_error_units"] for a in accs),
    }


def aggregate(segments: list[dict], segment_events: int) -> dict:
    total_events = sum(s["generation"]["records"] for s in segments)
    gen_seconds = sum(s["generation"]["elapsed_seconds"] for s in segments)
    pipe_seconds = sum(s["pipeline"]["elapsed_seconds"] for s in segments)
    base_seconds = sum(s["baseline_nightly_batch"]["elapsed_seconds"] for s in segments)
    pipe = [s["pipeline"] for s in segments]
    base = [s["baseline_nightly_batch"] for s in segments]
    planted = _sum_dicts([p["planted_defects_evaluator"] for p in pipe])
    dup_out = _sum_dicts([p["duplicate_outcomes"] for p in pipe])
    late_out = _sum_dicts([p["late_outcomes"] for p in pipe])
    phantom = _sum_dicts([p["phantom_tracked"] for p in pipe])
    pipe_acc = _accuracy([p["inventory_accuracy_tracked_cohort"] for p in pipe])
    base_acc = _accuracy([b["inventory_accuracy_tracked_cohort"] for b in base])
    recall = {
        "duplicate_not_applied": round(
            (dup_out.get("duplicate_removed", 0) + dup_out.get("quarantined", 0))
            / planted["duplicate"], 4),
        "invalid_quarantined": round(
            sum(p["invalid_outcomes"].get("quarantined", 0) for p in pipe)
            / planted["invalid"], 4),
        "late_flagged_and_accepted": round(
            late_out.get("applied", 0) / planted["late"], 4),
        "phantom_tracked_detected": round(
            phantom.get("detected", 0) / max(phantom.get("detected", 0) + phantom.get("missed", 0), 1), 4),
    }
    return {
        "synthetic_data": True,
        "note": ("Synthetic Walmart-style data; not real Walmart data. Local "
                 "stdlib runner; Azure execution unmeasured. Segmented run: "
                 f"{len(segments)} segments x {segment_events} events, each a "
                 "complete generation+pipeline+baseline run on its own ground "
                 "truth (seeds 42..), aggregated; not one continuous stream."),
        "tier": f"{total_events} events (headline tier, segmented)",
        "phase": 5,
        "completed": total_events == len(segments) * segment_events,
        "segments": len(segments),
        "segment_events": segment_events,
        "seeds": [s["seed"] for s in segments],
        "generation": {
            "records": total_events,
            "elapsed_seconds": round(gen_seconds, 3),
            "events_per_second": round(total_events / gen_seconds),
            "raw_jsonl_bytes": sum(s["generation"]["raw_jsonl_bytes"] for s in segments),
            "bronze_compressed_bytes": sum(
                s["generation"]["bronze_compressed_bytes"] for s in segments),
            "by_event_type": _sum_dicts([s["generation"]["by_event_type"] for s in segments]),
            "defect_counts": _sum_dicts([s["generation"]["defect_counts"] for s in segments]),
            "scenario_counts": _sum_dicts(
                [s["generation"]["scenario_counts"] for s in segments]),
            "sha256_of_records_by_segment": [
                s["generation"]["sha256_of_records"] for s in segments],
        },
        "pipeline": {
            "records_seen": sum(p["records_seen"] for p in pipe),
            "applied": sum(p["applied"] for p in pipe),
            "applied_by_type": _sum_dicts([p["applied_by_type"] for p in pipe]),
            "quarantined": sum(p["quarantined"] for p in pipe),
            "quarantine_reasons": _sum_dicts([p["quarantine_reasons"] for p in pipe]),
            "false_quarantines": sum(p["false_quarantines"] for p in pipe),
            "quarantined_zero_quantity_stockout_capped": sum(
                p["quarantined_zero_quantity_stockout_capped"] for p in pipe),
            "duplicates_removed": sum(p["duplicates_removed"] for p in pipe),
            "double_counted_duplicates": sum(
                p["double_counted_duplicates"] for p in pipe),
            "late_accepted": sum(p["late_accepted"] for p in pipe),
            "too_late_quarantined": sum(p["too_late_quarantined"] for p in pipe),
            "phantom_suspected_flags": sum(p["phantom_suspected_flags"] for p in pipe),
            "planted_defects_evaluator": planted,
            "duplicate_outcomes": dup_out,
            "late_outcomes": late_out,
            "recall": recall,
            "phantom_tracked": phantom,
            "phantom_precision": round(
                phantom.get("detected", 0) / max(phantom.get("detected", 0) + phantom.get("false_flag", 0), 1), 4),
            "freshness_replay_derived": pipe[0]["freshness_replay_derived"],
            "elapsed_seconds": round(pipe_seconds, 3),
            "events_per_second": round(total_events / pipe_seconds),
            "silver_compressed_bytes": sum(p["silver_compressed_bytes"] for p in pipe),
            "quarantine_compressed_bytes": sum(
                p["quarantine_compressed_bytes"] for p in pipe),
            "inventory_accuracy_tracked_cohort": pipe_acc,
        },
        "baseline_nightly_batch": {
            "records_seen": sum(b["records_seen"] for b in base),
            "applied": sum(b["applied"] for b in base),
            "dropped_basic_validation": sum(b["dropped_basic_validation"] for b in base),
            "duplicates_applied_double_counted": sum(
                b["duplicates_applied_double_counted"] for b in base),
            "duplicate_sales_quantity_double_counted": sum(
                b["duplicate_sales_quantity_double_counted"] for b in base),
            "freshness_replay_derived": {
                **base[0]["freshness_replay_derived"],
                "visible_after_ingest_p95_minutes_mean_of_segments": round(
                    sum(b["freshness_replay_derived"]
                        ["visible_after_ingest_p95_minutes"] for b in base)
                    / len(base), 1),
            },
            "elapsed_seconds": round(base_seconds, 3),
            "events_per_second": round(total_events / base_seconds),
            "inventory_accuracy_tracked_cohort": base_acc,
        },
        "before_after_measured": {
            "inventory_accuracy_within_2_units_pct": {
                "before_baseline": base_acc["within_2_units_pct"],
                "after_pipeline": pipe_acc["within_2_units_pct"],
                "target_after": 98.0,
            },
            "inventory_mean_abs_error_units": {
                "before_baseline": base_acc["mean_abs_error_units"],
                "after_pipeline": pipe_acc["mean_abs_error_units"],
            },
            "double_counted_duplicates": {
                "before_baseline": sum(
                    b["duplicates_applied_double_counted"] for b in base),
                "after_pipeline": sum(p["double_counted_duplicates"] for p in pipe),
                "target_after": 0,
            },
            "freshness_visible_after_ingest_p95_minutes_replay_derived": {
                "before_baseline_mean_of_segments": round(
                    sum(b["freshness_replay_derived"]
                        ["visible_after_ingest_p95_minutes"] for b in base)
                    / len(base), 1),
                "after_pipeline_trigger_design": 5.0,
                "target_after": 5.0,
            },
            "planted_defect_recall_after": recall,
            "false_quarantines_after": sum(p["false_quarantines"] for p in pipe),
        },
        "total_elapsed_seconds": round(
            sum(s["total_elapsed_seconds"] for s in segments), 3),
        "data_deleted_after_measuring": True,
    }


def _progress(payload: dict) -> None:
    tmp = PROGRESS_PATH + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp, PROGRESS_PATH)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ShelfSignal Phase 5 headline run")
    parser.add_argument("--segments", type=int, default=10)
    parser.add_argument("--segment-events", type=int, default=10_000_000)
    parser.add_argument("--base-seed", type=int, default=42)
    parser.add_argument("--results", default="results/phase5-100m.json")
    args = parser.parse_args(argv)

    started = time.perf_counter()
    segments = []
    for i in range(args.segments):
        seg_path = f"results/phase5-seg{i}.json"
        if os.path.exists(seg_path):
            with open(seg_path) as fh:
                seg = json.load(fh)
            if seg["generation"]["records"] == args.segment_events:
                print(f"segment {i}: already complete, skipping", flush=True)
                segments.append(seg)
                continue
        _progress({"synthetic_data": True, "stage_estimate": f"segment {i}",
                   "segments_complete": len(segments),
                   "segments_total": args.segments,
                   "elapsed_seconds": round(time.perf_counter() - started, 1)})
        print(f"segment {i}: running {args.segment_events} events "
              f"seed {args.base_seed + i}", flush=True)
        seg = run_phase2(events=args.segment_events, seed=args.base_seed + i,
                         workdir=f"data/phase5/seg{i}",
                         results_path=seg_path, keep_data=False)
        segments.append(seg)
        print(f"segment {i}: done in {seg['total_elapsed_seconds']}s", flush=True)

    results = aggregate(segments, args.segment_events)
    with open(args.results, "w") as fh:
        json.dump(results, fh, indent=2)
    _progress({"synthetic_data": True, "stage_estimate": "complete",
               "segments_complete": len(segments),
               "completed": results["completed"],
               "elapsed_seconds": round(time.perf_counter() - started, 1)})
    print(json.dumps({"completed": results["completed"],
                      "total_events": results["generation"]["records"],
                      "pipeline_events_per_second":
                          results["pipeline"]["events_per_second"],
                      "inventory_accuracy_after":
                          results["before_after_measured"]
                          ["inventory_accuracy_within_2_units_pct"]["after_pipeline"]},
                     indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
