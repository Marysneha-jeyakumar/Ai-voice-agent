"""Knowledge retrieval API used by the voice agent."""

import logging

from fastapi import APIRouter, HTTPException, Request

from app.schemas import SearchRequest, SearchResponse, SearchResult

logger = logging.getLogger("taskforce-ai-backend")

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

NOT_AVAILABLE = "Knowledge search is temporarily unavailable."


# A plain "def" on purpose: embedding is CPU work, so FastAPI runs it in its
# thread pool instead of blocking the event loop.
@router.post(
    "/search",
    response_model=SearchResponse,
    responses={503: {"description": "The knowledge base could not be searched."}},
)
def search_knowledge(body: SearchRequest, request: Request) -> SearchResponse:
    """Return the passages that best match a customer question."""

    knowledge_base = getattr(request.app.state, "knowledge_base", None)
    if knowledge_base is None:
        raise HTTPException(status_code=503, detail=NOT_AVAILABLE)

    try:
        hits = knowledge_base.search(body.question, body.top_k)
        indexed_chunks = knowledge_base.stats()["chunks"] if not hits else None
    except Exception:
        # Details go to the server log only, never to the caller.
        logger.exception("Knowledge search failed")
        raise HTTPException(status_code=503, detail=NOT_AVAILABLE) from None

    if not hits:
        message = (
            "The knowledge base has no documents yet."
            if indexed_chunks == 0
            else "No matching company information was found."
        )
        return SearchResponse(results=[], message=message)

    return SearchResponse(
        results=[
            SearchResult(
                content=hit.text,
                source=hit.source_file,
                relevance_score=min(1.0, max(0.0, hit.score)),
                title=hit.title,
                section=hit.section,
                chunk_index=hit.chunk_index,
                chunk_count=hit.chunk_count,
                unverified=hit.unverified,
                is_mock=hit.is_mock,
                source_urls=hit.source_urls,
            )
            for hit in hits
        ]
    )
