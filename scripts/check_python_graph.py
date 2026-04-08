"""
Check Neo4j graph nodes/edges for Python files in a given directory.

Usage:
    python check_python_graph.py --path /path/to/python/files --root /repo/root

Neo4j connection settings are read from the .env file in the repo root
(NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD).
"""
import argparse
import ast
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
except ImportError:
    pass  # python-dotenv not installed; rely on variables already in the environment

from neo4j import GraphDatabase

ap = argparse.ArgumentParser()
ap.add_argument("--path", required=True, help="Directory containing Python files to check")
ap.add_argument("--root", required=True, help="Repo root")
args = ap.parse_args()

NEO4J_URI  = os.environ.get("NEO4J_URI",      "bolt://127.0.0.1:7687")
NEO4J_USER = os.environ.get("NEO4J_USERNAME",  "neo4j")
NEO4J_PASS = os.environ.get("NEO4J_PASSWORD",  "mysecretpassword")

REPO_ROOT = args.root
TARGET_DIR = args.path

driver = GraphDatabase.driver(NEO4J_URI, auth=(NEO4J_USER, NEO4J_PASS))

def query(cypher, **params):
    with driver.session() as s:
        return list(s.run(cypher, **params))

def check_node(label, name):
    r = query(f"MATCH (n:{label} {{name: $name}}) RETURN n", name=name)
    return len(r) > 0

def check_edge(label, from_name, to_name, from_label, to_label):
    r = query(
        f"MATCH (a:{from_label} {{name: $a}})-[:{label}]->(b:{to_label} {{name: $b}}) RETURN a",
        a=from_name, b=to_name
    )
    return len(r) > 0

def get_namespace(rel_path):
    parts = rel_path.replace(os.sep, "/")
    return parts.removesuffix(".py").replace("/", ".")

issues = []

for dirpath, _, filenames in os.walk(TARGET_DIR):
    for fname in sorted(filenames):
        if not fname.endswith(".py"):
            continue
        full_path = os.path.join(dirpath, fname)
        rel_path = os.path.relpath(full_path, REPO_ROOT)
        namespace = get_namespace(rel_path)

        if not check_node("FILE", fname):
            issues.append(f"MISSING FILE node: {rel_path}")
            continue

        print("=" * 10 + str(rel_path) + "=" * 10)
        try:
            with open(full_path) as f:
                tree = ast.parse(f.read(), filename=full_path)
        except SyntaxError as e:
            issues.append(f"SYNTAX ERROR in {rel_path}: {e}")
            continue

        def check_body(body, prefix):
            for node in body:
                if isinstance(node, ast.ClassDef):
                    class_name = f"{prefix}.{node.name}"
                    if not check_node("CLASS", class_name):
                        issues.append(f"MISSING CLASS node: {class_name}")

                    for base in node.bases:
                        if isinstance(base, ast.Name):
                            base_name = base.id
                        elif isinstance(base, ast.Attribute):
                            base_name = base.attr
                        else:
                            continue
                        r = query(
                            "MATCH (b:CLASS) WHERE b.name ENDS WITH $suffix RETURN b.name LIMIT 1",
                            suffix=f".{base_name}"
                        )
                        if not r:
                            r = query("MATCH (b:CLASS {name: $n}) RETURN b.name", n=base_name)
                        if r:
                            parent_node_name = r[0]["b.name"]
                            if not check_edge("EXTENDS", class_name, parent_node_name, "CLASS", "CLASS"):
                                issues.append(f"MISSING EXTENDS edge: {class_name} -> {parent_node_name}")

                    check_body(node.body, class_name)

                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    func_name = f"{prefix}.{node.name}"
                    if not check_node("FUNCTION", func_name):
                        issues.append(f"MISSING FUNCTION node: {func_name}")
                    if prefix != namespace:  # has a class parent
                        if not check_edge("CONTAINS", prefix, func_name, "CLASS", "FUNCTION"):
                            issues.append(f"MISSING CONTAINS edge: {prefix} -> {func_name}")

        check_body(tree.body, namespace)

driver.close()

if issues:
    print(f"\n{'=' * 60}")
    print(f"FOUND {len(issues)} ISSUES:")
    print('=' * 60)
    for i in issues:
        print(i)
else:
    print("All checks passed! No missing nodes or edges.")
