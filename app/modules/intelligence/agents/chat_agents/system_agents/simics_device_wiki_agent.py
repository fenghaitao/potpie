"""SimicsDeviceWikiAgent — Generate wiki documentation for a Simics DML device model
using the device analysis pipeline tools.

Pipeline
--------
  1. explore_simics_device     — discover device structure (banks, registers, fields,
                                  PORT/CONNECT interfaces) if not yet in storage.
  2. analyze_register_side_effect — LLM analysis of register read/write behaviors
                                    if any registers are pending/processing.
  3. analyze_interface         — LLM analysis of PORT/CONNECT interface capabilities
                                  if any interfaces are pending/processing.
  4. analyze_capability        — derive hardware capability domains from keywords
                                  if capabilities are not yet generated.
  5. Retrieve capabilities     — read all capability specs and associated node IDs
                                  from device storage.
  6. Generate capability pages — one wiki page per capability, batched (default 5),
                                  with up to 3 retries per page on failure.
                                  Node context enriched via get_code_graph_from_node_id.
  7. Generate overview page    — device structure block diagram, system architecture,
                                  main features list as overview page.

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
import re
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

    # ------------------------------------------------------------------
    # Pipeline steps
    # ------------------------------------------------------------------

    async def _ensure_structure_ready(
        self,
        project_id: str,
        device_name: str,
        user_id: str,
        storage: Any,
    ) -> Tuple[bool, str]:
        """Explore device structure via explore_simics_device if not yet in storage.

        Returns (was_explored, status_message).
        """
        if storage.structure_is_populated():
            structure = storage.get_structure()
            banks = structure.get("banks", [])
            ifaces = structure.get("interfaces", {})
            return False, (
                f"{len(banks)} bank(s), "
                f"{len(ifaces.get('input', []))} port(s), "
                f"{len(ifaces.get('output', []))} connect(s) [cached]"
            )

        result = await self._explore_tool(user_id).arun(
            project_id=project_id,
            device_name=device_name,
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(f"explore_simics_device failed: {result['error']}")

        storage.reload()
        structure = storage.get_structure()
        banks = structure.get("banks", [])
        ifaces = structure.get("interfaces", {})
        return True, (
            f"{len(banks)} bank(s), "
            f"{len(ifaces.get('input', []))} port(s), "
            f"{len(ifaces.get('output', []))} connect(s) [explored]"
        )

    async def _ensure_registers_analyzed(
        self,
        project_id: str,
        device_name: str,
        user_id: str,
        storage: Any,
    ) -> Tuple[bool, str]:
        """Run analyze_register_side_effect if any registers are pending/processing.

        Returns (was_analyzed, status_message).
        """
        counts = storage.get_register_status_counts()
        pending = counts.get(RegStatus.PENDING, 0)
        processing = counts.get(RegStatus.PROCESSING, 0)
        done = counts.get(RegStatus.DONE, 0)
        total = counts.get("all", 0)

        if total == 0:
            return False, "no registers found"
        if pending == 0 and processing == 0:
            return False, f"{done}/{total} done [cached]"

        await self._analyze_register_tool(user_id).arun(
            project_id=project_id,
            device_name=device_name,
        )
        storage.reload()
        nc = storage.get_register_status_counts()
        return True, (
            f"{nc.get(RegStatus.DONE, 0)}/{nc.get('all', 0)} done "
            f"({nc.get(RegStatus.FAILED, 0)} failed)"
        )

    async def _ensure_interfaces_analyzed(
        self,
        project_id: str,
        device_name: str,
        user_id: str,
        storage: Any,
    ) -> Tuple[bool, str]:
        """Run analyze_interface if any interfaces are pending/processing.

        Returns (was_analyzed, status_message).
        """
        counts = storage.get_interface_status_counts()
        pending = counts.get(RegStatus.PENDING, 0)
        processing = counts.get(RegStatus.PROCESSING, 0)
        done = counts.get(RegStatus.DONE, 0)
        total = counts.get("all", 0)

        if total == 0:
            return False, "no interfaces found"
        if pending == 0 and processing == 0:
            return False, f"{done}/{total} done [cached]"

        await self._analyze_interface_tool(user_id).arun(
            project_id=project_id,
            device_name=device_name,
        )
        storage.reload()
        nc = storage.get_interface_status_counts()
        return True, (
            f"{nc.get(RegStatus.DONE, 0)}/{nc.get('all', 0)} done "
            f"({nc.get(RegStatus.FAILED, 0)} failed)"
        )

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
        if cap_status == StepStatus.PROCESSING:
            return False, "analysis already in progress"

        result = await self._analyze_capability_tool(user_id).arun(
            project_id=project_id,
            device_name=device_name,
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(f"analyze_capability failed: {result['error']}")

        storage.reload()
        new_caps = storage.get_capabilities()
        return True, f"{len(new_caps)} capability(s) generated"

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

    _SPEC_HEADING_MAP: Dict[str, str] = {
        "Overview": "overview",
        "Features": "features",
        "Output Signal Behavior": "signal_behavior",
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
    ) -> str:
        """Build the LLM prompt for a single capability wiki page.

        Structured around three target audiences:
          1. Simics Device Model Developers
          2. Software Feature Validators
          3. Platform Architects
        """
        sections = self._parse_spec(spec)
        overview = sections.get("overview", "")
        features = sections.get("features", "")
        signal_behavior = sections.get("signal_behavior", "")
        code_map = sections.get("code_map", "")

        raw_snippets = re.findall(r"```[^\n]*\n([\s\S]*?)```", features)
        snippet_block = "\n\n".join(
            f"```dml\n{s.strip()}\n```"
            for s in raw_snippets[:4]
            if s.strip()
        )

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
            "### Feature Description",
            self._truncate(features, 5_000) or "*(not available)*",
            "",
            "### Signal and Interface Behavior",
            self._truncate(signal_behavior, 2_000) or "*(no interface signals identified)*",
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
            "#### Feature Description",
            "Detailed step-by-step behavior description:",
            "- How the capability works (state machine, flow, hardware-software handshake)",
            "- Which registers are involved and their read/write semantics",
            "- Which interface signals (PORT/CONNECT) participate and under what conditions",
            "",
            "#### Register Map",
            "| Register | Bank | Access Type | Reset Value | Write Side-Effect | Read Side-Effect |",
            "|----------|------|-------------|-------------|-------------------|------------------|",
            "(Access types: RO, RW, WO, W1C, RC. Fill from feature description above.)",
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
            "IMPORTANT: Use raw Markdown only - no ```markdown fences around the entire",
            "response. Cite sources as *Source: [filename:line]* where data permits.",
            "Write in precise, technical style appropriate for an Intel hardware specification.",
        ])

    def _prompt_overview_page(
        self,
        device_name: str,
        structure: Dict[str, Any],
        cap_summaries: List[Tuple[str, str]],
    ) -> str:
        """Build the LLM prompt for the device overview wiki page.

        Parameters
        ----------
        device_name:
            DML device name.
        structure:
            Storage structure dict (banks + interfaces).
        cap_summaries:
            List of (capability_name, overview_text) for all capabilities.
        """
        banks = structure.get("banks", [])
        interfaces = structure.get("interfaces", {})
        input_ifaces = interfaces.get("input", [])
        output_ifaces = interfaces.get("output", [])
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

        cap_lines = "\n".join(
            f"  - **{name}**: {self._truncate(overview, 200)}"
            for name, overview in cap_summaries
        ) or "  *(no capabilities identified)*"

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
            "#### Block Diagram",
            "Mermaid `flowchart TD` showing:",
            "- DEVICE node at the top",
            "- Each Register Bank as a sub-block with a brief functional label",
            "- PORT nodes on the left side (input signals received by the device)",
            "- CONNECT nodes on the right side (output signals driven by the device)",
            "- Labelled edges for signal/protocol names where known",
            "If any Mermaid label contains `()` or spaces, wrap it in double-quotes.",
            "",
            "#### System Architecture",
            "Narrative description of the data and control flow:",
            "- How software (MMIO register reads/writes) interacts with the device",
            "- How input signals (PORT) affect internal device state",
            "- How device state changes drive output signals (CONNECT)",
            "- Clock and reset domain overview (infer from interface names)",
            "",
            "#### Main Hardware Features",
            "Bulleted list of all hardware capabilities implemented by this device model:",
            "- **Capability Name**: one-sentence description of what it implements",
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
            "- **Simics Device Model Developers**: point to capability pages for",
            "  implementation details; note entry-point DML file",
            "- **Software Feature Validators**: point to behavioral specs and test",
            "  case tables in each capability page",
            "- **Platform Architects**: point to Interface Summary and Block Diagram;",
            "  note signal configuration requirements",
            "",
            "IMPORTANT: Use raw Markdown only - no ```markdown fences around the entire",
            "response. Write in precise technical style (Intel HAS conventions).",
            "Use Mermaid for diagrams.",
        ])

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
        return PydanticRagAgent(self.llm_provider, config, [])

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

    async def run_stream(  # noqa: C901
        self, ctx: ChatContext
    ) -> AsyncGenerator[ChatAgentResponse, None]:
        project_id = ctx.project_id
        user_id = ctx.user_id or ""
        device_name = ctx.project_name or "unknown"

        def _yield(msg: str) -> ChatAgentResponse:
            return ChatAgentResponse(response=msg, tool_calls=[], citations=[])

        # Step 1: Ensure device structure is explored
        yield _yield(f"Loading device storage for `{device_name}`...\n")
        storage = get_device_storage(project_id=project_id, device_name=device_name)

        yield _yield("Checking device structure (explore_simics_device)...\n")
        try:
            was_explored, msg = await self._ensure_structure_ready(
                project_id, device_name, user_id, storage
            )
            icon = "[explored]" if was_explored else "[cached]"
            yield _yield(f"   {icon} {msg}\n\n")
        except Exception as exc:
            logger.exception("SimicsDeviceWikiAgent: structure exploration failed")
            yield _yield(f"Failed to explore device structure: {exc}\n")
            return

        structure = storage.get_structure()
        banks = structure.get("banks", [])
        if not banks:
            yield _yield(
                "No BANK nodes found in the code graph for this device.\n"
                "Ensure the repository has been parsed with DML SCIP indexing enabled "
                "(.potpieallowed.json must include '*.dml' in language).\n"
            )
            return

        # Step 2: Ensure register analysis is complete
        yield _yield(
            "Checking register side-effect analysis (analyze_register_side_effect)...\n"
        )
        try:
            was_analyzed, msg = await self._ensure_registers_analyzed(
                project_id, device_name, user_id, storage
            )
            icon = "[analyzed]" if was_analyzed else "[cached]"
            yield _yield(f"   {icon} Registers: {msg}\n\n")
        except Exception as exc:
            logger.warning("SimicsDeviceWikiAgent: register analysis issue: %s", exc)
            yield _yield(f"Register analysis encountered issues: {exc}\n")

        # Step 3: Ensure interface analysis is complete
        yield _yield("Checking interface analysis (analyze_interface)...\n")
        try:
            was_analyzed, msg = await self._ensure_interfaces_analyzed(
                project_id, device_name, user_id, storage
            )
            icon = "[analyzed]" if was_analyzed else "[cached]"
            yield _yield(f"   {icon} Interfaces: {msg}\n\n")
        except Exception as exc:
            logger.warning("SimicsDeviceWikiAgent: interface analysis issue: %s", exc)
            yield _yield(f"Interface analysis encountered issues: {exc}\n")

        # Step 4: Ensure capability analysis is complete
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

        # Step 5: Retrieve capabilities from device storage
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

        # Step 6: Generate capability wiki pages (batched, with retry)
        batch_size = self._DEFAULT_BATCH_SIZE
        total_caps = len(cap_entries)
        total_batches = (total_caps + batch_size - 1) // batch_size

        yield _yield(
            f"Generating {total_caps} capability wiki page(s) "
            f"in {total_batches} batch(es) of up to {batch_size}...\n\n"
        )

        agent = self._build_agent()
        section = "Project Overview"
        subsection = f"Simics Device {self._to_filename(device_name)}"
        all_written: List[str] = []
        failed_caps: List[str] = []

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
                            cap_name, spec, node_ctx, device_name
                        )
                        content = await self._gen_page(agent, prompt, ctx)
                        if content.strip():
                            return content
                        raise ValueError("LLM returned empty content")
                    except Exception as err:
                        if attempt < self._MAX_RETRY_COUNT:
                            logger.warning(
                                "SimicsDeviceWikiAgent: '%s' attempt %d/%d failed: %s",
                                cap_name, attempt, self._MAX_RETRY_COUNT, err,
                            )
                        else:
                            logger.error(
                                "SimicsDeviceWikiAgent: '%s' failed after %d attempts: %s",
                                cap_name, self._MAX_RETRY_COUNT, err,
                            )
                return None

            batch_tasks = [
                _gen_cap_page(cap_name, spec, node_ids)
                for cap_name, spec, node_ids in batch
            ]
            batch_results = await asyncio.gather(*batch_tasks)

            for (cap_name, _, _), content in zip(batch, batch_results):
                if content:
                    try:
                        path = self._write_page(
                            section,
                            subsection,
                            f"Capability - {cap_name}",
                            content,
                        )
                        all_written.append(path)
                        yield _yield(f"   [ok] {cap_name}\n")
                    except Exception as exc:
                        logger.error(
                            "SimicsDeviceWikiAgent: write failed for '%s': %s",
                            cap_name, exc,
                        )
                        failed_caps.append(cap_name)
                        yield _yield(f"   [error] {cap_name}: write failed - {exc}\n")
                else:
                    failed_caps.append(cap_name)
                    yield _yield(
                        f"   [error] {cap_name}: generation failed after "
                        f"{self._MAX_RETRY_COUNT} attempt(s)\n"
                    )

        # Step 7: Generate device overview page
        yield _yield("\nGenerating device overview page...\n")
        cap_summaries: List[Tuple[str, str]] = [
            (cap_name, self._parse_spec(spec).get("overview", ""))
            for cap_name, spec, _ in cap_entries
        ]
        try:
            overview_prompt = self._prompt_overview_page(
                device_name, structure, cap_summaries
            )
            overview_content = await self._gen_page(agent, overview_prompt, ctx)
            if overview_content.strip():
                path = self._write_page(
                    section, subsection, "Device Overview", overview_content
                )
                all_written.append(path)
                yield _yield("   [ok] Device Overview\n")
            else:
                yield _yield("   Overview page was empty - skipped\n")
        except Exception as exc:
            logger.exception("SimicsDeviceWikiAgent: overview page generation failed")
            yield _yield(f"   Overview page failed: {exc}\n")

        # Final summary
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
        yield _yield("".join(summary_lines))
