"""SimicsDeviceWikiAgent — Generate wiki documentation for a Simics DML device model
using the device analysis pipeline tools.

Pipeline
--------
  1. ensure_capabilities_ready — verify capability analysis is complete (or run it).
  2. get_capabilities_with_nodes — retrieve all capability specs and node IDs from
                                    device storage.
  3. Get structure             — read structural inventory from device storage
                                  (banks, registers, interfaces, fsms, events).
  4. Generate section pages    —
       a. Registers page  — one page covering all register banks, each register's
                             write/read side-effect (from register analysis), and a
                             consolidated register-map table.
       b. Interfaces page — one page covering all PORT (input) and CONNECT (output)
                             interface endpoints and their LLM-analysed feature
                             descriptions.
       c. FSMs page       — one page covering all FSM banks with Mermaid
                             stateDiagram-v2 diagrams, feature descriptions, states,
                             event triggering points, and event schedules.
  5. Generate capability pages — one wiki page per capability, batched (default 5),
                                  with up to 3 retries per page on failure.
                                  Node context enriched via get_code_graph_from_node_id.
  6. Generate overview page    — device architecture Mermaid block diagram plus
                                  summary of all sub-pages (registers, interfaces,
                                  FSMs, and each capability).

Toolset
-------
  Pipeline tools:
    - explore_simics_device          (ExploreSimicsDeviceTool)
    - analyze_register_side_effect   (AnalyzeRegisterSideEffectTool)
    - list_register_side_effect      (ListSimicsDeviceFeatureTool — readiness check)
    - analyze_interface              (AnalyzeInterfaceTool)
    - list_interface_feature         (ListSimicsDeviceFeatureTool — readiness check)
    - analyze_capability             (AnalyzeCapabilityTool)
    - list_capability                (ListCapabilityTool)

  Enrichment tools (used during wiki page prompt building):
    - get_code_graph_from_node_id    (GetCodeGraphFromNodeIdTool)
    - search_semantic                (semantic vector search over code graph)
    - nl_cypher_query                (natural-language to Cypher graph query)
    - neo4j_graph_rag                (graph-RAG context retrieval)

Target audiences
----------------
  - Simics device model developers   — DML implementation details, code structure,
                                        template dependencies, extension points
  - Software feature validators      — behavioral specifications, test case scenarios,
                                        observable register state transitions
  - Platform architects              — system-level integration, interface summary,
                                        block diagram, capability dependencies

All pages are written to .repowiki/en/content/Simics Device/<device_name>/
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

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
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    PipelineStep,
    RegStatus,
    StepStatus,
    get_device_storage,
)
from app.modules.intelligence.tools.wiki_tools.write_wiki_page_tool import (
    _get_wiki_root,
)
from app.modules.intelligence.tools.tool_service import ToolService
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class SimicsDeviceWikiAgent(ChatAgent):
    """Generate Simics DML device wiki pages from the device analysis pipeline.

    Replaces direct Neo4j traversal with the structured pipeline tools
    (explore -> register analysis -> interface analysis -> capability analysis)
    and then generates targeted wiki pages for each hardware capability plus
    a device overview page.

    The generated documentation is structured around three target audiences:
      - Simics device model developers
      - Software feature validators (test case authors)
      - Platform architects
    """

    # Hard character cap per LLM prompt.
    # At ~3.5 chars/token: 130 000 chars ~ 37 000 input tokens.
    # Adding 14 000 max_tokens for output -> ~51 000 total, under 64 K limit.
    _MAX_PROMPT_CHARS: int = 130_000

    # Default number of capabilities to process in parallel per batch.
    _DEFAULT_BATCH_SIZE: int = 5

    # Maximum LLM generation attempts per capability page.
    _MAX_RETRY_COUNT: int = 3

    # Maximum node-graph lookups per capability (for code context enrichment).
    _MAX_NODE_CONTEXT_NODES: int = 5

    def __init__(
        self,
        llm_provider: ProviderService,
        tools_provider: ToolService,
        prompt_provider: PromptService,
        sql_db: Session,
    ) -> None:
        self.llm_provider = llm_provider
        self.tools_provider = tools_provider
        self.prompt_provider = prompt_provider
        self._sql_db = sql_db

    # ------------------------------------------------------------------
    # Tool factories (lazy per-request instantiation)
    # ------------------------------------------------------------------

    def _explore_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.explore_simics_device_tool import (  # noqa: E501
            ExploreSimicsDeviceTool,
        )
        return ExploreSimicsDeviceTool(sql_db=self._sql_db, user_id=user_id)

    def _analyze_register_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool import (  # noqa: E501
            AnalyzeRegisterSideEffectTool,
        )
        return AnalyzeRegisterSideEffectTool(sql_db=self._sql_db, user_id=user_id)

    def _list_register_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.list_simics_device_feature import (  # noqa: E501
            ListSimicsDeviceFeatureTool,
        )
        return ListSimicsDeviceFeatureTool(sql_db=self._sql_db, user_id=user_id)

    def _analyze_interface_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.analyze_interface_tool import (
            AnalyzeInterfaceTool,
        )
        return AnalyzeInterfaceTool(sql_db=self._sql_db, user_id=user_id)

    def _list_interface_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.list_simics_device_feature import (  # noqa: E501
            ListSimicsDeviceFeatureTool,
        )
        return ListSimicsDeviceFeatureTool(sql_db=self._sql_db, user_id=user_id)

    def _analyze_capability_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.analyze_capability_tool import (
            AnalyzeCapabilityTool,
        )
        return AnalyzeCapabilityTool(sql_db=self._sql_db, user_id=user_id)

    def _list_capability_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.list_capability_tool import (
            ListCapabilityTool,
        )
        return ListCapabilityTool(sql_db=self._sql_db, user_id=user_id)

    def _code_graph_tool(self):
        from app.modules.intelligence.tools.code_query_tools.get_code_graph_from_node_id_tool import (  # noqa: E501
            GetCodeGraphFromNodeIdTool,
        )
        return GetCodeGraphFromNodeIdTool(sql_db=self._sql_db)

    def _analyze_event_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.analyze_event_tool import (
            AnalyzeEventTool,
        )
        return AnalyzeEventTool(sql_db=self._sql_db, user_id=user_id)

    def _analyze_attribute_tool(self, user_id: str):
        from app.modules.intelligence.tools.simics_device_tools.analyze_attribute_tool import (
            AnalyzeAttributeTool,
        )
        return AnalyzeAttributeTool(sql_db=self._sql_db, user_id=user_id)

    # ------------------------------------------------------------------
    # Device existence check
    # ------------------------------------------------------------------

    async def _check_device_exists(self, project_id: str, device_name: str) -> bool:
        """Return True if a DEVICE node matching device_name exists in Neo4j for project_id."""
        from neo4j import GraphDatabase, READ_ACCESS
        from app.core.config_provider import config_provider

        neo4j_cfg = config_provider.get_neo4j_config()
        driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

        def _query() -> bool:
            with driver.session(default_access_mode=READ_ACCESS) as session:
                rows = list(
                    session.run(
                        """
                        MATCH (d:NODE {repoId: $project_id})
                        WHERE d.type = 'DEVICE'
                          AND toLower(d.name) CONTAINS toLower($device_name)
                        RETURN d.node_id AS id
                        LIMIT 1
                        """,
                        project_id=project_id,
                        device_name=device_name,
                    )
                )
                return len(rows) > 0

        try:
            return await asyncio.to_thread(_query)
        finally:
            driver.close()

    # ------------------------------------------------------------------
    # Pipeline steps
    # ------------------------------------------------------------------

    async def _ensure_capabilities_ready(
        self,
        project_id: str,
        device_name: str,
        user_id: str,
        storage: Any,
    ) -> Tuple[bool, str]:
        """Run analyze_capability if capabilities are not yet generated.

        Returns (was_generated, status_message).
        """
        cap_status = storage.get_step_status(PipelineStep.CAPABILITY_ANALYSIS)
        existing = storage.get_capabilities()

        if existing and cap_status == StepStatus.READY:
            return False, f"{len(existing)} capability(s) [cached]"

        result = await self._analyze_capability_tool(user_id).arun(
            project_id=project_id,
            device_name=device_name,
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(f"analyze_capability failed: {result['error']}")

        storage.reload()
        new_caps = storage.get_capabilities()
        return True, f"{len(new_caps)} capability(s) generated"

    async def _ensure_step_ready(
        self,
        step: str,
        project_id: str,
        device_name: str,
        user_id: str,
        storage: Any,
        tool_factory,
        label: str,
    ) -> Tuple[str, str]:
        """Ensure a pipeline step is READY, running the tool if needed.

        Returns (status, message) where status is one of StepStatus constants.
        Does NOT raise on failure — callers decide whether to abort or warn.
        """
        status = storage.get_step_status(step)
        if status == StepStatus.READY:
            return status, f"{label} [cached]"
        if status == StepStatus.FAILED:
            return status, f"{label} previously failed — data may be incomplete"
        # NOT_READY or PROCESSING: attempt to run
        try:
            result = await tool_factory().arun(
                project_id=project_id,
                device_name=device_name,
            )
            if isinstance(result, dict) and "error" in result:
                return StepStatus.FAILED, f"{label} failed: {result['error']}"
            storage.reload()
            return StepStatus.READY, f"{label} generated"
        except Exception as exc:
            logger.exception("SimicsDeviceWikiAgent._ensure_step_ready: %s", label)
            return StepStatus.FAILED, f"{label} error: {exc}"

    def _get_capabilities_with_nodes(
        self,
        storage: Any,
    ) -> List[Tuple[str, str, List[str]]]:
        """Return [(cap_name, spec_text, node_ids)] from device storage.

        Storage format: [{capability_name: {spec: ..., keywords: [keyword, ...]}}]
        Node IDs are derived from the capability keywords via the stored
        capability_keywords map.
        """
        caps = storage.get_capabilities()
        keyword_map: dict = storage.get_capability_keywords()
        result: List[Tuple[str, str, List[str]]] = []
        for entry in caps:
            for cap_name, cap_data in entry.items():
                if isinstance(cap_data, dict):
                    spec = cap_data.get("spec", "")
                    keywords: List[str] = cap_data.get("keywords", [])
                else:
                    spec = str(cap_data)
                    keywords = []
                # Derive node_ids from keywords via the capability_keywords map.
                seen: set = set()
                nodes: List[str] = []
                for kw in keywords:
                    for node_ref in keyword_map.get(kw, []):
                        nid = node_ref.get("node_id", "")
                        if nid and nid not in seen:
                            seen.add(nid)
                            nodes.append(nid)
                result.append((cap_name, spec, nodes))
        return result

    # ------------------------------------------------------------------
    # Code-context enrichment via get_code_graph_from_node_id
    # ------------------------------------------------------------------

    async def _fetch_node_context(
        self,
        project_id: str,
        node_ids: List[str],
    ) -> str:
        """Fetch code graph context for up to _MAX_NODE_CONTEXT_NODES node IDs.

        Returns a Markdown string with each root-node name and truncated source
        text, or an empty string when the node list is empty.
        """
        if not node_ids:
            return ""

        tool = self._code_graph_tool()
        parts: List[str] = []
        for node_id in node_ids[: self._MAX_NODE_CONTEXT_NODES]:
            try:
                res = await tool.arun(project_id=project_id, node_id=node_id)
                if not isinstance(res, dict) or "graph" not in res:
                    continue
                root = res["graph"].get("root_node", {})
                name = root.get("name", node_id)
                text = root.get("docstring", "") or root.get("text", "")
                if text:
                    t = text[:1_000] + ("..." if len(text) > 1_000 else "")
                    parts.append(f"**`{name}`**\n```dml\n{t}\n```")
            except Exception as exc:  # pragma: no cover
                logger.debug(
                    "SimicsDeviceWikiAgent._fetch_node_context: node_id=%s error=%s",
                    node_id, exc,
                )
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Capability spec parser
    # ------------------------------------------------------------------

    # Matches headings emitted by _compose_spec in analyze_capability_tool.py
    _SPEC_HEADING_MAP: Dict[str, str] = {
        "Overview": "overview",
        "How It's Simulated": "how_simulated",
        "Working Flows": "working_flow",
        "Register Side-Effects": "register_effects",
        "State & FSM Behavior": "state_fsm",
        "Event Scheduling": "event_scheduling",
        "Interface Output (CONNECT nodes)": "interface_output",
        "Interface Input (PORT nodes)": "interface_input",
        "Code Map": "code_map",
    }

    def _parse_spec(self, spec: str) -> Dict[str, str]:
        """Split a capability spec markdown string into its constituent sections."""
        sections: Dict[str, str] = {v: "" for v in self._SPEC_HEADING_MAP.values()}
        for block in re.split(r"\n(?=## )", spec.strip()):
            m = re.match(r"^## (.+?)\n([\s\S]*)", block)
            if m:
                key = self._SPEC_HEADING_MAP.get(m.group(1).strip())
                if key:
                    sections[key] = m.group(2).strip()
        return sections

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _truncate(text: str, max_chars: int = 1_200) -> str:
        if not text:
            return ""
        text = text.strip()
        return text[:max_chars] + "\n... (truncated)" if len(text) > max_chars else text

    # ------------------------------------------------------------------
    # Prompt builders
    # ------------------------------------------------------------------

    def _prompt_capability_page(
        self,
        cap_name: str,
        spec: str,
        node_context: str,
        device_name: str,
        sub_page_summaries: Optional[List[Tuple[str, str, str]]] = None,
    ) -> str:
        """Build the LLM prompt for a single capability wiki page.

        Structured around three target audiences:
          1. Simics Device Model Developers
          2. Software Feature Validators
          3. Platform Architects
        """
        sections = self._parse_spec(spec)
        overview = sections.get("overview", "")
        how_simulated = sections.get("how_simulated", "")
        working_flow = sections.get("working_flow", "")
        register_effects = sections.get("register_effects", "")
        state_fsm = sections.get("state_fsm", "")
        event_scheduling = sections.get("event_scheduling", "")
        interface_output = sections.get("interface_output", "")
        interface_input = sections.get("interface_input", "")
        code_map = sections.get("code_map", "")

        raw_snippets = re.findall(
            r"```[^\n]*\n([\s\S]*?)```",
            working_flow + "\n" + register_effects,
        )
        snippet_block = "\n\n".join(
            f"```dml\n{s.strip()}\n```"
            for s in raw_snippets[:4]
            if s.strip()
        )

        # Build cross-reference links to section pages
        section_links = ""
        if sub_page_summaries:
            links = []
            for title, link, _ in sub_page_summaries:
                if title in ("Registers", "Interfaces", "Finite State Machines", "Events", "Attributes"):
                    links.append(f"[{title}]({link})")
            if links:
                section_links = "Related pages: " + " | ".join(links)

        return "\n".join([
            f"You are documenting the **{cap_name}** hardware capability of the "
            f"Simics DML device **{device_name}** for three target audiences:",
            "",
            "1. **Simics Device Model Developers** - DML implementation details, code "
            "structure, template dependencies, extension points, simulation fidelity notes",
            "2. **Software Feature Validators** - precise behavioral specifications needed "
            "to write and run test cases that verify this capability in Simics simulation",
            "3. **Platform Architects** - system-level integration view, signal connections, "
            "feature dependencies, and role in the overall platform design",
            "",
            "## Capability Analysis Data",
            "",
            "### Overview",
            self._truncate(overview, 3_000) or "*(not available)*",
            "",
            "### How It's Simulated",
            self._truncate(how_simulated, 2_000) or "*(not available)*",
            "",
            "### Working Flows",
            self._truncate(working_flow, 4_000) or "*(not available)*",
            "",
            "### Register Side-Effects",
            self._truncate(register_effects, 3_000) or "*(not available)*",
            "",
            "### State & FSM Behavior",
            self._truncate(state_fsm, 2_000) or "*(not available)*",
            "",
            "### Event Scheduling",
            self._truncate(event_scheduling, 1_500) or "*(not available)*",
            "",
            "### Interface Output (CONNECT nodes)",
            self._truncate(interface_output, 1_500) or "*(no output interfaces identified)*",
            "",
            "### Interface Input (PORT nodes)",
            self._truncate(interface_input, 1_500) or "*(no input interfaces identified)*",
            "",
            "### Code Map",
            self._truncate(code_map, 2_000) or "*(not available)*",
            "",
            "### DML Code Snippets",
            snippet_block or "*(no code snippets)*",
            "",
            "### Additional Code Context (from code graph)",
            self._truncate(node_context, 4_000) or "*(no additional context)*",
            "",
            "---",
            f"Generate a comprehensive wiki page for capability **{cap_name}** now.",
            "",
            "Required sections (omit any section for which no relevant data exists):",
            "",
            "#### Overview",
            "What physical or logical hardware feature this capability models. Its role in",
            "the device. Scope: what is simulated vs. stubbed.",
            "",
            "#### How It's Simulated",
            "Describe the simulation approach: which DML constructs (registers, FSMs, events,",
            "interfaces) implement the hardware behavior and what is stubbed.",
            "",
            "#### Working Flow",
            "Step-by-step behavior description:",
            "- How the capability works (state machine, flow, hardware-software handshake)",
            "- Which registers are involved and their read/write semantics",
            "- Which interface signals (PORT/CONNECT) participate and under what conditions",
            "- Event scheduling: any timers or deferred actions involved",
            "",
            "#### Register Map",
            "| Register | Bank | Access Type | Reset Value | Write Side-Effect | Read Side-Effect |",
            "|----------|------|-------------|-------------|-------------------|------------------|",
            "(Access types: RO, RW, WO, W1C, RC. Fill from Register Side-Effects data above.)",
            "",
            "#### Interface Signals",
            "| Signal | Direction | Interface Type | Trigger Condition | Action |",
            "|--------|-----------|----------------|-------------------|--------|",
            "(PORT = IN signal received by device. CONNECT = OUT signal driven by device.",
            " Skip this section if no interface signals are identified.)",
            "",
            "#### Behavioral Specification *(for Software Feature Validators)*",
            "Precise, testable behavioral statements suitable for writing test cases.",
            "Format each as: **WHEN** [stimulus] -> **THEN** [observable result]",
            "",
            "Examples of stimulus: SW writes register, signal asserted, event fired.",
            "Examples of result: register bit set, signal asserted, interrupt raised.",
            "",
            "List at least 3-5 distinct testable behaviors.",
            "",
            "#### Test Case Scenarios *(for Software Feature Validators)*",
            "| Scenario | Setup | Action | Expected Result | Verification Point |",
            "|----------|-------|--------|-----------------|--------------------| ",
            "(3-5 concrete test scenarios for the most important behaviors.)",
            "",
            "#### Implementation Notes *(for Simics Device Model Developers)*",
            "- Key DML source files implementing this capability",
            "- Template dependencies and inheritance chain",
            "- Extension / override points: how to modify or extend the behavior",
            "- Simulation fidelity: known differences from real hardware",
            "",
            "#### Platform Integration Notes *(for Platform Architects)*",
            "- Role in the overall Simics platform configuration",
            "- Required PORT/CONNECT signal connections and their counterparts",
            "- Dependencies on other device capabilities or platform services",
            "- Configuration parameters that affect this capability (if any)",
            "",
            section_links,
            "",
            "IMPORTANT: Use raw Markdown only - no ```markdown fences around the entire",
            "response. Cite sources as *Source: [filename:line]* where data permits.",
            "Write in precise, technical style appropriate for an Intel hardware specification.",
        ])

    # ------------------------------------------------------------------
    # New section-page prompt builders
    # ------------------------------------------------------------------

    def _prompt_registers_page(
        self,
        device_name: str,
        banks: List[Dict[str, Any]],
        register_analyses: Dict[str, Dict[str, Any]],
    ) -> str:
        """Build the LLM prompt for the device Registers introduction wiki page.

        Parameters
        ----------
        device_name:
            DML device name.
        banks:
            ``structure['banks']`` list from device storage.
        register_analyses:
            Full register analysis dict from ``storage.all_registers()``
            (node_id → record with write_effect, read_effect, keywords).
        """
        total_regs = sum(len(b.get("registers", [])) for b in banks)

        # Build per-bank register detail blocks
        bank_blocks: List[str] = []
        for bank in banks:
            bank_name = bank.get("name", "?")
            bank_doc = bank.get("docstring", "")
            regs = bank.get("registers", [])
            rows: List[str] = []
            for reg in regs:
                nid = reg.get("node_id", "")
                reg_name = reg.get("name", "?")
                reg_doc = reg.get("docstring", "")
                analysis = register_analyses.get(nid, {})
                write_eff_raw = analysis.get("write_effect", "*(not yet analysed)*")
                read_eff_raw = analysis.get("read_effect", "*(not yet analysed)*")
                # Skip registers where both side-effects are N/A (no meaningful data)
                if write_eff_raw.strip() == "N/A" and read_eff_raw.strip() == "N/A":
                    continue
                write_eff = self._truncate(write_eff_raw, 300)
                read_eff = self._truncate(read_eff_raw, 300)
                # Build field summary
                fields = reg.get("fields", [])
                field_names = ", ".join(f.get("name", "?") for f in fields[:8])
                if len(fields) > 8:
                    field_names += ", ..."
                rows.append(
                    f"  - **`{reg_name}`**: {reg_doc[:100] if reg_doc else ''}\n"
                    f"    - Fields: {field_names or '*(none)*'}\n"
                    f"    - Write side-effect: {write_eff}\n"
                    f"    - Read side-effect:  {read_eff}"
                )
            bank_header = (
                f"### Bank `{bank_name}`"
                + (f" — {bank_doc[:120]}" if bank_doc else "")
            )
            bank_blocks.append(bank_header + "\n" + ("\n".join(rows) or "  *(no registers)*"))

        bank_section = "\n\n".join(bank_blocks) or "*(no banks)*"

        return "\n".join([
            f"You are documenting the **register map** of Simics DML device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - DML implementation, register field layout",
            "2. **Software Feature Validators** - write/read side-effect specs for test cases",
            "3. **Platform Architects** - MMIO address map and functional grouping",
            "",
            f"## Register Banks  ({len(banks)} banks, {total_regs} registers total)",
            "",
            bank_section,
            "",
            "---",
            "Generate the **Registers** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "Brief description of the register address space layout for this device.",
            "Explain the bank organization and access mechanism (MMIO, PIO, etc.).",
            "",
            "#### Register Banks",
            "For each bank, include:",
            "- A short description of the bank's functional purpose",
            "- A register-map table:",
            "",
            "  | Register | Fields | Access | Reset Value | Write Side-Effect | Read Side-Effect |",
            "  |----------|--------|--------|-------------|-------------------|------------------|",
            "",
            "  Access types: RO, RW, WO, W1C, RC.",
            "  Fill write/read side-effects from the analysis data above.",
            "",
            "#### Implementation Notes",
            "- DML source file(s) where these registers are defined",
            "- Any notable register aliasing, shadow registers, or access restrictions",
            "- Simulation fidelity caveats (registers that are read-only stubs, etc.)",
            "",
            "IMPORTANT: Use raw Markdown only. Write in precise technical style.",
            "Cite sources as *Source: [filename]* where data permits.",
        ])

    def _prompt_interfaces_page(
        self,
        device_name: str,
        structure_interfaces: Dict[str, Any],
        interface_analyses: Dict[str, Dict[str, Any]],
    ) -> str:
        """Build the LLM prompt for the device Interfaces introduction wiki page.

        Parameters
        ----------
        device_name:
            DML device name.
        structure_interfaces:
            ``structure['interfaces']`` dict with keys ``input`` (PORT stubs)
            and ``output`` (CONNECT stubs).
        interface_analyses:
            Full interface analysis dict from ``storage.all_interfaces()``
            (node_id → record with feature, keywords, kind).
        """
        input_stubs: List[Dict] = structure_interfaces.get("input", [])
        output_stubs: List[Dict] = structure_interfaces.get("output", [])

        def _iface_lines(stubs: List[Dict], direction: str) -> str:
            lines: List[str] = []
            for stub in stubs:
                nid = stub.get("node_id", "")
                name = stub.get("name", "?")
                doc = stub.get("docstring", "")
                analysis = interface_analyses.get(nid, {})
                feature = self._truncate(
                    analysis.get("feature", "*(not yet analysed)*"), 400
                )
                lines.append(
                    f"  - **`{name}`** ({direction}){': ' + doc[:100] if doc else ''}\n"
                    f"    {feature}"
                )
            return "\n".join(lines) or f"  *(no {direction.lower()} interfaces)*"

        input_section = _iface_lines(input_stubs, "PORT/IN")
        output_section = _iface_lines(output_stubs, "CONNECT/OUT")

        return "\n".join([
            f"You are documenting the **interface signals** of Simics DML device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - PORT/CONNECT DML implementation",
            "2. **Software Feature Validators** - signal trigger conditions for test cases",
            "3. **Platform Architects** - signal connectivity and system integration",
            "",
            f"## Input Interfaces — PORT  ({len(input_stubs)} total)",
            input_section,
            "",
            f"## Output Interfaces — CONNECT  ({len(output_stubs)} total)",
            output_section,
            "",
            "---",
            "Generate the **Interfaces** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "Overview of the device's external signal connectivity. Explain the role of",
            "PORT (input) and CONNECT (output) interfaces in Simics DML.",
            "",
            "#### Input Interfaces (PORT)",
            "| Signal Name | Interface Type | Source Component | Trigger Condition | Device Action |",
            "|-------------|---------------|-----------------|-------------------|---------------|",
            "(Fill from analysis data. Source Component = infer from signal name.)",
            "",
            "#### Output Interfaces (CONNECT)",
            "| Signal Name | Interface Type | Destination | Assertion Condition | Purpose |",
            "|-------------|---------------|-------------|---------------------|---------|",
            "",
            "#### Signal Flow Diagram",
            "Mermaid `flowchart LR` showing the device in the center with PORT signals",
            "entering from the left and CONNECT signals leaving to the right.",
            "Label each edge with the signal name.",
            "If any label contains `()` or spaces, wrap it in double-quotes.",
            "",
            "#### Implementation Notes",
            "- DML source files defining these PORT/CONNECT interfaces",
            "- Template inheritance for interface implementations",
            "- Known simulation fidelity differences from real hardware",
            "",
            "IMPORTANT: Use raw Markdown only. Write in precise technical style.",
        ])

    def _prompt_fsm_page(
        self,
        device_name: str,
        fsm_analyses: List[Dict[str, Any]],
    ) -> str:
        """Build the LLM prompt for the device FSMs introduction wiki page.

        Parameters
        ----------
        device_name:
            DML device name.
        fsm_analyses:
            List of FSM analysis records from ``storage.get_fsm_analyses()``.
            Each record contains: node_id, name, docstring, flowchart,
            feature, keywords, event_names, init_states, states,
            event_triggering_points.
        """
        fsm_blocks: List[str] = []
        for fsm in fsm_analyses:
            name = fsm.get("name", "?")
            doc = fsm.get("docstring", "")
            feature = self._truncate(fsm.get("feature", "*(not available)*"), 600)
            flowchart = fsm.get("flowchart", "")
            event_names = fsm.get("event_names", [])
            init_states = [s.get("name", "?") for s in fsm.get("init_states", [])]
            states = [s.get("name", "?") for s in fsm.get("states", [])]
            trigger_pts = fsm.get("event_triggering_points", [])
            trigger_lines = "\n".join(
                "    - `{name}` triggers `{event_name}` ({file})".format(
                    name=t.get("name", "?"),
                    event_name=t.get("event_name", "?"),
                    file=t.get("file_path", ""),
                )
                for t in trigger_pts[:10]
            )

            block = "\n".join([
                f"### FSM `{name}`" + (f" — {doc[:120]}" if doc else ""),
                "",
                "**Feature description:**",
                feature,
                "",
                f"**Initial states:** {', '.join(init_states) or '*(none)*'}",
                f"**All states:** {', '.join(states) or '*(none)*'}",
                f"**Events:** {', '.join(event_names) or '*(none)*'}",
                "",
                "**State diagram:**",
                flowchart or "*(no diagram available)*",
                "",
                "**Event triggering points:**",
                trigger_lines or "  *(none identified)*",
            ])
            fsm_blocks.append(block)

        fsm_section = "\n\n---\n\n".join(fsm_blocks) or "*(no FSMs identified)*"

        return "\n".join([
            f"You are documenting the **finite state machines** of Simics DML device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - DML FSM template implementation",
            "2. **Software Feature Validators** - state transition specs for test cases",
            "3. **Platform Architects** - hardware state machine behavioral overview",
            "",
            "## FSM Analysis Data",
            "",
            fsm_section,
            "",
            "---",
            "Generate the **Finite State Machines** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "Overview of the FSM framework used in this device. Explain how DML FSM",
            "templates map to hardware state machines.",
            "",
            "#### FSMs",
            "For each FSM, include the following sub-sections:",
            "",
            "##### <FSM Name>",
            "- **Purpose**: what hardware condition/flow this FSM models",
            "- **State Diagram**: embed the Mermaid `stateDiagram-v2` block from above",
            "- **State Table**:",
            "",
            "  | State | Entry Condition | Exit Condition | Observable Effect |",
            "  |-------|----------------|----------------|-------------------|",
            "",
            "- **Event Schedule Table**:",
            "",
            "  | Event | Type | Triggering Code Location | Hardware Meaning |",
            "  |-------|------|--------------------------|-----------------|",
            "",
            "- **Behavioral Specification** (WHEN/THEN statements for test cases)",
            "",
            "#### Implementation Notes",
            "- DML source files implementing the FSM template instances",
            "- Template dependencies (fsm, fsm_state, fsm_event_handler, etc.)",
            "- Simulation fidelity: known timing or state approximations",
            "",
            "IMPORTANT: Use raw Markdown only. Write in precise technical style.",
            "Preserve Mermaid diagrams verbatim from the analysis data.",
        ])

    def _prompt_overview_page(
        self,
        device_name: str,
        structure: Dict[str, Any],
        cap_summaries: List[Tuple[str, str]],
        sub_page_summaries: List[Tuple[str, str, str]],
        cap_groups: Optional[Dict[str, List[str]]] = None,
        arch_diagram: str = "",
    ) -> str:
        """Build the LLM prompt for the device overview wiki page.

        Parameters
        ----------
        device_name:
            DML device name.
        structure:
            Storage structure dict (banks + interfaces + fsms + events + attributes).
        cap_summaries:
            List of (capability_name, overview_text) for all capabilities.
        sub_page_summaries:
            List of (page_title, relative_link, one-line summary) for all generated
            sub-pages (Registers, Interfaces, FSMs, Events, Attributes, capabilities).
        cap_groups:
            Optional grouping dict from _group_capabilities.
        arch_diagram:
            Pre-built deterministic Mermaid diagram string (or empty to let LLM build it).
        """
        banks = structure.get("banks", [])
        interfaces = structure.get("interfaces", [])
        input_ifaces = [ifc for ifc in interfaces if ifc.get("kind") == "port"]
        output_ifaces = [ifc for ifc in interfaces if ifc.get("kind") == "connect"]
        fsms = structure.get("fsms", [])
        events = structure.get("events", [])
        attributes = structure.get("attributes", [])
        total_regs = sum(len(b.get("registers", [])) for b in banks)

        bank_lines = "\n".join(
            "  - **`{name}`**: {count} register(s){doc}".format(
                name=b.get("name", "?"),
                count=len(b.get("registers", [])),
                doc=" - " + b["docstring"][:100] if b.get("docstring") else "",
            )
            for b in banks
        ) or "  *(no banks)*"

        input_lines = "\n".join(
            "  - PORT `{name}`{doc}".format(
                name=p.get("name", "?"),
                doc=" - " + p["docstring"][:120] if p.get("docstring") else "",
            )
            for p in input_ifaces
        ) or "  *(no input interfaces)*"

        output_lines = "\n".join(
            "  - CONNECT `{name}`{doc}".format(
                name=c.get("name", "?"),
                doc=" - " + c["docstring"][:120] if c.get("docstring") else "",
            )
            for c in output_ifaces
        ) or "  *(no output interfaces)*"

        fsm_lines = "\n".join(
            "  - FSM `{name}`{doc}".format(
                name=f.get("name", "?"),
                doc=" - " + f["docstring"][:100] if f.get("docstring") else "",
            )
            for f in fsms
        ) or "  *(no FSMs)*"

        event_lines = "\n".join(
            "  - Event `{name}`{doc}".format(
                name=e.get("name", "?"),
                doc=" - " + e["docstring"][:100] if e.get("docstring") else "",
            )
            for e in events
        ) or "  *(no events)*"

        attr_lines = "\n".join(
            "  - Attribute `{name}`{doc}".format(
                name=a.get("name", "?"),
                doc=" - " + a["docstring"][:100] if a.get("docstring") else "",
            )
            for a in attributes
        ) or "  *(no attributes)*"

        # Build capability lines, grouped if grouping data is available
        if cap_groups:
            group_blocks: List[str] = []
            for group_root, members in cap_groups.items():
                member_lines = "\n".join(
                    f"    - **{name}**: {self._truncate(ov, 200)}"
                    for name, ov in cap_summaries
                    if name in members
                )
                group_blocks.append(f"  *Group: {group_root}*\n{member_lines}")
            cap_lines = "\n\n".join(group_blocks)
        else:
            cap_lines = "\n".join(
                f"  - **{name}**: {self._truncate(overview, 200)}"
                for name, overview in cap_summaries
            )
        cap_lines = cap_lines or "  *(no capabilities identified)*"

        # Build real-link Documentation Index table rows
        index_rows = "\n".join(
            "| [{title}]({link}) | {summary} | Developer / Validator / Architect |".format(
                title=title,
                link=link,
                summary=summary[:120] if summary else "*see page*",
            )
            for title, link, summary in sub_page_summaries
        ) or "| *(no sub-pages generated)* | | |"

        diagram_section = (
            arch_diagram
            if arch_diagram
            else (
                "Mermaid `flowchart TD` showing the full device architecture:\n"
                "- DEVICE node at the top\n"
                "- Each Register Bank as a sub-block with a brief functional label\n"
                "- Each FSM as a sub-block connected to its controlling bank\n"
                "- PORT nodes on the left side (input signals received by the device)\n"
                "- CONNECT nodes on the right side (output signals driven by the device)\n"
                "- Labelled edges for signal/protocol names and control flows\n"
                "If any Mermaid label contains `()` or spaces, wrap it in double-quotes."
            )
        )

        return "\n".join([
            "You are a Simics device simulator developer and hardware IP expert writing",
            f"a Device Overview wiki page for device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - code structure and implementation guide",
            "2. **Software Feature Validators** - behavioral overview for test case planning",
            "3. **Platform Architects** - system-level integration and block diagram",
            "",
            "## Device Structure Summary",
            "",
            f"### Register Banks  ({len(banks)} banks, {total_regs} registers total)",
            bank_lines,
            "",
            f"### Input Interfaces - PORT  ({len(input_ifaces)} total)",
            input_lines,
            "",
            f"### Output Interfaces - CONNECT  ({len(output_ifaces)} total)",
            output_lines,
            "",
            f"### Finite State Machines  ({len(fsms)} total)",
            fsm_lines,
            "",
            f"### Hardware Events  ({len(events)} total)",
            event_lines,
            "",
            f"### Device Attributes  ({len(attributes)} total)",
            attr_lines,
            "",
            f"### Hardware Capabilities  ({len(cap_summaries)} identified)",
            cap_lines,
            "",
            "---",
            "Generate the **Device Overview** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "What physical hardware IP this device models. Its role in the Simics platform",
            "simulation. Simulation scope: what aspects of the real hardware are modeled",
            "vs. stubbed.",
            "",
            "#### Device Architecture Diagram",
            diagram_section,
            "",
            "#### System Architecture",
            "Narrative description of the data and control flow:",
            "- How software (MMIO register reads/writes) interacts with the device",
            "- How input signals (PORT) affect internal device state",
            "- How device state changes drive output signals (CONNECT)",
            "- How FSMs orchestrate state-dependent behavior",
            "- How events model hardware timers and deferred actions",
            "- Clock and reset domain overview (infer from interface names)",
            "",
            "#### Main Hardware Features",
            "Bulleted list of all hardware capabilities, grouped by functional area:",
            "- **Capability Name**: one-sentence description of what it implements",
            "",
            "#### Documentation Index",
            "| Page | Description | Audience |",
            "|------|-------------|---------|",
            index_rows,
            "",
            "#### Interface Summary",
            "| Signal Name | Direction | Interface Type | Connected Component | Purpose |",
            "|-------------|-----------|----------------|---------------------|---------|",
            "(PORT = IN, CONNECT = OUT.  Connected Component = infer from signal name.)",
            "",
            "#### Register Bank Summary",
            "| Bank | Register Count | Functional Purpose | Key Registers |",
            "|------|---------------|-------------------|---------------|",
            "",
            "#### How to Use This Documentation",
            "Brief guide for each audience:",
            "- **Simics Device Model Developers**: start with the Registers and FSMs pages",
            "  for implementation details; see capability pages for behavioral context",
            "- **Software Feature Validators**: use the behavioral specs and test case",
            "  tables in each capability page; see Registers page for side-effect details",
            "- **Platform Architects**: start with the Device Architecture Diagram and",
            "  Interface Summary; see Interfaces page for signal connectivity details",
            "",
            "IMPORTANT: Use raw Markdown only - no ```markdown fences around the entire",
            "response. Write in precise technical style (Intel HAS conventions).",
            "Use Mermaid for diagrams. If a pre-built diagram is provided above, embed it verbatim.",
        ])

    # ------------------------------------------------------------------
    # Events page prompt builder  (Phase 1 — Task 1.1)
    # ------------------------------------------------------------------

    def _prompt_events_page(
        self,
        device_name: str,
        event_stubs: List[Dict[str, Any]],
        event_analyses: Dict[str, Dict[str, Any]],
    ) -> str:
        """Build the LLM prompt for the device Events wiki page."""
        event_blocks: List[str] = []
        for stub in event_stubs:
            nid = stub.get("node_id", "")
            name = stub.get("name", "?")
            doc = stub.get("docstring", "")
            analysis = event_analyses.get(nid, {})
            feature = self._truncate(analysis.get("feature", "*(not yet analysed)*"), 600)
            keywords = ", ".join(analysis.get("keywords", [])) or "*(none)*"
            block = "\n".join([
                f"### Event `{name}`" + (f" — {doc[:120]}" if doc else ""),
                "",
                "**Feature description:**",
                feature,
                "",
                f"**Keywords:** {keywords}",
            ])
            event_blocks.append(block)

        event_section = "\n\n---\n\n".join(event_blocks) or "*(no events identified)*"
        total = len(event_stubs)

        return "\n".join([
            f"You are documenting the **hardware timing events** of Simics DML device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - DML event template implementation and scheduling",
            "2. **Software Feature Validators** - event trigger and effect specs for test cases",
            "3. **Platform Architects** - timer/deferred-action model in the overall device behavior",
            "",
            f"## Event Analysis Data  ({total} event(s))",
            "",
            event_section,
            "",
            "---",
            "Generate the **Events** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "Overview of the DML time-event mechanism used in this device. Explain how events",
            "are posted, fired, and removed, and their role in simulating hardware timers and",
            "deferred actions.",
            "",
            "#### Events",
            "For each event, include:",
            "",
            "##### <Event Name>",
            "- **Purpose**: what hardware timer or deferred action this event models",
            "- **Scheduling Table**:",
            "",
            "  | Trigger (when posted) | Delay / Interval | Cancellation Condition |",
            "  |-----------------------|-----------------|----------------------|",
            "",
            "- **Fire Action**: what happens when the event fires (register updates, signals, interrupts)",
            "- **Behavioral Specification** (WHEN/THEN statements for test cases)",
            "",
            "#### Implementation Notes",
            "- DML source files implementing the event callbacks",
            "- Event template inheritance (event, hard_reset_event, etc.)",
            "- Known timing approximations vs. real hardware",
            "",
            "IMPORTANT: Use raw Markdown only. Write in precise technical style.",
        ])

    # ------------------------------------------------------------------
    # Attributes page prompt builder  (Phase 1 — Task 1.2)
    # ------------------------------------------------------------------

    def _prompt_attributes_page(
        self,
        device_name: str,
        attribute_stubs: List[Dict[str, Any]],
        attribute_analyses: Dict[str, Dict[str, Any]],
    ) -> str:
        """Build the LLM prompt for the device Attributes wiki page."""
        attr_blocks: List[str] = []
        for stub in attribute_stubs:
            nid = stub.get("node_id", "")
            name = stub.get("name", "?")
            doc = stub.get("docstring", "")
            analysis = attribute_analyses.get(nid, {})
            feature = self._truncate(analysis.get("feature", "*(not yet analysed)*"), 600)
            keywords = ", ".join(analysis.get("keywords", [])) or "*(none)*"
            block = "\n".join([
                f"### Attribute `{name}`" + (f" — {doc[:120]}" if doc else ""),
                "",
                "**Feature description:**",
                feature,
                "",
                f"**Keywords:** {keywords}",
            ])
            attr_blocks.append(block)

        attr_section = "\n\n---\n\n".join(attr_blocks) or "*(no attributes identified)*"
        total = len(attribute_stubs)

        return "\n".join([
            f"You are documenting the **device attributes** of Simics DML device **{device_name}**.",
            "",
            "Target audiences:",
            "1. **Simics Device Model Developers** - DML attribute implementation and checkpoint behavior",
            "2. **Software Feature Validators** - configuration parameters and observable state for tests",
            "3. **Platform Architects** - device configuration interface and tuneable parameters",
            "",
            f"## Attribute Analysis Data  ({total} attribute(s))",
            "",
            attr_section,
            "",
            "---",
            "Generate the **Attributes** wiki page now.",
            "",
            "Required sections:",
            "",
            "#### Introduction",
            "Overview of the DML attribute mechanism. Distinguish the three use cases:",
            "configuration parameters, checkpoint state, and pseudo-attributes/back-doors.",
            "",
            "#### Attributes",
            "For each attribute, include:",
            "",
            "##### <Attribute Name>",
            "- **Use Case**: configuration parameter / checkpoint state / pseudo attribute",
            "- **Data Type**: infer from feature description (bool, int64, uint64, double, string, etc.)",
            "- **Get behavior**: what the get method returns and when",
            "- **Set behavior**: what the set method does (range validation, side-effects)",
            "- **Default value** (if determinable)",
            "- **Checkpoint behavior**: is this attribute saved across checkpoints?",
            "",
            "#### Attribute Reference Table",
            "| Attribute | Type | Use Case | Default | Checkpoint | Description |",
            "|-----------|------|----------|---------|------------|-------------|",
            "",
            "#### Implementation Notes",
            "- DML source file(s) defining these attributes",
            "- Template dependencies (bool_attr, int64_attr, etc.)",
            "- Any notable scripting / Python API access patterns",
            "",
            "IMPORTANT: Use raw Markdown only. Write in precise technical style.",
        ])

    # ------------------------------------------------------------------
    # Capability grouping  (Phase 1 — Task 1.3)
    # ------------------------------------------------------------------

    def _group_capabilities(
        self,
        cap_entries: List[Tuple[str, str, List[str]]],
    ) -> Dict[str, List[str]]:
        """Cluster capabilities by shared node IDs using Union-Find.

        Returns {group_root_name: [cap_name, ...]}.
        Capabilities with no node overlap each form their own group.
        """
        if not cap_entries:
            return {}

        node_to_caps: Dict[str, List[str]] = {}
        for cap_name, _, node_ids in cap_entries:
            for nid in node_ids:
                node_to_caps.setdefault(nid, []).append(cap_name)

        parent: Dict[str, str] = {name: name for name, _, _ in cap_entries}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        for names in node_to_caps.values():
            for i in range(1, len(names)):
                union(names[0], names[i])

        groups: Dict[str, List[str]] = {}
        for cap_name, _, _ in cap_entries:
            root = find(cap_name)
            groups.setdefault(root, []).append(cap_name)
        return groups

    # ------------------------------------------------------------------
    # Deterministic architecture diagram  (Phase 3 — Task 3.1)
    # ------------------------------------------------------------------

    def _build_architecture_diagram(
        self,
        device_name: str,
        structure: Dict[str, Any],
    ) -> str:
        """Build a deterministic Mermaid flowchart TD from device structure.

        Returns a fenced ```mermaid block or an empty string when the
        structure contains no nodes worth diagramming.

        The generated diagram is validated and fixed via
        :meth:`_validate_and_fix_mermaid` before being returned.
        """

        def _sanitize_id(raw: str) -> str:
            """Derive a Mermaid-safe node ID — no hyphens, brackets, or whitespace."""
            safe = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_")
            return safe or "node"

        def _q(label: str) -> str:
            """Quote a Mermaid node label when it contains special characters."""
            if re.search(r'[()"\[\]{}]', label) or " " in label:
                label = label.replace('"', "'")
                return f'"{label}"'
            return label

        banks = structure.get("banks", [])
        interfaces = structure.get("interfaces", [])
        input_ifaces = [ifc for ifc in interfaces if ifc.get("kind") == "port"]
        output_ifaces = [ifc for ifc in interfaces if ifc.get("kind") == "connect"]
        fsms = structure.get("fsms", [])
        events = structure.get("events", [])

        lines: List[str] = ["flowchart TD"]
        dev_id = _sanitize_id(device_name)
        lines.append(f"    {dev_id}[{_q(device_name)}]")

        for bank in banks:
            b_id = f"bank_{_sanitize_id(bank.get('name', 'unknown'))}"
            b_label = bank.get("name", "?")
            n_regs = len(bank.get("registers", []))
            lines.append(f"    {b_id}[{_q(f'{b_label} ({n_regs} regs)')}]")
            lines.append(f"    {dev_id} --> {b_id}")

        for fsm in fsms:
            f_id = f"fsm_{_sanitize_id(fsm.get('name', 'unknown'))}"
            f_label = fsm.get("name", "?")
            lines.append(f"    {f_id}(({_q(f_label)}))")
            lines.append(f"    {dev_id} --> {f_id}")

        for evt in events[:8]:  # cap to avoid clutter
            e_id = f"evt_{_sanitize_id(evt.get('name', 'unknown'))}"
            e_label = evt.get("name", "?")
            lines.append(f"    {e_id}[>{_q(e_label)}]")
            lines.append(f"    {dev_id} -.-> {e_id}")

        for port in input_ifaces:
            p_id = f"port_{_sanitize_id(port.get('name', 'unknown'))}"
            p_label = port.get("name", "?")
            lines.append(f"    {p_id}[/{_q(p_label)}/]")
            lines.append(f"    {p_id} -->|PORT| {dev_id}")

        for conn in output_ifaces:
            c_id = f"conn_{_sanitize_id(conn.get('name', 'unknown'))}"
            c_label = conn.get("name", "?")
            lines.append(f"    {c_id}[\\{_q(c_label)}\\]")
            lines.append(f"    {dev_id} -->|CONNECT| {c_id}")

        if len(lines) <= 2:  # only the directive + device node — nothing to diagram
            return ""

        raw_diagram = "```mermaid\n" + "\n".join(lines) + "\n```"

        # Validate and fix the generated diagram.
        fixed, warnings = self._validate_and_fix_mermaid(raw_diagram)
        if warnings:
            logger.warning(
                "SimicsDeviceWikiAgent: architecture diagram for '%s' had issues: %s",
                device_name, warnings,
            )
        # If the validator stripped our block entirely, return empty.
        if "```mermaid" not in fixed:
            logger.error(
                "SimicsDeviceWikiAgent: architecture diagram for '%s' was "
                "malformed and removed by validation.",
                device_name,
            )
            return ""
        return fixed

    # ------------------------------------------------------------------
    # Mermaid validation  (Phase 3 — Task 3.2)
    # ------------------------------------------------------------------

    _MERMAID_DIRECTIVES: frozenset = frozenset({
        "flowchart", "graph", "sequenceDiagram", "classDiagram",
        "stateDiagram", "stateDiagram-v2", "erDiagram", "gantt",
        "pie", "journey", "gitGraph", "mindmap", "timeline",
        "block-beta", "xychart-beta",
    })

    @classmethod
    def _validate_and_fix_mermaid(cls, content: str) -> Tuple[str, str]:
        """Validate all ```mermaid blocks in *content*.

        Returns (fixed_content, warning_or_empty).
        Malformed blocks are replaced with an HTML comment so the page
        remains valid Markdown.
        """
        warnings: List[str] = []

        def _check_block(block: str) -> Tuple[bool, str]:
            lines = block.strip().splitlines()
            if not lines:
                return False, "empty block"
            first_word = lines[0].strip().split()[0] if lines[0].strip() else ""
            if first_word not in cls._MERMAID_DIRECTIVES:
                return False, f"unknown directive '{first_word}'"
            opens = sum(
                ln.count("[") + ln.count("(") + ln.count("{")
                for ln in lines
            )
            closes = sum(
                ln.count("]") + ln.count(")") + ln.count("}")
                for ln in lines
            )
            # Allow small imbalance (Mermaid shape syntax uses e.g. [/ /])
            if abs(opens - closes) > 4:
                return False, f"unbalanced brackets (opens={opens}, closes={closes})"
            return True, ""

        def _replace_block(m: re.Match) -> str:  # type: ignore[type-arg]
            block = m.group(1)
            ok, reason = _check_block(block)
            if not ok:
                warnings.append(f"stripped malformed mermaid block: {reason}")
                return f"<!-- mermaid diagram removed: {reason} -->"
            return m.group(0)

        fixed = re.sub(r"```mermaid\n([\s\S]*?)```", _replace_block, content)
        return fixed, "; ".join(warnings)

    # ------------------------------------------------------------------
    # Cross-link helpers  (Phase 2)
    # ------------------------------------------------------------------

    @staticmethod
    def _page_link(title: str) -> str:
        """Return the relative Markdown filename for a given page title."""
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or "untitled"
        return f"{safe}.md"

    @staticmethod
    def _add_back_link(content: str, overview_title: str) -> str:
        """Prepend a back-link to the Device Overview to any sub-page."""
        safe = re.sub(r"[^A-Za-z0-9_-]+", "_", overview_title).strip("_")
        back_link = f"[\u2190 Device Overview]({safe}.md)\n\n---\n\n"
        return back_link + content

    # ------------------------------------------------------------------
    # Manifest helpers  (Phase 4 — Tasks 4.1–4.3)
    # ------------------------------------------------------------------

    @staticmethod
    def _manifest_path(device_name: str, output_dir: Optional[str] = None) -> Path:
        if output_dir:
            return Path(output_dir) / f".{device_name}.wiki_manifest.json"
        return _get_wiki_root() / f".{device_name}.wiki_manifest.json"

    @classmethod
    def _load_manifest(cls, device_name, output_dir: Optional[str] = None) -> Dict[str, Any]:
        """Load the existing manifest; return empty dict if absent or corrupt."""
        path = cls._manifest_path(device_name, output_dir)
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    @classmethod
    def _save_manifest(cls, manifest: Dict[str, Any], device_name: str, output_dir: Optional[str] = None) -> None:
        """Atomically persist the manifest."""
        path = cls._manifest_path(device_name, output_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    @staticmethod
    def _update_manifest(
        manifest: Dict[str, Any],
        page_key: str,
        path: str,
        source_hash: str,
    ) -> Dict[str, Any]:
        """Record a generated page into the manifest dict and return it."""
        manifest.setdefault("pages", {})[page_key] = {
            "path": path,
            "source_hash": source_hash,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        return manifest

    @staticmethod
    def _should_skip_page(
        page_key: str,
        source_hash: str,
        manifest: Dict[str, Any],
    ) -> bool:
        """Return True when the page exists on disk with the same source_hash."""
        page_rec = manifest.get("pages", {}).get(page_key, {})
        if not page_rec:
            return False
        existing_path = page_rec.get("path", "")
        if existing_path and not Path(existing_path).exists():
            return False
        return page_rec.get("source_hash") == source_hash

    @staticmethod
    def _hash_data(data: Any) -> str:
        """Return a 16-hex-char SHA-256 digest of *data* serialised as JSON."""
        raw = json.dumps(data, sort_keys=True, default=str, ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    # ------------------------------------------------------------------
    # LLM agent wrapper
    # ------------------------------------------------------------------

    def _build_agent(self) -> ChatAgent:
        config = AgentConfig(
            role="Simics Device Simulator Developer and Hardware IP Expert",
            goal="Generate precise wiki documentation for Simics DML device models",
            backstory=(
                "You are a Simics device simulator developer with deep expertise in DML "
                "device modeling, hardware IP architecture, and Intel HAS documentation "
                "conventions. You write accurate documentation grounded in actual "
                "source code and graph analysis data."
            ),
            tasks=[
                TaskConfig(
                    description="Generate a wiki page based on DML device capability data",
                    expected_output="Comprehensive Markdown wiki page",
                )
            ],
        )
        return PydanticRagAgent(self.llm_provider, config, tools=[], mcp_servers=[])

    async def _gen_page(self, agent: ChatAgent, prompt: str, ctx: ChatContext) -> str:
        """Run the LLM for one wiki page, enforcing a hard prompt size cap.

        Truncates prompts that exceed _MAX_PROMPT_CHARS to prevent
        litellm.BadRequestError: prompt token count exceeds the limit.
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
                "SimicsDeviceWikiAgent: prompt truncated from %d to %d chars",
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
    def _write_page(
        title: str,
        content: str,
        section: Optional[str] = None,
        output_dir: Optional[str] = None,
    ) -> str:
        import os as _os

        safe_title = re.sub(r"[^A-Za-z0-9_-]+", "_", title).strip("_") or "untitled"
        if output_dir:
            # Write directly under <output_dir>/<section>/<subsection>/<title>.md
            page_dir = Path(output_dir)
        else:
            page_dir = _get_wiki_root()
        if section:
            page_dir = page_dir / section
        page_dir.mkdir(parents=True, exist_ok=True)
        page_path = page_dir / f"{safe_title}.md"
        page_path.write_text(content, encoding="utf-8")
        try:
            rel = _os.path.relpath(page_path)
        except Exception:
            rel = str(page_path)
        return f"✅ Wiki page written to: {rel}"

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

    async def run_stream(  # noqa: C901
        self, ctx: ChatContext
    ) -> AsyncGenerator[ChatAgentResponse, None]:
        project_id = ctx.project_id
        user_id = ctx.user_id or ""
        device_name = ctx.query or "unknown"
        # Parse options from additional_context (JSON dict with "force" and "output" keys).
        # Falls back to legacy "--force" string check for backwards compatibility.
        _extra: Dict[str, Any] = {}
        try:
            _extra = json.loads(ctx.additional_context or "{}")
        except (json.JSONDecodeError, TypeError):
            pass
        force: bool = _extra.get("force", False) or "--force" in (ctx.additional_context or "")
        output_dir: Optional[str] = _extra.get("output") or None

        def _yield(msg: str) -> ChatAgentResponse:
            return ChatAgentResponse(response=msg, tool_calls=[], citations=[])

        # ------------------------------------------------------------------
        # Pre-flight: verify DEVICE node exists in Neo4j before running pipeline
        # ------------------------------------------------------------------
        yield _yield(f"Checking Neo4j for DEVICE node `{device_name}` in project `{project_id}`...\n")
        try:
            exists = await self._check_device_exists(project_id, device_name)
        except Exception as exc:
            logger.exception("SimicsDeviceWikiAgent: Neo4j device existence check failed")
            yield _yield(f"Error checking Neo4j: {exc}\n")
            return
        if not exists:
            yield _yield(
                f"Error: No DEVICE node found matching '{device_name}' "
                f"in project '{project_id}'. "
                "Ensure the project has been parsed and the device name is correct.\n"
            )
            return

        yield _yield(f"Loading device storage for `{device_name}`...\n")
        storage = get_device_storage(project_id=project_id, device_name=device_name)

        # Local helper: write a page with the (optional) output_dir override.
        def _write(title: str, content: str, section: Optional[str] = None) -> str:
            logger.info(f"SimicsDeviceWikiAgent: writing page {title} to {output_dir}")
            return self._write_page(title, content, section=section, output_dir=output_dir)

        # Load manifest for incremental skip (Phase 4)
        manifest: Dict[str, Any] = {} if force else self._load_manifest(device_name, output_dir=output_dir)
        if manifest and not force:
            yield _yield(
                "   [incremental] Existing manifest loaded; unchanged pages will be skipped.\n"
            )

        # ------------------------------------------------------------------
        # Step 1: Ensure capability analysis is complete
        # ------------------------------------------------------------------
        yield _yield("Checking capability analysis (analyze_capability)...\n")
        try:
            was_generated, msg = await self._ensure_capabilities_ready(
                project_id, device_name, user_id, storage
            )
            icon = "[generated]" if was_generated else "[cached]"
            yield _yield(f"   {icon} Capabilities: {msg}\n\n")
        except Exception as exc:
            logger.exception("SimicsDeviceWikiAgent: capability analysis failed")
            yield _yield(f"Capability analysis failed: {exc}\n")
            return

        # ------------------------------------------------------------------
        # Step 2: Retrieve capabilities from device storage
        # ------------------------------------------------------------------
        cap_entries = self._get_capabilities_with_nodes(storage)
        if not cap_entries:
            yield _yield(
                "No capabilities found in device storage - cannot generate wiki pages.\n"
            )
            return

        cap_names_preview = ", ".join(name for name, _, _ in cap_entries[:8])
        if len(cap_entries) > 8:
            cap_names_preview += "..."
        yield _yield(
            f"Found {len(cap_entries)} hardware capability(s):\n"
            f"   {cap_names_preview}\n\n"
        )

        # ------------------------------------------------------------------
        # Step 3: Get structure from device storage
        # ------------------------------------------------------------------
        structure = storage.get_structure()
        banks = structure.get("banks", [])
        raw_interfaces = structure.get("interfaces", {})
        # Normalise interfaces to dict format with "input"/"output" keys.
        # The legacy explore tool stored a flat list of dicts with a "kind"
        # field ("port" / "connect"); the new format is {"input": [...], "output": [...]}.
        if isinstance(raw_interfaces, list):
            input_ifaces_list = [i for i in raw_interfaces if i.get("kind") == "port"]
            output_ifaces_list = [i for i in raw_interfaces if i.get("kind") == "connect"]
            structure_interfaces: Dict[str, Any] = {
                "input": input_ifaces_list,
                "output": output_ifaces_list,
            }
        else:
            structure_interfaces = raw_interfaces
        fsm_stubs = structure.get("fsms", [])
        events = structure.get("events", [])
        attributes = structure.get("attributes", [])

        agent = self._build_agent()
        all_written: List[str] = []
        failed_caps: List[str] = []
        # Collect (page_title, relative_link, one-line summary) for the overview index
        sub_page_summaries: List[Tuple[str, str, str]] = []

        # # ------------------------------------------------------------------
        # # Step 4a: Registers page  (Task 0.2 — gate on readiness)
        # # ------------------------------------------------------------------
        # reg_step = storage.get_step_status(PipelineStep.REGISTER_ANALYSIS)
        # if reg_step == StepStatus.FAILED:
        #     yield _yield(
        #         "   [warn] Register analysis previously FAILED - side-effect data "
        #         "may be incomplete.\n"
        #     )
        # elif reg_step == StepStatus.NOT_READY:
        #     yield _yield(
        #         "   [warn] Register analysis not run - register side-effects will be "
        #         "missing. Run analyze_register_side_effect first for complete docs.\n"
        #     )
        # if banks:
        #     yield _yield("Generating Registers page...\n")
        #     try:
        #         register_analyses = storage.all_registers()
        #         reg_src_hash = self._hash_data(
        #             {"banks": banks, "analyses": list(register_analyses.values())}
        #         )
        #         if self._should_skip_page("Registers", reg_src_hash, manifest):
        #             yield _yield("   [skip] Registers (unchanged)\n")
        #             sub_page_summaries.append(
        #                 ("Registers", self._page_link("Registers"), "")
        #             )
        #         else:
        #             reg_prompt = self._prompt_registers_page(
        #                 device_name, banks, register_analyses
        #             )
        #             reg_content = await self._gen_page(agent, reg_prompt, ctx)
        #             if reg_content.strip():
        #                 reg_content, mw = self._validate_and_fix_mermaid(reg_content)
        #                 if mw:
        #                     yield _yield(f"   [warn] Registers: {mw}\n")
        #                 reg_content = self._add_back_link(reg_content, "Device_Overview")
        #                 path = _write("Registers", reg_content)
        #                 all_written.append(path)
        #                 total_regs = sum(len(b.get("registers", [])) for b in banks)
        #                 sub_page_summaries.append((
        #                     "Registers",
        #                     self._page_link("Registers"),
        #                     f"{len(banks)} bank(s), {total_regs} register(s) with write/read side-effects",
        #                 ))
        #                 manifest = self._update_manifest(
        #                     manifest, "Registers", path, reg_src_hash
        #                 )
        #                 yield _yield("   [ok] Registers\n")
        #             else:
        #                 yield _yield("   Registers page was empty - skipped\n")
        #     except Exception as exc:
        #         logger.exception("SimicsDeviceWikiAgent: registers page generation failed")
        #         yield _yield(f"   Registers page failed: {exc}\n")

        # # ------------------------------------------------------------------
        # # Step 4b: Interfaces page  (Task 0.2 — gate on readiness)
        # # ------------------------------------------------------------------
        # iface_step = storage.get_step_status(PipelineStep.INTERFACE_ANALYSIS)
        # if iface_step == StepStatus.FAILED:
        #     yield _yield(
        #         "   [warn] Interface analysis previously FAILED - feature data may be "
        #         "incomplete.\n"
        #     )
        # elif iface_step == StepStatus.NOT_READY:
        #     yield _yield(
        #         "   [warn] Interface analysis not run - interface feature data will be "
        #         "missing. Run analyze_interface first for complete docs.\n"
        #     )
        # input_ifaces = structure_interfaces.get("input", [])
        # output_ifaces = structure_interfaces.get("output", [])
        # if input_ifaces or output_ifaces:
        #     yield _yield("Generating Interfaces page...\n")
        #     try:
        #         interface_analyses = storage.all_interfaces()
        #         iface_src_hash = self._hash_data(
        #             {"ifaces": structure_interfaces, "analyses": list(interface_analyses.values())}
        #         )
        #         if self._should_skip_page("Interfaces", iface_src_hash, manifest):
        #             yield _yield("   [skip] Interfaces (unchanged)\n")
        #             sub_page_summaries.append(
        #                 ("Interfaces", self._page_link("Interfaces"), "")
        #             )
        #         else:
        #             iface_prompt = self._prompt_interfaces_page(
        #                 device_name, structure_interfaces, interface_analyses
        #             )
        #             iface_content = await self._gen_page(agent, iface_prompt, ctx)
        #             if iface_content.strip():
        #                 iface_content, mw = self._validate_and_fix_mermaid(iface_content)
        #                 if mw:
        #                     yield _yield(f"   [warn] Interfaces: {mw}\n")
        #                 iface_content = self._add_back_link(
        #                     iface_content, "Device_Overview"
        #                 )
        #                 path = _write("Interfaces", iface_content)
        #                 all_written.append(path)
        #                 sub_page_summaries.append((
        #                     "Interfaces",
        #                     self._page_link("Interfaces"),
        #                     f"{len(input_ifaces)} PORT (input) and "
        #                     f"{len(output_ifaces)} CONNECT (output) interface(s)",
        #                 ))
        #                 manifest = self._update_manifest(
        #                     manifest, "Interfaces", path, iface_src_hash
        #                 )
        #                 yield _yield("   [ok] Interfaces\n")
        #             else:
        #                 yield _yield("   Interfaces page was empty - skipped\n")
        #     except Exception as exc:
        #         logger.exception("SimicsDeviceWikiAgent: interfaces page generation failed")
        #         yield _yield(f"   Interfaces page failed: {exc}\n")

        # # ------------------------------------------------------------------
        # # Step 4c: FSMs page  (Task 0.2 — gate on readiness)
        # # ------------------------------------------------------------------
        # fsm_step = storage.get_step_status(PipelineStep.FSM_ANALYSIS)
        # if fsm_step == StepStatus.FAILED:
        #     yield _yield(
        #         "   [warn] FSM analysis previously FAILED - state diagram data may be "
        #         "incomplete.\n"
        #     )
        # elif fsm_step == StepStatus.NOT_READY and fsm_stubs:
        #     yield _yield(
        #         "   [warn] FSM analysis not run - state diagrams will be missing. "
        #         "Run analyze_fsm first for complete docs.\n"
        #     )
        # fsm_analyses = storage.get_fsm_analyses()
        # if fsm_analyses or fsm_stubs:
        #     yield _yield("Generating Finite State Machines page...\n")
        #     try:
        #         fsm_src_hash = self._hash_data(
        #             {"fsms": fsm_stubs, "analyses": fsm_analyses}
        #         )
        #         if self._should_skip_page("Finite_State_Machines", fsm_src_hash, manifest):
        #             yield _yield("   [skip] Finite State Machines (unchanged)\n")
        #             sub_page_summaries.append((
        #                 "Finite State Machines",
        #                 self._page_link("Finite_State_Machines"),
        #                 "",
        #             ))
        #         else:
        #             fsm_prompt = self._prompt_fsm_page(device_name, fsm_analyses)
        #             fsm_content = await self._gen_page(agent, fsm_prompt, ctx)
        #             if fsm_content.strip():
        #                 fsm_content, mw = self._validate_and_fix_mermaid(fsm_content)
        #                 if mw:
        #                     yield _yield(f"   [warn] FSMs: {mw}\n")
        #                 fsm_content = self._add_back_link(fsm_content, "Device_Overview")
        #                 path = _write("Finite_State_Machines", fsm_content)
        #                 all_written.append(path)
        #                 sub_page_summaries.append((
        #                     "Finite State Machines",
        #                     self._page_link("Finite_State_Machines"),
        #                     f"{len(fsm_analyses)} FSM(s) with state diagrams and event tables",
        #                 ))
        #                 manifest = self._update_manifest(
        #                     manifest, "Finite_State_Machines", path, fsm_src_hash
        #                 )
        #                 yield _yield("   [ok] Finite State Machines\n")
        #             else:
        #                 yield _yield("   FSMs page was empty - skipped\n")
        #     except Exception as exc:
        #         logger.exception("SimicsDeviceWikiAgent: FSMs page generation failed")
        #         yield _yield(f"   FSMs page failed: {exc}\n")

        # # ------------------------------------------------------------------
        # # Step 4d: Events page  (Phase 1 — Task 1.1)
        # # ------------------------------------------------------------------
        # event_step = storage.get_step_status(PipelineStep.EVENT_ANALYSIS)
        # if event_step == StepStatus.FAILED:
        #     yield _yield(
        #         "   [warn] Event analysis previously FAILED - event feature data may be "
        #         "incomplete.\n"
        #     )
        # elif event_step == StepStatus.NOT_READY and events:
        #     yield _yield(
        #         "   [warn] Event analysis not run - event feature data will be missing. "
        #         "Run analyze_event first for complete docs.\n"
        #     )
        # event_analyses = storage.all_events()
        # if events or event_analyses:
        #     yield _yield("Generating Events page...\n")
        #     try:
        #         event_src_hash = self._hash_data(
        #             {"events": events, "analyses": list(event_analyses.values())}
        #         )
        #         if self._should_skip_page("Events", event_src_hash, manifest):
        #             yield _yield("   [skip] Events (unchanged)\n")
        #             sub_page_summaries.append(
        #                 ("Events", self._page_link("Events"), "")
        #             )
        #         else:
        #             event_prompt = self._prompt_events_page(
        #                 device_name, events, event_analyses
        #             )
        #             event_content = await self._gen_page(agent, event_prompt, ctx)
        #             if event_content.strip():
        #                 event_content, mw = self._validate_and_fix_mermaid(event_content)
        #                 if mw:
        #                     yield _yield(f"   [warn] Events: {mw}\n")
        #                 event_content = self._add_back_link(
        #                     event_content, "Device_Overview"
        #                 )
        #                 path = _write("Events", event_content)
        #                 all_written.append(path)
        #                 sub_page_summaries.append((
        #                     "Events",
        #                     self._page_link("Events"),
        #                     f"{len(events)} event(s) with scheduling and hardware behavior",
        #                 ))
        #                 manifest = self._update_manifest(
        #                     manifest, "Events", path, event_src_hash
        #                 )
        #                 yield _yield("   [ok] Events\n")
        #             else:
        #                 yield _yield("   Events page was empty - skipped\n")
        #     except Exception as exc:
        #         logger.exception("SimicsDeviceWikiAgent: events page generation failed")
        #         yield _yield(f"   Events page failed: {exc}\n")

        # # ------------------------------------------------------------------
        # # Step 4e: Attributes page  (Phase 1 — Task 1.2)
        # # ------------------------------------------------------------------
        # attr_step = storage.get_step_status(PipelineStep.ATTRIBUTE_ANALYSIS)
        # if attr_step == StepStatus.FAILED:
        #     yield _yield(
        #         "   [warn] Attribute analysis previously FAILED - attribute data may be "
        #         "incomplete.\n"
        #     )
        # elif attr_step == StepStatus.NOT_READY and attributes:
        #     yield _yield(
        #         "   [warn] Attribute analysis not run - attribute feature data will be "
        #         "missing. Run analyze_attribute first for complete docs.\n"
        #     )
        # attribute_analyses = storage.all_attributes()
        # if attributes or attribute_analyses:
        #     yield _yield("Generating Attributes page...\n")
        #     try:
        #         attr_src_hash = self._hash_data(
        #             {"attributes": attributes, "analyses": list(attribute_analyses.values())}
        #         )
        #         if self._should_skip_page("Attributes", attr_src_hash, manifest):
        #             yield _yield("   [skip] Attributes (unchanged)\n")
        #             sub_page_summaries.append(
        #                 ("Attributes", self._page_link("Attributes"), "")
        #             )
        #         else:
        #             attr_prompt = self._prompt_attributes_page(
        #                 device_name, attributes, attribute_analyses
        #             )
        #             attr_content = await self._gen_page(agent, attr_prompt, ctx)
        #             if attr_content.strip():
        #                 attr_content, mw = self._validate_and_fix_mermaid(attr_content)
        #                 if mw:
        #                     yield _yield(f"   [warn] Attributes: {mw}\n")
        #                 attr_content = self._add_back_link(
        #                     attr_content, "Device_Overview"
        #                 )
        #                 path = _write("Attributes", attr_content)
        #                 all_written.append(path)
        #                 sub_page_summaries.append((
        #                     "Attributes",
        #                     self._page_link("Attributes"),
        #                     f"{len(attributes)} configuration/state attribute(s)",
        #                 ))
        #                 manifest = self._update_manifest(
        #                     manifest, "Attributes", path, attr_src_hash
        #                 )
        #                 yield _yield("   [ok] Attributes\n")
        #             else:
        #                 yield _yield("   Attributes page was empty - skipped\n")
        #     except Exception as exc:
        #         logger.exception("SimicsDeviceWikiAgent: attributes page generation failed")
        #         yield _yield(f"   Attributes page failed: {exc}\n")

        # ------------------------------------------------------------------
        # Step 5: Capability pages  (batched, with retry + Mermaid validation)
        # ------------------------------------------------------------------
        cap_groups = self._group_capabilities(cap_entries)
        batch_size = self._DEFAULT_BATCH_SIZE
        total_caps = len(cap_entries)
        total_batches = (total_caps + batch_size - 1) // batch_size

        yield _yield(
            f"\nGenerating {total_caps} capability wiki page(s) "
            f"in {total_batches} batch(es) of up to {batch_size}...\n\n"
        )

        for batch_start in range(0, total_caps, batch_size):
            batch = cap_entries[batch_start : batch_start + batch_size]
            batch_num = batch_start // batch_size + 1
            batch_names = ", ".join(name for name, _, _ in batch)
            yield _yield(f"Batch {batch_num}/{total_batches}: {batch_names}\n")

            async def _gen_cap_page(
                cap_name: str,
                spec: str,
                node_ids: List[str],
            ) -> Optional[str]:
                """Generate one capability page with up to _MAX_RETRY_COUNT retries."""
                for attempt in range(1, self._MAX_RETRY_COUNT + 1):
                    try:
                        node_ctx = await self._fetch_node_context(project_id, node_ids)
                        prompt = self._prompt_capability_page(
                            cap_name, spec, node_ctx, device_name, sub_page_summaries
                        )
                        content = await self._gen_page(agent, prompt, ctx)
                        if content.strip():
                            logger.info(
                                f"SimicsDeviceWikiAgent: generated page for '{cap_name}' (attempt {attempt})"
                            )
                            return content
                        raise ValueError("LLM returned empty content")
                    except Exception as err:
                        if attempt < self._MAX_RETRY_COUNT:
                            logger.warning(
                                f"SimicsDeviceWikiAgent: '{cap_name}' attempt {attempt}/{self._MAX_RETRY_COUNT} failed: {err}"
                            )
                        else:
                            logger.error(
                                f"SimicsDeviceWikiAgent: '{cap_name}' failed after {self._MAX_RETRY_COUNT} attempts: {err}"
                            )
                return None

            batch_tasks = [
                _gen_cap_page(cap_name, spec, node_ids)
                for cap_name, spec, node_ids in batch
            ]
            batch_results = await asyncio.gather(*batch_tasks)

            for (cap_name, spec, _), content in zip(batch, batch_results):
                if content:
                    try:
                        page_key = f"Capability-{cap_name}"
                        cap_src_hash = self._hash_data({"spec": spec})
                        if (
                            not force
                            and self._should_skip_page(page_key, cap_src_hash, manifest)
                        ):
                            yield _yield(f"   [skip] {cap_name} (unchanged)\n")
                            sub_page_summaries.append((
                                f"Capability: {cap_name}",
                                f"capabilities/{self._page_link(cap_name)}",
                                self._truncate(
                                    self._parse_spec(spec).get("overview", ""), 150
                                ),
                            ))
                            continue
                        content, mw = self._validate_and_fix_mermaid(content)
                        if mw:
                            yield _yield(f"   [warn] {cap_name}: {mw}\n")
                        content = self._add_back_link(content, "overview")
                        path = _write(cap_name, content, section="Capabilities")
                        all_written.append(path)
                        overview_text = self._parse_spec(spec).get("overview", "")
                        sub_page_summaries.append((
                            f"Capability: {cap_name}",
                            f"capabilities/{self._page_link(cap_name)}",
                            self._truncate(overview_text, 150),
                        ))
                        manifest = self._update_manifest(
                            manifest, page_key, path, cap_src_hash
                        )
                        yield _yield(f"   [ok] {cap_name}\n")
                    except Exception as exc:
                        logger.error(
                            f"SimicsDeviceWikiAgent: write failed for '{cap_name}': {exc}"
                        )
                        failed_caps.append(cap_name)
                        yield _yield(f"   [error] {cap_name}: write failed - {exc}\n")
                else:
                    failed_caps.append(cap_name)
                    yield _yield(
                        f"   [error] {cap_name}: generation failed after "
                        f"{self._MAX_RETRY_COUNT} attempt(s)\n"
                    )

        # ------------------------------------------------------------------
        # Step 6: Device overview page
        # ------------------------------------------------------------------
        yield _yield("\nGenerating device overview page...\n")
        logger.info(f"SimicsDeviceWikiAgent: generating overview page for {device_name}")
        cap_summaries: List[Tuple[str, str]] = [
            (cap_name, self._parse_spec(spec).get("overview", ""))
            for cap_name, spec, _ in cap_entries
        ]
        # Build deterministic architecture diagram (Phase 3 — Task 3.1)
        arch_diagram = self._build_architecture_diagram(device_name, structure)
        logger.info(f"SimicsDeviceWikiAgent: architecture diagram generated for {device_name}")
        try:
            overview_prompt = self._prompt_overview_page(
                device_name,
                structure,
                cap_summaries,
                sub_page_summaries,
                cap_groups=cap_groups,
                arch_diagram=arch_diagram,
            )
            overview_content = await self._gen_page(agent, overview_prompt, ctx)
            if overview_content.strip():
                overview_content, mw = self._validate_and_fix_mermaid(overview_content)
                if mw:
                    yield _yield(f"   [warn] Overview: {mw}\n")
                    logger.info(f"SimicsDeviceWikiAgent: mermaid warning in overview page for {device_name}: {mw}")
                path = _write("Device_Overview", overview_content)
                all_written.append(path)
                yield _yield("   [ok] Device Overview\n")
            else:
                yield _yield("   Overview page was empty - skipped\n")
                logger.warning(f"SimicsDeviceWikiAgent: overview page was empty for {device_name}")
        except Exception as exc:
            logger.exception(f"SimicsDeviceWikiAgent: overview page generation failed for {device_name}")
            yield _yield(f"   Overview page failed: {exc}\n")

        # ------------------------------------------------------------------
        # Final summary
        # ------------------------------------------------------------------

        # Persist manifest after all pages are written (Phase 4 — Task 4.1)
        self._save_manifest(manifest, device_name, output_dir=output_dir)
        summary_lines: List[str] = [
            f"\nWiki generation complete for device `{device_name}`!\n",
            f"{len(all_written)} page(s) written:\n",
        ]
        for p in all_written:
            summary_lines.append(f"   - {p}\n")
        if failed_caps:
            summary_lines.append(
                f"\n{len(failed_caps)} capability page(s) failed: "
                + ", ".join(failed_caps) + "\n"
            )
        logger.info("SimicsDeviceWikiAgent: wiki generation complete for %s", device_name)
        yield _yield("".join(summary_lines))
