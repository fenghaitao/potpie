"""analyze_register_side_effect_tool.py — Parallel LLM analysis of DML register side effects.

For a given Simics DML device this tool:

  1. **Ensures structure** — if the device's bank/register/field hierarchy is not
     yet in storage, calls :class:`ExploreSimicsDeviceTool` to populate it.
  2. **Incremental analysis** — for each register in the structure:
       - ``status == done``        → skip (already analysed)
       - ``status != done``        → dispatch a parallel LLM sub-task
  3. **Parallelism** — registers are dispatched in batches of ``batch_size``
     (default 30) using ``asyncio.gather``.  Each batch writes its results to
     storage before the next batch starts.
  4. **Chunking (map-reduce)** — registers whose DML context exceeds
     ``chunk_tokens`` (default 15 000 tokens) are split into chunks.  Each
     chunk is analysed in parallel (MAP phase) and the partial results are
     synthesised in a final REDUCE LLM call (SKILL.md steps 2b/2c/2d).
  5. **Capability keywords** — after all registers reach ``done``, every
     register's keywords are merged into a deduplicated device-level
     ``capability_keywords`` list and persisted to storage.
  6. **Crash recovery** — any ``processing`` records from a previous
     interrupted run are reset to ``pending`` at startup.

Output::

    {
      "device_name":         "<name>",
      "project_id":          "<uuid>",
      "total_registers":     N,
      "done":                N,
      "failed":              N,
      "skipped_passive":     N,
      "capability_keywords": ["...", ...],
      "status_counts":       {"pending": 0, "processing": 0, "done": N, "failed": 0, "all": N}
    }
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    PipelineStep,
    RegStatus,
    SimicsDeviceStorage,
    StepStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CHUNK_TOKENS: int = 15_000  # default token budget per LLM call (SKILL.md default)
_BATCH_SIZE: int = 5  # max concurrent register analyses per gather() call
_MAX_CALLED_BY: int = 10
_MAX_CALLS: int = 10
_MAX_LLM_RETRIES: int = 3  # max attempts per LLM call before raising
_MAX_OUTPUT_RETRIES: int = (
    5  # pydantic-ai output-validation retries per agent.run() call
)

# Templates that mark a register as "passive" (no functional side-effect).
# Mirrors the DEFAULT_REG_TEMPLATE set in extract_registers.py.
_DEFAULT_TEMPLATES: frozenset = frozenset(
    {
        "maybe_osdml",
        "osdml_reg_or_field",
        "osdml_secret",
        "osdml_desc_override",
        "osdml_desc_setup",
        "osdml_field",
        "osdml_field_templates",
        "osdml_read",
        "osdml_read_write",
        "osdml_reset",
        "osdml_write",
    }
)

_NO_WRITE = "N/A"
_NO_READ = "N/A"

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Analyze the simulated hardware behavior of every register in a Simics DML device \
and persist the results to device storage.

For each register the tool determines:
  - write_effect: what hardware capability or state change the model simulates on write
  - read_effect:  what data or status the model returns on read (plus any read side-effects)
  - keywords:     2-5 short hardware concept names that characterise the register

After all registers are analysed, the union of all keywords is stored as the device's
capability_keywords in device storage.

Registers that were already analysed (status=done) are skipped — the tool is safe
to re-run after a partial failure.

:param project_id: string — Potpie project UUID.
:param device_name: string — DML device name (case-insensitive partial match).
:param batch_size: int (default 30) — max parallel register analyses per batch.
:param chunk_tokens: int (default 15000) — token budget before splitting into chunks.

Returns a summary dict with status counts and the merged capability_keywords.
"""

# ---------------------------------------------------------------------------
# Token counting (tiktoken with char-based fallback — same heuristic as the skill)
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


def _item_tokens(item: Dict[str, Any]) -> int:
    base = _estimate_tokens(item.get("description") or "")
    if item["kind"] == "template":
        base += _estimate_tokens(item.get("source") or "")
        for c in item.get("called-by", []) + item.get("calls", []):
            base += _estimate_tokens(c.get("source") or "") + _estimate_tokens(
                c.get("description") or ""
            )
        return base
    if item["kind"] == "function":
        base += _estimate_tokens(item.get("function_source") or "")
        for c in item.get("called-by", []) + item.get("calls", []):
            base += _estimate_tokens(c.get("source") or "") + _estimate_tokens(
                c.get("description") or ""
            )
        return base
    return base + _estimate_tokens(item.get("source") or "")


def _chunk_items(
    items: List[Dict[str, Any]], limit: int, prompt_template: str = ""
) -> List[List[Dict[str, Any]]]:
    """Split items into groups where each group's token sum + prompt <= limit (item boundaries only)."""
    prompt_tokens = _estimate_tokens(prompt_template) if prompt_template else 0
    effective_limit = max(1, limit - prompt_tokens)
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_tokens = 0
    for item in items:
        tokens = _item_tokens(item)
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


# ---------------------------------------------------------------------------
# Prompt / context renderers
# ---------------------------------------------------------------------------


def _render_items(
    items: List[Dict[str, Any]], chunk_id: int = 0, total_chunks: int = 1
) -> str:
    """Render a list of DML context items as the text block used in LLM prompts.

    Follows the exact rendering template from SKILL.md sections 2b and 2c.
    """
    lines: List[str] = []
    for item in items:
        lines.append("")
        kind = item.get("kind", "")
        field = item.get("field", "")
        name = item.get("name", "")

        fpath = (item.get("file_path") or "").strip()
        fpath_tag = f"  [file: {fpath}]" if fpath else ""

        if kind == "template":
            if field:
                lines.append(
                    f"=== FIELD-LEVEL TEMPLATE [field: {field}] (via IMPLEMENTS): {name}{fpath_tag} ==="
                )
                lines.append(
                    f"NOTE: This template defines the default behavior for field `{field}` only."
                )
                if total_chunks > 1:
                    lines.append(
                        "Other field-level or register-level methods may override it."
                    )
            else:
                lines.append(
                    f"=== REGISTER-LEVEL TEMPLATE (via IMPLEMENTS): {name}{fpath_tag} ==="
                )
                if total_chunks == 1:
                    lines.append(
                        "NOTE: This template defines the default write/read behavior for the whole register."
                    )
                    lines.append(
                        "Register-level or field-level methods shown below may override it."
                    )
                else:
                    lines.append(
                        "NOTE: Defines default write/read behavior for the whole register."
                    )
                    lines.append(
                        "Register-level or field-level methods in this or other chunks may override it."
                    )
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("source") or "").strip()
            if src:
                lines.append(src)
            callers = item.get("called-by", [])
            if callers:
                lines.append(
                    f"\n--- Called-by (functions that invoke methods of {name}) ---"
                )
                for c in callers:
                    suffix = (
                        f" \u2014 {c['description']}" if c.get("description") else ""
                    )
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[called-by] {c['name']}{cfpath}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])
            calls = item.get("calls", [])
            if calls:
                lines.append(
                    f"\n--- Calls (functions invoked by methods of {name}) ---"
                )
                for c in calls:
                    suffix = (
                        f" \u2014 {c['description']}" if c.get("description") else ""
                    )
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[calls] {c['name']}{cfpath}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])

        elif kind == "function":
            if field:
                lines.append(
                    f"=== FIELD-LEVEL FUNCTION [field: {field}]: {name}{fpath_tag} ==="
                )
            else:
                lines.append(f"=== REGISTER-LEVEL FUNCTION: {name}{fpath_tag} ===")
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("function_source") or "").strip()
            if src:
                lines.append(src)
            callers = item.get("called-by", [])
            if callers:
                lines.append(f"\n--- Called-by (functions that invoke {name}) ---")
                for c in callers:
                    suffix = (
                        f" \u2014 {c['description']}" if c.get("description") else ""
                    )
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[called-by] {c['name']}{cfpath}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])
            calls = item.get("calls", [])
            if calls:
                lines.append(f"\n--- Calls (functions invoked by {name}) ---")
                for c in calls:
                    suffix = (
                        f" \u2014 {c['description']}" if c.get("description") else ""
                    )
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[calls] {c['name']}{cfpath}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])

        elif kind == "field_declaration":
            # A field that has no DML write/read callback but has documented
            # hardware semantics (name / description). Shown so the LLM can
            # cover every declared field even when no callback exists.
            lines.append(
                f"=== FIELD DECLARATION [field: {field or name}]{fpath_tag} ==="
            )
            lines.append(
                "NOTE: No write/read callback is implemented for this field. "
                "Derive its hardware purpose from the name and description below."
            )
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("source") or "").strip()
            if src:
                lines.append(src)

    return "\n".join(lines)


def _single_chunk_prompt(
    reg_name: str,
    bank_name: str,
    device_name: str,
    items_text: str,
) -> str:
    """Build the Step 2b single-chunk analysis prompt from SKILL.md."""
    return f"""\
You are a Simics DML device model analyst.

DML CALLBACK REFERENCE
-----------------------
Write callbacks: after_write / write / write_register / write_action (register-level); set (field-level)
Read callbacks:  after_read  / read / read_register  / read_action  (register-level); get (field-level)
Templates: `is <template>` inherits default behavior. Items labelled REGISTER-level or FIELD-level.

TASK
----
Analyze register `{reg_name}` in bank `{bank_name}` of the Simics DML device `{device_name}`.
Below are the DML callbacks and templates for this register and its fields.
{items_text}

QUESTION
--------
For each field, answer: (1) what hardware feature is simulated, (2) how the DML model
implements it (key callbacks, conditions, state transitions), (3) which file contains it.
LENGTH: write_effect and read_effect MUST be 3-5 sentences each. If no side effect: "N/A".

1. write_effect — In 3-5 sentences: identify the hardware feature simulated on write and
   describe how the DML model implements it — name the key callback(s), conditions checked,
   state variables or signals updated, and any downstream effects triggered (interrupts,
   state machine transitions, resets). For each field with its own write callback, name
   the field and its hardware role (both set and cleared states for boolean bits).
   If no write callback exists at any level: "N/A"

2. read_effect — In 3-5 sentences: identify what hardware status or data is returned and
   describe how the model assembles it — which callbacks sample which state variables or
   signals, and any read side effects (clear-on-read, latch, FIFO pop, counter snapshot).
   If no read callback exists at any level: "N/A"

3. keywords — 2-5 hardware concept or signal names (kebab-case) that best characterize
   this register's hardware function. Hardware architecture terms only — no code identifiers,
   no 'Simics'/'DML'/'OSDML', no register names, no generic terms ('register', 'field', 'bit'),
   no negative descriptors ('no-side-effect', 'passive'). Direct effects only, not downstream.
   Examples: ["Q-channel", "Q-active"], ["interrupt", "watchdog-reset"], ["power-gating", "PKGC"].

4. code_map — For each source file visible above, one line per file:
     Defines: <file_path> — <register/field/method/template declared there>
     Uses:    <file_path> — <template/method/register it calls or instantiates>
   If none: "N/A"

RULES
-----
- Translate internal DML function names and object references to their observable hardware meaning.
- Write-guard conditions (lock bits, write-enable keys) must NOT appear in read_effect.
- For read-only registers: write_effect MUST state writes are silently discarded.
- For write-only registers: read_effect MUST state reads return undefined data.
- Causality derives strictly from the DML code shown — no cross-register inference unless explicit.
- For boolean enable/mode bits with distinct set/clear behavior, state both directions.
- Immediate write effects (counter reload, signal assert at write time) must be captured explicitly.
"""


def _map_chunk_prompt(
    reg_name: str,
    bank_name: str,
    device_name: str,
    chunk_id: int,
    total_chunks: int,
    items_text: str,
) -> str:
    """Build the Step 2c MAP partial-analysis prompt (one chunk) from SKILL.md."""
    return f"""\
You are a Simics DML device model analyst.

DML CALLBACK REFERENCE
-----------------------
Write callbacks: after_write / write / write_register / write_action (register-level); set (field-level)
Read callbacks:  after_read  / read / read_register  / read_action  (register-level); get (field-level)
Templates: `is <template>` inherits default behavior. Items labelled REGISTER-level or FIELD-level.

TASK — PARTIAL ANALYSIS (chunk {chunk_id + 1} of {total_chunks})
------
You are seeing a PARTIAL view of register `{reg_name}` (bank `{bank_name}`,
device `{device_name}`). Only extract evidence visible in the code below —
do NOT speculate about code you have not seen.
{items_text}

QUESTION
--------
Based ONLY on the code shown, extract brief clues. One sentence per callback observed.

- write_effect: For each write callback visible (after_write, write, write_register,
  write_action, set on a field): one sentence stating scope (REGISTER or FIELD:<name>),
  what hardware feature it simulates, and how (key condition/state/signal).
  If no write callbacks visible: "none seen in this chunk"

- read_effect: For each read callback visible (after_read, read, read_register,
  read_action, get on a field): one sentence stating scope (REGISTER or FIELD:<name>),
  what hardware status it returns or side effect it performs.
  If no read callbacks visible: "none seen in this chunk"

- keywords: 2-5 hardware concept or signal names (kebab-case, hardware terms only —
  no 'Simics'/'DML', no code identifiers, no generic terms). Will be merged in REDUCE.

- code_map: For each source file visible in this chunk:
    Defines: <file_path> — <register/field/method/template declared there>
    Uses:    <file_path> — <template/method/register it calls or instantiates>
  If none: "none seen in this chunk"

RULES
-----
- Translate internal DML function names to their observable hardware meaning.
- Write-guard conditions must NOT appear in read_effect clues.
- No speculation about code not shown in this chunk.
- Use exact field names and signal names from the source.
"""


def _reduce_prompt(
    reg_name: str,
    bank_name: str,
    device_name: str,
    total_chunks: int,
    partials: List[Dict[str, Any]],
) -> str:
    """Build the Step 2d REDUCE synthesis prompt from SKILL.md."""
    partials_text = ""
    for p in sorted(partials, key=lambda x: x.get("chunk_id", 0)):
        partials_text += (
            f"Chunk {p.get('chunk_id', '?')}:\n"
            f"  write_effect: {p.get('write_effect', 'none seen in this chunk')}\n"
            f"  read_effect:  {p.get('read_effect', 'none seen in this chunk')}\n"
            f"  keywords:     {p.get('keywords', [])}\n"
            f"  code_map:     {p.get('code_map', 'none seen in this chunk')}\n"
        )

    return f"""\
You are a Simics DML device model analyst.

DML CALLBACK REFERENCE
-----------------------
Write callbacks: after_write / write / write_register / write_action (register-level); set (field-level)
Read callbacks:  after_read  / read / read_register  / read_action  (register-level); get (field-level)
Field-level callbacks implement per-field behavior; effects must be reflected in the register description.

You previously analyzed register `{reg_name}` (bank `{bank_name}`, device `{device_name}`)
in {total_chunks} separate code chunks and produced partial findings.

PARTIAL ANALYSES
----------------
{partials_text}

TASK
----
Synthesize these partial findings into a complete, authoritative description answering:
(1) what hardware feature is simulated, (2) how the DML model implements it, (3) which files.
LENGTH: write_effect and read_effect MUST be 3-5 sentences each.

- write_effect: In 3-5 sentences, synthesize all write clues: name the hardware feature(s)
  simulated on write, describe how the model implements them (key callbacks, conditions,
  state/signal updates, downstream effects). For each field with write behavior, name it
  and its role (both directions for boolean bits). If no write clues: "{_NO_WRITE}"

- read_effect: In 3-5 sentences, synthesize all read clues: name what hardware status or
  data is returned and how the model assembles it, plus any read side effects (clear-on-read,
  latch, counter snapshot). If no read clues: "{_NO_READ}"

- keywords: Merge all keywords from chunks and distil to 2-5 hardware concept or signal
  names (kebab-case, hardware architecture terms only — no 'Simics'/'DML', no code
  identifiers, no generic terms, no negative descriptors). Direct effects only.
  Examples: ["Q-channel", "Q-active"], ["interrupt", "watchdog-reset"].

- code_map: Merge and deduplicate all code_map entries from the partial analyses.
  Format each line as:
    Defines: <file_path> — <register/field/method/template declared there>
    Uses:    <file_path> — <template/method/register it calls or instantiates>
  If none: "N/A"

RULES
-----
- Translate internal DML function names to their observable hardware meaning.
- Write-guard conditions must NOT appear in read_effect.
- For read-only registers: write_effect MUST state writes are silently discarded.
- For write-only registers: read_effect MUST state reads return undefined data.
- Causality derives strictly from the clues — no cross-register inference unless explicit.
- For boolean enable/mode bits with distinct set/clear behavior, state both directions.
- Immediate write effects (counter reload, signal assert at write time) must be explicit."""


# ---------------------------------------------------------------------------
# Output models for structured LLM responses
# ---------------------------------------------------------------------------


class RegisterAnalysisOutput(BaseModel):
    """Structured output for all register analysis calls (MAP chunk, single-chunk, REDUCE)."""

    write_effect: str
    read_effect: str
    keywords: List[str]
    code_map: str = Field(
        default="",
        description=(
            "Source-file index for this register.  Each line is either:\n"
            "  Defines: <file_path> — <register/field/method/template it declares>\n"
            "  Uses:    <file_path> — <template/method/register it calls or instantiates>\n"
            "Include every file referenced in a code snippet above.  Empty string if none."
        ),
    )


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeRegisterSideEffectInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name or partial name (case-insensitive match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, reset every register (including already-done ones) back to "
            "'pending' before running analysis, forcing a full re-analysis of all registers."
        ),
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=f"Maximum number of registers analysed in parallel per batch (default {_BATCH_SIZE})",
    )
    chunk_tokens: int = Field(
        default=_CHUNK_TOKENS,
        description=f"Token budget per LLM call before splitting into chunks (default {_CHUNK_TOKENS})",
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeRegisterSideEffectTool:
    """Parallel LLM analysis of Simics DML register side effects.

    Follows the SKILL.md register-side-effect workflow:
      Step 1  — ensure structure in storage (calls ExploreSimicsDeviceTool if needed)
      Step 2b — single-chunk LLM analysis for small registers
      Step 2c/2d — parallel MAP + REDUCE for large registers
      Step 3  — merge keywords → capability_keywords in storage
    """

    name = "analyze_register_side_effect"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db = sql_db
        self.user_id = user_id

        # Neo4j driver (for DML context extraction)
        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

        # pydantic_ai agents — lazy so the provider is resolved at call time
        self._agent = self._build_agent(sql_db, user_id)

        # ExploreSimicsDeviceTool instance — for structure population fallback
        from app.modules.intelligence.tools.simics_device_tools.explore_simics_device_tool import (
            ExploreSimicsDeviceTool,
        )

        self._device_explore_tool = ExploreSimicsDeviceTool(sql_db, user_id)

    @staticmethod
    def _build_agent(sql_db: Session, user_id: str):
        """Create a typed pydantic_ai Agent backed by the user's configured provider.

        Returns a single ``analysis_agent`` used for MAP chunks, single-chunk, and REDUCE.
        Using a Pydantic output model avoids manual JSON parsing and eliminates
        control-character issues — pydantic-ai handles serialization internally.
        """
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()
        _instructions = (
            "You are a Simics DML hardware model analyst. "
            "Simics is a full-system functional simulator: DML device models faithfully "
            "reproduce the programmer's view of hardware registers. "
            "A register may contain named bit-fields with independent hardware semantics; "
            "field-level callbacks (set/get/after_write/after_read) implement per-field behavior. "
            "Templates implement default behavior via `is <template>` inheritance. "
            "Follow the register side-effect analysis instructions exactly. "
            "Be concise: 3-5 sentences per side effect. "
            'If there is no side effect, output exactly "N/A".'
        )
        analysis_agent = Agent(
            model=model,
            output_type=RegisterAnalysisOutput,
            instructions=_instructions,
            retries=_MAX_LLM_RETRIES,
            output_retries=_MAX_OUTPUT_RETRIES,
        )
        return analysis_agent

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
        """Run the full register side-effect analysis pipeline (async)."""
        logger.info(
            f"AnalyzeRegisterSideEffectTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh}"
        )

        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.REGISTER_ANALYSIS)
        try:
            # Guard: refuse to start a second concurrent run.
            if not refresh and step_status == StepStatus.PROCESSING:
                logger.info(
                    f"AnalyzeRegisterSideEffectTool: register analysis already in progress "
                    f"for device='{device_name}'"
                )
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "cached": False,
                    "status": StepStatus.PROCESSING,
                    "message": "Register analysis is already in progress. Please check result later.",
                }

            # Fast path: return cached results when refresh is not requested and
            # the step is already marked READY.
            if not refresh and step_status == StepStatus.READY:
                done_recs = storage.get_registers_by_status(RegStatus.DONE)
                failed_recs = storage.get_registers_by_status(RegStatus.FAILED)
                if done_recs or storage.get_structure().get("no_registers"):
                    logger.info(
                        f"AnalyzeRegisterSideEffectTool: returning cached results "
                        f"({len(done_recs)} done) for device='{device_name}'"
                    )
                    return {
                        "device_name": device_name,
                        "project_id": project_id,
                        "total_registers": len(done_recs) + len(failed_recs),
                        "done": len(done_recs),
                        "failed": len(failed_recs),
                        "cached": True,
                        "status": StepStatus.READY,
                        "message": f"Returned cached results for device '{device_name}'.",
                    }

            # Step 1 — ensure exploration is complete.
            # Re-explore only when structure is absent; refresh=True means
            # "re-analyse registers from scratch" but does NOT force a structural
            # re-query — the caller (e.g. AnalyzeCapabilityTool with refresh_all=True)
            # is responsible for invoking ExploreSimicsDeviceTool when fresh graph
            # data is needed.
            ready, missing = storage.structure_is_populated()
            if not ready and "registers" in missing:
                result = await self._device_explore_tool.arun(
                    project_id=project_id,
                    device_name=device_name,
                )
                if isinstance(result, dict) and "error" in result:
                    raise RuntimeError(
                        f"ExploreSimicsDeviceTool failed for device='{device_name}': {result['error']}"
                    )
                storage.reload()

            # Check for confirmed-empty register section.
            structure = storage.get_structure()
            if structure.get("no_registers"):
                storage.set_step_status(
                    PipelineStep.REGISTER_ANALYSIS, StepStatus.READY
                )
                storage.save()
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_registers": 0,
                    "done": 0,
                    "failed": 0,
                    "skipped_passive": 0,
                    "capability_keywords": {},
                    "status_counts": {},
                    "cached": False,
                    "status": StepStatus.READY,
                    "message": f"No registers found in device '{device_name}'.",
                }

            # Crash recovery: reset any stuck “processing” records.
            storage.set_step_status(
                PipelineStep.REGISTER_ANALYSIS, StepStatus.PROCESSING
            )
            storage.reset_register_processing(all=refresh)
            storage.save()

            # Build the list of registers that need analysis.
            all_reg_records = storage.all_registers()
            to_analyse: List[Tuple[str, Dict[str, Any]]] = [
                (nid, rec)
                for nid, rec in all_reg_records.items()
                if rec.get("status") != RegStatus.DONE
            ]

            total_registers = len(all_reg_records)
            already_done = total_registers - len(to_analyse)
            skipped_passive = 0

            logger.info(
                f"AnalyzeRegisterSideEffectTool: {total_registers} total registers, "
                f"{already_done} already done, {len(to_analyse)} to analyse"
            )

            # Step 2 — parallel batches.
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                # Mark all batch registers as processing and persist
                for nid, _rec in batch:
                    storage.mark_register_processing(nid)
                storage.save()

                # Dispatch all registers in the batch concurrently
                passive_counts = await asyncio.gather(
                    *[
                        self._analyse_register(
                            storage=storage,
                            node_id=nid,
                            reg_record=rec,
                            chunk_tokens=chunk_tokens,
                            chunk_batch_size=batch_size,
                        )
                        for nid, rec in batch
                    ],
                    return_exceptions=False,
                )
                skipped_passive += sum(1 for p in passive_counts if p)

                storage.save()
                logger.info(
                    f"AnalyzeRegisterSideEffectTool: batch {batch_start}–{batch_start + len(batch) - 1} complete"
                )

            # Step 3 — merge capability_keywords from all done records.
            done_recs = storage.get_registers_by_status(RegStatus.DONE)
            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for rec in done_recs.values():
                reg_ref = {
                    "node_id": rec.get("node_id", ""),
                    "name": rec.get("reg_name", ""),
                    "type": "register",
                }
                for kw in rec.get("keywords") or []:
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(reg_ref)
            storage.remove_capability_keyword_nodes("register")
            storage.upsert_capability_keywords(keyword_map)
            storage.set_step_status(PipelineStep.REGISTER_ANALYSIS, StepStatus.READY)
            storage.save()

            counts = storage.get_register_status_counts()
            logger.info(
                f"AnalyzeRegisterSideEffectTool: finished. counts={counts} keywords={len(keyword_map)}"
            )

            # Return a compact summary only.  The full capability_keywords map
            # is already persisted to storage and must NOT be included here: it
            # can push the tool-result back into the LLM prompt well above the
            # model's context limit.
            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_registers": total_registers,
                "done": counts.get(RegStatus.DONE, 0),
                "failed": counts.get(RegStatus.FAILED, 0),
                "skipped_passive": skipped_passive,
                "total_keywords": len(keyword_map),
                "status": "complete",
            }

        except Exception as exc:
            for nid in list(storage.get_registers_by_status(RegStatus.PROCESSING)):
                storage.mark_register_failed(nid, f"aborted: {exc}")
            storage.set_step_status(PipelineStep.REGISTER_ANALYSIS, StepStatus.FAILED)
            storage.save()
            logger.exception(
                f"AnalyzeRegisterSideEffectTool: unexpected error for device='{device_name}' "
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
                # Already inside an event loop (e.g. Jupyter or another coroutine).
                # Run in a separate thread with its own event loop.
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(asyncio.run, coro)
                    return future.result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _ensure_structure(
        self,
        storage: SimicsDeviceStorage,
        project_id: str,
        device_name: str,
        refresh: bool = False,
    ) -> None:
        """Populate bank/register/field structure and handle refresh logic.

        - refresh=False: no-op if structure already present; otherwise queries graph.
        - refresh=True:  always re-queries graph and resets all register records to
          pending so every register is re-analysed from scratch.

        Writes the result directly into the caller's ``storage`` object (rather
        than relying on reload) so the correct data is present even when the
        explore tool resolves a canonical device name that differs from the
        user-supplied ``device_name``.
        """
        if not refresh and storage.structure_is_populated()[0]:
            return

        logger.info(
            f"AnalyzeRegisterSideEffectTool: "
            f"{'refreshing' if refresh else 'populating'} structure for "
            f"device='{device_name}' — calling ExploreSimicsDeviceTool."
        )
        result = await self._device_explore_tool.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(
                f"ExploreSimicsDeviceTool failed for device='{device_name}': {result['error']}"
            )
        storage.reload()

        # refresh=True: reset every existing register record to pending so the
        # full LLM analysis pipeline runs again for all registers.
        if refresh:
            all_regs = storage.all_registers()
            if all_regs:
                storage.upsert_registers(
                    {nid: {"status": RegStatus.PENDING} for nid in all_regs}
                )
                logger.info(
                    f"AnalyzeRegisterSideEffectTool: refresh=True — reset "
                    f"{len(all_regs)} register records to 'pending'."
                )

        storage.save()

    def _run_cypher(self, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Execute a read-only Cypher query synchronously."""
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(cypher, params)
            return [dict(r) for r in result]

    async def _query_register_context(
        self,
        project_id: str,
        reg_node_id: str,
        max_called_by: int = _MAX_CALLED_BY,
        max_calls: int = _MAX_CALLS,
    ) -> Dict[str, Any]:
        """Query Neo4j for all DML templates and functions for one REGISTER node.

        Returns ``{"templates": [...], "functions": [...]}``.

        Ported directly from extract_registers.py so the app tool uses the same
        graph traversal as the CLI skill script.
        """
        pid = {"project_id": project_id, "reg_id": reg_node_id}

        # ---- Templates --------------------------------------------------
        # 4a. Register-level: REGISTER -[IMPLEMENTS]-> TEMPLATE
        reg_tmpl_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:IMPLEMENTS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
            RETURN t.node_id AS id, t.name AS name, t.text AS text,
                   t.docstring AS docstring, t.file_path AS file_path,
                   '' AS field_name
            ORDER BY t.name
            """,
            pid,
        )
        # 4b. Field-level: REGISTER -[CONTAINS]-> FIELD -[IMPLEMENTS]-> TEMPLATE
        field_tmpl_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                  -[:IMPLEMENTS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
            RETURN t.node_id AS id, t.name AS name, t.text AS text,
                   t.docstring AS docstring, t.file_path AS file_path,
                   f.name AS field_name
            ORDER BY t.name
            """,
            pid,
        )

        seen_tmpl_ids: Set[str] = set()
        templates: List[Dict[str, Any]] = []
        for row in reg_tmpl_rows + field_tmpl_rows:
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
                    "field": row.get("field_name") or "",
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

        # ---- Functions --------------------------------------------------
        # 5a. Functions directly on the register
        direct_fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN m.node_id AS id, m.name AS name, m.text AS text,
                   m.docstring AS docstring, m.file_path AS file_path,
                   '' AS field_name
            ORDER BY m.name
            """,
            pid,
        )
        # 5b. Functions on FIELD children
        field_fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                  -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN m.node_id AS id, m.name AS name, m.text AS text,
                   m.docstring AS docstring, m.file_path AS file_path,
                   f.name AS field_name
            ORDER BY f.name, m.name
            """,
            pid,
        )

        functions: List[Dict[str, Any]] = []
        for fn in direct_fn_rows + field_fn_rows:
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
                    "field": fn.get("field_name") or "",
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

        # ---- Bare FIELD declarations (fields with no template or function) ----
        # FIELD nodes that have neither an IMPLEMENTS edge to a TEMPLATE nor a
        # CONTAINS edge to a FUNCTION carry documented hardware semantics (name /
        # docstring) but would otherwise be completely invisible to the LLM.
        # Fetching them here ensures the prompt can describe their hardware purpose.
        covered_field_names: Set[str] = set()
        for row in field_tmpl_rows:
            fn_name = (row.get("field_name") or "").strip()
            if fn_name:
                covered_field_names.add(fn_name)
        for fn in direct_fn_rows + field_fn_rows:
            fn_name = (fn.get("field_name") or "").strip()
            if fn_name:
                covered_field_names.add(fn_name)

        all_field_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
            RETURN f.name AS name, f.docstring AS docstring, f.text AS text,
                   f.file_path AS file_path
            ORDER BY f.name
            """,
            pid,
        )
        field_declarations: List[Dict[str, Any]] = []
        for row in all_field_rows:
            fname = (row.get("name") or "").strip()
            if fname and fname not in covered_field_names:
                desc = (row.get("docstring") or "").strip()
                src = (row.get("text") or "").strip()
                if desc or src:
                    field_declarations.append(
                        {
                            "name": fname,
                            "file_path": (row.get("file_path") or "").strip(),
                            "description": desc,
                            "source": src,
                        }
                    )

        return {
            "templates": templates,
            "functions": functions,
            "field_declarations": field_declarations,
        }

    def _build_items_list(
        self,
        templates: List[Dict[str, Any]],
        functions: List[Dict[str, Any]],
        field_declarations: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Assemble items in priority order (templates first, then functions, then bare field declarations)."""
        items: List[Dict[str, Any]] = []
        for tmpl in templates:
            items.append(
                {
                    "kind": "template",
                    "name": tmpl.get("name") or "",
                    "field": tmpl.get("field") or "",
                    "file_path": tmpl.get("file_path") or "",
                    "description": tmpl.get("description") or "",
                    "source": tmpl.get("source") or "",
                    "called-by": tmpl.get("called-by") or [],
                    "calls": tmpl.get("calls") or [],
                }
            )
        for fn in functions:
            items.append(
                {
                    "kind": "function",
                    "name": fn.get("name") or "",
                    "field": fn.get("field") or "",
                    "file_path": fn.get("file_path") or "",
                    "description": fn.get("description") or "",
                    "function_source": fn.get("function_source") or "",
                    "called-by": fn.get("called-by") or [],
                    "calls": fn.get("calls") or [],
                }
            )
        # Bare field declarations: fields with no template or function callback.
        # These appear last so template/function evidence takes precedence when
        # the LLM synthesises behavior, but the field's name and description are
        # still visible so the model can cover every documented field.
        for fd in field_declarations or []:
            items.append(
                {
                    "kind": "field_declaration",
                    "name": fd.get("name") or "",
                    "field": fd.get("name") or "",
                    "file_path": fd.get("file_path") or "",
                    "description": fd.get("description") or "",
                    "source": fd.get("source") or "",
                }
            )
        return items

    async def _call_llm(self, prompt: str) -> RegisterAnalysisOutput:
        """Call the analysis agent and return a typed RegisterAnalysisOutput."""
        last_exc: Exception = RuntimeError("No attempts made")
        for attempt in range(1, _MAX_LLM_RETRIES + 1):
            try:
                result = await self._agent.run(prompt)
                return result.output
            except Exception as exc:
                last_exc = exc
                # Include any LLM response body in the log to aid debugging.
                body = getattr(exc, "body", None)
                body_snippet = f" | body: {str(body)[:300]}" if body else ""
                if attempt < _MAX_LLM_RETRIES:
                    logger.debug(
                        f"AnalyzeRegisterSideEffectTool._call_llm: attempt {attempt}/{_MAX_LLM_RETRIES} "
                        f"failed (will retry): {exc}{body_snippet}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeRegisterSideEffectTool._call_llm: all {_MAX_LLM_RETRIES} attempts failed: "
                        f"{exc}{body_snippet}"
                    )
        raise last_exc

    async def _analyse_register(
        self,
        storage: SimicsDeviceStorage,
        node_id: str,
        reg_record: Dict[str, Any],
        chunk_tokens: int = _CHUNK_TOKENS,
        chunk_batch_size: int = _BATCH_SIZE,
    ) -> bool:
        """Analyse one register and update storage with the result.

        Returns True if the register was skipped as passive (no DML side-effects).
        """
        reg_name = reg_record.get("reg_name", node_id)
        bank_name = reg_record.get("bank_name", "")
        device_name = reg_record.get("device_name", "")
        project_id = reg_record.get("project_id", "")

        try:
            # ---- Query DML context from Neo4j ----
            context = await self._query_register_context(
                project_id=project_id,
                reg_node_id=node_id,
            )
            templates = context["templates"]
            functions = context["functions"]

            # Detect passive registers: no functions AND only default/metadata templates.
            # Template names in Neo4j include file paths (e.g. "path/file.dml:template_name");
            # extract just the short name after the last ":" for comparison.
            tmpl_short_names = {
                name.split(":")[-1] for name in (t.get("name", "") for t in templates)
            }
            only_default = tmpl_short_names.issubset(_DEFAULT_TEMPLATES)
            if not functions and only_default:
                logger.debug(
                    f"AnalyzeRegisterSideEffectTool: passive register {bank_name}/{reg_name} — skipping LLM"
                )
                storage.upsert_register_result(
                    node_id,
                    write_effect=_NO_WRITE,
                    read_effect=_NO_READ,
                    keywords=[],
                    code_map="",
                )
                return True  # passive

            # ---- Build items and decide single vs multi-chunk ----
            items = self._build_items_list(
                templates, functions, context.get("field_declarations", [])
            )
            total_tokens = sum(_item_tokens(it) for it in items)
            needs_chunking = total_tokens > chunk_tokens and len(items) > 1

            if not needs_chunking:
                # Step 2b — single-chunk analysis
                items_text = _render_items(items)
                prompt = _single_chunk_prompt(
                    reg_name, bank_name, device_name, items_text
                )
                analysis_output = await self._call_llm(prompt)
            else:
                # Step 2c+2d — MAP + REDUCE
                chunks = _chunk_items(items, chunk_tokens)
                total_chunks = len(chunks)
                logger.debug(
                    f"AnalyzeRegisterSideEffectTool: register {bank_name}/{reg_name} needs {total_chunks} chunks"
                )

                # MAP: process chunks in batches to avoid hitting LLM rate limits
                map_outputs: List[RegisterAnalysisOutput] = []
                for _batch_start in range(0, total_chunks, chunk_batch_size):
                    _batch = [
                        (i, chunks[i])
                        for i in range(
                            _batch_start,
                            min(_batch_start + chunk_batch_size, total_chunks),
                        )
                    ]
                    _batch_results = await asyncio.gather(
                        *[
                            self._call_llm(
                                _map_chunk_prompt(
                                    reg_name,
                                    bank_name,
                                    device_name,
                                    chunk_id=i,
                                    total_chunks=total_chunks,
                                    items_text=_render_items(
                                        chunk, chunk_id=i, total_chunks=total_chunks
                                    ),
                                )
                            )
                            for i, chunk in _batch
                        ]
                    )
                    map_outputs.extend(_batch_results)

                partials: List[Dict[str, Any]] = [
                    {**o.model_dump(), "chunk_id": i} for i, o in enumerate(map_outputs)
                ]

                # REDUCE: synthesize partials
                reduce_prompt = _reduce_prompt(
                    reg_name,
                    bank_name,
                    device_name,
                    total_chunks=total_chunks,
                    partials=partials,
                )
                analysis_output = await self._call_llm(reduce_prompt)

            # ---- Persist result ----
            storage.upsert_register_result(
                node_id,
                write_effect=analysis_output.write_effect or _NO_WRITE,
                read_effect=analysis_output.read_effect or _NO_READ,
                keywords=analysis_output.keywords or [],
                code_map=analysis_output.code_map or "",
            )
            logger.debug(f"AnalyzeRegisterSideEffectTool: done {bank_name}/{reg_name}")
            return False  # not passive

        except Exception as exc:
            logger.warning(
                f"AnalyzeRegisterSideEffectTool: failed to analyse register {bank_name}/{reg_name}: {exc}",
                exc_info=True,
            )
            storage.mark_register_failed(node_id, str(exc))
            return False

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_analyze_register_side_effect_tool(
    sql_db: Session, user_id: str
) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeRegisterSideEffectTool."""
    tool = AnalyzeRegisterSideEffectTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeRegisterSideEffectTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeRegisterSideEffectInput,
    )
