#!/usr/bin/env python3
"""
Check if DML objects parsed from .dml files are present in the Neo4j code-graph.

Usage:
    python check_dml_graph.py --port 7687 --path /path/to/dml/files --device cbb-punit-wb-m4
"""
import argparse
import sys
from pathlib import Path

from tree_sitter import Language, Parser
from tree_sitter_dml import _binding as tree_sitter_dml
from neo4j import GraphDatabase

# ---------------------------------------------------------------------------
# DML parsing
# ---------------------------------------------------------------------------

OBJECT_TYPES = {"template", "port", "connect", "event", "method", "bank", "register", "field"}

_dml_lang = Language(tree_sitter_dml.language())
_parser = Parser(_dml_lang)


def _get_name(node, src: bytes) -> str | None:
    """Return the first identifier child's text (the object name)."""
    for child in node.children:
        if child.type == "identifier":
            return src[child.start_byte:child.end_byte].decode()
    # method uses a named field 'name'
    name_node = node.child_by_field_name("name")
    if name_node:
        return src[name_node.start_byte:name_node.end_byte].decode()
    return None


def _walk(node, src: bytes, parent_prefix: str, results: list):
    """Recursively walk the tree and collect (type, qualified_name, parent_prefix) tuples."""
    ntype = node.type
    if ntype in OBJECT_TYPES:
        name = _get_name(node, src)
        if name:
            qualified = f"{parent_prefix}.{name}" if parent_prefix else name
            results.append((ntype, qualified, parent_prefix))
            # recurse into object_spec children with updated prefix
            for child in node.children:
                if child.type == "object_spec":
                    for grandchild in child.children:
                        _walk(grandchild, src, qualified, results)
            return  # don't double-recurse
    for child in node.children:
        _walk(child, src, parent_prefix, results)


def parse_dml(path: Path) -> list[tuple[str, str, str]]:
    """Return list of (obj_type, qualified_name, parent_qualified_name)."""
    src = path.read_bytes()
    tree = _parser.parse(src)
    results = []
    _walk(tree.root_node, src, "", results)
    return results


# ---------------------------------------------------------------------------
# Neo4j helpers
# ---------------------------------------------------------------------------

def make_driver(port: int):
    return GraphDatabase.driver(f"bolt://127.0.0.1:{port}", auth=("neo4j", "mysecretpassword"))


def query(driver, cypher: str, **params):
    with driver.session() as s:
        return list(s.run(cypher, **params))


def node_exists(driver, obj_type: str, name: str) -> bool:
    """Match NODE with type=OBJ_TYPE whose name ends with the object name."""
    if obj_type.upper() == "METHOD":
        obj_type = "FUNCTION"
    r = query(driver,
              "MATCH (n:NODE {type: $t}) WHERE n.name ENDS WITH $suffix RETURN n LIMIT 1",
              t=obj_type.upper(), suffix=name)
    return bool(r)


def contains_edge_exists(driver, parent_type: str, parent_name: str,
                         child_type: str, child_name: str) -> bool:
    parent_type="FUNCTION" if parent_type.upper() == "METHOD" else parent_type
    child_type="FUNCTION" if child_type.upper() == "METHOD" else child_type
    r = query(driver,
              """MATCH (a:NODE {type: $pt})-[:CONTAINS]->(b:NODE {type: $ct})
                 WHERE a.name ENDS WITH $pn AND b.name ENDS WITH $cn
                 RETURN a LIMIT 1""",
              pt=parent_type.upper(), pn=parent_name,
              ct=child_type.upper(), cn=child_name)
    return bool(r)


def device_node_exists(driver, device: str) -> bool:
    r = query(driver,
              "MATCH (n:NODE {type: 'DEVICE'}) WHERE n.name ENDS WITH $d RETURN n LIMIT 1",
              d=device)
    return bool(r)


def device_contains_edge_exists(driver, device: str, child_type: str, child_name: str) -> bool:
    r = query(driver,
              """MATCH (d:NODE {type: 'DEVICE'})-[:CONTAINS]->(c:NODE {type: $ct})
                 WHERE d.name ENDS WITH $dn AND c.name ENDS WITH $cn
                 RETURN d LIMIT 1""",
              dn=device, ct=child_type.upper(), cn=child_name)
    return bool(r)


# ---------------------------------------------------------------------------
# Main check logic
# ---------------------------------------------------------------------------

TOP_LEVEL_TYPES = {"bank", "port", "connect", "event"}  # Step 4: DEVICE CONTAINS these


def check_file(driver, dml_path: Path, device: str, issues: list):
    objects = parse_dml(dml_path)
    if not objects:
        return

    for obj_type, qname, parent_qname in objects:
        # Step 1/2: check node exists
        if not node_exists(driver, obj_type, qname):
            issues.append(f"MISSING {obj_type.upper()} node: {qname}  [{dml_path}]")

        # Step 2: check CONTAINS edge from parent
        if parent_qname:
            parent_type = next(
                (t for t, n, _ in objects if n == parent_qname), None
            )
            if parent_type and not contains_edge_exists(driver, parent_type, parent_qname, obj_type, qname):
                issues.append(
                    f"MISSING CONTAINS edge: {parent_type.upper()}({parent_qname}) "
                    f"--> {obj_type.upper()}({qname})  [{dml_path}]"
                )

        # Step 4: DEVICE CONTAINS top-level bank/port/connect/event
        if obj_type in TOP_LEVEL_TYPES and not parent_qname:
            if not device_contains_edge_exists(driver, device, obj_type, qname):
                issues.append(
                    f"MISSING CONTAINS edge: DEVICE({device}) --> {obj_type.upper()}({qname})  [{dml_path}]"
                )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7687, help="Neo4j bolt port")
    ap.add_argument("--path", required=True, help="Directory containing .dml files")
    ap.add_argument("--device", default="cbb-punit-wb-m4", help="Device name in Neo4j")
    args = ap.parse_args()

    dml_root = Path(args.path)
    if not dml_root.exists():
        print(f"Error: path not found: {dml_root}")
        sys.exit(1)

    driver = make_driver(args.port)
    issues = []

    # Step 3: check DEVICE node
    if not device_node_exists(driver, args.device):
        issues.append(f"MISSING DEVICE node: {args.device}")

    dml_files = sorted(dml_root.rglob("*.dml"))
    print(f"Checking {len(dml_files)} .dml files under {dml_root} ...")

    for dml_file in dml_files:
        check_file(driver, dml_file, args.device, issues)

    driver.close()

    if issues:
        print(f"\nFOUND {len(issues)} ISSUES:")
        for i in issues:
            print(" ", i)
    else:
        print("All checks passed!")


if __name__ == "__main__":
    main()
