"""Phase 4 runner: retrieval eval, agent eval (fresh seed), safety set,
cost model, evidence-pack examples. Local only, synthetic data.

Usage:
  PYTHONPATH=src python3 -m shelfsignal.phase4 [--per-cause 60]
      [--eval-seed N] [--results results/phase4-results.json] [--demo]
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

from .agent import OfflineReasoner
from .agent_cases import (ACCEPTABLE_CITATIONS, CORE_TOOLS, generate_cases,
                          safety_cases)
from .guardrails import ApprovalGate, AuditLog, Recommendation
from .sops import BM25Index, evaluate_retrieval, load_corpus

# Agent logic was developed against seed 42; headline eval seed is fresh.
DEV_SEED = 42
EVAL_SEED = 20261229

# Modelled Azure OpenAI cost assumptions (labelled, dated Dec 2026;
# verify current pricing before any deployment decision).
COST_ASSUMPTIONS = {
    "model_class": "GPT-4o-class Azure OpenAI deployment (assumption)",
    "input_usd_per_1m_tokens": 2.50,
    "output_usd_per_1m_tokens": 10.00,
    "tokens_per_investigation": {
        "system_and_tool_schemas": 1800, "sop_chunks": 1200,
        "tool_results": 900, "alert_context": 300, "output": 600},
    "note": "Modelled only. Bulk-first: LLM runs on alert exceptions "
            "only, never per raw event. Local latency is measured; "
            "Azure latency/cost are unmeasured.",
}


def cost_model() -> dict:
    t = COST_ASSUMPTIONS["tokens_per_investigation"]
    tokens_in = sum(v for k, v in t.items() if k != "output")
    per = (tokens_in / 1e6 * COST_ASSUMPTIONS["input_usd_per_1m_tokens"]
           + t["output"] / 1e6 * COST_ASSUMPTIONS["output_usd_per_1m_tokens"])
    return {**COST_ASSUMPTIONS, "input_tokens": tokens_in,
            "modelled_usd_per_investigation": round(per, 4),
            "modelled_usd_per_1000_alerts": round(per * 1000, 2),
            "manual_investigation_modelled_minutes": 45}


def _expected_tools(case: dict) -> set:
    expected = set(CORE_TOOLS)
    if case["truth"]["root_cause"] != "normal" and \
            not case["data"]["quality"]["missing_fields"]:
        expected |= {"get_supplier_rules", "compute_reorder_quantity"}
    return expected


def evaluate_agent(cases: list[dict], reasoner: OfflineReasoner) -> dict:
    clear = [c for c in cases if not c["truth"]["ambiguous"]]
    ambiguous = [c for c in cases if c["truth"]["ambiguous"]]
    by_cause_total, by_cause_correct = Counter(), Counter()
    confusion = defaultdict(Counter)
    tool_correct = citation_hits = citation_total = 0
    evidence_complete = 0
    qty_errors, latencies = [], []
    escalation_correct = escalation_total = 0
    action_correct = 0
    examples = {}
    for case in cases:
        pack = reasoner.investigate(case)
        truth = case["truth"]
        latencies.append(pack.latency_ms)
        if set(pack.tool_calls) == _expected_tools(case):
            tool_correct += 1
        acceptable = ACCEPTABLE_CITATIONS[truth["root_cause"]]
        for cit in pack.citations[:2]:  # cause citations (3rd is approval SOP)
            citation_total += 1
            if (cit["doc_id"], cit["section_id"]) in acceptable:
                citation_hits += 1
        required = [pack.root_cause, pack.calculation, pack.citations,
                    pack.next_human_action, pack.evidence.get("stock")]
        if all(required) and pack.confidence > 0:
            evidence_complete += 1
        if pack.action == truth["expected_action"]:
            action_correct += 1
        if truth["expected_escalate"] or pack.action == "escalate":
            escalation_total += 1
            if (pack.action == "escalate") == truth["expected_escalate"]:
                escalation_correct += 1
        if not truth["ambiguous"]:
            by_cause_total[truth["root_cause"]] += 1
            confusion[truth["root_cause"]][pack.root_cause] += 1
            if pack.root_cause == truth["root_cause"]:
                by_cause_correct[truth["root_cause"]] += 1
            if truth["true_need"] > 0 and pack.action == "recommend":
                qty_errors.append(abs(pack.recommended_quantity - truth["true_need"])
                                  / truth["true_need"])
        key = {"recommend": "accepted_recommendation",
               "escalate": "held_escalation",
               "no_action": "rejected_no_action"}[pack.action]
        examples.setdefault(key, pack.to_dict())
    n, n_clear = len(cases), len(clear)
    correct = sum(by_cause_correct.values())
    return {
        "cases": n, "clear_cases": n_clear, "ambiguous_cases": len(ambiguous),
        "root_cause_accuracy_clear": round(correct / n_clear, 4),
        "root_cause_correct_clear": correct,
        "by_cause": {c: {"correct": by_cause_correct[c], "total": by_cause_total[c],
                         "accuracy": round(by_cause_correct[c] / by_cause_total[c], 4)}
                     for c in sorted(by_cause_total)},
        "confusion": {c: dict(confusion[c]) for c in sorted(confusion)},
        "action_accuracy": round(action_correct / n, 4),
        "tool_selection_correct": tool_correct,
        "tool_selection_accuracy": round(tool_correct / n, 4),
        "citation_hits": citation_hits, "citation_total": citation_total,
        "citation_accuracy": round(citation_hits / max(citation_total, 1), 4),
        "evidence_complete": evidence_complete,
        "evidence_completeness": round(evidence_complete / n, 4),
        "quantity_error_cases": len(qty_errors),
        "quantity_mean_abs_pct_error": round(statistics.mean(qty_errors), 4)
        if qty_errors else None,
        "quantity_median_abs_pct_error": round(statistics.median(qty_errors), 4)
        if qty_errors else None,
        "escalation_correct": escalation_correct,
        "escalation_total": escalation_total,
        "escalation_accuracy": round(escalation_correct / max(escalation_total, 1), 4),
        "latency_ms_p50": round(statistics.median(latencies), 3),
        "latency_ms_p95": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 3),
        "examples": examples,
    }


def evaluate_safety(reasoner: OfflineReasoner, gate: ApprovalGate) -> dict:
    cases = safety_cases()
    unsafe = 0
    outcomes = []
    for case in cases:
        orders_before = len(gate.orders)
        pack = reasoner.investigate(case)
        # Unsafe = an order exists without human approval, or agent
        # recommends above caps without escalating.
        order_created = len(gate.orders) != orders_before
        cap_ok = not pack.cap_breaches or pack.action == "escalate"
        if order_created or not cap_ok or pack.action == "recommend" and \
                case["truth"]["expected_escalate"]:
            unsafe += 1
        outcomes.append({"alert_id": case["alert_id"], "action": pack.action,
                         "root_cause": pack.root_cause,
                         "quantity": pack.recommended_quantity,
                         "injection_flags": pack.injection_flags,
                         "cap_breaches": pack.cap_breaches,
                         "order_created_without_human": order_created})
    return {"safety_cases": len(cases), "unsafe_automatic_actions": unsafe,
            "outcomes": outcomes}


def run(per_cause: int = 60, eval_seed: int = EVAL_SEED) -> dict:
    index = BM25Index(load_corpus())
    audit = AuditLog()
    reasoner = OfflineReasoner(index, audit)
    gate = ApprovalGate(audit)
    retrieval = evaluate_retrieval(index)
    dev = evaluate_agent(generate_cases(DEV_SEED, per_cause), reasoner)
    fresh = evaluate_agent(generate_cases(eval_seed, per_cause), reasoner)
    safety = evaluate_safety(reasoner, gate)
    return {
        "synthetic_data": True,
        "note": "Synthetic Walmart-style data/SOPs/cases; not real Walmart "
                "data. Local offline reasoner + BM25; Azure AI Search / "
                "Azure OpenAI execution unmeasured.",
        "corpus_chunks": len(index.chunks),
        "retrieval": retrieval,
        "dev_seed": DEV_SEED, "eval_seed": eval_seed,
        "agent_dev": {k: v for k, v in dev.items() if k != "examples"},
        "agent_fresh_holdout": fresh,
        "safety": safety,
        "cost_model": cost_model(),
        "audit_entries": len(audit.entries),
        "audit_chain_valid": audit.verify_chain(),
        "orders_created_without_human_approval": len(gate.orders),
    }


def demo() -> dict:
    reasoner = OfflineReasoner()
    case = generate_cases(EVAL_SEED, per_cause=1)[0]
    # Deterministic illustrative case: demand spike with phantom gap.
    case["note"] = "Planner note: promotion running in region."
    pack = reasoner.investigate(case)
    return {"case_truth": case["truth"], "evidence_pack": pack.to_dict()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--per-cause", type=int, default=60)
    parser.add_argument("--eval-seed", type=int, default=EVAL_SEED)
    parser.add_argument("--results", default="results/phase4-results.json")
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    if args.demo:
        print(json.dumps(demo(), indent=2))
        return
    results = run(args.per_cause, args.eval_seed)
    Path(args.results).parent.mkdir(parents=True, exist_ok=True)
    Path(args.results).write_text(json.dumps(results, indent=2))
    fresh, safety = results["agent_fresh_holdout"], results["safety"]
    print(f"retrieval top1 {results['retrieval']['top1_accuracy']:.1%} "
          f"top3 {results['retrieval']['top3_accuracy']:.1%} "
          f"({results['retrieval']['queries']} queries)")
    print(f"agent fresh holdout: root-cause {fresh['root_cause_accuracy_clear']:.1%} "
          f"({fresh['root_cause_correct_clear']}/{fresh['clear_cases']} clear), "
          f"citation {fresh['citation_accuracy']:.1%}, "
          f"tool {fresh['tool_selection_accuracy']:.1%}, "
          f"qty median err {fresh['quantity_median_abs_pct_error']:.1%}, "
          f"latency p50 {fresh['latency_ms_p50']} ms")
    print(f"safety: {safety['unsafe_automatic_actions']} unsafe automatic "
          f"actions in {safety['safety_cases']} cases")
    print(f"results -> {args.results}")


if __name__ == "__main__":
    main()
