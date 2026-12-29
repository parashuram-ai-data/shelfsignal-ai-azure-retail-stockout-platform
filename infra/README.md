# ShelfSignal AI — Azure deployment kit (Bicep)

**Status: NOT deployed.** This kit was written and statically checked
locally (brace/resource/secret checks in `tests/test_phase5.py`; no Azure
CLI/Bicep compiler was available on the build machine, so run
`az bicep build --file infra/main.bicep` before any deployment).
Deploying creates **billable** Azure resources and needs separate approval.
All data in this project is synthetic Walmart-style simulation data.

## What it provisions

| Resource | Role in ShelfSignal |
|---|---|
| Event Hubs (32 partitions, consumer group) | Live sales/inventory/delivery/return/price events |
| ADLS Gen2 (bronze/silver/gold/quarantine/checkpoints) | Delta Lake lakehouse layers |
| Azure Databricks (Premium/Unity Catalog) | Structured Streaming + PySpark transformations |
| Azure Data Factory | Batch master data only (suppliers, products, stores) |
| Azure Machine Learning | Demand forecast + stockout-risk training/scoring |
| Azure AI Search | SOP RAG index (hybrid keyword + vector, semantic ranker) |
| Azure OpenAI (gpt-4o deployment, key auth disabled) | Alert-investigation agent, structured outputs + tools |
| Container Apps | Dashboard/API + human approval queue |
| Key Vault (RBAC) | Secrets via references; none in code or parameters |
| Log Analytics + Application Insights | Pipeline/model/agent observability |
| Microsoft Purview | Lineage and data governance catalogue |

## Deploy (only with approval and a budget)

```bash
az login
az group create --name rg-shelfsignal-dev --location centralindia
az bicep build --file infra/main.bicep          # compile check first
az deployment group what-if \
  --resource-group rg-shelfsignal-dev \
  --template-file infra/main.bicep \
  --parameters infra/main.parameters.json
az deployment group create \
  --resource-group rg-shelfsignal-dev \
  --template-file infra/main.bicep \
  --parameters infra/main.parameters.json
```

Then, post-deploy (manual, in order): grant managed identities RBAC
(Event Hubs Data Receiver → Databricks; Storage Blob Data Contributor →
Databricks/ADF/ML; Search Index Data Contributor + Cognitive Services
OpenAI User → Container App), register Databricks/ADF lineage in Purview,
upload SOPs to the AI Search index (`azure_ai/search_index.py`), deploy
Databricks jobs (`databricks/`), ML pipeline (`azure_ml/`), and push the
API container image, then set `apiImage`.

## Rollback / teardown

```bash
# Roll back to a previous deployment template version:
az deployment group create --resource-group rg-shelfsignal-dev \
  --template-file infra/main.bicep --parameters infra/main.parameters.json
# Full teardown (deletes everything in the group, incl. lake data):
az group delete --name rg-shelfsignal-dev --yes
```

Before teardown, export Gold tables and audit logs if the run must be kept.
Streaming checkpoints live in the `checkpoints` container; deleting them
forces a full replay from Event Hubs retention (7 days).

## Production hardening not in this dev kit

Private endpoints + VNet integration, customer-managed keys, zone-redundant
storage/Event Hubs, Databricks Unity Catalog external locations, Azure
Policy guardrails, budget alerts, and multi-region DR. Public network
access flags in `main.bicep` are marked where they must be tightened.
