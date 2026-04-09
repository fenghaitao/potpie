"""Unit tests for Neo4j row → LightRAG custom_kg mapping."""

import pytest

from app.modules.parsing.lightrag_sync.custom_kg_builder import (
    build_custom_kg,
    workspace_for_user_project,
)


def test_build_custom_kg_shapes_and_ids():
    nodes = [
        {
            "node_id": "nid_a",
            "name": "foo",
            "type": "FUNCTION",
            "file_path": "app/x.py",
            "docstring": "Does foo.",
        },
        {
            "node_id": "nid_b",
            "name": "Bar",
            "type": "CLASS",
            "file_path": "app/y.py",
            "docstring": "Bar class.",
        },
    ]
    rels = [
        {"rel_type": "REFERENCES", "src_id": "nid_a", "tgt_id": "nid_b"},
    ]
    kg = build_custom_kg(nodes, rels)

    assert len(kg["chunks"]) == 2
    assert len(kg["entities"]) == 2
    assert len(kg["relationships"]) == 1

    c0 = kg["chunks"][0]
    assert c0["source_id"] == "nid_a"
    assert "Does foo." in c0["content"]
    assert c0["file_path"] == "app/x.py"

    e1 = kg["entities"][1]
    assert e1["entity_name"] == "nid_b"
    assert e1["entity_type"] == "CLASS"
    assert e1["source_id"] == "nid_b"

    r0 = kg["relationships"][0]
    assert r0["src_id"] == "nid_a"
    assert r0["tgt_id"] == "nid_b"
    assert r0["keywords"] == "REFERENCES"
    assert "REFERENCES" in r0["description"]


def test_build_custom_kg_skips_empty_docstring():
    nodes = [
        {
            "node_id": "n1",
            "name": "x",
            "type": "FUNCTION",
            "file_path": "f.py",
            "docstring": "   ",
        },
    ]
    kg = build_custom_kg(nodes, [])
    assert kg["chunks"] == []
    assert kg["entities"] == []


def test_workspace_for_user_project_sanitizes():
    ws = workspace_for_user_project("user@host", "proj/id")
    assert "@" not in ws
    assert "__" in ws


@pytest.mark.parametrize("missing_key", ["src_id", "tgt_id"])
def test_build_custom_kg_skips_bad_relationships(missing_key):
    rel: dict = {"rel_type": "R", "src_id": "a", "tgt_id": "b"}
    del rel[missing_key]
    kg = build_custom_kg(
        [
            {
                "node_id": "a",
                "name": "a",
                "type": "F",
                "file_path": "f.py",
                "docstring": "da",
            },
            {
                "node_id": "b",
                "name": "b",
                "type": "F",
                "file_path": "f.py",
                "docstring": "db",
            },
        ],
        [rel],
    )
    assert kg["relationships"] == []
