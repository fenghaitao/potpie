"""Sync Potpie Neo4j graph (docstrings + edges) into LightRAG on-disk stores."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import numpy as np
from neo4j import GraphDatabase

from app.core.config_provider import config_provider
from app.modules.parsing.knowledge_graph.code_embedding import get_embedding_model
from app.modules.parsing.lightrag_sync.custom_kg_builder import (
    build_custom_kg,
    clear_lightrag_workspace,
    fetch_nodes_with_docstrings,
    fetch_relationships_among,
    workspace_for_user_project,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)


async def _embed_texts(texts: list[str]) -> np.ndarray:
    model = get_embedding_model()

    def _encode() -> np.ndarray:
        return model.encode(list(texts), show_progress_bar=False)

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _encode)


class LightRAGIngestService:
    """Export Neo4j nodes (with docstrings) and edges, then ``ainsert_custom_kg``."""

    def __init__(self, neo4j_uri: str, neo4j_user: str, neo4j_password: str):
        self._neo4j_uri = neo4j_uri
        self._neo4j_user = neo4j_user
        self._neo4j_password = neo4j_password

    @classmethod
    def from_config(cls, neo4j_config: dict) -> LightRAGIngestService:
        return cls(
            neo4j_config["uri"],
            neo4j_config["username"],
            neo4j_config["password"],
        )

    async def ingest_project(self, project_id: str, user_id: str) -> dict[str, Any]:
        from lightrag import LightRAG
        from lightrag.utils import EmbeddingFunc

        working_dir = os.path.abspath(config_provider.get_lightrag_working_dir())
        workspace = workspace_for_user_project(user_id, project_id)
        embedding_dim = config_provider.get_lightrag_embedding_dim()
        model_name = config_provider.get_lightrag_embedding_model()

        async def llm_stub(
            prompt, system_prompt=None, history_messages=None, **kwargs
        ) -> str:
            return ""

        async def embedding_func(texts: list[str]) -> np.ndarray:
            return await _embed_texts(texts)

        with GraphDatabase.driver(
            self._neo4j_uri, auth=(self._neo4j_user, self._neo4j_password)
        ) as driver:
            with driver.session() as session:
                nodes = fetch_nodes_with_docstrings(session, str(project_id))
                node_ids = [n["node_id"] for n in nodes if n.get("node_id")]
                rels = fetch_relationships_among(session, str(project_id), node_ids)
                custom_kg = build_custom_kg(nodes, rels)

        n_chunks = len(custom_kg["chunks"])
        n_entities = len(custom_kg["entities"])
        n_rels = len(custom_kg["relationships"])

        if n_chunks == 0:
            logger.info(
                "LightRAG ingest skipped for project %s: no nodes with docstrings",
                project_id,
            )
            return {
                "status": "skipped",
                "reason": "no_docstring_nodes",
                "chunks": 0,
                "entities": 0,
                "relationships": 0,
            }

        clear_lightrag_workspace(working_dir, workspace)

        rag = LightRAG(
            working_dir=working_dir,
            workspace=workspace,
            llm_model_func=llm_stub,
            embedding_func=EmbeddingFunc(
                embedding_dim=embedding_dim,
                func=embedding_func,
                max_token_size=8192,
                model_name=model_name,
            ),
            llm_model_name="noop-for-ingest-only",
            enable_llm_cache=False,
        )

        await rag.initialize_storages()
        await rag.ainsert_custom_kg(custom_kg)

        logger.info(
            "LightRAG ingest completed for project %s workspace %s: chunks=%s entities=%s rels=%s",
            project_id,
            workspace,
            n_chunks,
            n_entities,
            n_rels,
        )
        return {
            "status": "ok",
            "workspace": workspace,
            "chunks": n_chunks,
            "entities": n_entities,
            "relationships": n_rels,
        }
