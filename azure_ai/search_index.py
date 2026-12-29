"""Azure AI Search index + ingestion for ShelfSignal SOPs (Phase 4 design).

DESIGN CODE ONLY: compile-checked locally, never executed on Azure (no
Azure resources exist; creating any needs separate approval, and no API
keys are asked for or used). Measured local equivalent: BM25 retrieval in
src/shelfsignal/sops.py. On Azure, chunks would be embedded with Azure
OpenAI embeddings and searched hybrid (keyword + vector + semantic ranker),
with doc_id/section_id/version as retrievable citation fields.
"""
from __future__ import annotations

INDEX_NAME = "shelfsignal-sops"
EMBEDDING_DIMENSIONS = 1536  # text-embedding-3-small class model


def index_definition() -> dict:
    return {
        "name": INDEX_NAME,
        "fields": [
            {"name": "chunk_id", "type": "Edm.String", "key": True},
            {"name": "doc_id", "type": "Edm.String", "filterable": True},
            {"name": "section_id", "type": "Edm.String", "filterable": True},
            {"name": "version", "type": "Edm.String", "filterable": True},
            {"name": "title", "type": "Edm.String", "searchable": True},
            {"name": "heading", "type": "Edm.String", "searchable": True},
            {"name": "text", "type": "Edm.String", "searchable": True},
            {"name": "text_vector", "type": "Collection(Edm.Single)",
             "searchable": True, "dimensions": EMBEDDING_DIMENSIONS,
             "vectorSearchProfile": "hnsw-profile"},
        ],
        "vectorSearch": {
            "algorithms": [{"name": "hnsw", "kind": "hnsw"}],
            "profiles": [{"name": "hnsw-profile", "algorithm": "hnsw"}],
        },
        "semantic": {"configurations": [{
            "name": "sop-semantic",
            "prioritizedFields": {
                "titleField": {"fieldName": "title"},
                "prioritizedContentFields": [{"fieldName": "text"}],
                "prioritizedKeywordsFields": [{"fieldName": "heading"}],
            }}]},
    }


def main() -> None:
    # Imports inside main so this file compile-checks without the SDK.
    from azure.identity import DefaultAzureCredential  # noqa: F401
    from azure.search.documents.indexes import SearchIndexClient  # noqa: F401

    raise SystemExit(
        "Design code only: create the index inside Azure with "
        "DefaultAzureCredential (Entra ID, no keys in code); local measured "
        "equivalent is shelfsignal.sops.BM25Index")


if __name__ == "__main__":
    main()
