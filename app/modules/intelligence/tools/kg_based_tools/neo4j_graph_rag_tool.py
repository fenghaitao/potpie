"""Agent tool: Neo4j-native graph RAG (LightRAG-style modes, no on-disk LightRAG)."""

from __future__ import annotations

import asyncio
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from app.modules.parsing.knowledge_graph.neo4j_graph_rag import Neo4jGraphRagService
from app.modules.projects.projects_service import ProjectService


GraphRagModeLiteral = Literal["naive", "local", "global", "hybrid"]


class Neo4jGraphRagQueryInput(BaseModel):
    question: str = Field(
        description="Natural-language question about the codebase (uses Neo4j graph + docstring embeddings)."
    )
    project_id: str = Field(description="Project UUID (repo id in Neo4j).")
    mode: GraphRagModeLiteral = Field(
        default="hybrid",
        description="Retrieval mode: naive (vector only), local (vector+neighbors), global (wider+shallow hops), hybrid (merge local+global).",
    )
    context_only: bool = Field(
        default=False,
        description="If true, return retrieved context markdown only (no answer LLM).",
    )


class Neo4jGraphRagQueryTool:
    """StructuredTool backend for graph RAG."""

    def __init__(self, sql_db, user_id: str):
        self.sql_db = sql_db
        self.user_id = user_id

    async def arun(
        self,
        question: str,
        project_id: str,
        mode: GraphRagModeLiteral = "hybrid",
        context_only: bool = False,
    ) -> str:
        project = await ProjectService(self.sql_db).get_project_repo_details_from_db(
            project_id, self.user_id
        )
        if not project:
            return (
                f"Project '{project_id}' not found for this user. "
                "Use projects list to get a valid id."
            )
        pid = str(project["id"])
        svc = Neo4jGraphRagService(self.sql_db, self.user_id)
        try:
            return await svc.query(
                question,
                project_id=pid,
                mode=mode,
                only_need_context=context_only,
            )
        finally:
            svc.close()

    def run(
        self,
        question: str,
        project_id: str,
        mode: GraphRagModeLiteral = "hybrid",
        context_only: bool = False,
    ) -> str:
        return asyncio.run(self.arun(question, project_id, mode, context_only))


def get_neo4j_graph_rag_query_tool(sql_db, user_id: str) -> StructuredTool:
    tool = Neo4jGraphRagQueryTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name="neo4j_graph_rag_query",
        description="""
Query the codebase using Neo4j graph RAG: docstring embeddings + graph expansion (LightRAG-inspired modes).
Does NOT use on-disk LightRAG; requires parsed graph and completed inference (vector index).

Use for broader architecture or cross-module questions where simple vector search may miss graph structure.
Prefer ask_knowledge_graph_queries for quick semantic node lookup.

Inputs:
- question: natural language question.
- project_id: project UUID.
- mode: naive | local | global | hybrid (default hybrid).
- context_only: if true, return retrieved context only without synthesizing an answer.
""".strip(),
        args_schema=Neo4jGraphRagQueryInput,
    )
