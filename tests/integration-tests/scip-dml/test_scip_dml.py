"""
Integration test: parse a local DML simics-project with the potpie CLI
(DML SCIP indexing path), then verify that expected nodes and edges are
present in the Neo4j knowledge graph.

Usage (from repo root):
    .venv/bin/pytest tests/integration-tests/scip-dml/test_scip_dml.py -v

Steps
-----
1. Run ``potpie-cli parse repo <simics-project> --force``
2. Extract the new project-id from ``potpie-cli projects list --json``
3. For each (node_type, node_name) in ``nodes_to_check``, assert the node
   exists in Neo4j.
4. For each (src_type, src_name, edge_type, tgt_type, tgt_name) in
   ``edges_to_check``, assert the edge exists in Neo4j.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import List, Tuple

import pytest
from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv()


def _ts() -> str:
    """Return current timestamp string for log messages."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_ROOT = Path(__file__).resolve().parents[3]          # repo root
_SIMICS_PROJECT = Path(__file__).parent / "simics-project"

_PROJECT_SETUP = (
    "/nfs/site/disks/ssg_stc_simics_base-packages-release"
    "/simics-7/1000/7.79.0/bin/project-setup"
)

# ---------------------------------------------------------------------------
# What to verify
# ---------------------------------------------------------------------------

# Each item: (node_type: str, node_name: str)
nodes_to_check: List[Tuple[str, str]] = [
    ("FILE",     "modules/wdt/wdt.dml"),
    ("FILE",     "modules/wdt/wdt-registers.dml"),
    ("DEVICE",   "wdt"),
    ("BANK",     "modules/wdt/wdt.dml:WatchdogRegisters"),
    ("REGISTER", "modules/wdt/wdt.dml:WatchdogRegisters.WDOGLOAD"),
    ("REGISTER", "modules/wdt/wdt.dml:WatchdogRegisters.WDOGVALUE"),
    ("REGISTER", "modules/wdt/wdt.dml:WatchdogRegisters.WDOGCONTROL"),
    ("REGISTER", "modules/wdt/wdt.dml:WatchdogRegisters.WDOGINTCLR"),
    # ("FIELD",    "wdt.WatchdogRegisters.WDOGLOAD.WDOG_LOAD"),
    # ("FIELD",    "wdt.WatchdogRegisters.WDOGINTCLR.INT_CLR"),
    ("TEMPLATE", "modules/wdt/wdt-registers.dml:WatchdogRegisters_temp"),
    ("CONNECT",  "modules/wdt/wdt.dml:wdogint"),
    ("CONNECT",  "modules/wdt/wdt.dml:wdogres"),
    ("PORT",     "modules/wdt/wdt.dml:wclk"),
    ("PORT",     "modules/wdt/wdt.dml:wclk_en"),
    ("PORT",     "modules/wdt/wdt.dml:wrst_n"),
    ("PORT",     "modules/wdt/wdt.dml:prst_n"),
    ("EVENT",    "modules/wdt/wdt.dml:timeout_event"),
    ("FUNCTION", "modules/wdt/wdt.dml:schedule_timeout"),
    ("FUNCTION", "modules/wdt/wdt.dml:update_interrupt_signal"),
]

# Each item: (src_type, src_name, edge_type, tgt_type, tgt_name)
edges_to_check: List[Tuple[str, str, str, str, str]] = [
    ("FILE",     "modules/wdt/wdt.dml",            "IMPORTS",    "FILE",      "modules/wdt/wdt-registers.dml"),
    ("FILE",     "modules/wdt/wdt.dml",            "CONTAINS",   "DEVICE",    "wdt"),
    ("DEVICE",   "wdt",                            "CONTAINS",   "BANK",      "modules/wdt/wdt.dml:WatchdogRegisters"),
    ("DEVICE",   "wdt",                            "CONTAINS",   "PORT",      "modules/wdt/wdt.dml:wrst_n"),
    ("DEVICE",   "wdt",                            "CONTAINS",   "EVENT",     "modules/wdt/wdt.dml:timeout_event"),
    ("BANK",     "modules/wdt/wdt.dml:WatchdogRegisters",      "CONTAINS",   "REGISTER",  "modules/wdt/wdt.dml:WatchdogRegisters.WDOGLOAD"),
    # ("REGISTER", "modules/wdt/wdt.dml:WatchdogRegisters.WDOGLOAD", "CONTAINS",   "FIELD",     "modules/wdt/wdt.dml:WatchdogRegisters.WDOGLOAD.WDOG_LOAD"),
    ("BANK",     "modules/wdt/wdt.dml:WatchdogRegisters",      "IMPLEMENTS", "TEMPLATE",  "modules/wdt/wdt-registers.dml:WatchdogRegisters_temp"),
    ("PORT",     "modules/wdt/wdt.dml:wclk",                   "IMPLEMENTS", "INTERFACE", "signal"),
    ("CONNECT",  "modules/wdt/wdt.dml:wdogint",                "REFERENCES", "INTERFACE", "signal"),
    ("FUNCTION", "modules/wdt/wdt.dml:timeout_event.event",    "REFERENCES", "FUNCTION",  "modules/wdt/wdt.dml:schedule_timeout"),
    ("EVENT",    "modules/wdt/wdt.dml:timeout_event",          "CONTAINS",   "FUNCTION",  "modules/wdt/wdt.dml:timeout_event.event"),
    ("PORT",     "modules/wdt/wdt.dml:prst_n",                 "CONTAINS",   "FUNCTION",  "modules/wdt/wdt.dml:prst_n.signal_raise"),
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
            if record and record["cnt"] > 0:
                print(f"Found {node_name}, {node_type}")
            else:
                print(f"Missing {node_name}, {node_type}")
            return (record["cnt"] > 0) if record else False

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
            if record and record["cnt"] > 0:
                print(f"Found {src_name} - {edge_type} -> {tgt_name}")
            else:
                print(f"Missing {src_name} - {edge_type} -> {tgt_name}")
            return (record["cnt"] > 0) if record else False


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

def test_parse_repo_then_check_graph(potpie_cli_runner):
    if not _SIMICS_PROJECT.exists():
        pytest.skip(f"simics-project not found at {_SIMICS_PROJECT}")

    _run_workflow(potpie_cli_runner, _SIMICS_PROJECT)


def _run_workflow(potpie_cli_runner, simics_project_dir: Path) -> None:
    # ------------------------------------------------------------------
    # Step 0: Prepare the Simics environment
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 0: Running project-setup in {simics_project_dir}")
    setup_result = subprocess.run(
        [_PROJECT_SETUP, "--ignore-existing-files", "."],
        capture_output=True,
        text=True,
        cwd=str(simics_project_dir),
    )
    if setup_result.stdout:
        print(f"[{_ts()}] project-setup stdout:\n{setup_result.stdout}")
    if setup_result.stderr:
        print(f"[{_ts()}] project-setup stderr:\n{setup_result.stderr}")
    assert setup_result.returncode == 0, (
        f"project-setup failed (exit {setup_result.returncode}):\n{setup_result.stderr}"
    )

    # ------------------------------------------------------------------
    # Step 0.1: Ensure cargo (Rust) is installed
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 0.1: Checking for cargo")
    cargo_bin = shutil.which("cargo")
    if not cargo_bin:
        print(f"[{_ts()}] cargo not found — installing Rust toolchain via rustup")
        rustup_result = subprocess.run(
            [
                "sh", "-c",
                "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs "
                "| sh -s -- -y --default-toolchain stable --no-modify-path",
            ],
            capture_output=True,
            text=True,
        )
        if rustup_result.stdout:
            print(f"[{_ts()}] rustup stdout:\n{rustup_result.stdout}")
        if rustup_result.stderr:
            print(f"[{_ts()}] rustup stderr:\n{rustup_result.stderr}")
        assert rustup_result.returncode == 0, (
            f"rustup install failed (exit {rustup_result.returncode}):\n{rustup_result.stderr}"
        )
        # Add ~/.cargo/bin to PATH for subsequent subprocess calls in this test session
        cargo_bin_dir = str(Path.home() / ".cargo" / "bin")
        os.environ["PATH"] = cargo_bin_dir + os.pathsep + os.environ.get("PATH", "")
        cargo_bin = shutil.which("cargo")
        assert cargo_bin, (
            f"cargo still not found after rustup install; "
            f"expected it at {cargo_bin_dir}/cargo"
        )
        print(f"[{_ts()}] cargo installed at {cargo_bin}")
    else:
        print(f"[{_ts()}] cargo already available at {cargo_bin}")

    # ------------------------------------------------------------------
    # Step 0.2: Always rebuild dml-language-server (dfa + dls binaries)
    # ------------------------------------------------------------------
    _dls_root = _ROOT / "dml-language-server"
    print(f"[{_ts()}] Step 0.2: Running cargo build --release in {_dls_root}")
    cargo_build_result = subprocess.run(
        ["cargo", "build", "--release", "--manifest-path", "./Cargo.toml"],
        capture_output=True,
        text=True,
        cwd=str(_dls_root),
    )
    if cargo_build_result.stdout:
        print(f"[{_ts()}] cargo build stdout:\n{cargo_build_result.stdout}")
    if cargo_build_result.stderr:
        print(f"[{_ts()}] cargo build stderr:\n{cargo_build_result.stderr}")
    assert cargo_build_result.returncode == 0, (
        f"cargo build --release failed (exit {cargo_build_result.returncode}):\n"
        f"{cargo_build_result.stderr}"
    )
    print(f"[{_ts()}] cargo build completed successfully")

    # ------------------------------------------------------------------
    # Step 0.3: Remove any pre-existing project entry for this repository
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 0.3: Checking for existing project entry")
    list_result = potpie_cli_runner("projects", "list", "--json", check=False)
    print(f"[{_ts()}] projects list exit code: {list_result.returncode}")
    if list_result.stdout:
        print(f"[{_ts()}] projects list stdout:\n{list_result.stdout}")
    if list_result.stderr:
        print(f"[{_ts()}] projects list stderr:\n{list_result.stderr}")

    existing_project_id = None
    try:
        projects = json.loads(list_result.stdout)
        repo_name = simics_project_dir.name  # "simics-project"
        for project in projects:
            if project.get("repo_name") == repo_name:
                existing_project_id = project.get("id")
                break
    except (json.JSONDecodeError, AttributeError, TypeError) as exc:
        print(f"[{_ts()}] Failed to parse projects list output: {exc}")

    if existing_project_id:
        print(
            f"[{_ts()}] Existing project found for {simics_project_dir.name!r}; "
            f"removing project_id={existing_project_id}"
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
        print(f"[{_ts()}] No existing project found for {simics_project_dir.name!r}")

    # ------------------------------------------------------------------
    # Step 1: Parse the repository
    # ------------------------------------------------------------------
    print(f"[{_ts()}] Step 1: Parsing repository {simics_project_dir}")
    parse_result = potpie_cli_runner(
        "parse", "repo", str(simics_project_dir), "--force"
    )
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
    print(f"[{_ts()}] projects list exit code: {list_result.returncode}")
    if list_result.stdout:
        print(f"[{_ts()}] projects list stdout:\n{list_result.stdout}")
    if list_result.stderr:
        print(f"[{_ts()}] projects list stderr:\n{list_result.stderr}")

    project_id = None
    try:
        projects = json.loads(list_result.stdout)
        repo_name = simics_project_dir.name   # "simics-project"
        for project in projects:
            if project["repo_name"] == repo_name:
                project_id = project["id"]
                break
    except (json.JSONDecodeError, KeyError) as exc:
        print(f"[{_ts()}] Failed to parse projects list output: {exc}")

    assert project_id, (
        f"Project should be registered after parsing (repo_name={simics_project_dir.name!r}).\n"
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
    print(f"[{_ts()}] Step 3: Checking {len(nodes_to_check)} nodes and {len(edges_to_check)} edges in Neo4j (uri={uri}, project_id={project_id})")
    checker  = Neo4jChecker(uri, user, password, project_id)

    try:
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

        # ------------------------------------------------------------------
        # Step 4: Verify register count via pydantic-deep nl-query
        # ------------------------------------------------------------------
        print(f"[{_ts()}] Step 4: Verifying register count via pydantic-deep nl-query")
        nl_query = f"use nl_query tool to get how many registers in graph"
        deep_timeout_seconds = 120
        deep_cmd = [str(_ROOT / ".venv/bin/pydantic-deep"), "--logfire", "run", nl_query, "--project-id", project_id, "-f", "json", "--lean"]
        print(f'[{_ts()}] Running command: {str(_ROOT / ".venv/bin/pydantic-deep")} --logfire run "{nl_query}" --project-id {project_id} -f json --lean')
        try:
            deep_result = subprocess.run(
                deep_cmd,
                capture_output=True,
                text=True,
                cwd=str(_ROOT),
                timeout=deep_timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            pytest.fail(
                f"pydantic-deep run timed out after {deep_timeout_seconds} seconds while "
                f"verifying register count for project {project_id}.\n"
                f"  query: {nl_query}\n"
                f"  partial stdout: {exc.stdout!r}\n"
                f"  partial stderr: {exc.stderr!r}"
            )
        print(f"[{_ts()}] pydantic-deep exit code: {deep_result.returncode}")
        if deep_result.stdout:
            print(f"[{_ts()}] pydantic-deep stdout:\n{deep_result.stdout}")
        if deep_result.stderr:
            print(f"[{_ts()}] pydantic-deep stderr:\n{deep_result.stderr}")
        assert deep_result.returncode == 0, (
            f"pydantic-deep run failed (exit {deep_result.returncode}):\n"
            f"{deep_result.stderr}"
        )

        assert "21 registers" in deep_result.stdout, (
            f"Expected string not found in pydantic-deep output.\n"
            f"  expected: 21 registers\n"
            f"  full stdout: {deep_result.stdout!r}"
        )
        print(f"[{_ts()}] Register count verified: project {project_id} contains 21 registers.")

    finally:
        checker.close()
        print(f"[{_ts()}] Cleaning up project {project_id}...")
        remove_result = potpie_cli_runner("projects", "remove", project_id, "-f", check=False)
        print(f"[{_ts()}] Cleanup done (exit {remove_result.returncode})")
        if remove_result.stderr:
            print(f"[{_ts()}] projects remove stderr:\n{remove_result.stderr}")
