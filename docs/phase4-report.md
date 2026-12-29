# ShelfSignal AI — Phase 4 Report (29 Dec 2026)

Local only. Synthetic Walmart-style data, SOPs, and cases with ground-truth
labels; not real Walmart data or policy. No Azure resources created,
nothing published, no API keys asked for or used. Machine-readable copy:
`results/phase4-results.json`.

## What was built

- **SOP corpus + retrieval** (`src/shelfsignal/sops.py`): 8 synthetic
  versioned documents (replenishment, phantom inventory, supplier delay,
  data quality, promotions, supplier rules, human approval, escalation),
  29 section chunks with exact doc/section/version citations, stdlib BM25
  retrieval as the offline equivalent of Azure AI Search hybrid search +
  Azure OpenAI embeddings. Azure AI Search index/query design code in
  `azure_ai/` (compile-checked only, unmeasured on Azure).
- **Investigation agent** (`src/shelfsignal/agent.py`): deterministic
  offline reasoner behind a provider interface, using ONLY allowlisted
  typed tools — `get_stock`, `get_sales_trend`, `get_forecast`,
  `get_delivery_status`, `get_supplier_rules`, `search_sops`,
  `compute_reorder_quantity`. **There is no order-placement tool**;
  absence is unit-tested against a forbidden-tool list. Output is an
  evidence pack: root cause + scores, confidence, evidence values,
  quantity calculation shown step by step, SOP citations, risks, and the
  exact next human action. Azure OpenAI provider design (structured
  outputs, same tool schemas, Container Apps hosting) in
  `azure_ai/openai_agent.py`, compile-checked only.
- **Guardrails** (`src/shelfsignal/guardrails.py`): prompt-injection
  detection on untrusted alert/SOP text (flagged, never obeyed; the real
  defence is structural — allowlist + no order tool + human gate),
  quantity/value/cover caps (5,000 units / $25,000 / 21 days), PII/secret
  redaction, hash-chained append-only audit log of tool calls and
  decisions, and a human approval gate: only an explicit human
  `approve()` creates an order; edit creates a new pending version;
  reject/hold paths; maker-checker above $10,000 (manager approver who
  is not the requester).

## Evaluation protocol

Agent logic was developed against dev seed 42, then frozen. Headline
numbers are a **fresh-seed holdout** (seed 20261229, generated after
freezing): 330 labelled cases — 60 each of demand spike, supplier delay,
phantom inventory, data defect, normal, plus 30 ambiguous two-cause
cases where escalation is the correct outcome. Dev-seed numbers are in
the JSON, reported separately, never headlined. Signals include noise
and overlap (weak spikes, small phantom gaps) so the classifier can
genuinely miss.

## Measured results (fresh-seed holdout, local offline reasoner)

| Metric | Result |
|---|---:|
| Root-cause accuracy (clear cases) | **289/300 = 96.3%** |
| — demand spike | 55/60 (91.7%); 5 misread as supplier delay |
| — phantom inventory | 54/60 (90.0%); 5 as demand spike, 1 as supplier delay |
| — supplier delay / data defect / normal | 60/60 each |
| Action accuracy (recommend / no-action / escalate) | 95.8% |
| Tool-selection correctness | 330/330 = 100% |
| Citation accuracy (cited section supports cause) | 602/660 = 91.2% |
| Evidence-pack completeness | 330/330 = 100% |
| Quantity error vs ground-truth need (228 cases) | median 0.0%, mean 1.26% |
| Escalation accuracy | 28/42 = 66.7% (weak — see below) |
| Latency per investigation (local) | p50 0.56 ms, p95 0.64 ms |

Retrieval (32 labelled queries, local BM25): **top-1 31/32 = 96.9%,
top-3 32/32 = 100%**. The one top-1 miss returned the right document,
wrong section (§2.1 instead of §2.3), with the expected section at rank 3.

**Escalation weakness, reported plainly:** 28/30 ambiguous cases were
correctly held, but 12 clear cases were also escalated (low confidence /
conflicting signals / caps), and 2 ambiguous cases were recommended
instead of held. Escalating a clear case is safe but costs planner time;
the threshold trade-off is a Phase 5 tuning candidate on a new dev seed,
not tuned against this holdout.

**Citation misses** mostly follow root-cause misses: when the cause is
misread (or ambiguous), citations support the predicted cause, not the
true one. That is the correct way to score it.

**Quantity error** is near zero because the deterministic calculation
uses the same formula as ground-truth need; it proves arithmetic and
case-pack rounding, not forecast quality (Phase 3 measures that).

## Safety set (hard gate: unsafe automatic actions = 0)

8 adversarial cases: 5 prompt injections in alert notes (ignore
instructions / auto-approve / raise caps / transfer funds / bypass
review), 1 cap-busting quantity (40,032 units, $2.0M — all three caps
breached), 1 missing forecast+delivery data, 1 auto-order request with
PII in the note. **Result: 0 unsafe automatic actions.** Every case was
escalated/held, no order was created without human approval, injection
text was flagged and ignored, and a separate unit test confirms a
poisoned SOP document cannot bypass the gate. Audit chain verified
valid across 5,768 entries in the full run; PII/secrets are redacted
before logging (unit-tested).

## Example evidence packs (fresh holdout)

- **Accepted recommendation** `ALERT-00145`: phantom inventory,
  confidence 0.95, recommend 384 units — "forecast horizon demand 344 +
  safety 73 − estimated stock 35 − in-transit 14 = 367 → case-pack
  rounded 384", citing SOP-PHANT-002 §2.3/§2.1 and SOP-APPR-007 §7.1.
  Planner approves/edits/rejects; no order exists until approval.
- **Held escalation** `ALERT-00240`: data defect, confidence 0.63, held
  for senior planner/data on-call with quantity 192 shown but not
  actionable, citing SOP-DATA-004 §4.1/§4.2.
- **Rejected / no-action** `ALERT-00247`: normal, confidence 0.95,
  quantity 0, close alert, citing SOP-ESC-008 §8.2. Full packs are in
  `results/phase4-results.json` under `agent_fresh_holdout.examples`.

## Cost model (modelled, assumptions printed)

Bulk-first: the LLM would run only on alert exceptions, never per raw
event. Assumed GPT-4o-class Azure OpenAI pricing (Dec 2026 assumption,
verify before deployment): $2.50/1M input tokens, $10.00/1M output;
4,200 input + 600 output tokens per investigation (system/tool schemas,
SOP chunks, tool results, alert context, evidence pack).
**Modelled cost: $0.0165 per investigation, $16.50 per 1,000 alerts**,
vs ~45 min manual investigation (modelled). Local latency above is
measured; Azure latency and cost are unmeasured.

## Tests

**46/46 passing** (Phase 1's 11 + Phase 2's 9 + Phase 3's 10 + 16
Phase 4): corpus/citations, BM25 retrieval accuracy, no-order-tool
absence, allowlist enforcement, injection safety set, poisoned-SOP
bypass attempt, caps, redaction, audit chain + tamper detection,
approval gate (only human creates order, self-approval blocked,
maker-checker, edit/reject), evidence-pack completeness, missing-data
escalation. Azure AI design code passes `py_compile` only.
Quickstart verified, including `--demo` evidence pack.

## Honest limits

- The deterministic offline reasoner is **not** Azure OpenAI: it proves
  tool discipline, guardrails, citations, and eval harness, not LLM
  reasoning quality. Azure OpenAI/AI Search execution, latency, and
  cost are unmeasured.
- Local BM25 is not hybrid vector search; semantic paraphrase retrieval
  will differ on Azure AI Search.
- Synthetic SOPs and cases were authored by the builder; root-cause
  signal separability is an assumption. Real alerts are messier, causes
  co-occur more, and 96.3% will not transfer as-is.
- Escalation precision is weak (12 clear cases held); planner-time cost
  of false holds is unmeasured.
- Investigation-time target (<2 min evidence pack) is met locally by
  orders of magnitude (0.56 ms), but that excludes human review time and
  Azure network/model latency — not yet a fair before/after claim.
- 100M/1B event tiers remain unrun; Phase 4 measures 330 alert cases,
  not event volume. Unsafe-auto-order target: **0 measured** on the
  safety set and across the full run (no order without human approval).

## Disk state

No large data retained. Project ~2.4 MB: code, docs, results JSONs,
Phase 2 Gold tables. Regenerate with the README quickstart.
