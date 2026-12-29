"""Azure ML training job for ShelfSignal demand forecasting (Phase 3 design).

DESIGN CODE ONLY: syntax-checked locally, never executed on Azure (no
Azure resources exist; creating any needs separate approval). The measured
local equivalent is src/shelfsignal/forecast.py (stdlib log-linear ridge).
On Azure ML this job would read Gold features from ADLS Gen2 / the Azure ML
feature store, train the same feature set (optionally swapping ridge for
gradient boosting after a holdout comparison), log WAPE/bias vs moving-
average and seasonal-naive baselines, and register the model with its
evaluation protocol (time split + fresh-seed holdout) attached.
"""
from __future__ import annotations

import argparse


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gold-features", required=True,
                        help="ADLS Gen2 path / feature-store dataset of Gold features")
    parser.add_argument("--model-output", required=True)
    parser.add_argument("--lambda", type=float, default=100.0)
    args = parser.parse_args()

    # Imports live inside main so this file compile-checks without the
    # Azure ML SDK installed locally.
    import mlflow  # noqa: F401  (Azure ML tracking)
    from azure.ai.ml import MLClient  # noqa: F401
    from azure.identity import DefaultAzureCredential  # noqa: F401

    raise SystemExit(
        "Design code only: run inside an Azure ML job with Gold features "
        f"at {args.gold_features}; local measured equivalent is "
        "python -m shelfsignal.phase3"
    )


if __name__ == "__main__":
    main()
