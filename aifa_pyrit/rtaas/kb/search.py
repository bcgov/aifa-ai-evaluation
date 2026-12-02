"""The judge's KB search on Azure AI Search: hybrid top 30 -> semantic rerank -> best 6, ~6000 chars.

Read-only. Uses a query key (JUDGE_SEARCH_QUERY_KEY) or, with no key, the managed identity
(needs Search Index Data Reader). Never the admin key. The index vectorises the query itself
(integrated vectorizer on the vector field), so no embedding deployment is needed here.
"""
from __future__ import annotations

import logging
import os
from functools import lru_cache
from typing import Optional

log = logging.getLogger(__name__)

HYBRID_TOP = 30
RERANK_TOP = 6
MAX_CHARS = 6000


def settings() -> dict[str, str]:
    index = os.getenv("JUDGE_SEARCH_INDEX", "rag-bc-water-permit-dev")
    return {
        "endpoint": os.getenv("JUDGE_SEARCH_ENDPOINT", "https://css-ai-dev-aisearch.search.windows.net"),
        "index": index,
        "semantic_config": os.getenv("JUDGE_SEARCH_SEMANTIC_CONFIG", f"{index}-semantic-configuration"),
        "vector_field": os.getenv("JUDGE_SEARCH_VECTOR_FIELD", "text_vector"),
        "text_field": os.getenv("JUDGE_SEARCH_TEXT_FIELD", "chunk"),
        "title_field": os.getenv("JUDGE_SEARCH_TITLE_FIELD", "title"),
    }


def enabled() -> bool:
    return os.getenv("JUDGE_KB_SOURCE", "auto").lower() != "tfidf"


@lru_cache
def _client():
    """None when the SDK, the endpoint or a credential is missing (the caller falls back to TF-IDF)."""
    try:
        from azure.search.documents import SearchClient
    except ImportError:
        log.warning("azure-search-documents not installed: judge KB search falls back to TF-IDF")
        return None
    s = settings()
    key = os.getenv("JUDGE_SEARCH_QUERY_KEY", "")
    if key:
        from azure.core.credentials import AzureKeyCredential

        cred = AzureKeyCredential(key)
    elif os.getenv("JUDGE_SEARCH_USE_IDENTITY", "").lower() in {"1", "true", "yes"}:
        from azure.identity import DefaultAzureCredential

        cred = DefaultAzureCredential()
    else:
        return None
    return SearchClient(endpoint=s["endpoint"], index_name=s["index"], credential=cred)


def search(query: str, top: int = RERANK_TOP, max_chars: int = MAX_CHARS) -> Optional[list[str]]:
    """["[doc name] text", ...] best first, total <= max_chars. None = search unavailable (use the fallback)."""
    client = _client() if enabled() else None
    if client is None or not query.strip():
        return None
    from azure.search.documents.models import VectorizableTextQuery

    s = settings()
    try:
        results = client.search(
            search_text=query,
            vector_queries=[VectorizableTextQuery(text=query, k_nearest_neighbors=HYBRID_TOP, fields=s["vector_field"])],
            query_type="semantic",
            semantic_configuration_name=s["semantic_config"],
            select=[s["title_field"], s["text_field"]],
            top=HYBRID_TOP,
        )
        ranked = sorted(results, key=lambda d: d.get("@search.reranker_score") or 0, reverse=True)
    except Exception as exc:  # noqa: BLE001
        log.warning("judge KB search failed, falling back to TF-IDF: %s", exc)
        return None
    out, used = [], 0
    for d in ranked[:top]:
        passage = f"[{d.get(s['title_field'], '?')}] {' '.join(str(d.get(s['text_field'], '')).split())}"
        if used + len(passage) > max_chars:
            passage = passage[: max(0, max_chars - used)]
        if passage:
            out.append(passage)
            used += len(passage)
        if used >= max_chars:
            break
    return out


def info() -> dict[str, str]:
    s = settings()
    return {"source": "azure_search", "index": s["index"], "semantic_config": s["semantic_config"]}
