"""analyze_capability_tool.py — Generate hardware capability descriptions for a Simics DML device.

Pipeline
--------
  Step 0  Prerequisite — ensure register side-effect analysis has run
          (capability_keywords must be populated in device storage).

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
                    "spec":  "<description>",
                    "nodes": ["<node_id>", ...]
                  }
                },
                ...
              ]
            }

Each capability description includes:
  1. Feature overview
  2. Hardware feature description (register interaction, FSM if simulated,
     hardware-software interaction, working flows)
  3. Code-map (source file → role in implementing this capability)
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    CapabilityStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CHUNK_TOKENS: int = 15_000
_MAX_KG_RESULTS_PER_DOMAIN: int = 6    # max nodes returned per keyword via vector search

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Generate structured hardware capability descriptions for a Simics DML device.

Reads the per-register keyword analysis from device storage, groups keywords
into capability domains using an LLM, then for each domain fetches related
source nodes (registers, templates, functions) from the Neo4j code graph and
generates a comprehensive capability description containing:
  1. Feature overview
  2. Hardware–software interaction (registers, FSM, working flows)
  3. Code-map (source file → role in implementing the capability)

Prerequisite: register side-effect analysis must have been run first
(analyze_register_side_effect tool) so that capability_keywords are populated.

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
        + _estimate_tokens(node.get("docstring") or "")
        + _estimate_tokens(node.get("source") or "")
    )


def _chunk_nodes(
    nodes: List[Dict[str, Any]], limit: int
) -> List[List[Dict[str, Any]]]:
    """Split node list into token-bounded chunks (node boundaries only)."""
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_tokens = 0
    for node in nodes:
        t = _node_tokens(node)
        if current and current_tokens + t > limit:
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
    kw_list = "\n".join(f"  - {kw}" for kw in sorted(keywords))
    return f"""\
You are a hardware architecture analyst specialising in Simics DML device models.

DEVICE: {device_name}

CAPABILITY KEYWORDS (extracted from register side-effect analysis):
{kw_list}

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
- DO NOT create separate domains for tightly-coupled features. In particular:
    * Interrupt generation and any associated output signal (reset, event, IRQ, etc.)
      that share the same FSM are usually ONE domain, not two.
    * Write-protection / lock mechanisms are their own domain.
    * Integration / test-mode registers that bypass normal operation are their own domain.
    * Peripheral/component identification registers (fixed read-only ID values) are
      their own domain.
    * Core functional registers (control, enable, data, status) form the primary domain.
- Derive domain names from the device's hardware spec vocabulary.
  Examples (for a watchdog timer device):
    "watchdog-countdown-timer", "interrupt-and-reset-generation",
    "write-protection", "integration-test-mode", "device-identification".
  For other device types use appropriate names, e.g.:
    "dma-channel-control", "uart-transmit-receive", "clock-gating",
    "error-reporting", "power-state-management".

Return the domain grouping using the `domains` field as a JSON object:
{{
  "domains": {{
    "<domain_name>": ["<keyword1>", "<keyword2>", ...],
    ...
  }}
}}"""


def _render_nodes(nodes: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for n in nodes:
        lines.append("")
        ntype = n.get("type", "node")
        name  = n.get("name", "")
        fpath = n.get("file_path", "")
        lines.append(f"=== {ntype.upper()}: {name} ===" + (f"  [{fpath}]" if fpath else ""))
        doc = (n.get("docstring") or "").strip()
        if doc:
            lines.append(f"Description: {doc}")
        src = (n.get("source") or "").strip()
        if src:
            lines.append(src)
    return "\n".join(lines)


def _map_chunk_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    chunk_id: int,
    total_chunks: int,
    nodes_text: str,
) -> str:
    kw_str = ", ".join(f'"{k}"' for k in keywords)
    return f"""\
You are a hardware architecture analyst specialising in Simics DML device models.

DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}
DOMAIN KEYWORDS: {kw_str}

CONTEXT
-------
Simics models hardware at the transaction level (functional simulator).
You are analysing a PARTIAL view of the source code (chunk {chunk_id + 1} of {total_chunks}).
The nodes below are registers, templates, and functions related to the '{capability_name}' capability.
Only extract evidence visible in the code below — do NOT speculate about code you have not seen.
{nodes_text}

QUESTION
--------
Based ONLY on the code shown above, extract as much detail as possible for the four
categories below. Be thorough — this partial output will be synthesised across all
chunks so capture every implementation detail visible here.

Respond using EXACTLY this tag structure — write the content between the tags, no JSON:

<overview_clues>
What hardware capability do the visible nodes relate to? 2-4 sentences from a programmer's
perspective: what the capability does, why software interacts with it, and any key
constraint or protocol implied by the code visible in this chunk.
If nothing relevant write: none seen in this chunk
</overview_clues>

<feature_clues>
For every distinct hardware feature visible in this code chunk, write one entry using
the format below. A "feature" is a cohesive behaviour unit: a register's write side-effect,
an event callback, a signal assertion path, a state-machine transition, a counter reload,
a lock guard, etc. Do NOT use flat sub-sections — write one ### FEATURE block per behaviour.

FORMAT FOR EACH FEATURE (repeat as many times as needed):

### FEATURE: <concise name derived from actual register/method/signal names>

**Spec** — What the hardware does (from a driver's perspective):
  - Register name, address/offset (hex), access type, reset value, bit-fields with ranges
    and semantics. Exact write/read side-effects. FSM state or transition if applicable.
    Clock/counter encoding, FIFO depth, DMA parameters as relevant.

**Simulation** — How it is concretely implemented in the DML source:
  - Which DML method fires (write, after_write, set, event callback, after handler).
  - How Simics events are posted (event.post / after N s/cycles) and what the callback does.
  - How signals are raised/lowered (exact call site and guard condition).
  - How state/mode variables are declared (saved, local, provisional) and updated.
  - Any DML-specific constructs: templates, bitorder, endian, inline, shared.

```
// <file_path>: <method_or_function_name>
<critical DML lines only — omit boilerplate and trivial accessors>
```

Only include a code block when a meaningful snippet exists. Omit the block if nothing
critical is visible. Each feature entry must be self-contained.
If nothing relevant is visible in this chunk write: none seen in this chunk
</feature_clues>

<signal_behavior_clues>
For each output signal or Simics interface call visible in the code:
  signal_name | ASSERT condition (exact) | DEASSERT condition (exact) | level-held or self-clearing
(e.g. for a watchdog: wdogint | counter=0 and INTEN=1 | write INTCLR or INTEN=0 | level-held)
If no output signals visible write: none seen in this chunk
</signal_behavior_clues>

<code_map_clues>
List every source file visible in this chunk using the two sub-sections below.

Defines (file declares/implements the register, template, method, event, or variable):
  <file_path> — <what it declares: register name, template name, method name, etc.>

Uses (file calls, instantiates, or imports something declared elsewhere for this capability):
  <file_path> — <what it uses: which register/template/method it calls or instantiates>

Include EVERY file that appears in a code snippet in the feature_clues above
(prefixed with "// <file_path>: ..."). No file with a snippet may be omitted.
If no file information visible write: none seen in this chunk
</code_map_clues>"""


def _single_chunk_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    nodes_text: str,
) -> str:
    kw_str = ", ".join(f'"{k}"' for k in keywords)
    return f"""\
You are a hardware architecture analyst specialising in Simics DML device models.

DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}
DOMAIN KEYWORDS: {kw_str}

CONTEXT
-------
Simics models hardware at the transaction level (functional simulator).
The nodes below are registers, templates, and functions related to the '{capability_name}' capability.
{nodes_text}

TASK
----
Generate a comprehensive description of the '{capability_name}' hardware capability
as simulated by the Simics DML device '{device_name}'.

Respond using EXACTLY this tag structure — write the content between the tags:

<overview>
A concise (3-5 sentence) programmer-facing summary:
- What hardware feature this capability simulates and its role in the system.
- The key mechanism (e.g. two-stage timeout FSM, FIFO-based data path, DMA scatter-gather,
  write-protection lock, test-mode signal bypass, read-only identification values).
- Any critical constraint the driver must respect (e.g. unlock sequence, ordering requirement,
  interrupt latency, clock-domain concern).
</overview>

<features>
Write one ### FEATURE block for every distinct hardware behaviour in this capability.
Each block interleaves spec and implementation so they are co-located. Use the actual
register, field, signal, variable, and method names from the source code — no placeholders.

FORMAT (repeat for every feature — use as many blocks as the device warrants):

### FEATURE: <concise name — e.g. "WDOGCONTROL write enables countdown",
                              "countdown event fires, raises wdogint",
                              "WDOGINTCLR reloads counter and clears interrupt">

**Spec** — What the hardware does (driver perspective):
  Write the register layout and all side-effects as a hardware reference manual entry.
  Include: register name, hex offset, access type, reset value; every named bit-field
  with range and semantics; exact write/read side-effects (state changes, signals raised
  or lowered, counters reloaded, events posted, silent-ignore conditions, clear-on-read);
  FSM transition (source state → trigger → target state + entry actions) if applicable;
  clock/counter/FIFO encoding tables if relevant; numbered driver interaction steps.

**Simulation** — How Simics implements it in DML:
  Name the exact DML method (write, after_write, set, event callback, after handler).
  Explain how any Simics event delay is computed from register fields. Describe what
  the callback does step by step. Note how state/mode variables are declared (saved,
  local, provisional). Call out any DML-specific constructs (templates, bitorder,
  endian, inline, shared) that affect the simulation semantics.

```
// <file_path>: <method_or_function_name>
<critical DML lines — omit boilerplate and trivial accessors>
```

Omit the code block only if no critical snippet exists for this feature.
Cover at minimum: every register with a side-effecting write or read, every
signal assertion/deassertion path, every event/timer scheduling site, every
FSM transition, every counter reload, and every lock/guard check.
</features>

<signal_behavior>
For each output signal or Simics interface call produced by this capability:
  signal_name | exact ASSERT condition | exact DEASSERT condition | level-held or self-clearing

(Example — watchdog interrupt:
  wdogint | counter underflows and INTEN=1 | write INTCLR register or INTEN cleared | level-held)
(Example — DMA request line:
  dreq | FIFO depth < low_watermark threshold | FIFO depth ≥ low_watermark | level-held)
</signal_behavior>

<code_map>
List every relevant source file using the two sub-sections below.

Defines (file declares/implements the register, template, method, event, or variable):
  <file_path> — <what it declares: register name, template name, method name, etc.>

Uses (file calls, instantiates, or imports something declared elsewhere for this capability):
  <file_path> — <what it uses: which register/template/method it calls or instantiates>

Include EVERY file referenced in a code snippet in the features section above
(prefixed with "// <file_path>: ..."). No file with a snippet may be omitted.
</code_map>"""


def _reduce_prompt(
    capability_name: str,
    device_name: str,
    keywords: List[str],
    total_chunks: int,
    partials: List[Dict[str, Any]],
) -> str:
    kw_str = ", ".join(f'"{k}"' for k in keywords)
    partials_text = ""
    for p in sorted(partials, key=lambda x: x.get("chunk_id", 0)):
        partials_text += (
            f"Chunk {p.get('chunk_id', '?')}:\n"
            f"  overview_clues:      {p.get('overview_clues',      'none seen in this chunk')}\n"
            f"  feature_clues:       {p.get('feature_clues',       'none seen in this chunk')}\n"
            f"  signal_behavior_clues: {p.get('signal_behavior_clues', 'none seen in this chunk')}\n"
            f"  code_map_clues:      {p.get('code_map_clues',      'none seen in this chunk')}\n"
        )
    return f"""\
You are a hardware architecture analyst specialising in Simics DML device models.

DEVICE: {device_name}
CAPABILITY DOMAIN: {capability_name}
DOMAIN KEYWORDS: {kw_str}

You previously analysed the '{capability_name}' capability in {total_chunks} separate
code chunks. Each chunk produced feature_clues — a set of ### FEATURE blocks that
interleave spec (what the hardware does) and simulation (how DML implements it) with
embedded code snippets.

PARTIAL ANALYSES
----------------
{partials_text}
TASK
----
Synthesize all partial findings into a complete, authoritative capability description.
Skip clues that say "none seen in this chunk".
Be specific: use the actual register, field, signal, variable, and method names from
the source code — never substitute placeholder names.
Deduplicate: if multiple chunks describe the same feature, merge them into one block,
keeping the most complete version of each code snippet.

Respond using EXACTLY this tag structure — write the content between the tags:

<overview>
Concise (2-4 sentence) programmer-facing summary: what this capability does, its
purpose, and the key simulation mechanism (e.g. two-stage timeout FSM implemented with
a Simics after-event, write-protection lock via saved variable, FIFO modelled with
a ring-buffer variable, test-mode signal bypass, read-only identification).
</overview>

<features>
Produce one ### FEATURE block per distinct hardware behaviour, synthesised from all
chunks. Each block interleaves spec and implementation — keep them co-located.

FORMAT (repeat for every feature):

### FEATURE: <concise name using actual register/method/signal names>

**Spec** — What the hardware does (driver perspective):
  Register layout: name, hex offset, access type, reset value; every named bit-field
  with range and semantics. Exact write/read side-effects (state changes, counters
  reloaded, signals raised/lowered, events posted, silent-ignore, clear-on-read).
  FSM transition if applicable: source state → trigger → target state + entry actions.
  Clock/counter/FIFO encoding tables if relevant. Numbered driver interaction steps.

**Simulation** — How Simics implements it in DML:
  Exact DML method name (write, after_write, set, event callback, after handler).
  How event delays are computed from register fields. Step-by-step callback behaviour.
  State/mode variable declarations (saved, local, provisional). Any DML constructs
  (templates, bitorder, endian, inline, shared) that affect simulation semantics.

```
// <file_path>: <method_or_function_name>
<critical DML lines — omit boilerplate and trivial accessors>
```

Cover at minimum: every register with a side-effecting write or read, every signal
assertion/deassertion path, every event/timer scheduling site, every FSM transition,
every counter reload, and every lock/guard check.
Omit the code block only if no critical snippet exists for a given feature.
</features>

<signal_behavior>
Synthesize signal_behavior_clues. For each output signal or interface call:
  signal_name | exact ASSERT condition | exact DEASSERT condition | persistence
(Example — watchdog interrupt:
  wdogint | counter underflows and INTEN=1 | service reg written or INTEN cleared | level-held)
(Example — DMA request line:
  dreq | FIFO depth < low_watermark | FIFO depth \u2265 low_watermark | level-held)
</signal_behavior>

<code_map>
Deduplicate code_map_clues. Use the two sub-sections below.

Defines (file declares/implements the register, template, method, event, or variable):
  <file_path> — <what it declares>

Uses (file calls, instantiates, or imports something declared elsewhere for this capability):
  <file_path> — <what it uses>

Include EVERY file referenced in a code snippet in the features section above
(prefixed with "// <file_path>: ..."). No file with a snippet may be omitted.
If no file information available: N/A
</code_map>"""


# ---------------------------------------------------------------------------
# Structured output model for keyword categorisation
# ---------------------------------------------------------------------------


class KeywordDomains(BaseModel):
    """Structured output for the keyword categorisation step.

    Keys are hyphenated capability domain names; values are the lists of
    keywords assigned to each domain.
    """

    domains: Dict[str, List[str]]


def _parse_tagged_output(raw: str) -> Dict[str, str]:
    """Parse LLM output that uses XML-style <tag>...</tag> sections.

    Returns a dict keyed by tag name.  Handles both single-chunk (overview,
    features, signal_behavior, code_map) and map-chunk formats
    (overview_clues, feature_clues, signal_behavior_clues, code_map_clues).
    Falls back gracefully when tags are missing.
    """
    if isinstance(raw, dict):
        # Already parsed (shouldn't happen for tagged output, but be safe)
        return {k: str(v) for k, v in raw.items()}
    text = raw if isinstance(raw, str) else str(raw)
    # Strip markdown fences ONLY when the model wrapped its ENTIRE response in
    # a single fence (e.g. ```xml ... ```).  Do NOT strip if there are inline
    # code fences inside tag content — those belong to embedded code snippets.
    outer_fence = re.match(
        r"^\s*```(?:xml|text|markdown)?\s*([\s\S]*?)```\s*$", text, re.DOTALL
    )
    if outer_fence:
        text = outer_fence.group(1)
    result: Dict[str, str] = {}
    # Use a greedy match up to the LAST occurrence of the closing tag so that
    # embedded code snippets containing "<word>" patterns do not truncate the
    # tag content prematurely.  re.DOTALL makes '.' match newlines.
    for match in re.finditer(
        r"<([a-zA-Z_][a-zA-Z0-9_]*)>([\s\S]*?)</\1>",
        text,
        re.DOTALL,
    ):
        tag = match.group(1)
        content = match.group(2).strip()
        # If the same tag appears multiple times keep the longest (most complete) value
        if tag not in result or len(content) > len(result[tag]):
            result[tag] = content
    if not result:
        # Model ignored the tag format; fall back to the full text
        result["features"] = text.strip()
    return result


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeCapabilityInput(BaseModel):
    project_id:   str  = Field(description="Potpie project UUID")
    device_name:  str  = Field(description="DML device name (case-insensitive partial match)")
    refresh:      bool = Field(
        default=False,
        description="Re-generate even if capabilities are already stored.",
    )
    chunk_tokens: int  = Field(
        default=_CHUNK_TOKENS,
        description=f"Token budget per LLM call before splitting into chunks (default {_CHUNK_TOKENS})",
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
        self.sql_db  = sql_db
        self.user_id = user_id

        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )
        self._agent, self._categorise_agent = self._build_agents(sql_db, user_id)

    @staticmethod
    def _build_agents(sql_db: Session, user_id: str):
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()

        _analysis_instructions = (
            "You are an expert Simics DML hardware capability analyst with deep knowledge "
            "of hardware device architecture (timers, watchdogs, UARTs, DMA controllers, "
            "interrupt controllers, power management unit, GPIO, SPI, I2C, and similar IP blocks), "
            "register-level hardware-software interaction, and Simics functional modelling. "
            "You produce clear, accurate, hardware-specification-level descriptions that enable "
            "a software engineer to fully understand what hardware behaviour is simulated and "
            "how to program the device. "
            "When instructions ask for XML tag format (<tag>...</tag>), respond using "
            "ONLY that tag structure \u2014 no JSON, no markdown fences, no extra commentary. "
            "Always use the actual register names, field names, signal names, and constant "
            "values found in the source code \u2014 never invent or substitute placeholder names."
        )

        # Main agent for MAP/REDUCE/single-chunk — returns free-form XML-tagged text
        analysis_agent = Agent(
            model=model,
            output_type=str,
            instructions=_analysis_instructions,
        )

        # Dedicated agent for keyword categorisation — returns structured JSON automatically
        categorise_agent = Agent(
            model=model,
            output_type=KeywordDomains,
            instructions=(
                "You are a hardware architecture analyst. "
                "When given a list of capability keywords for a DML device, group them into "
                "named capability domains. Return ONLY the structured output — no explanation."
            ),
        )

        return analysis_agent, categorise_agent

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def arun(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        chunk_tokens: int = _CHUNK_TOKENS,
    ) -> Dict[str, Any]:
        logger.info(
            f"AnalyzeCapabilityTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh}"
        )

        try:
            storage = get_device_storage(project_id=project_id, device_name=device_name)

            # Fast path: capabilities already exist and refresh not requested
            if not refresh:
                existing = storage.get_capabilities()
                if existing or storage.get_capability_status() == CapabilityStatus.PROCESSING:
                    logger.info(
                        f"AnalyzeCapabilityTool: returning cached capabilities "
                        f"({len(existing)} domains) for device='{device_name}'"
                    )
                    status = storage.get_capability_status()
                    return {
                        "device_name":     device_name,
                        "project_id":      project_id,
                        "capabilities":    existing,
                        "cached":          True,
                        "capability_status": status,
                    }

            # Mark pipeline as in-flight
            storage.set_capability_status(CapabilityStatus.PROCESSING)
            storage.save()

            # Step 0 — ensure capability_keywords are populated
            if not storage.is_capability_keywords_ready():
                logger.info(
                    f"AnalyzeCapabilityTool: no capability_keywords for '{device_name}' "
                    f"— running register side-effect analysis first."
                )
                from app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool import (
                    AnalyzeRegisterSideEffectTool,
                )
                analyser = AnalyzeRegisterSideEffectTool(self.sql_db, self.user_id)
                await analyser.arun(project_id=project_id, device_name=device_name, refresh=False)
                storage.reload()
                if not storage.is_capability_keywords_ready():
                    storage.set_capability_status(CapabilityStatus.PENDING)
                    storage.save()
                    return {"error": f"No capability keywords found for device '{device_name}' after analysis."}

            keyword_map = storage.get_capability_keywords()

            all_keywords = list(keyword_map.keys())
            logger.info(
                f"AnalyzeCapabilityTool: {len(all_keywords)} capability keywords for '{device_name}' "
                f"(all registers complete, keywords ready)"
            )

            # Step 1 — categorise keywords into domains
            domains: Dict[str, List[str]] = await self._categorise_keywords(
                device_name=device_name,
                keywords=all_keywords,
            )
            logger.info(
                f"AnalyzeCapabilityTool: {len(domains)} domains: {list(domains.keys())}"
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
                    )
                    for cap_name, kws in domains.items()
                ],
                return_exceptions=False,
            )

            # Step 4 — persist
            capabilities = [r for r in domain_results if "error" not in r]
            storage.set_capabilities(capabilities)
            storage.set_capability_status(CapabilityStatus.DONE)
            storage.save()

            logger.info(
                f"AnalyzeCapabilityTool: finished — {len(capabilities)} capabilities "
                f"saved for device='{device_name}'"
            )

            return {
                "device_name":     device_name,
                "project_id":      project_id,
                "capabilities":    capabilities,
                "cached":          False,
                "capability_status": CapabilityStatus.DONE,
            }

        except Exception as exc:
            logger.exception(
                f"AnalyzeCapabilityTool: unexpected error for device='{device_name}': {exc}"
            )
            # Reset status so a subsequent call can retry
            try:
                storage.set_capability_status(CapabilityStatus.PENDING)
                storage.save()
            except Exception:
                pass
            return {"error": str(exc)}

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        chunk_tokens: int = _CHUNK_TOKENS,
    ) -> Dict[str, Any]:
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
            chunk_tokens=chunk_tokens,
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

        Uses a dedicated pydantic_ai Agent with output_type=KeywordDomains so
        the model returns a validated, schema-constrained object — no manual
        JSON parsing or repair needed.
        """
        prompt = _categorise_prompt(device_name, keywords)
        try:
            result = await self._categorise_agent.run(prompt)
            domains_obj: KeywordDomains = result.output
            return {
                str(k): [str(kw) for kw in v]
                for k, v in domains_obj.domains.items()
                if isinstance(v, list)
            }
        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool: keyword categorisation failed ({exc}); "
                f"using single fallback domain."
            )
            return {"hardware-capability": keywords}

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
    ) -> Dict[str, Any]:
        """Produce one capability entry for *capability_name*."""
        try:
            # 2a — seed nodes from keyword_map
            seed_node_ids: Set[str] = set()
            for kw in domain_keywords:
                for ref in keyword_map.get(kw, []):
                    nid = ref.get("node_id", "")
                    if nid:
                        seed_node_ids.add(nid)

            # 2b — KG embedding search for expanded nodes
            kg_node_ids: Set[str] = await self._kg_search_node_ids(
                project_id=project_id,
                queries=domain_keywords,
            )

            # 2b+ — expand KG-search results by 1 hop (in + out edges)
            kg_node_ids = await self._expand_node_ids(
                project_id=project_id,
                node_ids=kg_node_ids,
            )

            all_node_ids: List[str] = sorted(seed_node_ids | kg_node_ids)
            logger.info(
                f"AnalyzeCapabilityTool: domain '{capability_name}' — "
                f"{len(seed_node_ids)} seed + {len(kg_node_ids)} KG (incl. 1-hop expansion) "
                f"= {len(all_node_ids)} nodes"
            )

            # 2c — fetch node details from Neo4j
            nodes = await self._fetch_nodes(project_id=project_id, node_ids=list(all_node_ids))

            if not nodes:
                return {
                    capability_name: {
                        "spec":  f"No source nodes found for capability domain '{capability_name}'.",
                        "nodes": list(all_node_ids),
                    }
                }

            # 2d — chunk nodes
            chunks = _chunk_nodes(nodes, chunk_tokens)
            total_chunks = len(chunks)

            # 3b/3c — MAP + optional REDUCE
            if total_chunks == 1:
                nodes_text = _render_nodes(chunks[0])
                prompt = _single_chunk_prompt(
                    capability_name, device_name, domain_keywords, nodes_text
                )
                raw = await self._call_llm(prompt)
                result = _parse_tagged_output(raw)
            else:
                logger.debug(
                    f"AnalyzeCapabilityTool: domain '{capability_name}' needs "
                    f"{total_chunks} chunks (MAP+REDUCE)"
                )
                map_raws = await asyncio.gather(
                    *[
                        self._call_llm(
                            _map_chunk_prompt(
                                capability_name, device_name, domain_keywords,
                                chunk_id=i, total_chunks=total_chunks,
                                nodes_text=_render_nodes(chunk),
                            )
                        )
                        for i, chunk in enumerate(chunks)
                    ]
                )
                partials: List[Dict[str, Any]] = []
                for i, raw_partial in enumerate(map_raws):
                    try:
                        parsed = _parse_tagged_output(raw_partial)
                        parsed["chunk_id"] = i  # ensure chunk ordering in reduce
                        partials.append(parsed)
                    except Exception:
                        logger.warning(
                            f"AnalyzeCapabilityTool: could not parse MAP chunk {i} "
                            f"for domain '{capability_name}'"
                        )

                raw_reduce = await self._call_llm(
                    _reduce_prompt(
                        capability_name, device_name, domain_keywords,
                        total_chunks=total_chunks, partials=partials,
                    )
                )
                result = _parse_tagged_output(raw_reduce)

            # Compose spec from overview + hw_feature + code_map sections
            spec = _compose_spec(capability_name, result)

            return {
                capability_name: {
                    "spec":  spec,
                    "nodes": list(all_node_ids),  # already a sorted list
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
    ) -> Set[str]:
        """Run per-keyword vector search (search_semantic_tool backend) and return node_ids.

        Each keyword is issued as a separate query capped at _MAX_KG_RESULTS_PER_DOMAIN
        results so that low-frequency domain keywords are not drowned out by the
        most common one.
        """
        try:
            from app.modules.parsing.knowledge_graph.inference_service import InferenceService
            from app.core.database import get_db

            db = next(get_db())
            svc = InferenceService(db, self.user_id)

            node_ids: Set[str] = set()
            for query in queries:
                try:
                    results = await asyncio.to_thread(
                        svc.query_vector_index,
                        project_id,
                        query,
                        None,               # no node_id pre-filter
                        _MAX_KG_RESULTS_PER_DOMAIN,
                    )
                    for item in results or []:
                        nid = (
                            item.get("node_id")
                            or item.get("id")
                            or (item.get("metadata") or {}).get("node_id")
                        ) if isinstance(item, dict) else getattr(item, "node_id", None)
                        if nid:
                            node_ids.add(str(nid))
                except Exception as qexc:
                    logger.warning(
                        f"AnalyzeCapabilityTool: vector search failed for query "
                        f"'{query}' ({qexc}); skipping."
                    )
            return node_ids
        except Exception as exc:
            logger.warning(
                f"AnalyzeCapabilityTool: vector search setup failed ({exc}); "
                f"using seed nodes only."
            )
            return set()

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
            nodes.append({
                "node_id":   r.get("node_id", ""),
                "name":      (r.get("name") or "").rsplit(":", 1)[-1].strip(),
                "type":      r.get("type", ""),
                "docstring": (r.get("docstring") or "").strip(),
                "source":    (r.get("source") or "").strip(),
                "file_path": (r.get("file_path") or "").strip(),
            })
        return nodes

    # ------------------------------------------------------------------
    # LLM helper
    # ------------------------------------------------------------------

    async def _call_llm(self, prompt: str) -> str:
        result = await self._agent.run(prompt)
        output = result.output if hasattr(result, "output") else result
        # Handle Pydantic model instances (e.g. from structured output_type)
        if hasattr(output, "model_dump"):
            output = output.model_dump()
        # pydantic_ai may auto-parse the JSON response into a dict even with
        # output_type=str.  Serialise back so _parse_llm_json always sees text.
        if isinstance(output, dict):
            return json.dumps(
                output,
                default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o),
            )
        return str(output).strip()

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _compose_spec(capability_name: str, llm_result: Dict[str, Any]) -> str:
    """Build a human-readable spec string from LLM JSON sections."""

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
                default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o),
            )
        return str(val)

    parts: List[str] = []

    overview = _str(llm_result.get("overview")).strip()
    if overview:
        parts.append(f"## Overview\n{overview}")

    features = _str(llm_result.get("features")).strip()
    if features and features.lower() not in ("n/a", "none"):
        parts.append(f"## Features\n{features}")

    signal_behavior = _str(llm_result.get("signal_behavior")).strip()
    if signal_behavior and signal_behavior.lower() not in ("n/a", "none", "no output signals"):
        parts.append(f"## Output Signal Behavior\n{signal_behavior}")

    code_map = _str(llm_result.get("code_map")).strip()
    if code_map and code_map.lower() not in ("n/a", "none"):
        parts.append(f"## Code Map\n{code_map}")

    return "\n\n".join(parts) if parts else (
        _str(llm_result.get("spec")) or f"Capability domain: {capability_name}"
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
