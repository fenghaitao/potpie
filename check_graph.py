"""
check_graph.py  –  Parse a scip_dml.out file, then verify that every
definition and reference it describes exists in the Neo4j knowledge graph.

Usage
-----
    python check_graph.py scip_dml.out [--project-id <id>]
                                        [--uri bolt://localhost:7687]
                                        [--user neo4j]
                                        [--password <pw>]

Output
------
    Prints a summary of missing nodes / edges, or "All checks passed."
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from typing import List, Tuple

from dotenv import load_dotenv
from neo4j import GraphDatabase

load_dotenv()

# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------

Definition = Tuple[str, str]           # (type, name)
Reference  = Tuple[str, str, str]      # (edge_type, callee_name, caller_name)
FilePath   = str                       # raw path as it appears in the ── … ── header

# ---------------------------------------------------------------------------
# Edge-type mapping:  scip_dml.out reference token  →  Neo4j relationship type
# The raw token from the "[…]" bracket is uppercased by default; entries here
# override that default for tokens whose Neo4j name differs.
# ---------------------------------------------------------------------------
EDGE_TYPE_MAP: dict[str, str] = {
    "function_call": "REFERENCES",
    "implements":    "IMPLEMENTS",
    "contains":      "CONTAINS",
    "imports":       "IMPORTS",
}

# Node-type mapping:  scip_dml.out definition token  →  Neo4j node type
# Most tokens simply uppercase (bank→BANK, field→FIELD, …); entries here
# override that default for tokens whose Neo4j name differs.
# ---------------------------------------------------------------------------
NODE_TYPE_MAP: dict[str, str] = {
    "method":    "FUNCTION",
    "bank":      "BANK",
    "connect":   "CONNECT",
    "device":    "DEVICE",
    "event":     "EVENT",
    "field":     "FIELD",
    "interface": "INTERFACE",
    "port":      "PORT",
    "register":  "REGISTER",
    "template":  "TEMPLATE",
}


def _neo4j_edge_type(raw_type: str) -> str:
    return EDGE_TYPE_MAP.get(raw_type, raw_type.upper())


def _neo4j_node_type(raw_type: str) -> str:
    return NODE_TYPE_MAP.get(raw_type, raw_type.upper())


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

# Definition line:
#     [field        ] wdt.WatchdogRegisters.WDOGLOAD.WDOG_LOAD  (file:14-23)  parent=…
_DEF_RE = re.compile(
    r"^\s+\[(\w+)\s*\]\s+(\S+)\s+\("
)

# Reference line:
#     [contains     ] wdt.WatchdogRegisters.WDOGLOAD.WDOG_LOAD  (line 1)  caller='wdt.WatchdogRegisters.WDOGLOAD'
_REF_RE = re.compile(
    r"^\s+\[(\w+)\s*\]\s+(\S+)\s+\(line\s+\d+\)\s+caller='([^']+)'"
)

# File-separator line:  FILE: modules/wdt/wdt-registers.dml
_FILE_RE = re.compile(r"^FILE:\s+(.+)")

# Section header that distinguishes Definition vs Reference blocks
_SECTION_RE = re.compile(r"^\s+(Definitions|References)\s*\((\w+),\s*\d+\)\s*:")


def parse_scip_out(path: str) -> Tuple[List[FilePath], List[Definition], List[Reference]]:
    """Parse *path* (a scip_dml.out-style file) and return:
      - files:       list of file paths from ── … ── header lines
      - definitions: list of (type, name)
      - references:  list of (edge_type, callee_name, caller_name)
    """
    files:       List[FilePath]   = []
    definitions: List[Definition] = []
    references:  List[Reference]  = []

    in_definitions = False
    in_references  = False

    with open(path, encoding="utf-8") as fh:
        for line in fh:
            # Detect section header
            m = _SECTION_RE.match(line)
            if m:
                kind = m.group(1)
                in_definitions = kind == "Definitions"
                in_references  = kind == "References"
                continue

            # File-separator line – capture path and reset section state
            m = _FILE_RE.match(line)
            if m:
                files.append(m.group(1).strip())
                in_definitions = in_references = False
                continue

            if in_definitions:
                m = _DEF_RE.match(line)
                if m:
                    raw_type, name = m.group(1), m.group(2)
                    definitions.append((_neo4j_node_type(raw_type), name))

            elif in_references:
                m = _REF_RE.match(line)
                if m:
                    raw_type, callee, caller = m.group(1), m.group(2), m.group(3)
                    references.append((_neo4j_edge_type(raw_type), callee, caller))

    return files, definitions, references


# ---------------------------------------------------------------------------
# Neo4j checker
# ---------------------------------------------------------------------------

class Neo4jChecker:
    """Thin wrapper around the Neo4j driver for node/edge existence checks.

    The graph schema (from test_scip_dml.py):
      - Nodes have label NODE, property repoId, property type, property name.
      - Edges are typed relationships between NODE nodes scoped by repoId.
    """

    def __init__(
        self,
        uri: str,
        user: str,
        password: str,
        project_id: str,
    ) -> None:
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self.project_id = project_id

    def close(self) -> None:
        self._driver.close()

    def check_node(self, node_type: str, name: str) -> bool:
        """Return True if a NODE with .type==node_type and .name==name exists."""
        query = """
            MATCH (n:NODE {repoId: $project_id})
            WHERE n.type = $node_type
              AND n.name = $name
            RETURN count(n) AS cnt
        """
        with self._driver.session() as session:
            record = session.run(
                query,
                project_id=self.project_id,
                node_type=node_type,
                name=name,
            ).single()
            return bool(record and record["cnt"] > 0)

    def check_edge(
        self,
        edge_type: str,
        callee_name: str,
        caller_name: str,
    ) -> bool:
        """Return True if an edge  (caller)-[edge_type]->(callee)  exists.

        caller_name is the *source* node (the one that references),
        callee_name is the *target* node (the one being referenced).
        """
        query = f"""
            MATCH (src:NODE {{repoId: $project_id, name: $caller_name}})
                  -[r:{edge_type}]->
                  (tgt:NODE {{repoId: $project_id, name: $callee_name}})
            RETURN count(r) AS cnt
        """
        with self._driver.session() as session:
            record = session.run(
                query,
                project_id=self.project_id,
                caller_name=caller_name,
                callee_name=callee_name,
            ).single()
            return bool(record and record["cnt"] > 0)


# ---------------------------------------------------------------------------
# Check-and-report
# ---------------------------------------------------------------------------

def check_and_report(
    checker: Neo4jChecker,
    files: List[FilePath],
    definitions: List[Definition],
    references: List[Reference],
) -> int:
    """Walk *files*, *definitions* and *references*, query Neo4j for each, and
    print a report of missing items.  Returns the number of missing items."""

    missing: List[str] = []

    print(f"Checking {len(files)} files …")
    for filepath in files:
        basename = filepath.rsplit('/', 1)[-1]
        if not checker.check_node("FILE", basename):
            missing.append(f"  MISSING NODE  [FILE] {basename}  (from {filepath})")

    print(f"Checking {len(definitions)} definitions …")
    for node_type, name in definitions:
        if not checker.check_node(node_type, name):
            missing.append(f"  MISSING NODE  [{node_type}] {name}")

    print(f"Checking {len(references)} references …")
    for edge_type, callee, caller in references:
        if edge_type=="IMPORTS":
            callee=callee.rsplit('/', 1)[-1]
            caller=caller.rsplit('/', 1)[-1]
        if not checker.check_edge(edge_type, callee, caller):
            missing.append(
                f"  MISSING EDGE  ({caller})-[{edge_type}]->({callee})"
            )

    if missing:
        print(f"\n{'='*60}")
        print(f"FOUND {len(missing)} MISSING ITEM(S):")
        print("=" * 60)
        for m in missing:
            print(m)
    else:
        print("\nAll checks passed! No missing nodes or edges.")

    return len(missing)


# ---------------------------------------------------------------------------
# CLI entry-point
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Verify that a scip_dml.out file's nodes/edges exist in Neo4j."
    )
    p.add_argument("scip_out", help="Path to the scip_dml.out file")
    p.add_argument(
        "--project-id",
        default=os.environ.get("POTPIE_PROJECT_ID", ""),
        help="Neo4j repoId (default: $POTPIE_PROJECT_ID)",
    )
    p.add_argument(
        "--uri",
        default=os.environ.get("NEO4J_URI", "bolt://localhost:7687"),
        help="Neo4j bolt URI (default: $NEO4J_URI or bolt://localhost:7687)",
    )
    p.add_argument(
        "--user",
        default=os.environ.get("NEO4J_USERNAME", "neo4j"),
        help="Neo4j username (default: $NEO4J_USERNAME or neo4j)",
    )
    p.add_argument(
        "--password",
        default=os.environ.get("NEO4J_PASSWORD", ""),
        help="Neo4j password (default: $NEO4J_PASSWORD)",
    )
    p.add_argument(
        "--parse-only",
        action="store_true",
        help="Only parse and print definitions/references; skip Neo4j checks.",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)

    print(f"Parsing {args.scip_out} …")
    files, definitions, references = parse_scip_out(args.scip_out)
    print(f"  Found {len(files)} files, {len(definitions)} definitions, {len(references)} references.")

    if args.parse_only:
        print("\n--- Files ---")
        for f in files:
            print(f"  {f}  (basename: {os.path.basename(f)})")
        print("\n--- Definitions ---")
        for t, n in definitions:
            print(f"  [{t}] {n}")
        print("\n--- References ---")
        for et, callee, caller in references:
            print(f"  [{et}] {caller} -> {callee}")
        return

    if not args.project_id:
        print(
            "ERROR: --project-id (or $POTPIE_PROJECT_ID) is required for Neo4j checks.",
            file=sys.stderr,
        )
        sys.exit(1)

    checker = Neo4jChecker(args.uri, args.user, args.password, args.project_id)
    try:
        n_missing = check_and_report(checker, files, definitions, references)
    finally:
        checker.close()

    sys.exit(1 if n_missing else 0)


if __name__ == "__main__":
    main()
