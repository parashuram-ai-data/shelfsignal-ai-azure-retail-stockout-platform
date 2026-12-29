"""Azure ML batch-scoring entry point (Phase 3 design code only).

Syntax-checked locally, never executed on Azure. In production this scores
Gold store-SKU features nightly (and on streaming-trigger refresh) into a
Delta alerts table: forecast next-7d demand, stockout risk over
lead-time+3-day horizon, days of cover. Alerts go to the Phase 4 agent /
human approval queue; scoring never places orders.
"""
from __future__ import annotations

import math


def stockout_risk(forecast_horizon: float, available: float) -> float:
    """Same risk definition as the measured local model."""
    sigma = max(math.sqrt(max(forecast_horizon, 1.0)), 0.18 * forecast_horizon)
    return 0.5 * math.erfc(((available - forecast_horizon) / sigma) / math.sqrt(2.0))


def init() -> None:
    """Load registered model from the Azure ML model registry (design)."""
    raise SystemExit("Design code only: requires Azure ML endpoint/batch job.")


def run(mini_batch):  # pragma: no cover - Azure ML batch scoring signature
    raise SystemExit("Design code only: requires Azure ML endpoint/batch job.")
