"""Unit tests for code graph construction improvements.

Covers three relationship types:
  - CONTAINS   (file → symbol, class → member method)
  - EXTENDS    (subclass → base class)
  - IMPORTS    (source file → target file when a cross-file reference exists)

Also covers scip_python helpers:
  - short_name()  — symbol descriptor parsing including nested classes

All tests are fully isolated: no database, Redis, or Neo4j required.
"""

from __future__ import annotations

import asyncio
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import networkx as nx
import pytest

# ---------------------------------------------------------------------------
# Make scip/ directory importable so we can test scip_python helpers directly.
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "scip"))

# scip_python imports scip_pb2 which requires the generated protobuf file; skip
# the module-level tests gracefully if the file is absent.
try:
    from scip_python import short_name as _short_name
    _SCIP_PYTHON_AVAILABLE = True
except Exception:
    _SCIP_PYTHON_AVAILABLE = False

# ---------------------------------------------------------------------------
# Minimal stub for ParseHelper / get_db so RepoMap can be imported without a
# live database connection.
# ---------------------------------------------------------------------------

_parse_helper_stub = MagicMock()
_get_db_stub = MagicMock(return_value=iter([MagicMock()]))

# We must patch *before* the module is first imported.
with (
    patch("app.core.database.get_db", _get_db_stub),
    patch(
        "app.modules.parsing.graph_construction.parsing_helper.ParseHelper",
        return_value=_parse_helper_stub,
    ),
):
    from app.modules.parsing.graph_construction.parsing_repomap import RepoMap, Tag

# ---------------------------------------------------------------------------
# Record factories — mimic scip_python.SymbolLocation / Relationship
# ---------------------------------------------------------------------------

def make_definition(
    *,
    name: str = "symbol",
    kind: str = "function",  # becomes tag.type → node_type
    line: int = 0,
    end_line: int = 0,
) -> types.SimpleNamespace:
    """Create a SymbolLocation-like record (mimics scip_python.SymbolLocation).

    Fields match what _scip_tags_for_python reads:
      defn.symbol  → tag.name
      defn.kind    → tag.type
      defn.line    → tag.line
      defn.end_line → tag.end_line
    """
    return types.SimpleNamespace(symbol=name, kind=kind, line=line, end_line=end_line)


def make_reference(
    *,
    source: str = "source_symbol",   # refn.source → tag.source (the caller / owner)
    target: str = "target_symbol",   # refn.target → tag.name  (the callee / referenced)
    kind: str = "function_call",     # refn.kind   → tag.type  → mapped via _REL_KIND_TO_EDGE_TYPE
    line: int = 0,
    end_line: int = 0,
) -> types.SimpleNamespace:
    """Create a Relationship-like record (mimics scip_python.Relationship).

    Fields match what _scip_tags_for_python reads:
      refn.target  → tag.name   (target symbol / file)
      refn.source  → tag.source (source symbol / file)
      refn.kind    → tag.type
    """
    return types.SimpleNamespace(
        source=source, target=target, kind=kind, line=line, end_line=end_line
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_repo_map() -> RepoMap:
    """Create a RepoMap instance with minimal stubs."""
    io_stub = MagicMock()
    io_stub.read_text.return_value = ""

    with (
        patch("app.core.database.get_db", _get_db_stub),
        patch(
            "app.modules.parsing.graph_construction.parsing_repomap.ParseHelper",
            return_value=_parse_helper_stub,
        ),
    ):
        rm = RepoMap.__new__(RepoMap)
        rm.io = io_stub
        rm.verbose = False
        rm.root = "/repo"
        rm.max_map_tokens = 1024
        rm.map_mul_no_files = 8
        rm.max_context_window = None
        rm.repo_content_prefix = None
        rm.parse_helper = MagicMock()
        rm.parse_helper.is_text_file.return_value = True
        rm.python_docs = {}
        rm.dml_docs = {}
        rm._scip_repo_dir = None
        rm._scip_repo_mtime = None
        rm._scip_dml_repo_dir = None
        rm._scip_dml_repo_mtime = {}
        rm.cpp_docs = {}
        rm._scip_cpp_repo_dir = None
        rm._scip_cpp_repo_mtime = None
        rm.tree_cache = {}
    return rm


# ===========================================================================
# create_graph() test runner
# ===========================================================================

_IGNORE_SPEC_PATH = "app.modules.code_provider.ignore_spec.load_ignore_spec"


def _run_create_graph(
    definitions: dict[str, list],
    references: dict[str, list],
    file_texts: dict[str, str] | None = None,
):
    """Run RepoMap.create_graph on a virtual repo described by SCIP-style records.

    Parameters
    ----------
    definitions : { rel_path: [make_definition(), ...] }
        Symbol definitions per file, mimicking scip_python.DocumentRecord.definitions.
    references : { rel_path: [make_reference(), ...] }
        Relationships per file, mimicking scip_python.DocumentRecord.references.
    file_texts : { rel_path: str }, optional
        Raw source text used for node text extraction (can be empty).

    The runner sets ``python_docs`` to a non-empty sentinel dict so that
    ``create_graph`` enables SCIP mode (``using_scip = True``) for .py files,
    and installs a ``fake_get_tags`` that converts the definition/reference
    records to Tag namedtuples exactly as ``_scip_tags_for_python`` would.

    In SCIP mode all symbol node names equal ``tag.name`` (the bare symbol
    string), while file nodes keep their relative path as the node key.
    """
    repo_dir = "/repo"
    rm = _make_repo_map()

    # Enable SCIP mode for .py files (using_scip = _SCIP_AVAILABLE and bool(python_docs))
    rm.python_docs = {"_fake_": True}

    all_files = set(definitions) | set(references)
    abs_file_map = {os.path.join(repo_dir, rel): rel for rel in all_files}

    def fake_walk(root, **kwargs):
        by_dir: dict[str, list[str]] = {}
        for abs_path in abs_file_map:
            d = os.path.dirname(abs_path)
            by_dir.setdefault(d, []).append(os.path.basename(abs_path))
        for directory, files in by_dir.items():
            yield directory, [], files

    rm.parse_helper.is_text_file.return_value = True

    def fake_get_tags(fname, rel_fname):
        """Mimic get_tags() → _scip_tags_for_python(): convert records to Tags."""
        code = (file_texts or {}).get(rel_fname, "")
        file_lines = code.splitlines()
        tags = []

        for defn in definitions.get(rel_fname, []):
            end_line = defn.end_line if defn.end_line >= defn.line else defn.line
            node_text = "\n".join(file_lines[defn.line: end_line + 1]) if file_lines else ""
            tags.append(Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=defn.symbol,
                source=None,
                kind="def",
                line=defn.line,
                end_line=end_line,
                type=defn.kind,
                text=node_text,
            ))

        for refn in references.get(rel_fname, []):
            tags.append(Tag(
                rel_fname=rel_fname,
                fname=fname,
                name=refn.target,
                source=refn.source,
                kind="ref",
                line=refn.line,
                end_line=refn.end_line if refn.end_line >= 0 else refn.line,
                type=refn.kind,
                text="",
            ))

        return tags

    def fake_read_text(path):
        rel = os.path.relpath(path, repo_dir)
        return (file_texts or {}).get(rel, "")

    rm.get_tags = fake_get_tags
    rm.get_mtime = lambda fname: 1.0
    rm.io.read_text.side_effect = fake_read_text
    # Keep SCIP mode deterministic for virtual repos: avoid real indexer side-effects.
    rm._run_scip_indexing = lambda *args, **kwargs: None

    with (
        patch("os.walk", side_effect=fake_walk),
        patch(_IGNORE_SPEC_PATH, return_value=None),
    ):
        return asyncio.run(rm.create_graph(repo_dir))


# ===========================================================================
# 1. Tests for create_relationship() — static helper
# ===========================================================================

class TestCreateRelationship:
    """Tests for the create_relationship static helper."""

    def _graph_with_nodes(self, *nodes_and_types):
        """Build a MultiDiGraph whose nodes carry a 'type' attribute."""
        G = nx.MultiDiGraph()
        for name, ntype in nodes_and_types:
            G.add_node(name, type=ntype)
        return G

    # ------------------------------------------------------------------
    # CONTAINS
    # ------------------------------------------------------------------

    def test_contains_file_to_func_handled_by_create_relationship(self):
        """create_relationship now handles CONTAINS and returns True."""
        G = self._graph_with_nodes(
            ("src/a.py", "FILE"),
            ("src/a.py:MyFunc", "FUNCTION"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G, "src/a.py", "src/a.py:MyFunc", "CONTAINS", seen
        )
        assert result is True
        edge_data = [d for _, _, d in G.edges(data=True)]
        assert any(d["type"] == "CONTAINS" for d in edge_data)

    def test_contains_class_to_method_handled_by_create_relationship(self):
        """create_relationship handles CONTAINS for class → method edges."""
        G = self._graph_with_nodes(
            ("src/a.py:MyClass", "CLASS"),
            ("src/a.py:MyClass.my_method", "FUNCTION"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G,
            "src/a.py:MyClass",
            "src/a.py:MyClass.my_method",
            "CONTAINS",
            seen,
        )
        assert result is True
        edge_data = [d for _, _, d in G.edges(data=True)]
        assert any(d["type"] == "CONTAINS" for d in edge_data)

    # ------------------------------------------------------------------
    # EXTENDS
    # ------------------------------------------------------------------

    def test_extends_added_between_classes(self):
        G = self._graph_with_nodes(
            ("src/a.py:Child", "CLASS"),
            ("src/b.py:Parent", "CLASS"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G,
            "src/a.py:Child",
            "src/b.py:Parent",
            "EXTENDS",
            seen,
            {"indent": "Parent"},
        )
        assert result is True
        edge_data = [d for _, _, d in G.edges(data=True)]
        assert any(d["type"] == "EXTENDS" for d in edge_data)

    def test_extends_self_loop_rejected(self):
        G = self._graph_with_nodes(("src/a.py:MyClass", "CLASS"))
        seen = set()
        result = RepoMap.create_relationship(
            G,
            "src/a.py:MyClass",
            "src/a.py:MyClass",
            "EXTENDS",
            seen,
        )
        assert result is False
        assert len(list(G.edges())) == 0

    def test_extends_duplicate_rejected(self):
        G = self._graph_with_nodes(
            ("src/a.py:Child", "CLASS"),
            ("src/b.py:Parent", "CLASS"),
        )
        seen = set()
        RepoMap.create_relationship(G, "src/a.py:Child", "src/b.py:Parent", "EXTENDS", seen)
        # Second call with same edge should be rejected
        result = RepoMap.create_relationship(
            G, "src/a.py:Child", "src/b.py:Parent", "EXTENDS", seen
        )
        assert result is False
        assert len(list(G.edges())) == 1  # only the first edge

    def test_extends_reverse_duplicate_rejected(self):
        """Reverse direction also counts as a duplicate to prevent bidirectional EXTENDS."""
        G = self._graph_with_nodes(
            ("src/a.py:Child", "CLASS"),
            ("src/b.py:Parent", "CLASS"),
        )
        seen = set()
        RepoMap.create_relationship(G, "src/a.py:Child", "src/b.py:Parent", "EXTENDS", seen)
        result = RepoMap.create_relationship(
            G, "src/b.py:Parent", "src/a.py:Child", "EXTENDS", seen
        )
        assert result is False

    # ------------------------------------------------------------------
    # IMPORTS
    # ------------------------------------------------------------------

    def test_imports_added_between_files(self):
        G = self._graph_with_nodes(
            ("src/a.py", "FILE"),
            ("src/b.py", "FILE"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G,
            "src/a.py",
            "src/b.py",
            "IMPORTS",
            seen,
            {"ident": "helper_func", "ref_line": 3, "end_ref_line": 3},
        )
        assert result is True
        edge_data = [d for _, _, d in G.edges(data=True)]
        assert any(d["type"] == "IMPORTS" for d in edge_data)

    def test_imports_self_loop_rejected(self):
        G = self._graph_with_nodes(("src/a.py", "FILE"))
        seen = set()
        result = RepoMap.create_relationship(
            G, "src/a.py", "src/a.py", "IMPORTS", seen
        )
        assert result is False

    def test_imports_duplicate_rejected(self):
        G = self._graph_with_nodes(
            ("src/a.py", "FILE"),
            ("src/b.py", "FILE"),
        )
        seen = set()
        RepoMap.create_relationship(G, "src/a.py", "src/b.py", "IMPORTS", seen)
        result = RepoMap.create_relationship(G, "src/a.py", "src/b.py", "IMPORTS", seen)
        assert result is False
        assert len(list(G.edges())) == 1

    # ------------------------------------------------------------------
    # REFERENCES direction validation (pre-existing behaviour, sanity-check)
    # ------------------------------------------------------------------

    def test_references_function_to_function_accepted(self):
        G = self._graph_with_nodes(
            ("src/a.py:caller", "FUNCTION"),
            ("src/b.py:callee", "FUNCTION"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G, "src/a.py:caller", "src/b.py:callee", "REFERENCES", seen
        )
        assert result is True

    def test_references_invalid_direction_rejected(self):
        """FILE → FILE REFERENCES should be rejected (not a valid direction)."""
        G = self._graph_with_nodes(
            ("src/a.py", "FILE"),
            ("src/b.py", "FILE"),
        )
        seen = set()
        result = RepoMap.create_relationship(
            G, "src/a.py", "src/b.py", "REFERENCES", seen
        )
        assert result is False


# ===========================================================================
# 2. Tests for create_graph() — integration-style unit tests
#
# Node-naming convention in SCIP mode (python_docs non-empty):
#   - FILE nodes  : relative path  e.g. "src/module.py"
#   - Symbol nodes: tag.name       e.g. "Animal", "Animal.speak"
#
# class→method CONTAINS edges come from explicit make_reference(kind="contains")
# because class_node_name is not set in the SCIP code path.
# ===========================================================================

class TestCreateGraphContains:
    """create_graph should emit CONTAINS edges: class → member method."""

    def test_class_to_method_contains_edge(self):
        """Explicit contains ref creates a CONTAINS edge from class to method."""
        file_rel = "src/animals.py"
        defs = {
            file_rel: [
                make_definition(name="Animal", kind="class", line=0, end_line=10),
                make_definition(name="Animal.speak", kind="method", line=2, end_line=5),
            ]
        }
        refs = {
            file_rel: [
                # SCIP "contains" relationship: Animal owns Animal.speak
                make_reference(source="Animal", target="Animal.speak",
                               kind="contains", line=2, end_line=5),
            ]
        }
        G = _run_create_graph(defs, refs)

        class_node = "Animal"
        method_node = "Animal.speak"

        assert G.has_node(class_node), "CLASS node must exist"
        assert G.has_node(method_node), "method node must exist"

        edge_types = {d["type"] for _, _, d in G.edges(data=True)}
        assert "CONTAINS" in edge_types

        # Specifically verify class → method CONTAINS edge
        contains_edges = [
            (u, v)
            for u, v, d in G.edges(data=True)
            if d.get("type") == "CONTAINS" and u == class_node and v == method_node
        ]
        assert len(contains_edges) == 1, (
            f"Expected exactly one CONTAINS edge {class_node!r} → {method_node!r}, "
            f"got {contains_edges}"
        )

    def test_multiple_methods_each_get_contains_edge(self):
        file_rel = "src/shapes.py"
        defs = {
            file_rel: [
                make_definition(name="Shape", kind="class", line=0, end_line=20),
                make_definition(name="area", kind="method", line=2, end_line=5),
                make_definition(name="perimeter", kind="method", line=7, end_line=10),
            ]
        }
        refs = {
            file_rel: [
                make_reference(source="Shape", target="area",
                               kind="contains", line=2, end_line=5),
                make_reference(source="Shape", target="perimeter",
                               kind="contains", line=7, end_line=10),
            ]
        }
        G = _run_create_graph(defs, refs)

        class_node = "Shape"
        for method in ("area", "perimeter"):
            contains = [
                (u, v) for u, v, d in G.edges(data=True)
                if d.get("type") == "CONTAINS" and u == class_node and v == method
            ]
            assert len(contains) == 1, f"Missing CONTAINS edge to {method!r}"

    def test_top_level_function_has_no_class_contains_from_class(self):
        """A function defined outside any class should NOT get a class CONTAINS edge."""
        file_rel = "src/utils.py"
        defs = {
            file_rel: [
                make_definition(name="helper", kind="function", line=0, end_line=5),
            ]
        }
        G = _run_create_graph(defs, {})

        # File → function CONTAINS is expected (always added for any def node)
        file_to_func = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "CONTAINS" and u == file_rel
        ]
        assert len(file_to_func) == 1

        # No class node should exist
        class_nodes = [n for n, d in G.nodes(data=True) if d.get("type") == "CLASS"]
        assert class_nodes == []

    def test_method_outside_class_scope_not_attributed_to_class(self):
        """A function whose line exceeds the class end_line must not get
        a CONTAINS edge from that class (no explicit contains ref exists)."""
        file_rel = "src/mixed.py"
        defs = {
            file_rel: [
                # Class occupies lines 0–5
                make_definition(name="Foo", kind="class", line=0, end_line=5),
                # Function at line 10 is OUTSIDE the class scope
                make_definition(name="standalone", kind="function", line=10, end_line=12),
            ]
        }
        # No contains ref for standalone → no class CONTAINS edge
        G = _run_create_graph(defs, {})

        class_node = "Foo"
        standalone_node = "standalone"
        assert G.has_node(standalone_node), "standalone function node must exist"

        # No CONTAINS from class to standalone
        bad_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "CONTAINS" and u == class_node and v == standalone_node
        ]
        assert bad_edges == []


class TestCreateGraphExtends:
    """create_graph should emit EXTENDS edges: subclass → base class."""

    def test_extends_same_file(self):
        file_rel = "src/animals.py"
        defs = {
            file_rel: [
                make_definition(name="Animal", kind="class", line=0, end_line=5),
                make_definition(name="Dog", kind="class", line=7, end_line=15),
            ]
        }
        refs = {
            file_rel: [
                # Dog extends Animal; source="Dog" is the subclass
                make_reference(source="Dog", target="Animal",
                               kind="extends", line=7, end_line=7),
            ]
        }
        G = _run_create_graph(defs, refs)

        base_node = "Animal"
        sub_node = "Dog"
        assert G.has_node(base_node)
        assert G.has_node(sub_node)

        extends_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "EXTENDS" and u == sub_node and v == base_node
        ]
        assert len(extends_edges) == 1, (
            f"Expected EXTENDS {sub_node!r} → {base_node!r}, got {extends_edges}"
        )

    def test_extends_cross_file(self):
        base_rel = "src/base.py"
        sub_rel = "src/derived.py"
        defs = {
            base_rel: [
                make_definition(name="Base", kind="class", line=0, end_line=10),
            ],
            sub_rel: [
                make_definition(name="Derived", kind="class", line=0, end_line=8),
            ],
        }
        refs = {
            sub_rel: [
                make_reference(source="Derived", target="Base",
                               kind="extends", line=0, end_line=0),
            ],
        }
        G = _run_create_graph(defs, refs)

        base_node = "Base"
        sub_node = "Derived"
        extends_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "EXTENDS" and u == sub_node and v == base_node
        ]
        assert len(extends_edges) == 1

    def test_no_extends_when_base_undefined(self):
        """If the base class is not defined in the graph, no EXTENDS edge is created."""
        file_rel = "src/orphan.py"
        defs = {
            file_rel: [
                make_definition(name="Orphan", kind="class", line=0, end_line=5),
            ]
        }
        refs = {
            file_rel: [
                # Extends ref for an undefined base — should produce no EXTENDS edge
                make_reference(source="Orphan", target="UnknownBase",
                               kind="extends", line=0, end_line=0),
            ]
        }
        G = _run_create_graph(defs, refs)

        extends_edges = [
            (u, v) for u, v, d in G.edges(data=True) if d.get("type") == "EXTENDS"
        ]
        assert extends_edges == []

    def test_extends_edge_created_between_classes(self):
        """When A EXTENDS B, the EXTENDS edge is correctly created."""
        file_rel = "src/hierarchy.py"
        defs = {
            file_rel: [
                make_definition(name="Base", kind="class", line=0, end_line=5),
                make_definition(name="Child", kind="class", line=7, end_line=15),
            ]
        }
        refs = {
            file_rel: [
                make_reference(source="Child", target="Base",
                               kind="extends", line=7, end_line=7),
            ]
        }
        G = _run_create_graph(defs, refs)

        child_node = "Child"
        base_node = "Base"
        extends_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "EXTENDS" and u == child_node and v == base_node
        ]
        assert len(extends_edges) == 1, (
            f"Expected exactly one EXTENDS edge {child_node!r} → {base_node!r}"
        )


class TestCreateGraphImports:
    """create_graph should emit IMPORTS edges: file_a → file_b when file_a
    references a symbol defined in file_b."""

    def test_imports_edge_created_for_cross_file_reference(self):
        file_a = "src/consumer.py"
        file_b = "src/provider.py"
        defs = {
            file_b: [
                make_definition(name="helper", kind="function", line=0, end_line=5),
            ],
            file_a: [
                make_definition(name="main", kind="function", line=0, end_line=10),
            ],
        }
        refs = {
            file_a: [
                # main calls helper (cross-file)
                make_reference(source="main", target="helper",
                               kind="function_call", line=5, end_line=5),
            ],
        }
        G = _run_create_graph(defs, refs)

        assert G.has_node(file_a), f"FILE node {file_a!r} must exist"
        assert G.has_node(file_b), f"FILE node {file_b!r} must exist"

        imports_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "IMPORTS" and u == file_a and v == file_b
        ]
        assert len(imports_edges) >= 1, (
            f"Expected IMPORTS {file_a!r} → {file_b!r}, found {imports_edges}"
        )

    def test_no_imports_for_same_file_reference(self):
        """References within the same file must NOT produce IMPORTS edges."""
        file_rel = "src/self_contained.py"
        defs = {
            file_rel: [
                make_definition(name="util", kind="function", line=0, end_line=5),
                make_definition(name="run", kind="function", line=7, end_line=12),
            ],
        }
        refs = {
            file_rel: [
                # run calls util — same file
                make_reference(source="run", target="util",
                               kind="function_call", line=9, end_line=9),
            ],
        }
        G = _run_create_graph(defs, refs)

        imports_edges = [
            (u, v) for u, v, d in G.edges(data=True) if d.get("type") == "IMPORTS"
        ]
        assert imports_edges == [], (
            f"Self-file references must not create IMPORTS edges, got {imports_edges}"
        )

    def test_imports_edge_not_duplicated(self):
        """Multiple references from file_a to symbols in file_b should produce
        only one IMPORTS edge between the two file nodes."""
        file_a = "src/client.py"
        file_b = "src/library.py"
        defs = {
            file_b: [
                make_definition(name="foo", kind="function", line=0, end_line=3),
                make_definition(name="bar", kind="function", line=5, end_line=8),
            ],
            file_a: [
                make_definition(name="main", kind="function", line=0, end_line=10),
            ],
        }
        refs = {
            file_a: [
                make_reference(source="main", target="foo",
                               kind="function_call", line=3, end_line=3),
                make_reference(source="main", target="bar",
                               kind="function_call", line=4, end_line=4),
            ],
        }
        G = _run_create_graph(defs, refs)

        imports_edges = [
            (u, v) for u, v, d in G.edges(data=True)
            if d.get("type") == "IMPORTS" and u == file_a and v == file_b
        ]
        # seen_relationships deduplication should prevent more than one IMPORTS edge.
        assert len(imports_edges) == 1, (
            f"Expected exactly 1 IMPORTS edge, got {len(imports_edges)}: {imports_edges}"
        )

    def test_imports_direction_is_consumer_to_provider(self):
        """The IMPORTS edge must go from the file that uses the symbol (consumer)
        to the file that defines it (provider), not the other way around."""
        consumer = "src/consumer.py"
        provider = "src/provider.py"
        defs = {
            provider: [
                make_definition(name="api_call", kind="function", line=0, end_line=5),
            ],
            consumer: [
                make_definition(name="run", kind="function", line=0, end_line=10),
            ],
        }
        refs = {
            consumer: [
                make_reference(source="run", target="api_call",
                               kind="function_call", line=5, end_line=5),
            ],
        }
        G = _run_create_graph(defs, refs)

        imports_edges = [(u, v) for u, v, d in G.edges(data=True)
                         if d.get("type") == "IMPORTS"]
        assert (consumer, provider) in imports_edges, (
            "IMPORTS must point FROM consumer TO provider"
        )
        # Reverse direction must NOT exist
        assert (provider, consumer) not in imports_edges, (
            "IMPORTS must not point FROM provider TO consumer"
        )


# ===========================================================================
# 3. Combined / edge-case tests
# ===========================================================================

class TestCreateGraphCombined:
    """Smoke tests combining multiple relationship types in one graph."""

    def test_all_three_relationship_types_present(self):
        """
        Repo layout:
          base.py    → defines BaseClass
          derived.py → defines DerivedClass(BaseClass) with method process()
                       DerivedClass contains process
                       DerivedClass extends BaseClass
                       DerivedClass references BaseClass (triggers IMPORTS)

        Expected edges (SCIP mode — node names are bare symbols):
          - base.py    CONTAINS BaseClass
          - derived.py CONTAINS DerivedClass
          - derived.py CONTAINS process
          - DerivedClass CONTAINS process
          - DerivedClass EXTENDS BaseClass
          - derived.py  IMPORTS base.py
        """
        base_rel = "src/base.py"
        derived_rel = "src/derived.py"
        defs = {
            base_rel: [
                make_definition(name="BaseClass", kind="class", line=0, end_line=10),
            ],
            derived_rel: [
                make_definition(name="DerivedClass", kind="class", line=0, end_line=20),
                make_definition(name="process", kind="method", line=5, end_line=10),
            ],
        }
        refs = {
            derived_rel: [
                # DerivedClass extends BaseClass
                make_reference(source="DerivedClass", target="BaseClass",
                               kind="extends", line=0, end_line=0),
                # DerivedClass contains process
                make_reference(source="DerivedClass", target="process",
                               kind="contains", line=5, end_line=10),
                # DerivedClass references BaseClass — triggers cross-file IMPORTS
                make_reference(source="DerivedClass", target="BaseClass",
                               kind="function_call", line=2, end_line=2),
            ],
        }
        G = _run_create_graph(defs, refs)

        edge_types = {d["type"] for _, _, d in G.edges(data=True)}
        assert "CONTAINS" in edge_types, "CONTAINS edges expected"
        assert "EXTENDS" in edge_types, "EXTENDS edge expected"
        assert "IMPORTS" in edge_types, "IMPORTS edge expected"

        # EXTENDS: DerivedClass → BaseClass
        extends = [(u, v) for u, v, d in G.edges(data=True)
                   if d.get("type") == "EXTENDS"]
        assert ("DerivedClass", "BaseClass") in extends

        # CONTAINS: DerivedClass → process
        contains = [(u, v) for u, v, d in G.edges(data=True)
                    if d.get("type") == "CONTAINS"]
        assert ("DerivedClass", "process") in contains

        # IMPORTS: derived.py → base.py
        imports = [(u, v) for u, v, d in G.edges(data=True)
                   if d.get("type") == "IMPORTS"]
        assert (derived_rel, base_rel) in imports

    def test_file_nodes_created_for_all_files(self):
        """Every processed file must have a FILE node in the graph."""
        files = {"src/a.py", "src/b.py", "src/c.py"}
        defs = {
            f: [make_definition(name="func", kind="function", line=0, end_line=3)]
            for f in files
        }
        G = _run_create_graph(defs, {})

        file_nodes = {n for n, d in G.nodes(data=True) if d.get("type") == "FILE"}
        assert files == file_nodes


# ===========================================================================
# 4. Tests for scip_python.short_name() — nested class descriptor parsing
# ===========================================================================

@pytest.mark.skipif(not _SCIP_PYTHON_AVAILABLE, reason="scip_pb2 not available")
class TestShortName:
    """Tests for the short_name() helper in scip/scip_python.py.

    short_name(sym) returns (namespace, class_name, func_name, complete_name).
    """

    # Helper to build a minimal SCIP symbol string with just a descriptor part.
    @staticmethod
    def _sym(descriptor: str) -> str:
        return f"scip-python python 0.0.1 `ns`/{descriptor}"

    def test_simple_class(self):
        """A# → class_name='A', func_name=None"""
        ns, cls, fn, complete = _short_name(self._sym("A#"))
        assert cls == "A"
        assert fn is None
        assert complete == "ns.A"

    def test_nested_class_two_levels(self):
        """A#B# → class_name='A', func_name='B' (nested class treated as member)"""
        ns, cls, fn, complete = _short_name(self._sym("A#B#"))
        assert cls == "A"
        assert fn == "B"
        assert complete == "ns.A.B"

    def test_nested_class_three_levels(self):
        """A#B#C# → class_name='A.B', func_name='C'"""
        ns, cls, fn, complete = _short_name(self._sym("A#B#C#"))
        assert cls == "A.B"
        assert fn == "C"
        assert complete == "ns.A.B.C"

    def test_simple_method(self):
        """A#func(). → class_name='A', func_name='func'"""
        ns, cls, fn, complete = _short_name(self._sym("A#func()."))
        assert cls == "A"
        assert fn == "func"
        assert complete == "ns.A.func"

    def test_deeply_nested_method(self):
        """A#B#C#func(). → class_name='A.B.C', func_name='func'"""
        ns, cls, fn, complete = _short_name(self._sym("A#B#C#func()."))
        assert cls == "A.B.C"
        assert fn == "func"
        assert complete == "ns.A.B.C.func"

    def test_complete_name_joins_non_none_parts(self):
        """complete_name must not contain leading/trailing dots from None parts."""
        _, _, _, complete = _short_name(self._sym("A#"))
        assert not complete.startswith(".")
        assert not complete.endswith(".")
        assert ".." not in complete

