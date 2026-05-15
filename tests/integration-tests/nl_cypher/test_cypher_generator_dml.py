"""
Integration tests for CypherGenerator — DML-specific query patterns.

Uses a real CypherGenerator instance backed by the configured LLM
(CHAT_MODEL / provider from .env) and a real Postgres DB session.
No mocking — the tests call generate() end-to-end and verify the
shape of the returned Cypher string.

Requirements: Postgres and the LLM provider must be reachable
(same environment as the rest of the integration test suite).

Test cases
----------
1. "Count how many registers in project"
   → generated Cypher must reference REGISTER nodes via
     ``:REGISTER`` OR ``type: 'REGISTER'``

2. "List all banks in device wdt in project xxx"
   → generated Cypher must:
     a. reference a DEVICE node via ``:DEVICE`` or ``type: 'DEVICE'``
     b. use a ``[:CONTAINS]`` relationship traversal
     c. reference BANK nodes via ``:BANK`` or ``type: 'BANK'``
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest
from dotenv import load_dotenv

# Load .env so DB / LLM credentials are available
load_dotenv(Path(__file__).parents[3] / ".env", override=False)

# ---------------------------------------------------------------------------
# DB session
# ---------------------------------------------------------------------------

def _get_db_session():
    from app.core.database import SessionLocal
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Pattern helpers — accept both :LABEL and NODE {type: '...'} forms
# ---------------------------------------------------------------------------

def _has_node_pattern(cypher: str, node_type: str) -> bool:
    """True if Cypher references a node of *node_type* in any accepted form."""
    c = cypher.upper()
    if f":{node_type}" in c:
        return True
    if re.search(rf"""TYPE\s*[=:]\s*['\"]{node_type}['\"]""", c):
        return True
    return False


def _has_contains_edge(cypher: str) -> bool:
    return ":CONTAINS" in cypher.upper()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestCypherGeneratorDML:

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_count_registers(self):
        """generate() for a register-count question must return Cypher that
        references REGISTER nodes and is structurally valid."""
        from app.core.database import SessionLocal
        from app.modules.intelligence.provider.cypher_generator import CypherGenerator

        db = SessionLocal()
        try:
            gen = CypherGenerator(db=db, user_id="defaultuser")
            result = await gen.generate("count how many registers in project")
        finally:
            db.close()

        assert "MATCH" in result.upper(), f"Expected MATCH in:\n{result}"
        assert result.endswith(";"), f"Result must end with ';':\n{result}"
        assert "```" not in result, f"Markdown fence must be stripped:\n{result}"
        assert _has_node_pattern(result, "REGISTER"), (
            f"Expected REGISTER node reference (`:REGISTER` or `type: 'REGISTER'`) "
            f"in:\n{result}"
        )

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_list_banks_in_device(self):
        """generate() for a 'list banks in device' question must return Cypher
        that references a DEVICE node, a [:CONTAINS] edge, and BANK nodes."""
        from app.core.database import SessionLocal
        from app.modules.intelligence.provider.cypher_generator import CypherGenerator

        db = SessionLocal()
        try:
            gen = CypherGenerator(db=db, user_id="defaultuser")
            result = await gen.generate(
                "list all banks in device wdt in project xxx"
            )
        finally:
            db.close()

        assert "MATCH" in result.upper(), f"Expected MATCH in:\n{result}"
        assert result.endswith(";"), f"Result must end with ';':\n{result}"
        assert "```" not in result, f"Markdown fence must be stripped:\n{result}"
        assert _has_node_pattern(result, "DEVICE"), (
            f"Expected DEVICE node reference (`:DEVICE` or `type: 'DEVICE'`) "
            f"in:\n{result}"
        )
        assert _has_contains_edge(result), (
            f"Expected [:CONTAINS] relationship in:\n{result}"
        )
        assert _has_node_pattern(result, "BANK"), (
            f"Expected BANK node reference (`:BANK` or `type: 'BANK'`) "
            f"in:\n{result}"
        )
