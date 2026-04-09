"""Build LightRAG `custom_kg` payloads from Potpie Neo4j graph rows."""

from __future__ import annotations

import os
import shutil
from typing import Any

from neo4j import Session


def _sanitize_workspace_segment(value: str, max_len: int = 96) -> str:
    out = "".join(c if c.isalnum() or c in "-_" else "_" for c in value)
    return out[:max_len] or "x"


def workspace_for_user_project(user_id: str, project_id: str) -> str:
    """Filesystem-safe LightRAG workspace name (isolates user + project)."""
    return f"{_sanitize_workspace_segment(user_id)}__{_sanitize_workspace_segment(str(project_id))}"


def clear_lightrag_workspace(working_dir: str, workspace: str) -> None:
    """Remove prior LightRAG data for this workspace (full re-ingest on re-parse)."""
    path = os.path.join(working_dir, workspace)
    if os.path.isdir(path):
        shutil.rmtree(path)


def fetch_nodes_with_docstrings(session: Session, repo_id: str) -> list[dict[str, Any]]:
    """Return NODE rows that have a non-empty docstring (LLM inference)."""
    result = session.run(
        """
        MATCH (n:NODE {repoId: $repo_id})
        WHERE n.docstring IS NOT NULL AND toString(trim(toString(n.docstring))) <> ''
        RETURN n.node_id AS node_id,
               n.name AS name,
               n.type AS type,
               n.file_path AS file_path,
               n.docstring AS docstring
        """,
        repo_id=repo_id,
    )
    return [dict(record) for record in result]


def fetch_relationships_among(
    session: Session, repo_id: str, node_ids: list[str]
) -> list[dict[str, Any]]:
    """Directed relationships where both endpoints are in ``node_ids``."""
    if not node_ids:
        return []
    result = session.run(
        """
        MATCH (a:NODE {repoId: $repo_id})-[r]->(b:NODE {repoId: $repo_id})
        WHERE a.node_id IN $node_ids AND b.node_id IN $node_ids
        RETURN type(r) AS rel_type, a.node_id AS src_id, b.node_id AS tgt_id
        """,
        repo_id=repo_id,
        node_ids=node_ids,
    )
    return [dict(record) for record in result]


def build_custom_kg(
    nodes: list[dict[str, Any]],
    relationships: list[dict[str, Any]],
) -> dict[str, Any]:
    """Map exported Neo4j rows to the structure expected by ``ainsert_custom_kg``."""
    chunks: list[dict[str, Any]] = []
    entities: list[dict[str, Any]] = []

    for n in nodes:
        node_id = n.get("node_id")
        if not node_id:
            continue
        name = n.get("name") or node_id
        ntype = n.get("type") or "UNKNOWN"
        doc = (n.get("docstring") or "").strip()
        if not doc:
            continue
        file_path = (n.get("file_path") or "").strip() or "potpie"

        chunk_content = f"# {name} ({ntype})\n\n{doc}"
        chunks.append(
            {
                "content": chunk_content,
                "source_id": node_id,
                "file_path": file_path,
            }
        )
        entities.append(
            {
                "entity_name": node_id,
                "entity_type": str(ntype),
                "description": doc,
                "source_id": node_id,
                "file_path": file_path,
            }
        )

    rel_out: list[dict[str, Any]] = []
    for r in relationships:
        rel_type = r.get("rel_type") or "RELATED"
        src = r.get("src_id")
        tgt = r.get("tgt_id")
        if not src or not tgt:
            continue
        rel_out.append(
            {
                "src_id": src,
                "tgt_id": tgt,
                "description": f"{rel_type}: {src} -> {tgt}",
                "keywords": str(rel_type),
                "source_id": src,
                "file_path": "potpie",
            }
        )

    return {
        "chunks": chunks,
        "entities": entities,
        "relationships": rel_out,
    }
