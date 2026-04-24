"""analyze_register_side_effect_tool.py — Parallel LLM analysis of DML register side effects.

For a given Simics DML device this tool:

  1. **Ensures structure** — if the device's bank/register/field hierarchy is not
     yet in storage, calls :class:`SimicsDeviceListBanksTool` to populate it.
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
    RegStatus,
    SimicsDeviceStorage,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CHUNK_TOKENS: int = 15_000   # default token budget per LLM call (SKILL.md default)
_BATCH_SIZE:   int = 30       # max concurrent register analyses per gather() call
_MAX_CALLED_BY: int = 10
_MAX_CALLS:     int = 10

# Templates that mark a register as "passive" (no functional side-effect).
# Mirrors the DEFAULT_REG_TEMPLATE set in extract_registers.py.
_DEFAULT_TEMPLATES: frozenset = frozenset({
    "maybe_osdml", "osdml_reg_or_field", "osdml_secret", "osdml_desc_override",
    "osdml_desc_setup", "osdml_field", "osdml_field_templates", "osdml_read",
    "osdml_read_write", "osdml_reset", "osdml_write",
})

_NO_WRITE = "No write side-effect simulated."
_NO_READ  = "No read side-effect simulated."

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
            base += _estimate_tokens(c.get("source") or "") + _estimate_tokens(c.get("description") or "")
        return base
    if item["kind"] == "function":
        base += _estimate_tokens(item.get("function_source") or "")
        for c in item.get("called-by", []) + item.get("calls", []):
            base += _estimate_tokens(c.get("source") or "") + _estimate_tokens(c.get("description") or "")
        return base
    return base + _estimate_tokens(item.get("source") or "")


def _chunk_items(items: List[Dict[str, Any]], limit: int) -> List[List[Dict[str, Any]]]:
    """Split items into groups where each group's token sum <= limit (item boundaries only)."""
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_tokens = 0
    for item in items:
        tokens = _item_tokens(item)
        if current and current_tokens + tokens > limit:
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

def _render_items(items: List[Dict[str, Any]], chunk_id: int = 0, total_chunks: int = 1) -> str:
    """Render a list of DML context items as the text block used in LLM prompts.

    Follows the exact rendering template from SKILL.md sections 2b and 2c.
    """
    lines: List[str] = []
    for item in items:
        lines.append("")
        kind = item.get("kind", "")
        field = item.get("field", "")
        name = item.get("name", "")

        if kind == "template":
            if field:
                lines.append(f"=== FIELD-LEVEL TEMPLATE [field: {field}] (via IMPLEMENTS): {name} ===")
                lines.append(f"NOTE: This template defines the default behavior for field `{field}` only.")
                if total_chunks > 1:
                    lines.append("Other field-level or register-level methods may override it.")
            else:
                lines.append(f"=== REGISTER-LEVEL TEMPLATE (via IMPLEMENTS): {name} ===")
                if total_chunks == 1:
                    lines.append("NOTE: This template defines the default write/read behavior for the whole register.")
                    lines.append("Register-level or field-level methods shown below may override it.")
                else:
                    lines.append("NOTE: Defines default write/read behavior for the whole register.")
                    lines.append("Register-level or field-level methods in this or other chunks may override it.")
            desc = (item.get("description") or "").strip()
            if desc:
                lines.append(f"Description: {desc}")
            src = (item.get("source") or "").strip()
            if src:
                lines.append(src)
            callers = item.get("called-by", [])
            if callers:
                lines.append(f"\n--- Called-by (functions that invoke methods of {name}) ---")
                for c in callers:
                    suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                    lines.append(f"[called-by] {c['name']}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])
            calls = item.get("calls", [])
            if calls:
                lines.append(f"\n--- Calls (functions invoked by methods of {name}) ---")
                for c in calls:
                    suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                    lines.append(f"[calls] {c['name']}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])

        elif kind == "function":
            if field:
                lines.append(f"=== FIELD-LEVEL FUNCTION [field: {field}]: {name} ===")
            else:
                lines.append(f"=== REGISTER-LEVEL FUNCTION: {name} ===")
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
                    suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                    lines.append(f"[called-by] {c['name']}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])
            calls = item.get("calls", [])
            if calls:
                lines.append(f"\n--- Calls (functions invoked by {name}) ---")
                for c in calls:
                    suffix = f" \u2014 {c['description']}" if c.get("description") else ""
                    lines.append(f"[calls] {c['name']}{suffix}:")
                    if c.get("source"):
                        lines.append(c["source"])

        elif kind == "field_declaration":
            # A field that has no DML write/read callback but has documented
            # hardware semantics (name / description). Shown so the LLM can
            # cover every declared field even when no callback exists.
            lines.append(f"=== FIELD DECLARATION [field: {field or name}] ===")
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

CONTEXT
-------
Simics is a full-system functional simulator. Hardware is modeled at the transaction
level: what matters is faithfully reproducing the programmer's view — what software
observes when it reads or writes a hardware register — not the internal silicon
implementation.

REGISTER AND FIELD STRUCTURE
-----------------------------
In DML, a register is a named memory-mapped location that software accesses as a unit.
A register may be divided into named bit-fields (FIELD nodes), each representing a
logical sub-group of bits within the register (e.g., enable bits, mode selectors,
status flags).

Software always reads/writes the register as a whole word. However, the DML model
may route the operation to field-level callbacks when specific bit-fields carry
independent hardware meaning. Therefore:
- Register-level callbacks (after_write, after_read, write_register, read_register,
  write_action, read_action) handle the full register access.
- Field-level callbacks (set, get, after_write, after_read) handle access to a
  specific bit-field within the register and implement that field's independent
  hardware behavior.
- Templates applied at the register level define default behavior for the whole
  register; templates applied to a field define default behavior for that field only.

DML callback methods:
  after_write / write / write_register / write_action  → triggered on register write
  after_read  / read / read_register  / read_action   → triggered on register read
  set  → triggered when a field's value is assigned (field-level write)
  get  → triggered when a field's value is sampled (field-level read)

Templates are a DML code-reuse and inheritance mechanism: a register or field that
`is <template_name>` inherits all the template's methods as its default behavior.

TASK
----
Analyze register `{reg_name}` in bank `{bank_name}` of the Simics DML device `{device_name}`.
Below are the DML callback methods and templates for this register and its fields.
Items are labelled REGISTER-level or FIELD-level so you can reason about scope.
{items_text}

QUESTION
--------
From a software programmer's perspective, provide DETAILED, multi-paragraph descriptions.
Each description MUST be thorough prose — not a one- or two-sentence summary.
A write_effect or read_effect that fits in two sentences or fewer is unacceptably brief
and will be treated as an incomplete answer. Use \n\n to separate paragraphs inside
the JSON string values. Write as if drafting a hardware reference manual section.

1. write_effect — When software writes a value to `{reg_name}`, give a thorough
   multi-paragraph account of every hardware capability or state change this Simics model simulates:
   - Register-level write behavior: describe all conditions checked, every state
     variable updated, every downstream action triggered (signals asserted, methods
     called on other objects, interrupts fired, timers started, state machines
     transitioned), and the order in which these effects occur.
   - For EACH named field visible in the DML code: if it has an explicit write
     callback, dedicate a paragraph describing in full detail what happens when
     those bits are written — conditions evaluated, signals or callbacks triggered,
     other registers or objects affected. If a field lacks an explicit write
     callback but its hardware purpose is evident from its name, docstring, or
     template description, you MUST still describe what writing that field controls —
     do not fabricate behavior, but NEVER omit a named field with documented
     hardware semantics. Every named field that appears in the DML code MUST
     be accounted for in write_effect, even when there is no explicit callback.
     When deriving hardware purpose from a field's name and docstring alone,
     describe both the enabled and disabled states (e.g. a field that enables a
     hardware output must state what that output does when the field is set AND
     when it is cleared).
   - Cross-field interactions: explicitly document any case where writing one field
     affects another field's behavior or where combined multi-field effects arise.
   - Conclude with a comprehensive programmer-facing summary integrating all
     register-level and field-level write effects into one complete picture.
   If no write callback is implemented at any level: "{_NO_WRITE}"

2. read_effect — When software reads `{reg_name}`, give a thorough multi-paragraph
   account of what data or status the model returns and every side effect triggered:
   - Register-level read behavior: describe what value is assembled and returned,
     which state variables or hardware signals are sampled, and every side-effect
     at the register scope (sticky bits cleared, counters latched, flags updated,
     other objects queried or notified).
   - For EACH field with independent read behavior, dedicate a separate paragraph:
     name the field, describe what hardware state or status it reflects, detail
     every read side-effect on that field (clear-on-read, latch, FIFO pop,
     counter snapshot), and explain the return value logic.
   - Conclude with a comprehensive programmer-facing summary of the full read
     behavior, integrating all field-level effects.
   If no read callback is implemented at any level: "{_NO_READ}"

3. keywords — List 2-5 short hardware concept or signal names that best characterize
   the hardware logic or capability this register is involved in.
   Only include hardware concepts, signals, protocols, or state machine names that
   are directly relevant to this register's function.
   Do NOT include any of the following:
     - The register's own name or other register names.
     - Field names belonging to other registers.
     - Generic structural terms: 'register', 'field', 'bit'.
     - Negative meta-descriptors: 'no side effect', 'no write effect', 'no read effect',
       'side effect', 'lock check', 'passive'.
     - Platform or tool names: 'Simics', 'DML', 'OSDML' — these are STRICTLY
       FORBIDDEN and MUST NEVER appear in the keywords list under any circumstances.
     - DML internal function names or internal variable names from the code.
     - Software implementation artifacts: 'state-variable', 'software-state',
       'internal-flag', 'internal-variable'.
     - Simulator or platform API function names visible in the code (e.g. functions
       prefixed with SIM_); translate those calls to their observable hardware effect
       instead of naming the API call.
     - Hardware capabilities owned by a different register: if this register only
       reads a value configured by another register, do not claim that capability here.
   Use consistent hyphenated kebab-case for every keyword (e.g., 'clock-divider'
   not 'clock divider'). Do not list two keywords that represent the same concept
   under different formats (e.g., do not include both 'read-only' and
   'read-only-register', or both 'status-flag' and 'status flag').
   The list MUST contain between 2 and 5 entries — no more, no fewer.
   Think hardware architecture: protocols, signals, power domains, state machines,
   bus interfaces, etc. Ensure keywords span ALL primary capabilities of this
   register: include a keyword for every distinct output signal, side-effect, or
   hardware state this register directly controls. If the register description
   mentions a side-effect (e.g. 'clears interrupt', 'reloads counter', 'enables
   reset output'), include a keyword for that effect. If this register participates
   in a cascaded or two-stage hardware safety sequence (e.g., a first uncleared
   event fires an interrupt while a second uncleared event escalates to a system
   reset or other severe action), include a keyword that captures that sequential
   multi-stage mechanism.
   Examples: ["Q-channel", "Q-active"], ["power-gating", "PKGC"], ["interrupt", "watchdog-reset"].
   Keywords name DIRECT effects only — not downstream consequences. If this register
   clears an interrupt flag but does not directly assert a reset or other output signal,
   use an interrupt-related keyword, not a reset or power keyword.

ADDITIONAL RULES
----------------
- Do NOT cite DML/Simics internal function names (e.g. `update_interrupt_signal()`,
  `update_reset_signal()`) or internal object references (e.g. `this.val`) inside
  write_effect or read_effect. Translate every internal call or reference to its
  observable hardware meaning (e.g. "the wdogint interrupt output is asserted").
- When the DML code references a field, signal, or register name that belongs to
  a different register, do NOT assert it is 'undocumented' — it may be fully
  documented in its own register's context. Describe its apparent hardware role
  from the available context clues only.
- Use precise, unambiguous language. Avoid hedging terms ('typically', 'usually',
  'may', 'in most cases', 'or is not implemented') when the DML code shows
  deterministic, unconditional behavior.
- Write-access guard conditions (e.g. a lock bit, write-protection register, or
  write-enable key check) MUST NEVER appear in read_effect under any circumstances.
  Register read operations are never subject to write-protection locks. This applies
  especially to read-only registers: NEVER mention locks, write-enable keys, or
  write-protection state in the read_effect of a register that software cannot write.
  Only include a write-guard condition in write_effect when an explicit guard check
  is visible inside a write callback for this register — and even then, NEVER carry
  that condition over into read_effect.
- For registers that always return a fixed, constant value (e.g., peripheral ID,
  PrimeCell ID, version code, or component identification registers), read_effect
  MUST state this unconditionally — no conditional clause of any kind (lock state,
  access mode, write-protection, or any other condition) may qualify the statement.
- Causality must be derived strictly from the DML code shown. Do NOT infer that
  writing this register causes state changes in a different register unless the
  code explicitly performs such a cross-register write or method call.
- For EACH field with a named write or read callback, BOTH transition directions
  (value set to 1 AND cleared to 0, or ALL valid encodings) MUST be described
  when the DML code shows distinct behavior for each direction. For every boolean
  enable or mode bit, explicitly describe the effect when the bit is SET (written 1)
  AND when it is CLEARED (written 0) — omitting either direction is an error.
- Register access type: If the DML source, template name, or description indicates
  `access = "read_only"` or this register is explicitly documented as read-only,
  write_effect MUST state that writes are silently discarded with no effect on
  register state — do NOT use the no-callback fallback text or imply the written
  value is stored. If `access = "write_only"` is indicated, read_effect MUST state
  definitively that reads are not defined by the hardware specification and return
  undefined data — do NOT imply a stored value is returned and do NOT use hedging
  phrases such as 'typically', 'may', or 'or is not implemented'.
- Immediate vs deferred write effects: If writing a value to this register
  immediately updates a live hardware counter, output signal, or state variable
  (rather than merely buffering a value for later use), write_effect MUST
  describe that immediate hardware effect explicitly. Do not say a new value
  "will be used next time" when the DML code shows the update is applied at
  write time. If the register or field description (docstring) explicitly states
  an immediate write effect (e.g. 'Write sets counter', 'Write reloads value'),
  this documented immediate effect MUST be reflected in write_effect. When both
  the docstring and the DML code provide write-behavior evidence, synthesize both
  into a complete description; do not let a conditional code path negate a clearly
  stated unconditional write effect documented in the description.

DEPTH REQUIREMENT
-----------------
write_effect and read_effect MUST each be multi-paragraph prose. Use \n\n to
separate paragraphs inside the JSON string. Each field with its own callback
desires its own dedicated paragraph. A one- or two-sentence answer is a failure.

Reply with ONLY valid JSON, no markdown fences:
{{"write_effect": "...", "read_effect": "...", "keywords": ["...", "..."]}}"""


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

CONTEXT
-------
Simics is a full-system functional simulator. Hardware is modeled at the transaction
level: what matters is faithfully reproducing the programmer's view — what software
observes when it reads or writes a hardware register — not the internal silicon
implementation.

REGISTER AND FIELD STRUCTURE
-----------------------------
In DML, a register is a named memory-mapped location that software accesses as a unit.
A register may be divided into named bit-fields (FIELD nodes), each representing a
logical sub-group of bits within the register (e.g., enable bits, mode selectors,
status flags).

Software always reads/writes the register as a whole word. However, the DML model
may route the operation to field-level callbacks when specific bit-fields carry
independent hardware meaning. Therefore:
- Register-level callbacks (after_write, after_read, write_register, read_register,
  write_action, read_action) handle the full register access.
- Field-level callbacks (set, get, after_write, after_read) handle access to a
  specific bit-field within the register and implement that field's independent
  hardware behavior.
- Templates applied at the register level define default behavior for the whole
  register; templates applied to a field define default behavior for that field only.

DML callback methods:
  after_write / write / write_register / write_action  → triggered on register write
  after_read  / read / read_register  / read_action   → triggered on register read
  set  → triggered when a field's value is assigned (field-level write)
  get  → triggered when a field's value is sampled (field-level read)

Templates are a DML code-reuse and inheritance mechanism: a register or field that
`is <template_name>` inherits all the template's methods as its default behavior.

TASK — PARTIAL ANALYSIS (chunk {chunk_id + 1} of {total_chunks})
------
You are seeing a PARTIAL view of register `{reg_name}` (bank `{bank_name}`,
device `{device_name}`). Only extract evidence visible in the code below —
do NOT speculate about code you have not seen.
Items are labelled REGISTER-level or FIELD-level so you can reason about scope.
{items_text}

QUESTION
--------
Based ONLY on the code shown above, extract DETAILED, multi-paragraph evidence.
Each clue MUST be thorough prose — not a one- or two-sentence summary. A
write_clues or read_clues value that fits in two sentences is unacceptably brief.
Use \n\n to separate paragraphs inside the JSON string values.

- write_clues: For every write callback visible in this chunk (after_write, write,
  write_register, write_action, set on a field), provide a detailed multi-paragraph account:
  * State the scope: REGISTER-level or FIELD-level (and exact field name).
  * Describe every condition checked (if-branches, guard clauses, bitmasks).
  * List every state variable updated, every signal asserted, every method called.
  * Document downstream effects: other registers written, objects notified,
    interrupts triggered, timers started, state machines transitioned, and order.
  * If multiple fields each have write callbacks, document each field separately
    with the same level of detail.
  If no write callbacks are visible: "none seen in this chunk"

- read_clues: For every read callback visible in this chunk (after_read, read,
  read_register, read_action, get on a field), provide a detailed multi-paragraph account:
  * State the scope: REGISTER-level or FIELD-level (and exact field name).
  * Describe what value is assembled or returned (which bits, state variables,
    computed expressions).
  * Document every side-effect on read: bits cleared, counters incremented,
    latches updated, FIFOs popped, objects queried.
  * If multiple fields have read callbacks, document each field separately.
  If no read callbacks are visible: "none seen in this chunk"

- keyword_clues: 2-5 hardware concept or signal names that this chunk's code relates to.
  Only include hardware concepts, signals, protocols, or state machine names that
  are directly relevant to this register's function.
  Do NOT include any of the following:
    - The register's own name or other register names.
    - Field names belonging to other registers.
    - Generic structural terms: 'register', 'field', 'bit'.
    - Negative meta-descriptors: 'no side effect', 'no write effect', 'no read effect',
      'side effect', 'lock check', 'passive'.
    - Platform or tool names: 'Simics', 'DML', 'OSDML' — these are STRICTLY
      FORBIDDEN and MUST NEVER appear in the keyword_clues list under any circumstances.
    - DML internal function names or internal variable names from the code.
    - Software implementation artifacts: 'state-variable', 'software-state',
      'internal-flag', 'internal-variable'.
    - Simulator or platform API function names visible in the code (e.g. functions
      prefixed with SIM_); translate those calls to their observable hardware effect.
    - Hardware capabilities owned by a different register: if this register only
      reads a value configured by another register, do not claim that capability here.
  Use consistent hyphenated kebab-case for every keyword (e.g., 'clock-divider'
  not 'clock divider'). Do not list two keywords for the same concept under
  different formats. The list MUST contain between 2 and 5 entries — no more, no fewer.
  Use hardware architecture terms: protocols, signals, power states, state machines, bus interfaces, etc.
  Ensure keywords span ALL primary capabilities of this register: include a keyword
  for every distinct output signal, side-effect, or hardware state this register
  directly controls. If the code shows a cascaded or two-stage safety sequence
  (first event fires interrupt; second uncleared event escalates to reset), include
  a keyword for that sequential mechanism.
  Keyword_clues name DIRECT effects only — not downstream consequences. If this
  register clears an interrupt flag but does not directly assert a reset or other
  output signal, use an interrupt-related keyword, not a reset or power keyword.

ADDITIONAL RULES FOR THIS CHUNK
---------------------------------
- Do NOT cite DML/Simics internal function names (e.g. `update_interrupt_signal()`)
  or internal object references (e.g. `this.val`) in write_clues or read_clues.
  Translate every internal call or reference to its observable hardware meaning.
- Use precise, unambiguous language. Avoid hedging terms ('typically', 'usually',
  'may', 'in most cases', 'or is not implemented') when the code shows
  deterministic, unconditional behavior.
- Write-access guard conditions (e.g. a lock bit, write-protection register, or
  write-enable key check) MUST NEVER appear in read_clues under any circumstances.
  Register read operations are never subject to write-protection locks. This applies
  especially to read-only registers: NEVER mention locks or write-enable keys in
  read_clues for a register that software cannot write. Only include a write-guard
  condition in write_clues when an explicit guard check is visible inside a write
  callback of this chunk — and even then, NEVER carry that condition over into
  read_clues.
- For registers that always return a fixed, constant value (e.g., peripheral ID,
  PrimeCell ID, version code, or component identification registers), read_clues
  MUST state this unconditionally — no conditional clause of any kind (lock state,
  access mode, or write-protection) may qualify the statement.
- Causality must be derived strictly from the DML code shown; do NOT infer
  cross-register writes unless the code explicitly performs them.
- Register access type: If the DML source, template name, or description indicates
  `access = "read_only"` or this register is explicitly documented as read-only,
  write_clues MUST note that writes are silently discarded — do NOT imply the
  written value is stored. If `access = "write_only"` is indicated, read_clues
  MUST note definitively that reads are not defined and return undefined data —
  do NOT imply a stored value is returned and do NOT use hedging phrases such as
  'typically', 'may', or 'or is not implemented'.
- For EACH field with a named write callback visible in this chunk, BOTH transition
  directions (value set to 1 AND cleared to 0, or ALL valid encodings) MUST be
  documented in write_clues when the code shows distinct behavior for each direction.
  For every boolean enable or mode bit, explicitly note the effect when SET (1)
  AND when CLEARED (0) — omitting either direction is an error.
- Immediate vs deferred write effects: If the code shows a write immediately
  updating a live hardware counter, output signal, or state (not merely buffering
  for later use), write_clues MUST capture that immediate effect explicitly. If the
  field or register description (docstring) states an immediate write effect (e.g.
  'Write sets counter'), this documented effect MUST appear in write_clues even when
  the callback implements conditional logic around it.

DEPTH REQUIREMENT
-----------------
write_clues and read_clues MUST each be multi-paragraph prose. Use \n\n to
separate paragraphs inside the JSON string. Each field callback deserves its
own dedicated paragraph. A one- or two-sentence answer is a failure.

Reply with ONLY valid JSON, no markdown fences:
{{
  "chunk_id": {chunk_id},
  "write_clues": "<detailed multi-paragraph write callback analysis noting REGISTER/FIELD scope — or 'none seen in this chunk'>",
  "read_clues":  "<detailed multi-paragraph read callback analysis noting REGISTER/FIELD scope — or 'none seen in this chunk'>",
  "keyword_clues": ["..."]
}}"""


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
            f"  write_clues:   {p.get('write_clues', 'none seen in this chunk')}\n"
            f"  read_clues:    {p.get('read_clues', 'none seen in this chunk')}\n"
            f"  keyword_clues: {p.get('keyword_clues', [])}\n"
        )

    return f"""\
You are a Simics DML device model analyst.

CONTEXT
-------
Simics models hardware functionally: registers are the software-hardware interface.
Writing to a register lets software trigger hardware capabilities or change device state.
Reading a register lets software sample hardware status or retrieve data.

A DML register may contain named bit-fields with independent hardware semantics.
Field-level callbacks (set/get) implement per-field behavior; their side-effects
must be incorporated into the register-level write/read description.

You previously analyzed register `{reg_name}` (bank `{bank_name}`, device `{device_name}`)
in {total_chunks} separate code chunks and produced partial findings.

PARTIAL ANALYSES
----------------
{partials_text}

TASK
----
Synthesize these partial findings into a complete, authoritative, MULTI-PARAGRAPH
description of the register's simulated behavior from the programmer's perspective.
Each of write_effect and read_effect MUST be thorough prose — not a summary.
A write_effect or read_effect that fits in two sentences is unacceptably brief
and will be treated as an incomplete answer. Use \n\n to separate paragraphs
inside the JSON string values. Write as if drafting a hardware reference manual.

Reply with ONLY valid JSON, no markdown fences:
{{"write_effect": "...", "read_effect": "...", "keywords": ["...", "..."]}}

Rules:
- write_effect: Synthesize all write_clues into a thorough, step-by-step description.
  * Begin with register-level write behavior (if any): all conditions checked,
    every state variable updated, every signal asserted, every downstream effect
    triggered (objects notified, interrupts, timers, state machine transitions),
    and the order these effects occur.
  * Then, dedicate a paragraph to EACH field that has its own write behavior:
    state the exact field name, what its bits represent, and in full detail what
    happens when those bits are written — conditions, state transitions, signals
    asserted, methods called, objects notified, ordering of effects. For any field
    mentioned in the clues but lacking an explicit callback, if its hardware purpose
    is evident from its name or description, you MUST still describe what writing
    that field controls — NEVER omit a named field with documented hardware semantics.
    When deriving hardware purpose from a field's name and docstring alone, describe
    both the enabled and disabled states (e.g. a field that enables a hardware output
    must state what the output does when the field is set AND when it is cleared).
  * Cross-field interactions: if writing one field gates or modulates another
    field's behavior, or if combined multi-field effects arise, document them.
  * Conclude with a comprehensive programmer-facing summary that integrates all
    register-level and field-level write effects into a complete picture.
  If no write_clues in any chunk: "{_NO_WRITE}"
- read_effect: Synthesize all read_clues into a thorough, step-by-step description.
  * Begin with register-level read behavior (if any): what value is assembled,
    which state variables or hardware signals are sampled, every side-effect at
    register scope (sticky bits cleared, counters latched, flags updated).
  * Then, dedicate a paragraph to EACH field with independent read behavior:
    state the exact field name, describe what hardware state it reflects, detail
    every read side-effect (clear-on-read, latch, FIFO pop, counter snapshot),
    and explain the return value logic.
  * Conclude with a comprehensive programmer-facing summary of the full read
    behavior, integrating all field-level effects.
  If no read_clues in any chunk: "{_NO_READ}"
- keywords: Merge all keyword_clues across chunks and distill to 2-5 hardware concept or signal names.
  Only include hardware concepts, signals, protocols, or state machine names directly relevant to this register's function.
  Do NOT include any of the following:
    - The register's own name or other register names.
    - Field names belonging to other registers.
    - Generic structural terms: 'register', 'field', 'bit'.
    - Negative meta-descriptors: 'no side effect', 'no write effect', 'no read effect',
      'side effect', 'lock check', 'passive'.
    - Platform or tool names: 'Simics', 'DML', 'OSDML' — these are STRICTLY
      FORBIDDEN and MUST NEVER appear in the keywords list under any circumstances.
    - DML internal function names or internal variable names from the code.
    - Software implementation artifacts: 'state-variable', 'software-state',
      'internal-flag', 'internal-variable'.
    - Simulator or platform API function names visible in the code (e.g. functions
      prefixed with SIM_); translate those calls to their observable hardware effect.
    - Hardware capabilities owned by a different register: if this register only
      reads a value configured by another register, do not claim that capability here.
  Use consistent hyphenated kebab-case for every keyword (e.g., 'clock-divider'
  not 'clock divider'). Do not list two keywords that represent the same concept
  under different formats (e.g., do not include both 'read-only' and
  'read-only-register', or both 'status-flag' and 'status flag').
  The list MUST contain between 2 and 5 entries — no more, no fewer.
  Use hardware architecture terms (protocols, signals, power states, bus interfaces, state machines, etc).
  Ensure keywords span ALL primary capabilities of this register: include a keyword
  for every distinct output signal, side-effect, or hardware state this register
  directly controls. If the clues or register description mention a side-effect
  (e.g. 'clears interrupt', 'reloads counter', 'enables reset output'), include a
  keyword for that effect. If the clues reveal a cascaded or two-stage safety
  sequence (first trigger fires interrupt; second uncleared trigger escalates to
  system reset), include a keyword for that sequential multi-stage mechanism.
  Keywords name DIRECT effects only — not downstream consequences. If this register
  clears an interrupt flag but does not directly assert a reset or other output
  signal, use an interrupt-related keyword, not a reset or power keyword.
- Use exact field names, state variable names, and signal names from the DML source where appropriate.
- Do NOT reproduce source code; describe behavior in plain English as a programmer reading hardware documentation would understand it.
- Do NOT cite DML/Simics internal function names (e.g. `update_interrupt_signal()`,
  `update_reset_signal()`) or internal object references (e.g. `this.val`) in
  write_effect or read_effect. Translate every internal call or reference to its
  observable hardware meaning (e.g. "the wdogint interrupt output is asserted").
- When the clues reference a field, signal, or register name that belongs to a
  different register, do NOT assert it is 'undocumented' — it may be fully
  documented in its own register's context. Describe its apparent hardware role
  from the available context clues only.
- Use precise, unambiguous language. Avoid hedging terms ('typically', 'usually',
  'may', 'in most cases', 'or is not implemented') when the DML clues show
  deterministic, unconditional behavior.
- Write-access guard conditions (e.g. a lock bit, write-protection register, or
  write-enable key check) MUST NEVER appear in read_effect under any circumstances.
  Register read operations are never subject to write-protection locks. This applies
  especially to read-only registers: NEVER mention locks or write-enable keys in
  read_effect for a register that software cannot write. Only include a write-guard
  condition in write_effect when a clue explicitly describes such a guard check
  inside a write callback — and even then, NEVER carry that condition over into
  read_effect.
- For registers that always return a fixed, constant value (e.g., peripheral ID,
  PrimeCell ID, version code, or component identification registers), read_effect
  MUST be unconditional: state that the register always returns its fixed value,
  with no conditional clauses of any kind (lock state, access mode, write-protection,
  or any other condition).
- Causality must be derived strictly from the write_clues and read_clues. Do NOT
  infer that writing this register causes state changes in a different register
  unless a clue explicitly describes such a cross-register write or method call.
- For each field with a named write or read callback, BOTH transition directions
  (value set to 1 AND cleared to 0, or ALL valid encodings) MUST be described in
  write_effect/read_effect when the clues show distinct behavior for each direction.
  For every boolean enable or mode bit, explicitly describe the effect when the bit
  is SET (written 1) AND when it is CLEARED (written 0) — omitting either direction
  is an error.
- Register access type: If any clue or description indicates `access = "read_only"`
  or the register is explicitly documented as read-only, write_effect MUST state
  that writes are silently discarded with no effect — do NOT use the no-clue
  fallback or imply the written value is stored. If `access = "write_only"` is
  indicated, read_effect MUST state definitively that reads are not defined by the
  hardware specification and return undefined data — do NOT imply a stored value
  is returned and do NOT use hedging phrases such as 'typically', 'may', or
  'or is not implemented'.
- Immediate vs deferred write effects: If any write_clue describes a write that
  immediately updates a live hardware counter, output signal, or state variable
  (not merely buffering for later use), write_effect MUST describe that immediate
  hardware effect explicitly, not say the value "will be used next time". If any
  clue or the register description states an immediate write effect (e.g. 'Write
  sets counter'), this documented effect MUST appear in write_effect. Synthesize
  both the documented intent and the implementation evidence into a complete
  description; do not let a conditional code path negate a clearly stated
  unconditional write effect documented in the description."""


def _parse_llm_json(raw: str) -> Dict[str, Any]:
    """Parse an LLM response that should contain a JSON object.

    Strips optional markdown fences before parsing.
    """
    text = raw.strip()
    # Strip ```json ... ``` or ``` ... ``` fences
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    # Find the first '{' to last '}'
    start = text.find("{")
    end   = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start : end + 1]
    return json.loads(text)

# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeRegisterSideEffectInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(description="DML device name or partial name (case-insensitive match)")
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
      Step 1  — ensure structure in storage (calls SimicsDeviceListBanksTool if needed)
      Step 2b — single-chunk LLM analysis for small registers
      Step 2c/2d — parallel MAP + REDUCE for large registers
      Step 3  — merge keywords → capability_keywords in storage
    """

    name = "analyze_register_side_effect"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db  = sql_db
        self.user_id = user_id

        # Neo4j driver (for DML context extraction)
        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

        # pydantic_ai agent — lazy so the provider is resolved at call time
        self._agent = self._build_agent(sql_db, user_id)

        # SimicsDeviceListBanksTool instance — for structure population fallback
        from app.modules.intelligence.tools.simics_device_tools.simics_device_list_banks_tool import (
            SimicsDeviceListBanksTool,
        )
        self._list_banks_tool = SimicsDeviceListBanksTool(sql_db, user_id)

    @staticmethod
    def _build_agent(sql_db: Session, user_id: str):
        """Create a pydantic_ai Agent backed by the user's configured provider.

        ``output_type=str`` forces plain-text completion mode: pydantic_ai will
        NOT inject a ``final_result`` output-tool into the request.  Without
        this, pydantic_ai 1.x wraps the response in a tool-call round-trip that
        some providers (e.g. GitHub Copilot via LiteLLM) reject with
        "messages with role 'tool' must be a response to a preceding message
        with 'tool_calls'" when the assistant message is stripped on retry.
        """
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()
        return Agent(
            model=model,
            output_type=str,
            instructions=(
                "You are a Simics DML hardware model analyst. "
                "Follow the register side-effect analysis instructions exactly. "
                "Reply ONLY with valid JSON — no markdown fences, no commentary."
            ),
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
        """Run the full register side-effect analysis pipeline (async)."""
        logger.info(
            f"AnalyzeRegisterSideEffectTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh}"
        )
        self._project_id = project_id

        try:
            storage = get_device_storage(project_id=project_id, device_name=device_name)

            # Crash recovery: reset any stuck "processing" records
            reset_count = storage.reset_processing()
            if reset_count:
                logger.info(
                    f"AnalyzeRegisterSideEffectTool: reset {reset_count} "
                    f"stale 'processing' records to 'pending'",
                )
                storage.save()

            # --refresh: force full re-analysis by resetting every register to pending
            if refresh:
                all_regs = storage.all_registers()
                if all_regs:
                    storage.upsert_registers(
                        {nid: {"status": RegStatus.PENDING} for nid in all_regs}
                    )
                    storage.save()
                    logger.info(
                        f"AnalyzeRegisterSideEffectTool: refresh=True — reset "
                        f"{len(all_regs)} registers to 'pending'"
                    )

            # Step 1 — ensure structure
            await self._ensure_structure(storage, project_id, device_name)

            structure = storage.get_structure()
            if not structure:
                return {"error": f"No bank/register structure found for device '{device_name}'"}

            # Build the list of registers that need analysis
            all_reg_records = storage.all_registers()
            to_analyse: List[Tuple[str, Dict[str, Any]]] = [
                (nid, rec)
                for nid, rec in all_reg_records.items()
                if rec.get("status") != RegStatus.DONE
            ]

            total_registers   = len(all_reg_records)
            already_done      = total_registers - len(to_analyse)
            skipped_passive   = 0

            logger.info(
                f"AnalyzeRegisterSideEffectTool: {total_registers} total registers, "
                f"{already_done} already done, {len(to_analyse)} to analyse"
            )

            # Step 2 — parallel batches
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                # Mark all batch registers as processing and persist
                for nid, _rec in batch:
                    storage.mark_processing(nid)
                storage.save()

                # Dispatch all registers in the batch concurrently
                passive_counts = await asyncio.gather(
                    *[
                        self._analyse_register(
                            storage=storage,
                            node_id=nid,
                            reg_record=rec,
                            chunk_tokens=chunk_tokens,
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
            # Keywords are normalised to lowercase kebab-case before merging so
            # that synonymous entries (e.g. 'status flag' / 'status-flag' or
            # 'read-only' / 'read-only-register') are deduplicated consistently.
            done_recs = storage.get_by_status(RegStatus.DONE)
            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for rec in done_recs.values():
                reg_ref = {
                    "node_id": rec.get("node_id", ""),
                    "name":    rec.get("reg_name", ""),
                    "type":    "register",
                }
                for kw in rec.get("keywords") or []:
                    # Normalise: strip whitespace, lowercase, collapse spaces to hyphens
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(reg_ref)
            storage.set_capability_keywords(keyword_map)
            storage.save()

            counts = storage.get_status_counts()
            logger.info(
                f"AnalyzeRegisterSideEffectTool: finished. counts={counts} keywords={len(keyword_map)}"
            )

            return {
                "device_name":         device_name,
                "project_id":          project_id,
                "total_registers":     total_registers,
                "done":                counts.get(RegStatus.DONE, 0),
                "failed":              counts.get(RegStatus.FAILED, 0),
                "skipped_passive":     skipped_passive,
                "capability_keywords": keyword_map,
                "status_counts":       counts,
            }

        except Exception as exc:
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
    ) -> None:
        """Populate bank/register/field structure if not already in storage.

        If the structure is missing, calls SimicsDeviceListBanksTool.run()
        (with refresh=False so it reuses any existing cache) and stores the result.
        """
        if storage.structure_is_populated():
            return

        logger.info(
            f"AnalyzeRegisterSideEffectTool: structure not found for device='{device_name}' — "
            f"calling SimicsDeviceListBanksTool to populate it."
        )
        result = await self._list_banks_tool.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=False,
        )
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(
                f"SimicsDeviceListBanksTool failed for device='{device_name}': {result['error']}"
            )
        if isinstance(result, list) and result:
            storage.upsert_structure(result)
            storage.save()
            logger.info(
                f"AnalyzeRegisterSideEffectTool: structure populated ({len(result)} banks) for device='{device_name}'"
            )
        else:
            raise RuntimeError(
                f"SimicsDeviceListBanksTool returned no data for device='{device_name}'"
            )

    def _run_cypher(
        self, cypher: str, params: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Execute a read-only Cypher query synchronously."""
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(cypher, params)
            return [dict(r) for r in result]

    async def _query_register_context(
        self,
        project_id: str,
        reg_node_id: str,
        max_called_by: int = _MAX_CALLED_BY,
        max_calls:     int = _MAX_CALLS,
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
                   t.docstring AS docstring, '' AS field_name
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
                   t.docstring AS docstring, f.name AS field_name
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
                       caller.docstring AS docstring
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
                RETURN DISTINCT c.name AS name, c.text AS text, c.docstring AS docstring
                ORDER BY c.name
                LIMIT $limit
                """,
                {**pid, "tmpl_id": tmpl_id, "limit": max_calls},
            )
            templates.append({
                "name":        row.get("name") or "",
                "field":       row.get("field_name") or "",
                "description": (row.get("docstring") or "").strip(),
                "source":      (row.get("text") or "").strip(),
                "called-by":   [{"name": r.get("name") or "", "description": (r.get("docstring") or "").strip(), "source": (r.get("text") or "").strip()} for r in callers],
                "calls":       [{"name": r.get("name") or "", "description": (r.get("docstring") or "").strip(), "source": (r.get("text") or "").strip()} for r in called],
            })

        # ---- Functions --------------------------------------------------
        # 5a. Functions directly on the register
        direct_fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                  -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN m.node_id AS id, m.name AS name, m.text AS text,
                   m.docstring AS docstring, '' AS field_name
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
                   m.docstring AS docstring, f.name AS field_name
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
                       caller.docstring AS docstring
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
                RETURN DISTINCT t.name AS name, t.text AS text, t.docstring AS docstring
                ORDER BY t.name
                LIMIT $limit
                """,
                {**fp, "limit": max_calls},
            )
            functions.append({
                "name":          fn.get("name") or "",
                "field":         fn.get("field_name") or "",
                "description":   (fn.get("docstring") or "").strip(),
                "function_source": (fn.get("text") or "").strip(),
                "called-by":     [{"name": r.get("name") or "", "description": (r.get("docstring") or "").strip(), "source": (r.get("text") or "").strip()} for r in callers],
                "calls":         [{"name": r.get("name") or "", "description": (r.get("docstring") or "").strip(), "source": (r.get("text") or "").strip()} for r in called],
            })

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
            RETURN f.name AS name, f.docstring AS docstring, f.text AS text
            ORDER BY f.name
            """,
            pid,
        )
        field_declarations: List[Dict[str, Any]] = []
        for row in all_field_rows:
            fname = (row.get("name") or "").strip()
            if fname and fname not in covered_field_names:
                desc = (row.get("docstring") or "").strip()
                src  = (row.get("text") or "").strip()
                if desc or src:
                    field_declarations.append({
                        "name":        fname,
                        "description": desc,
                        "source":      src,
                    })

        return {"templates": templates, "functions": functions, "field_declarations": field_declarations}

    def _build_items_list(
        self,
        templates: List[Dict[str, Any]],
        functions: List[Dict[str, Any]],
        field_declarations: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """Assemble items in priority order (templates first, then functions, then bare field declarations)."""
        items: List[Dict[str, Any]] = []
        for tmpl in templates:
            items.append({
                "kind":        "template",
                "name":        tmpl.get("name") or "",
                "field":       tmpl.get("field") or "",
                "description": tmpl.get("description") or "",
                "source":      tmpl.get("source") or "",
                "called-by":   tmpl.get("called-by") or [],
                "calls":       tmpl.get("calls") or [],
            })
        for fn in functions:
            items.append({
                "kind":            "function",
                "name":            fn.get("name") or "",
                "field":           fn.get("field") or "",
                "description":     fn.get("description") or "",
                "function_source": fn.get("function_source") or "",
                "called-by":       fn.get("called-by") or [],
                "calls":           fn.get("calls") or [],
            })
        # Bare field declarations: fields with no template or function callback.
        # These appear last so template/function evidence takes precedence when
        # the LLM synthesises behavior, but the field's name and description are
        # still visible so the model can cover every documented field.
        for fd in (field_declarations or []):
            items.append({
                "kind":        "field_declaration",
                "name":        fd.get("name") or "",
                "field":       fd.get("name") or "",
                "description": fd.get("description") or "",
                "source":      fd.get("source") or "",
            })
        return items

    async def _call_llm(self, prompt: str) -> str:
        """Run one LLM call and return the raw text output."""
        result = await self._agent.run(prompt)
        return result.output.strip() if hasattr(result, "output") else str(result).strip()

    async def _analyse_register(
        self,
        storage: SimicsDeviceStorage,
        node_id: str,
        reg_record: Dict[str, Any],
        chunk_tokens: int = _CHUNK_TOKENS,
    ) -> bool:
        """Analyse one register and update storage with the result.

        Returns True if the register was skipped as passive (no DML side-effects).
        """
        reg_name  = reg_record.get("reg_name",  node_id)
        bank_name = reg_record.get("bank_name", "")
        device_name = reg_record.get("device_name", "")
        project_id  = reg_record.get("project_id",  "")

        try:
            # ---- Query DML context from Neo4j ----
            context = await self._query_register_context(
                project_id=project_id,
                reg_node_id=node_id,
            )
            templates = context["templates"]
            functions = context["functions"]

            # Detect passive registers: no functions AND only default/metadata templates
            tmpl_names = {t.get("name", "") for t in templates}
            only_default = tmpl_names.issubset(_DEFAULT_TEMPLATES)
            if not functions and only_default:
                logger.debug(
                    f"AnalyzeRegisterSideEffectTool: passive register {bank_name}/{reg_name} — skipping LLM"
                )
                storage.upsert_result(
                    node_id,
                    write_effect=_NO_WRITE,
                    read_effect=_NO_READ,
                    keywords=[],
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
                prompt = _single_chunk_prompt(reg_name, bank_name, device_name, items_text)
                raw = await self._call_llm(prompt)
                result_dict = _parse_llm_json(raw)
            else:
                # Step 2c+2d — MAP + REDUCE
                chunks = _chunk_items(items, chunk_tokens)
                total_chunks = len(chunks)
                logger.debug(
                    f"AnalyzeRegisterSideEffectTool: register {bank_name}/{reg_name} needs {total_chunks} chunks"
                )

                # MAP: all chunks in parallel
                map_results = await asyncio.gather(
                    *[
                        self._call_llm(
                            _map_chunk_prompt(
                                reg_name, bank_name, device_name,
                                chunk_id=i,
                                total_chunks=total_chunks,
                                items_text=_render_items(chunk, chunk_id=i, total_chunks=total_chunks),
                            )
                        )
                        for i, chunk in enumerate(chunks)
                    ]
                )

                # Parse map results, re-dispatch missing chunks
                partials: List[Dict[str, Any]] = []
                for raw_partial in map_results:
                    try:
                        partials.append(_parse_llm_json(raw_partial))
                    except Exception:
                        logger.warning(
                            f"AnalyzeRegisterSideEffectTool: could not parse MAP chunk result for {bank_name}/{reg_name}"
                        )

                # REDUCE: synthesize partials
                reduce_prompt = _reduce_prompt(
                    reg_name, bank_name, device_name,
                    total_chunks=total_chunks,
                    partials=partials,
                )
                raw_reduce = await self._call_llm(reduce_prompt)
                result_dict = _parse_llm_json(raw_reduce)

            # ---- Persist result ----
            storage.upsert_result(
                node_id,
                write_effect=result_dict.get("write_effect") or _NO_WRITE,
                read_effect=result_dict.get("read_effect")   or _NO_READ,
                keywords=result_dict.get("keywords") or [],
            )
            logger.debug(
                f"AnalyzeRegisterSideEffectTool: done {bank_name}/{reg_name}"
            )
            return False  # not passive

        except Exception as exc:
            logger.warning(
                f"AnalyzeRegisterSideEffectTool: failed to analyse register {bank_name}/{reg_name}: {exc}",
                exc_info=True,
            )
            storage.mark_failed(node_id, str(exc))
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
