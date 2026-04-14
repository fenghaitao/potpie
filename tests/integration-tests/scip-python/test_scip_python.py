"""
Integration test: sparse-checkout srv-pm/modules/srv-pm-testlib from
https://github.com/intel-restricted/applications.simulators.isim.vp,
parse it with the potpie CLI (Python / scip-python path), then verify
that expected nodes and edges are present in the Neo4j knowledge graph.

Usage (from repo root):
    .venv/bin/pytest tests/integration-tests/scip-python/test_scip_python.py -v

Steps
-----
1. Sparse-checkout ``srv-pm/modules/srv-pm-testlib`` into a temp directory.
2. Run ``potpie-cli parse repo <checkout_dir> --force``
3. Extract the new project-id from ``potpie-cli projects list --json``
4. For each (node_type, node_name) in ``nodes_to_check``, assert the node
   exists in Neo4j.
5. For each (src_type, src_name, edge_type, tgt_type, tgt_name) in
   ``edges_to_check``, assert the edge exists in Neo4j.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

import pytest
from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv()


# Re-export the shared factory fixture so pytest can inject it below.
# (The fixture lives in tests/conftest.py which is two levels up.)


def _ts() -> str:
    """Return current timestamp string for log messages."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Source repository
# ---------------------------------------------------------------------------

_REPO_URL = "https://github.com/intel-restricted/applications.simulators.isim.vp"
_SPARSE_PATH = "srv-pm/modules/srv-pm-testlib"
_REPO_NAME = "srv-pm-testlib"   # directory name after sparse checkout → potpie project name

# ---------------------------------------------------------------------------
# What to verify
# ---------------------------------------------------------------------------

# Each item: (node_type: str, node_name: str)
nodes_to_check: List[Tuple[str, str]] = [
    # Populated after an initial run — at minimum the parser should produce
    # FILE nodes for every .py file and FUNCTION/CLASS nodes for symbols.
    # Example (fill in real names once known):
    #   ("FILE",     "srv_pm_testlib/__init__.py"),
    #   ("CLASS",    "SrvPmTestLib"),
    #   ("FUNCTION", "SrvPmTestLib.setup"),
    ("FILE", "base.py"),
    ("FILE", "checker/base.py"),
    ("CLASS", "modules.srv-pm-testlib.base.PMTestFlow"),
    ('FUNCTION', 'modules.srv-pm-testlib.base.PMTestFlow.action'),
]

# Each item: (src_type, src_name, edge_type, tgt_type, tgt_name)
edges_to_check: List[Tuple[str, str, str, str, str]] = [
    # Example:
    #   ("FILE", "srv_pm_testlib/__init__.py", "CONTAINS", "CLASS", "SrvPmTestLib"),
    ("FILE", "base.py", "CONTAINS", "CLASS", "modules.srv-pm-testlib.base.PMTestFlow"),
    ("CLASS", "modules.srv-pm-testlib.base.BiosCplTestFlow",
     "EXTENDS", "CLASS", "modules.srv-pm-testlib.base.PMTestFlow"),
    ("FILE", "testcase.py", "IMPORTS", "FILE", "_base.py"),
]


# ---------------------------------------------------------------------------
# Neo4j helper
# ---------------------------------------------------------------------------

class Neo4jChecker:
    """Thin wrapper around the Neo4j driver for node/edge existence checks."""

    def __init__(self, uri: str, user: str, password: str, project_id: str) -> None:
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self.project_id = project_id

    def close(self) -> None:
        self._driver.close()

    def any_nodes_exist(self) -> int:
        """Return the total number of nodes indexed for this project."""
        query = "MATCH (n:NODE {repoId: $project_id}) RETURN count(n) AS cnt"
        with self._driver.session() as session:
            record = session.run(query, project_id=self.project_id).single()
            return record["cnt"] if record else 0

    def check_node_exists(self, node_type: str, node_name: str) -> bool:
        query = """
            MATCH (n:NODE {repoId: $project_id})
            WHERE n.type = $node_type
              AND n.name = $node_name
            RETURN count(n) AS cnt
        """
        with self._driver.session() as session:
            record = session.run(
                query,
                project_id=self.project_id,
                node_type=node_type,
                node_name=node_name,
            ).single()
            found = (record["cnt"] > 0) if record else False
            print(f"{'Found' if found else 'Missing'} {node_type}:{node_name}")
            return found

    def check_edge_exists(
        self,
        src_type: str,
        src_name: str,
        edge_type: str,
        tgt_type: str,
        tgt_name: str,
    ) -> bool:
        query = f"""
            MATCH (src:NODE {{repoId: $project_id}})-[r:{edge_type}]->(tgt:NODE {{repoId: $project_id}})
            WHERE src.type = $src_type
              AND src.name = $src_name
              AND tgt.type = $tgt_type
              AND tgt.name = $tgt_name
            RETURN count(r) AS cnt
        """
        with self._driver.session() as session:
            record = session.run(
                query,
                project_id=self.project_id,
                src_type=src_type,
                src_name=src_name,
                tgt_type=tgt_type,
                tgt_name=tgt_name,
            ).single()
            found = (record["cnt"] > 0) if record else False
            print(f"{'Found' if found else 'Missing'} ({src_type}:{src_name})-[{edge_type}]->({tgt_type}:{tgt_name})")
            return found


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

def test_parse_repo_then_check_graph(potpie_cli_runner, sparse_checkout):
    import tempfile
    workspace = tempfile.TemporaryDirectory(prefix='test-scip-python-')
    cwd = os.getcwd()
    try:
        os.chdir(workspace.name)
        checked_out = sparse_checkout(_REPO_URL, [_SPARSE_PATH])
        with open(f'{checked_out[0]}/.potpieallowed.json', 'w') as f:
            f.write(json.dumps({'language': ['.py']}))
        src_dir = Path(checked_out[0])
        print(f"[{_ts()}] Sparse-checkout ready at {src_dir}")
        _run_workflow(potpie_cli_runner, src_dir)
    finally:
        os.chdir(cwd)
        workspace.cleanup()


def _run_workflow(potpie_cli_runner, src_dir: Path) -> None:
    # ------------------------------------------------------------------
    # Step 0: Remove any pre-existing project entry for this repository
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 0: Checking for existing project entry")
    list_result = potpie_cli_runner("projects", "list", "--json", check=False)
    print(f"[{_ts()}] projects list exit code: {list_result.returncode}")
    if list_result.stdout:
        print(f"[{_ts()}] projects list stdout:\n{list_result.stdout}")
    if list_result.stderr:
        print(f"[{_ts()}] projects list stderr:\n{list_result.stderr}")

    existing_project_id = None
    try:
        for project in json.loads(list_result.stdout):
            if project.get("repo_name") == _REPO_NAME:
                existing_project_id = project.get("id")
                break
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        print(f"[{_ts()}] Failed to parse projects list output: {exc}")

    if existing_project_id:
        print(
            f"[{_ts()}] Removing existing project for {_REPO_NAME!r} "
            f"(id={existing_project_id})"
        )
        remove_result = potpie_cli_runner(
            "projects", "remove", existing_project_id, "-f", check=False
        )
        print(f"[{_ts()}] projects remove exit code: {remove_result.returncode}")
        if remove_result.stdout:
            print(f"[{_ts()}] projects remove stdout:\n{remove_result.stdout}")
        if remove_result.stderr:
            print(f"[{_ts()}] projects remove stderr:\n{remove_result.stderr}")
        assert remove_result.returncode == 0, (
            f"project removal failed (exit {remove_result.returncode}):\n"
            f"{remove_result.stderr}"
        )
    else:
        print(f"[{_ts()}] No existing project found for {_REPO_NAME!r}")

    # ------------------------------------------------------------------
    # Step 1: Parse the repository
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 1: Parsing repository {src_dir}")
    parse_result = potpie_cli_runner("parse", "repo", str(src_dir), "--force")
    print(f"[{_ts()}] Step 1 done (exit {parse_result.returncode})")
    if parse_result.stdout:
        print(f"[{_ts()}] parse stdout:\n{parse_result.stdout}")
    if parse_result.stderr:
        print(f"[{_ts()}] parse stderr:\n{parse_result.stderr}")
    assert parse_result.returncode == 0, (
        f"parse repo failed (exit {parse_result.returncode}):\n{parse_result.stderr}"
    )

    # ------------------------------------------------------------------
    # Step 2: Resolve the project-id
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 2: Resolving project-id")
    list_result = potpie_cli_runner("projects", "list", "--json", check=False)
    if list_result.stdout:
        print(f"[{_ts()}] projects list stdout:\n{list_result.stdout}")
    if list_result.stderr:
        print(f"[{_ts()}] projects list stderr:\n{list_result.stderr}")

    project_id = None
    try:
        for project in json.loads(list_result.stdout):
            if project.get("repo_name") == _REPO_NAME:
                project_id = project["id"]
                break
    except (json.JSONDecodeError, KeyError) as exc:
        print(f"[{_ts()}] Failed to parse projects list output: {exc}")

    assert project_id, (
        f"Project should be registered after parsing (repo_name={_REPO_NAME!r}).\n"
        f"  exit={list_result.returncode}\n"
        f"  stdout={list_result.stdout!r}\n"
        f"  stderr={list_result.stderr!r}"
    )
    print(f"[{_ts()}] Project ID: {project_id}")

    # ------------------------------------------------------------------
    # Step 3: Check nodes and edges; clean up afterwards
    # ------------------------------------------------------------------
    uri      = os.environ.get("NEO4J_URI",      "bolt://localhost:7687")
    user     = os.environ.get("NEO4J_USERNAME",  "neo4j")
    password = os.environ.get("NEO4J_PASSWORD",  "")
    checker  = Neo4jChecker(uri, user, password, project_id)

    try:
        # Sanity check: the graph must be non-empty (scip-python produced output)
        total_nodes = checker.any_nodes_exist()
        print(f"[{_ts()}] Total nodes in graph: {total_nodes}")
        assert total_nodes > 0, (
            f"No nodes found in Neo4j for project_id={project_id}. "
            "scip-python may have failed to index the repository."
        )

        # Specific node/edge checks
        missing_nodes = []
        for node_type, node_name in nodes_to_check:
            if not checker.check_node_exists(node_type, node_name):
                missing_nodes.append(f"  NODE  type={node_type!r}, name={node_name!r}")

        missing_edges = []
        for src_type, src_name, edge_type, tgt_type, tgt_name in edges_to_check:
            if not checker.check_edge_exists(src_type, src_name, edge_type, tgt_type, tgt_name):
                missing_edges.append(
                    f"  EDGE  ({src_type}:{src_name})-[{edge_type}]->({tgt_type}:{tgt_name})"
                )

        failures = missing_nodes + missing_edges
        assert not failures, (
            f"The following graph elements were missing (project_id={project_id}):\n"
            + "\n".join(failures)
        )

    finally:
        checker.close()
        print(f"[{_ts()}] Cleaning up project {project_id} …")
        remove_result = potpie_cli_runner("projects", "remove", project_id, "-f", check=False)
        print(f"[{_ts()}] Cleanup done (exit {remove_result.returncode})")
        if remove_result.stderr:
            print(f"[{_ts()}] projects remove stderr:\n{remove_result.stderr}")

