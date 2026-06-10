"""analyze_attribute_tool.py — LLM analysis of Simics DML attributes in a device.

Background — what a DML ``attribute`` is
-----------------------------------------
An ``attribute`` object in DML represents a Simics configuration object
attribute of the device.  There are three canonical use cases:

1. **Configuration parameter** — exposed so the end user can configure or tweak
   the device before or during simulation.  These often carry a docstring and may
   be *required* for instantiation.

2. **Checkpoint state** — exposes internal device state that must survive a
   checkpoint / restore cycle (e.g. FIFOs, non-trivial state that is not already
   covered by registers or saved variables).

3. **Pseudo attribute / back-door** — synthetic inspection or control point used
   for debugging or scripting.  Not saved in checkpoints.

An attribute is fundamentally a name plus a paired ``get`` / ``set`` function.
The four standard templates ``bool_attr``, ``int64_attr``, ``uint64_attr``, and
``double_attr`` store the value in a session variable ``val`` and supply
overridable ``get``, ``set``, and ``init`` methods.

For a given Simics DML device this tool:

  1. Retrieves all ATTRIBUTE nodes from ``storage.structure['attributes']``.

  2. For each ATTRIBUTE node, collects context from the Neo4j code graph:

       a. The attribute's own docstring and DML source text (``node.text``).

       b. TEMPLATE nodes the ATTRIBUTE IMPLEMENTS (via ``-[:IMPLEMENTS]->``),
          together with their docstring and source text.

       c. All FUNCTION nodes directly CONTAINED by the ATTRIBUTE:
            - typically ``get``, ``set``, and ``init`` method implementations.
          For each function, the tool also gathers:
            - 1-hop fan-in:  FUNCTION nodes that REFERENCES this function
              (callers — code that reads/writes the attribute's value).
            - 1-hop fan-out: FUNCTION nodes that this function REFERENCES
              (callees — code invoked by get/set/init).

  3. Sends the assembled DML context to an LLM which produces:
       - feature:  4-6 sentence hardware / configuration reference entry covering
                   what the attribute represents, its use case category
                   (configuration / checkpoint-state / pseudo), how the get and
                   set implementations work, who reads or writes it (callers),
                   and which files implement it.
       - keywords: 2-5 short hardware or configuration concept names in kebab-case
                   (e.g. "watchdog-timeout-config", "fifo-checkpoint-state",
                   "power-state-attribute", "pseudo-attribute").

  4. Persists results to device storage under ``attributes`` (keyed by node_id)
     and merges keywords into the device-level ``capability_keywords``.

Output::

    {
      "device_name":       "<name>",
      "project_id":        "<uuid>",
      "total_attributes":  N,
      "done":              N,
      "failed":            N,
      "total_keywords":    N,
      "status":            "ready"
    }

Full per-attribute results (feature, keywords, code_map) are persisted to
device storage under ``attributes`` (keyed by node_id) and can be retrieved
via the storage API.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Set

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

_BATCH_SIZE: int = 5
_MAX_CALLED_BY: int = 10
_MAX_CALLS: int = 10
_MAX_LLM_RETRIES: int = 3

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Analyse every ATTRIBUTE node of a Simics DML device and persist per-attribute
feature descriptions and capability keywords to device storage.

DML ``attribute`` objects expose device state or configuration as Simics
configuration object attributes.  There are three use cases:
  (1) Configuration parameters — tunable values the user sets before simulation.
  (2) Checkpoint state        — non-register device state that must survive checkpoint/restore.
  (3) Pseudo attributes       — inspection / debug back-doors (not checkpointed).

For each ATTRIBUTE node the tool determines:
  - feature:  4-6 sentence hardware / configuration reference entry covering what
              the attribute represents, its use-case category, how the get/set
              implementation works, who reads or writes it, and which files implement it.
  - keywords: 2-5 short hardware or configuration concept names in kebab-case
              (e.g. "watchdog-timeout-config", "fifo-checkpoint-state",
              "power-state-attribute", "pseudo-attribute").

Context gathered per attribute:
  a. Attribute docstring and DML source text.
  b. TEMPLATE nodes the ATTRIBUTE IMPLEMENTS, with their docstring and source text.
  c. FUNCTION nodes directly CONTAINED by the ATTRIBUTE (get / set / init bodies)
     with 1-hop fan-in (callers that read/write the attribute) and 1-hop fan-out
     (functions called by get/set/init).

:param project_id:  string — Potpie project UUID.
:param device_name: string — DML device name (case-insensitive partial match).
:param refresh:     bool   — When true, re-analyse all attributes (default false).
:param batch_size:  int    — Max parallel analyses per batch (default 5).

Returns a summary dict; full per-attribute results are persisted to device storage.
"""

# ---------------------------------------------------------------------------
# LLM output schema
# ---------------------------------------------------------------------------


class AttributeAnalysisOutput(BaseModel):
    """Structured output for a single DML attribute analysis."""

    feature: str = Field(
        description=(
            "4-6 sentence hardware / configuration reference entry describing: "
            "(1) what the attribute represents and its use-case category "
            "(configuration parameter / checkpoint state / pseudo attribute), "
            "(2) what hardware state or value it exposes and its significance, "
            "(3) how the get and set implementations work (state read/written, "
            "side-effects, conditions), "
            "(4) who reads or writes the attribute (callers), "
            "(5) which source files implement it.  "
            "Write as flowing prose — no headers, no bullet lists."
        )
    )
    keywords: List[str] = Field(
        description=(
            "2-5 short hardware or configuration concept names in hyphenated "
            "kebab-case that best characterise the attribute's role."
        )
    )
    code_map: str = Field(
        default="",
        description=(
            "Source-file index for this attribute.  Each line is either:\n"
            "  Defines: <file_path> — <attribute/method/variable it declares>\n"
            "  Uses:    <file_path> — <register/template/method it calls or references>\n"
            "Include every file referenced in the ATTRIBUTE CONTEXT above.  "
            "Empty string if none."
        ),
    )


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeAttributeInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name or partial name (case-insensitive match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, reset all attribute records to 'pending' and re-analyse "
            "everything (default false — skip already-done records)."
        ),
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=(
            f"Maximum number of attributes analysed in parallel per batch "
            f"(default {_BATCH_SIZE})"
        ),
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeAttributeTool:
    """LLM analysis of all Simics DML attribute nodes in a device.

    Traversal paths used:
      ATTRIBUTE -[:IMPLEMENTS]-> TEMPLATE  (standard templates: bool_attr, int64_attr, …)
      ATTRIBUTE -[:CONTAINS]->   FUNCTION  (get / set / init methods)
        FUNCTION <-[:REFERENCES]- FUNCTION  (1-hop fan-in / callers)
        FUNCTION  -[:REFERENCES]-> FUNCTION (1-hop fan-out / callees)
    """

    name = "analyze_attribute"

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
    def _build_agent(sql_db: Session, user_id: str) -> Any:
        from pydantic_ai import Agent
        from app.modules.intelligence.provider.provider_service import ProviderService

        model = ProviderService.create(sql_db, user_id).get_pydantic_model()
        return Agent(
            model=model,
            output_type=AttributeAnalysisOutput,
            instructions=(
                "You are a Simics DML hardware model analyst specialising in "
                "device configuration attributes and checkpoint state.\n\n"
                "For each ATTRIBUTE node, write a concise hardware / configuration "
                "reference entry: 4-6 sentences covering what the attribute "
                "represents and its use-case category, what hardware state it "
                "exposes and its significance, how the get/set implementations "
                "work, who reads or writes it, and which files implement it.  "
                "Populate all required fields."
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
    ) -> Dict[str, Any]:
        """Run the full attribute analysis pipeline (async)."""
        logger.info(
            f"AnalyzeAttributeTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh} batch_size={batch_size}"
        )
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.ATTRIBUTE_ANALYSIS)
        try:
            if not refresh:
                # Guard: refuse to start a second concurrent run.
                if step_status == StepStatus.PROCESSING:
                    logger.info(
                        f"AnalyzeAttributeTool: attribute analysis already in progress "
                        f"for device='{device_name}'"
                    )
                    return {
                        "device_name": device_name,
                        "project_id": project_id,
                        "cached": False,
                        "status": StepStatus.PROCESSING,
                        "message": (
                            "Attribute analysis is already in progress. "
                            "Please check result later."
                        ),
                    }

                # Fast path: return cached results when step is already READY.
                if step_status == StepStatus.READY:
                    done_recs = storage.get_attributes_by_status(RegStatus.DONE)
                    failed_recs = storage.get_attributes_by_status(RegStatus.FAILED)
                    keyword_map = storage.get_capability_keywords()
                    if not failed_recs or storage.get_structure().get("no_attributes"):
                        logger.info(
                            f"AnalyzeAttributeTool: returning cached results "
                            f"({len(done_recs)} done) for device='{device_name}'"
                        )
                        return {
                            "device_name": device_name,
                            "project_id": project_id,
                            "total_attributes": len(done_recs) + len(failed_recs),
                            "done": len(done_recs),
                            "total_keywords": len(keyword_map),
                            "cached": True,
                            "status": StepStatus.READY,
                            "message": (
                                f"Returned cached results for device '{device_name}'."
                            ),
                        }

            # Step 1 — ensure exploration is complete.
            ready, missing = storage.structure_is_populated()
            if not ready and "attributes" in missing:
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

            # Check for confirmed-empty attributes section.
            structure = storage.get_structure()
            if structure.get("no_attributes"):
                storage.set_step_status(
                    PipelineStep.ATTRIBUTE_ANALYSIS, StepStatus.READY
                )
                storage.save()
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_attributes": 0,
                    "done": 0,
                    "failed": 0,
                    "status_counts": {},
                    "cached": False,
                    "status": StepStatus.READY,
                    "message": f"No attributes found in device '{device_name}'.",
                }

            # Crash recovery: reset stuck 'processing' records.
            storage.set_step_status(
                PipelineStep.ATTRIBUTE_ANALYSIS, StepStatus.PROCESSING
            )
            storage.reset_attribute_processing(all=refresh)
            storage.save()

            attributes: List[Dict[str, Any]] = structure.get("attributes", [])
            all_attr_items = storage.all_attributes()
            # Build list of attributes needing analysis (skip already-done).
            to_analyse: List[Dict[str, Any]] = [
                attr
                for attr in attributes
                if all_attr_items.get(attr["node_id"], {}).get("status")
                != RegStatus.DONE
            ]
            already_done = len(attributes) - len(to_analyse)

            logger.info(
                f"AnalyzeAttributeTool: {len(attributes)} total attribute(s) "
                f"({already_done} already done, {len(to_analyse)} to analyse)"
            )

            # Step 2 — analyse in parallel batches.
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                for attr in batch:
                    storage.mark_attribute_processing(attr["node_id"])
                storage.save()

                await asyncio.gather(
                    *[
                        self._analyse_attribute(
                            storage=storage,
                            attribute=attr,
                            project_id=project_id,
                            device_name=device_name,
                        )
                        for attr in batch
                    ],
                    return_exceptions=False,
                )
                storage.save()
                logger.info(
                    f"AnalyzeAttributeTool: batch "
                    f"{batch_start}–{batch_start + len(batch) - 1} complete"
                )

            # Step 3 — merge attribute keywords into capability_keywords.
            done_recs = storage.get_attributes_by_status(RegStatus.DONE)
            failed_recs = storage.get_attributes_by_status(RegStatus.FAILED)

            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for rec in done_recs.values():
                attr_ref = {
                    "node_id": rec.get("node_id", ""),
                    "name": rec.get("name", ""),
                    "type": "attribute",
                }
                for kw in rec.get("keywords") or []:
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(attr_ref)
            storage.remove_capability_keyword_nodes("attribute")
            storage.upsert_capability_keywords(keyword_map)
            storage.set_step_status(PipelineStep.ATTRIBUTE_ANALYSIS, StepStatus.READY)
            storage.save()
            logger.info(
                f"AnalyzeAttributeTool: merged attribute keywords into "
                f"capability_keywords ({len(keyword_map)} total keywords) "
                f"for device='{device_name}'"
            )

            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_attributes": len(attributes),
                "done": len(done_recs) + already_done,
                "failed": len(failed_recs),
                "total_keywords": len(keyword_map),
                "cached": False,
                "status": StepStatus.READY,
                "message": f"Attribute analysis complete for device '{device_name}'.",
            }

        except Exception as exc:
            for nid in list(storage.get_attributes_by_status(RegStatus.PROCESSING)):
                storage.mark_attribute_failed(nid, f"aborted: {exc}")
            storage.set_step_status(PipelineStep.ATTRIBUTE_ANALYSIS, StepStatus.FAILED)
            storage.save()
            logger.exception(
                f"AnalyzeAttributeTool: unexpected error for device='{device_name}' "
                f"project_id={project_id}: {exc}"
            )
            return {"error": str(exc)}

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        batch_size: int = _BATCH_SIZE,
    ) -> Dict[str, Any]:
        """Synchronous wrapper: runs arun() in an event loop."""
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
            batch_size=batch_size,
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
            return [dict(r) for r in session.run(cypher, params)]

    @staticmethod
    def _short_name(qualified_name: str) -> str:
        """Return the segment after the last ':' in a qualified DML name."""
        return (qualified_name or "").rsplit(":", 1)[-1].strip()

    # ------------------------------------------------------------------
    # Context gathering
    # ------------------------------------------------------------------

    async def _query_attribute_context(
        self,
        project_id: str,
        attribute: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Query Neo4j for all context data for one ATTRIBUTE node.

        Returns a dict with keys:
          templates: list of template dicts  {node_id, name, file_path,
                                              description, source}
          functions: list of function dicts  {node_id, name, file_path,
                                              description, function_source,
                                              called-by, calls}
        """
        node_id = attribute["node_id"]
        pid = {"project_id": project_id, "node_id": node_id}

        # ---- TEMPLATE nodes via IMPLEMENTS -----------------------------------
        tmpl_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (a:NODE {repoId: $project_id, node_id: $node_id})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            RETURN t.node_id   AS id,
                   t.name      AS name,
                   t.text      AS text,
                   t.docstring AS docstring,
                   t.file_path AS file_path
            ORDER BY t.name
            """,
            pid,
        )

        seen_tmpl_ids: Set[str] = set()
        templates: List[Dict[str, Any]] = []
        for row in tmpl_rows:
            tmpl_id = row.get("id", "")
            if not tmpl_id or tmpl_id in seen_tmpl_ids:
                continue
            seen_tmpl_ids.add(tmpl_id)
            templates.append(
                {
                    "node_id": tmpl_id,
                    "name": row.get("name") or "",
                    "file_path": (row.get("file_path") or "").strip(),
                    "description": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                }
            )

        # ---- FUNCTION nodes directly contained by the ATTRIBUTE (get / set / init)
        fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (a:NODE {repoId: $project_id, node_id: $node_id})
                  -[:CONTAINS]->(fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN fn.node_id  AS id,
                   fn.name     AS name,
                   fn.text     AS text,
                   fn.docstring AS docstring,
                   fn.file_path AS file_path
            ORDER BY fn.name
            """,
            pid,
        )

        functions: List[Dict[str, Any]] = []
        for row in fn_rows:
            fn_id = row.get("id", "")
            fp = {**pid, "fn_id": fn_id}

            # 1-hop fan-in: FUNCTIONs that REFERENCE this function (callers)
            callers = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                      -[:REFERENCES]->(fn:NODE {repoId: $project_id, node_id: $fn_id})
                RETURN DISTINCT
                       caller.name      AS name,
                       caller.text      AS text,
                       caller.docstring AS docstring,
                       caller.file_path AS file_path
                ORDER BY caller.name
                LIMIT $limit
                """,
                {**fp, "limit": _MAX_CALLED_BY},
            )
            # 1-hop fan-out: FUNCTIONs that this function REFERENCES (callees)
            called = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (fn:NODE {repoId: $project_id, node_id: $fn_id})
                      -[:REFERENCES]->(callee:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN DISTINCT
                       callee.name      AS name,
                       callee.text      AS text,
                       callee.docstring AS docstring,
                       callee.file_path AS file_path
                ORDER BY callee.name
                LIMIT $limit
                """,
                {**fp, "limit": _MAX_CALLS},
            )
            functions.append(
                {
                    "node_id": fn_id,
                    "name": self._short_name(row.get("name", "")),
                    "file_path": (row.get("file_path") or "").strip(),
                    "description": (row.get("docstring") or "").strip(),
                    "function_source": (row.get("text") or "").strip(),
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

        return {"templates": templates, "functions": functions}

    # ------------------------------------------------------------------
    # Context renderer
    # ------------------------------------------------------------------

    def _build_context_text(
        self,
        attribute: Dict[str, Any],
        context: Dict[str, Any],
    ) -> str:
        """Render the full attribute context as a text block for the LLM prompt."""
        lines: List[str] = []
        templates = context.get("templates", [])
        functions = context.get("functions", [])

        # Attribute node source text
        attr_src = (attribute.get("text") or "").strip()
        attr_fpath = (attribute.get("file_path") or "").strip()
        if attr_src:
            header = "== ATTRIBUTE NODE SOURCE =="
            if attr_fpath:
                header += f"  [file: {attr_fpath}]"
            lines.append(header)
            lines.append(attr_src)
        elif attr_fpath:
            lines.append(f"== ATTRIBUTE NODE  [file: {attr_fpath}] ==")

        # Implemented templates
        if templates:
            lines.append("\n== IMPLEMENTED TEMPLATES ==")
            for tmpl in templates:
                tmpl_name = self._short_name(tmpl.get("name", ""))
                fpath = tmpl.get("file_path", "")
                fpath_tag = f"  [file: {fpath}]" if fpath else ""
                lines.append(f"\n[TEMPLATE] {tmpl_name}{fpath_tag}")
                if tmpl.get("description"):
                    lines.append(f"  Description: {tmpl['description']}")
                if tmpl.get("source"):
                    lines.append("  Source:")
                    for line in tmpl["source"].splitlines():
                        lines.append(f"  {line}")

        # Attribute's own functions (get / set / init)
        if functions:
            lines.append("\n== ATTRIBUTE FUNCTIONS (get / set / init) ==")
            for fn in functions:
                fpath = fn.get("file_path", "")
                fpath_tag = f"  [file: {fpath}]" if fpath else ""
                lines.append(
                    f"\n--- FUNCTION: {fn.get('name', '')}{fpath_tag} ---"
                )
                if fn.get("description"):
                    lines.append(f"Description: {fn['description']}")
                src = fn.get("function_source", "").strip()
                if src:
                    lines.append(src)
                for c in fn.get("called-by", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = (
                        f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    )
                    lines.append(f"[called-by] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"  {line}")
                for c in fn.get("calls", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = (
                        f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    )
                    lines.append(f"[calls] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"  {line}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # LLM prompt
    # ------------------------------------------------------------------

    def _build_prompt(
        self,
        attribute: Dict[str, Any],
        device_name: str,
        context_text: str,
    ) -> str:
        attr_name = self._short_name(attribute.get("name", ""))
        attr_doc = (attribute.get("docstring") or "").strip()
        doc_section = f"\nDocstring: {attr_doc}\n" if attr_doc else ""

        return f"""\
You are a Simics DML hardware model analyst.

SIMICS DML ATTRIBUTE — BACKGROUND
-----------------------------------
An ``attribute`` object in DML represents a Simics configuration object attribute
of the device.  Three canonical use cases:

  (1) Configuration parameter — exposed so the end user can configure or tweak the
      device.  Often *required* for instantiation, usually documented.

  (2) Checkpoint state — exposes internal device state that must survive a
      checkpoint / restore cycle (e.g. FIFOs, non-trivial state not covered by
      registers or saved variables).

  (3) Pseudo attribute — synthetic inspection / debug back-door.  Not checkpointed.

An attribute is fundamentally a name plus a paired ``get`` / ``set`` function.
The four standard templates provide common scaffolding:
  bool_attr    — stores a boolean ``val`` session variable.
  int64_attr   — stores a signed 64-bit integer ``val``.
  uint64_attr  — stores an unsigned 64-bit integer ``val``.
  double_attr  — stores a double-precision float ``val``.
The ``init`` method (also part of these templates) initialises ``val``;
``init_val`` is the parameter that controls the initial value.

DEVICE AND ATTRIBUTE
--------------------
Device:    {device_name}
Attribute: {attr_name}{doc_section}
ATTRIBUTE CONTEXT
-----------------
{context_text}

TASKS
-----
Using ONLY the information above, complete all three tasks:

1. feature
   Write 4-6 sentences (flowing prose, no headers, no bullet lists) covering:
   (a) What the attribute represents and its use-case category:
       Configuration parameter / Checkpoint state / Pseudo attribute.
       (Classify by: whether it carries a meaningful docstring and user-facing
       name → configuration; whether get/set read/write complex non-register
       state → checkpoint; otherwise → pseudo / back-door.
       Standard templates like ``bool_attr``, ``int64_attr``, ``uint64_attr``,
       ``double_attr`` are indicators of a simple typed configuration parameter.)
   (b) What hardware state, value, or capability it exposes, and its
       significance for the device's operation.
   (c) How the ``get`` and ``set`` implementations work — what state they
       read/write, any side-effects, and any guard conditions (draw on both
       the ATTRIBUTE FUNCTIONS and any IMPLEMENTED TEMPLATES visible above).
   (d) Which code paths read or write the attribute (caller context).
   (e) Which source files contain the implementation.

   If there is genuinely no meaningful context, write "N/A".

2. keywords
   List 2-5 short hardware or configuration concept names that best characterise
   the attribute's role.

   Rules (strictly enforced):
   - Hyphenated kebab-case (e.g. "watchdog-timeout-config").
   - Only hardware or configuration concepts DIRECTLY relevant to this attribute.
   - MUST contain 2-5 entries — no more, no fewer.
   Do NOT include:
   - The attribute's own name or other node names.
   - Generic structural terms: 'attribute', 'config', 'state', 'value'.
   - Generic hardware meta-descriptors: 'hardware-attribute', 'hardware-config'.
     Name the SPECIFIC parameter or state.
   - Platform or tool names: 'Simics', 'DML' — STRICTLY FORBIDDEN.
   - DML internal template names or variable names.
   Examples:
     ["watchdog-timeout-config", "reset-on-expire"],
     ["tx-fifo-depth", "checkpoint-state"],
     ["power-management-mode", "low-power-entry"],
     ["interrupt-mask", "pseudo-attribute"].

3. code_map
   For each source file that appears in the ATTRIBUTE CONTEXT above, add one or
   more lines:
     Defines: <file_path> — <attribute/method/variable declared in that file>
     Uses:    <file_path> — <register/template/method it calls or references>
   Include files from ALL context sections (ATTRIBUTE NODE SOURCE, IMPLEMENTED
   TEMPLATES, ATTRIBUTE FUNCTIONS).
   If no source files are visible: N/A

Populate all three fields in your structured response.
"""

    # ------------------------------------------------------------------
    # LLM call
    # ------------------------------------------------------------------

    async def _call_llm(
        self,
        prompt: str,
        max_retries: int = _MAX_LLM_RETRIES,
    ) -> AttributeAnalysisOutput:
        """Call the analysis agent with retries."""
        last_exc: Exception = RuntimeError("No attempts made")
        for attempt in range(1, max_retries + 1):
            try:
                result = await self._agent.run(prompt)
                return result.output
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries:
                    logger.debug(
                        f"AnalyzeAttributeTool._call_llm: attempt {attempt}/"
                        f"{max_retries} failed (will retry): {exc}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeAttributeTool._call_llm: all {max_retries} "
                        f"attempts failed: {exc}"
                    )
        raise last_exc

    # ------------------------------------------------------------------
    # Per-attribute analysis
    # ------------------------------------------------------------------

    async def _analyse_attribute(
        self,
        storage: Any,
        attribute: Dict[str, Any],
        project_id: str,
        device_name: str,
    ) -> None:
        """Analyse one ATTRIBUTE node and update storage with the result."""
        node_id = attribute["node_id"]
        attr_name = self._short_name(attribute.get("name", node_id))

        try:
            context = await self._query_attribute_context(project_id, attribute)
            context_text = self._build_context_text(attribute, context)
            prompt = self._build_prompt(attribute, device_name, context_text)
            output = await self._call_llm(prompt)

            keywords = [
                re.sub(r"\s+", "-", kw.strip().lower())
                for kw in output.keywords
                if kw.strip()
            ]
            storage.upsert_attribute_result(
                node_id,
                output.feature.strip(),
                keywords,
                code_map=output.code_map.strip(),
            )
            logger.debug(
                f"AnalyzeAttributeTool: done attribute='{attr_name}' "
                f"keywords={keywords}"
            )

        except Exception as exc:
            logger.warning(
                f"AnalyzeAttributeTool: failed to analyse attribute="
                f"'{attr_name}': {exc}"
            )
            storage.mark_attribute_failed(node_id, str(exc))

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# LangChain factory
# ---------------------------------------------------------------------------


def get_analyze_attribute_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeAttributeTool."""
    tool = AnalyzeAttributeTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeAttributeTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeAttributeInput,
    )
