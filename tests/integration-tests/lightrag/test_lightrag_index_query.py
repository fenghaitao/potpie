"""
Integration test: index a spec file with LightRAG via ``pydantic-deep spec``, then query it.

Steps:
  1. Run ``pydantic-deep spec index --path dmlc-md/ --project-name ...``
  2. Run ``pydantic-deep spec query "Tell me about dmlc"``
  3. Assert the answer is substantive

Usage (from potpie/ root):
    .venv/bin/pytest tests/integration-tests/lightrag/ -v

    # standalone (no pytest):
    .venv/bin/python tests/integration-tests/lightrag/test_lightrag_index_query.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent.parent.parent
_REPO_DIR = Path(__file__).parent / "dmlc-md"
_SPEC_FILE = _REPO_DIR / "DML_1.4_Specification.md"
_PYDANTIC_DEEP = str(_ROOT / ".venv" / "bin" / "pydantic-deep")

# Unique project name for this test run — avoids colliding with real projects
_TEST_PROJECT_NAME = "test-lightrag-dmlc-spec"

pytestmark = pytest.mark.lightrag_live


# ── helpers ───────────────────────────────────────────────────────────────────

def _run(*args, timeout: int = 600) -> subprocess.CompletedProcess:
    """Run a pydantic-deep sub-command."""
    cmd = [_PYDANTIC_DEEP, *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


# ── fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def indexed_project_id():
    """
    Register project and index DML_1.4_Specification.md via ``pydantic-deep spec index``.
    Returns the project ID string.  Runs once per test module.
    """
    result = _run(
        "spec", "index",
        "--path", str(_SPEC_FILE),
        "--project-name", _TEST_PROJECT_NAME,
        "--ext", "md",
        "--local",
    )

    assert result.returncode == 0, (
        f"pydantic-deep spec index failed (exit {result.returncode}).\n"
        f"  stdout: {result.stdout[:600]}\n"
        f"  stderr: {result.stderr[:600]}"
    )
    assert "Done." in result.stdout, (
        f"Expected 'Done.' in index output.\n  stdout: {result.stdout[:600]}"
    )

    # Extract project ID from output line: "Project ID: <id>"
    project_id = None
    for line in result.stdout.splitlines():
        if "Project ID:" in line:
            project_id = line.split("Project ID:")[-1].strip()
            break

    assert project_id, (
        f"Could not find 'Project ID:' in index output.\n  stdout: {result.stdout[:600]}"
    )
    return project_id


# ── tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.ci_integration
def test_query_dmlc(indexed_project_id):
    """Query the indexed spec and expect a substantive DML answer."""
    result = _run(
        "spec", "query",
        "Tell me about dmlc",
        "--project-id", indexed_project_id,
        "--mode", "hybrid",
        "--local",
    )

    assert result.returncode == 0, (
        f"pydantic-deep spec query failed (exit {result.returncode}).\n"
        f"  stderr: {result.stderr[:500]!r}"
    )

    answer = result.stdout.strip()
    assert len(answer) >= 50, (
        f"Query result looks too short (< 50 chars).\n  answer: {answer!r}"
    )
    assert "dml" in answer.lower(), (
        f"Answer does not mention DML.\n  answer: {answer[:500]!r}"
    )

    print(f"\n[test_query_dmlc] answer ({len(answer)} chars):\n{answer[:400]}")


# ── standalone entry point ────────────────────────────────────────────────────

if __name__ == "__main__":
    if not _SPEC_FILE.exists():
        print(f"[ERROR] DML spec file not found at: {_SPEC_FILE}", file=sys.stderr)
        sys.exit(1)

    print(f"\n{'='*60}\n  pydantic-deep spec index+query\n{'='*60}\n")

    # Step 1: index
    print(f"[1/2] Indexing {_SPEC_FILE} ...")
    r = _run("spec", "index",
             "--path", str(_SPEC_FILE),
             "--project-name", _TEST_PROJECT_NAME,
             "--ext", "md",
             "--local")
    if r.returncode != 0:
        print(f"  ✗ FAIL — exit {r.returncode}\n{r.stderr[:400]}")
        sys.exit(1)
    print(f"  ✓ Index OK\n{r.stdout[-300:]}")

    project_id = None
    for line in r.stdout.splitlines():
        if "Project ID:" in line:
            project_id = line.split("Project ID:")[-1].strip()
            break
    if not project_id:
        print("  ✗ FAIL — could not parse project ID from output")
        sys.exit(1)

    # Step 2: query
    query = "Tell me about dmlc"
    print(f"[2/2] Querying: {query!r} ...")
    r = _run("spec", "query", query,
             "--project-id", project_id,
             "--mode", "hybrid",
             "--local")
    if r.returncode != 0:
        print(f"  ✗ FAIL — exit {r.returncode}\n{r.stderr[:400]}")
        sys.exit(1)

    answer = r.stdout.strip()
    if len(answer) < 50 or "dml" not in answer.lower():
        print(f"  ✗ FAIL — answer too short or off-topic: {answer[:300]!r}")
        sys.exit(1)

    print(f"  ✓ PASS\n  answer ({len(answer)} chars):\n{answer[:400]}")
    print(f"\n{'='*60}\n  2 passed\n{'='*60}\n")
