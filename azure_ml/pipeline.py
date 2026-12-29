"""Azure ML pipeline definition (Phase 3 design code only).

Syntax-checked locally, never submitted to Azure. Intended flow:
Gold Delta features (Databricks) -> feature-store materialisation ->
train_forecast job (time-split + fresh-holdout evaluation gates: WAPE must
beat moving-average baseline or the pipeline fails) -> model registration
-> batch scoring job -> alerts Delta table for Phase 4 human approval.
Retraining is scheduled weekly via Azure ML / ADF trigger; drift monitors
watch WAPE, bias, alert precision and feature distributions in Azure
Monitor. No step places orders automatically.
"""
from __future__ import annotations


def build_pipeline():
    """Construct the Azure ML pipeline graph (design; requires azure-ai-ml)."""
    from azure.ai.ml import Input, dsl  # noqa: F401
    from azure.ai.ml.entities import PipelineJob  # noqa: F401

    raise SystemExit(
        "Design code only: submit from an approved Azure ML workspace; "
        "local measured equivalent is python -m shelfsignal.phase3"
    )


if __name__ == "__main__":
    build_pipeline()
