"""WikiGenerationAgent — Generate a repository wiki from its code graph (Neo4j).

Follows the plan in wiki_generator_plan.md.  Targets Python and C/C++ repos.

Pipeline
--------
Stage A — Load Neo4j graph once; build four derived views (STG/CG/DG/IG) plus
           auxiliary contains maps and a shared node-summary cache.
Stage B — Compute structural clusters, score entry points, assign flows to
           clusters (all computed once, reused across pages).
Stage C — Generate pages in dependency order:
  1. Module Reference     (page 7)   — per-module detail (no upstream deps)
  2. Class Hierarchies    (page 6)   — EXTENDS-based inheritance trees
  3. Repository Overview  (page 1)   — architecture-driven overview
  4. System Architecture  (page 2)   — layered arch + hierarchy overview
  5. Feature Pages        (3+4A)     — one page per structural cluster
  6. Key Working Flows    (3+4B)     — cross-cutting entry-point flows
  7. Key Algorithms       (page 5)   — importance-ranked functions
  8. Index                (page 0)   — navigation root, generated last

All pages are written to .repowiki/en/content/<section>/ via _write_wiki_page.
"""

from __future__ import annotations

import heapq
import json
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Set, Tuple

import networkx as nx
from neo4j import GraphDatabase, READ_ACCESS
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.agents.chat_agents.agent_config import AgentConfig, TaskConfig
from app.modules.intelligence.agents.chat_agents.pydantic_agent import PydanticRagAgent
from app.modules.intelligence.agents.chat_agent import (
    ChatAgent,
    ChatAgentResponse,
    ChatContext,
)
from app.modules.intelligence.provider.provider_service import ProviderService
from app.modules.intelligence.tools.tool_service import ToolService
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


@dataclass
class GraphNode:
    """In-memory representation of a single code-graph node."""
    node_id: str
    name: str
    node_type: str          # FILE | CLASS | FUNCTION | NAMESPACE | VARIABLE
    file_path: str
    start_line: int
    end_line: int
    docstring: str
    text: str               # raw source slice
    module_id: str = ""     # derived — namespace (C++) or directory (Python)


@dataclass
class GraphEdge:
    """In-memory representation of a single code-graph edge."""
    source_id: str
    target_id: str
    edge_type: str           # CONTAINS | EXTENDS | IMPORTS | REFERENCES


@dataclass
class CodeGraph:
    """Full in-memory code graph for a single project."""
    project_id: str
    language: str            # "python" | "cpp"
    nodes: Dict[str, GraphNode] = field(default_factory=dict)
    edges: List[GraphEdge] = field(default_factory=list)
    # Derived: module_id -> set of node_ids
    module_members: Dict[str, Set[str]] = field(default_factory=lambda: defaultdict(set))
    # Pre-built CONTAINS maps (§2.3 of the plan)
    contains_parent: Dict[str, str] = field(default_factory=dict)
    contains_children: Dict[str, Set[str]] = field(default_factory=dict)


class NodeSummaryCache:
    """Shared per-node text summary. docstring > text slice > name.  No LLM calls."""

    _MAX_DOCSTRING = 800
    _HEAD_CHARS = 600
    _TAIL_CHARS = 200

    def __init__(self, nodes: Dict[str, GraphNode]) -> None:
        self._nodes = nodes
        self._cache: Dict[str, str] = {}

    def get(self, node_id: str, bulk: bool = False) -> str:
        """Return summary for node_id.  bulk=True truncates to 200 chars."""
        if node_id not in self._cache:
            node = self._nodes.get(node_id)
            if not node:
                self._cache[node_id] = ""
            elif node.docstring:
                self._cache[node_id] = node.docstring[:self._MAX_DOCSTRING]
            elif node.text:
                t = node.text
                if len(t) <= self._HEAD_CHARS + self._TAIL_CHARS + 10:
                    self._cache[node_id] = t
                else:
                    self._cache[node_id] = t[:self._HEAD_CHARS] + " ... " + t[-self._TAIL_CHARS:]
            else:
                self._cache[node_id] = node.name
        s = self._cache[node_id]
        return s[:200] if bulk else s[:self._MAX_DOCSTRING]


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class WikiGenerationAgent(ChatAgent):
    """Generate a repository wiki from its Neo4j code graph.

    Orchestrates wiki pages (overview, architecture, per-cluster features,
    cross-cutting flows, algorithms, class hierarchies, module reference, index)
    by extracting the code graph into NetworkX-derived views and generating
    markdown via LLM.

    The call graph (REFERENCES edges) is treated as **approximate** — ranking
    and illustration only — because scip-clang attributes calls to the lexically
    preceding function definition.
    """

    _MAX_PROMPT_CHARS: int = 130_000
    _MAX_RETRY_COUNT: int = 3
    # Threshold (words) above which a single algorithm section is promoted to
    # its own sub-page (at most 3 promotions per run).
    _ALGO_PROMOTE_WORDS: int = 800
    _ALGO_MAX_PROMOTIONS: int = 3

    TOOL_FACTORIES: Dict[str, str] = {
        "get_code_graph_from_node_id": (
            "app.modules.intelligence.tools.code_query_tools"
            ".get_code_graph_from_node_id_tool:GetCodeGraphFromNodeIdTool"
        ),
        "nl_cypher_query": (
            "app.modules.intelligence.tools.kg_based_tools"
            ".nl_cypher_query_tool:get_nl_cypher_query_tool"
        ),
        "write_wiki_page": (
            "app.modules.intelligence.tools.wiki_tools"
            ".write_wiki_page_tool:_write_wiki_page"
        ),
    }

    def __init__(
        self,
        llm_provider: ProviderService,
        tools_provider: ToolService,
        prompt_provider: Any,
        sql_db: Session,
    ) -> None:
        self.llm_provider = llm_provider
        self.tools_provider = tools_provider
        self.prompt_provider = prompt_provider
        self._sql_db = sql_db
        neo4j_cfg = config_provider.get_neo4j_config()
        self._neo4j_driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

    # ------------------------------------------------------------------
    # Neo4j graph loading
    # ------------------------------------------------------------------

    def _load_graph(self, project_id: str) -> CodeGraph:
        """Load the full code graph for *project_id* from Neo4j into memory."""
        logger.info(f"WikiGenerationAgent: loading graph for project_id={project_id}")

        nodes: Dict[str, GraphNode] = {}
        with self._neo4j_driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(
                """
                MATCH (n:NODE {repoId: $project_id})
                WHERE n.type IN ['FILE', 'CLASS', 'FUNCTION', 'NAMESPACE', 'VARIABLE']
                RETURN n.node_id AS node_id, n.name AS name, n.type AS type,
                       n.file_path AS file_path, n.start_line AS start_line,
                       n.end_line AS end_line, n.docstring AS docstring, n.text AS text
                """,
                project_id=project_id,
            )
            for record in result:
                node = GraphNode(
                    node_id=record["node_id"],
                    name=record["name"] or "",
                    node_type=record["type"] or "UNKNOWN",
                    file_path=record["file_path"] or "",
                    start_line=record["start_line"] or 0,
                    end_line=record["end_line"] or 0,
                    docstring=record["docstring"] or "",
                    text=record["text"] or "",
                )
                nodes[node.node_id] = node

        edges: List[GraphEdge] = []
        with self._neo4j_driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(
                """
                MATCH (a:NODE {repoId: $project_id})
                      -[r:CONTAINS|EXTENDS|IMPORTS|REFERENCES]->
                      (b:NODE {repoId: $project_id})
                RETURN a.node_id AS source, b.node_id AS target, type(r) AS edge_type
                """,
                project_id=project_id,
            )
            for record in result:
                edges.append(GraphEdge(
                    source_id=record["source"],
                    target_id=record["target"],
                    edge_type=record["edge_type"],
                ))

        language = self._detect_language(nodes)

        # Build contains maps in O(E) before module derivation (§2.3)
        contains_parent, contains_children = _build_contains_maps(edges)

        # Derive module_id for every node (§2.1)
        module_members: Dict[str, Set[str]] = defaultdict(set)
        for nid, node in nodes.items():
            node.module_id = self._derive_module_id(node, nodes, contains_parent, language)
            module_members[node.module_id].add(nid)

        graph = CodeGraph(
            project_id=project_id,
            language=language,
            nodes=nodes,
            edges=edges,
            module_members=module_members,
            contains_parent=contains_parent,
            contains_children=contains_children,
        )
        logger.info(
            f"WikiGenerationAgent: loaded {len(nodes)} nodes, {len(edges)} edges, "
            f"{len(module_members)} modules, lang={language}"
        )
        return graph

    @staticmethod
    def _detect_language(nodes: Dict[str, GraphNode]) -> str:
        if any(n.node_type == "NAMESPACE" for n in nodes.values()):
            return "cpp"
        py_count = sum(1 for n in nodes.values() if n.file_path.endswith(".py"))
        cpp_count = sum(
            1 for n in nodes.values()
            if any(n.file_path.endswith(ext) for ext in (".c", ".cpp", ".cc", ".cxx", ".h", ".hpp"))
        )
        return "cpp" if cpp_count > py_count else "python"

    @staticmethod
    def _derive_module_id(
        node: GraphNode,
        nodes: Dict[str, GraphNode],
        contains_parent: Dict[str, str],
        language: str,
    ) -> str:
        """Derive module_id: C++ uses innermost NAMESPACE, both fall back to directory."""
        if language == "cpp":
            ns = _find_innermost_namespace(node.node_id, nodes, contains_parent)
            if ns:
                return ns
        fp = node.file_path
        if fp:
            parent = str(Path(fp).parent)
            return parent if parent and parent != "." else fp
        return "<root>"

    # ------------------------------------------------------------------
    # Derived graph builders (Stage A)
    # ------------------------------------------------------------------

    def _build_structural_view(self, graph: CodeGraph) -> nx.DiGraph:
        """STG: CONTAINS edges + derived module containment."""
        G = nx.DiGraph()
        for nid, node in graph.nodes.items():
            G.add_node(nid, **vars(node))
        for edge in graph.edges:
            if edge.edge_type == "CONTAINS":
                G.add_edge(edge.source_id, edge.target_id, type="CONTAINS")
        for module_id, members in graph.module_members.items():
            module_name = module_id.replace("/", ".").replace("\\", ".").strip(".")
            module_node = f"__module__{module_name}"
            G.add_node(module_node, name=module_name, node_type="MODULE",
                       file_path="", start_line=0, end_line=0, text="",
                       module_id=module_id)
            for member_id in members:
                member = graph.nodes.get(member_id)
                if member and member.node_type == "FILE":
                    G.add_edge(module_node, member_id, type="CONTAINS")
        return G

    def _build_call_graph(self, graph: CodeGraph) -> nx.DiGraph:
        """CG: REFERENCES edges between FUNCTION nodes only (approximate)."""
        G = nx.DiGraph()
        for edge in graph.edges:
            if edge.edge_type == "REFERENCES":
                src = graph.nodes.get(edge.source_id)
                tgt = graph.nodes.get(edge.target_id)
                if src and tgt and src.node_type == "FUNCTION" and tgt.node_type == "FUNCTION":
                    G.add_edge(edge.source_id, edge.target_id, type="REFERENCES")
                    G.add_node(edge.source_id, **vars(src))
                    G.add_node(edge.target_id, **vars(tgt))
        return G

    def _build_import_graph(self, graph: CodeGraph) -> nx.DiGraph:
        """DG: IMPORTS edges lifted to module_id. REFERENCES not lifted (§2.1)."""
        G = nx.DiGraph()
        for edge in graph.edges:
            if edge.edge_type == "IMPORTS":
                src_node = graph.nodes.get(edge.source_id)
                tgt_node = graph.nodes.get(edge.target_id)
                if src_node and tgt_node:
                    src_mod = src_node.module_id
                    tgt_mod = tgt_node.module_id
                    if src_mod != tgt_mod:
                        G.add_edge(src_mod, tgt_mod, type="IMPORTS")
                        G.add_node(src_mod, module_id=src_mod)
                        G.add_node(tgt_mod, module_id=tgt_mod)
        return G

    def _build_inheritance_view(self, graph: CodeGraph) -> nx.DiGraph:
        """IG: EXTENDS edges (class → base class)."""
        G = nx.DiGraph()
        for edge in graph.edges:
            if edge.edge_type == "EXTENDS":
                src = graph.nodes.get(edge.source_id)
                tgt = graph.nodes.get(edge.target_id)
                if src and tgt:
                    G.add_edge(edge.source_id, edge.target_id, type="EXTENDS")
                    G.add_node(edge.source_id, **vars(src))
                    G.add_node(edge.target_id, **vars(tgt))
        return G

    # ------------------------------------------------------------------
    # Page 1 — Repository Overview
    # ------------------------------------------------------------------

    async def _gen_page1_overview(
        self,
        graph: CodeGraph,
        import_graph: nx.DiGraph,
        structural: nx.DiGraph,
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        in_degree = import_graph.in_degree()
        root_modules = [m for m, deg in in_degree if deg == 0]
        if not root_modules:
            root_modules = sorted(import_graph.nodes())[:10]

        comps = list(nx.weakly_connected_components(import_graph))

        type_counts: Dict[str, int] = defaultdict(int)
        for node in graph.nodes.values():
            type_counts[node.node_type] += 1

        lines: List[str] = ["## Graph Summary", ""]
        lines.append(f"- **Language**: {graph.language}")
        lines.append(f"- **Total nodes**: {len(graph.nodes)}")
        for t, c in sorted(type_counts.items()):
            lines.append(f"  - {t}: {c}")
        lines.append(f"- **Total edges**: {len(graph.edges)}")
        lines.append(f"- **Derived modules**: {len(graph.module_members)}")
        lines.append(f"- **Root modules** (no incoming imports): {len(root_modules)}")
        lines.append(f"- **Import-connected components**: {len(comps)}")
        lines.append("")

        # Module summaries with citations (§2.4 + citation rule)
        lines.append("## Module Summaries (top 20 by size)")
        lines.append("")
        sorted_mods = sorted(
            graph.module_members.items(), key=lambda x: len(x[1]), reverse=True
        )[:20]
        for mid, members in sorted_mods:
            top_members = sorted(
                [m for m in members if m in graph.nodes
                 and graph.nodes[m].node_type in ("CLASS", "FUNCTION")],
                key=lambda nid: graph.nodes[nid].end_line - graph.nodes[nid].start_line,
                reverse=True,
            )[:3]
            lines.append(f"### Module `{mid}` ({len(members)} members)")
            for nid in top_members:
                node = graph.nodes[nid]
                s = summaries.get(nid, bulk=True)
                lines.append(f"- `{node.name}` ({node.file_path}:{node.start_line}): {s}")
            lines.append("")

        lines.append("## Root Modules & Dependencies")
        for rm in root_modules[:20]:
            out_edges = list(import_graph.out_edges(rm))[:10]
            deps = ", ".join(f"`{t}`" for _, t in out_edges)
            lines.append(f"- **`{rm}`** → {'(none)' if not deps else deps}")
        lines.append("")

        prompt = (
            f"Generate a **Repository Overview** wiki page for this codebase.\n\n"
            f"{chr(10).join(lines)}\n\n"
            "---\n"
            "## Required Sections\n\n"
            "### System Purpose\n"
            "What does this repository do? Infer from module names, summaries, and structure.\n\n"
            "### Major Subsystems\n"
            "Based on the import-connected components and module groups. Describe each.\n\n"
            "### Dependency Layout\n"
            "How do modules depend on each other? List the main dependency flows.\n\n"
            "### Module Responsibilities\n"
            "For each major module, describe its responsibility. "
            "Cite at least one `file_path:start_line` per module claim.\n\n"
            "Write in clear, technical Markdown. Be factual and concise.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Page 2 — System Architecture
    # ------------------------------------------------------------------

    async def _gen_page2_architecture(
        self,
        graph: CodeGraph,
        import_graph: nx.DiGraph,
        structural: nx.DiGraph,
        inheritance: nx.DiGraph,
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        # SCC-condensed layering (§2.6) — handles import cycles
        layers, scc_map = _compute_scc_layers(import_graph)

        # Find cyclic modules (SCC with >1 member)
        scc_sizes: Dict[int, int] = defaultdict(int)
        for _mod, scc_node in scc_map.items():
            scc_sizes[scc_node] += 1
        cyclic_modules = {mod for mod, scc_node in scc_map.items() if scc_sizes[scc_node] > 1}

        layer_info: List[str] = ["## Layered Architecture (IMPORTS-based, SCC-condensed)", ""]
        for layer in sorted(set(layers.values())):
            mods = [m for m, l in layers.items() if l == layer][:15]
            mod_labels = [
                f"`{m}`(cyclic)" if m in cyclic_modules else f"`{m}`"
                for m in mods
            ]
            layer_info.append(f"### Layer {layer}: {', '.join(mod_labels)}")
        layer_info.append("")

        # Class hierarchies — render names, not node_ids
        root_class_ids = _find_root_classes(inheritance)
        hier_info: List[str] = ["## Class Hierarchies (top-level)", ""]
        for rc in root_class_ids[:20]:
            node = graph.nodes.get(rc)
            name = node.name if node else rc  # always render name
            fp_cite = f" ({node.file_path}:{node.start_line})" if node else ""
            depth = _hierarchy_depth(inheritance, rc)
            children = list(inheritance.successors(rc))
            child_names = [
                graph.nodes[c].name for c in children if c in graph.nodes
            ][:5]
            hier_info.append(
                f"- **`{name}`**{fp_cite} depth={depth}, "
                f"{len(children)} direct subclasses"
                + (f": {', '.join(f'`{n}`' for n in child_names)}" if child_names else "")
            )
        hier_info.append("")

        prompt = (
            f"Generate a **System Architecture** wiki page for this codebase ({graph.language}).\n\n"
            f"{chr(10).join(layer_info)}\n"
            f"{chr(10).join(hier_info)}\n"
            "---\n"
            "## Required Sections\n\n"
            "### Layered Architecture\n"
            "Describe each layer (entry → services → core → utilities). "
            "Include a Mermaid `graph TD` diagram using module names as node labels. "
            "Annotate cyclic groups with '(cyclic)'.\n\n"
            "### Class Hierarchy Overview\n"
            "Describe the major class inheritance trees and base abstractions. "
            "Cite each class as `ClassName (file_path:start_line)`.\n\n"
            "### Key Architecture Blocks\n"
            "For each major block: modules, key classes, responsibilities, dependencies.\n\n"
            "Write in clear, technical Markdown.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Pages 3+4A — Per-cluster Feature Page
    # ------------------------------------------------------------------

    async def _gen_feature_page(
        self,
        cluster_key: str,
        members: Set[str],
        graph: CodeGraph,
        call_graph: nx.DiGraph,
        import_graph: nx.DiGraph,
        summaries: NodeSummaryCache,
        cluster_to_flows: Dict[str, List[str]],
        entry_points_by_id: Dict[str, Tuple[str, float]],
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        display = _cluster_display_name(cluster_key)

        # Section 1 — member summaries with citations
        sorted_members = sorted(
            [m for m in members if m in graph.nodes
             and graph.nodes[m].node_type in ("CLASS", "FUNCTION")],
            key=lambda nid: graph.nodes[nid].end_line - graph.nodes[nid].start_line,
            reverse=True,
        )[:15]
        member_lines: List[str] = [f"## Cluster: `{cluster_key}`", ""]
        for nid in sorted_members:
            node = graph.nodes[nid]
            s = summaries.get(nid, bulk=True)
            member_lines.append(
                f"- `{node.name}` [{node.node_type}] "
                f"({node.file_path}:{node.start_line}): {s}"
            )
        member_lines.append("")

        # Section 2 — intra-cluster call subgraph
        intra_edges = [
            (graph.nodes[s].name, graph.nodes[t].name)
            for s, t in call_graph.edges()
            if s in members and t in members and s in graph.nodes and t in graph.nodes
        ]
        intra_lines: List[str] = [
            "## Local Interactions (intra-cluster call graph, approximate)", ""
        ]
        if intra_edges:
            for caller, callee in intra_edges[:30]:
                intra_lines.append(f"- `{caller}` → `{callee}`")
        else:
            intra_lines.append("*(No intra-cluster call edges detected.)*")
        intra_lines.append("")

        # Section 3 — entry/exit points
        entry_funcs = list({
            graph.nodes[t].name
            for s, t in call_graph.edges()
            if s not in members and t in members and t in graph.nodes
        })[:10]
        exit_funcs = list({
            graph.nodes[t].name
            for s, t in call_graph.edges()
            if s in members and t not in members and t in graph.nodes
        })[:10]

        io_lines: List[str] = ["## Entry / Exit Points (cross-cluster)", ""]
        if entry_funcs:
            io_lines.append(
                f"**External callers into this cluster:** "
                f"{', '.join(f'`{f}`' for f in entry_funcs)}"
            )
        if exit_funcs:
            io_lines.append(
                f"**This cluster calls externally:** "
                f"{', '.join(f'`{f}`' for f in exit_funcs)}"
            )
        flows_here = cluster_to_flows.get(cluster_key, [])
        if flows_here:
            ep_names = [
                entry_points_by_id.get(fid, (fid, 0.0))[0] for fid in flows_here[:5]
            ]
            io_lines.append(
                f"\nThis cluster is visited by {len(flows_here)} cross-cutting flow(s): "
                f"{', '.join(f'`{n}`' for n in ep_names)}. "
                "See **Key Working Flows** for full cross-cluster narratives."
            )
        io_lines.append("")

        prompt = (
            f"Generate a **Feature: {display}** wiki page for this codebase.\n\n"
            f"{chr(10).join(member_lines)}\n"
            f"{chr(10).join(intra_lines)}\n"
            f"{chr(10).join(io_lines)}\n"
            "---\n"
            "## Required Sections\n\n"
            "### Feature Name\n"
            "Give this feature cluster a concise, descriptive name.\n\n"
            "### Feature Description\n"
            "What does this feature do? What problem does it solve?\n\n"
            "### Key Classes and Functions\n"
            "Describe the main classes and functions. "
            "Cite each as `name (file_path:start_line)`.\n\n"
            "### Local Interactions\n"
            "Describe how functions call each other within this cluster. "
            "You may include a Mermaid sequence diagram labeled '(approximate call graph)'. "
            "Only assert call relationships that appear in the provided call edges; "
            "label others '(inferred, unverified)'.\n\n"
            "### External Dependencies\n"
            "List what this cluster depends on externally and what calls into it.\n\n"
            "Write in clear, technical Markdown.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Pages 3+4B — Global Flows (cross-cutting entry points)
    # ------------------------------------------------------------------

    async def _gen_global_flows(
        self,
        entry_points: List[Tuple[str, str, float]],
        graph: CodeGraph,
        call_graph: nx.DiGraph,
        clusters: Dict[str, Set[str]],
        flow_to_clusters: Dict[str, List[str]],
        import_graph: nx.DiGraph,
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        node_to_cluster: Dict[str, str] = {
            nid: ckey for ckey, members in clusters.items() for nid in members
        }
        dg_edges: Set[Tuple[str, str]] = set(import_graph.edges())

        # Only flows spanning >= 2 clusters
        cross_flows = [
            (name, ep_id, conf)
            for name, ep_id, conf in entry_points
            if len(flow_to_clusters.get(ep_id, [])) >= 2
        ]

        flow_lines: List[str] = [
            f"## Key Working Flows ({len(cross_flows)} cross-cutting entry points detected)", ""
        ]

        for ep_name, ep_id, conf in cross_flows[:12]:
            ep_node = graph.nodes.get(ep_id)
            ep_cite = f"({ep_node.file_path}:{ep_node.start_line})" if ep_node else ""
            path = _weighted_bfs(call_graph, ep_id, graph, node_to_cluster)
            cluster_order = flow_to_clusters.get(ep_id, [])

            flow_lines.append(
                f"### Flow: `{ep_name}` {ep_cite} (confidence={conf:.1f})"
            )
            flow_lines.append(
                "Cluster traversal: "
                + " → ".join(_cluster_display_name(c) for c in cluster_order)
            )
            flow_lines.append("")

            for i, nid in enumerate(path[:15]):
                node = graph.nodes.get(nid)
                if not node:
                    continue
                cite = f"{node.file_path}:{node.start_line}"
                label = ""
                if i + 1 < len(path):
                    next_node = graph.nodes.get(path[i + 1])
                    if next_node:
                        same_cluster = (
                            node_to_cluster.get(nid) == node_to_cluster.get(path[i + 1])
                        )
                        dg_grounded = (node.module_id, next_node.module_id) in dg_edges
                        if not same_cluster and not dg_grounded:
                            label = " *(inferred, unverified)*"
                flow_lines.append(f"  {i + 1}. `{node.name}` ({cite}){label}")
            flow_lines.append("")

        if not cross_flows:
            flow_lines.append(
                "*(No cross-cutting flows detected — all entry points are confined "
                "to a single feature cluster, or the call graph has no entry points.)*"
            )

        prompt = (
            f"Generate a **Key Working Flows** wiki page for this codebase.\n\n"
            f"{chr(10).join(flow_lines)}\n"
            "---\n"
            "## Required Sections\n\n"
            "For each flow listed above:\n"
            "- **Trigger / Input** — what initiates this flow\n"
            "- **Processing Stages** — input processing → validation → core → output\n"
            "- **Key Functions** — cite each as `name (file_path:start_line)`\n"
            "- **Sequence Diagram** (optional) — Mermaid sequence diagram "
            "labeled '(approximate)'\n\n"
            "Steps labeled '(inferred, unverified)' are from the approximate call graph "
            "— note the uncertainty in prose.\n"
            "Write in clear, technical Markdown.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Page 5 — Key Algorithms (anchored navigation + optional promotion)
    # ------------------------------------------------------------------

    async def _gen_page5_algorithms(
        self,
        graph: CodeGraph,
        call_graph: nx.DiGraph,
        inheritance: nx.DiGraph,
        import_graph: nx.DiGraph,
        clusters: Dict[str, Set[str]],
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
        section: str,
        subsection: str,
        output_dir: str | None = None,
    ) -> str:
        rankings = _rank_functions(graph, call_graph, inheritance, import_graph)
        if not rankings:
            return "*(No functions found for algorithm ranking.)*"

        node_to_cluster: Dict[str, str] = {
            nid: ckey for ckey, members in clusters.items() for nid in members
        }
        top_n = rankings[:8]

        # Step 1 — ranking table with anchor links
        table_lines: List[str] = [
            "## Key Algorithms", "",
            "| Rank | Algorithm | Module | Score | Details |",
            "|------|-----------|--------|-------|---------|",
        ]
        for rank, (nid, score) in enumerate(top_n, 1):
            node = graph.nodes.get(nid)
            if not node:
                continue
            anchor = re.sub(r"[^a-z0-9_-]", "", node.name.lower())
            table_lines.append(
                f"| {rank} | `{node.name}` | `{node.module_id}` | {score:.4f} | "
                f"[↓ details](#{anchor}) |"
            )
        table_lines.append("")

        # Step 2 — per-algorithm context for LLM prompt
        algo_context: List[str] = []
        for nid, score in top_n:
            node = graph.nodes.get(nid)
            if not node:
                continue
            anchor = re.sub(r"[^a-z0-9_-]", "", node.name.lower())
            parent_id = graph.contains_parent.get(nid)
            parent_node = graph.nodes.get(parent_id) if parent_id else None
            parent_name = (
                parent_node.name
                if parent_node and parent_node.node_type == "CLASS"
                else None
            )
            callers = (
                [graph.nodes[c].name for c in list(call_graph.predecessors(nid))[:3]
                 if c in graph.nodes]
                if nid in call_graph else []
            )
            callees = (
                [graph.nodes[c].name for c in list(call_graph.successors(nid))[:3]
                 if c in graph.nodes]
                if nid in call_graph else []
            )
            cluster_key = node_to_cluster.get(nid, "")
            cluster_display = _cluster_display_name(cluster_key) if cluster_key else ""
            s = summaries.get(nid)

            algo_context.append(f"### Function: `{node.name}` (anchor: {anchor})")
            algo_context.append(f"- Location: {node.file_path}:{node.start_line}")
            algo_context.append(f"- Module: `{node.module_id}`")
            if parent_name:
                algo_context.append(f"- Parent class: `{parent_name}`")
            if cluster_display:
                algo_context.append(f"- Feature cluster: `{cluster_display}`")
            if callers:
                algo_context.append(f"- Called by: {', '.join(f'`{n}`' for n in callers)}")
            if callees:
                algo_context.append(f"- Calls: {', '.join(f'`{n}`' for n in callees)}")
            algo_context.append(f"- Summary: {s[:400]}")
            algo_context.append(f"- Importance score: {score:.4f}")
            algo_context.append("")

        prompt = (
            f"Generate algorithm documentation for this codebase.\n\n"
            f"## Function Context\n\n{chr(10).join(algo_context)}\n"
            "---\n"
            "## Instructions\n\n"
            "For each function listed above, generate a `##`-level Markdown section "
            "using EXACTLY the function name as the heading "
            "(e.g. `## parse_expression`).\n\n"
            "Each section must include:\n"
            "- **Location** — `file_path:start_line`\n"
            "- **Feature Cluster** — name if provided\n"
            "- **Algorithm Explanation** — what it does\n"
            "- **Pseudocode** — high-level pseudocode block\n"
            "- **Purpose** — where it fits in the system\n"
            "- **Callers / Callees** — listed by name\n\n"
            "Generate sections in the same order as the functions above.\n"
            "Write in clear, technical Markdown.\n"
        )
        llm_content = await self._call_llm(agent, prompt, ctx)

        # Step 3 — assemble: ranking table + anchored sections + optional promotion
        final_sections: List[str] = []
        promoted_count = 0

        for nid, score in top_n:
            node = graph.nodes.get(nid)
            if not node:
                continue
            anchor = re.sub(r"[^a-z0-9_-]", "", node.name.lower())
            cluster_key = node_to_cluster.get(nid, "")
            cluster_display = _cluster_display_name(cluster_key) if cluster_key else ""
            cluster_file = re.sub(r"[^A-Za-z0-9_-]+", "_", cluster_display).strip("_")

            # Extract this function's section from LLM output
            pattern = rf"##\s+`?{re.escape(node.name)}`?\s*\n(.*?)(?=\n## |\Z)"
            m = re.search(pattern, llm_content, re.DOTALL)
            section_body = m.group(1).strip() if m else "*(Section not generated.)*"

            cluster_link = (
                f"  **Feature cluster:** "
                f"[Feature {cluster_display}](../features/Feature_{cluster_file}.md)"
                if cluster_display else ""
            )
            section_header = (
                f"## `{node.name}` {{#{anchor}}}\n"
                f"**Location:** `{node.file_path}:{node.start_line}`"
                f"{cluster_link}\n\n"
            )
            full_section = section_header + section_body

            # Optional promotion for long sections (§ Step 5)
            word_count = len(full_section.split())
            if word_count > self._ALGO_PROMOTE_WORDS and promoted_count < self._ALGO_MAX_PROMOTIONS:
                safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", node.name).strip("_")
                sub_content = f"# `{node.name}`\n\n" + full_section
                self._write_page(
                    section=section,
                    subsection=subsection + "/algorithms",
                    title=node.name,
                    content=sub_content,
                    output_dir=output_dir,
                )
                promoted_count += 1
                full_section = (
                    f"## `{node.name}` {{#{anchor}}}\n"
                    f"**Location:** `{node.file_path}:{node.start_line}`"
                    f"{cluster_link}\n\n"
                    f"*(Full details: [{node.name}](algorithms/{safe_name}.md))*\n"
                )

            final_sections.append(full_section)

        return "\n".join(table_lines) + "\n---\n\n" + "\n\n---\n\n".join(final_sections)

    # ------------------------------------------------------------------
    # Page 6 — Class Hierarchies
    # ------------------------------------------------------------------

    async def _gen_page6_class_hierarchies(
        self,
        graph: CodeGraph,
        inheritance: nx.DiGraph,
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        root_class_ids = _find_root_classes(inheritance)
        if not root_class_ids:
            return "*(No class hierarchies found in this codebase.)*"

        hier_info: List[str] = ["## Class Inheritance Trees", ""]
        for rc in root_class_ids[:20]:
            node = graph.nodes.get(rc)
            name = node.name if node else rc  # render name, not node_id
            fp_cite = f" ({node.file_path}:{node.start_line})" if node else ""
            depth = _hierarchy_depth(inheritance, rc)
            children = list(inheritance.successors(rc))
            child_names = [
                graph.nodes[c].name for c in children if c in graph.nodes
            ][:5]
            # Direct methods via contains_children (O(1))
            method_ids = graph.contains_children.get(rc, set())
            method_names = [
                graph.nodes[m].name for m in method_ids
                if m in graph.nodes and graph.nodes[m].node_type == "FUNCTION"
            ][:5]
            hier_info.append(f"- **`{name}`**{fp_cite} (depth {depth})")
            if child_names:
                hier_info.append(f"  - Subclasses: {', '.join(f'`{n}`' for n in child_names)}")
            if method_names:
                hier_info.append(f"  - Methods: {', '.join(f'`{n}`' for n in method_names)}")
        hier_info.append("")

        prompt = (
            f"Generate a **Class Hierarchies** wiki page for this {graph.language} codebase.\n\n"
            f"{chr(10).join(hier_info)}\n"
            "---\n"
            "## Required Sections\n\n"
            "For each major class hierarchy:\n"
            "- **Base Class Responsibilities** — what the base abstraction models. "
            "Cite as `ClassName (file_path:start_line)`.\n"
            "- **Derived Classes** — each subclass and its specialization\n"
            "- **Overridden Methods Summary** — key virtual/overridden methods\n"
            "- **Polymorphism Usage** — where polymorphism is exploited\n\n"
            "Write in clear, technical Markdown.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Page 7 — Module Reference
    # ------------------------------------------------------------------

    async def _gen_page7_modules(
        self,
        graph: CodeGraph,
        structural: nx.DiGraph,
        import_graph: nx.DiGraph,
        summaries: NodeSummaryCache,
        agent: PydanticRagAgent,
        ctx: ChatContext,
    ) -> str:
        sorted_mods = sorted(graph.module_members.items(), key=lambda x: -len(x[1]))
        mod_data: List[str] = ["## Module Reference", ""]

        for mid, members in sorted_mods[:30]:
            types_in_mod: Dict[str, int] = defaultdict(int)
            exported: List[str] = []
            for nid in members:
                node = graph.nodes.get(nid)
                if not node:
                    continue
                types_in_mod[node.node_type] += 1
                if graph.language == "cpp":
                    if (any(node.file_path.endswith(ext) for ext in (".h", ".hpp"))
                            and not node.name.startswith("_")):
                        exported.append(node.name)
                else:
                    if not node.name.startswith("_"):
                        exported.append(node.name)

            # Top 5 members by span — use summary cache (§2.4)
            top_members = sorted(
                [m for m in members if m in graph.nodes
                 and graph.nodes[m].node_type in ("CLASS", "FUNCTION")],
                key=lambda nid: graph.nodes[nid].end_line - graph.nodes[nid].start_line,
                reverse=True,
            )[:5]

            out_deps = [t for _, t in import_graph.out_edges(mid)][:8]
            rep_file = next(
                (graph.nodes[m].file_path for m in members
                 if m in graph.nodes and graph.nodes[m].file_path),
                mid,
            )

            mod_data.append(f"### `{mid}` ({rep_file})")
            mod_data.append(f"- Members: {len(members)}")
            for t, c in sorted(types_in_mod.items()):
                mod_data.append(f"  - {t}: {c}")
            if exported:
                mod_data.append(f"- Exports: {', '.join(f'`{e}`' for e in exported[:15])}")
            if out_deps:
                mod_data.append(f"- Depends on: {', '.join(f'`{d}`' for d in out_deps)}")
            if top_members:
                mod_data.append("- Key members:")
                for nid in top_members:
                    node = graph.nodes[nid]
                    s = summaries.get(nid, bulk=True)
                    mod_data.append(
                        f"  - `{node.name}` ({node.file_path}:{node.start_line}): {s}"
                    )
            mod_data.append("")

        prompt = (
            f"Generate a **Module Reference** wiki page for this codebase.\n\n"
            f"{chr(10).join(mod_data)}\n"
            "---\n"
            "## Required Sections\n\n"
            "For each listed module:\n"
            "- **Purpose** — what this module does (cite representative `file_path`)\n"
            "- **Internal Structure** — key classes and functions\n"
            "- **External Dependencies** — what it imports\n"
            "- **Exported APIs** — public interface\n\n"
            "Group modules logically. Write in clear, technical Markdown.\n"
        )
        return await self._call_llm(agent, prompt, ctx)

    # ------------------------------------------------------------------
    # Page 0 — Index (generated last, no LLM)
    # ------------------------------------------------------------------

    @staticmethod
    def _gen_page0_index(
        written_pages: List[Tuple[str, str]],
        project_name: str,
        overview_summary: str = "",
    ) -> str:
        """Build the navigation index page without an LLM call."""
        _FIXED_DESCRIPTIONS: Dict[str, str] = {
            "Repository Overview": (
                "System purpose, major subsystems, and module responsibilities."
            ),
            "System Architecture": (
                "Layered architecture, class hierarchies, and module dependency graph."
            ),
            "Key Working Flows": (
                "Cross-cutting execution flows and confidence-scored entry points."
            ),
            "Key Algorithms": (
                "Importance-ranked functions with explanations, pseudocode, and cluster links."
            ),
            "Class Hierarchies": (
                "EXTENDS-based inheritance trees and polymorphism analysis."
            ),
            "Module Reference": (
                "Per-module purpose, structure, dependencies, and exported APIs."
            ),
        }
        lines: List[str] = [
            f"# {project_name} — Wiki Index",
            "",
            "Auto-generated repository wiki from the code graph.",
            "",
        ]
        if overview_summary:
            lines += ["## Repository Summary", "", overview_summary.strip(), "", "---", ""]

        lines += ["## Pages", "", "| Page | Description |", "|------|-------------|"]
        for title, path in written_pages:
            desc = _FIXED_DESCRIPTIONS.get(title, "")
            if not desc:
                if title.startswith("Feature "):
                    cluster = title[len("Feature "):]
                    desc = f"Feature cluster: `{cluster}`."
                else:
                    desc = "—"
            lines.append(f"| [{title}]({path}) | {desc} |")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # LLM invocation
    # ------------------------------------------------------------------

    async def _call_llm(
        self, agent: PydanticRagAgent, prompt: str, ctx: ChatContext,
    ) -> str:
        if len(prompt) > self._MAX_PROMPT_CHARS:
            prompt = (
                prompt[: self._MAX_PROMPT_CHARS - 300]
                + "\n\n... [truncated to fit context limit]\n\n"
                "Please generate based on the data provided above."
            )
        page_ctx = ChatContext(
            project_id=ctx.project_id,
            project_name=ctx.project_name,
            curr_agent_id=ctx.curr_agent_id,
            query=prompt,
            history=[],
            user_id=ctx.user_id,
        )
        resp = await agent.run(page_ctx)
        return resp.response

    # ------------------------------------------------------------------
    # LLM agent builder
    # ------------------------------------------------------------------

    def _build_page_agent(self) -> PydanticRagAgent:
        config = AgentConfig(
            role="Wiki Generator",
            goal="Generate comprehensive, well-structured wiki pages in Markdown.",
            backstory=(
                "You are a technical documentation writer specializing in codebase wikis. "
                "You produce clear, factual, audience-appropriate documentation from "
                "code-graph data."
            ),
            tasks=[TaskConfig(description="Generate wiki page", expected_output="Markdown")],
            max_iter=5,
        )
        return PydanticRagAgent(
            llm_provider=self.llm_provider,
            config=config,
            tools=[],
            mcp_servers=[],
        )

    # ------------------------------------------------------------------
    # File writing
    # ------------------------------------------------------------------

    @staticmethod
    def _to_filename(text: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or "untitled"

    @staticmethod
    def _write_page(
        title: str,
        content: str,
        section: Optional[str] = None,
        subsection: Optional[str] = None,
        output_dir: str | None = None,
    ) -> str:
        from app.modules.intelligence.tools.wiki_tools.write_wiki_page_tool import (
            _write_wiki_page,
        )
        safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or "untitled"
        logger.info(f"Writing wiki page: {output_dir}/{section}/{subsection}/{safe_title}.md")
        return _write_wiki_page(
            section=section,
            subsection=subsection,
            page_title=safe_title,
            content=content,
            output=output_dir,
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def run(self, ctx: ChatContext) -> ChatAgentResponse:
        results: List[str] = []
        async for chunk in self.run_stream(ctx):
            results.append(chunk.response)
        return ChatAgentResponse(response="".join(results), tool_calls=[], citations=[])

    async def run_stream(  # noqa: C901
        self, ctx: ChatContext
    ) -> AsyncGenerator[ChatAgentResponse, None]:
        project_id = ctx.project_id
        project_name = ctx.project_name or "project"

        output_dir: str | None = None
        if ctx.additional_context:
            try:
                extra = json.loads(ctx.additional_context)
                output_dir = extra.get("output") or None
            except (json.JSONDecodeError, TypeError):
                pass

        def _yield(msg: str) -> ChatAgentResponse:
            return ChatAgentResponse(response=msg, tool_calls=[], citations=[])

        section = "Project Overview"
        subsection = f"Wiki {self._to_filename(project_name)}"

        # ── Stage 1: Load graph ──────────────────────────────────────
        yield _yield(f"Loading code graph for `{project_name}`...\n")
        t0 = time.time()
        graph = self._load_graph(project_id)
        if not graph.nodes:
            yield _yield(
                "No nodes found in the code graph. "
                "Ensure the repository has been parsed.\n"
            )
            return
        yield _yield(
            f"   Loaded {len(graph.nodes)} nodes, {len(graph.edges)} edges "
            f"({graph.language}) in {time.time() - t0:.1f}s\n\n"
        )

        # ── Stage 2: Build derived views ─────────────────────────────
        yield _yield("Building derived graph views...\n")
        t1 = time.time()
        structural = self._build_structural_view(graph)
        call_graph = self._build_call_graph(graph)
        import_graph = self._build_import_graph(graph)
        inheritance = self._build_inheritance_view(graph)
        yield _yield(
            f"   STG: {structural.number_of_nodes()} nodes, "
            f"CG: {call_graph.number_of_nodes()} nodes, "
            f"DG: {import_graph.number_of_nodes()} nodes, "
            f"IG: {inheritance.number_of_nodes()} nodes "
            f"({time.time() - t1:.1f}s)\n"
        )

        # ── Stage 3: Auxiliary structures ────────────────────────────
        yield _yield("Computing auxiliary structures...\n")
        t2 = time.time()
        summaries = NodeSummaryCache(graph.nodes)
        clusters = _structure_first_clusters(graph, graph.contains_parent)
        entry_points = _score_entry_points(
            graph, call_graph, inheritance, graph.language, graph.contains_parent
        )
        flow_to_clusters, cluster_to_flows = _assign_flows_to_clusters(
            entry_points, clusters, call_graph, graph
        )
        entry_points_by_id: Dict[str, Tuple[str, float]] = {
            ep_id: (ep_name, conf) for ep_name, ep_id, conf in entry_points
        }
        yield _yield(
            f"   {len(clusters)} clusters, {len(entry_points)} entry points "
            f"({time.time() - t2:.1f}s)\n\n"
        )

        agent = self._build_page_agent()
        all_written: List[Tuple[str, str]] = []   # (title, path)
        overview_summary: str = ""

        # Build feature page list (skip singleton clusters)
        feature_clusters = [
            (ckey, members)
            for ckey, members in sorted(clusters.items(), key=lambda x: -len(x[1]))
            if len(members) >= 2
        ]

        # Build parent-cluster display map: for module::a/b/c clusters, detect if
        # module::a/b exists in the feature set — if so, c is a sub-cluster of a/b.
        _feature_ckeys: Set[str] = {ckey for ckey, _ in feature_clusters}
        def _parent_display(ckey: str) -> str:
            """Return parent cluster display name if ckey is a sub-module, else ''."""
            if "::" not in ckey:
                return ""
            prefix, path = ckey.split("::", 1)
            if prefix != "module":
                return ""
            parts = path.split("/")
            for n in range(len(parts) - 1, 0, -1):
                parent_key = "module::" + "/".join(parts[:n])
                if parent_key in _feature_ckeys:
                    return _cluster_display_name(parent_key)
            return ""

        total_pages = (
            4  # module ref, hierarchies, overview, architecture
            + len(feature_clusters)
            + 2  # global flows, algorithms
            + 1  # index
        )

        # Can't use async generator inside another easily — inline the loop instead
        idx = 0

        # Inline page generation to avoid nested async generator complexity
        def _advance(title: str) -> str:
            nonlocal idx
            idx += 1
            return f"[{idx}/{total_pages}] Generating: {title}...\n"

        # ── Fixed pages (7 → 6 → 1 → 2) ────────────────────────────
        for title, coro in [
            ("Module Reference", self._gen_page7_modules(
                graph, structural, import_graph, summaries, agent, ctx)),
            ("Class Hierarchies", self._gen_page6_class_hierarchies(
                graph, inheritance, summaries, agent, ctx)),
            ("Repository Overview", self._gen_page1_overview(
                graph, import_graph, structural, summaries, agent, ctx)),
            ("System Architecture", self._gen_page2_architecture(
                graph, import_graph, structural, inheritance, summaries, agent, ctx)),
        ]:
            yield _yield(_advance(title))
            try:
                content = await coro
                if content.strip():
                    result = self._write_page(title, content,
                                              output_dir=output_dir)
                    all_written.append((title, result))
                    if title == "Repository Overview":
                        overview_summary = content[:600]
                    yield _yield(f"   ✓ {title} → {result}\n")
                else:
                    yield _yield(f"   ⚠ {title}: empty result — skipped\n")
            except Exception as exc:
                logger.exception("WikiGenerationAgent: page '%s' failed", title)
                yield _yield(f"   ✗ {title}: {exc}\n")

        # ── Feature pages (one per cluster) ──────────────────────────
        for ckey, members in feature_clusters:
            display = _cluster_display_name(ckey)
            title = f"Feature {display}"
            yield _yield(_advance(title))
            try:
                content = await self._gen_feature_page(
                    ckey, members, graph, call_graph, import_graph,
                    summaries, cluster_to_flows, entry_points_by_id, agent, ctx,
                )
                if content.strip():
                    # Sub-clusters (module::a/b/c where module::a/b exists) are written
                    # into a subfolder named after their parent cluster display name.
                    parent = _parent_display(ckey)
                    feat_subsection = parent if parent else None
                    result = self._write_page(
                        title=title, content=content,
                        section="features",
                        subsection=feat_subsection,
                        output_dir=output_dir,
                    )
                    all_written.append((title, result))
                    yield _yield(f"   ✓ {title} → {result}\n")
                else:
                    yield _yield(f"   ⚠ {title}: empty result — skipped\n")
            except Exception as exc:
                logger.exception("WikiGenerationAgent: feature page '%s' failed", title)
                yield _yield(f"   ✗ {title}: {exc}\n")

        # ── Global flows ─────────────────────────────────────────────
        title = "Key Working Flows"
        yield _yield(_advance(title))
        try:
            content = await self._gen_global_flows(
                entry_points, graph, call_graph, clusters, flow_to_clusters,
                import_graph, summaries, agent, ctx,
            )
            if content.strip():
                result = self._write_page(title, content,
                                          output_dir=output_dir)
                all_written.append((title, result))
                yield _yield(f"   ✓ {title} → {result}\n")
            else:
                yield _yield(f"   ⚠ {title}: empty result — skipped\n")
        except Exception as exc:
            logger.exception("WikiGenerationAgent: page '%s' failed", title)
            yield _yield(f"   ✗ {title}: {exc}\n")

        # ── Key Algorithms ────────────────────────────────────────────
        title = "Key Algorithms"
        yield _yield(_advance(title))
        try:
            content = await self._gen_page5_algorithms(
                graph, call_graph, inheritance, import_graph,
                clusters, summaries, agent, ctx,
                section, subsection, output_dir,
            )
            if content.strip():
                result = self._write_page(title, content,
                                          output_dir=output_dir)
                all_written.append((title, result))
                yield _yield(f"   ✓ {title} → {result}\n")
            else:
                yield _yield(f"   ⚠ {title}: empty result — skipped\n")
        except Exception as exc:
            logger.exception("WikiGenerationAgent: page '%s' failed", title)
            yield _yield(f"   ✗ {title}: {exc}\n")

        # ── Index (last) ──────────────────────────────────────────────
        title = "Index"
        idx += 1
        yield _yield(f"[{idx}/{total_pages}] Generating: {title}...\n")
        try:
            content = self._gen_page0_index(all_written, project_name, overview_summary)
            result = self._write_page(title, content,
                                      output_dir=output_dir)
            all_written.append((title, result))
            yield _yield(f"   ✓ {title} → {result}\n")
        except Exception as exc:
            logger.exception("WikiGenerationAgent: Index page failed")
            yield _yield(f"   ✗ Index: {exc}\n")

        # ── Summary ───────────────────────────────────────────────────
        total_time = time.time() - t0
        summary = [
            f"\nWiki generation complete for `{project_name}`\!\n\n",
            f"**{len(all_written)} of {total_pages} pages written** in {total_time:.1f}s:\n",
        ]
        for t, _ in all_written:
            summary.append(f"   - {t}\n")
        yield _yield("".join(summary))


# ===========================================================================
# Graph analysis helpers (pure functions, no I/O)
# ===========================================================================


def _build_contains_maps(
    edges: List[GraphEdge],
) -> Tuple[Dict[str, str], Dict[str, Set[str]]]:
    """Build parent (child→parent) and children (parent→children) maps from
    CONTAINS edges in O(E).  First parent wins for each child."""
    parent: Dict[str, str] = {}
    children: Dict[str, Set[str]] = defaultdict(set)
    for edge in edges:
        if edge.edge_type == "CONTAINS":
            if edge.target_id not in parent:
                parent[edge.target_id] = edge.source_id
            children[edge.source_id].add(edge.target_id)
    return parent, {k: v for k, v in children.items()}


def _find_innermost_namespace(
    node_id: str,
    nodes: Dict[str, GraphNode],
    contains_parent: Dict[str, str],
) -> Optional[str]:
    """Return name of the innermost NAMESPACE ancestor of node_id via contains_parent."""
    current = node_id
    best: Optional[str] = None
    visited: Set[str] = set()
    while current in contains_parent:
        visited.add(current)
        p = contains_parent[current]
        if p in visited:
            break
        if p in nodes and nodes[p].node_type == "NAMESPACE":
            best = nodes[p].name
        current = p
    return best


def _compute_scc_layers(
    dg: nx.DiGraph,
) -> Tuple[Dict[str, int], Dict[str, int]]:
    """Assign layer numbers to modules using SCC condensation (§2.6).

    Handles import cycles by condensing SCCs to a DAG first, then layering.
    Returns (module→layer, module→scc_node_index).
    """
    if dg.number_of_nodes() == 0:
        return {}, {}
    try:
        condensed = nx.condensation(dg)
        scc_map: Dict[str, int] = {}
        for scc_node in condensed.nodes():
            for m in condensed.nodes[scc_node]["members"]:
                scc_map[m] = scc_node

        in_deg = dict(condensed.in_degree())
        frontier = [n for n, d in in_deg.items() if d == 0]
        scc_layers: Dict[int, int] = {n: 0 for n in frontier}
        visited = set(frontier)
        while frontier:
            nxt = []
            for node in frontier:
                for _, tgt in condensed.out_edges(node):
                    if tgt not in visited:
                        visited.add(tgt)
                        scc_layers[tgt] = scc_layers.get(node, 0) + 1
                        nxt.append(tgt)
            frontier = nxt
        for n in condensed.nodes():
            if n not in scc_layers:
                scc_layers[n] = 3

        layers: Dict[str, int] = {
            mod: scc_layers.get(scc_node, 0) for mod, scc_node in scc_map.items()
        }
        return layers, scc_map
    except Exception:
        return {n: 0 for n in dg.nodes()}, {}


def _find_root_classes(ig: nx.DiGraph) -> List[str]:
    """Return node_ids with zero in-degree in EXTENDS (roots of hierarchies)."""
    in_deg = dict(ig.in_degree())
    return [n for n, d in in_deg.items() if d == 0]


def _hierarchy_depth(ig: nx.DiGraph, root: str) -> int:
    """Maximum depth from root down the EXTENDS tree."""
    try:
        lengths = nx.single_source_shortest_path_length(ig, root)
        return max(lengths.values()) if lengths else 0
    except Exception:
        return 0


def _cluster_display_name(cluster_key: str) -> str:
    """Convert 'class::Parser' → 'Parser', 'module::app/svc' → 'app_svc'."""
    if "::" in cluster_key:
        _, name = cluster_key.split("::", 1)
        return re.sub(r"[/\\]+", "_", name).strip("_") or name
    return cluster_key


def _structure_first_clusters(
    graph: CodeGraph,
    contains_parent: Dict[str, str],
) -> Dict[str, Set[str]]:
    """Group FUNCTION/CLASS nodes by enclosing CLASS → module_id → directory.

    Uses the pre-built contains_parent map (O(depth) per node, not O(E)).
    """
    clusters: Dict[str, Set[str]] = defaultdict(set)
    for nid, node in graph.nodes.items():
        if node.node_type not in ("FUNCTION", "CLASS"):
            continue

        key: Optional[str] = None
        current = nid
        visited: Set[str] = set()
        while current in contains_parent:
            visited.add(current)
            pid = contains_parent[current]
            if pid in visited:
                break
            parent_node = graph.nodes.get(pid)
            if parent_node and parent_node.node_type == "CLASS":
                key = f"class::{parent_node.name}"
                break
            current = pid

        if key is None:
            key = f"module::{node.module_id}"
        if key == "module::<root>":
            key = f"dir::{str(Path(node.file_path).parent)}"

        clusters[key].add(nid)
    return dict(clusters)


def _score_entry_points(
    graph: CodeGraph,
    call_graph: nx.DiGraph,
    inheritance: nx.DiGraph,
    language: str,
    contains_parent: Dict[str, str],
) -> List[Tuple[str, str, float]]:
    """Score entry-point candidates per plan §3+4 Step C.

    Returns list of (name, node_id, confidence) sorted by descending confidence.
    """
    if call_graph.number_of_nodes() == 0:
        return []

    in_deg = dict(call_graph.in_degree())
    ig_root_class_ids: Set[str] = set()
    if inheritance.number_of_nodes() > 0:
        ig_root_class_ids = {n for n, d in inheritance.in_degree() if d == 0}

    scored: List[Tuple[str, str, float]] = []
    for nid in call_graph.nodes():
        node = graph.nodes.get(nid)
        if not node or node.node_type != "FUNCTION":
            continue

        name = node.name
        name_lower = name.lower()
        score: float = 0.0

        if re.search(r"\bmain\b", name_lower):
            score = 1.0
        elif language == "python" and node.text and re.search(
                r"@\s*(route|app\.|cli\.|command|task)", node.text):
            score = 0.9
        elif language == "cpp" and any(
                node.file_path.endswith(e) for e in (".h", ".hpp")):
            parent_id = contains_parent.get(nid)
            parent_node = graph.nodes.get(parent_id) if parent_id else None
            if not parent_node or parent_node.node_type != "CLASS":
                score = 0.8
            elif parent_id in ig_root_class_ids and in_deg.get(nid, 1) == 0:
                score = 0.7
        elif in_deg.get(nid, 1) == 0:
            score = 0.5

        if score < 0.5:
            continue

        if re.search(r"(init|run|start|handle|process|execute)", name_lower):
            score = min(1.0, score + 0.1)

        if name.startswith("_") and score < 0.8:
            continue

        scored.append((name, nid, score))

    scored.sort(key=lambda x: (-x[2], x[0]))
    return scored[:15]


def _assign_flows_to_clusters(
    entry_points: List[Tuple[str, str, float]],
    clusters: Dict[str, Set[str]],
    call_graph: nx.DiGraph,
    graph: CodeGraph,
) -> Tuple[Dict[str, List[str]], Dict[str, List[str]]]:
    """Compute BFS path per entry point and record cluster visits.

    Returns (flow_to_clusters, cluster_to_flows).  Computed once; shared by
    both feature pages (intra-cluster) and the global flows page.
    """
    node_to_cluster: Dict[str, str] = {
        nid: ckey for ckey, members in clusters.items() for nid in members
    }
    flow_to_clusters: Dict[str, List[str]] = {}
    cluster_to_flows: Dict[str, List[str]] = defaultdict(list)

    for _ep_name, ep_id, _conf in entry_points:
        path = _weighted_bfs(call_graph, ep_id, graph, node_to_cluster)
        seen_clusters: List[str] = []
        seen_set: Set[str] = set()
        for nid in path:
            c = node_to_cluster.get(nid, "")
            if c and c not in seen_set:
                seen_set.add(c)
                seen_clusters.append(c)
        flow_to_clusters[ep_id] = seen_clusters
        for c in seen_clusters:
            cluster_to_flows[c].append(ep_id)

    return flow_to_clusters, dict(cluster_to_flows)


def _weighted_bfs(
    call_graph: nx.DiGraph,
    start_id: str,
    graph: CodeGraph,
    node_to_cluster: Dict[str, str],
    max_depth: int = 5,
    max_nodes: int = 20,
) -> List[str]:
    """Weighted BFS per plan §3+4 Step D.

    Edge weights: +2 same cluster, +2 same module, −1 utility name, −2 cross-module.
    Higher cumulative weight = explored first (max-priority via min-heap negation).
    """
    if start_id not in call_graph:
        return [start_id]

    # (neg_cumulative_weight, depth, counter, node_id)
    counter = 0
    heap: List[Tuple[int, int, int, str]] = [(0, 0, counter, start_id)]
    visited_order: List[str] = [start_id]
    visited_set: Set[str] = {start_id}

    while heap and len(visited_order) < max_nodes:
        neg_w, depth, _ctr, fid = heapq.heappop(heap)
        if depth >= max_depth:
            continue

        src_node = graph.nodes.get(fid)
        src_cluster = node_to_cluster.get(fid, "")
        src_module = src_node.module_id if src_node else ""

        for _, tgt in call_graph.out_edges(fid):
            if tgt in visited_set:
                continue
            tgt_node = graph.nodes.get(tgt)
            if not tgt_node:
                continue
            tgt_name = tgt_node.name.lower()
            tgt_cluster = node_to_cluster.get(tgt, "")
            tgt_module = tgt_node.module_id

            weight = 0
            if tgt_cluster and tgt_cluster == src_cluster:
                weight += 2
            if tgt_module and tgt_module == src_module:
                weight += 2
            if re.search(r"util|helper|common", tgt_name):
                weight -= 1
            if tgt_module != src_module:
                weight -= 2

            visited_order.append(tgt)
            visited_set.add(tgt)
            counter += 1
            heapq.heappush(heap, (neg_w - weight, depth + 1, counter, tgt))

            if len(visited_order) >= max_nodes:
                break

    return visited_order


def _rank_functions(
    graph: CodeGraph,
    call_graph: nx.DiGraph,
    inheritance: nx.DiGraph,
    import_graph: nx.DiGraph,
) -> List[Tuple[str, float]]:
    """Rank FUNCTION nodes by importance score (plan §Page 5).

    Uses graph.contains_parent for O(1) parent-class lookup — no edge scan.
    """
    if call_graph.number_of_nodes() == 0:
        return []

    try:
        pr = nx.pagerank(call_graph, alpha=0.85, max_iter=50)
    except Exception:
        pr = {n: 0.0 for n in call_graph.nodes()}

    in_deg = dict(call_graph.in_degree())
    max_in = max(in_deg.values()) if in_deg else 1

    cross_mod: Dict[str, int] = defaultdict(int)
    for s, t in call_graph.edges():
        sn = graph.nodes.get(s)
        tn = graph.nodes.get(t)
        if sn and tn and sn.module_id != tn.module_id:
            cross_mod[t] += 1
    max_cross = max(cross_mod.values()) if cross_mod else 1

    inh_in = dict(inheritance.in_degree())
    inh_out = dict(inheritance.out_degree())
    max_inh = max(
        max(inh_in.values(), default=1),
        max(inh_out.values(), default=1),
        1,
    )

    max_span = max(
        (n.end_line - n.start_line
         for n in graph.nodes.values()
         if n.node_type == "FUNCTION" and n.end_line > n.start_line),
        default=1,
    )

    scores: Dict[str, float] = {}
    for nid, node in graph.nodes.items():
        if node.node_type != "FUNCTION":
            continue

        # O(1) parent-class lookup via pre-built map (§2.3)
        parent_id = graph.contains_parent.get(nid)
        parent_node = graph.nodes.get(parent_id) if parent_id else None
        inh_score = 0.0
        if parent_node and parent_node.node_type == "CLASS" and parent_id:
            inh_score = (
                inh_in.get(parent_id, 0) + inh_out.get(parent_id, 0)
            ) / max_inh

        span = max(node.end_line - node.start_line, 0)
        size_score = min(span / max_span, 1.0)

        scores[nid] = (
            0.25 * pr.get(nid, 0.0)
            + 0.20 * (in_deg.get(nid, 0) / max_in)
            + 0.20 * (cross_mod.get(nid, 0) / max_cross)
            + 0.20 * inh_score
            + 0.15 * size_score
        )

    return sorted(scores.items(), key=lambda x: -x[1])
