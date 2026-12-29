# Claim audit — every headline number traced to its source

Synthetic Walmart-style data; local measurements; Azure unmeasured.
Dashboard scorecard (`src/shelfsignal/dashboard.py`) is generated from
these same files and tested against them in `tests/test_phase5.py`.

| Claim | Value | Source |
|---|---:|---|
| 1M generation throughput | 45,629 ev/s, 21.916 s | results/phase1-benchmark.json |
| 1M raw → compressed | 415.9 MB → 33.0 MB (12.62×) | results/phase1-benchmark.json |
| 10M pipeline throughput | 23,324 ev/s | results/phase2-results.json |
| Inventory accuracy 47.4% → 97.2% | ±2 units, tracked cohort | results/phase2-results.json |
| Duplicates double-counted 196,349 → 0 | 10M tier | results/phase2-results.json |
| Invalid quarantined 98,099/98,099, false 0 | 10M tier | results/phase2-results.json |
| Phantom detected 850/872, precision 54.1% | tracked cohort | results/phase2-results.json |
| Forecast WAPE 12.82% vs 17.20% | fresh-seed holdout | results/phase3-results.json |
| Alert precision 91.06%, lead 96 h | fresh holdout | results/phase3-results.json |
| Stockout hours −36.65% | modelled in simulator | results/phase3-results.json |
| Average inventory +24.47% (target missed) | modelled in simulator | results/phase3-results.json |
| Agent root-cause 289/300 = 96.3% | fresh holdout | results/phase4-results.json |
| Citation accuracy 602/660 = 91.2% | fresh holdout | results/phase4-results.json |
| Unsafe automatic actions 0 | 8 adversarial cases | results/phase4-results.json |
| Escalation accuracy 66.7% (weak) | fresh holdout | results/phase4-results.json |
| Azure OpenAI cost $0.0165/alert | modelled, assumptions printed | results/phase4-results.json |
| 100M events processed (10×10M segments) | 100,000,000, completed=true | results/phase5-100m.json |
| 100M pipeline throughput | 23,406 ev/s local | results/phase5-100m.json |
| 100M inventory accuracy 47.72% → 98.14% | 5,000 pair-segments | results/phase5-100m.json |
| 100M duplicates double-counted 1,966,421 → 0 | segmented aggregate | results/phase5-100m.json |
| 100M phantom precision 62.04% | 8,496/(8,496+5,198) | results/phase5-100m.json |
| 1B events | architecture capacity only, NOT run | docs/discovery-brief.md |
| Azure throughput/freshness/cost | unmeasured, no deployment | infra/README.md |
