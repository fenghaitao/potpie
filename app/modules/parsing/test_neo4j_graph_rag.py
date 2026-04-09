"""Unit tests for Neo4j graph RAG helpers and empty-retrieval path."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.orm import Session

from app.modules.parsing.knowledge_graph import graph_rag_helpers
from app.modules.parsing.knowledge_graph import neo4j_graph_rag as ngr


def test_parse_keyword_json_valid():
    raw = '{"high_level_keywords": ["A"], "low_level_keywords": ["b"]}'
    hl, ll = graph_rag_helpers.parse_keyword_json(raw)
    assert hl == ["A"]
    assert ll == ["b"]


def test_parse_keyword_json_fenced():
    raw = '```json\n{"high_level_keywords": ["X"], "low_level_keywords": []}\n```'
    hl, ll = graph_rag_helpers.parse_keyword_json(raw)
    assert hl == ["X"]
    assert ll == []


def test_truncate_context():
    s = "x" * 100
    out = graph_rag_helpers.truncate_context(s, 50)
    assert len(out) < len(s)
    assert "truncated" in out.lower()


@pytest.mark.asyncio
async def test_query_returns_message_when_no_ranked_nodes():
    mock_db = MagicMock(spec=Session)
    mock_session = MagicMock()
    mock_result = MagicMock()
    mock_result.__iter__ = lambda self: iter([])
    mock_session.run.return_value = mock_result
    mock_driver = MagicMock()
    mock_driver.session.return_value.__enter__ = MagicMock(return_value=mock_session)
    mock_driver.session.return_value.__exit__ = MagicMock(return_value=False)

    with patch(
        "app.modules.parsing.knowledge_graph.neo4j_graph_rag.GraphDatabase.driver",
        return_value=mock_driver,
    ):
        with patch(
            "app.modules.parsing.knowledge_graph.neo4j_graph_rag.encode_text",
            return_value=[0.1] * 384,
        ):
            with patch.object(ngr, "_extract_keywords_llm", new_callable=AsyncMock) as ek:
                ek.return_value = (["theme"], ["sym"])
                svc = ngr.Neo4jGraphRagService(mock_db, "u1")
                try:
                    out = await svc.query("test?", project_id="p1", mode="naive")
                finally:
                    svc.close()
                assert "No retrieved context" in out or "vector index" in out.lower()


@pytest.mark.asyncio
async def test_extract_keywords_llm_parses_response():
    fake_resp = MagicMock()
    fake_resp.choices = [
        MagicMock(
            message=MagicMock(
                content=json.dumps(
                    {
                        "high_level_keywords": ["Auth"],
                        "low_level_keywords": ["login"],
                    }
                )
            )
        )
    ]

    with patch(
        "app.modules.parsing.knowledge_graph.neo4j_graph_rag.litellm.acompletion",
        new_callable=AsyncMock,
    ) as ac:
        ac.return_value = fake_resp
        with patch.object(
            ngr.config_provider,
            "get_graph_rag_query_model",
            return_value="gpt-4o-mini",
        ):
            hl, ll = await ngr._extract_keywords_llm("How does auth work?")
    assert hl == ["Auth"]
    assert ll == ["login"]
