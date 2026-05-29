"""analyze_interface_tool.py — LLM analysis of Simics DML input/output interfaces.

For a given Simics DML device this tool:

  1. Queries all PORT nodes (input interfaces) from the Neo4j code graph via:
       - DEVICE -[:CONTAINS]-> PORT  (direct)
       - DEVICE -[:CONTAINS]-> GROUP -[:CONTAINS]-> PORT  (group-nested)
  2. Queries all CONNECT nodes (output interfaces) via the same two paths.
  3. For each PORT/CONNECT, collects:
       - TEMPLATE(s) it implements  (PORT/CONNECT -[:IMPLEMENTS]-> TEMPLATE)
       - INTERFACE(s) it implements or references
           PORT:    -[:IMPLEMENTS]-> INTERFACE
           CONNECT: -[:REFERENCES]-> INTERFACE
       - FUNCTION(s) defined directly on the PORT/CONNECT
           (-[:CONTAINS]-> FUNCTION)
       - call-chain context (called-by / calls) for every template, interface,
         and function discovered above
  4. Sends the assembled DML context to an LLM which produces:
       - feature:  3-5 sentence description of the hardware signal/protocol simulated,
                   how the DML model implements it, and which files contain it
       - keywords: 2-5 short hardware concept names (e.g. "interrupt-signal",
                   "reset-signal", "AXI-master", "Q-channel")
  5. Persists results to device storage under the ``interfaces`` key.

Output::

    {
      "device_name":    "<name>",
      "project_id":     "<uuid>",
      "total_ports":    N,
      "total_connects": N,
      "done":           N,
      "failed":         N,
      "status_counts":  {...},
      "interfaces": [
        {"node_id": "...", "name": "port_name", "kind": "port",
         "feature": "...", "keywords": ["interrupt-signal", ...]},
        ...
      ]
    }
"""

from __future__ import annotations

import asyncio
import math
import re
from typing import Any, Dict, List, Set, Tuple

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    PipelineStep,
    RegStatus,
    StepStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CHUNK_TOKENS: int = 15_000
_BATCH_SIZE: int = 5
_MAX_CALLED_BY: int = 10
_MAX_CALLS: int = 10
_MAX_LLM_RETRIES: int = 3  # max attempts per LLM call before raising

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Analyze the simulated hardware connection capabilities of every PORT (input) and \
CONNECT (output) node in a Simics DML device and persist the results to device storage.

PORT nodes model INPUT connections: another device or bus holds a CONNECT that points
to this device's PORT and calls its interface methods to deliver stimuli (e.g. a reset
controller driving this device's reset port, or a primary bus performing register
read/writes via an io_memory port).

CONNECT nodes model OUTPUT connections: this device holds a reference to a PORT on
another device or bus and calls that port's interface methods to deliver stimuli
(e.g. asserting an interrupt line to an interrupt controller, sending a DMA request
to a DMA controller, or propagating a reset to a downstream device).

For each PORT (input connection) and CONNECT (output connection) the tool determines:
  - feature:  3-5 sentence description covering: what hardware signal/protocol/feature
              is simulated, how the DML model implements it, and which files contain it
  - keywords: 2-5 short hardware concept names characterising the connection
              (e.g. "interrupt-output", "reset-input", "AXI-slave", "Q-channel",
              "sideband-bus", "DMA-request")

Both direct (DEVICE → PORT/CONNECT) and group-nested
(DEVICE → GROUP → PORT/CONNECT) nodes are discovered.

:param project_id:   string — Potpie project UUID.
:param device_name:  string — DML device name (case-insensitive partial match).
:param refresh:      bool   — When true, re-analyse all interfaces (default false).
:param batch_size:   int    — Max parallel analyses per batch (default 20).
:param chunk_tokens: int    — Token budget per LLM call (default 15000).

Returns a summary dict with status counts and the list of analysed interfaces.
"""


# ---------------------------------------------------------------------------
# Token counting (tiktoken with char-based fallback)
# ---------------------------------------------------------------------------


def _make_token_counter():
    try:
        import tiktoken

        enc = tiktoken.get_encoding("cl100k_base")

        def _count(text: str) -> int:
            return max(1, len(enc.encode(text)))

        return _count
    except Exception:

        def _count(text: str) -> int:
            return max(1, math.ceil(len(text) / 4))

        return _count


_estimate_tokens = _make_token_counter()


# ---------------------------------------------------------------------------
# Context renderer
# ---------------------------------------------------------------------------


def _render_items(items: List[Dict[str, Any]]) -> str:
    """Render a list of DML context items (templates, interfaces, functions) as text."""
    lines: List[str] = []
    for item in items:
        lines.append("")
        kind = item.get("kind", "")
        name = item.get("name", "")

        if kind == "template":
            fpath = (item.get("file_path") or "").strip()
            fpath_tag = f"  [file: {fpath}]" if fpath else ""
            lines.append(f"=== TEMPLATE (via IMPLEMENTS): {name}{fpath_tag} ===")
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("source") or "").strip()
            if src:
                lines.append(src)
            for c in item.get("called-by", []):
                suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                lines.append(f"[called-by] {c['name']}{cfpath}{suffix}:")
                if c.get("source"):
                    lines.append(c["source"])
            for c in item.get("calls", []):
                suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                lines.append(f"[calls] {c['name']}{cfpath}{suffix}:")
                if c.get("source"):
                    lines.append(c["source"])

        elif kind == "interface":
            # INTERFACE nodes are abstract API definitions (C _interface_t structs) —
            # they carry no method implementation, so call chains are not rendered.
            fpath = (item.get("file_path") or "").strip()
            fpath_tag = f"  [file: {fpath}]" if fpath else ""
            lines.append(f"=== INTERFACE: {name}{fpath_tag} ===")
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("source") or "").strip()
            if src:
                lines.append(src)

        elif kind == "function":
            fpath = (item.get("file_path") or "").strip()
            fpath_tag = f"  [file: {fpath}]" if fpath else ""
            lines.append(f"=== FUNCTION: {name}{fpath_tag} ===")
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("function_source") or "").strip()
            if src:
                lines.append(src)
            for c in item.get("called-by", []):
                suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                lines.append(f"[called-by] {c['name']}{cfpath}{suffix}:")
                if c.get("source"):
                    lines.append(c["source"])
            for c in item.get("calls", []):
                suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                lines.append(f"[calls] {c['name']}{cfpath}{suffix}:")
                if c.get("source"):
                    lines.append(c["source"])

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# LLM prompt
# ---------------------------------------------------------------------------


def _analysis_prompt(
    iface_name: str,
    iface_kind: str,
    device_name: str,
    iface_docstring: str,
    items_text: str,
) -> str:
    docstring_section = (
        f"\nDocstring: {iface_docstring}\n" if iface_docstring.strip() else ""
    )

    if iface_kind == "port" and iface_name.lower() in ("gpsb", "pmsb"):
        # ----------------------------------------------------------------
        # Special case: GPSB / PMSB — platform sideband bus ports
        # ----------------------------------------------------------------
        role_section = f"""\
DML PORT — {iface_name.upper()} sideband bus interface (input connection from the sideband bus)
-------------------------------------------------------------------------------------------------
{iface_name.upper()} is a platform sideband bus port.  The sideband bus is a
low-bandwidth, non-latency-critical fabric used for device configuration,
register access, and handshake messaging between platform components — NOT for
high-throughput data movement.  Typical uses include reading/writing device
configuration registers, synchronisation handshakes, and status queries between
two IP blocks.

A sideband bus controller holds a CONNECT pointing to this device's {iface_name.upper()}
PORT.  The bus controller calls `posted`, `non_posted`, or `completion` on this port
to deliver transactions exactly as the real sideband fabric would route them.

The sideband bus interface exposes three entry-point methods on this port:

  posted(opcode, ...)
    Handles POSTED (fire-and-forget) transactions received from the bus.
    A posted transaction carries an opcode that identifies the operation
    requested.  No completion (return value) is sent back to the initiator.
    The device inspects the opcode and dispatches to the appropriate handler.

  non_posted(opcode, ...) / noposted(opcode, ...)
    Handles NON-POSTED transactions — those that require a completion response.
    The device inspects the opcode, performs the requested operation, then
    MUST send a completion back to the bus so the initiator can collect the
    result.  The response value and status are carried in the completion.

  completion(opcode, status, data, ...)
    Handles COMPLETIONS returned by the bus for transactions that THIS device
    previously sent out (via its sideband CONNECT port).  When the remote target
    has processed the device's non-posted request, the bus delivers the result
    here.  The device inspects the opcode and status, then updates internal
    state or signals software accordingly.

Key mechanics:
  - Each of the three methods switch-dispatches on `opcode` (or an equivalent
    field) to identify which specific bus operation is being handled.
  - The functions called from `posted` / `non_posted` / `completion` implement
    the per-opcode behaviour — read them carefully to understand the full set
    of operations this device supports on the sideband bus.
  - TEMPLATE nodes inherited by the port may supply shared dispatch logic or
    helper utilities reused across multiple opcodes."""

        task_direction = (
            f"What sideband operations does this {iface_name.upper()} PORT simulate?\n"
            "   - What transaction types does it handle (posted, non-posted, completion)?\n"
            "   - What are the primary opcode classes and their hardware effect on device state?\n"
            "   - Which source files implement the dispatch and handler logic?"
        )
        keyword_hint = (
            f'Sideband-bus hardware concepts, e.g.: "sideband-bus", "{iface_name.lower()}-interface",\n'
            '   "device-configuration", "register-access", "handshake", "opcode-dispatch",\n'
            '   "non-posted-transaction", "posted-transaction", "completion-handling".'
        )

    elif iface_kind == "port":
        role_section = """\
DML PORT — passive input endpoint (another device or bus calls methods on it to deliver stimuli)
------------------------------------------------------------------------------------------------
A PORT is the socket into which another device's CONNECT plugs. Once connected, the remote object
calls interface methods on this port to deliver stimuli (e.g. a reset controller calls
signal_raise(), a bus calls io_operation()). The `implement` bodies inside the port define this
device's functional response. TEMPLATE nodes (via `is`) supply shared default logic."""

        task_direction = (
            "What hardware signal or protocol does this PORT simulate?\n"
            "   - What interface(s) does it implement (from `implement` names)?\n"
            "   - What type of device or bus connects to it (inferred from interface type and port name)?\n"
            "   - What key state changes, signals, or downstream actions occur when an interface method is called?\n"
            "   - Which source files define the implementation?"
        )
        keyword_hint = (
            'Input-connection hardware concepts, e.g.: "reset-input", "interrupt-acknowledge",\n'
            '   "clock-input", "signal-port", "io-memory-slave", "AXI-slave", "PCIe-endpoint".\n'
            "   Include the connection type (what drives this port) and the signal/protocol name."
        )

    else:  # connect (iface_kind != "port")
        role_section = """\
DML CONNECT — active output endpoint (this device calls methods on a remote port to deliver stimuli)
-----------------------------------------------------------------------------------------------------
A CONNECT is the plug that inserts into a PORT on a remote device (interrupt controller, DMA
controller, downstream device, or bus). `interface` declarations inside the connect name the
Simics interface(s) the remote port must implement; FUNCTION and TEMPLATE nodes hold the logic
that decides *when* and *how* to assert the output signal or initiate a transaction."""

        task_direction = (
            "What hardware signal or protocol does this CONNECT simulate?\n"
            "   - What interface(s) does the remote target implement (from `interface` names inside the connect)?\n"
            "   - What type of remote device or bus is driven (inferred from interface type and connect name)?\n"
            "   - Under what hardware conditions does this device call the remote port, and what is the hardware effect?\n"
            "   - Which source files define when/how the output is driven?"
        )
        keyword_hint = (
            'Output-connection hardware concepts, e.g.: "interrupt-output", "reset-output",\n'
            '   "DMA-request", "signal-drive", "AXI-master", "downstream-reset", "IRQ-line".\n'
            "   Include the connection type (what remote device/bus is driven) and the signal name."
        )

    return f"""\
You are a Simics DML device model analyst.

CONTEXT — SIMICS INTERFACE COMMUNICATION MODEL
----------------------------------------------
Simics is a full-system functional simulator. Hardware is modeled at the
functional (transaction) level: device models faithfully reproduce the
programmer-visible behaviour of the hardware, not the internal silicon.

Interfaces are the primary mechanism Simics uses for device objects to
communicate with each other. A DML device can both:
  (a) IMPLEMENT interfaces — making them callable by other objects, and
  (b) USE interfaces — calling methods on connected external objects.

{role_section}

TASK
----
Analyse the {"PORT" if iface_kind == "port" else "CONNECT"} node `{iface_name}` \
of the Simics DML device `{device_name}`.{docstring_section}

The DML context below contains the TEMPLATE(s), INTERFACE(s), and FUNCTION(s)
associated with this node. TEMPLATE and FUNCTION nodes include call chains
(called-by / calls). INTERFACE nodes show only their name and description —
they are abstract API contracts with no method implementation.
{items_text}

QUESTION
--------
1. feature — In 3-5 sentences, answer all three goals:
   (1) What hardware signal, protocol, or feature does this {"PORT" if iface_kind == "port" else "CONNECT"} simulate?
   (2) How does the DML model implement it — key callbacks/templates, conditions, state/signal changes?
   (3) Guided by: {task_direction}
   If no template, interface, or function is visible: state what the name/docstring implies and note the absence.
   If nothing is known: "N/A"
   LENGTH: exactly 3-5 sentences. Do not use paragraph breaks.

2. keywords — 2-5 hardware concept or signal names (kebab-case) that best characterise this interface.
   Hint: {keyword_hint}
   Rules:
   - Specific signal/protocol names only (e.g. "interrupt-output", "AXI-slave", "reset-input", "Q-channel").
   - No generic terms: 'port', 'connect', 'interface', 'hardware-capability', 'hardware-feature', etc.
   - No 'Simics', 'DML', no code identifiers, no negative descriptors.
   - 2-5 entries, kebab-case.
   Examples: ["interrupt-output", "watchdog-reset"], ["Q-channel", "Q-active"],
   ["AXI-slave", "io-memory"], ["sideband-bus", "non-posted-transaction"].

RULES
-----
- Translate internal DML/Simics API calls to their observable hardware meaning.
- No DML calling syntax in feature — describe the hardware effect instead.
- Causality from DML code only; no invented behaviour.
- Precise language; no hedging when code shows deterministic behaviour.

code_map:
For each source file visible in the DML context above, add one or more lines:
  Defines: <file_path> — <template/method/interface declared in that file>
  Uses:    <file_path> — <template/method/interface it calls or instantiates>
If no source files are visible: N/A
"""


def _map_chunk_prompt(
    iface_name: str,
    iface_kind: str,
    device_name: str,
    chunk_id: int,
    total_chunks: int,
    items_text: str,
) -> str:
    """MAP phase prompt: extract one-sentence clues from a partial context chunk."""
    kind_label = "PORT" if iface_kind == "port" else "CONNECT"
    return f"""\
You are a Simics DML device model analyst.

CONTEXT
-------
Simics models hardware functionally. A {kind_label} node is a hardware interface endpoint:
  PORT = passive input (another device calls methods on it to deliver stimuli).
  CONNECT = active output (this device calls methods on a remote port to assert signals).

TASK — PARTIAL ANALYSIS (chunk {chunk_id + 1} of {total_chunks})
------
You are seeing a PARTIAL view of {kind_label} `{iface_name}` of device `{device_name}`.
Extract clues ONLY from the code shown — do NOT speculate beyond visible code.
{items_text}

QUESTION
--------
Based ONLY on the code shown, extract brief clues. One sentence per callback/template observed.

- feature_clue: For each TEMPLATE or FUNCTION visible: one sentence stating what hardware
  signal/protocol/feature it implements and how (key condition/state/signal change).
  If nothing visible: "none seen in this chunk"

- keywords: 2-5 hardware concept or signal names (kebab-case, hardware terms only —
  no 'Simics'/'DML', no code identifiers). Will be merged in REDUCE.

- code_map: For each source file visible in this chunk:
    Defines: <file_path> — <template/method/interface declared there>
    Uses:    <file_path> — <template/method/interface it calls or instantiates>
  If none: "none seen in this chunk"

RULES
-----
- Translate internal DML function names to observable hardware meaning.
- No DML calling syntax — describe the hardware effect.
- No speculation about code not shown in this chunk.
"""


def _reduce_prompt(
    iface_name: str,
    iface_kind: str,
    device_name: str,
    partial_clues: List[str],
) -> str:
    """REDUCE phase prompt: synthesise chunk clues into a 3-5 sentence final answer."""
    kind_label = "PORT" if iface_kind == "port" else "CONNECT"
    clues_text = "\n".join(f"Chunk {i}: {clue}" for i, clue in enumerate(partial_clues))
    return f"""\
You are a Simics DML device model analyst.

CONTEXT
-------
Simics models hardware functionally. A {kind_label} node is a hardware interface endpoint:
  PORT = passive input (another device calls methods on it to deliver stimuli).
  CONNECT = active output (this device calls methods on a remote port to assert signals).

You previously analysed {kind_label} `{iface_name}` of device `{device_name}`
in {len(partial_clues)} separate code chunks and produced partial clues.

PARTIAL CLUES
-------------
{clues_text}

TASK
----
Synthesise these partial clues into a complete answer covering all three goals:
(1) what hardware signal/protocol/feature is simulated,
(2) how the DML model implements it (key callbacks, conditions, state/signal changes),
(3) which files contain the implementation.
LENGTH: feature MUST be exactly 3-5 sentences. Do not use paragraph breaks.
If no clues in any chunk: "N/A"

RULES
-----
- Translate internal DML function names to observable hardware meaning.
- No DML calling syntax — describe hardware effects.
- Causality from clues only; no invented behaviour.
- keywords: merge all chunk keywords, distil to 2-5 hardware concept names
  (kebab-case, hardware terms only — no 'Simics'/'DML', no code identifiers).
- code_map: merge and deduplicate all code_map entries from chunks.
  Format each line as:
    Defines: <file_path> — <template/method/interface declared there>
    Uses:    <file_path> — <template/method/interface it calls or instantiates>
  If none: "N/A"
"""


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Output model for structured LLM responses
# ---------------------------------------------------------------------------


class InterfaceAnalysisOutput(BaseModel):
    """Structured output for PORT/CONNECT interface analysis."""

    feature: str = Field(
        description=(
            "3-5 sentences answering: (1) what hardware signal/protocol/feature is simulated, "
            "(2) how the DML model implements it (key callbacks, conditions, state/signal changes), "
            '(3) which files contain the implementation. "N/A" if no implementation is visible.'
        )
    )
    keywords: List[str]
    code_map: str = Field(
        default="",
        description=(
            "Source-file index for this interface.  Each line is either:\n"
            "  Defines: <file_path> — <template/method/interface it declares>\n"
            "  Uses:    <file_path> — <template/method/interface it calls or instantiates>\n"
            "Empty string if none."
        ),
    )


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeInterfaceInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name or partial name (case-insensitive match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, reset all interface records to 'pending' and re-analyse "
            "everything (default false — skip already-done records)."
        ),
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=f"Maximum number of interfaces analysed in parallel per batch (default {_BATCH_SIZE})",
    )
    chunk_tokens: int = Field(
        default=_CHUNK_TOKENS,
        description=f"Token budget per LLM call (default {_CHUNK_TOKENS})",
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeInterfaceTool:
    """Parallel LLM analysis of Simics DML input/output interface capabilities.

    Produces a 3-5 sentence `feature` per interface covering: what hardware signal/
    protocol/feature is simulated, how the DML model implements it, and which files.
    Discovers PORT (input) and CONNECT (output) nodes via two traversal paths:
      1. DEVICE -[:CONTAINS]-> PORT|CONNECT          (direct children)
      2. DEVICE -[:CONTAINS]-> GROUP -[:CONTAINS]-> PORT|CONNECT  (group-nested)

    For each node, collects DML context (templates, interfaces, functions with
    call chains) and runs an LLM analysis to produce:
      - feature:  multi-paragraph hardware capability description
      - keywords: 2-5 short hardware concept names
    """

    name = "analyze_interface"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db = sql_db
        self.user_id = user_id

        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )
        self._agent = self._build_agent(sql_db, user_id)

    @staticmethod
    def _build_agent(sql_db: Session, user_id: str):
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()
        return Agent(
            model=model,
            output_type=InterfaceAnalysisOutput,
            instructions=(
                "You are a Simics DML hardware model analyst. "
                "Analyse DML interface nodes (PORT/CONNECT) and describe the "
                "hardware capability they simulate. "
                "feature: 3-5 concise sentences answering what hardware signal/protocol "
                "is simulated, how the DML model implements it, and which files contain it. "
                'If no implementation is visible, output exactly "N/A".'
            ),
            retries=_MAX_LLM_RETRIES,
            output_retries=_MAX_LLM_RETRIES,
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def arun(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        batch_size: int = _BATCH_SIZE,
        chunk_tokens: int = _CHUNK_TOKENS,
    ) -> Dict[str, Any]:
        """Run the full interface analysis pipeline (async).

        When refresh=True, re-queries the graph for interface structural data
        and resets all existing interface records to 'pending' for re-analysis.
        """
        logger.info(
            f"AnalyzeInterfaceTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh}"
        )
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.INTERFACE_ANALYSIS)
        try:
            # Guard: refuse to start a second concurrent run.
            if not refresh and step_status == StepStatus.PROCESSING:
                logger.info(
                    f"AnalyzeInterfaceTool: interface analysis already in progress "
                    f"for device='{device_name}'"
                )
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "status": StepStatus.PROCESSING,
                    "cached": False,
                    "message": "Interface analysis is already in progress. Please check result later.",
                }

            # Fast path: return cached results when refresh is not requested and
            # the step is already marked READY.
            if not refresh and step_status == StepStatus.READY:
                done_recs = storage.get_interfaces_by_status(RegStatus.DONE)
                failed_recs = storage.get_interfaces_by_status(RegStatus.FAILED)
                keyword_map = storage.get_capability_keywords()
                if done_recs or storage.get_structure().get("no_interfaces"):
                    all_recs = storage.all_interfaces()
                    total_ports = sum(
                        1 for r in all_recs.values() if r.get("kind") == "port"
                    )
                    total_connects = sum(
                        1 for r in all_recs.values() if r.get("kind") == "connect"
                    )
                    logger.info(
                        f"AnalyzeInterfaceTool: returning cached results "
                        f"({len(done_recs)} done) for device='{device_name}'"
                    )
                    return {
                        "device_name": device_name,
                        "project_id": project_id,
                        "total_ports": total_ports,
                        "total_connects": total_connects,
                        "done": len(done_recs),
                        "failed": len(failed_recs),
                        "cached": True,
                        "status": StepStatus.READY,
                        "message": f"Returned cached results for device '{device_name}'.",
                    }

            # Step 1 — ensure exploration is complete.
            # Re-explore only when structure is absent; refresh=True means
            # "re-analyse interfaces from scratch" but does NOT force a structural
            # re-query — callers that need fresh graph data (e.g. AnalyzeCapabilityTool
            # with refresh_all=True) must invoke ExploreSimicsDeviceTool first.
            ready, missing = storage.structure_is_populated()
            if not ready and "interfaces" in missing:
                from app.modules.intelligence.tools.simics_device_tools.explore_simics_device_tool import (
                    ExploreSimicsDeviceTool,
                )

                explorer = ExploreSimicsDeviceTool(self.sql_db, self.user_id)
                explore_result = await explorer.arun(
                    project_id=project_id,
                    device_name=device_name,
                )
                if isinstance(explore_result, dict) and "error" in explore_result:
                    return explore_result
                storage.reload()

            # Check for confirmed-empty interface section.
            structure = storage.get_structure()
            if structure.get("no_interfaces"):
                storage.set_step_status(
                    PipelineStep.INTERFACE_ANALYSIS, StepStatus.READY
                )
                storage.save()
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_ports": 0,
                    "total_connects": 0,
                    "done": 0,
                    "failed": 0,
                    "cached": False,
                    "status": StepStatus.READY,
                    "message": f"No interfaces found in device '{device_name}'.",
                }

            # Crash recovery: reset stuck 'processing' records.
            storage.set_step_status(
                PipelineStep.INTERFACE_ANALYSIS, StepStatus.PROCESSING
            )
            storage.reset_interface_processing(all=refresh)
            storage.save()

            all_iface_records = storage.all_interfaces()
            # Build list of records needing analysis.
            to_analyse: List[Tuple[str, Dict[str, Any]]] = [
                (nid, rec)
                for nid, rec in all_iface_records.items()
                if rec.get("status") != RegStatus.DONE
            ]

            logger.info(
                f"AnalyzeInterfaceTool: {len(all_iface_records)} total interfaces "
                f"({len(all_iface_records) - len(to_analyse)} already done, "
                f"{len(to_analyse)} to analyse)"
            )

            # Step 2 — parallel batches.
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                for nid, _ in batch:
                    storage.mark_interface_processing(nid)
                storage.save()

                await asyncio.gather(
                    *[
                        self._analyse_interface(
                            storage=storage,
                            node_id=nid,
                            record=rec,
                            chunk_tokens=chunk_tokens,
                            batch_size=batch_size,
                        )
                        for nid, rec in batch
                    ],
                    return_exceptions=False,
                )
                storage.save()
                logger.info(
                    f"AnalyzeInterfaceTool: batch "
                    f"{batch_start}–{batch_start + len(batch) - 1} complete"
                )

            # Build output list.
            done_recs = storage.get_interfaces_by_status(RegStatus.DONE)
            counts = storage.get_interface_status_counts()
            interfaces_out = [
                {
                    "node_id": rec.get("node_id", nid),
                    "name": rec.get("name", ""),
                    "kind": rec.get("kind", ""),
                    "feature": rec.get("feature") or "",
                    "keywords": rec.get("keywords") or [],
                }
                for nid, rec in sorted(
                    done_recs.items(),
                    key=lambda kv: (kv[1].get("kind", ""), kv[1].get("name", "")),
                )
            ]

            total_ports = sum(
                1 for r in all_iface_records.values() if r.get("kind") == "port"
            )
            total_connects = sum(
                1 for r in all_iface_records.values() if r.get("kind") == "connect"
            )

            # Step 3 — merge interface keywords into capability_keywords.
            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for rec in done_recs.values():
                iface_ref = {
                    "node_id": rec.get("node_id", ""),
                    "name": rec.get("name", ""),
                    "type": rec.get("kind", ""),
                }
                for kw in rec.get("keywords") or []:
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(iface_ref)
            storage.remove_capability_keyword_nodes("port")
            storage.remove_capability_keyword_nodes("connect")
            storage.upsert_capability_keywords(keyword_map)
            storage.set_step_status(PipelineStep.INTERFACE_ANALYSIS, StepStatus.READY)
            storage.save()
            logger.info(
                f"AnalyzeInterfaceTool: merged interface keywords into capability_keywords "
                f"({len(keyword_map)} total keywords) for device='{device_name}'"
            )

            # Return a compact summary only.  The full interface records and
            # capability_keywords are already persisted to storage and must NOT
            # be included here: they can push the tool-result back into the LLM
            # prompt well above the model's context limit.
            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_ports": total_ports,
                "total_connects": total_connects,
                "done": counts.get(RegStatus.DONE, 0),
                "failed": counts.get(RegStatus.FAILED, 0),
                "total_keywords": len(keyword_map),
                "status": "complete",
            }

        except Exception as exc:
            for nid in list(storage.get_interfaces_by_status(RegStatus.PROCESSING)):
                storage.mark_interface_failed(nid, f"aborted: {exc}")
            storage.set_step_status(PipelineStep.INTERFACE_ANALYSIS, StepStatus.FAILED)
            storage.save()
            logger.exception(
                f"AnalyzeInterfaceTool: unexpected error for device='{device_name}' "
                f"project_id={project_id}: {exc}"
            )
            return {"error": str(exc)}

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        batch_size: int = _BATCH_SIZE,
        chunk_tokens: int = _CHUNK_TOKENS,
    ) -> Dict[str, Any]:
        """Synchronous wrapper: runs arun() in an event loop."""
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
            batch_size=batch_size,
            chunk_tokens=chunk_tokens,
        )
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(asyncio.run, coro)
                    return future.result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)

    # ------------------------------------------------------------------
    # Neo4j helpers
    # ------------------------------------------------------------------

    def _run_cypher(self, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Execute a read-only Cypher query synchronously."""
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(cypher, params)
            return [dict(r) for r in result]

    async def _query_interface_context(
        self,
        project_id: str,
        node_id: str,
        node_kind: str,
        max_called_by: int = _MAX_CALLED_BY,
        max_calls: int = _MAX_CALLS,
    ) -> Dict[str, Any]:
        """Query Neo4j for all DML context for one PORT or CONNECT node.

        Returns ``{"templates": [...], "interfaces": [...], "functions": [...]}``.
        """
        pid = {"project_id": project_id, "node_id": node_id}

        # ---- Templates (IMPLEMENTS edge) ------------------------------------
        tmpl_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $node_id})
                  -[:IMPLEMENTS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
            RETURN t.node_id AS id, t.name AS name, t.text AS text,
                   t.docstring AS docstring, t.file_path AS file_path
            ORDER BY t.name
            """,
            pid,
        )

        seen_tmpl_ids: Set[str] = set()
        templates: List[Dict[str, Any]] = []
        for row in tmpl_rows:
            tmpl_id = row.get("id", "")
            if tmpl_id in seen_tmpl_ids or not (row.get("text") or "").strip():
                continue
            seen_tmpl_ids.add(tmpl_id)

            callers = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                      -[:REFERENCES]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                      <-[:CONTAINS]-(t:NODE {repoId: $project_id, node_id: $tmpl_id})
                RETURN DISTINCT caller.name AS name, caller.text AS text,
                       caller.docstring AS docstring, caller.file_path AS file_path
                ORDER BY caller.name
                LIMIT $limit
                """,
                {**pid, "tmpl_id": tmpl_id, "limit": max_called_by},
            )
            called = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (t:NODE {repoId: $project_id, node_id: $tmpl_id})
                      -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                      -[:REFERENCES]->(c:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN DISTINCT c.name AS name, c.text AS text,
                       c.docstring AS docstring, c.file_path AS file_path
                ORDER BY c.name
                LIMIT $limit
                """,
                {**pid, "tmpl_id": tmpl_id, "limit": max_calls},
            )
            templates.append(
                {
                    "name": row.get("name") or "",
                    "file_path": (row.get("file_path") or "").strip(),
                    "description": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                    "called-by": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                            "file_path": (r.get("file_path") or "").strip(),
                        }
                        for r in callers
                    ],
                    "calls": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                            "file_path": (r.get("file_path") or "").strip(),
                        }
                        for r in called
                    ],
                }
            )

        # ---- Interfaces: IMPLEMENTS for PORT, REFERENCES for CONNECT ---------
        iface_edge = "IMPLEMENTS" if node_kind == "port" else "REFERENCES"
        iface_rows = await asyncio.to_thread(
            self._run_cypher,
            f"""
            MATCH (n:NODE {{repoId: $project_id, node_id: $node_id}})
                  -[:{iface_edge}]->(i:NODE {{repoId: $project_id, type: 'INTERFACE'}})
            RETURN i.node_id AS id, i.name AS name, i.text AS text,
                   i.docstring AS docstring, i.file_path AS file_path
            ORDER BY i.name
            """,
            pid,
        )

        seen_iface_ids: Set[str] = set()
        interfaces: List[Dict[str, Any]] = []
        for row in iface_rows:
            iface_id = row.get("id", "")
            if iface_id in seen_iface_ids:
                continue
            seen_iface_ids.add(iface_id)

            # INTERFACE nodes are abstract API definitions — they carry no method
            # implementation, so there are no meaningful call chains to collect.
            interfaces.append(
                {
                    "name": row.get("name") or "",
                    "file_path": (row.get("file_path") or "").strip(),
                    "description": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                    "called-by": [],
                    "calls": [],
                }
            )

        # ---- Functions (CONTAINS edge from PORT/CONNECT) --------------------
        fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $node_id})
                  -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN m.node_id AS id, m.name AS name, m.text AS text,
                   m.docstring AS docstring, m.file_path AS file_path
            ORDER BY m.name
            """,
            pid,
        )

        functions: List[Dict[str, Any]] = []
        for fn in fn_rows:
            fn_id = fn.get("id", "")
            fp = {**pid, "fn_id": fn_id}

            callers = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                      -[:REFERENCES]->(t:NODE {repoId: $project_id, node_id: $fn_id})
                RETURN DISTINCT caller.name AS name, caller.text AS text,
                       caller.docstring AS docstring, caller.file_path AS file_path
                ORDER BY caller.name
                LIMIT $limit
                """,
                {**fp, "limit": max_called_by},
            )
            called = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (fn:NODE {repoId: $project_id, node_id: $fn_id})
                      -[:REFERENCES]->(t:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN DISTINCT t.name AS name, t.text AS text,
                       t.docstring AS docstring, t.file_path AS file_path
                ORDER BY t.name
                LIMIT $limit
                """,
                {**fp, "limit": max_calls},
            )
            functions.append(
                {
                    "name": fn.get("name") or "",
                    "file_path": (fn.get("file_path") or "").strip(),
                    "description": (fn.get("docstring") or "").strip(),
                    "function_source": (fn.get("text") or "").strip(),
                    "called-by": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                            "file_path": (r.get("file_path") or "").strip(),
                        }
                        for r in callers
                    ],
                    "calls": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                            "file_path": (r.get("file_path") or "").strip(),
                        }
                        for r in called
                    ],
                }
            )

        return {
            "templates": templates,
            "interfaces": interfaces,
            "functions": functions,
        }

    def _build_items_list(
        self,
        templates: List[Dict[str, Any]],
        interfaces: List[Dict[str, Any]],
        functions: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Assemble items in priority order: templates → interfaces → functions."""
        items: List[Dict[str, Any]] = []
        for tmpl in templates:
            items.append(
                {
                    "kind": "template",
                    "name": tmpl.get("name") or "",
                    "file_path": tmpl.get("file_path") or "",
                    "description": tmpl.get("description") or "",
                    "source": tmpl.get("source") or "",
                    "called-by": tmpl.get("called-by") or [],
                    "calls": tmpl.get("calls") or [],
                }
            )
        for iface in interfaces:
            items.append(
                {
                    "kind": "interface",
                    "name": iface.get("name") or "",
                    "file_path": iface.get("file_path") or "",
                    "description": iface.get("description") or "",
                    "source": iface.get("source") or "",
                    "called-by": iface.get("called-by") or [],
                    "calls": iface.get("calls") or [],
                }
            )
        for fn in functions:
            items.append(
                {
                    "kind": "function",
                    "name": fn.get("name") or "",
                    "file_path": fn.get("file_path") or "",
                    "description": fn.get("description") or "",
                    "function_source": fn.get("function_source") or "",
                    "called-by": fn.get("called-by") or [],
                    "calls": fn.get("calls") or [],
                }
            )
        return items

    async def _call_llm(
        self, prompt: str, max_retries: int = _MAX_LLM_RETRIES
    ) -> InterfaceAnalysisOutput:
        """Call the analysis agent and return a typed InterfaceAnalysisOutput."""
        last_exc: Exception = RuntimeError("No attempts made")
        for attempt in range(1, max_retries + 1):
            try:
                result = await self._agent.run(prompt)
                return result.output
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries:
                    logger.debug(
                        f"AnalyzeInterfaceTool._call_llm: attempt {attempt}/{max_retries} "
                        f"failed (will retry): {exc}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeInterfaceTool._call_llm: all {max_retries} attempts failed: {exc}"
                    )
        raise last_exc

    def _chunk_interfaces(
        self, items: List[Dict[str, Any]], chunk_tokens: int, prompt_template: str
    ) -> List[List[Dict[str, Any]]]:
        """Split interface items into token-bounded chunks, reserving space for prompt."""
        prompt_tokens = _estimate_tokens(prompt_template)
        effective_limit = max(1, chunk_tokens - prompt_tokens)
        chunks = []
        current = []
        current_tokens = 0
        for item in items:
            tokens = _estimate_tokens(_render_items([item]))
            if current and current_tokens + tokens > effective_limit:
                chunks.append(current)
                current = [item]
                current_tokens = tokens
            else:
                current.append(item)
                current_tokens += tokens
        if current:
            chunks.append(current)
        return chunks

    async def _map_reduce_interfaces(
        self,
        iface_name,
        iface_kind,
        device_name,
        iface_doc,
        items,
        chunk_tokens,
        batch_size: int = _BATCH_SIZE,
    ):
        """Map-reduce LLM analysis for large interface contexts.

        MAP: each chunk produces one-sentence-per-callback clues (not a final answer).
        REDUCE: a final LLM call synthesises all clues into a 3-5 sentence answer.
        """
        map_template = _map_chunk_prompt(
            iface_name=iface_name,
            iface_kind=iface_kind,
            device_name=device_name,
            chunk_id=0,
            total_chunks=1,
            items_text="",
        )
        chunks = self._chunk_interfaces(items, chunk_tokens, map_template)
        total_chunks = len(chunks)

        # MAP phase: collect partial clues from each chunk in parallel batches.
        map_results: List[InterfaceAnalysisOutput] = []
        for _batch_start in range(0, total_chunks, batch_size):
            _batch = chunks[_batch_start : _batch_start + batch_size]
            _prompts = [
                _map_chunk_prompt(
                    iface_name=iface_name,
                    iface_kind=iface_kind,
                    device_name=device_name,
                    chunk_id=_batch_start + i,
                    total_chunks=total_chunks,
                    items_text=_render_items(chunk),
                )
                for i, chunk in enumerate(_batch)
            ]
            _batch_results = await asyncio.gather(
                *[self._call_llm(p) for p in _prompts]
            )
            map_results.extend(_batch_results)

        # REDUCE phase: synthesise all clues into a single 3-5 sentence answer.
        partial_clues = [r.feature.strip() for r in map_results if r.feature.strip()]
        reduce_prompt = _reduce_prompt(
            iface_name=iface_name,
            iface_kind=iface_kind,
            device_name=device_name,
            partial_clues=partial_clues,
        )
        reduced = await self._call_llm(reduce_prompt)
        feature = reduced.feature.strip()
        keywords = list(
            {
                re.sub(r"\s+", "-", k.strip().lower())
                for k in reduced.keywords
                if k.strip()
            }
        )
        # Merge code_maps from all MAP results plus REDUCE result.
        all_code_maps = [r.code_map.strip() for r in map_results if r.code_map.strip()]
        if reduced.code_map.strip():
            all_code_maps.append(reduced.code_map.strip())
        code_map = "\n".join(all_code_maps)
        return feature, keywords, code_map

    async def _analyse_interface(
        self,
        storage: SimicsDeviceStorage,
        node_id: str,
        record: Dict[str, Any],
        chunk_tokens: int = _CHUNK_TOKENS,
        batch_size: int = _BATCH_SIZE,
    ) -> None:
        """Analyse one PORT or CONNECT node and update storage with the result."""
        iface_name = record.get("name", node_id)
        iface_kind = record.get("kind", "port")
        iface_doc = record.get("docstring", "")
        device_name = record.get("device_name", "")
        project_id = record.get("project_id", "")

        try:
            context = await self._query_interface_context(
                project_id=project_id,
                node_id=node_id,
                node_kind=iface_kind,
            )
            items = self._build_items_list(
                templates=context["templates"],
                interfaces=context["interfaces"],
                functions=context["functions"],
            )
            # Map-reduce if too many items or token size is large
            prompt_template = _analysis_prompt(
                iface_name=iface_name,
                iface_kind=iface_kind,
                device_name=device_name,
                iface_docstring=iface_doc,
                items_text="__ITEMS__",
            )
            items_text = _render_items(items)
            prompt = _analysis_prompt(
                iface_name=iface_name,
                iface_kind=iface_kind,
                device_name=device_name,
                iface_docstring=iface_doc,
                items_text=items_text,
            )
            total_tokens = _estimate_tokens(prompt)
            if total_tokens > chunk_tokens:
                feature, keywords, code_map = await self._map_reduce_interfaces(
                    iface_name,
                    iface_kind,
                    device_name,
                    iface_doc,
                    items,
                    chunk_tokens,
                    batch_size=batch_size,
                )
            else:
                result = await self._call_llm(prompt)
                feature = result.feature.strip()
                keywords = [
                    re.sub(r"\s+", "-", k.strip().lower())
                    for k in result.keywords
                    if k.strip()
                ]
                code_map = result.code_map.strip()

            storage.upsert_interface_result(
                node_id, feature, keywords, code_map=code_map
            )
            logger.debug(
                f"AnalyzeInterfaceTool: done {iface_kind}/{iface_name} "
                f"keywords={keywords}"
            )

        except Exception as exc:
            logger.warning(
                f"AnalyzeInterfaceTool: failed {iface_kind}/{iface_name}: {exc}"
            )
            storage.mark_interface_failed(node_id, str(exc))

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# LangChain factory
# ---------------------------------------------------------------------------


def get_analyze_interface_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeInterfaceTool."""
    tool = AnalyzeInterfaceTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeInterfaceTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeInterfaceInput,
    )
