#!/usr/bin/env python3
"""
Compare Neo4j-native graph RAG vs on-disk LightRAG query (wall-clock).

Prerequisites:
  - POSTGRES_SERVER, NEO4J_* in environment (same as potpie-cli)
  - For LightRAG baseline: prior ``lightrag ingest`` for the same project/user workspace

Usage:
  uv run python scripts/graph_rag_benchmark.py \\
    --project <uuid> --user cli-user \\
    -q "How does parsing_service work?" -q "Overall architecture?"

  # Neo4j path only (skip LightRAG if workspace missing):
  uv run python scripts/graph_rag_benchmark.py -p <uuid> -q "..." --neo4j-only
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

# Repo root on sys.path for `app` imports
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dotenv import load_dotenv

# Do not override existing env (e.g. forwarded Postgres/Neo4j from a dev session).
load_dotenv(_ROOT / ".env", override=False)


async def _run_neo4j(db, user_id: str, project_id: str, question: str, mode: str) -> tuple[float, str]:
    from app.modules.parsing.knowledge_graph.neo4j_graph_rag import Neo4jGraphRagService

    svc = Neo4jGraphRagService(db, user_id)
    t0 = time.perf_counter()
    try:
        text = await svc.query(
            question, project_id=project_id, mode=mode, only_need_context=False
        )
    finally:
        svc.close()
    return time.perf_counter() - t0, text


async def _run_lightrag(
    user_id: str, project_id: str, question: str, mode: str
) -> tuple[float, str]:
    from app.modules.parsing.lightrag_sync import LightRAGQueryService

    svc = LightRAGQueryService()
    t0 = time.perf_counter()
    text = await svc.query(
        question,
        user_id=str(user_id),
        project_id=str(project_id),
        mode=mode,  # type: ignore[arg-type]
        only_need_context=False,
    )
    return time.perf_counter() - t0, text


async def main_async() -> int:
    parser = argparse.ArgumentParser(description="Graph RAG benchmark (Neo4j vs LightRAG)")
    parser.add_argument("--project", "-p", required=True, help="Project UUID (Neo4j repoId)")
    parser.add_argument("--user", "-u", default=None, help="User id (default: defaultUsername env)")
    parser.add_argument(
        "-q",
        "--question",
        action="append",
        dest="questions",
        required=True,
        help="Question (repeat for multiple)",
    )
    parser.add_argument(
        "--mode",
        default="hybrid",
        choices=["naive", "local", "global", "hybrid", "mix", "bypass"],
        help="Neo4j RAG: naive|local|global|hybrid. LightRAG also accepts mix|bypass.",
    )
    parser.add_argument(
        "--neo4j-only",
        action="store_true",
        help="Skip LightRAG baseline",
    )
    args = parser.parse_args()

    import app.core.models  # noqa: F401 — register ORM mappers (Project↔User) before SessionLocal

    from app.core.database import SessionLocal
    from app.modules.projects.projects_service import ProjectService

    user_id = args.user or os.getenv("defaultUsername", "defaultuser")
    db = SessionLocal()
    try:
        proj = await ProjectService(db).get_project_repo_details_from_db(
            args.project, user_id
        )
        if not proj:
            print(f"Project not found: {args.project}", file=sys.stderr)
            return 1
        pid = str(proj["id"])
    finally:
        db.close()

    neo_mode = args.mode
    if neo_mode in ("mix", "bypass"):
        neo_mode = "hybrid"
    lr_mode = args.mode
    if lr_mode in ("naive", "local", "global", "hybrid", "mix", "bypass"):
        pass
    else:
        lr_mode = "hybrid"

    db = SessionLocal()
    try:
        for q in args.questions:
            print("=" * 60)
            print("Q:", q[:200])
            tn, sn = await _run_neo4j(db, user_id, pid, q, neo_mode)
            print(f"Neo4jGraphRAG  {neo_mode:8}  {tn:6.2f}s  chars={len(sn)}")

            if not args.neo4j_only:
                try:
                    tl, sl = await _run_lightrag(user_id, pid, q, lr_mode)
                    print(f"LightRAGQuery  {lr_mode:8}  {tl:6.2f}s  chars={len(sl)}")
                except Exception as e:
                    print(f"LightRAGQuery  FAILED: {e}")
    finally:
        db.close()

    return 0


def main() -> int:
    return asyncio.run(main_async())


if __name__ == "__main__":
    raise SystemExit(main())
