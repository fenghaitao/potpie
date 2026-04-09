"""Neo4j-native graph RAG inspired by LightRAG query modes (no on-disk LightRAG).

Design (modes):
- **naive**: Single ``db.index.vector.queryNodes`` on ``docstring_embedding``; top nodes only.
- **local**: Vector search → seed scores → expand ``[*1..h]`` neighbors in-graph → rank by
  seed score + small bonus for expanded nodes → cap at ``GRAPH_RAG_CONTEXT_NODE_CAP``.
- **global** (pragmatic): Wider vector pull (2× cap) → 1-hop neighbors of those seeds →
  dedupe → larger cap (2× node cap) for breadth vs local.
- **hybrid**: Union node_ids from local + global passes, dedupe, then single context build.

Keyword step: LLM extracts high/low keywords (LightRAG-style prompt); optional text match on
``name``/``docstring`` merges with vector seeds. If both empty, falls back to using the raw
query as embedding text (same idea as LightRAG ``kg_query``).

Token budget: ``GRAPH_RAG_MAX_CONTEXT_CHARS`` truncates the assembled markdown context.
"""

from __future__ import annotations

import os
import time
from typing import Any, Literal

import litellm
from neo4j import GraphDatabase
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.parsing.knowledge_graph.code_embedding import encode_text
from app.modules.parsing.knowledge_graph.graph_rag_helpers import (
    parse_keyword_json,
    truncate_context as truncate_context_chars,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

GraphRagMode = Literal["naive", "local", "global", "hybrid"]

VECTOR_INDEX_NAME = "docstring_embedding"

_KEYWORDS_EXTRACTION = """---Role---
You are an expert keyword extractor for a code knowledge-graph RAG system.

---Goal---
Extract two JSON arrays from the user query:
1. "high_level_keywords": themes, architecture, subsystems.
2. "low_level_keywords": symbols, APIs, file/module names, concrete identifiers.

---Output---
Return ONLY valid JSON, no markdown fences:
{{"high_level_keywords": [...], "low_level_keywords": [...]}}

---Examples---
Query: "How does authentication interact with the session store?"
Output:
{{"high_level_keywords": ["Authentication", "Session management"], "low_level_keywords": ["session store", "auth"]}}

Query: "What does ParsingService do?"
Output:
{{"high_level_keywords": ["Parsing pipeline"], "low_level_keywords": ["ParsingService"]}}

---Real Data---
User Query: {query}

---Output---
Output:"""


async def _extract_keywords_llm(query: str) -> tuple[list[str], list[str]]:
    model = config_provider.get_graph_rag_query_model()
    prompt = _KEYWORDS_EXTRACTION.format(query=query)
    messages = [{"role": "user", "content": prompt}]
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
    }
    api_base = os.getenv("LLM_API_BASE")
    if api_base:
        kwargs["api_base"] = api_base
    api_version = os.getenv("LLM_API_VERSION")
    if api_version:
        kwargs["api_version"] = api_version
    resp = await litellm.acompletion(**kwargs)
    choice = resp.choices[0]
    msg = getattr(choice, "message", None)
    content = getattr(msg, "content", None) if msg is not None else None
    raw = (content or "").strip()
    return parse_keyword_json(raw)


async def _answer_llm(user_query: str, context: str) -> str:
    model = config_provider.get_graph_rag_query_model()
    temperature = config_provider.get_graph_rag_query_temperature()
    sys_prompt = f"""You are a codebase assistant. Answer using ONLY the Context below.
If the Context is insufficient, say so. Use Markdown. Be concise but structured.

--- Context ---
{context}
"""
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_query},
        ],
        "temperature": temperature,
    }
    api_base = os.getenv("LLM_API_BASE")
    if api_base:
        kwargs["api_base"] = api_base
    api_version = os.getenv("LLM_API_VERSION")
    if api_version:
        kwargs["api_version"] = api_version
    resp = await litellm.acompletion(**kwargs)
    choice = resp.choices[0]
    msg = getattr(choice, "message", None)
    content = getattr(msg, "content", None) if msg is not None else None
    return (content or "").strip()


class Neo4jGraphRagService:
    """Graph RAG over Neo4j NODE + ``docstring_embedding`` index."""

    def __init__(self, db: Session, user_id: str = "dummy"):
        self._db = db
        self._user_id = user_id or "dummy"
        neo4j_config = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_config["uri"],
            auth=(neo4j_config["username"], neo4j_config["password"]),
        )

    def close(self) -> None:
        self._driver.close()

    def _vector_query(
        self,
        project_id: str,
        text: str,
        top_k: int,
        allowed_node_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        emb = encode_text(text)
        initial_k = max(top_k * 3, top_k)
        with self._driver.session() as session:
            try:
                result = session.run(
                    f"""
                    CALL db.index.vector.queryNodes('{VECTOR_INDEX_NAME}', $initial_k, $embedding)
                    YIELD node, score
                    WHERE node.repoId = $project_id
                    RETURN node.node_id AS node_id,
                        node.docstring AS docstring,
                        node.file_path AS file_path,
                        node.start_line AS start_line,
                        node.end_line AS end_line,
                        node.name AS name,
                        node.type AS type,
                        score AS similarity
                    ORDER BY similarity DESC
                    LIMIT $top_k
                    """,
                    project_id=project_id,
                    embedding=emb,
                    initial_k=initial_k,
                    top_k=top_k,
                )
                rows = [dict(r) for r in result]
            except Exception as e:
                logger.warning("Neo4jGraphRag vector query failed: %s", e)
                return []
        if allowed_node_ids is not None:
            rows = [r for r in rows if r.get("node_id") in allowed_node_ids]
        return rows

    def _keyword_nodes(
        self, project_id: str, keywords: list[str]
    ) -> list[dict[str, Any]]:
        if not keywords:
            return []
        lim = config_provider.get_graph_rag_keyword_node_limit()
        with self._driver.session() as session:
            try:
                result = session.run(
                    """
                    MATCH (n:NODE)
                    WHERE n.repoId = $project_id
                      AND n.docstring IS NOT NULL
                      AND toString(trim(toString(n.docstring))) <> ''
                      AND ANY(k IN $keywords WHERE
                        toLower(toString(n.docstring)) CONTAINS toLower(k)
                        OR toLower(toString(n.name)) CONTAINS toLower(k))
                    RETURN n.node_id AS node_id,
                           n.docstring AS docstring,
                           n.file_path AS file_path,
                           n.start_line AS start_line,
                           n.end_line AS end_line,
                           n.name AS name,
                           n.type AS type,
                           0.45 AS similarity
                    LIMIT $lim
                    """,
                    project_id=project_id,
                    keywords=keywords,
                    lim=lim,
                )
                return [dict(r) for r in result]
            except Exception as e:
                logger.warning("Neo4jGraphRag keyword query failed: %s", e)
                return []

    def _expand_neighbors(
        self, project_id: str, seeds: list[str], hops: int
    ) -> set[str]:
        if not seeds:
            return set()
        hops = max(1, min(3, hops))
        out: set[str] = set(seeds)
        with self._driver.session() as session:
            try:
                result = session.run(
                    f"""
                    MATCH (n:NODE)
                    WHERE n.repoId = $project_id AND n.node_id IN $seeds
                    MATCH (n)-[*1..{hops}]-(m:NODE)
                    WHERE m.repoId = $project_id
                    RETURN DISTINCT m.node_id AS node_id
                    """,
                    project_id=project_id,
                    seeds=seeds,
                )
                for rec in result:
                    nid = rec.get("node_id")
                    if nid:
                        out.add(str(nid))
                return out
            except Exception as e:
                logger.warning("Neo4jGraphRag neighbor expand failed: %s", e)
                return out

    def _edges_among(
        self, project_id: str, node_ids: list[str]
    ) -> list[tuple[str, str, str]]:
        if len(node_ids) < 2:
            return []
        with self._driver.session() as session:
            try:
                result = session.run(
                    """
                    MATCH (a:NODE)-[r]->(b:NODE)
                    WHERE a.repoId = $project_id AND b.repoId = $project_id
                      AND a.node_id IN $ids AND b.node_id IN $ids
                    RETURN DISTINCT type(r) AS t, a.node_id AS src, b.node_id AS dst
                    LIMIT 400
                    """,
                    project_id=project_id,
                    ids=node_ids,
                )
                return [(str(r["t"]), str(r["src"]), str(r["dst"])) for r in result]
            except Exception as e:
                logger.warning("Neo4jGraphRag edges query failed: %s", e)
                return []

    def _merge_scores(
        self,
        vector_rows: list[dict[str, Any]],
        keyword_rows: list[dict[str, Any]],
        expanded: set[str],
        seeds: set[str],
    ) -> list[tuple[str, float]]:
        scores: dict[str, float] = {}
        for r in vector_rows:
            nid = r.get("node_id")
            if not nid:
                continue
            s = float(r.get("similarity") or 0.0)
            scores[nid] = max(scores.get(nid, 0.0), s)
        for r in keyword_rows:
            nid = r.get("node_id")
            if not nid:
                continue
            scores[nid] = max(scores.get(nid, 0.0), 0.45)
        for nid in expanded:
            if nid not in scores:
                if nid in seeds:
                    continue
                scores[nid] = max(scores.get(nid, 0.0), 0.12)
        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        return ranked

    def _rows_by_id(
        self, project_id: str, node_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        if not node_ids:
            return {}
        with self._driver.session() as session:
            result = session.run(
                """
                MATCH (n:NODE)
                WHERE n.repoId = $project_id AND n.node_id IN $ids
                RETURN n.node_id AS node_id,
                       n.docstring AS docstring,
                       n.file_path AS file_path,
                       n.start_line AS start_line,
                       n.end_line AS end_line,
                       n.name AS name,
                       n.type AS type
                """,
                project_id=project_id,
                ids=node_ids,
            )
            return {str(r["node_id"]): dict(r) for r in result}

    def _build_context(
        self,
        project_id: str,
        ranked: list[tuple[str, float]],
        cap: int,
    ) -> str:
        ranked = ranked[:cap]
        ids = [nid for nid, _ in ranked]
        details = self._rows_by_id(project_id, ids)
        lines: list[str] = [
            "## Knowledge Graph (Neo4j) — retrieved nodes\n",
        ]
        ref = 1
        for nid, sc in ranked:
            d = details.get(nid)
            if not d:
                continue
            doc = (d.get("docstring") or "").strip()
            if not doc:
                continue
            name = d.get("name") or nid
            typ = d.get("type") or "UNKNOWN"
            path = d.get("file_path") or ""
            sl = d.get("start_line")
            el = d.get("end_line")
            lines.append(
                f"### [{ref}] {name} ({typ}) — `{path}` L{sl}-{el} (score={sc:.3f})\n\n{doc}\n"
            )
            ref += 1
        edges = self._edges_among(project_id, ids)
        if edges:
            lines.append("\n## Relationships (among retrieved nodes)\n")
            for t, a, b in edges[:200]:
                lines.append(f"- `{a}` -[{t}]-> `{b}`\n")
        ctx = "".join(lines)
        return truncate_context_chars(
            ctx, config_provider.get_graph_rag_max_context_chars()
        )

    async def _resolve_keywords(self, question: str) -> tuple[list[str], list[str]]:
        hl, ll = await _extract_keywords_llm(question)
        if not hl and not ll and len(question) < 80:
            return [], [question]
        return hl, ll

    def _retrieve_naive(self, project_id: str, question: str) -> list[tuple[str, float]]:
        cap = config_provider.get_graph_rag_context_node_cap()
        vk = config_provider.get_graph_rag_vector_top_k()
        rows = self._vector_query(project_id, question, min(vk, cap * 2))
        return [(str(r["node_id"]), float(r.get("similarity") or 0)) for r in rows if r.get("node_id")][:cap]

    def _retrieve_local(
        self, project_id: str, hl: list[str], ll: list[str], question: str
    ) -> list[tuple[str, float]]:
        vk = config_provider.get_graph_rag_vector_top_k()
        cap = config_provider.get_graph_rag_context_node_cap()
        hops = config_provider.get_graph_rag_neighbor_hops_local()
        qtext = question + "\n" + " ".join(ll + hl)
        vec = self._vector_query(project_id, qtext, vk)
        kw = self._keyword_nodes(project_id, ll + hl)
        seeds = [str(r["node_id"]) for r in vec[: max(12, cap // 2)] if r.get("node_id")]
        expanded = self._expand_neighbors(project_id, seeds, hops)
        seed_set = set(seeds)
        ranked = self._merge_scores(vec, kw, expanded, seed_set)
        return ranked[: max(cap, 8)]

    def _retrieve_global(
        self, project_id: str, hl: list[str], ll: list[str], question: str
    ) -> list[tuple[str, float]]:
        cap = config_provider.get_graph_rag_context_node_cap()
        vk = min(config_provider.get_graph_rag_vector_top_k() * 2, 120)
        qtext = question + "\n" + " ".join(hl + ll)
        vec = self._vector_query(project_id, qtext, vk)
        kw = self._keyword_nodes(project_id, hl + ll)
        seeds = [str(r["node_id"]) for r in vec[:25] if r.get("node_id")]
        expanded = self._expand_neighbors(project_id, seeds, 1)
        ranked = self._merge_scores(vec, kw, expanded, set(seeds))
        return ranked[: cap * 2]

    def _retrieve_hybrid(
        self, project_id: str, hl: list[str], ll: list[str], question: str
    ) -> list[tuple[str, float]]:
        loc = dict(self._retrieve_local(project_id, hl, ll, question))
        glob = dict(self._retrieve_global(project_id, hl, ll, question))
        merged: dict[str, float] = {}
        for nid, s in loc.items():
            merged[nid] = max(merged.get(nid, 0.0), s)
        for nid, s in glob.items():
            merged[nid] = max(merged.get(nid, 0.0), s * 0.95)
        ranked = sorted(merged.items(), key=lambda x: x[1], reverse=True)
        return ranked[: config_provider.get_graph_rag_context_node_cap()]

    async def query(
        self,
        question: str,
        *,
        project_id: str,
        mode: GraphRagMode = "hybrid",
        only_need_context: bool = False,
    ) -> str:
        t0 = time.perf_counter()
        mode_l = mode.lower()
        if mode_l not in ("naive", "local", "global", "hybrid"):
            mode_l = "hybrid"

        hl, ll = await self._resolve_keywords(question)
        logger.debug(
            "Neo4jGraphRag keywords hl=%s ll=%s mode=%s", hl, ll, mode_l
        )

        cap = config_provider.get_graph_rag_context_node_cap()
        if mode_l == "naive":
            ranked = self._retrieve_naive(project_id, question)
        elif mode_l == "local":
            ranked = self._retrieve_local(project_id, hl, ll, question)
        elif mode_l == "global":
            ranked = self._retrieve_global(project_id, hl, ll, question)
        else:
            ranked = self._retrieve_hybrid(project_id, hl, ll, question)

        if not ranked:
            return (
                "No retrieved context from the Neo4j graph for this project. "
                "Ensure inference has completed (docstrings + vector index) and the question matches indexed code."
            )

        context = self._build_context(project_id, ranked, cap)
        if only_need_context:
            logger.info(
                "Neo4jGraphRag context-only done in %.2fs nodes=%s",
                time.perf_counter() - t0,
                len(ranked),
            )
            return context

        answer = await _answer_llm(question, context)
        logger.info(
            "Neo4jGraphRag query done in %.2fs mode=%s nodes=%s",
            time.perf_counter() - t0,
            mode_l,
            len(ranked),
        )
        return answer


def run_neo4j_graph_rag_query_sync(
    db: Session,
    user_id: str,
    question: str,
    project_id: str,
    mode: str = "hybrid",
    only_need_context: bool = False,
) -> str:
    """Sync wrapper for tool threads (StructuredTool coroutine still preferred)."""

    async def _run() -> str:
        svc = Neo4jGraphRagService(db, user_id)
        try:
            return await svc.query(
                question,
                project_id=project_id,
                mode=mode.lower(),  # type: ignore[arg-type]
                only_need_context=only_need_context,
            )
        finally:
            svc.close()

    import asyncio

    return asyncio.run(_run())
