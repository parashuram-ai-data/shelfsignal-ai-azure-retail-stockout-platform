# ShelfSignal AI — Interview Q&A

Answers tied to real files and measured numbers. Synthetic Walmart-style
data throughout; Azure execution unmeasured unless stated.

1. **What problem does it solve?** Empty shelves and wrong stock decisions
   because sales/inventory/delivery/return data arrive late, duplicated,
   and disconnected. It answers: true stock now, what runs out soon, and
   why + what to do — with human approval. (MANUAL.md §1)
2. **Is this real Walmart data?** No. Generated locally with ground-truth
   labels, labelled synthetic everywhere. That is what makes honest
   before/after measurement possible. (`generator.py`, phase reports)
3. **Why Event Hubs + Databricks instead of Kafka/Airflow?** Azure-only
   brief. Event Hubs is the managed streaming inbox; Databricks gives
   PySpark, Delta MERGE, and ML integration in one platform. ADF is
   batch-only for master data. (docs/azure-architecture.md)
4. **Why not Azure Stream Analytics?** SQL-only, less control over
   complex joins, state, and ML features. Databricks Structured Streaming
   fits senior-level depth and the lakehouse.
5. **How do you handle duplicates?** Dedupe by `event_id` within a
   watermark window locally; Delta MERGE idempotency on Azure. Replay
   test proves no double-count: 196,349 baseline double-counts → 0.
6. **Late events?** Event time vs ingest time kept separate; watermark +
   7-day allowed lateness; too-late goes to quarantine with reason codes.
   481,744 late events accepted correctly at 10M.
7. **Exactly-once?** I claim exactly-once *effect*, not delivery:
   at-least-once ingestion + idempotent merge + dedupe.
8. **What is phantom inventory and how did you detect it?** Reported
   stock higher than delta-accounted stock. Detected 850/872 tracked
   cases, but precision only 54.1% — mostly late deliveries pending at
   check time. I report that rather than tune it away. (phase2 report)
9. **Why is inventory accuracy 97.2%, not your 98% target?** Target
   missed, reported plainly. Residual error concentrates in phantom and
   late-delivery cases; max error 185 units on one pair.
10. **How is the baseline fair?** Nightly batch with basic validation and
    static reorder points on identical ground truth — a plausible legacy
    system, assumptions documented in `baseline.py`, no strawman.
11. **Censored demand — what is it and why does it matter?** Sales during
    a stockout understate true demand; training on raw sales teaches the
    model to under-order. Correction cut daily demand error 6.43% → 2.80%.
12. **Forecast model and evaluation?** Ridge regression locally (Azure ML
    design code separately), time split + hyperparameters on tune only,
    headline on a fresh-seed holdout generated after freezing: WAPE
    12.82% vs 17.20% moving average, bias −0.63% vs −8.49%.
13. **Why WAPE?** Scale-free and volume-weighted; MAPE explodes on
    low-volume SKUs. Bias reported alongside to catch systematic under-order.
14. **Alert quality?** Precision 91.06%, false alerts 8.94%, median lead
    96 h, recall vs realised stockouts 64.05%. Precision is vs
    supply-shortfall ground truth; definitions kept separate in phase3 report.
15. **Stockout hours −36.65% — measured or modelled?** Modelled inside
    the policy simulator on identical demand. And average inventory rose
    +24.47%, missing the excess-inventory target. Both numbers travel together.
16. **What does the agent actually do?** Investigates an alert with
    allowlisted tools (stock, trend, forecast, delivery, SOP search,
    reorder maths) and emits an evidence pack: root cause, calculation,
    citations, confidence, next human action. (`agent.py`)
17. **Can the agent place orders?** No order tool exists — absence is
    unit-tested. Only a human `approve()` creates an order; requester
    cannot self-approve; maker-checker above $10,000. (`guardrails.py`)
18. **Prompt injection?** SOP/tool text is data, not instructions;
    structural defence is allowlist + no order tool + human gate, with
    detection as a second layer. 5 injection cases, 0 unsafe actions.
19. **Agent eval protocol?** Logic frozen on dev seed, headline on
    fresh-seed holdout: 330 cases, root-cause 289/300 = 96.3% clear,
    citations 91.2%, evidence completeness 100%, tool selection 330/330.
20. **Weakest agent number?** Escalation accuracy 66.7% — it holds too
    many clear cases for humans. Safe direction, costs planner time.
21. **RAG design?** 8 synthetic SOPs, 29 section chunks, exact
    doc/section/version citations; local BM25 top-1 96.9%, top-3 100%.
    Azure AI Search hybrid design code is compile-checked only.
22. **LLM cost at scale?** Bulk-first: deterministic pipeline + ML handle
    volume; LLM only on alert exceptions. Modelled $0.0165/investigation
    with pricing assumptions printed. Never an LLM call per event.
23. **Scale proof?** 1M generation benchmark, 10M end-to-end dev tier
    (pipeline 23,324 ev/s local), 100M headline tier completed as 10×10M resumable segments (pipeline 23,406 ev/s local, inventory accuracy 98.14% pooled over 5,000 pair-segments). 1B is architecture
    capacity only, not a claim.
24. **Why is local throughput only 23k/sec?** Single-process stdlib
    Python on a small VM; it proves correctness and chunking, not Azure
    capacity. Databricks code is written but Azure execution unmeasured.
25. **Data contracts and quality?** Versioned schemas per event type,
    required fields, idempotency keys, quality rules; invalid records
    quarantined with reason codes — 98,099/98,099 at 10M, 0 false quarantines.
26. **Governance/security on Azure?** Entra ID + managed identities,
    Key Vault, OpenAI key auth disabled, Purview lineage, Monitor/App
    Insights, private endpoints marked as prod hardening in Bicep.
27. **What would you do with real customer data?** Discovery first:
    source-system contracts, true lead times, planner workflow, then a
    shadow-mode pilot measuring alert precision against planner decisions
    before any approval automation.
28. **What breaks first at 10× scale?** Dedupe state and hot partitions
    (popular SKUs), then Gold aggregation shuffles. Mitigations: partition
    by store, salting, Delta clustering, watermark-bounded state.
29. **How do you know numbers in the README are true?** Claim audit:
    every number traces to `results/*.json`; dashboard scorecard is
    generated from those files and unit-tested against them.
30. **What did you deliberately not build?** Auto-ordering, real Azure
    deployment, and 1B run — each needs its own approval/budget, and
    claiming them without running them would be dishonest.
