"""Azure AI Search hybrid query for SOP retrieval (Phase 4 design).

DESIGN CODE ONLY: compile-checked, never executed on Azure, no keys.
Hybrid = BM25 keyword + vector (Azure OpenAI embeddings) + semantic
reranking; returns citation fields so the agent cites doc/section/version.
Local measured equivalent: shelfsignal.sops.BM25Index.search.
"""
from __future__ import annotations


def hybrid_query(query_text: str, query_vector: list[float], top: int = 3) -> dict:
    return {
        "search": query_text,
        "vectorQueries": [{
            "kind": "vector", "vector": query_vector,
            "fields": "text_vector", "k": 20,
        }],
        "queryType": "semantic",
        "semanticConfiguration": "sop-semantic",
        "top": top,
        "select": "doc_id,section_id,version,title,heading,text",
    }


def main() -> None:
    from azure.identity import DefaultAzureCredential  # noqa: F401
    from azure.search.documents import SearchClient  # noqa: F401

    raise SystemExit(
        "Design code only: run against Azure AI Search with Entra ID auth; "
        "local measured equivalent is shelfsignal.sops.BM25Index")


if __name__ == "__main__":
    main()
