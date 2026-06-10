"""analyze_capability_tool.py — Generate hardware capability descriptions for a Simics DML device.

Pipeline
--------
  Step 0  Prerequisite — ensure register, interface, FSM, event, and attribute
          analyses have run (capability_keywords must be populated in device
          storage).

  Step 1  Categorise keywords → capability domains
          An LLM groups the flat keyword list from ``capability_keywords`` into
          named capability domains (e.g. "watchdog-reset", "interrupt-control").

  Step 2  Per-domain evidence gathering (parallel)
          For each domain:
            2a  Seed nodes   — collect every node referenced in the keyword map
                              for all keywords belonging to this domain.
            2b  Expanded nodes — run a KG embedding search with the domain's
                              keywords to find additional related nodes.
            2c  Fetch details — retrieve node  (docstring + source text +
                              file_path) for the union node set from Neo4j.
            2d  Chunk nodes  — split into token-bounded chunks.

  Step 3  LLM description generation (map-reduce)
            3b  Single-chunk  → one LLM call produces the final description.
            3c  Multi-chunk   → MAP (one call per chunk) + REDUCE (synthesis).

  Step 4  Persist capabilities to device storage in the schema::

            {
              "capabilities": [
                {
                  "capability_name": {
                    "spec":      "<description>",
                    "keywords": ["<keyword>", ...]
                  }
                },
                ...
              ]
            }

Each capability description includes:
  1. Feature overview
  2. Hardware feature description (register interaction, FSM if simulated,
     hardware-software interaction, working flows)
  3. Code-map (related source file paths)
"""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    FsmStatus,
    PipelineStep,
    StepStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# LLM debug dump
# Set CAPABILITY_DEBUG_EN (any non-empty value) to enable prompt/response
# dumping.  Set POTPIE_LLM_DEBUG_DIR to the target directory (defaults to
# /tmp/potpie_llm_debug when the env var is absent).
# Each _call_llm invocation writes two files:
#   <dir>/<seq>_prompt.txt   — the full prompt sent to the LLM
#   <dir>/<seq>_response.json — the structured response (JSON)
# Disabled (no-op) when CAPABILITY_DEBUG_EN is unset or empty.
# ---------------------------------------------------------------------------
_LLM_DEBUG_ENABLED: bool = bool(os.environ.get("CAPABILITY_DEBUG_EN", "").strip())
_LLM_DEBUG_DIR: str = os.environ.get(
    "POTPIE_LLM_DEBUG_DIR", "/tmp/potpie_llm_debug"
).strip()
_llm_call_counter = itertools.count(1)  # thread-safe incrementing counter

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CHUNK_TOKENS: int = 15_000
_SIMICS_BACKGROUND: str = (
    "Simics models hardware at the transaction level (functional simulator)."
)
_BATCH_SIZE: int = 5  # max concurrent MAP chunk calls per gather() batch
_MAX_KG_RESULTS_PER_DOMAIN: int = 6  # max nodes returned per keyword via vector search
_MAX_LLM_RETRIES: int = 3  # max attempts per LLM call before raising
_MAX_CHUNKS_PER_DOMAIN: int = 20  # cap on MAP chunks per domain — bounds total LLM
# cost, REDUCE prompt size, and per-domain latency.
# Combined with chunk_tokens this yields the per-domain
# token budget that gates KG-node admission.
_CATEGORISE_KW_TOKEN_BUDGET: int = (
      20_000  # max tokens for keyword list per categorisation LLM call
)
# The categorise call returns keyword INDICES, not the keyword strings, so the
# output is ~5x smaller than the input and no longer the binding constraint.
# That lets the input budget be large enough to categorise most devices in a
# single call (avoiding cross-batch domain fragmentation) while the index-only
# output stays well under the model's output cap (_LLM_MAX_OUTPUT_TOKENS).
_PARTIAL_FIELD_MAX_TOKENS: int = (
    800  # max tokens per field per partial in REDUCE prompt
)
_MAX_KG_SOURCE_CHARS: int = 6_000  # per-KG-node source/docstring char cap in prompts
_CONTEXT_PROSE_MAX_CHARS: int = (
    600  # B: cap per-field prose in register/interface/event context
)
# (write_effect/read_effect/feature blobs can be >2KB;
#  capping frees model output budget for ### blocks)
# ≈ 200 lines / ~1500 tokens at 4 chars/token
_LLM_MAX_OUTPUT_TOKENS: int = 8_192  # 4.1: explicit output-token cap sent to the model;
# prevents mid-JSON truncation.  Claude Sonnet hard
# cap: 8 192; GPT-4o: 16 384 — raise if your model
# supports a higher limit.

# Code-map post-processing constants
_INFRA_FILE_PATTERNS: frozenset = frozenset(
    {
        "osdml_access_templates.dml",
        "signal-common.dml",
        "wave4-templates.dml",
        "common-templates.dml",
        "osdml_bank_templates.dml",
    }
)  # generic platform templates — suppressed unless cited ≥ _INFRA_MIN_CITATIONS times
_INFRA_MIN_CITATIONS: int = (
    3  # keep infra files only when this many analysis records cite them
)
_CODE_MAP_TOP_K_FILES: int = 20  # max distinct files emitted in code_map output

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Generate structured hardware capability descriptions for a Simics DML device.

Reads per-register and per-interface keyword analysis from device storage,
groups keywords into capability domains using an LLM, then for each domain
fetches related source nodes (registers, templates, functions, port, connect and
interface) from the Neo4j code graph and generates a comprehensive
capability description containing:
  1. Feature overview
  2. Hardware–software interaction (registers, FSM, interface signals, working flows)
  3. Code-map (related source file paths)

Prerequisite: register side-effect analysis (analyze_register_side_effect tool),
interface analysis (analyze_interface tool), FSM analysis (analyze_fsm tool),
event analysis (analyze_event tool), and attribute analysis (analyze_attribute
tool) should have been run first so that capability_keywords are populated from
register, interface, event, and attribute nodes.

:param project_id:    string — Potpie project UUID.
:param device_name:   string — DML device name (case-insensitive partial match).
:param refresh:       bool   — When true, re-generate even if capabilities are
                               already stored (default false).
:param chunk_tokens:  int    — Token budget per LLM call (default 15000).

Returns a dict with: device_name, project_id, capabilities (list).
"""

# ---------------------------------------------------------------------------
# Token counting (shared heuristic)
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


def _node_tokens(node: Dict[str, Any]) -> int:
    return (
        _estimate_tokens(node.get("name") or "")
        + _estimate_tokens(node.get("type") or "")
        + _estimate_tokens(node.get("node_id") or "")
    )


def _chunk_nodes(
    nodes: List[Dict[str, Any]],
    limit: int,
    prompt_template: str = "",
    context_tokens_by_id: Optional[Dict[str, int]] = None,
) -> List[List[Dict[str, Any]]]:
    """Split node list into token-bounded chunks (node boundaries only), reserving space for prompt.

    *context_tokens_by_id* maps node_id → extra tokens that will be added to the
    prompt for that node (e.g. pre-analysed FSM / register / interface context).
    Including this overhead ensures that the combined prompt (nodes_text + per-node
    pre-analysed context) never exceeds *limit*.
    """
    prompt_tokens = _estimate_tokens(prompt_template) if prompt_template else 0
    effective_limit = max(1, limit - prompt_tokens)
    ctx_by_id: Dict[str, int] = context_tokens_by_id or {}
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_tokens = 0
    for node in nodes:
        t = _node_tokens(node) + ctx_by_id.get(node.get("node_id", ""), 0)
        if current and current_tokens + t > effective_limit:
            chunks.append(current)
            current = [node]
            current_tokens = t
        else:
            current.append(node)
            current_tokens += t
    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------------------
# LLM prompt builders
# ---------------------------------------------------------------------------


def _categorise_prompt(device_name: str, keywords: List[str]) -> str:
    # Render each keyword with its index in the sorted list.  The model returns
    # indices (not keyword strings) so the response is ~5x smaller — see
    # _run_batch for the index → keyword mapping (it rebuilds the same sorted list).
    sorted_kws = sorted(keywords)
    kw_list = "\n".join(f"  [{i}] {kw}" for i, kw in enumerate(sorted_kws))
    max_domains = max(3, len(keywords) // 20)
    last_idx = len(sorted_kws) - 1
    return f"""\
You are a hardware architecture analyst specialising in Simics DML device models.

DEVICE: {device_name}

CAPABILITY KEYWORDS (extracted from register, interface, FSM, event, and attribute analyses).
Each keyword is prefixed with its index in square brackets:
{kw_list}

NOTE: Keywords originate from five analyses — register side-effects, port/connect
interface endpoints, FSM state machines, scheduled events, and DML attributes.
Interface-role keywords (e.g. "interrupt-output", "reset-input", "io-memory-slave")
describe connection endpoints and must be merged into the owning hardware feature
domain, NOT placed in a standalone interface/port/connect domain.

TASK
----
Group the keywords above into named capability domains that correspond to DISTINCT,
coherent hardware features simulated by this device.

Guidelines:
- A keyword may belong to at most ONE domain.
- Every keyword must be assigned to exactly one domain.
- Domain names must be concise, hyphenated, hardware-architecture terms derived from
  the device's actual function (not generic placeholders).
- Choose as many domains as the device genuinely warrants. A simple device may have
  2–3 domains; a complex SoC peripheral may have 10 or more. Never merge unrelated
  features just to reduce the count, and never split a cohesive feature just to add
  domains. The number of domains must reflect the hardware's actual feature partitioning.
- DOMAIN COUNT CAP: with {len(keywords)} keywords in this batch, produce at most
  {max_domains} domains (= max(3, N // 20)).  If the hardware genuinely has fewer
  distinct features, use fewer — never inflate the count to reach the cap.
- DO NOT create separate domains for tightly-coupled features. In particular:
    * Interrupt generation (register-side INTEN/INTCLR bits) and the CONNECT node
      that drives the interrupt line to an interrupt controller share the same FSM
      and are ONE domain (e.g. "interrupt-and-reset-generation"), not two.
    * A PORT node that receives a reset/clock signal and the register logic it
      controls are ONE domain, not two.
    * Write-protection / lock mechanisms are their own domain.
    * Integration / test-mode registers that bypass normal operation are their own domain.
    * Peripheral/component identification registers (fixed read-only ID values) are
      their own domain.
    * Core functional registers (control, enable, data, status) form the primary domain.
- Port/connect interface keywords that describe inter-device or device-bus
  connections (e.g. "interrupt-output", "reset-input", "io-memory-slave",
  "dma-request-output", "clock-input", "signal-port") must be merged into
  the domain that owns the corresponding hardware feature, NOT placed in a
  separate "interface", "port", or "connect" domain.
- Derive domain names from the device's hardware spec vocabulary.
  Domain names MUST be specific hardware feature names — NEVER generic meta-descriptors.
  STRICTLY FORBIDDEN domain names (and any similar variants):
    "hardware-capability", "hardware-feature", "device-capability", "device-feature",
    "hardware-interface", "interface-capability", "peripheral-capability",
    "port-capability", "connect-capability", "signal-capability",
    "hardware-communication", "hardware-protocol", "hardware-output", "hardware-input",
    "general-capability", "misc-capability", "other-capability", "unknown-capability".
  These are category labels, not hardware feature names.  If you are tempted to use
  one of these, ask: "what specific hardware feature does this domain implement?"
  and use THAT answer as the domain name instead.
  Examples (for a watchdog timer device):
    "watchdog-countdown-timer", "interrupt-and-reset-generation",
    "write-protection", "integration-test-mode", "device-identification".
  For other device types use appropriate names, e.g.:
    "dma-channel-control", "uart-transmit-receive", "clock-gating",
    "error-reporting", "power-state-management".

OUTPUT FORMAT
-------------
Return ONLY the keyword INDICES (the integers in square brackets), NOT the keyword
text.  Each index from 0 to {last_idx} must appear in exactly one domain.
Use the `domains` field as a JSON object mapping each domain name to a list of
integer indices:
{{
  "domains": {{
    "<domain_name>": [<idx>, <idx>, ...],
    ...
  }}
}}"""


def _extract_node_id_refs(text: str) -> List[str]:
    """Scrape ``**source_refs**: <node_id1>, <node_id2>, ...`` patterns from LLM output.

    Returns a deduplicated list of node_ids preserving first-seen order.
    Used in post-processing to build a deterministic code_map from device-storage
    data rather than relying on the LLM to emit correct file paths.
    """
    seen: Set[str] = set()
    refs: List[str] = []
    # Match lines like:  **source_refs**: abc123, def456
    # or bare:           source_refs: abc123
    pattern = re.compile(r"\*{0,2}source_refs\*{0,2}\s*:\s*(.+)", re.IGNORECASE)
    for m in pattern.finditer(text):
        for token in re.split(r"[,\s]+", m.group(1)):
            token = token.strip()
            if token and token not in seen:
                seen.add(token)
                refs.append(token)
    return refs


def _parse_code_map_line(line: str) -> Optional[Tuple[str, str]]:
    """Parse a ``Defines: path/file.dml — ...`` code-map line.

    Returns ``(prefix, file_path)`` where *prefix* is ``'defines'`` or ``'uses'``
    (lower-cased), or ``None`` when the line cannot be parsed. Capability-level
    code maps intentionally keep only related file paths; symbol details are
    ignored because they are already covered by the capability description.
    """
    line = line.strip()
    if not line:
        return None
    colon_idx = line.find(":")
    if colon_idx < 0:
        return None
    prefix = line[:colon_idx].strip().lower()
    if prefix not in ("defines", "uses"):
        return None
    rest = line[colon_idx + 1 :].strip()
    # Split on em-dash separator ( \u2014 ) or fallback to plain " - "
    file_path = rest
    for sep in (" \u2014 ", " - "):
        idx = rest.find(sep)
        if idx >= 0:
            file_path = rest[:idx].strip()
            break
    if not file_path:
        return None
    return prefix, file_path


def _resolve_code_map(
    node_ids: List[str],
    chunk_nodes: List[Dict[str, Any]],
    register_analyses_by_id: Optional[Dict[str, Dict[str, Any]]],
    interface_analyses_by_id: Optional[Dict[str, Dict[str, Any]]],
    event_analyses_by_id: Optional[Dict[str, Dict[str, Any]]],
    fsm_analyses_by_id: Optional[Dict[str, Dict[str, Any]]],
    attribute_analyses_by_id: Optional[Dict[str, Dict[str, Any]]],
    kg_fetched_by_id: Dict[str, Dict[str, Any]],
) -> str:
    """Build a deterministic ``code_map`` file list from device-storage records.

    Improvements over the previous exact-string dedup:
    - Fixes literal ``\\n`` escapes present in some stored code_map text.
    - Canonical dedup key: ``(source_type, prefix, file_path.lower())`` so
      LLM-generated symbol variants cannot bloat the output.
    - Ranks files by analysis-type weight (register/fsm=4, event=3, interface=2, kg=1)
      and keeps the top ``_CODE_MAP_TOP_K_FILES`` files.
    - Suppresses known generic platform-template files that are cited fewer than
      ``_INFRA_MIN_CITATIONS`` times (they clutter the output without adding value).

    Returns ``"N/A"`` when no file paths can be resolved.
    """
    chunk_id_set = {n.get("node_id", "") for n in chunk_nodes}
    resolved_ids = [nid for nid in node_ids if nid in chunk_id_set]

    file_paths: Set[str] = set()
    file_scores: Dict[str, int] = {}
    file_citations: Dict[str, int] = {}
    seen_keys: Set[tuple] = set()

    def _ingest(cm: str, source_type: str) -> None:
        # Fix literal \n escapes present in some stored code_map text.
        cm = cm.replace("\\n", "\n")
        type_score = {"register": 4, "fsm": 4, "event": 3, "attribute": 3, "interface": 2}.get(
            source_type, 1
        )
        for raw_line in cm.splitlines():
            parsed = _parse_code_map_line(raw_line)
            if parsed is None:
                continue
            pfx, fp = parsed
            key = (source_type, pfx, fp.lower())
            if key in seen_keys:
                continue
            seen_keys.add(key)
            file_paths.add(fp)
            file_scores[fp] = file_scores.get(fp, 0) + type_score
            file_citations[fp] = file_citations.get(fp, 0) + 1

    for nid in resolved_ids:
        # Ingest ALL available analysis types for each node — a node may be
        # analysed by multiple tools (e.g. a state-machine-driven register
        # has both register and FSM analyses).  Using `continue` would silently
        # drop files from the code_map for multi-typed nodes.
        # KG-fetched is a fallback used only when no analysis data is available.
        ingested = False
        if register_analyses_by_id and nid in register_analyses_by_id:
            cm = (register_analyses_by_id[nid].get("code_map") or "").strip()
            if cm:
                _ingest(cm, "register")
                ingested = True
        if interface_analyses_by_id and nid in interface_analyses_by_id:
            cm = (interface_analyses_by_id[nid].get("code_map") or "").strip()
            if cm:
                _ingest(cm, "interface")
                ingested = True
        if event_analyses_by_id and nid in event_analyses_by_id:
            cm = (event_analyses_by_id[nid].get("code_map") or "").strip()
            if cm:
                _ingest(cm, "event")
                ingested = True
        if fsm_analyses_by_id and nid in fsm_analyses_by_id:
            cm = (fsm_analyses_by_id[nid].get("code_map") or "").strip()
            if cm:
                _ingest(cm, "fsm")
                ingested = True
        if attribute_analyses_by_id and nid in attribute_analyses_by_id:
            cm = (attribute_analyses_by_id[nid].get("code_map") or "").strip()
            if cm:
                _ingest(cm, "attribute")
                ingested = True
        # KG-fetched: register a bare Defines entry with the file_path.
        if not ingested and nid in kg_fetched_by_id:
            fp = (kg_fetched_by_id[nid].get("file_path") or "").strip()
            if fp:
                key = ("kg", "defines", fp.lower())
                if key not in seen_keys:
                    seen_keys.add(key)
                    file_paths.add(fp)
                    file_scores[fp] = file_scores.get(fp, 0) + 1
                    file_citations[fp] = file_citations.get(fp, 0) + 1

    if not file_paths:
        return "N/A"

    # Suppress low-citation generic platform-template files.
    for fp in list(file_paths):
        basename = os.path.basename(fp)
        if (
            basename in _INFRA_FILE_PATTERNS
            and file_citations.get(fp, 0) < _INFRA_MIN_CITATIONS
        ):
            file_paths.remove(fp)
            file_scores.pop(fp, None)

    if not file_paths:
        return "N/A"

    # Sort by score descending; keep top-K files.
    top_files = [
        fp
        for fp, _ in sorted(file_scores.items(), key=lambda x: (-x[1], x[0]))
        if fp in file_paths
    ][:_CODE_MAP_TOP_K_FILES]

    return "\n".join(top_files) if top_files else "N/A"


def _render_nodes_with_context(
    nodes: List[Dict[str, Any]],
    fsm_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    register_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    interface_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    event_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    attribute_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[str, bool]:
    """Render nodes as a JSON-like list where each entry embeds its pre-analysed context inline.

    Co-locating each node's context with its identifier avoids cross-section look-ups and
    gives the LLM the full picture for each node in one place.

    Returns ``(rendered_text, has_fsm)`` where *has_fsm* is ``True`` when at least one node
    in the list has an FSM analysis, so callers can inject the FSM diagram requirement note.
    """
    has_fsm = False
    entries: List[str] = []

    for n in nodes:
        nid = n.get("node_id", "")
        name = (n.get("name", "") or "").rsplit(":", 1)[-1].strip()
        ntype = n.get("type", "")

        # Build per-node context lines
        ctx_lines: List[str] = []

        if register_analyses_by_id and nid in register_analyses_by_id:
            rec = register_analyses_by_id[nid]
            reg_name = (rec.get("reg_name") or "").strip()
            bank_name = (rec.get("bank_name") or "").strip()
            write_eff = (rec.get("write_effect") or "").strip()
            read_eff = (rec.get("read_effect") or "").strip()
            # B: cap prose fields to keep chunk token count manageable.
            if len(write_eff) > _CONTEXT_PROSE_MAX_CHARS:
                write_eff = write_eff[:_CONTEXT_PROSE_MAX_CHARS] + " ... [truncated]"
            if len(read_eff) > _CONTEXT_PROSE_MAX_CHARS:
                read_eff = read_eff[:_CONTEXT_PROSE_MAX_CHARS] + " ... [truncated]"
            label = f"{bank_name}.{reg_name}" if bank_name else reg_name
            ctx_lines.append(f"  register: {label}")
            if write_eff:
                ctx_lines.append(f"  write_effect: {write_eff}")
            if read_eff:
                ctx_lines.append(f"  read_effect: {read_eff}")
            # Emit node_id as source_ref so the LLM can cite which node
            # contributes each code snippet; post-processing resolves
            # node_id → file_path from device-storage to build code_map.
            ctx_lines.append(f"  source_refs: {nid}")

        if interface_analyses_by_id and nid in interface_analyses_by_id:
            rec = interface_analyses_by_id[nid]
            iname = (rec.get("name") or "").strip()
            kind = (rec.get("kind") or "").strip()
            feature = (rec.get("feature") or "").strip()
            # B: cap interface feature prose.
            if len(feature) > _CONTEXT_PROSE_MAX_CHARS:
                feature = feature[:_CONTEXT_PROSE_MAX_CHARS] + " ... [truncated]"
            direction = "PORT (input)" if kind == "port" else "CONNECT (output)"
            ctx_lines.append(f"  interface: {iname}  [{direction}]")
            if feature:
                for line in feature.splitlines():
                    ctx_lines.append(f"    {line}")
            ctx_lines.append(f"  source_refs: {nid}")

        if event_analyses_by_id and nid in event_analyses_by_id:
            rec = event_analyses_by_id[nid]
            ename = (rec.get("name") or "").strip()
            feature = (rec.get("feature") or "").strip()
            # B: cap event feature prose.
            if len(feature) > _CONTEXT_PROSE_MAX_CHARS:
                feature = feature[:_CONTEXT_PROSE_MAX_CHARS] + " ... [truncated]"
            ctx_lines.append(f"  event: {ename}")
            if feature:
                for line in feature.splitlines():
                    ctx_lines.append(f"    {line}")
            ctx_lines.append(f"  source_refs: {nid}")

        if attribute_analyses_by_id and nid in attribute_analyses_by_id:
            rec = attribute_analyses_by_id[nid]
            aname = (rec.get("name") or "").strip()
            feature = (rec.get("feature") or "").strip()
            # Cap attribute feature prose.
            if len(feature) > _CONTEXT_PROSE_MAX_CHARS:
                feature = feature[:_CONTEXT_PROSE_MAX_CHARS] + " ... [truncated]"
            ctx_lines.append(f"  attribute: {aname}")
            if feature:
                for line in feature.splitlines():
                    ctx_lines.append(f"    {line}")
            ctx_lines.append(f"  source_refs: {nid}")

        if fsm_analyses_by_id and nid in fsm_analyses_by_id:
            has_fsm = True
            ana = fsm_analyses_by_id[nid]
            fsm_name = (ana.get("name") or "").strip()
            flowchart = (ana.get("flowchart") or "").strip()
            feature = (ana.get("feature") or "").strip()
            event_names = ana.get("event_names") or []
            init_states = ana.get("init_states") or []
            states = ana.get("states") or []
            ctx_lines.append(f"  fsm: {fsm_name}")
            if event_names:
                ctx_lines.append(
                    f"    events: {', '.join(str(e) for e in event_names)}"
                )
            state_names = [
                s.get("name", "")
                for s in (list(init_states) + list(states))
                if s.get("name")
            ]
            if state_names:
                ctx_lines.append(f"    states: {', '.join(state_names)}")
            if flowchart:
                ctx_lines.append("    state_diagram: |")
                for line in flowchart.splitlines():
                    ctx_lines.append(f"      {line}")
            if feature:
                ctx_lines.append(f"    feature: |")
                for line in feature.splitlines():
                    ctx_lines.append(f"      {line}")
            ctx_lines.append(f"  source_refs: {nid}")

        pre_ctx_block = (
            "\n".join(ctx_lines) if ctx_lines else "    (no pre-analysed context)"
        )

        entries.append(
            f"  {{\n"
            f'    "name": "{name}",\n'
            f'    "node_id": "{nid}",\n'
            f'    "type": "{ntype}",\n'
            f'    "pre_analysed_context":\n'
            f"{pre_ctx_block}\n"
            f"  }}"
        )

    body = ",\n".join(entries)
    return f"[\n{body}\n]", has_fsm


def _render_kg_extra_details(
    nodes: List[Dict[str, Any]],
    kg_fetched_by_id: Dict[str, Dict[str, Any]],
) -> str:
    """Append docstring/source/file_path for KG-expanded nodes that have no pre-analysed context.

    Called after ``_render_nodes_with_context`` to enrich the prompt with raw
    source material for nodes discovered by semantic search rather than by the
    register/interface/FSM/event analysis pipelines.

    Returns an empty string when no nodes in *nodes* have fetched details.
    """
    entries: List[str] = []
    for n in nodes:
        nid = n.get("node_id", "")
        fetched = kg_fetched_by_id.get(nid)
        if not fetched:
            continue
        name = (fetched.get("name") or n.get("name", "")).rsplit(":", 1)[-1].strip()
        ntype = (fetched.get("type") or n.get("type", "")).strip()
        docstring = (fetched.get("docstring") or "").strip()
        source = (fetched.get("source") or "").strip()
        file_path = (fetched.get("file_path") or "").strip()
        if not (docstring or source or file_path):
            continue
        # Truncate long text fields so a single KG node cannot blow the chunk budget.
        if len(docstring) > _MAX_KG_SOURCE_CHARS:
            docstring = docstring[:_MAX_KG_SOURCE_CHARS] + "\n... [docstring truncated]"
        if len(source) > _MAX_KG_SOURCE_CHARS:
            source = source[:_MAX_KG_SOURCE_CHARS] + "\n... [source truncated]"
        lines: List[str] = [f"  node: {name}  [node_id={nid}, type={ntype}]"]
        if file_path:
            lines.append(f"  file_path: {file_path}")
        if docstring:
            lines.append("  docstring: |")
            for ln in docstring.splitlines():
                lines.append(f"    {ln}")
        if source:
            lines.append("  source: |")
            for ln in source.splitlines():
                lines.append(f"    {ln}")
        entries.append("\n".join(lines))
    if not entries:
        return ""
    body = "\n\n".join(entries)
    return (
        "\n\n## Additional Source Context for KG-Expanded Nodes\n"
        "The following nodes were identified by semantic search and lack pre-analysed\n"
        "context.  Their raw source code is provided for reference.\n\n" + body
    )


def _build_analysis_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    nodes_text: str,
    *,
    mode: str,
    chunk_id: int = 0,
    total_chunks: int = 1,
    has_fsm: bool = False,
    project_id: str = "",
) -> str:
    """Shared prompt builder for MAP-chunk (mode='map') and single-chunk (mode='single') analysis.

    Both modes share the nine sub-component field templates verbatim.  *mode* controls:
      - BACKGROUND and RELEVANT NODES section wording (partial-extraction vs complete-synthesis)
      - task instruction and overview sentence budget
      - absent-value sentinel ("none seen in this chunk" vs "N/A")

    *nodes_text* is the JSON-like list produced by :func:`_render_nodes_with_context`, where each
    entry already embeds its pre_analysed_context inline — no separate PRE-ANALYSED CONTEXT
    section is needed.  *has_fsm* signals at least one FSM is present so the diagram note fires.
    """
    is_map = mode == "map"
    absent = "none seen in this chunk" if is_map else "N/A"
    kw_str = ", ".join(f'"{k}"' for k in keywords)
    if has_fsm:
        reduce_note = (
            "  A REDUCE step will synthesise all chunks, so preserving the diagram here\n"
            "ensures it appears in the final output.\n"
            if is_map
            else "\n"
        )
        fsm_diagram_note = (
            "\nFSM DIAGRAM REQUIREMENT\n"
            "-----------------------\n"
            "This domain includes FSM node(s).  A Mermaid stateDiagram-v2 block is embedded in\n"
            "the pre_analysed_context of the FSM node(s) in the list above.  For each FSM you\n"
            "MUST copy its state_diagram block verbatim into the state_and_fsm_behavior field — do NOT\n"
            f"paraphrase, abbreviate, or omit it.\n"
            f"{reduce_note}"
        )
    else:
        fsm_diagram_note = ""

    # ---------- mode-specific text fragments ----------
    # Shared core: background sentence, source header body, and overview examples
    # are identical between MAP and SINGLE — only the chunk label and task verb differ.
    _bg_core = (
        f"Each entry in the list below is a register, interface (PORT/CONNECT), FSM, or event\n"
        f"related to the '{capability_name}' capability, with its pre-analysed context embedded\n"
        f'inline under the "pre_analysed_context" key.'
    )
    _src_body = (
        "Each entry shows the node name, node_id, type and its pre_analysed_context.\n"
        "Use the pre_analysed_context fields as the primary information source for each node."
    )
    _overview_examples = (
        "(e.g. two-stage timeout FSM, FIFO data path, write-protection lock, test-mode bypass,\n"
        "read-only ID), and any critical driver constraint (unlock sequence, ordering, interrupt latency)."
    )
    # Scope qualifier used in absent-value sentinels — identical meaning, different scope label.
    _sq = "in this chunk" if is_map else "in this capability domain"

    if is_map:
        background_body = (
            f"You are analysing chunk {chunk_id + 1} of {total_chunks} — a PARTIAL set of nodes.\n"
            f"{_bg_core}"
        )
        _header_title = f"RELEVANT NODES — chunk {chunk_id + 1} of {total_chunks}"
        source_header = f"{_header_title}\n{'-' * len(_header_title)}\n{_src_body}"
        task_instruction = (
            f"Extract the six fields below using ONLY the pre_analysed_context in each node entry.\n"
            f"Use actual register/field/signal/variable/method names from the code — never placeholders.\n"
            f'Write "{absent}" when a field has no evidence in this chunk\'s nodes.\n'
            # G: remove 'REDUCE will fix it' excuse; make completeness the model's sole responsibility.
            "You are the ONLY source of detail for the nodes in this chunk. "
            "Whatever you omit here will be lost — there is no downstream pass that can recover it."
        )
        overview_desc = (
            "2-3 sentences: what the nodes in this chunk model and how — "
            "name the Simics primitives used (register callbacks, FSM events, after-handlers, signal interface)."
        )
        reg_absent_line = f'\nWrite "{absent}" if no register pre_analysed_context is present in this chunk.'
        state_and_fsm_scope = "One block per FSM and one block per persistent state variable present in this chunk."
        out_scope = "One block per CONNECT node whose pre_analysed_context is present in this chunk."
        in_scope = "One block per PORT node whose pre_analysed_context is present in this chunk."
    else:
        background_body = _bg_core
        source_header = f"RELEVANT NODES\n--------------\n{_src_body}"
        task_instruction = (
            f"Generate a complete description of the '{capability_name}' capability for device '{device_name}'.\n"
            "Use the actual register/field/signal/variable/method names from the code throughout — never placeholders.\n"
            f'Populate all six fields below; write "{absent}" only when a sub-component is genuinely absent.'
        )
        overview_desc = (
            "3 sentences: (1) what behavior this Simics model already simulates — as implemented in code, "
            "not the full hardware spec; (2) how — which Simics primitives implement it "
            "(register callbacks, FSM events, after-handlers, signal interface); "
            "(3) which 2–3 source files are central to this implementation."
        )
        reg_absent_line = ""
        state_and_fsm_scope = "One block per finite-state machine (FSM) and one block per significant persistent state variable."
        out_scope = "One block per CONNECT node (output connection from this device to another device or bus)."
        in_scope = "One block per PORT node (input connection to this device from another device or bus.)."

    # Absent-value sentinels — unified via _sq (scope qualifier).
    state_and_fsm_absent = (
        f'Write "{absent}" if no FSM or persistent state variable is present {_sq}.'
    )
    # source_refs cites the node_id from pre_analysed_context.  Post-processing
    # in _analyse_domain resolves node_ids → file paths to build code_map
    # deterministically from device-storage, so the LLM never needs to emit paths.
    _src_ref_hint = "<node_id>"
    # code_map is filled by post-processing; the LLM emits N/A and we overwrite it.
    _code_map_note = (
        'Leave as "N/A" — code_map is resolved automatically from source_refs.'
    )

    evt_absent = f'Write "{absent}" if no event scheduling is present {_sq}.'
    out_absent = f'Write "{absent}" if no CONNECT / output interface connections are present {_sq}.'
    in_absent = (
        f'Write "{absent}" if no PORT / input interface connections are present {_sq}.'
    )

    # 4.2 — per-field length budget injected into the prompt so the model self-limits
    # before the provider truncates a long response mid-JSON.
    _field_tokens = (
        _PARTIAL_FIELD_MAX_TOKENS if is_map else _PARTIAL_FIELD_MAX_TOKENS * 2
    )
    _field_budget = (
        f"FIELD LENGTH BUDGET\n"
        f"-------------------\n"
        f"Each of the 6 output fields must not exceed {_field_tokens} tokens "
        f"(~{_field_tokens * 4} characters). If content would exceed this limit, keep "
        f"the most important entries and append "
        '"... [further entries omitted]" at the end of that field.'
    )

    # GROUNDING RULES — injected after BACKGROUND in both MAP and SINGLE mode.
    _grounding_rules = (
        "GROUNDING RULES\n"
        "---------------\n"
        "Describe ONLY what this Simics model's code does — not what the real hardware spec says.\n"
        "Use Simics vocabulary: saved attribute, after handler, event.post(), signal_raise/lower, write callback.\n"
        'If a register field has no DML callback, write "stored only — no Simics side-effect" for that field.\n'
        "Do NOT flag missing or incomplete simulation — describe only what IS implemented.\n"
        "Do NOT invent details absent from pre_analysed_context."
    )

    # POSITIVE-EVIDENCE FLOOR (C) — MAP mode only.
    # Strengthened: ban empty string too (not just the absent-sentinel), and make
    # the requirement quantitative so the model cannot silently omit whole fields.
    _evidence_floor = (
        (
            "\nPOSITIVE-EVIDENCE FLOOR\n"
            "-----------------------\n"
            "Count the typed entries in the node list above, then apply these MANDATORY rules:\n"
            "• register: entries present → register_effects MUST have one ### REGISTER: block per entry.\n"
            "  Empty string AND 'none seen in this chunk' are BOTH forbidden when register entries exist.\n"
            "• fsm: entries present → state_and_fsm_behavior MUST have one ### FSM: block per entry.\n"
            "  Empty string is forbidden.\n"
            "• event: entries present → event_scheduling MUST have one ### EVENT: block per entry.\n"
            "  Empty string is forbidden.\n"
            "• interface: [CONNECT (output)] entries present → interface_output MUST have one ### OUTPUT: block per entry.\n"
            "  Empty string is forbidden.\n"
            "• interface: [PORT (input)] entries present → interface_input MUST have one ### INPUT: block per entry.\n"
            "  Empty string is forbidden.\n"
            'If a chunk has ZERO typed entries of a particular kind, write "none seen in this chunk" for that field.\n'
            "Do NOT extract information from the 'Additional Source Context' section to fill implementation fields —\n"
            "that section is reference-only.\n"
        )
        if is_map
        else ""
    )

    # how_simulated: prose bridge — SINGLE/REDUCE only (MAP has partial context only).
    _how_simulated_section = (
        (
            "\nhow_simulated:\n"
            "1 paragraph (3-5 sentences): for each Simics primitive named in the overview, explain\n"
            "exactly how it implements this capability in the model. Use actual names from the code.\n"
            "Cross-reference the structured sections below where applicable, e.g.:\n"
            '  "Writes to sb_cr.HWRS_SEQ_CONTROL advance the sequencer (see Register Side-Effects);\n'
            "  the FSM reset_sequencer_fsm drives transitions via reset_sequencer_event\n"
            "  (see State & FSM Behavior); timeout phases are paced by infra_timer after-handlers\n"
            '  (see Event Scheduling)."\n'
            'Write "N/A" only if no Simics primitives are present.\n'
        )
        if not is_map
        else ""
    )

    # working_flow: temporal traces — SINGLE/REDUCE only.
    _working_flow_section = (
        (
            "\nworking_flow:\n"
            "Up to 3 named end-to-end flows showing how a stimulus chains through Simics primitives\n"
            "to a final observable. Pick flows a tester would want to exercise (entry, exit, retrigger,\n"
            "error path). Use actual register/field/event/method/port/connect names from the code.\n"
            "Every step must be backed by evidence in the other fields above.\n"
            "\n"
            "### FLOW: <hyphenated-name, e.g. cold-reset-entry, watchdog-timeout, suspend-exit>\n"
            "**Trigger**: <PORT signal_raise | register write | event expiry | platform reset>\n"
            "1. <step — which DML method/callback fires and what it does>\n"
            "2. \u2192 <next step>\n"
            "3. \u2192 <next step>\n"
            "**Result**: <final observable — output CONNECT asserted, register readable, event posted>\n"
            "\n"
            "Example:\n"
            "### FLOW: cold-reset-entry\n"
            "**Trigger**: global_reset_input.signal_raise() from upstream reset controller\n"
            "1. global_reset_input.on_change() calls reset_seq_fsm.hard_reset()\n"
            "2. \u2192 posts reset_sequencer_event (delay = infra_timer phase delay)\n"
            "3. \u2192 reset_sequencer_fsm_pass() advances sb_cr.HWRS_CMD_CURRENT_INDEX.Index_Address\n"
            "4. \u2192 drives c_pin_out_nac CONNECT outputs per phase\n"
            "5. \u2192 on final phase asserts s0_late_boot_done\n"
            "**Result**: s0_late_boot_done asserted; HWRS_CMD_CURRENT_INDEX readable by driver\n"
            "\n"
            'Write "N/A" if this capability has no temporal sequencing\n'
            "(e.g., pure read-only ID or static configuration with no callbacks).\n"
        )
        if not is_map
        else ""
    )

    return f"""\
DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}
DOMAIN KEYWORDS: {kw_str}

BACKGROUND
----------
{_SIMICS_BACKGROUND}
{background_body}

{_grounding_rules}
{fsm_diagram_note}
{source_header}

{nodes_text}

{task_instruction}
{_evidence_floor}
{_field_budget}

overview:
{overview_desc}
{_how_simulated_section}
{_working_flow_section}
register_effects:
One block per register entry in the node list above. Use the write_effect/read_effect from
pre_analysed_context — summarise in 1-2 sentences each; omit if not present.{reg_absent_line}

### REGISTER: <bank.reg_name>
**Write effect**: <summary from write_effect in pre_analysed_context — 1-2 sentences>
**Read effect**: <summary from read_effect, or "no side-effect">
**source_refs**: {_src_ref_hint}

Example (prose-context shape — matches how pre_analysed_context is structured):
### REGISTER: sb_cr.HWRS_SEQ_CONTROL
**Write effect**: writes advance the internal sequencer step counter and post
  reset_sequencer_event if the written value matches the expected sequence step;
  mismatched writes are silently ignored (lock mechanism)
**Read effect**: no side-effect
**source_refs**: wdog_node_1234

state_and_fsm_behavior:
{state_and_fsm_scope}
{state_and_fsm_absent}

### FSM: <fsm_name>
**States**: list every state; note entry/exit actions where defined
**Events / Triggers**: list event names and what posts them (register write, timer expiry,
  signal edge, port method call)
**Transitions**: source_state → event → target_state [+ entry actions or output signals driven]
**State Diagram** (Mermaid stateDiagram-v2, copied verbatim from pre_analysed_context):
```stateDiagram-v2
<copied exactly — do not paraphrase or abbreviate>
```
**source_refs**: {_src_ref_hint}

### STATE: <attribute / variable name>
**Storage**: saved attribute | local attribute | provisional | bank-level variable
**Models**: <what hardware state or condition this represents>
**Set by**: <method / event callback / register write / port call that changes it>
**Read by**: <FSM guards / register getters / event conditions / interface methods>
**source_refs**: {_src_ref_hint}

event_scheduling:
One block per scheduled event (Simics after handler, periodic device event, timed callback).
{evt_absent}

### EVENT: <event_name or after-handler description>
**Type**: periodic | one-shot | retriggerable-one-shot
**Schedule site**: <register write / FSM entry action / hardware reset / signal edge>
**Delay**: <exact formula — register fields, constants, clock ticks>
**Cancel site**: <register write / FSM exit / explicit cancel / device reset>
**Callback action**: signals driven, registers updated, FSM event posted, next event scheduled
**source_refs**: {_src_ref_hint}

Example:
Example (prose-context shape):
### EVENT: reset_sequencer_event
**Type**: one-shot (re-triggered per sequencer step)
**Schedule site**: entry into each reset sequencer FSM phase
**Delay**: derived from infra_timer phase delay constant
**Cancel site**: final sequencer phase or device reset
**Callback action**: advances sb_cr.HWRS_CMD_CURRENT_INDEX and drives c_pin_out_nac outputs per phase
**source_refs**: node_id_from_pre_analysed_context

interface_output:
{out_scope}
CONNECT nodes: this device holds a reference to a port on another device or bus and calls its
interface methods to deliver output stimuli (interrupt line, reset assertion, DMA request, etc.).
{out_absent}

### OUTPUT: <connect_name>  [interface=<type>]
**Signal / Protocol**: what this drives — summarise from interface feature in pre_analysed_context
**Assert condition**: condition that raises/calls the signal — from feature summary
**Deassert condition**: condition that lowers — from feature summary, or "N/A"
**Guarded by**: null-object check, FSM guard, enable flag — from feature summary
**source_refs**: {_src_ref_hint}

Example (prose-context shape):
### OUTPUT: nac_inf_iosfsb_rst_b  [interface=signal]
**Signal / Protocol**: asserts reset to NAC/IOSFSB components during deep warm reset
**Assert condition**: nac_side_rst_assertion() called during deep warm reset phase;
  only when is_primary_imh or is_ioh_with_cnic flag is set
**Deassert condition**: signal.signal_lower() called on reset exit; guarded by same flags
**Guarded by**: if (this.obj) null-check; is_primary_imh / is_ioh_with_cnic flags
**source_refs**: node_id_from_pre_analysed_context

interface_input:
{in_scope}
PORT nodes: another device or bus connects to this device's port and calls its interface methods
to deliver stimuli (reset assertion, bus transaction, clock edge, upstream signal, etc.).
{in_absent}

### INPUT: <port_name>  [interface=<type>]
**Implemented methods**: list of methods this port implements — from feature summary
**Stimulus**: what external event causes this call — from feature summary
**Hardware response**: register update, FSM event posted, output driven — from feature summary
**source_refs**: {_src_ref_hint}

Example (prose-context shape):
### INPUT: global_reset_input  [interface=signal]
**Implemented methods**: signal_raise, signal_lower
**Stimulus**: upstream reset controller asserts platform reset
**Hardware response**: on_change() fires, calls reset_seq_fsm.hard_reset(), posts reset_sequencer_event
**source_refs**: node_id_from_pre_analysed_context

code_map:
N/A
{_code_map_note}"""


def _map_chunk_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    chunk_id: int,
    total_chunks: int,
    nodes_text: str,
    has_fsm: bool = False,
) -> str:
    return _build_analysis_prompt(
        capability_name,
        device_name,
        keywords,
        nodes_text,
        mode="map",
        chunk_id=chunk_id,
        total_chunks=total_chunks,
        has_fsm=has_fsm,
    )


def _single_chunk_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    nodes_text: str,
    has_fsm: bool = False,
    project_id: str = "",
) -> str:
    return _build_analysis_prompt(
        capability_name,
        device_name,
        keywords,
        nodes_text,
        mode="single",
        has_fsm=has_fsm,
        project_id=project_id,
    )


def _truncate_field(text: str, max_tokens: int) -> str:
    """Truncate *text* to *max_tokens* tokens (char-heuristic) with a visible marker."""
    limit_chars = max_tokens * 4
    if len(text) <= limit_chars:
        return text
    keep = limit_chars - 30
    return text[:keep] + "... [truncated]"


def _truncate_partial(partial: Dict[str, Any], max_tokens: int) -> Dict[str, Any]:
    """Return a copy of *partial* with each text field capped at *max_tokens* tokens."""
    result = dict(partial)
    for field in (
        "overview",
        "register_effects",
        "state_and_fsm_behavior",
        "event_scheduling",
        "interface_output",
        "interface_input",
        # code_map is excluded — it is overwritten by post-processing
        # how_simulated and working_flow are not included in chunks_xml
        # so truncating them is unnecessary
    ):
        val = result.get(field)
        if isinstance(val, str):
            result[field] = _truncate_field(val, max_tokens)
    return result


def _reduce_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    total_chunks: int,
    partials: List[Dict[str, Any]],
) -> str:
    kw_str = ", ".join(f'"{k}"' for k in keywords)
    sorted_partials = sorted(partials, key=lambda x: x.get("chunk_id", 0))

    # Pre-filter: drop partials where ALL six semantic fields are empty / none-seen.
    # This shrinks the REDUCE context and avoids noise from irrelevant MAP chunks.
    _NONE_MARKERS: frozenset[str] = frozenset({"none seen in this chunk", "n/a", ""})
    _SEMANTIC_FIELDS = (
        "overview",
        "register_effects",
        "state_and_fsm_behavior",
        "event_scheduling",
        "interface_output",
        "interface_input",
    )

    def _is_empty_partial(p: Dict[str, Any]) -> bool:
        return all(
            (p.get(f) or "").strip().lower() in _NONE_MARKERS for f in _SEMANTIC_FIELDS
        )

    sorted_partials = [p for p in sorted_partials if not _is_empty_partial(p)]

    # Per-chunk XML blocks — code_map is intentionally excluded; it is built
    # deterministically from source_refs node_ids by post-processing in
    # _analyse_domain and injected into analysis_output.code_map after REDUCE.
    chunks_xml = ""
    for p in sorted_partials:
        cid = p.get("chunk_id", "?")
        overview = (p.get("overview") or "none seen in this chunk").strip()
        reg_eff = (p.get("register_effects") or "none seen in this chunk").strip()
        state_fsm = (
            p.get("state_and_fsm_behavior") or "none seen in this chunk"
        ).strip()
        evt_sched = (p.get("event_scheduling") or "none seen in this chunk").strip()
        iface_out = (p.get("interface_output") or "none seen in this chunk").strip()
        iface_in = (p.get("interface_input") or "none seen in this chunk").strip()
        chunks_xml += (
            f'\n<chunk id="{cid}">\n'
            f"<overview>{overview}</overview>\n"
            f"<register_effects>\n{reg_eff}\n</register_effects>\n"
            f"<state_and_fsm_behavior>\n{state_fsm}\n</state_and_fsm_behavior>\n"
            f"<event_scheduling>\n{evt_sched}\n</event_scheduling>\n"
            f"<interface_output>\n{iface_out}\n</interface_output>\n"
            f"<interface_input>\n{iface_in}\n</interface_input>\n"
            f"</chunk>\n"
        )

    return f"""\
DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}
DOMAIN KEYWORDS: {kw_str}

The '{capability_name}' capability was analysed across {total_chunks} code chunks.  Each chunk
produced partial findings across six sub-component fields.

PARTIAL ANALYSES
----------------
Each chunk is delimited by <chunk id="N"> ... </chunk> tags.  Sub-component blocks may contain
markdown (###, **, code fences) and occasionally garbled MAP output — prefer chunks whose
<overview> is coherent prose.
{chunks_xml}
GROUNDING RULES
---------------
Describe ONLY what this Simics model's code does — not what the real hardware spec says.
Use Simics vocabulary: saved attribute, after handler, event.post(), signal_raise/lower, write callback.
Do NOT flag missing or incomplete simulation — describe only what IS implemented.
Do NOT invent details not present in the chunks above.

MERGE RULES
-----------
- For each of the 5 implementation fields: if AT LEAST ONE chunk has a concrete ### block,
  emit that field with all concrete blocks merged (deduplicated by name, most complete version kept).
- Write "N/A" for a field ONLY when EVERY chunk shows "none seen in this chunk" for that field.
  Do NOT skip an entire field just because most chunks lacked evidence.
- FSM DIAGRAMS: copy any Mermaid stateDiagram-v2 block verbatim — do not paraphrase or abbreviate.
- WORKING FLOWS: synthesise 1–3 flows from the merged evidence. A flow step is only valid if
  it can be traced to a register_effects, state_and_fsm_behavior, event_scheduling, or
  interface_* entry in this synthesis. Do NOT invent steps not backed by those fields.
- Use actual names from the code — never placeholders.
- Do NOT output a code_map field — it is built automatically by post-processing.

NARRATIVE FIELDS ARE MANDATORY
------------------------------
The overview, how_simulated, and working_flow fields are NARRATIVE bridges, not
synthesised from chunk XML.  They MUST be produced from the cumulative evidence
even when individual impl fields are sparse:
• overview is ALWAYS required — 1 paragraph derived from the union of all chunks.
• how_simulated MUST be non-empty whenever overview is non-empty — it elaborates
  the Simics primitives named in overview.  Empty string is FORBIDDEN.
• working_flow MUST be non-empty whenever there is ANY evidence of temporal
  sequencing in the chunks (register writes, FSM transitions, events, signal
  raise/lower).  Write "N/A" only for genuinely stateless capabilities
  (pure read-only IDs, static configuration).  Empty string is FORBIDDEN.
If you cannot find direct chunk evidence for a flow step, still emit at least
one flow synthesised from the overview narrative.

overview:
3 sentences: (1) what behavior this Simics model already simulates — as implemented in code,
not the full hardware spec; (2) how — which Simics primitives implement it
(register callbacks, FSM events, after-handlers, signal interface);
(3) which 2–3 source files are central to this implementation.

how_simulated:
1 paragraph (3-5 sentences): for each Simics primitive named in the overview, explain exactly
how it implements this capability in the model. Use actual names from the code.
Cross-reference the structured sections below, e.g.:
  "Writes to sb_cr.HWRS_SEQ_CONTROL advance the sequencer (see Register Side-Effects);
  the FSM reset_sequencer_fsm drives transitions via reset_sequencer_event
  (see State & FSM Behavior); timeout phases are paced by infra_timer after-handlers
  (see Event Scheduling)."
Write "N/A" only if no Simics primitives are present.

working_flow:
Up to 3 named end-to-end flows showing how a stimulus chains through Simics primitives
to a final observable. Every step must be traceable to evidence in the other fields above.

### FLOW: <hyphenated-name, e.g. cold-reset-entry, watchdog-timeout, suspend-exit>
**Trigger**: <PORT signal_raise | register write | event expiry | platform reset>
1. <step — which DML method/callback fires and what it does>
2. → <next step>
3. → <next step>
**Result**: <final observable — CONNECT asserted, register readable, event posted>
Write "N/A" if this capability has no temporal sequencing.

register_effects:
Synthesised register side-effects across all chunks.  One ### REGISTER block per register
with hardware side-effects on write or read; omit trivial storage-only registers.

### REGISTER: <bank.reg_name>  [offset=0xHH, access=RW|RO|WO|RC, reset=0xHH]
**Fields**: bit[range] FieldName — semantics (encoding table if any)
**Write effect**: field-by-field — state changes, events posted, signals driven, counters reloaded,
  lock checks, silent-ignore, conditional paths
**Read effect**: clear-on-read bits, snapshot captures, latched values, no-side-effect reads
```
// <file_path>: <write | after_write | set | read | after_read method>
<critical DML lines — omit trivial accessors and boilerplate>
```

state_and_fsm_behavior:
Synthesised FSM diagrams and persistent state variables across all chunks.

### FSM: <name>
**States**: list every state; note entry/exit actions
**Events / Triggers**: list event names and what posts them
**Transitions**: source_state → event → target_state [+ entry actions or output signals]
**Unconditional handlers**: handlers that fire regardless of current state
**State Diagram** (copy verbatim from MAP chunks — do not paraphrase or abbreviate):
```stateDiagram-v2
<Mermaid block copied exactly>
```
```
// <file_path>: <state / event / transition method>
<critical DML lines>
```

### STATE: <attribute / variable name>
**Storage**: saved attribute | local attribute | provisional | bank-level variable
**Models**: <what hardware state this represents>
**Set by**: <method / event / register write / port call>
**Read by**: <FSM guards / getters / event conditions / interface methods>
```
// <file_path>: <declaration or key usage>
<critical DML lines>
```

event_scheduling:
Synthesised event scheduling across all chunks.  One ### EVENT block per scheduled event.

### EVENT: <event_name or after-handler description>
**Type**: periodic | one-shot | retriggerable-one-shot
**Schedule site**: <register write / FSM entry / reset / signal edge>
**Delay**: <exact formula — register fields, constants, clock ticks>
**Cancel site**: <register write / FSM exit / explicit cancel / device reset>
**Callback action**: signals driven, registers updated, next event posted, FSM event sent,
  state variable changed
```
// <file_path>: <event callback / after handler / schedule call site>
<critical DML lines>
```

interface_output:
Synthesised CONNECT nodes (output connections from this device to other devices or buses) across all chunks.

### OUTPUT: <connect_name>  [interface=<type>]
**Connected to**: target device or bus port
**Signal / Protocol**: what this drives
**Assert / Issue condition**: exact condition
**Deassert / Complete condition**: exact condition
**Signal timing**: level-held | self-clearing | pulse
**Guarded by**: null-object check, FSM-state guard, enable flag
```
// <file_path>: <method that calls the interface>
<critical DML lines>
```

interface_input:
Synthesised PORT nodes (input connections to this device from other devices or buses) across all chunks.

### INPUT: <port_name>  [interface=<type>]
**Connected from**: source device or bus
**Implemented methods**: list of methods
**Stimulus**: what external event triggers this call
**Hardware response**: register update, FSM event, state variable change, output signal
**Signal timing**: level-held | self-clearing | asserted-on-raise / deasserted-on-lower
```
// <file_path>: <implement block / port method body>
<critical DML lines>
```

code_map:
N/A
"""


# ---------------------------------------------------------------------------
# Structured output model for keyword categorisation
# ---------------------------------------------------------------------------


class KeywordDomains(BaseModel):
    """Structured output for the keyword categorisation step.

    Keys are hyphenated capability domain names; values are the lists of
    keywords assigned to each domain.
    """

    domains: Dict[str, List[str]]


class CapabilityAnalysisOutput(BaseModel):
    """Structured output for all capability analysis calls (MAP chunk, single-chunk, REDUCE).

    Six sub-component fields replace the former monolithic ``features`` field so that
    each simulation dimension of a Simics DML device is captured separately and can
    be surfaced individually in the stored capability spec.
    """

    # 1.1: default="" so a missing field is empty rather than a hard validation error;
    #      extra="ignore" tolerates stray keys the LLM sometimes emits (e.g. "notes").
    model_config = ConfigDict(extra="ignore")

    overview: str = ""
    how_simulated: str = (
        ""  # prose bridge: names each Simics primitive + cross-refs sections
    )
    working_flow: str = ""  # named end-to-end temporal traces (SINGLE/REDUCE only)
    register_effects: str = ""  # register read/write side-effects
    state_and_fsm_behavior: str = (
        ""  # FSM diagrams + persistent state variables (merged)
    )
    event_scheduling: str = ""  # Simics after-handlers / timed events
    interface_output: str = ""  # CONNECT nodes — output signals + timing
    interface_input: str = ""  # PORT nodes — incoming signals + timing
    code_map: str = ""  # post-processed, not LLM-populated


class NarrativeSynthesisOutput(BaseModel):
    """Focused output for the narrative-synthesis repair call.

    Used when the main analysis returns a populated ``overview`` but leaves
    ``how_simulated`` and/or ``working_flow`` empty (a common defensive failure
    mode where the model gives up on narrative fields once impl fields look sparse).
    A second targeted call is then issued with just the already-produced structured
    fields as context, asking only for these two narrative fields.
    """

    model_config = ConfigDict(extra="ignore")

    how_simulated: str = ""
    working_flow: str = ""


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeCapabilityInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name (case-insensitive partial match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "Re-generate the capability analysis only (assumes prerequisite analyses "
            "— register, interface, FSM, event — are already stored)."
        ),
    )
    refresh_all: bool = Field(
        default=False,
        description=(
            "Re-run the full pipeline from scratch: explore_simics_device, "
            "analyze_register_side_effect, analyze_interface, analyze_fsm, "
            "analyze_event, then capability analysis.  Takes precedence over refresh."
        ),
    )
    chunk_tokens: int = Field(
        default=_CHUNK_TOKENS,
        description=f"Token budget per LLM call before splitting into chunks (default {_CHUNK_TOKENS})",
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=f"Max parallel MAP chunk calls per gather() batch (default {_BATCH_SIZE})",
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeCapabilityTool:
    """Generate structured hardware capability descriptions from register analysis.

    Pipeline:
      Step 0 — verify capability_keywords are available (run register analysis if not)
      Step 1 — LLM categorises keywords into capability domains
      Step 2 — per-domain: gather seed + KG-expanded nodes, fetch details
      Step 3 — per-domain: MAP+REDUCE LLM description generation
      Step 4 — persist capabilities to device storage
    """

    name = "analyze_capability"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db = sql_db
        self.user_id = user_id

        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )
        (
            self._agent,
            self._single_agent,
            self._categorise_agent,
            self._narrative_agent,
        ) = self._build_agents(sql_db, user_id)

    def _build_agents(self, sql_db: Session, user_id: str):
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()

        model_name = (
            getattr(model, "model_name", None)
            or getattr(model, "name", None)
            or repr(model)
        )
        logger.info(
            f"AnalyzeCapabilityTool: using model {model_name!r} "
            f"(max_output_tokens={_LLM_MAX_OUTPUT_TOKENS})"
        )

        # 3.1 — Force tool-call structured output for maximum provider compatibility.
        # ToolOutput wraps the Pydantic model as a function-call / tool schema, which is
        # more reliably enforced by Anthropic and OpenAI than native JSON-mode output.
        # Falls back to native output_type when pydantic-ai version does not expose ToolOutput.
        try:
            from pydantic_ai.output import ToolOutput as _ToolOutput

            _analysis_output_type: Any = _ToolOutput(
                CapabilityAnalysisOutput, name="emit_capability"
            )
            logger.debug(
                "AnalyzeCapabilityTool: using ToolOutput (tool-call structured output)"
            )
        except (ImportError, TypeError, Exception):
            _analysis_output_type = CapabilityAnalysisOutput
            logger.debug(
                "AnalyzeCapabilityTool: ToolOutput unavailable, using native output_type"
            )

        # 4.1 — Explicit output-token cap prevents the provider from truncating a long
        # JSON response mid-object (which causes a downstream validation failure).
        from pydantic_ai.settings import ModelSettings

        _model_settings = ModelSettings(max_tokens=_LLM_MAX_OUTPUT_TOKENS)

        _analysis_instructions = (
            "You are an expert Simics DML hardware capability analyst with deep knowledge "
            "of hardware device architecture (timers, watchdogs, UARTs, DMA controllers, "
            "interrupt controllers, power management unit, GPIO, SPI, I2C, and similar IP blocks), "
            "register-level and interface-level hardware-software interaction, and Simics "
            "functional modelling. "
            "You understand Simics port/connect interface communication: a PORT node exposes "
            "Simics interface functions (input endpoint) via `implement` method bodies, and "
            "a CONNECT node calls interface functions on a connected external object (output "
            "endpoint) to drive signals such as IRQ lines, reset signals, or DMA requests. "
            "You produce clear, accurate, hardware-specification-level descriptions that enable "
            "a software engineer to fully understand what hardware behaviour is simulated and "
            "how to program the device — covering both register interactions and the "
            "input/output interface signals the device exchanges with the rest of the platform. "
            "Always use the actual register names, field names, signal names, port names, "
            "connect names, and constant values found in the source code \u2014 never invent "
            "or substitute placeholder names."
        )

        # Agent for MAP chunks and REDUCE — no tools, deterministic structured output.
        # 1.3: retries=1 / output_retries=1 so the Agent does not retry internally;
        #      the outer _call_llm loop provides _MAX_LLM_RETRIES attempts instead.
        #      Previously retries=3 × output_retries=3 = 9 attempts per outer call.
        analysis_agent = Agent(
            model=model,
            output_type=_analysis_output_type,
            instructions=_analysis_instructions,
            retries=1,
            output_retries=0,
            model_settings=_model_settings,
        )

        # Agent for single-chunk analysis.
        single_agent = Agent(
            model=model,
            output_type=_analysis_output_type,
            instructions=_analysis_instructions,
            retries=1,
            output_retries=0,
            model_settings=_model_settings,
        )

        # Dedicated agent for keyword categorisation.
        # Uses plain str output so pydantic-ai imposes no schema enforcement;
        # _run_batch parses the JSON manually (same strategy as _repair_llm_output).
        # This avoids UnexpectedModelBehavior caused by ToolOutput tool-call format
        # mismatch (model returns inline JSON, not a tool-call invocation).
        # output_retries=0: str output always validates — output retries are
        # pointless and their retry-path can trigger an IndexError in some
        # pydantic-ai versions when the model returns an empty response.
        # model_settings: an explicit max_tokens cap (same as the analysis agents)
        # keeps the echoed-keyword JSON from being truncated into an empty /
        # text-less completion, which is the trigger for the IndexError above.
        categorise_agent = Agent(
            model=model,
            output_type=str,
            instructions=(
                "You are a hardware architecture analyst. "
                "When given a list of capability keywords for a DML device, group them into "
                "named capability domains. "
                "Return ONLY valid JSON — no explanation, no markdown fences."
            ),
            retries=1,
            output_retries=0,
            model_settings=_model_settings,
        )

        # Dedicated agent for narrative-field synthesis (how_simulated + working_flow).
        # Triggered when the main analysis returns a populated overview but leaves these
        # two fields empty.  Uses a focused 2-field output type for reliable JSON.
        try:
            from pydantic_ai.output import ToolOutput as _ToolOutput2

            _narrative_output_type: Any = _ToolOutput2(
                NarrativeSynthesisOutput, name="emit_narrative"
            )
        except (ImportError, TypeError, Exception):
            _narrative_output_type = NarrativeSynthesisOutput
        narrative_agent = Agent(
            model=model,
            output_type=_narrative_output_type,
            instructions=_analysis_instructions,
            retries=1,
            output_retries=0,
            model_settings=_model_settings,
        )

        return analysis_agent, single_agent, categorise_agent, narrative_agent

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def arun(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        refresh_all: bool = False,
        chunk_tokens: int = _CHUNK_TOKENS,
        batch_size: int = _BATCH_SIZE,
    ) -> Dict[str, Any]:
        refresh = refresh_all or refresh  # global override or per-call refresh
        logger.info(
            f"AnalyzeCapabilityTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh} refresh_all={refresh_all} "
            f"chunk_tokens={chunk_tokens} batch_size={batch_size}"
        )

        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.CAPABILITY_ANALYSIS)
        try:
            # Guard: refuse to start a second concurrent run.
            if not refresh and step_status == StepStatus.PROCESSING:
                logger.info(
                    f"AnalyzeCapabilityTool: capability analysis already in progress "
                    f"for device='{device_name}'"
                )
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "cached": False,
                    "status": StepStatus.PROCESSING,
                    "message": "Capability analysis is already in progress. Please check result later.",
                }

            # Fast path: capabilities already exist and neither refresh flag is set
            if not refresh and step_status == StepStatus.READY:
                existing = storage.get_capabilities()
                cap_names = [list(c.keys())[0] for c in existing if isinstance(c, dict)]
                logger.info(
                    f"AnalyzeCapabilityTool: returning cached capabilities "
                    f"({len(existing)} domains) for device='{device_name}'"
                )
                # Return compact summary only — full spec text is persisted in
                # storage and must not be echoed back into conversation history.
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_capabilities": len(existing),
                    "capability_names": cap_names,
                    "cached": True,
                    "status": StepStatus.READY,
                    "message": "Capabilities are cached and ready. Set refresh=True to re-run analysis.",
                }

            # Step 0 — run prerequisite analyses.
            #
            # refresh_all=True  → re-run explore + all four sub-analyses from scratch
            # refresh=True      → skip prerequisites (assume they are up-to-date); only
            #                     redo the capability categorisation/description pass
            # neither flag      → run prerequisites only when keywords are missing
            if refresh_all or not storage.is_capability_keywords_ready():
                from app.modules.intelligence.tools.simics_device_tools.explore_simics_device_tool import (
                    ExploreSimicsDeviceTool,
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool import (
                    AnalyzeRegisterSideEffectTool,
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_interface_tool import (
                    AnalyzeInterfaceTool,
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_fsm_tool import (
                    AnalyzeFsmTool,
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_event_tool import (
                    AnalyzeEventTool,
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_attribute_tool import (
                    AnalyzeAttributeTool,
                )

                logger.info(
                    f"AnalyzeCapabilityTool: refresh_all — re-running full pipeline for '{device_name}'"
                )
                if refresh_all:
                    await ExploreSimicsDeviceTool(self.sql_db, self.user_id).arun(
                        project_id=project_id,
                        device_name=device_name,
                        refresh=True,
                    )
                await AnalyzeRegisterSideEffectTool(self.sql_db, self.user_id).arun(
                    project_id=project_id, device_name=device_name, refresh=refresh_all
                )
                await AnalyzeInterfaceTool(self.sql_db, self.user_id).arun(
                    project_id=project_id, device_name=device_name, refresh=refresh_all
                )
                await AnalyzeFsmTool(self.sql_db, self.user_id).arun(
                    project_id=project_id, device_name=device_name, refresh=refresh_all
                )
                await AnalyzeEventTool(self.sql_db, self.user_id).arun(
                    project_id=project_id, device_name=device_name, refresh=refresh_all
                )
                await AnalyzeAttributeTool(self.sql_db, self.user_id).arun(
                    project_id=project_id, device_name=device_name, refresh=refresh_all
                )
                # Reload from disk to pick up all data written by the sub-analysis tools
                # above (each tool creates its own storage instance and saves independently).
                # Do NOT save before reloading — the current in-memory state is the stale
                # snapshot loaded at the top of this function and would overwrite the
                # sub-analysis results.
                storage.reload()
                storage.set_step_status(
                    PipelineStep.CAPABILITY_ANALYSIS, StepStatus.NOT_READY
                )

            if not storage.is_capability_keywords_ready():
                return {
                    "error": f"Capability keywords is not ready for device '{device_name}' after analysis."
                }

            # Step 0 - clear existing capabilities if refresh is requested (but keep keywords and prerequisites)
            storage.clear_capabilities()
            logger.info(
                f"AnalyzeCapabilityTool: refresh requested — cleared existing capabilities for '{device_name}'"
            )
            storage.save()
            keyword_map = storage.get_capability_keywords()

            all_keywords = list(keyword_map.keys())
            logger.info(
                f"AnalyzeCapabilityTool: {len(all_keywords)} capability keywords for '{device_name}' "
            )

            # Mark pipeline as in-flight
            storage.set_step_status(
                PipelineStep.CAPABILITY_ANALYSIS, StepStatus.PROCESSING
            )

            # Step 1 — categorise keywords into domains
            domains: Dict[str, List[str]] = await self._categorise_keywords(
                device_name=device_name,
                keywords=all_keywords,
            )
            if not domains:
                storage.set_step_status(
                    PipelineStep.CAPABILITY_ANALYSIS, StepStatus.FAILED
                )
                storage.save()
                return {
                    "error": (
                        f"Keyword categorisation failed for device '{device_name}': "
                        "all LLM batch calls returned empty or invalid responses. "
                        "Check logs for the actual LLM error; if CAPABILITY_DEBUG_EN is set, "
                        "inspect POTPIE_LLM_DEBUG_DIR for the prompt and raw response."
                    )
                }
            logger.info(
                f"AnalyzeCapabilityTool: {len(domains)} domains: {list(domains.keys())}"
            )

            # Build per-type analysis lookups so _analyse_domain can inject
            # pre-analysed context (FSM diagrams, register side-effects, interface
            # feature descriptions, and event analyses) into LLM prompts for each
            # capability domain.

            # FSM: only successfully analysed entries (no "error" key)
            fsm_analyses_by_id: Dict[str, Dict[str, Any]] = {
                ana["node_id"]: ana
                for ana in storage.get_fsm_analyses()
                if "error" not in ana and ana.get("node_id")
            }

            # Registers: only entries with completed analysis (status=done, has effects)
            register_analyses_by_id: Dict[str, Dict[str, Any]] = {
                nid: rec
                for nid, rec in storage.all_registers().items()
                if rec.get("status") == "done"
                and (rec.get("write_effect") or rec.get("read_effect"))
            }

            # Interfaces: only entries with completed analysis (status=done, has feature)
            interface_analyses_by_id: Dict[str, Dict[str, Any]] = {
                nid: rec
                for nid, rec in storage.all_interfaces().items()
                if rec.get("status") == "done" and rec.get("feature")
            }

            # Events: only entries with completed analysis (status=done, has feature)
            event_analyses_by_id: Dict[str, Dict[str, Any]] = {
                nid: rec
                for nid, rec in storage.all_events().items()
                if rec.get("status") == FsmStatus.DONE and rec.get("feature")
            }

            # Attributes: only entries with completed analysis (status=done, has feature)
            attribute_analyses_by_id: Dict[str, Dict[str, Any]] = {
                nid: rec
                for nid, rec in storage.all_attributes().items()
                if rec.get("status") == "done" and rec.get("feature")
            }

            logger.info(
                f"AnalyzeCapabilityTool: context lookups built — "
                f"{len(fsm_analyses_by_id)} FSMs, "
                f"{len(register_analyses_by_id)} registers, "
                f"{len(interface_analyses_by_id)} interfaces, "
                f"{len(event_analyses_by_id)} events, "
                f"{len(attribute_analyses_by_id)} attributes"
            )

            # Step 2+3 — analyse each domain in parallel
            domain_results: List[Dict[str, Any]] = await asyncio.gather(
                *[
                    self._analyse_domain(
                        project_id=project_id,
                        device_name=device_name,
                        capability_name=cap_name,
                        domain_keywords=kws,
                        keyword_map=keyword_map,
                        chunk_tokens=chunk_tokens,
                        batch_size=batch_size,
                        fsm_analyses_by_id=fsm_analyses_by_id,
                        register_analyses_by_id=register_analyses_by_id,
                        interface_analyses_by_id=interface_analyses_by_id,
                        event_analyses_by_id=event_analyses_by_id,
                        attribute_analyses_by_id=attribute_analyses_by_id,
                    )
                    for cap_name, kws in domains.items()
                ],
                return_exceptions=False,
            )

            # Step 4 — persist
            capabilities = [r for r in domain_results if "error" not in r]

            storage.set_capabilities(capabilities)
            storage.set_step_status(PipelineStep.CAPABILITY_ANALYSIS, StepStatus.READY)
            storage.save()

            cap_names = [list(c.keys())[0] for c in capabilities if isinstance(c, dict)]
            logger.info(
                f"AnalyzeCapabilityTool: finished — {len(capabilities)} capabilities "
                f"saved for device='{device_name}'"
            )

            # Return compact summary only — full spec text (Overview, Features,
            # Signal Behavior, Code Map) is already persisted to storage and must
            # not be included here: it can push the tool-result back into the LLM
            # prompt well above the model's context limit.
            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_capabilities": len(capabilities),
                "capability_names": cap_names,
                "cached": False,
                "status": StepStatus.READY,
                "message": "Capability analysis completed successfully.",
            }

        except Exception as exc:
            logger.exception(
                f"AnalyzeCapabilityTool: unexpected error for device='{device_name}': {exc}"
            )
            # Reset status so a subsequent call can retry
            try:
                storage.set_step_status(
                    PipelineStep.CAPABILITY_ANALYSIS, StepStatus.FAILED
                )
                storage.save()
            except Exception:
                pass
            return {"error": str(exc)}

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        refresh_all: bool = False,
        chunk_tokens: int = _CHUNK_TOKENS,
        batch_size: int = _BATCH_SIZE,
    ) -> Dict[str, Any]:
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
            refresh_all=refresh_all,
            chunk_tokens=chunk_tokens,
            batch_size=batch_size,
        )
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                import concurrent.futures

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    return pool.submit(asyncio.run, coro).result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)

    # ------------------------------------------------------------------
    # Step 1 — keyword categorisation
    # ------------------------------------------------------------------

    async def _categorise_keywords(
        self,
        device_name: str,
        keywords: List[str],
    ) -> Dict[str, List[str]]:
        """Ask the LLM to group keywords into capability domain buckets.

        When the keyword list for a single categorisation call would exceed
        ``_CATEGORISE_KW_TOKEN_BUDGET`` tokens, keywords are sorted alphabetically
        and split at token boundaries so that prefix-sharing keywords
        (e.g. all ``power-*`` or ``interrupt-*``) stay together in the same
        batch.  Each batch is categorised independently; the resulting domain
        maps are merged by appending keyword lists for same-named domains.
        """
        sorted_keywords = sorted(keywords)

        # Build token-bounded batches by accumulating keyword bullet items.
        # Each item is rendered as "  - {kw}\n" — matching _categorise_prompt.
        batches: List[List[str]] = []
        current_batch: List[str] = []
        current_tokens = 0
        for kw in sorted_keywords:
            kw_tokens = _estimate_tokens(f"  - {kw}\n")
            if (
                current_batch
                and current_tokens + kw_tokens > _CATEGORISE_KW_TOKEN_BUDGET
            ):
                batches.append(current_batch)
                current_batch = [kw]
                current_tokens = kw_tokens
            else:
                current_batch.append(kw)
                current_tokens += kw_tokens
        if current_batch:
            batches.append(current_batch)

        last_batch_exc: List[Exception] = []

        async def _run_batch(batch: List[str]) -> Dict[str, List[str]]:
            prompt = _categorise_prompt(device_name, batch)
            # The prompt renders keywords as "[i] keyword" over sorted(batch) and
            # asks the model to return integer indices.  Rebuild the identical
            # sorted list here so returned indices map back to keyword strings.
            indexed_kws = sorted(batch)

            _dbg_seq = next(_llm_call_counter) if _LLM_DEBUG_ENABLED else -1
            raw_text: str = ""
            try:
                result = await self._categorise_agent.run(prompt)
                if not result:
                    logger.warning(f"Raw categorise response: {result!r}")
                raw_text = result.output
                # Always dump prompt when debug is enabled so failures are diagnosable.
                if _LLM_DEBUG_ENABLED:
                    _dump_llm_call(_dbg_seq, prompt, raw_text)
                # Parse JSON manually — robust against markdown fences and preamble.
                cleaned = (
                    re.sub(r"```(?:json)?\s*", "", raw_text).strip().rstrip("`").strip()
                )
                start = cleaned.find("{")
                end = cleaned.rfind("}") + 1
                if start == -1 or end == 0:
                    logger.warning(
                        f"AnalyzeCapabilityTool: no JSON object found in categorise response: {cleaned[:300]!r}"
                    )
                    raise ValueError(
                        f"No JSON object in categorise response: {cleaned[:300]!r}"
                    )
                parsed = json.loads(cleaned[start:end])
                # Accept both {"domains": {...}} and bare {...} shapes.
                domains_raw = (
                    parsed.get("domains", parsed)
                    if isinstance(parsed, dict)
                    else parsed
                )
                if not isinstance(domains_raw, dict):
                    logger.warning(
                        f"AnalyzeCapabilityTool: categorise response is not a JSON object: {type(domains_raw).__name__}"
                    )
                    logger.warning(f"Raw categorise response: {raw_text!r}")
                    raise ValueError(
                        f"categorise response is not a JSON object: {type(domains_raw).__name__}"
                    )
                # Map returned indices → keyword strings.  Tolerate values that are
                # ints, numeric strings, or (for backward compatibility) the keyword
                # text itself.  Out-of-range / unrecognised entries are skipped.
                kw_by_text = {kw: kw for kw in indexed_kws}
                result_map: Dict[str, List[str]] = {}
                for domain, members in domains_raw.items():
                    if not isinstance(members, list):
                        continue
                    resolved: List[str] = []
                    for m in members:
                        idx: Optional[int] = None
                        if isinstance(m, bool):
                            continue
                        if isinstance(m, int):
                            idx = m
                        elif isinstance(m, str) and m.strip().lstrip("-").isdigit():
                            idx = int(m.strip())
                        elif isinstance(m, str) and m in kw_by_text:
                            resolved.append(m)
                            continue
                        if idx is not None and 0 <= idx < len(indexed_kws):
                            resolved.append(indexed_kws[idx])
                    if resolved:
                        result_map[str(domain)] = resolved
                return result_map
            except Exception as exc:
                last_batch_exc.append(exc)
                if _LLM_DEBUG_ENABLED:
                    raw_resp = _extract_raw_response(exc)
                    _dump_llm_call(_dbg_seq, prompt, f"ERROR: {exc!r}\n\n{raw_resp}")
                logger.warning(
                    f"AnalyzeCapabilityTool: keyword categorisation batch failed ({exc!r}); "
                    f"skipping batch.",
                    exc_info=True,
                )
                return {}

        batch_results = await asyncio.gather(*[_run_batch(b) for b in batches])

        # Merge: same domain name → concatenate keyword lists
        merged: Dict[str, List[str]] = {}
        for batch_domains in batch_results:
            for domain, kws in batch_domains.items():
                if domain in merged:
                    merged[domain].extend(kws)
                else:
                    merged[domain] = list(kws)

        if not merged:
            last_exc = last_batch_exc[-1] if last_batch_exc else None
            logger.warning(
                f"AnalyzeCapabilityTool: all {len(batches)} keyword categorisation "
                f"batch(es) failed for device '{device_name}' "
                f"(last error: {last_exc!r}). "
            )
        return merged

    # ------------------------------------------------------------------
    # Step 2+3 — domain analysis
    # ------------------------------------------------------------------

    async def _analyse_domain(
        self,
        project_id: str,
        device_name: str,
        capability_name: str,
        domain_keywords: List[str],
        keyword_map: Dict[str, Any],
        chunk_tokens: int,
        batch_size: int = _BATCH_SIZE,
        fsm_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
        register_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
        interface_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
        event_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
        attribute_analyses_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Produce one capability entry for *capability_name*.

        Collects node references (name, node_id, type) from keyword_map and
        KG vector search, then injects the pre-analysed context (register
        side-effects, interface features, FSM diagrams, event analyses) for
        each node into LLM prompts so the model can produce precise,
        hardware-grounded capability descriptions.
        """
        try:
            # 2a — collect node references (name, node_id, type) from keyword_map
            nodes_by_id: Dict[str, Dict[str, str]] = {}
            for kw in domain_keywords:
                for ref in keyword_map.get(kw, []):
                    nid = ref.get("node_id", "")
                    if nid and nid not in nodes_by_id:
                        nodes_by_id[nid] = {
                            "node_id": nid,
                            "name": ref.get("name", ""),
                            "type": ref.get("type", ""),
                        }

            # 2b — KG embedding search for additional nodes (name, node_id, type)
            # kg_node_refs: List[Dict[str, str]] = await self._kg_search_node_ids(
            #     project_id=project_id,
            #     queries=domain_keywords,
            # )
            kg_node_refs: List[Dict[str, str]] = []

            seed_ids = set(nodes_by_id.keys())
            kg_extra = [r for r in kg_node_refs if r["node_id"] not in seed_ids]

            # 2c — fetch docstring/source/file_path for ALL KG candidates BEFORE budgeting,
            # so each candidate's contribution can be measured precisely.  Seed nodes do not
            # need a fetch — their pre-analysed context is already supplied by the per-type
            # analysis lookups (register/interface/FSM/event).
            kg_fetched_by_id: Dict[str, Dict[str, Any]] = {}
            if kg_extra:
                _kg_fetched = await self._fetch_nodes(
                    project_id, [r["node_id"] for r in kg_extra]
                )
                kg_fetched_by_id = {n["node_id"]: n for n in _kg_fetched}

            # 2d — compute the static prompt shell cost (measured, not estimated).
            # We use the larger of map-mode vs single-mode shell so neither path overflows.
            has_fsm_global = bool(
                fsm_analyses_by_id
                and any(nid in fsm_analyses_by_id for nid in nodes_by_id)
            )
            shell_map = _build_analysis_prompt(
                capability_name,
                device_name,
                domain_keywords,
                "",
                mode="map",
                chunk_id=0,
                total_chunks=2,
                has_fsm=has_fsm_global,
            )
            shell_single = _build_analysis_prompt(
                capability_name,
                device_name,
                domain_keywords,
                "",
                mode="single",
                has_fsm=has_fsm_global,
                project_id=project_id,
            )
            shell_tokens = max(
                _estimate_tokens(shell_map), _estimate_tokens(shell_single)
            )
            # E: typed nodes (register/interface/event/FSM) carry verbose prose context
            # (~600 chars each after the cap).  Halving chunk capacity forces more but
            # smaller chunks so each call gets a sane output-token budget.
            typed_node_count = sum(
                1
                for nid in nodes_by_id
                if (
                    (register_analyses_by_id and nid in register_analyses_by_id)
                    or (interface_analyses_by_id and nid in interface_analyses_by_id)
                    or (event_analyses_by_id and nid in event_analyses_by_id)
                    or (fsm_analyses_by_id and nid in fsm_analyses_by_id)
                    or (attribute_analyses_by_id and nid in attribute_analyses_by_id)
                )
            )
            # When more than half the seed nodes carry typed context, tighten the budget
            # to keep each chunk within ~8K total tokens (prompt + expected response).
            _typed_heavy = typed_node_count > max(1, len(nodes_by_id) // 2)
            _effective_chunk_capacity = (
                max(1, (chunk_tokens - shell_tokens) // 2)
                if _typed_heavy
                else max(1, chunk_tokens - shell_tokens)
            )
            per_chunk_capacity = _effective_chunk_capacity
            total_token_budget = _MAX_CHUNKS_PER_DOMAIN * per_chunk_capacity
            if _typed_heavy:
                logger.debug(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' is typed-heavy "
                    f"({typed_node_count}/{len(nodes_by_id)} typed nodes) — halving "
                    f"per_chunk_capacity to {per_chunk_capacity}"
                )

            def _measure_node_cost(node: Dict[str, Any]) -> int:
                """Tokens this node contributes to a prompt (rendered entry + KG extras)."""
                single_text, _ = _render_nodes_with_context(
                    [node],
                    fsm_analyses_by_id,
                    register_analyses_by_id,
                    interface_analyses_by_id,
                    event_analyses_by_id,
                    attribute_analyses_by_id,
                )
                kg_extra_text = _render_kg_extra_details([node], kg_fetched_by_id)
                return _estimate_tokens(single_text + kg_extra_text)

            # --- Priority sort of seed nodes -------------------------------------------
            # Nodes with pre-analysed context (register/interface/event/FSM analyses)
            # carry unique hardware semantics and MUST appear in earlier chunks so the
            # LLM sees them even when the domain produces many MAP chunks.
            # Nodes without pre-analysed context (e.g., raw KG seeds that happened to
            # be referenced by a keyword but whose analysis failed) are deprioritised.
            #
            # Within the interface-node group, cap per-type-per-domain count to avoid
            # dozens of structurally-identical CONNECT "reset-output" nodes crowding
            # out the few critical register/event/FSM nodes.
            _MAX_IFACE_NODES_PER_TYPE: int = (
                8  # max CONNECT or PORT nodes kept per domain
            )

            def _has_analysed_context(node: Dict[str, Any]) -> bool:
                nid = node.get("node_id", "")
                return bool(
                    (register_analyses_by_id and nid in register_analyses_by_id)
                    or (interface_analyses_by_id and nid in interface_analyses_by_id)
                    or (event_analyses_by_id and nid in event_analyses_by_id)
                    or (fsm_analyses_by_id and nid in fsm_analyses_by_id)
                    or (attribute_analyses_by_id and nid in attribute_analyses_by_id)
                )

            # Sort: pre-analysed first (registers > FSMs > events > interfaces), then rest.
            _TYPE_PRIORITY = {
                "register": 0,
                "fsm": 1,
                "event": 2,
                "connect": 3,
                "port": 4,
                "attribute": 5,
            }

            def _seed_sort_key(node: Dict[str, Any]) -> tuple:
                has_ctx = not _has_analysed_context(
                    node
                )  # False (0) = has context → first
                ntype = node.get("type", "")
                return (has_ctx, _TYPE_PRIORITY.get(ntype, 9))

            sorted_seed_nodes = sorted(nodes_by_id.values(), key=_seed_sort_key)

            # Cap same-kind (connect/port) interface nodes to _MAX_IFACE_NODES_PER_TYPE.
            # Nodes with pre-analysed context are always kept; only bare interface stubs
            # (no feature analysis) are subject to the cap.
            iface_counts: Dict[str, int] = {"connect": 0, "port": 0}
            capped_seed_nodes: List[Dict[str, Any]] = []
            for node in sorted_seed_nodes:
                ntype = node.get("type", "")
                if ntype in iface_counts and not _has_analysed_context(node):
                    if iface_counts[ntype] >= _MAX_IFACE_NODES_PER_TYPE:
                        continue
                    iface_counts[ntype] += 1
                capped_seed_nodes.append(node)

            dropped_iface = len(nodes_by_id) - len(capped_seed_nodes)
            if dropped_iface:
                logger.info(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' — "
                    f"capped bare interface nodes: dropped {dropped_iface} "
                    f"(connect cap={iface_counts['connect']}, port cap={iface_counts['port']})"
                )
            # -------------------------------------------------------------------------

            context_tokens_by_id: Dict[str, int] = {}
            nodes: List[Dict[str, Any]] = []
            running_tokens = 0
            for node in capped_seed_nodes:
                nid = node.get("node_id", "")
                cost = _measure_node_cost(node)
                context_tokens_by_id[nid] = max(0, cost - _node_tokens(node))
                nodes.append(node)
                running_tokens += cost

            kg_added: List[str] = []
            kg_dropped = 0
            for ref in kg_extra:
                nid = ref["node_id"]
                candidate = {
                    "node_id": nid,
                    "name": ref.get("name", ""),
                    "type": ref.get("type", ""),
                }
                cost = _measure_node_cost(candidate)
                if running_tokens + cost > total_token_budget:
                    kg_dropped += 1
                    continue
                nodes_by_id[nid] = candidate
                nodes.append(candidate)
                context_tokens_by_id[nid] = max(0, cost - _node_tokens(candidate))
                running_tokens += cost
                kg_added.append(nid)

            total_kg = len(kg_node_refs)
            total_nodes = len(nodes)
            if kg_dropped:
                logger.info(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' — "
                    f"{len(seed_ids)} seed + {total_kg} KG → {total_nodes} nodes "
                    f"(dropped {kg_dropped} KG nodes; token budget {total_token_budget} "
                    f"for ≤{_MAX_CHUNKS_PER_DOMAIN} chunks at {per_chunk_capacity}/chunk)"
                )
            else:
                logger.info(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' — "
                    f"{len(seed_ids)} seed + {total_kg} KG = {total_nodes} nodes "
                    f"(running={running_tokens} / budget={total_token_budget} tokens)"
                )

            if not nodes:
                return {
                    capability_name: {
                        "spec": f"No nodes found for capability domain '{capability_name}'.",
                        "nodes": [],
                    }
                }

            # 2e — chunk nodes using the precise per-node and shell measurements above.
            # _chunk_nodes uses (base + ctx_by_id) per node, where base = _node_tokens.
            chunks = _chunk_nodes(
                nodes,
                per_chunk_capacity,
                context_tokens_by_id=context_tokens_by_id,
            )
            total_chunks = len(chunks)

            # Safety net: re-measure each assembled prompt and log a warning if
            # any chunk exceeds chunk_tokens.  With the precise per-node and shell
            # measurements above this should never fire — the warning is here to
            # surface model-template drift or upstream changes that would otherwise
            # silently push a chunk into context-window overflow.
            for i, chunk in enumerate(chunks):
                _nt, _hf = _render_nodes_with_context(
                    chunk,
                    fsm_analyses_by_id,
                    register_analyses_by_id,
                    interface_analyses_by_id,
                    event_analyses_by_id,
                    attribute_analyses_by_id,
                )
                _nt += _render_kg_extra_details(chunk, kg_fetched_by_id)
                if total_chunks == 1:
                    _p = _single_chunk_prompt(
                        capability_name,
                        device_name,
                        domain_keywords,
                        _nt,
                        has_fsm=_hf,
                        project_id=project_id,
                    )
                else:
                    _p = _map_chunk_prompt(
                        capability_name,
                        device_name,
                        domain_keywords,
                        chunk_id=i,
                        total_chunks=total_chunks,
                        nodes_text=_nt,
                        has_fsm=_hf,
                    )
                _pt = _estimate_tokens(_p)
                if _pt > chunk_tokens:
                    logger.warning(
                        f"AnalyzeCapabilityTool: domain '{capability_name}' chunk "
                        f"{i + 1}/{total_chunks} measured at {_pt} tokens, exceeds "
                        f"chunk_tokens={chunk_tokens} (shell={shell_tokens}, "
                        f"nodes={len(chunk)}); the LLM call may fail with context overflow."
                    )

            # 3b/3c — MAP + optional REDUCE
            if total_chunks == 1:
                nodes_text, has_fsm = _render_nodes_with_context(
                    chunks[0],
                    fsm_analyses_by_id,
                    register_analyses_by_id,
                    interface_analyses_by_id,
                    event_analyses_by_id,
                    attribute_analyses_by_id,
                )
                nodes_text += _render_kg_extra_details(chunks[0], kg_fetched_by_id)
                prompt = _single_chunk_prompt(
                    capability_name,
                    device_name,
                    domain_keywords,
                    nodes_text,
                    has_fsm=has_fsm,
                    project_id=project_id,
                )
                analysis_output = await self._call_llm(prompt, agent=self._single_agent)
            else:
                logger.debug(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' needs "
                    f"{total_chunks} chunks (MAP+REDUCE)"
                )
                map_outputs: List[CapabilityAnalysisOutput] = []
                for _batch_start in range(0, total_chunks, batch_size):
                    _batch = list(enumerate(chunks))[
                        _batch_start : _batch_start + batch_size
                    ]
                    _map_tasks = []
                    for i, chunk in _batch:
                        _nt, _hf = _render_nodes_with_context(
                            chunk,
                            fsm_analyses_by_id,
                            register_analyses_by_id,
                            interface_analyses_by_id,
                            event_analyses_by_id,
                            attribute_analyses_by_id,
                        )
                        _nt += _render_kg_extra_details(chunk, kg_fetched_by_id)
                        _map_tasks.append(
                            self._call_llm(
                                _map_chunk_prompt(
                                    capability_name,
                                    device_name,
                                    domain_keywords,
                                    chunk_id=i,
                                    total_chunks=total_chunks,
                                    nodes_text=_nt,
                                    has_fsm=_hf,
                                )
                            )
                        )
                    _batch_results = await asyncio.gather(*_map_tasks)
                    map_outputs.extend(_batch_results)

                # D: shallow MAP detection — if a chunk had typed entries but all its
                # implementation fields are empty, the model silently under-produced.
                # Re-run those chunks individually through the repair path.
                def _chunk_has_typed_context(chunk: List[Dict[str, Any]]) -> bool:
                    return any(
                        (
                            register_analyses_by_id
                            and n.get("node_id", "") in register_analyses_by_id
                        )
                        or (
                            interface_analyses_by_id
                            and n.get("node_id", "") in interface_analyses_by_id
                        )
                        or (
                            event_analyses_by_id
                            and n.get("node_id", "") in event_analyses_by_id
                        )
                        or (
                            fsm_analyses_by_id
                            and n.get("node_id", "") in fsm_analyses_by_id
                        )
                        for n in chunk
                    )

                _IMPL_FIELDS = (
                    "register_effects",
                    "state_and_fsm_behavior",
                    "event_scheduling",
                    "interface_output",
                    "interface_input",
                )

                def _is_shallow(output: CapabilityAnalysisOutput) -> bool:
                    return all(
                        not (getattr(output, f, "") or "").strip()
                        or (getattr(output, f, "") or "")
                        .strip()
                        .startswith("none seen in this chunk")
                        for f in _IMPL_FIELDS
                    )

                repair_tasks = []
                repair_indices = []
                for i, (chunk, out) in enumerate(zip(chunks, map_outputs)):
                    if _chunk_has_typed_context(chunk) and _is_shallow(out):
                        logger.warning(
                            f"AnalyzeCapabilityTool: domain '{capability_name}' chunk "
                            f"{i + 1}/{total_chunks} produced shallow output despite "
                            f"typed context — running repair pass"
                        )
                        _nt_r, _hf_r = _render_nodes_with_context(
                            chunk,
                            fsm_analyses_by_id,
                            register_analyses_by_id,
                            interface_analyses_by_id,
                            event_analyses_by_id,
                            attribute_analyses_by_id,
                        )
                        _nt_r += _render_kg_extra_details(chunk, kg_fetched_by_id)
                        repair_tasks.append(
                            self._repair_llm_output(
                                _map_chunk_prompt(
                                    capability_name,
                                    device_name,
                                    domain_keywords,
                                    chunk_id=i,
                                    total_chunks=total_chunks,
                                    nodes_text=_nt_r,
                                    has_fsm=_hf_r,
                                )
                            )
                        )
                        repair_indices.append(i)

                if repair_tasks:
                    repaired_results = await asyncio.gather(
                        *repair_tasks, return_exceptions=True
                    )
                    for idx, result in zip(repair_indices, repaired_results):
                        if isinstance(result, Exception):
                            logger.warning(
                                f"AnalyzeCapabilityTool: repair for chunk {idx + 1} "
                                f"failed: {result}"
                            )
                        else:
                            map_outputs[idx] = result
                # Truncate each partial's text fields before REDUCE so that the
                # sum of all partials stays well within the token limit.
                partials: List[Dict[str, Any]] = [
                    _truncate_partial(
                        {**o.model_dump(), "chunk_id": i}, _PARTIAL_FIELD_MAX_TOKENS
                    )
                    for i, o in enumerate(map_outputs)
                ]

                # REDUCE: each MAP chunk already carried inline per-node context.
                analysis_output = await self._call_llm(
                    _reduce_prompt(
                        capability_name,
                        device_name,
                        domain_keywords,
                        total_chunks=total_chunks,
                        partials=partials,
                    )
                )

            # ------------------------------------------------------------------
            # Narrative-field synthesis repair.  The main analysis call (SINGLE or
            # REDUCE) sometimes returns a populated overview but leaves
            # how_simulated and/or working_flow empty — a defensive failure mode
            # where the model gives up on narrative fields when impl fields look sparse.
            # Run a focused second call to fill those two fields from the existing
            # structured output.
            # ------------------------------------------------------------------
            try:
                await self._synthesise_narrative_fields(
                    analysis_output,
                    capability_name=capability_name,
                    device_name=device_name,
                )
            except Exception as _synth_exc:
                logger.warning(
                    f"AnalyzeCapabilityTool: narrative synth for domain "
                    f"'{capability_name}' failed (continuing): {_synth_exc}"
                )

            # ------------------------------------------------------------------
            # Post-processing: build code_map deterministically from source_refs.
            # Scrape every node_id cited in **source_refs** across all LLM output
            # fields, validate each against the actual node list, then resolve
            # node_id → code_map / file_path from device-storage records.
            # This replaces whatever the LLM put in code_map (which is "N/A" by
            # prompt instruction) with an authoritative, hallucination-free entry.
            # ------------------------------------------------------------------
            all_llm_text = " ".join(
                getattr(analysis_output, f, "") or ""
                for f in (
                    "overview",
                    "register_effects",
                    "state_and_fsm_behavior",
                    "event_scheduling",
                    "interface_output",
                    "interface_input",
                )
            )
            cited_ids = _extract_node_id_refs(all_llm_text)
            resolved_code_map = _resolve_code_map(
                cited_ids,
                chunk_nodes=nodes,
                register_analyses_by_id=register_analyses_by_id,
                interface_analyses_by_id=interface_analyses_by_id,
                event_analyses_by_id=event_analyses_by_id,
                fsm_analyses_by_id=fsm_analyses_by_id,
                attribute_analyses_by_id=attribute_analyses_by_id,
                kg_fetched_by_id=kg_fetched_by_id,
            )
            # If no cited ids resolved (e.g., single-chunk with no source_refs in
            # LLM output), fall back to resolving ALL nodes in the domain so the
            # code_map is never empty when analysis records exist.
            if resolved_code_map == "N/A":
                resolved_code_map = _resolve_code_map(
                    [n.get("node_id", "") for n in nodes],
                    chunk_nodes=nodes,
                    register_analyses_by_id=register_analyses_by_id,
                    interface_analyses_by_id=interface_analyses_by_id,
                    event_analyses_by_id=event_analyses_by_id,
                    fsm_analyses_by_id=fsm_analyses_by_id,
                    attribute_analyses_by_id=attribute_analyses_by_id,
                    kg_fetched_by_id=kg_fetched_by_id,
                )
            analysis_output.code_map = resolved_code_map
            logger.debug(
                f"AnalyzeCapabilityTool: domain '{capability_name}' code_map resolved "
                f"({len(cited_ids)} cited node_ids → "
                f"{resolved_code_map.count(chr(10)) + 1 if resolved_code_map != 'N/A' else 0} lines)"
            )

            # Compose spec from overview + features + code_map sections
            spec = _compose_spec(capability_name, analysis_output.model_dump())

            return {
                capability_name: {
                    "spec": spec,
                    "keywords": domain_keywords,
                }
            }

        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool: failed to analyse domain '{capability_name}': {exc}",
                exc_info=True,
            )
            return {"error": f"Domain '{capability_name}' failed: {exc}"}

    # ------------------------------------------------------------------
    # Semantic vector search
    # ------------------------------------------------------------------

    async def _kg_search_node_ids(
        self,
        project_id: str,
        queries: List[str],
    ) -> List[Dict[str, str]]:
        """Run per-keyword vector search and return node references as (name, node_id, type) dicts.

        Each keyword is issued as a separate query capped at _MAX_KG_RESULTS_PER_DOMAIN
        results so that low-frequency domain keywords are not drowned out by the
        most common one.  Deduplication is by node_id.
        """
        try:
            from app.modules.parsing.knowledge_graph.inference_service import (
                InferenceService,
            )
            from app.core.database import get_db

            db = next(get_db())
            svc = InferenceService(db, self.user_id)

            seen: Set[str] = set()
            node_refs: List[Dict[str, str]] = []
            for query in queries:
                try:
                    results = await asyncio.to_thread(
                        svc.query_vector_index,
                        project_id,
                        query,
                        None,  # no node_id pre-filter
                        _MAX_KG_RESULTS_PER_DOMAIN,
                    )
                    for item in results or []:
                        if isinstance(item, dict):
                            meta = item.get("metadata") or {}
                            nid = (
                                item.get("node_id")
                                or item.get("id")
                                or meta.get("node_id")
                            )
                            name = item.get("name") or meta.get("name") or ""
                            ntype = (
                                item.get("type")
                                or item.get("node_type")
                                or meta.get("type")
                                or ""
                            )
                        else:
                            nid = getattr(item, "node_id", None)
                            name = getattr(item, "name", "") or ""
                            ntype = getattr(item, "type", "") or ""
                        if nid and str(nid) not in seen:
                            seen.add(str(nid))
                            node_refs.append(
                                {
                                    "node_id": str(nid),
                                    "name": str(name),
                                    "type": str(ntype),
                                }
                            )
                except Exception as qexc:
                    logger.warning(
                        f"AnalyzeCapabilityTool: vector search failed for query "
                        f"'{query}' ({qexc}); skipping."
                    )
            return node_refs
        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool: vector search setup failed ({exc}); "
                f"using seed nodes only."
            )
            return []

    # ------------------------------------------------------------------
    # KG graph expansion — 1-hop neighbours of KG-search results
    # ------------------------------------------------------------------

    async def _expand_node_ids(
        self,
        project_id: str,
        node_ids: Set[str],
    ) -> Set[str]:
        """Expand a set of node IDs by one hop along structural edge types.

        For each seed node, collects all direct neighbours reachable via the
        relationship types that carry implementation-level context:
          - outgoing: IMPLEMENTS, REFERENCES, CONTAINS, EXTENDS, CALLS
          - incoming: IMPLEMENTS, REFERENCES, CONTAINS, EXTENDS, CALLS

        Expansion is intentionally limited to 1 hop to keep context focused.
        The returned set includes the original seed IDs.
        """
        if not node_ids:
            return node_ids
        try:
            rows = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (n:NODE {repoId: $project_id})
                WHERE n.node_id IN $node_ids
                OPTIONAL MATCH (n)-[:IMPLEMENTS|REFERENCES|CONTAINS|EXTENDS|CALLS]->(out:NODE {repoId: $project_id})
                OPTIONAL MATCH (n)<-[:IMPLEMENTS|REFERENCES|CONTAINS|EXTENDS|CALLS]-(in:NODE  {repoId: $project_id})
                WITH
                  collect(DISTINCT out.node_id) AS out_ids,
                  collect(DISTINCT in.node_id)  AS in_ids
                RETURN out_ids + in_ids AS neighbour_ids
                """,
                {"project_id": project_id, "node_ids": list(node_ids)},
            )
            expanded = set(node_ids)
            for row in rows:
                for nid in row.get("neighbour_ids") or []:
                    if nid:
                        expanded.add(str(nid))
            logger.debug(
                f"AnalyzeCapabilityTool._expand_node_ids: "
                f"{len(node_ids)} seeds → {len(expanded)} after 1-hop expansion"
            )
            return expanded
        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool: node expansion failed ({exc}); using seed nodes only."
            )
            return node_ids

    # ------------------------------------------------------------------
    # Neo4j node detail fetch
    # ------------------------------------------------------------------

    def _run_cypher(self, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            result = session.run(cypher, params)
            return [dict(r) for r in result]

    async def _fetch_nodes(
        self,
        project_id: str,
        node_ids: List[str],
    ) -> List[Dict[str, Any]]:
        """Fetch (node_id, name, type, docstring, text, file_path) for each id."""
        if not node_ids:
            return []
        rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id})
            WHERE n.node_id IN $node_ids
            RETURN n.node_id  AS node_id,
                   n.name     AS name,
                   n.type     AS type,
                   n.docstring AS docstring,
                   n.text     AS source,
                   n.file_path AS file_path
            """,
            {"project_id": project_id, "node_ids": node_ids},
        )
        nodes: List[Dict[str, Any]] = []
        for r in rows:
            nodes.append(
                {
                    "node_id": r.get("node_id", ""),
                    "name": (r.get("name") or "").rsplit(":", 1)[-1].strip(),
                    "type": r.get("type", ""),
                    "docstring": (r.get("docstring") or "").strip(),
                    "source": (r.get("source") or "").strip(),
                    "file_path": (r.get("file_path") or "").strip(),
                }
            )
        return nodes

    # ------------------------------------------------------------------
    # LLM helper
    # ------------------------------------------------------------------

    async def _synthesise_narrative_fields(
        self,
        analysis_output: CapabilityAnalysisOutput,
        *,
        capability_name: str,
        device_name: str,
    ) -> None:
        """Repair empty ``how_simulated`` and ``working_flow`` fields in-place.

        No-op when both fields are already populated, or when ``overview`` is
        empty (nothing to synthesise from).  Sends a focused 2-field LLM call
        using the existing structured output as context.  Mutates *analysis_output*.
        """

        def _is_blank(text: str) -> bool:
            return (text or "").strip().lower() in {"", "n/a", "none"}

        overview = (analysis_output.overview or "").strip()
        if not overview:
            return
        hs_blank = _is_blank(analysis_output.how_simulated)
        wf_blank = _is_blank(analysis_output.working_flow)
        if not (hs_blank or wf_blank):
            return

        # Collect what IS populated so the model can ground its narrative.
        def _section(label: str, text: str) -> str:
            t = (text or "").strip()
            if not t or t.lower() in {"n/a", "none"}:
                return ""
            return f"\n## {label}\n{t}\n"

        context_block = (
            _section("Overview", analysis_output.overview)
            + _section("Register Side-Effects", analysis_output.register_effects)
            + _section("State & FSM Behavior", analysis_output.state_and_fsm_behavior)
            + _section("Event Scheduling", analysis_output.event_scheduling)
            + _section("Interface Output", analysis_output.interface_output)
            + _section("Interface Input", analysis_output.interface_input)
        )

        prompt = f"""\
DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}

The structured analysis for this capability has already been produced.  It is
shown below as context.  Your task is to synthesise TWO narrative fields that
the previous pass left empty.

EXISTING ANALYSIS
-----------------
{context_block}

TASK
----
Produce two narrative fields grounded ONLY in the existing analysis above.
Use actual register / field / signal / event / port / connect names from the text.
Do NOT invent details not present above.

how_simulated:
1 paragraph (3-5 sentences).  For each Simics primitive named in the Overview
(register callbacks, FSM events, after-handlers, signal interface, etc.), explain
exactly how it implements this capability in the model.  Cross-reference the
structured sections, for example:
  "Writes to sb_cr.HWRS_SEQ_CONTROL advance the sequencer (see Register Side-Effects);
  the FSM reset_sequencer_fsm drives transitions via reset_sequencer_event
  (see State & FSM Behavior); timeout phases are paced by infra_timer after-handlers
  (see Event Scheduling)."
If the Overview names primitives but no structured section has detail, still describe
what the Overview implies — do NOT return an empty string.
Write "N/A" ONLY if the Overview itself names no Simics primitives.

working_flow:
Up to 3 named end-to-end flows showing how a stimulus chains through Simics
primitives to a final observable.  Each step must be traceable to evidence in the
structured sections above OR explicitly grounded in the Overview narrative.

### FLOW: <hyphenated-name, e.g. cold-reset-entry, watchdog-timeout, suspend-exit>
**Trigger**: <PORT signal_raise | register write | event expiry | platform reset>
1. <step — which DML method/callback fires and what it does>
2. → <next step>
3. → <next step>
**Result**: <final observable — CONNECT asserted, register readable, event posted>

If the analysis describes any temporal sequencing (register writes, FSM transitions,
events, signal raise/lower), emit AT LEAST ONE flow.  Write "N/A" ONLY for genuinely
stateless capabilities (pure read-only IDs, static configuration with no callbacks).
Empty string is FORBIDDEN.
"""

        try:
            result = await self._narrative_agent.run(prompt)
            synth = result.output
        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool._synthesise_narrative_fields: "
                f"call failed for '{capability_name}': {exc}"
            )
            return

        if _LLM_DEBUG_ENABLED:
            seq = next(_llm_call_counter)
            _dump_llm_call(seq, prompt, synth)

        if hs_blank and (synth.how_simulated or "").strip():
            analysis_output.how_simulated = synth.how_simulated
            logger.info(
                f"AnalyzeCapabilityTool: narrative synth filled how_simulated "
                f"for '{capability_name}' ({len(synth.how_simulated)} chars)"
            )
        if wf_blank and (synth.working_flow or "").strip():
            analysis_output.working_flow = synth.working_flow
            logger.info(
                f"AnalyzeCapabilityTool: narrative synth filled working_flow "
                f"for '{capability_name}' ({len(synth.working_flow)} chars)"
            )

    async def _call_llm(
        self, prompt: str, *, agent: Any = None
    ) -> CapabilityAnalysisOutput:
        """Call the analysis agent and return a typed CapabilityAnalysisOutput.

        Failure-handling strategy (in order):
          1.2  Raw-response logging — on each failure, extract and log the raw LLM text so
               validation errors are diagnosable without CAPABILITY_DEBUG_EN.
          1.3  Single-attempt agents — retries=1 / output_retries=1 on the Agent; this loop
               provides _MAX_LLM_RETRIES distinct outer attempts instead.
          4.3  Truncation detection — if response_tokens ≥ max_tokens − 20, the response was
               almost certainly truncated mid-JSON; raise immediately to trigger repair.
          1.4  Soft repair pass — on the last outer attempt, fall back to a plain-text agent
               that emits raw JSON then parse + coerce it manually (handles fences, missing
               fields, trailing prose).

        When CAPABILITY_DEBUG_EN is set, dumps prompt+response to POTPIE_LLM_DEBUG_DIR.
        """
        _agent = agent if agent is not None else self._agent
        last_exc: Exception = RuntimeError("No attempts made")
        for attempt in range(1, _MAX_LLM_RETRIES + 1):
            try:
                result = await _agent.run(prompt)
                output = result.output

                # 4.3 — Truncation detection: if the provider hit max_tokens the response
                # was cut mid-JSON.  Treat this as an error so the repair path can run.
                try:
                    usage = result.usage()
                    resp_tokens = getattr(usage, "response_tokens", None)
                    if (
                        resp_tokens is not None
                        and resp_tokens >= _LLM_MAX_OUTPUT_TOKENS - 20
                    ):
                        raise ValueError(
                            f"Response likely truncated: response_tokens={resp_tokens} "
                            f">= max_tokens={_LLM_MAX_OUTPUT_TOKENS} - 20; "
                            f"output may be incomplete."
                        )
                except ValueError:
                    raise
                except Exception:
                    pass  # usage() unavailable — proceed normally

                if _LLM_DEBUG_ENABLED:
                    seq = next(_llm_call_counter)
                    _dump_llm_call(seq, prompt, output)
                return output

            except Exception as exc:
                last_exc = exc
                # 1.2 — Log raw response excerpt at WARNING so it's visible without
                # enabling debug mode.  _extract_raw_response inspects the exception
                # chain for JSON-like content from the LLM.
                raw_resp = _extract_raw_response(exc)
                if raw_resp:
                    logger.warning(
                        f"AnalyzeCapabilityTool._call_llm: attempt {attempt}/{_MAX_LLM_RETRIES} "
                        f"failed; raw response excerpt: {raw_resp[:500]!r}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeCapabilityTool._call_llm: attempt {attempt}/{_MAX_LLM_RETRIES} "
                        f"failed (will retry): {exc}"
                    )
                logger.debug(
                    f"AnalyzeCapabilityTool._call_llm: attempt {attempt}/{_MAX_LLM_RETRIES} "
                    f"full traceback:",
                    exc_info=True,
                )

                # 1.4 — Soft repair on the last outer attempt: ask for raw JSON without
                # schema enforcement and parse manually.
                if attempt == _MAX_LLM_RETRIES:
                    try:
                        repaired = await self._repair_llm_output(prompt)
                        logger.info(
                            f"AnalyzeCapabilityTool._call_llm: soft repair succeeded "
                            f"after {_MAX_LLM_RETRIES} failed attempts"
                        )
                        return repaired
                    except Exception as repair_exc:
                        logger.warning(
                            f"AnalyzeCapabilityTool._call_llm: soft repair also failed: {repair_exc}"
                        )
        raise last_exc

    async def _repair_llm_output(self, prompt: str) -> CapabilityAnalysisOutput:
        """Fallback repair: ask the model for raw JSON, then parse and coerce manually.

        Handles the most common failure modes that survive the outer retry loop:
          - Markdown code fences wrapping the JSON object (```json ... ```)
          - Trailing prose / preamble before or after the JSON object
          - Missing fields (coerced to empty string via CapabilityAnalysisOutput defaults)
          - Extra fields (ignored via model_config extra="ignore")
        """
        from pydantic_ai import Agent
        from pydantic_ai.settings import ModelSettings

        repair_prompt = (
            prompt
            + "\n\nIMPORTANT: Return ONLY a valid JSON object with exactly these 9 keys: "
            "overview, how_simulated, working_flow, register_effects, state_and_fsm_behavior, event_scheduling, "
            "interface_output, interface_input, code_map. "
            "Do NOT wrap in markdown code fences. "
            "Do NOT include any text before or after the JSON object."
        )

        # Use a plain-text (str output) agent — bypasses schema enforcement so we can
        # apply our own permissive parsing.
        plain_agent = Agent(
            model=self._agent.model,  # type: ignore[arg-type]
            output_type=str,
            model_settings=ModelSettings(max_tokens=_LLM_MAX_OUTPUT_TOKENS),
            retries=1,
            output_retries=1,
        )
        result = await plain_agent.run(repair_prompt)
        raw_text: str = result.output

        # Strip markdown fences if present (```json ... ``` or ``` ... ```)
        raw_text = re.sub(r"```(?:json)?\s*", "", raw_text)
        raw_text = raw_text.strip().rstrip("`").strip()

        # Extract the outermost JSON object
        start = raw_text.find("{")
        end = raw_text.rfind("}") + 1
        if start == -1 or end == 0:
            raise ValueError(
                f"No JSON object found in repair response: {raw_text[:300]!r}"
            )
        parsed = json.loads(raw_text[start:end])

        # Coerce to CapabilityAnalysisOutput; missing keys default to "" via model defaults.
        return CapabilityAnalysisOutput(
            **{
                k: str(parsed.get(k, ""))
                for k in (
                    "overview",
                    "how_simulated",
                    "working_flow",
                    "register_effects",
                    "state_and_fsm_behavior",
                    "event_scheduling",
                    "interface_output",
                    "interface_input",
                    "code_map",
                )
            }
        )

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_raw_response(exc: Exception) -> str:
    """Try to extract a raw LLM response string from a pydantic-ai exception.

    pydantic-ai's ``UnexpectedModelBehavior`` embeds the raw model text in its
    message; other validation errors carry it in __cause__ / __context__.
    Returns the first string that looks like it contains JSON (has a "{" in it),
    or the plain exception message as a fallback.
    """
    msg = str(exc)
    if "{" in msg:
        return msg
    # Walk the exception chain looking for something JSON-like
    seen: set = set()
    current: Any = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        cause_msg = str(current)
        if "{" in cause_msg:
            return cause_msg
        current = getattr(current, "__cause__", None) or getattr(
            current, "__context__", None
        )
    return msg


def _dump_llm_call(seq: int, prompt: str, output: Any) -> None:
    """Write prompt and response to POTPIE_LLM_DEBUG_DIR for offline inspection."""
    try:
        debug_dir = Path(_LLM_DEBUG_DIR)
        debug_dir.mkdir(parents=True, exist_ok=True)
        prefix = f"{seq:04d}"
        if prompt:
            (debug_dir / f"{prefix}_prompt.txt").write_text(prompt, encoding="utf-8")
        if output is not None:
            try:
                response_text = json.dumps(
                    output.model_dump() if hasattr(output, "model_dump") else output,
                    indent=2,
                    ensure_ascii=False,
                )
                (debug_dir / f"{prefix}_response.json").write_text(
                    response_text, encoding="utf-8"
                )
            except Exception:
                response_text = str(output)
                (debug_dir / f"{prefix}_response.txt").write_text(
                    response_text, encoding="utf-8"
                )
    except Exception as exc:
        logger.debug(f"_dump_llm_call: failed to write debug files: {exc}")


def _compose_spec(capability_name: str, llm_result: Dict[str, Any]) -> str:
    """Build a human-readable spec string from LLM JSON sections.

    Each sub-component of the capability gets its own ``##`` section so that
    callers can scan or display individual dimensions (register effects, FSM,
    event scheduling, state management, interface I/O, signals, code map).
    """

    def _str(val: Any) -> str:
        """Coerce any value to a plain string, serialising dicts/lists as JSON."""
        if val is None:
            return ""
        if isinstance(val, str):
            return val
        if isinstance(val, (dict, list)):
            return json.dumps(
                val,
                ensure_ascii=False,
                default=lambda o: (
                    sorted(o) if isinstance(o, (set, frozenset)) else str(o)
                ),
            )
        return str(val)

    _NA = {"n/a", "none", ""}

    def _add(parts: List[str], key: str, heading: str) -> None:
        text = _str(llm_result.get(key)).strip()
        if text.lower() not in _NA:
            parts.append(f"## {heading}\n{text}")

    parts: List[str] = []

    overview = _str(llm_result.get("overview")).strip()
    if overview:
        parts.append(f"## Overview\n{overview}")

    _add(parts, "how_simulated", "How It's Simulated")
    _add(parts, "working_flow", "Working Flows")
    _add(parts, "register_effects", "Register Side-Effects")
    _add(parts, "state_and_fsm_behavior", "State & FSM Behavior")
    _add(parts, "event_scheduling", "Event Scheduling")
    _add(parts, "interface_output", "Interface Output (CONNECT nodes)")
    _add(parts, "interface_input", "Interface Input (PORT nodes)")
    _add(parts, "code_map", "Code Map")

    return (
        "\n\n".join(parts)
        if parts
        else (_str(llm_result.get("spec")) or f"Capability domain: {capability_name}")
    )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_analyze_capability_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeCapabilityTool."""
    tool = AnalyzeCapabilityTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeCapabilityTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeCapabilityInput,
    )
