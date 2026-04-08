"""Graph query and management REST endpoints for API v2.

Exposes deeper code-graph operations that are not available in the base
``/api/v1`` routes, plus a delete-all-projects and cache management endpoints
needed by the pydantic-deep CLI.

All endpoints use the same ``get_api_key_user`` dependency as the rest of
the v2 router (see ``app/api/router.py``).

Endpoints:
    POST   /graph/nl-query              Natural-language → Cypher query
    POST   /graph/kg-search             Semantic / docstring similarity search
    DELETE /graph/projects              Delete all projects for the user
    GET    /graph/cache/stats           Inference-cache statistics
    DELETE /graph/cache/clean           Clean inference-cache rows

Note: single-project delete uses the existing DELETE /api/v1/projects endpoint.
      agent listing uses the existing GET /api/v1/list-available-agents endpoint.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.router import get_api_key_user
from app.core.database import get_db
from app.modules.utils.APIRouter import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter()


# ── Request schemas ───────────────────────────────────────────────────────────

class NLQueryRequest(BaseModel):
    project_id: str
    query: str


class KGSearchRequest(BaseModel):
    project_id: str
    queries: List[str]
    node_ids: List[str] = []


# ── Graph query endpoints ─────────────────────────────────────────────────────

@router.post("/nl-query")
async def nl_query_endpoint(
    request: NLQueryRequest,
    db: Session = Depends(get_db),
    user=Depends(get_api_key_user),
):
    """Translate a natural-language structural question to Cypher and run it."""
    from app.modules.intelligence.tools.kg_based_tools.nl_cypher_query_tool import (
        NLCypherQueryTool,
    )

    tool = NLCypherQueryTool(sql_db=db, user_id=user["user_id"])
    try:
        return await tool.arun(project_id=request.project_id, query=request.query)
    except Exception as exc:
        logger.exception("nl_query failed for project %s", request.project_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/kg-search")
async def kg_search_endpoint(
    request: KGSearchRequest,
    db: Session = Depends(get_db),
    user=Depends(get_api_key_user),
):
    """Semantic / docstring similarity search over the knowledge graph."""
    from app.modules.intelligence.tools.kg_based_tools.ask_knowledge_graph_queries_tool import (
        KnowledgeGraphQueryTool,
    )

    tool = KnowledgeGraphQueryTool(sql_db=db, user_id=user["user_id"])
    try:
        return await tool.arun(
            queries=request.queries,
            project_id=request.project_id,
            node_ids=request.node_ids,
        )
    except Exception as exc:
        logger.exception("kg_search failed for project %s", request.project_id)
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ── Project management ────────────────────────────────────────────────────────

@router.delete("/projects")
async def delete_all_projects(
    db: Session = Depends(get_db),
    user=Depends(get_api_key_user),
):
    """Delete all projects belonging to the authenticated user.

    To delete a single project use: DELETE /api/v1/projects?project_id=<id>
    """
    from app.modules.projects.projects_service import ProjectService

    try:
        svc = ProjectService(db)
        projects = await svc.list_projects(user["user_id"])
        deleted = 0
        errors: list[str] = []
        for p in projects:
            try:
                await svc.delete_project(p["id"])
                deleted += 1
            except Exception as exc:
                errors.append(f"{p['id']}: {exc}")
        result: dict = {"deleted": deleted}
        if errors:
            result["errors"] = errors
        return result
    except Exception as exc:
        logger.exception("delete_all_projects failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


# ── Inference cache ───────────────────────────────────────────────────────────

@router.get("/cache/stats")
async def cache_stats(
    project_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    user=Depends(get_api_key_user),
):
    """Return inference-cache statistics."""
    from app.modules.parsing.services.cache_cleanup_service import CacheCleanupService
    from app.modules.parsing.services.inference_cache_service import InferenceCacheService

    try:
        stats = InferenceCacheService(db).get_cache_stats(project_id=project_id)
        cstats = CacheCleanupService(db).get_cleanup_stats()
        return {**stats, **cstats}
    except Exception as exc:
        logger.exception("cache_stats failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/cache/clean")
async def cache_clean(
    all: bool = Query(False, description="Delete all inference cache rows"),
    project_id: Optional[str] = Query(None, description="Delete rows for this project"),
    expired: bool = Query(False, description="Delete expired rows"),
    trim: bool = Query(False, description="Trim to max_entries"),
    max_entries: int = Query(100_000, description="Retention cap when trimming"),
    db: Session = Depends(get_db),
    user=Depends(get_api_key_user),
):
    """Clean inference-cache rows.

    Specify at least one of: ``all``, ``project_id``, ``expired``, ``trim``.
    """
    from app.modules.parsing.services.cache_cleanup_service import CacheCleanupService

    if not any([all, project_id, expired, trim]):
        raise HTTPException(
            status_code=400,
            detail="Specify at least one of: all, project_id, expired, trim",
        )

    try:
        svc = CacheCleanupService(db)
        removed: dict[str, int] = {}
        if all:
            removed["all"] = svc.clear_all_entries()
        elif project_id:
            removed["project"] = svc.clear_entries_for_project(project_id)
        if expired and not all:
            removed["expired"] = svc.cleanup_expired_entries()
        if trim and not all:
            n = svc.cleanup_least_accessed(max_entries=max_entries)
            removed["trimmed"] = n or 0
        return removed
    except Exception as exc:
        logger.exception("cache_clean failed")
        raise HTTPException(status_code=500, detail=str(exc)) from exc
