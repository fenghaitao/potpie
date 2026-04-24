"""SimicsDeviceWikiAgent — Generate comprehensive wiki documentation for a
Simics DML device model by traversing its code knowledge graph.

The agent queries the Neo4j graph for all structural information about a DML
device (DEVICE, BANK, REGISTER, FIELD, PORT, CONNECT, EVENT, TEMPLATE, METHOD
nodes and their CONTAINS / EXTENDS / IMPORTS / REFERENCES edges) and then uses
an LLM to produce a set of focused Markdown wiki pages.

Method call graph analysis (REFERENCES edges) is used internally to identify
hardware features and enrich page content — it is NOT a separate wiki page.

Wiki structure mirrors Intel IP Hardware Abstract Specification (HAS) conventions:
  1. Overview and Functional Description  (purpose, block diagram, feature list)
  2. Architecture and System Context      (data paths, clock/reset domains, hierarchy)
  3. Interfaces — Input (PORT)            (signal list, protocol, timing)
  4. Interfaces — Output (CONNECT)        (signal list, protocol, timing)
  5. Register Description                 (register map, bit-field tables, access types)
  6. Functional Flows and Use Cases       (init, power-on, interrupt, DMA sequences)
  7. Power Management                     (power states, sequences, clock/reset domains)
  8. Error Handling                       (error conditions, status registers, recovery)
  9. Sideband Bus Implementation          (GPSB/PMSB opcode catalogue, per-opcode flows)
 10. Feature: <name>  (one page per identified hardware feature)
 11. Active Registers and Side-Effects    (registers with DML callbacks)
 12. Hardware-Software Programming Guide  (driver init → runtime → shutdown)

All pages are written to .repowiki/en/content/Simics Device/<device_name>/
"""

import re
from dataclasses import dataclass, field
from typing import Any, AsyncGenerator, Dict, List, Optional

from neo4j import GraphDatabase
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.agents.chat_agents.agent_config import (
    AgentConfig,
    TaskConfig,
)
from app.modules.intelligence.agents.chat_agents.pydantic_agent import PydanticRagAgent
from app.modules.intelligence.agents.chat_agent import (
    ChatAgent,
    ChatAgentResponse,
    ChatContext,
)
from app.modules.intelligence.prompts.prompt_service import PromptService
from app.modules.intelligence.provider.provider_service import ProviderService
from app.modules.intelligence.tools.tool_service import ToolService
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)


# ---------------------------------------------------------------------------
# Graph data containers
# ---------------------------------------------------------------------------

@dataclass
class GraphNode:
    """Lightweight representation of a Neo4j NODE."""
    node_id: str
    name: str
    node_type: str
    file_path: str
    text: str
    start_line: int = 0
    end_line: int = 0


@dataclass
class DeviceGraphData:
    """Aggregated code-graph information for one DML device model."""
    device: Optional[GraphNode] = None
    # Nodes directly contained by the device (top-level children)
    direct_children: List[GraphNode] = field(default_factory=list)
    # Templates the device extends
    device_templates: List[GraphNode] = field(default_factory=list)
    # BANK nodes with their REGISTER / FIELD children
    banks: List[Dict[str, Any]] = field(default_factory=list)
    # PORT nodes with their methods and interface names
    ports: List[Dict[str, Any]] = field(default_factory=list)
    # CONNECT nodes with their methods and interface names
    connects: List[Dict[str, Any]] = field(default_factory=list)
    # EVENT nodes with their methods
    events: List[Dict[str, Any]] = field(default_factory=list)
    # All TEMPLATE nodes reachable via EXTENDS from device subtree
    templates: List[Dict[str, Any]] = field(default_factory=list)
    # REGISTER/BANK nodes that have METHOD children (for HW/SW workflow)
    register_methods: List[Dict[str, Any]] = field(default_factory=list)
    # Registers with direct or field-level METHOD implementations (side-effect registers)
    active_registers: List[Dict[str, Any]] = field(default_factory=list)
    # Sideband (GPSB/PMSB) PORT nodes
    sideband_ports: List[Dict[str, Any]] = field(default_factory=list)
    # Sideband CONNECT nodes (device-initiated sideband transactions)
    sideband_connects: List[Dict[str, Any]] = field(default_factory=list)
    # Imported file paths (FILE → IMPORTS → FILE)
    imported_files: List[str] = field(default_factory=list)
    # Device entry file path
    entry_file: str = ""
    # Power-management related nodes: registers/ports/events whose name contains
    # power-state keywords (pwrgd, pwr_ok, power, pm_, q_channel, etc.)
    power_nodes: List[Dict[str, Any]] = field(default_factory=list)
    # Error/status registers: registers whose name contains error/status keywords
    error_registers: List[Dict[str, Any]] = field(default_factory=list)
    # Reset-related nodes: ports/connects/events/registers related to reset signals
    reset_nodes: List[Dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

class SimicsDeviceWikiAgent(ChatAgent):
    """Generate comprehensive Simics DML device wiki from the code graph."""

    # Hard character cap on any individual LLM prompt.
    # At ~3.5 chars/token: 130 000 chars ≈ 37 000 input tokens.
    # Adding 14 000 max_tokens for output → ~51 000 total, safely under
    # the 64 000-token limit of github_copilot/gpt-4o.
    _MAX_PROMPT_CHARS: int = 130_000

    # Budget reserved for the data section of the register-banks prompt.
    # The remaining ~27 000 chars are used for the fixed header/instructions.
    _REGISTER_DATA_BUDGET: int = 100_000

    def __init__(
        self,
        llm_provider: ProviderService,
        tools_provider: ToolService,
        prompt_provider: PromptService,
    ):
        self.llm_provider = llm_provider
        self.tools_provider = tools_provider
        self.prompt_provider = prompt_provider
        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

    # ------------------------------------------------------------------
    # Neo4j helpers
    # ------------------------------------------------------------------

    def _run_query(self, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Execute a read-only Cypher query and return rows as dicts."""
        with self._driver.session() as session:
            result = session.run(cypher, params)  # type: ignore[arg-type]
            return [dict(record) for record in result]

    @staticmethod
    def _to_node(row: Dict[str, Any]) -> GraphNode:
        return GraphNode(
            node_id=row.get("id", ""),
            name=row.get("name", ""),
            node_type=row.get("type", ""),
            file_path=row.get("file", ""),
            text=row.get("text", "") or "",
            start_line=row.get("start_line", 0) or 0,
            end_line=row.get("end_line", 0) or 0,
        )

    # ------------------------------------------------------------------
    # Graph traversal
    # ------------------------------------------------------------------

    def _collect_graph_data(self, project_id: str) -> DeviceGraphData:
        """Traverse the code graph and collect all device-model information."""
        data = DeviceGraphData()
        pid = {"project_id": project_id}

        # 1. Find the DEVICE node (there should be exactly one per model)
        rows = self._run_query(
            """
            MATCH (d:NODE {repoId: $project_id})
            WHERE d.type = 'DEVICE'
            RETURN d.node_id AS id, d.name AS name, d.type AS type,
                   d.file_path AS file, d.text AS text,
                   d.start_line AS start_line, d.end_line AS end_line
            LIMIT 1
            """,
            pid,
        )
        if not rows:
            logger.warning("SimicsDeviceWikiAgent: no DEVICE node found for project %s", project_id)
            return data
        data.device = self._to_node(rows[0])
        data.entry_file = data.device.file_path

        # 2. Direct children of the device (CONTAINS edges)
        rows = self._run_query(
            """
            MATCH (d:NODE {repoId: $project_id, type: 'DEVICE'})-[:CONTAINS]->(c:NODE {repoId: $project_id})
            RETURN c.node_id AS id, c.type AS type, c.name AS name,
                   c.file_path AS file, c.text AS text,
                   c.start_line AS start_line, c.end_line AS end_line
            ORDER BY c.type, c.name
            """,
            pid,
        )
        data.direct_children = [self._to_node(r) for r in rows]

        # 3. Templates the device extends directly
        rows = self._run_query(
            """
            MATCH (d:NODE {repoId: $project_id, type: 'DEVICE'})-[:EXTENDS]->(t:NODE {repoId: $project_id})
            RETURN t.node_id AS id, t.type AS type, t.name AS name,
                   t.file_path AS file, t.text AS text,
                   t.start_line AS start_line, t.end_line AS end_line
            ORDER BY t.name
            """,
            pid,
        )
        data.device_templates = [self._to_node(r) for r in rows]

        # 4. Imported files (transitively through FILE nodes)
        rows = self._run_query(
            """
            MATCH (f:NODE {repoId: $project_id, type: 'FILE'})-[:IMPORTS]->(g:NODE {repoId: $project_id, type: 'FILE'})
            RETURN DISTINCT g.file_path AS imported_file
            ORDER BY g.file_path
            """,
            pid,
        )
        data.imported_files = [r["imported_file"] for r in rows if r.get("imported_file")]

        # 5. BANK → REGISTER → FIELD hierarchy (with methods on each level)
        bank_rows = self._run_query(
            """
            MATCH (b:NODE {repoId: $project_id, type: 'BANK'})
            RETURN b.node_id AS id, b.name AS name, b.text AS text, b.file_path AS file
            ORDER BY b.name
            """,
            pid,
        )
        for br in bank_rows:
            bank_entry: Dict[str, Any] = {
                "id": br["id"],
                "name": br["name"],
                "text": br.get("text", "") or "",
                "file": br.get("file", ""),
                "registers": [],
                "methods": [],
            }
            # Methods on the bank itself
            m_rows = self._run_query(
                """
                MATCH (b:NODE {repoId: $project_id, node_id: $bank_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text
                """,
                {**pid, "bank_id": br["id"]},
            )
            bank_entry["methods"] = [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in m_rows]
            # Registers
            reg_rows = self._run_query(
                """
                MATCH (b:NODE {repoId: $project_id, node_id: $bank_id})-[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
                RETURN r.node_id AS id, r.name AS name, r.text AS text, r.file_path AS file
                ORDER BY r.name
                """,
                {**pid, "bank_id": br["id"]},
            )
            for rr in reg_rows:
                reg_entry: Dict[str, Any] = {
                    "id": rr["id"],
                    "name": rr["name"],
                    "text": rr.get("text", "") or "",
                    "file": rr.get("file", ""),
                    "fields": [],
                    "methods": [],
                }
                # Fields
                f_rows = self._run_query(
                    """
                    MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                    RETURN f.node_id AS id, f.name AS name, f.text AS text
                    ORDER BY f.name
                    """,
                    {**pid, "reg_id": rr["id"]},
                )
                reg_entry["fields"] = [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in f_rows]
                # Methods on the register
                rm_rows = self._run_query(
                    """
                    MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                    RETURN m.node_id AS id, m.name AS name, m.text AS text
                    """,
                    {**pid, "reg_id": rr["id"]},
                )
                reg_entry["methods"] = [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in rm_rows]
                bank_entry["registers"].append(reg_entry)
                # Collect register methods for HW/SW section
                if reg_entry["methods"]:
                    data.register_methods.append({
                        "register": rr["name"],
                        "reg_text": rr.get("text", "") or "",
                        "methods": reg_entry["methods"],
                    })
            data.banks.append(bank_entry)

        # 6. PORT nodes with methods and implemented interfaces
        port_rows = self._run_query(
            """
            MATCH (p:NODE {repoId: $project_id, type: 'PORT'})
            RETURN p.node_id AS id, p.name AS name, p.text AS text, p.file_path AS file
            ORDER BY p.name
            """,
            pid,
        )
        for pr in port_rows:
            m_rows = self._run_query(
                """
                MATCH (p:NODE {repoId: $project_id, node_id: $port_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text
                """,
                {**pid, "port_id": pr["id"]},
            )
            i_rows = self._run_query(
                """
                MATCH (p:NODE {repoId: $project_id, node_id: $port_id})-[:EXTENDS]->(i:NODE {repoId: $project_id})
                RETURN i.name AS name, i.type AS type
                """,
                {**pid, "port_id": pr["id"]},
            )
            data.ports.append({
                "id": pr["id"],
                "name": pr["name"],
                "text": pr.get("text", "") or "",
                "file": pr.get("file", ""),
                "methods": [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in m_rows],
                "implements": [{"name": r["name"], "type": r.get("type", "")} for r in i_rows],
            })

        # 7. CONNECT nodes with methods and connected interfaces
        con_rows = self._run_query(
            """
            MATCH (c:NODE {repoId: $project_id, type: 'CONNECT'})
            RETURN c.node_id AS id, c.name AS name, c.text AS text, c.file_path AS file
            ORDER BY c.name
            """,
            pid,
        )
        for cr in con_rows:
            m_rows = self._run_query(
                """
                MATCH (c:NODE {repoId: $project_id, node_id: $con_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text
                """,
                {**pid, "con_id": cr["id"]},
            )
            i_rows = self._run_query(
                """
                MATCH (c:NODE {repoId: $project_id, node_id: $con_id})-[:EXTENDS]->(i:NODE {repoId: $project_id})
                RETURN i.name AS name, i.type AS type
                """,
                {**pid, "con_id": cr["id"]},
            )
            data.connects.append({
                "id": cr["id"],
                "name": cr["name"],
                "text": cr.get("text", "") or "",
                "file": cr.get("file", ""),
                "methods": [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in m_rows],
                "interfaces": [{"name": r["name"], "type": r.get("type", "")} for r in i_rows],
            })

        # 8. EVENT nodes with their event() method
        evt_rows = self._run_query(
            """
            MATCH (e:NODE {repoId: $project_id, type: 'EVENT'})
            RETURN e.node_id AS id, e.name AS name, e.text AS text, e.file_path AS file
            ORDER BY e.name
            """,
            pid,
        )
        for er in evt_rows:
            m_rows = self._run_query(
                """
                MATCH (e:NODE {repoId: $project_id, node_id: $evt_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text
                """,
                {**pid, "evt_id": er["id"]},
            )
            data.events.append({
                "id": er["id"],
                "name": er["name"],
                "text": er.get("text", "") or "",
                "file": er.get("file", ""),
                "methods": [{"id": r["id"], "name": r["name"], "text": r.get("text","") or ""} for r in m_rows],
            })

        # 9. All TEMPLATE nodes reachable via EXTENDS from any node in the device subtree
        t_rows = self._run_query(
            """
            MATCH (n:NODE {repoId: $project_id})-[:EXTENDS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
            WITH DISTINCT t
            OPTIONAL MATCH (t)-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN DISTINCT t.node_id AS id, t.name AS name, t.text AS text,
                   t.file_path AS file,
                   collect(DISTINCT {id: m.node_id, name: m.name, text: m.text}) AS methods
            ORDER BY t.name
            """,
            pid,
        )
        data.templates = list(t_rows)

        # 10. Active registers: registers that directly CONTAIN FUNCTION nodes
        #     OR contain FIELD nodes that CONTAIN FUNCTION nodes.  These are
        #     registers with implemented side-effects and are the most important
        #     for HW/SW interaction documentation.
        ar_rows = self._run_query(
            """
            MATCH (b:NODE {repoId: $project_id, type: 'BANK'})-[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
            WHERE (r)-[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FUNCTION'})
               OR (r)-[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN r.node_id AS id, r.name AS name, r.text AS text,
                   r.file_path AS file, b.name AS bank_name
            ORDER BY b.name, r.name
            """,
            pid,
        )
        for ar in ar_rows:
            # Direct register-level methods
            rm_rows = self._run_query(
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text
                """,
                {**pid, "reg_id": ar["id"]},
            )
            # Field-level methods (field → method)
            fm_rows = self._run_query(
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                      -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN f.name AS field_name, m.node_id AS id, m.name AS name, m.text AS text
                ORDER BY f.name, m.name
                """,
                {**pid, "reg_id": ar["id"]},
            )
            # Group field methods by field name
            field_methods: Dict[str, List[Dict]] = {}
            for fmr in fm_rows:
                fn = self._short(fmr.get("field_name", ""))
                field_methods.setdefault(fn, []).append({
                    "id": fmr["id"],
                    "name": fmr["name"],
                    "text": fmr.get("text", "") or "",
                })
            data.active_registers.append({
                "id": ar["id"],
                "name": ar["name"],
                "bank": ar.get("bank_name", ""),
                "text": ar.get("text", "") or "",
                "file": ar.get("file", ""),
                "methods": [{"id": r["id"], "name": r["name"], "text": r.get("text", "") or ""} for r in rm_rows],
                "field_methods": [
                    {"field": fn, "methods": methods}
                    for fn, methods in field_methods.items()
                ],
            })

        # 11. Sideband (GPSB / PMSB) interfaces ─────────────────────────────
        # Match PORT / CONNECT nodes whose name, or whose extended-interface name,
        # contains 'gpsb' or 'pmsb' (case-insensitive).
        _SB_PATTERNS = ["gpsb", "pmsb"]

        def _is_sideband(name: str, ifaces: List[Dict]) -> bool:
            low = (name or "").lower()
            if any(p in low for p in _SB_PATTERNS):
                return True
            return any(
                p in (r.get("name") or "").lower()
                for r in ifaces
                for p in _SB_PATTERNS
            )

        for p_entry in data.ports:
            if not _is_sideband(p_entry["name"], p_entry.get("implements", [])):
                continue
            # Collect child METHOD nodes (opcode handlers, receive/send callbacks)
            # already fetched inside p_entry["methods"] — reuse them.
            # Also fetch sub-ports / nested FUNCTION nodes one more level deep
            # (some DML models nest opcode handlers under a sub-object inside the port).
            nested_rows = self._run_query(
                """
                MATCH (p:NODE {repoId: $project_id, node_id: $port_id})
                      -[:CONTAINS*1..3]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN DISTINCT m.node_id AS id, m.name AS name, m.text AS text
                ORDER BY m.name
                """,
                {**pid, "port_id": p_entry["id"]},
            )
            # Identify opcode-like methods: those whose name or source text mentions
            # opcode patterns ("opcode", "_op_", "_cmd_", numeric hex patterns)
            opcode_methods = [
                m for m in nested_rows
                if re.search(
                    r"opcode|_op_|_cmd_|0x[0-9a-fA-F]+",
                    (m.get("name") or "") + (m.get("text") or ""),
                )
            ]
            data.sideband_ports.append({
                **p_entry,
                "all_methods": nested_rows,
                "opcode_methods": opcode_methods,
                "bus_type": next(
                    (bp.upper() for bp in _SB_PATTERNS
                     if bp in (p_entry["name"] or "").lower()),
                    next(
                        (bp.upper() for r in p_entry.get("implements", [])
                         for bp in _SB_PATTERNS
                         if bp in (r.get("name") or "").lower()),
                        "SIDEBAND",
                    ),
                ),
            })

        for c_entry in data.connects:
            if not _is_sideband(c_entry["name"], c_entry.get("interfaces", [])):
                continue
            nested_rows = self._run_query(
                """
                MATCH (c:NODE {repoId: $project_id, node_id: $con_id})
                      -[:CONTAINS*1..3]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN DISTINCT m.node_id AS id, m.name AS name, m.text AS text
                ORDER BY m.name
                """,
                {**pid, "con_id": c_entry["id"]},
            )
            opcode_methods = [
                m for m in nested_rows
                if re.search(
                    r"opcode|_op_|_cmd_|0x[0-9a-fA-F]+",
                    (m.get("name") or "") + (m.get("text") or ""),
                )
            ]
            data.sideband_connects.append({
                **c_entry,
                "all_methods": nested_rows,
                "opcode_methods": opcode_methods,
                "bus_type": next(
                    (bp.upper() for bp in _SB_PATTERNS
                     if bp in (c_entry["name"] or "").lower()),
                    next(
                        (bp.upper() for r in c_entry.get("interfaces", [])
                         for bp in _SB_PATTERNS
                         if bp in (r.get("name") or "").lower()),
                        "SIDEBAND",
                    ),
                ),
            })

        # 12. Power-management nodes: registers/ports/events with power-state keywords
        _PM_PATTERNS = ["pwrgd", "pwr_ok", "power", "pm_", "q_channel", "qchannel",
                        "p_state", "c_state", "d_state", "vcc", "vdd", "voltage",
                        "freq", "dvfs", "workpoint", "wp_", "fivr", "pma"]

        def _is_power(name: str) -> bool:
            low = (name or "").lower()
            return any(p in low for p in _PM_PATTERNS)

        for p_entry in data.ports:
            if _is_power(p_entry["name"]):
                data.power_nodes.append({"kind": "PORT", **p_entry})
        for c_entry in data.connects:
            if _is_power(c_entry["name"]):
                data.power_nodes.append({"kind": "CONNECT", **c_entry})
        for e_entry in data.events:
            if _is_power(e_entry["name"]):
                data.power_nodes.append({"kind": "EVENT", **e_entry})
        for b in data.banks:
            for r in b.get("registers", []):
                if _is_power(r.get("name", "")):
                    data.power_nodes.append({"kind": "REGISTER", "bank": b["name"], **r})

        # 13. Error/status registers: registers whose name contains error/status keywords
        _ERR_PATTERNS = ["error", "err_", "_err", "status", "sts_", "_sts", "fault",
                         "fail", "overflow", "underflow", "timeout", "parity", "ecc",
                         "correctable", "uncorrectable", "fatal", "nonfatal"]

        def _is_error(name: str) -> bool:
            low = (name or "").lower()
            return any(p in low for p in _ERR_PATTERNS)

        for b in data.banks:
            for r in b.get("registers", []):
                if _is_error(r.get("name", "")):
                    data.error_registers.append({"bank": b["name"], **r})

        # 14. Reset-related nodes: ports/connects/events/registers related to reset
        _RST_PATTERNS = ["reset", "rst_", "_rst", "pltrst", "pwrgd", "cold_reset",
                         "warm_reset", "srst", "hrst", "por_"]

        def _is_reset(name: str) -> bool:
            low = (name or "").lower()
            return any(p in low for p in _RST_PATTERNS)

        for p_entry in data.ports:
            if _is_reset(p_entry["name"]):
                data.reset_nodes.append({"kind": "PORT", **p_entry})
        for c_entry in data.connects:
            if _is_reset(c_entry["name"]):
                data.reset_nodes.append({"kind": "CONNECT", **c_entry})
        for e_entry in data.events:
            if _is_reset(e_entry["name"]):
                data.reset_nodes.append({"kind": "EVENT", **e_entry})
        for b in data.banks:
            for r in b.get("registers", []):
                if _is_reset(r.get("name", "")):
                    data.reset_nodes.append({"kind": "REGISTER", "bank": b["name"], **r})

        return data

    # ------------------------------------------------------------------
    # Prompt builders
    # ------------------------------------------------------------------

    @staticmethod
    def _short(name: str) -> str:
        """Return the last dot-separated component of a symbol name."""
        return name.rsplit(".", 1)[-1] if name else name

    def _truncate(self, text: str, max_chars: int = 1200) -> str:
        """Truncate source text to avoid flooding the LLM context."""
        if not text:
            return ""
        text = text.strip()
        if len(text) <= max_chars:
            return text
        return text[:max_chars] + "\n... (truncated)"

    def _method_block(self, methods: List[Dict]) -> str:
        if not methods:
            return "  *(no methods)*\n"
        lines = []
        for m in methods:
            short = self._short(m.get("name", ""))
            code = self._truncate(m.get("text", ""), 800)
            lines.append(f"  **`{short}`**:\n  ```dml\n{code}\n  ```\n")
        return "\n".join(lines)

    # ── Page 1: Overview and Functional Description (HAS §1-2) ─────────────

    def _prompt_overview(self, d: DeviceGraphData) -> str:
        dev = d.device
        child_summary = "\n".join(
            f"  - [{c.node_type}] `{self._short(c.name)}`  ({c.file_path}:{c.start_line})"
            for c in d.direct_children
        )
        tmpl_summary = "\n".join(f"  - `{self._short(t.name)}`" for t in d.device_templates)
        imported = "\n".join(f"  - `{f}`" for f in d.imported_files)
        dev_code = self._truncate(dev.text, 2000) if dev else ""

        bank_names = "\n".join(
            f"  - `{self._short(b['name'])}`  ({b.get('file', '')})"
            for b in d.banks
        ) or "  *(none)*"

        port_lines = []
        for p in d.ports:
            impls = ", ".join(
                f"`{r['name']}`" for r in p.get("implements", []) if r.get("name")
            )
            port_lines.append(
                f"  - PORT `{self._short(p['name'])}`"
                + (f"  implements: {impls}" if impls else "")
            )
        input_interfaces = "\n".join(port_lines) or "  *(none)*"

        connect_lines = []
        for c in d.connects:
            ifaces = ", ".join(
                f"`{r['name']}`" for r in c.get("interfaces", []) if r.get("name")
            )
            connect_lines.append(
                f"  - CONNECT `{self._short(c['name'])}`"
                + (f"  interfaces: {ifaces}" if ifaces else "")
            )
        output_interfaces = "\n".join(connect_lines) or "  *(none)*"

        feature_bullets: List[str] = []
        for t in d.device_templates:
            feature_bullets.append(f"  - `{self._short(t.name)}` (template)")
        for p in d.ports:
            feature_bullets.append(f"  - PORT `{self._short(p['name'])}`")
        for e in d.events:
            feature_bullets.append(f"  - EVENT `{self._short(e['name'])}`")
        features_summary = "\n".join(feature_bullets) or "  *(infer from child nodes)*"

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Overview and Functional Description** wiki page in Markdown
for the Simics DML device model described below.  Base all claims strictly on the
provided data.  This page corresponds to HAS sections 1 (Introduction) and 2
(Functional Description).

## Device Information
- **Name:** `{dev.name if dev else "unknown"}`
- **Entry file:** `{d.entry_file}`
- **Source code:**
```dml
{dev_code}
```

## Register Banks (functional blocks)
{bank_names}

## Input Interfaces (PORT — signals received by this device)
{input_interfaces}

## Output Interfaces (CONNECT — signals driven by this device)
{output_interfaces}

## Main Features (templates / ports / events)
{features_summary}

## Direct Children of the Device
{child_summary if child_summary else "  *(none)*"}

## Templates the Device Extends
{tmpl_summary if tmpl_summary else "  *(none)*"}

## Imported Files
{imported if imported else "  *(none)*"}

---
Write the wiki page now.  Required sections (follow HAS conventions):

1. **Introduction** — what physical hardware IP this device models, its role in the
   platform, and the scope of the simulation model (what is and is not modeled)
2. **Functional Overview** — paragraph description of the device's primary functions
3. **Feature List** — bullet list of all hardware features implemented by this model
4. **Block Diagram** — Mermaid `flowchart TD` showing:
   - DEVICE node at the top
   - BANK nodes (functional sub-blocks) below the device
   - PORT nodes (inputs, left side) and CONNECT nodes (outputs, right side)
   - EVENT nodes and key TEMPLATE nodes
   - Use descriptive labels, not just symbol names
5. **Signal Summary Table** — columns: Signal Name | Direction | Interface Type | Description
   (list all PORTs as inputs and all CONNECTs as outputs)
6. **Functional Block Summary** — table: Block (Bank) | Purpose | Key Registers
7. **Source File Map** — table: File | Role / Contents
8. **Simulation Scope** — what aspects of the real hardware are modeled vs. stubbed

IMPORTANT:
- Use raw Markdown, no ```markdown fences.
- If a Mermaid node label contains `()` or spaces, wrap in double-quotes.
- Cite sources as: *Sources: [filename.dml:N]()*
- Write in the precise, technical style of an Intel HAS document.
"""

    # ── Page 2: Architecture and System Context (HAS §3) ────────────────────

    def _prompt_architecture(self, d: DeviceGraphData) -> str:
        """HAS §3 — Architecture: data paths, clock/reset domains, hierarchy."""
        dev = d.device
        dev_code = self._truncate(dev.text, 1500) if dev else ""

        # Summarise banks with their register counts
        bank_summary = "\n".join(
            f"  - `{self._short(b['name'])}`: {len(b.get('registers', []))} register(s)"
            for b in d.banks
        ) or "  *(none)*"

        # Reset-related nodes
        reset_summary = "\n".join(
            f"  - [{n['kind']}] `{self._short(n.get('name',''))}`"
            for n in d.reset_nodes[:20]
        ) or "  *(none identified)*"

        # Power-related nodes
        power_summary = "\n".join(
            f"  - [{n['kind']}] `{self._short(n.get('name',''))}`"
            for n in d.power_nodes[:20]
        ) or "  *(none identified)*"

        # Template hierarchy
        tmpl_summary = "\n".join(
            f"  - `{self._short(t.name)}`  ({t.file_path})"
            for t in d.device_templates
        ) or "  *(none)*"

        imported = "\n".join(f"  - `{f}`" for f in d.imported_files) or "  *(none)*"

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Architecture and System Context** wiki page in Markdown.
This page corresponds to HAS section 3 (Architecture / Block Diagram).

## Device: `{dev.name if dev else "unknown"}`
```dml
{dev_code}
```

## Functional Blocks (Register Banks)
{bank_summary}

## Template Hierarchy (inherited behaviour)
{tmpl_summary}

## Reset-Related Signals and Registers
{reset_summary}

## Power-Related Signals and Registers
{power_summary}

## Imported Files (dependency graph)
{imported}

---
Required sections (follow HAS conventions):

1. **System Context Diagram** — Mermaid `flowchart TD` showing:
   - This device in the centre
   - Connected upstream components (via CONNECT interfaces)
   - Connected downstream components (via PORT interfaces)
   - Clock and reset domains (infer from reset/power node names)
   - Label each arrow with the interface/protocol name
2. **Internal Architecture Diagram** — Mermaid `flowchart TD` showing:
   - Each register bank as a sub-block
   - Data flow between banks (infer from register names and template relationships)
   - Key state machines (FSMs) identified from bank/register names
3. **Clock and Reset Domains** — table: Domain Name | Source Signal | Affected Blocks
   (infer from reset_nodes and power_nodes)
4. **Template Inheritance Hierarchy** — describe what each extended template contributes
   to the device's behaviour
5. **Data Path Description** — narrative description of how data flows through the device
   from input interfaces through internal processing to output interfaces
6. **State Machine Overview** — list all FSMs identified (from bank/register names
   containing 'fsm', 'state', 'seq'), their states, and transitions

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 3: Input Interfaces (PORT) — HAS §4 ────────────────────────────

    def _prompt_input_interfaces(self, d: DeviceGraphData) -> str:
        if not d.ports:
            return ""
        sections = []
        for p in d.ports:
            impls = ", ".join(
                f"`{r['name']}`" for r in p.get("implements", []) if r.get("name")
            )
            sections.append(
                f"### PORT `{self._short(p['name'])}`\n"
                f"- **Full symbol:** `{p['name']}`\n"
                f"- **File:** `{p['file']}`\n"
                f"- **Implements interface:** {impls or '*(none)*'}\n"
                f"- **Source:**\n```dml\n{self._truncate(p['text'], 1200)}\n```\n"
                f"- **Methods:**\n{self._method_block(p['methods'])}"
            )
        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Interfaces — Input Signals (PORT)** wiki page in Markdown.
This page corresponds to HAS section 4 (Interface Description — Inputs).
PORT nodes in DML represent input interfaces: signals or buses that other components
drive into this device.

{chr(10).join(sections)}

---
Required sections (follow HAS signal-description conventions):

1. **Overview** — role of input interfaces in the device's operation; how they are
   connected in a Simics platform configuration
2. **Input Signal Summary Table** — columns:
   Signal Name | Interface Type | Active Level | Description | Source Component
   (infer active level and source from signal name and implemented interface)
3. **Per-Port Details** — for each PORT:
   a. **Signal Description** — what physical signal or bus this models
   b. **Interface Contract** — what the implemented interface requires (protocol)
   c. **Timing / Sequencing** — when this signal is expected to be asserted
      relative to other signals (infer from method callbacks and register names)
   d. **Method Callbacks** — what the device does when the signal is asserted/deasserted
      (document each method: trigger condition → internal action → side effects)
   e. **Sequence Diagram** — Mermaid `sequenceDiagram` for the most important flow
4. **Signal Dependency Matrix** — table showing which input signals affect which
   internal registers or state machines

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 4: Output Interfaces (CONNECT) — HAS §4 ────────────────────────

    def _prompt_output_interfaces(self, d: DeviceGraphData) -> str:
        if not d.connects:
            return ""
        sections = []
        for c in d.connects:
            ifaces = ", ".join(
                f"`{r['name']}`" for r in c.get("interfaces", []) if r.get("name")
            )
            sections.append(
                f"### CONNECT `{self._short(c['name'])}`\n"
                f"- **Full symbol:** `{c['name']}`\n"
                f"- **File:** `{c['file']}`\n"
                f"- **Connected interface/target:** {ifaces or '*(none found)*'}\n"
                f"- **Source:**\n```dml\n{self._truncate(c['text'], 1200)}\n```\n"
                f"- **Methods:**\n{self._method_block(c['methods'])}"
            )
        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Interfaces — Output Signals (CONNECT)** wiki page in Markdown.
This page corresponds to HAS section 4 (Interface Description — Outputs).
CONNECT nodes in DML represent output interfaces: signals or buses that this device
drives to other components.

{chr(10).join(sections)}

---
Required sections (follow HAS signal-description conventions):

1. **Overview** — role of output interfaces; how this device drives other components
2. **Output Signal Summary Table** — columns:
   Signal Name | Interface Type | Active Level | Description | Destination Component
3. **Per-Connect Details** — for each CONNECT:
   a. **Signal Description** — what physical signal or bus this models
   b. **Target Interface** — what the connected component expects
   c. **Assertion Conditions** — when and why this device asserts the signal
      (infer from method callbacks and register names)
   d. **Method Callbacks** — what triggers the device to drive this signal
   e. **Sequence Diagram** — Mermaid `sequenceDiagram` for the most important flow
4. **System Connectivity Diagram** — Mermaid `flowchart TD` with device and all outputs
5. **Output Signal Dependency Matrix** — which internal registers/events trigger each output

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 5: Register Description (HAS §5) ───────────────────────────────

    def _prompt_register_banks(self, d: DeviceGraphData) -> str:
        """Build the Register Description prompt — HAS §5 style with bit-field tables.

        Strategy:
          1. Always emit a compact register-name list for EVERY bank.
          2. Emit detailed register blocks (source + fields + methods) budget-gated.
        """
        if not d.banks:
            return ""

        budget = self._REGISTER_DATA_BUDGET
        sections: List[str] = []
        budget_exhausted = False

        for b in d.banks:
            reg_names = [self._short(r["name"]) for r in b.get("registers", [])]
            total_regs = len(reg_names)

            name_list = ", ".join(f"`{n}`" for n in reg_names)
            compact = (
                f"### BANK `{self._short(b['name'])}`\n"
                f"- **Full symbol:** `{b['name']}`  |  **File:** `{b['file']}`\n"
                f"- **Register count:** {total_regs}\n"
                f"- **Registers:** {name_list or '*(none)*'}\n"
            )
            sections.append(compact)
            budget -= len(compact)

            if budget_exhausted:
                continue

            if b.get("methods"):
                bank_methods = "- **Bank methods:**\n" + self._method_block(b["methods"])
                if len(bank_methods) <= budget:
                    sections.append(bank_methods)
                    budget -= len(bank_methods)
                else:
                    budget_exhausted = True
                    sections.append("*(bank methods omitted — token budget reached)*\n")
                    continue

            for r in b.get("registers", []):
                fld_names = ", ".join(
                    f"`{self._short(f['name'])}`" for f in r.get("fields", [])
                )
                compact_reg = (
                    f"  - **`{self._short(r['name'])}`**"
                    + (f" — fields: {fld_names}" if fld_names else "")
                    + "\n"
                )
                sections.append(compact_reg)
                budget -= len(compact_reg)

                for m in r.get("methods", []):
                    method_text = self._truncate(m.get("text", ""), 250)
                    mline = (
                        f"    - `{self._short(m['name'])}`: "
                        f"```dml\n{method_text}\n```\n"
                    )
                    if len(mline) <= budget:
                        sections.append(mline)
                        budget -= len(mline)
                    else:
                        sections.append(
                            f"    - `{self._short(m['name'])}`: *(source omitted — token budget reached)*\n"
                        )
                        budget_exhausted = True
                        break

                if budget_exhausted:
                    break

            if budget_exhausted:
                sections.append(
                    "\n> **Note:** remaining register details omitted to stay within the "
                    "model context limit.  Full source is in the repository.\n"
                )

        data_block = "\n".join(sections)
        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Register Description** wiki page in Markdown.
This page corresponds to HAS section 5 (Register Description / Register Map).

Each BANK represents an address space of the device's register map.
Registers are the primary hardware-software interface — software reads and writes
registers to control and observe device behaviour.

{data_block}

---
Required sections (follow HAS register-description conventions):

1. **Overview** — purpose of the register map, addressing model, base address
   conventions used in the simulation
2. **Register Map Summary** — table: Bank | Base Offset | Register Count | Purpose
3. **Per-Bank Register Map** — for each bank, a table:
   | Offset | Register Name | Access Type | Reset Value | Description |
   (Access types: RO = Read-Only, RW = Read-Write, WO = Write-Only,
    W1C = Write-1-to-Clear, RW1C, RC = Read-to-Clear)
   Infer access type from DML method callbacks: read callback → RO or RC,
   write callback → WO or RW, after_write → RW with side-effects.
   If no callback → RW (plain storage).
4. **Bit-Field Tables** — for registers with named fields, provide:
   | Bit(s) | Field Name | Access | Reset | Description |
   (Extract bit positions from field source text where available)
5. **Register Callback Semantics** — for each register with DML method callbacks:
   - **Read behaviour** — what the read callback returns / side effects
   - **Write behaviour** — what the write callback does (state changes, signals, events)
   - **After-write behaviour** — deferred actions after the write completes
6. **Register Grouping by Function** — group registers by functional area
   (e.g., Control Registers, Status Registers, Configuration Registers, Mailbox Registers)

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 6: Functional Flows and Use Cases (HAS §6) ─────────────────────

    def _prompt_event_handlers(self, d: DeviceGraphData) -> str:
        if not d.events:
            return ""
        sections = []
        for e in d.events:
            sections.append(
                f"### EVENT `{self._short(e['name'])}`\n"
                f"- **Full symbol:** `{e['name']}`\n"
                f"- **File:** `{e['file']}`\n"
                f"- **Source:**\n```dml\n{self._truncate(e['text'], 1000)}\n```\n"
                f"- **Event methods:**\n{self._method_block(e['methods'])}"
            )
        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Functional Flows and Use Cases** wiki page in Markdown.
This page corresponds to HAS section 6 (Functional Description / Use Cases).
EVENT nodes model time-triggered or Simics-event-triggered behaviours (e.g., FSM
state transitions, timer expirations, DMA completions, interrupt posting).

{chr(10).join(sections)}

---
Required sections (follow HAS functional-flow conventions):

1. **Overview** — role of events in the simulation timing model; how Simics event
   queues work; relationship between events and hardware state machines
2. **Event Summary Table** — columns:
   Event Name | Trigger Condition | Timing | Actions | Registers Updated
3. **Functional Flow Diagrams** — for each major use case (power-on, reset, normal
   operation, error recovery), provide a Mermaid `sequenceDiagram` showing:
   - SW actions (register writes)
   - Device internal state transitions (events fired)
   - Output signal assertions (CONNECT callbacks)
   - Completion indicators (status register updates)
4. **Per-Event Details** — for each event:
   - **Trigger** — what causes this event to be posted (register write, signal, timer)
   - **Timing** — when it fires relative to the trigger (immediate, delayed, periodic)
   - **Actions** — what the `event()` method does step by step
   - **Side Effects** — registers updated, signals asserted, further events posted
   - **Completion** — how SW knows the event has completed
5. **State Machine Flows** — for FSM-related events, document the full state transition
   table: Current State | Event | Next State | Actions

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 7: Power Management (HAS §7) ───────────────────────────────────

    def _prompt_power_management(self, d: DeviceGraphData) -> str:
        """HAS §7 — Power Management: power states, sequences, clock/reset domains."""
        if not d.power_nodes and not d.reset_nodes:
            return ""

        pm_summary = "\n".join(
            f"  - [{n['kind']}] `{self._short(n.get('name',''))}` "
            f"({n.get('file','') or n.get('bank','')})"
            for n in d.power_nodes[:30]
        ) or "  *(none identified)*"

        rst_summary = "\n".join(
            f"  - [{n['kind']}] `{self._short(n.get('name',''))}` "
            f"({n.get('file','') or n.get('bank','')})"
            for n in d.reset_nodes[:30]
        ) or "  *(none identified)*"

        # Power-related templates
        pm_templates = "\n".join(
            f"  - `{self._short(t.name)}`"
            for t in d.device_templates
            if any(kw in (t.name or "").lower()
                   for kw in ["power", "pm_", "pma", "fivr", "dvfs", "qchannel", "q_channel"])
        ) or "  *(none)*"

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Power Management** wiki page in Markdown.
This page corresponds to HAS section 7 (Power Management).

## Power-Related Signals and Registers
{pm_summary}

## Reset-Related Signals and Registers
{rst_summary}

## Power-Management Templates Extended
{pm_templates}

---
Required sections (follow HAS power-management conventions):

1. **Power States** — table: Power State | Description | Entry Condition | Exit Condition
   (infer from signal names: S0/S3/S5, C-states, D-states, power-good signals)
2. **Power Sequencing Diagram** — Mermaid `sequenceDiagram` showing:
   - Power-on sequence: which signals assert in what order
   - Power-off sequence: which signals deassert in what order
   - Key register writes required at each step
3. **Clock and Reset Domain Table** — columns:
   Domain | Clock Source | Reset Signal | Affected Registers/Banks
4. **Reset Types and Sequences** — for each reset type (cold, warm, platform, IP):
   - Trigger condition
   - Sequence of signal assertions
   - Register reset values after reset
   - Recovery sequence
5. **Power Management Registers** — table: Register | Bank | Purpose | Key Fields
   (list all power-related registers identified above)
6. **Q-Channel / Power-Gate Protocol** — if Q-channel signals are present, document
   the handshake protocol (Q-request → Q-accept → Q-active sequence)
7. **DVFS / Workpoint Management** — if DVFS registers are present, document the
   workpoint change flow (request → acknowledge → completion)
8. **Simulation Notes** — which power states and sequences are modeled vs. stubbed

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 8: Error Handling (HAS §8) ─────────────────────────────────────

    def _prompt_error_handling(self, d: DeviceGraphData) -> str:
        """HAS §8 — Error Handling: error conditions, status registers, recovery."""
        if not d.error_registers:
            return ""

        err_summary = "\n".join(
            f"  - REGISTER `{self._short(r.get('name',''))}` "
            f"(bank: `{r.get('bank','')}`, file: `{r.get('file','')}`)"
            for r in d.error_registers[:30]
        )

        # Error-related active registers (have callbacks)
        active_err = [
            ar for ar in d.active_registers
            if any(kw in (ar.get("name","") or "").lower()
                   for kw in ["error", "err_", "_err", "status", "fault", "fail"])
        ]
        active_err_summary = "\n".join(
            f"  - `{self._short(ar['name'])}` (bank: `{ar.get('bank','')}`) — "
            f"has {'read' if any(m.get('name','').startswith('read') for m in ar.get('methods',[])) else ''}"
            f"{'/' if ar.get('methods') else ''}"
            f"{'write' if any(m.get('name','').startswith('write') or m.get('name','').startswith('after') for m in ar.get('methods',[])) else ''} callbacks"
            for ar in active_err[:20]
        ) or "  *(none)*"

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Error Handling** wiki page in Markdown.
This page corresponds to HAS section 8 (Error Handling / Error Reporting).

## Error and Status Registers
{err_summary}

## Active Error Registers (with DML callbacks)
{active_err_summary}

---
Required sections (follow HAS error-handling conventions):

1. **Error Classification** — table: Error Class | Severity | Description | Recovery Action
   (classify as: Correctable, Uncorrectable Non-Fatal, Uncorrectable Fatal)
2. **Error Status Register Map** — table:
   Register | Bank | Bit(s) | Error Condition | Access Type | Clear Method
   (W1C = Write-1-to-Clear is common for error status bits)
3. **Error Detection and Reporting Flow** — Mermaid `sequenceDiagram` showing:
   - Error condition occurs
   - Status register bit set
   - Interrupt/signal asserted (if applicable)
   - SW reads status register
   - SW clears error (W1C write)
   - Device resumes normal operation
4. **Per-Error-Register Details** — for each error register:
   - Error conditions it captures
   - How the error is detected (hardware check, timeout, protocol violation)
   - Interrupt generation (if any)
   - Recovery procedure
5. **Error Recovery Sequences** — step-by-step recovery for each error class
6. **Simulation Notes** — which error conditions are injected/modeled vs. not implemented

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Page 9+: Hardware Feature Pages ─────────────────────────────────────

    def _prompt_identify_features(self, d: DeviceGraphData) -> str:
        """Return a prompt that asks the LLM to enumerate hardware features.

        The response must be a Markdown bulleted list where each bullet starts
        with the feature name followed by `` — `` and a one-line description.
        Example::

            - PCIe Configuration Space — manages BAR and command/status registers
            - MSI-X Interrupt — raise per-vector interrupts to the host
        """
        # Compact device summary for the identification call
        bank_names = ", ".join(self._short(b["name"]) for b in d.banks) or "none"
        port_names = ", ".join(self._short(p["name"]) for p in d.ports) or "none"
        connect_names = ", ".join(self._short(c["name"]) for c in d.connects) or "none"
        event_names = ", ".join(self._short(e["name"]) for e in d.events) or "none"
        tmpl_names = ", ".join(self._short(t.name) for t in d.device_templates) or "none"
        # Top-level methods on the device (direct FUNCTION children)
        top_methods = ", ".join(
            self._short(c.name)
            for c in d.direct_children
            if c.node_type == "FUNCTION"
        ) or "none"

        return f"""You are a Simics device simulator developer and hardware IP expert analysing a DML device model.

Your task: identify all **distinct hardware features** implemented by this device.

A "hardware feature" is a logical hardware capability visible to software or the
simulation platform — e.g., "PCIe Configuration Space", "MSI-X Interrupt Engine",
"DMA Engine", "Power Management", "Scratchpad Registers", etc.
Features may be implemented through templates, register banks, port interfaces,
events, methods, or combinations thereof.

## Device summary
- **Banks:** {bank_names}
- **Port interfaces (inputs):** {port_names}
- **Connect interfaces (outputs):** {connect_names}
- **Events:** {event_names}
- **Templates extended:** {tmpl_names}
- **Top-level methods:** {top_methods}

---
Respond with ONLY a Markdown bulleted list (no other text, no preamble, no closing
remarks).  Each bullet must follow this exact pattern:

- <Feature Name> — <one-line description of what the feature models>

List every distinct hardware feature you can identify.  Aim for 3–10 features.
"""

    @staticmethod
    def _parse_feature_list(llm_response: str) -> List[Dict[str, str]]:
        """Parse the bulleted feature list returned by ``_prompt_identify_features``."""
        import re as _re
        features: List[Dict[str, str]] = []
        for line in llm_response.splitlines():
            line = line.strip().lstrip("-•*").strip()
            if " — " in line:
                name, _, desc = line.partition(" — ")
                name = name.strip()
                desc = desc.strip()
            elif ": " in line and len(line) < 200:
                name, _, desc = line.partition(": ")
                name = name.strip()
                desc = desc.strip()
            else:
                # Fall back: treat whole line as feature name
                name = _re.sub(r"[`*]", "", line).strip()
                desc = ""
            if name:
                features.append({"name": name, "description": desc})
        return features

    def _prompt_single_feature(
        self, d: DeviceGraphData, feature_name: str, feature_desc: str
    ) -> str:
        """Build a prompt for a single hardware-feature wiki page.

        Searches all collected graph nodes (templates, banks, ports, events,
        active registers) for ones whose name or text contains words from
        ``feature_name`` and includes them as supporting evidence.
        """
        keywords = set(
            w.lower()
            for w in re.split(r"[\s_\-/]+", feature_name)
            if len(w) > 2
        )

        def _relevant(text: str) -> bool:
            low = text.lower()
            return any(kw in low for kw in keywords)

        evidence: List[str] = []

        # Relevant templates
        for t in d.templates:
            if _relevant(t.get("name", "") + " " + t.get("text", "")[:300]):
                methods = [m for m in (t.get("methods") or []) if m.get("name")]
                evidence.append(
                    f"**TEMPLATE `{self._short(t['name'])}`**\n"
                    f"```dml\n{self._truncate(t.get('text', ''), 600)}\n```\n"
                    f"Methods:\n{self._method_block(methods)}"
                )

        # Relevant banks + registers
        for b in d.banks:
            reg_lines: List[str] = []
            for r in b.get("registers", []):
                if _relevant(r.get("name", "") + " " + r.get("text", "")[:200]):
                    reg_lines.append(
                        f"  - REGISTER `{self._short(r['name'])}`: "
                        f"{self._truncate(r.get('text', ''), 120)}"
                    )
            if reg_lines or _relevant(b.get("name", "")):
                evidence.append(
                    f"**BANK `{self._short(b['name'])}`**\n"
                    + "\n".join(reg_lines[:20])
                )

        # Relevant ports
        for p in d.ports:
            if _relevant(p.get("name", "")):
                impls = ", ".join(
                    f"`{r['name']}`" for r in p.get("implements", []) if r.get("name")
                )
                evidence.append(
                    f"**PORT `{self._short(p['name'])}`**  implements: {impls or '—'}\n"
                    f"Methods:\n{self._method_block(p.get('methods') or [])}"
                )

        # Relevant connects
        for c in d.connects:
            if _relevant(c.get("name", "")):
                ifaces = ", ".join(
                    f"`{r['name']}`" for r in c.get("interfaces", []) if r.get("name")
                )
                evidence.append(
                    f"**CONNECT `{self._short(c['name'])}`**  interfaces: {ifaces or '—'}\n"
                    f"Methods:\n{self._method_block(c.get('methods') or [])}"
                )

        # Relevant events
        for e in d.events:
            if _relevant(e.get("name", "")):
                evidence.append(
                    f"**EVENT `{self._short(e['name'])}`**\n"
                    f"Methods:\n{self._method_block(e.get('methods') or [])}"
                )

        # Active registers
        for ar in d.active_registers:
            if _relevant(ar.get("name", "") + " " + ar.get("bank", "")):
                direct = self._method_block(ar.get("methods") or [])
                field_parts = []
                for item in (ar.get("field_methods") or []):
                    fname = item["field"]
                    fmethods = item["methods"]
                    field_parts.append(
                        f"  Field `{fname}`:\n{self._method_block(fmethods)}"
                    )
                evidence.append(
                    f"**ACTIVE REGISTER `{self._short(ar['name'])}` "
                    f"(bank: `{ar.get('bank','?')}`)**\n"
                    + (f"Direct callbacks:\n{direct}" if direct else "")
                    + ("\n".join(field_parts))
                )

        if not evidence:
            # Fall back to device-level templates
            for t in d.templates[:5]:
                methods = [m for m in (t.get("methods") or []) if m.get("name")]
                evidence.append(
                    f"**TEMPLATE `{self._short(t['name'])}`**\n"
                    f"```dml\n{self._truncate(t.get('text', ''), 400)}\n```\n"
                    f"Methods:\n{self._method_block(methods)}"
                )

        evidence_block = "\n\n".join(evidence[:12]) or "*(no specific matching nodes found)*"

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a **Hardware Feature Wiki Page** in Markdown for the following feature.
This page corresponds to a HAS sub-section describing one specific hardware capability.

## Feature: {feature_name}
{feature_desc}

## Supporting Device Graph Evidence
{evidence_block}

---
Required sections (follow HAS feature-description conventions):

1. **Feature Overview** — what hardware capability this feature models, its role in
   the system, and the scope of the simulation (what is and is not modeled)
2. **Implementation Summary** — which DML nodes (templates, banks, registers, ports,
   events) implement this feature and how they collaborate
3. **Register / Interface Map** — table: Name | Type | Access | Purpose
4. **Functional Description** — step-by-step description of how the feature operates,
   including any state machine transitions or interaction sequences
5. **Sequence Diagram** — Mermaid `sequenceDiagram` illustrating the most important
   interaction (SW programming, interrupt flow, DMA descriptor processing, etc.)
6. **Software Programming Guide** — what a driver/firmware developer must do to use
   this feature:
   - Initialization sequence (table: Step | Register | Value | Purpose)
   - Runtime operation
   - Cleanup / shutdown
7. **Notes / Limitations** — simulation-specific behaviour, unimplemented stubs,
   differences from real hardware

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── HW/SW Programming Guide (HAS §9) ────────────────────────────────────

    def _prompt_hw_sw_interaction(self, d: DeviceGraphData) -> str:
        # Budget for data section: leave ~30K chars for fixed text + instructions
        hw_budget = self._MAX_PROMPT_CHARS - 30_000

        # ---- Active registers (side-effect registers) ----
        active_sections: List[str] = []
        for ar in d.active_registers:
            if hw_budget <= 0:
                active_sections.append(
                    "*(remaining active-register callbacks omitted — token budget reached)*"
                )
                break
            direct_cb = self._method_block(ar.get("methods") or [])
            field_parts: List[str] = []
            for item in (ar.get("field_methods") or []):
                fname = item["field"]
                fmethods = item["methods"]
                field_parts.append(
                    f"  *Field* `{fname}`:\n{self._method_block(fmethods)}"
                )
            block = (
                f"### Register `{self._short(ar['name'])}` "
                f"(bank: `{ar.get('bank', '?')}`)\n"
                f"**Source:**\n```dml\n{self._truncate(ar.get('text', ''), 400)}\n```\n"
                + (f"**Direct callbacks:**\n{direct_cb}" if direct_cb else "")
                + ("\n**Field callbacks:**\n" + "\n".join(field_parts) if field_parts else "")
            )
            active_sections.append(block)
            hw_budget -= len(block)

        # ---- Port method implementations (SW→device interface) ----
        port_sections: List[str] = []
        for p in d.ports:
            if p.get("methods"):
                if hw_budget <= 0:
                    break
                block = (
                    f"### PORT `{self._short(p['name'])}` methods\n"
                    + self._method_block(p["methods"])
                )
                port_sections.append(block)
                hw_budget -= len(block)

        # ---- Register callbacks from register_methods (legacy fallback) ----
        legacy_sections: List[str] = []
        active_names = {ar.get("name", "") for ar in d.active_registers}
        for rm in d.register_methods:
            if rm.get("register") in active_names:
                continue  # already covered above
            if hw_budget <= 0:
                break
            block = (
                f"### Register `{self._short(rm['register'])}` (callback)\n"
                f"**Source:**\n```dml\n{self._truncate(rm.get('reg_text', ''), 300)}\n```\n"
                f"**Callbacks:**\n{self._method_block(rm['methods'])}"
            )
            legacy_sections.append(block)
            hw_budget -= len(block)

        active_block = (
            "\n\n".join(active_sections)
            if active_sections
            else "*(no active registers with method callbacks found)*"
        )
        port_block = (
            "\n\n".join(port_sections)
            if port_sections
            else "*(no port method callbacks found)*"
        )
        legacy_block = "\n\n".join(legacy_sections) if legacy_sections else ""

        return f"""You are a Simics device simulator developer and hardware IP expert writing documentation
in the style of Intel IP Hardware Abstract Specifications (HAS).

Generate a comprehensive **Hardware-Software Programming Guide** wiki page.
This page corresponds to HAS section 9 (Software Programming Guide / Driver Guide).
It is the most important section for firmware/driver developers: it precisely
documents how software reads and writes device registers and what observable
hardware side-effects result.

Focus especially on the **cause → effect** pattern:
  *When SW writes register X → device BEHAVIOUR Y → SW observes Z*

## Active Registers (registers with read/write callbacks)
These registers have DML method callbacks triggered by software access.
{active_block}

## PORT Method Implementations (SW → device interface calls)
{port_block}

{"## Additional Register Callbacks" + chr(10) + legacy_block if legacy_block else ""}

---
Required sections (follow HAS programming-guide conventions):

1. **Overview** — how software interacts with this device (MMIO, port I/O, DMA,
   interrupts, sideband); summarise the interaction model
2. **Initialization Sequence** — ordered table: Step | Register | Value | Purpose
   (device reset state → required SW initialization steps in order)
3. **Register Side-Effect Catalogue** — for each active register:
   - **Register:** `<bank>.<name>`
   - **Trigger:** *SW WRITES / SW READS*
   - **Side Effect:** what internal state changes, signals asserted, events queued
   - **Observable:** which register or interrupt the SW can monitor for the result
   - Include a Mermaid `sequenceDiagram` for non-trivial flows
4. **PORT Interface Interactions** — for each port with callbacks: what the callback
   does when the connected interface is invoked
5. **Interrupt / Event Workflows** — conditions under which the device raises interrupts
   and the software handler contract
6. **Common Programming Model** — typical driver code sequence (pseudocode):
   init → configure → enable → operate → handle interrupt → shutdown
7. **Pitfalls and Side-Effect Notes** — non-obvious register interactions, ordering
   constraints, write-1-clear fields, registers that must be written in sequence

IMPORTANT: raw Markdown, no ```markdown fences, cite sources, HAS writing style.
"""

    # ── Sideband (GPSB / PMSB) Implementation ───────────────────────────────

    def _prompt_sideband(self, d: DeviceGraphData) -> str:
        """Wiki page for GPSB / PMSB sideband bus implementation.

        Returns empty string if no sideband ports or connects are found.
        """
        if not d.sideband_ports and not d.sideband_connects:
            return ""

        budget = self._MAX_PROMPT_CHARS - 25_000  # leave room for instructions

        # ---- Incoming sideband (PORT = device receives transactions) ----
        rx_sections: List[str] = []
        for p in d.sideband_ports:
            if budget <= 0:
                rx_sections.append("*(remaining sideband PORT data omitted — token budget)*")
                break
            bus = p.get("bus_type", "SIDEBAND")
            impls = ", ".join(
                f"`{r['name']}`" for r in p.get("implements", []) if r.get("name")
            )
            # All methods (full source, budget-gated per method)
            method_lines: List[str] = []
            for m in (p.get("all_methods") or p.get("methods") or []):
                snippet = self._truncate(m.get("text", ""), 600)
                method_lines.append(
                    f"  **`{self._short(m.get('name',''))}`**:\n"
                    f"  ```dml\n{snippet}\n  ```"
                )
            # Opcode methods highlighted separately
            opcode_lines: List[str] = []
            for m in (p.get("opcode_methods") or []):
                snippet = self._truncate(m.get("text", ""), 800)
                opcode_lines.append(
                    f"  **`{self._short(m.get('name',''))}`** (opcode handler):\n"
                    f"  ```dml\n{snippet}\n  ```"
                )
            block = (
                f"### [{bus}] PORT `{self._short(p['name'])}`\n"
                f"- **Implements:** {impls or '—'}\n"
                f"- **Source:**\n```dml\n{self._truncate(p.get('text',''), 400)}\n```\n"
                + ("**All methods:**\n" + "\n".join(method_lines) + "\n" if method_lines else "")
                + ("\n**Opcode-related methods:**\n" + "\n".join(opcode_lines) if opcode_lines else "")
            )
            rx_sections.append(block)
            budget -= len(block)

        # ---- Outgoing sideband (CONNECT = device initiates transactions) ----
        tx_sections: List[str] = []
        for c in d.sideband_connects:
            if budget <= 0:
                tx_sections.append("*(remaining sideband CONNECT data omitted — token budget)*")
                break
            bus = c.get("bus_type", "SIDEBAND")
            ifaces = ", ".join(
                f"`{r['name']}`" for r in c.get("interfaces", []) if r.get("name")
            )
            method_lines = []
            for m in (c.get("all_methods") or c.get("methods") or []):
                snippet = self._truncate(m.get("text", ""), 600)
                method_lines.append(
                    f"  **`{self._short(m.get('name',''))}`**:\n"
                    f"  ```dml\n{snippet}\n  ```"
                )
            opcode_lines = []
            for m in (c.get("opcode_methods") or []):
                snippet = self._truncate(m.get("text", ""), 800)
                opcode_lines.append(
                    f"  **`{self._short(m.get('name',''))}`** (opcode handler):\n"
                    f"  ```dml\n{snippet}\n  ```"
                )
            block = (
                f"### [{bus}] CONNECT `{self._short(c['name'])}`\n"
                f"- **Interfaces:** {ifaces or '—'}\n"
                f"- **Source:**\n```dml\n{self._truncate(c.get('text',''), 400)}\n```\n"
                + ("**All methods:**\n" + "\n".join(method_lines) + "\n" if method_lines else "")
                + ("\n**Opcode-related methods:**\n" + "\n".join(opcode_lines) if opcode_lines else "")
            )
            tx_sections.append(block)
            budget -= len(block)

        rx_block = "\n\n".join(rx_sections) if rx_sections else "*(no incoming sideband PORTs found)*"
        tx_block = "\n\n".join(tx_sections) if tx_sections else "*(no outgoing sideband CONNECTs found)*"

        return f"""You are a Simics device simulator developer and hardware IP expert.

Generate a comprehensive **Sideband Bus Implementation** wiki page in Markdown.

This device implements a sideband configuration bus interface.  There are two
sideband bus types:
- **GPSB** (General Purpose Sideband Bus) — generic configuration transactions
- **PMSB** (Power Management Sideband Bus) — power-management-specific transactions

In DML, sideband interfaces are modelled as PORT nodes (device receives incoming
sideband transactions) and CONNECT nodes (device initiates outgoing sideband
transactions).  Each method on these nodes implements the handling of one or more
opcodes or message types.

## Incoming Sideband Transactions (PORT — device as target/responder)
{rx_block}

## Outgoing Sideband Transactions (CONNECT — device as initiator)
{tx_block}

---
Required sections:
1. **Overview** — which sideband buses (GPSB, PMSB, or both) this device connects to;
   role of the device on each bus (initiator, target, or both); purpose of each
   sideband interface in the system
2. **Sideband Interface Summary Table** — columns:
   Interface Name | Bus Type (GPSB/PMSB) | Direction (IN/OUT) | Role | Implemented Interface
3. **Supported Opcode / Message Catalogue** — for each PORT/CONNECT, list every opcode
   or message type handled.  Columns:
   Opcode Value | Opcode Name/Symbol | Handler Method | Description of Action
   (Extract concrete hex/decimal opcode values from the source code wherever visible.)
4. **Per-Interface Workflow Details** — for each sideband PORT/CONNECT:
   - Hardware feature it implements (e.g., "PCIe LTSSM control", "power-gate request")
   - Sequence: *sender issues opcode X with payload Y → device executes Z → response R*
   - Mermaid `sequenceDiagram` for the most important transaction flow
   - Registers read or written as a side-effect of the transaction
5. **Feature → Opcode Mapping** — table mapping high-level hardware features to the
   sideband opcodes that trigger them
6. **Error Handling** — how the device responds to unsupported or malformed opcodes
7. **Usage Notes** — ordering constraints, concurrency, retry behaviour

IMPORTANT: raw Markdown, no ```markdown fences, cite sources.
"""

    # ── Active Registers (registers with method callbacks) ──────────────────

    def _prompt_active_registers(self, d: DeviceGraphData) -> str:
        """Wiki page documenting registers that have read/write method callbacks.

        An "active register" is one that directly contains FUNCTION nodes (DML
        read/write/after-write methods) or contains FIELD nodes that in turn
        contain FUNCTION nodes.  These registers implement actual hardware
        behaviour; passive registers are just storage.
        """
        if not d.active_registers:
            return ""
        budget = self._REGISTER_DATA_BUDGET
        sections: List[str] = []
        for ar in d.active_registers:
            if budget <= 0:
                sections.append(
                    "*(remaining active registers omitted — token budget reached)*"
                )
                break
            direct_cb = self._method_block(ar.get("methods") or [])
            field_parts: List[str] = []
            for item in (ar.get("field_methods") or []):
                fname = item["field"]
                fmethods = item["methods"]
                field_parts.append(
                    f"  *Field* `{fname}`:\n{self._method_block(fmethods)}"
                )
            block = (
                f"### `{self._short(ar['name'])}` — bank `{ar.get('bank', '?')}`\n"
                f"**Source:**\n```dml\n{self._truncate(ar.get('text', ''), 500)}\n```\n"
                + (f"**Direct method callbacks:**\n{direct_cb}" if direct_cb else "")
                + (
                    "\n**Field method callbacks:**\n" + "\n".join(field_parts)
                    if field_parts
                    else ""
                )
            )
            sections.append(block)
            budget -= len(block)

        reg_block = "\n\n".join(sections)

        return f"""You are a Simics device simulator developer and hardware IP expert.

Generate a comprehensive **Active Registers and Side-Effects** wiki page in Markdown.

"Active registers" are registers whose DML source contains `read`, `write`,
`after_write`, `before_write`, or other method callbacks.  When software accesses
these registers, the device model executes the callback, which can update internal
state, raise signals, post events, or trigger DMA.

Documenting these registers is critical for driver developers to understand what
happens when they access each register.

## Active Registers
{reg_block}

---
Required sections:
1. **Overview** — what makes a register "active", how DML register callbacks work
   (read hook, write hook, field-level callbacks, after_write)
2. **Active Register Summary Table** — columns:
   Register Name | Bank | Callback Types | Side-Effect Summary
3. **Per-Register Details** — for each active register:
   - Full register name and bank
   - Fields present (if any) and their bit widths (from source if available)
   - **Read behaviour** — what happens when SW reads (if read callback present)
   - **Write behaviour** — what happens when SW writes (what internal state changes,
     signals asserted, downstream effects)
   - **Side effects** — interrupts raised, events posted, other registers updated
   - **Example usage** — typical SW access pattern (one-liner pseudocode)
4. **Side-Effect Dependency Graph** — Mermaid `flowchart TD` showing registers that
   trigger writes to other registers or raise interrupts
5. **Notes** — registers whose callbacks are stubs, registers with ordering constraints

IMPORTANT: raw Markdown, no ```markdown fences, cite sources.
"""

    # ── Page 8: Method Call Graphs and Implementation Details ────────────────

    def _prompt_method_details(self, d: DeviceGraphData, project_id: str) -> str:
        # Collect top-level FUNCTION (method) call relationships
        rows = self._run_query(
            """
            MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                  -[:REFERENCES]->
                  (callee:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN caller.name AS caller, callee.name AS callee
            LIMIT 200
            """,
            {"project_id": project_id},
        )
        call_edges = [
            f"  `{self._short(r['caller'])}` → `{self._short(r['callee'])}`"
            for r in rows
            if r.get("caller") and r.get("callee")
        ]
        # Cap at 80 edges — each line is ~60 chars; 80 × 60 = 4 800 chars ≈ safe
        edge_block = "\n".join(call_edges[:80]) if call_edges else "*(no call edges found)*"
        truncation_note = (
            f"\n*(showing 80 of {len(call_edges)} edges — only non-trivial calls shown)*"
            if len(call_edges) > 80 else ""
        )
        return f"""You are a Simics device simulator developer and hardware IP expert.

Generate a comprehensive **Method Call Graphs and Implementation Details** wiki page.

## Method Call Relationships (REFERENCES edges)
{edge_block}{truncation_note}

---
Required sections:
1. **Overview** — DML method dispatch model (inline, default, typed)
2. **Call Graph Diagram** — Mermaid `flowchart TD` of the most important method calls
   (focus on register callbacks, event handlers, port methods)
3. **Key Method Deep-Dives** — for the 5–8 most important methods:
   - Purpose and contract
   - Inputs and outputs
   - Side effects on device state
   - Called-from context
4. **Shared Helper Methods** — methods called from many places; document their contract
5. **Method Override Patterns** — where the device overrides a template default method
   and what the override does differently

IMPORTANT: raw Markdown, no ```markdown fences, cite sources.
"""

    # ------------------------------------------------------------------
    # Register side-effect analysis
    # ------------------------------------------------------------------

    async def get_register_side_effects(
        self,
        project_id: str,
        ctx: ChatContext,
        output_dir: Optional[str] = None,
    ) -> Dict[str, Dict[str, str]]:
        """Query the graph for every BANK→REGISTER→FUNCTION/FIELD→FUNCTION hierarchy,
        ask the LLM to summarise each register's side effects, and write the result
        to ``<output_dir>/register_side_effect.json``.

        Returns a nested dict::

            {
                "<bank_name>": {
                    "<register_name>": "<side-effect summary>",
                    ...
                },
                ...
            }
        """
        import json
        import os

        pid = {"project_id": project_id}
        agent = self._build_agent()

        # 1. DEVICE → CONTAINS → BANK
        bank_rows = self._run_query(
            """
            MATCH (d:NODE {repoId: $project_id, type: 'DEVICE'})-[:CONTAINS]->(b:NODE {repoId: $project_id, type: 'BANK'})
            RETURN b.node_id AS id, b.name AS name
            ORDER BY b.name
            """,
            pid,
        )

        result: Dict[str, Dict[str, str]] = {}

        for br in bank_rows:
            bank_id   = br["id"]
            bank_name = self._short(br["name"])

            # 2. BANK → CONTAINS → REGISTER
            reg_rows = self._run_query(
                """
                MATCH (b:NODE {repoId: $project_id, node_id: $bank_id})-[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
                RETURN r.node_id AS id, r.name AS name, r.text AS text
                ORDER BY r.name
                """,
                {**pid, "bank_id": bank_id},
            )

            # 3. Skip banks with no registers
            if not reg_rows:
                continue

            bank_result: Dict[str, str] = {}

            for rr in reg_rows:
                reg_id   = rr["id"]
                reg_name = self._short(rr["name"])
                reg_text = rr.get("text") or ""

                # 4. REGISTER → CONTAINS → FUNCTION (direct callbacks)
                func_rows = self._run_query(
                    """
                    MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FUNCTION'})
                    RETURN f.name AS name, f.text AS text
                    ORDER BY f.name
                    """,
                    {**pid, "reg_id": reg_id},
                )

                # 5. REGISTER → CONTAINS → FIELD → CONTAINS → FUNCTION
                field_func_rows = self._run_query(
                    """
                    MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                          -[:CONTAINS]->(fld:NODE {repoId: $project_id, type: 'FIELD'})
                          -[:CONTAINS]->(fn:NODE  {repoId: $project_id, type: 'FUNCTION'})
                    RETURN fld.name AS field_name, fn.name AS name, fn.text AS text
                    ORDER BY fld.name, fn.name
                    """,
                    {**pid, "reg_id": reg_id},
                )

                # Skip registers with no callbacks at all — nothing to summarise
                if not func_rows and not field_func_rows:
                    continue

                # Group field functions by field name
                field_funcs: Dict[str, List[str]] = {}
                for ffr in field_func_rows:
                    fname = self._short(ffr.get("field_name") or "")
                    code  = self._truncate(ffr.get("text") or "", 600)
                    field_funcs.setdefault(fname, []).append(
                        f"  method `{self._short(ffr.get('name',''))}`:  \n  ```dml\n{code}\n  ```"
                    )

                # 6. Build prompt and call LLM
                direct_block = "\n".join(
                    f"- method `{self._short(fr.get('name',''))}`:  \n  ```dml\n{self._truncate(fr.get('text',''), 600)}\n  ```"
                    for fr in func_rows
                ) or "*(none)*"

                field_block_parts: List[str] = []
                for field_name, fn_lines in field_funcs.items():
                    field_block_parts.append(f"**Field `{field_name}`:**\n" + "\n".join(fn_lines))
                field_block = "\n\n".join(field_block_parts) or "*(none)*"

                prompt = f"""You are a Simics DML device simulator expert analysing register callbacks.

Summarise the **hardware side effects** of the register `{reg_name}` (in bank `{bank_name}`) in ONE concise paragraph (3–6 sentences).

Focus on:
- What internal device state changes when the register is read or written
- What signals are asserted or deasserted as a result
- What downstream events or DMA actions are triggered
- Any ordering constraints or non-obvious behaviour

Be specific and factual.  Do not repeat the source code verbatim.  Respond with the summary paragraph ONLY — no headings, no preamble.

## Register source
```dml
{self._truncate(reg_text, 800)}
```

## Direct method callbacks (REGISTER → FUNCTION)
{direct_block}

## Field method callbacks (REGISTER → FIELD → FUNCTION)
{field_block}
"""
                try:
                    summary = await self._gen_page(agent, prompt, ctx)
                    summary = summary.strip()
                except Exception as e:
                    logger.warning(
                        "SimicsDeviceWikiAgent.get_register_side_effects: LLM call failed "
                        "for %s.%s: %s", bank_name, reg_name, e
                    )
                    summary = f"(LLM error: {e})"

                bank_result[reg_name] = summary

            if bank_result:
                result[bank_name] = bank_result

        # 8. Dump to register_side_effect.json in output_dir
        _out_dir = output_dir or os.environ.get("POTPIE_WIKI_OUTPUT_DIR", ".")
        os.makedirs(_out_dir, exist_ok=True)
        out_path = os.path.join(_out_dir, "register_side_effect.json")
        try:
            with open(out_path, "w", encoding="utf-8") as _f:
                json.dump(result, _f, indent=2, ensure_ascii=False)
            logger.info(
                "SimicsDeviceWikiAgent: register side effects written to %s "
                "(%d bank(s), %d register(s))",
                out_path,
                len(result),
                sum(len(v) for v in result.values()),
            )
        except OSError as e:
            logger.warning(
                "SimicsDeviceWikiAgent: could not write register_side_effect.json: %s", e
            )

        return result

    # ------------------------------------------------------------------
    # LLM agent wrapper
    # ------------------------------------------------------------------

    def _build_agent(self) -> ChatAgent:
        config = AgentConfig(
            role="Simics Device Simulator Developer and Hardware IP Expert",
            goal="Generate precise, HAS-style wiki documentation for Simics DML device models",
            backstory=(
                "You are a Simics device simulator developer with deep expertise in DML "
                "device modeling, hardware IP architecture, and Intel HAS documentation "
                "conventions.  You write from the perspective of someone who both built "
                "the simulator and understands the underlying hardware, producing accurate "
                "documentation grounded in actual source code and graph data."
            ),
            tasks=[
                TaskConfig(
                    description="Generate a wiki page based on DML device graph data",
                    expected_output="Comprehensive Markdown wiki page",
                )
            ],
        )
        return PydanticRagAgent(self.llm_provider, config, [])

    async def _gen_page(self, agent: ChatAgent, prompt: str, ctx: ChatContext) -> str:
        """Run the LLM for one wiki page, enforcing a hard prompt size cap.

        The cap prevents ``litellm.BadRequestError: prompt token count exceeds
        the limit`` when graph data is very large (e.g. a PMU with hundreds of
        registers).  At ~3.5 chars/token, _MAX_PROMPT_CHARS ≈ 37K input tokens;
        adding 14K max_tokens for the completion stays safely under 64K.
        """
        if not prompt:
            return ""
        if len(prompt) > self._MAX_PROMPT_CHARS:
            cut = self._MAX_PROMPT_CHARS - 300
            prompt = (
                prompt[:cut]
                + "\n\n... [data section truncated to fit model context limit]\n\n"
                "---\nPlease generate the wiki page based on the data provided above."
            )
            logger.warning(
                "SimicsDeviceWikiAgent: prompt truncated from %d to %d chars "
                "(model context limit)",
                len(prompt),
                self._MAX_PROMPT_CHARS,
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
    # File writing helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_filename(text: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_")
        return safe or "untitled"

    @staticmethod
    def _write_page(section: str, subsection: str, title: str, content: str) -> str:
        from app.modules.intelligence.tools.wiki_tools.write_wiki_page_tool import (
            _write_wiki_page,
        )
        safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or "untitled"
        return _write_wiki_page(
            section=section,
            subsection=subsection,
            page_title=safe_title,
            content=content,
        )

    # ------------------------------------------------------------------
    # Public run / run_stream interface
    # ------------------------------------------------------------------

    async def run(self, ctx: ChatContext) -> ChatAgentResponse:
        results = []
        async for chunk in self.run_stream(ctx):
            results.append(chunk.response)
        return ChatAgentResponse(
            response="".join(results),
            tool_calls=[],
            citations=[],
        )

    async def run_stream(self, ctx: ChatContext) -> AsyncGenerator[ChatAgentResponse, None]:
        project_id = ctx.project_id

        yield ChatAgentResponse(
            response="🔍 Querying code graph for device model structure...\n",
            tool_calls=[], citations=[],
        )

        try:
            data = self._collect_graph_data(project_id)
        except Exception as e:
            logger.exception("SimicsDeviceWikiAgent: graph collection failed")
            yield ChatAgentResponse(
                response=f"❌ Failed to collect graph data: {e}\n",
                tool_calls=[], citations=[],
            )
            return

        if not data.device:
            yield ChatAgentResponse(
                response=(
                    "❌ No DEVICE node found in the code graph for this project.\n"
                    "Ensure the repository has been parsed with DML SCIP indexing enabled "
                    "(`.potpieallowed.json` must include `\"*.dml\"` in `language`).\n"
                ),
                tool_calls=[], citations=[],
            )
            return

        device_name = data.device.name
        yield ChatAgentResponse(
            response=(
                f"✅ Found device `{device_name}` — "
                f"{len(data.banks)} bank(s), "
                f"{len(data.ports)} port(s), "
                f"{len(data.connects)} connect(s), "
                f"{len(data.events)} event(s), "
                f"{len(data.templates)} template(s), "
                f"{len(data.sideband_ports)} sideband-RX port(s), "
                f"{len(data.sideband_connects)} sideband-TX connect(s)\n\n"
            ),
            tool_calls=[], citations=[],
        )

        agent = self._build_agent()
        section = "Project Overview"
        subsection = f"Simics Device {self._to_filename(device_name)}"

        # ── Step 1: Identify hardware features via a lightweight LLM call ────
        yield ChatAgentResponse(
            response="🔎 Identifying hardware features...\n",
            tool_calls=[], citations=[],
        )
        feature_id_prompt = self._prompt_identify_features(data)
        try:
            feature_list_raw = await self._gen_page(agent, feature_id_prompt, ctx)
            features = self._parse_feature_list(feature_list_raw)
        except Exception as e:
            logger.warning("SimicsDeviceWikiAgent: feature identification failed: %s", e)
            features = []

        if features:
            yield ChatAgentResponse(
                response=(
                    f"   Found {len(features)} hardware feature(s): "
                    + ", ".join(f['name'] for f in features[:8])
                    + ("..." if len(features) > 8 else "")
                    + "\n\n"
                ),
                tool_calls=[], citations=[],
            )
        else:
            yield ChatAgentResponse(
                response="   *(no distinct features identified — skipping per-feature pages)*\n\n",
                tool_calls=[], citations=[],
            )

        # ── Step 2: Build static + dynamic page list ─────────────────────────
        pages: List[tuple] = [
            ("Overview and Functional Description",  self._prompt_overview(data)),
            ("Architecture and System Context",      self._prompt_architecture(data)),
            ("Interfaces — Input Signals (PORT)",    self._prompt_input_interfaces(data)),
            ("Interfaces — Output Signals (CONNECT)", self._prompt_output_interfaces(data)),
            ("Register Description",                 self._prompt_register_banks(data)),
            ("Functional Flows and Use Cases",       self._prompt_event_handlers(data)),
            ("Power Management",                     self._prompt_power_management(data)),
            ("Error Handling",                       self._prompt_error_handling(data)),
        ]

        # One page per identified hardware feature
        for feat in features:
            title = f"Feature — {feat['name']}"
            prompt = self._prompt_single_feature(data, feat["name"], feat.get("description", ""))
            pages.append((title, prompt))

        pages += [
            ("Sideband Bus Implementation",          self._prompt_sideband(data)),
            ("Active Registers and Side-Effects",    self._prompt_active_registers(data)),
            ("Hardware-Software Programming Guide",  self._prompt_hw_sw_interaction(data)),
        ]

        # Filter out pages with empty prompts (e.g., no ports / connects / events)
        pages = [(title, prompt) for title, prompt in pages if prompt]

        yield ChatAgentResponse(
            response=f"📝 Generating {len(pages)} wiki pages...\n\n",
            tool_calls=[], citations=[],
        )

        all_written: List[str] = []
        for idx, (title, prompt) in enumerate(pages, 1):
            yield ChatAgentResponse(
                response=f"📄 [{idx}/{len(pages)}] Generating: {title}...\n",
                tool_calls=[], citations=[],
            )
            try:
                content = await self._gen_page(agent, prompt, ctx)
                result = self._write_page(section, subsection, title, content)
                all_written.append(result)
                yield ChatAgentResponse(
                    response=f"   ✅ {result}\n",
                    tool_calls=[], citations=[],
                )
            except Exception as e:
                logger.error("SimicsDeviceWikiAgent: failed to generate page '%s': %s", title, e)
                yield ChatAgentResponse(
                    response=f"   ❌ Failed: {e}\n",
                    tool_calls=[], citations=[],
                )

        summary = (
            f"\n🎉 Wiki generation complete for device `{device_name}`!\n"
            f"📋 {len(all_written)} page(s) written:\n"
            + "\n".join(f"   • {p}" for p in all_written)
            + "\n"
        )
        yield ChatAgentResponse(response=summary, tool_calls=[], citations=[])
