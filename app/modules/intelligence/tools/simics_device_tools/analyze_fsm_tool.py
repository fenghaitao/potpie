"""analyze_fsm_tool.py — LLM analysis of Simics DML finite-state machines in a device.

For a given Simics DML device this tool:

  1. Ensures FSM structural data is available — if the device's ``fsms`` list in
     storage is empty or ``refresh=True``, calls :class:`ExploreSimicsDeviceTool`
     with ``refresh=True`` and reloads storage.

  2. Queries the Neo4j code graph for each FSM (BANK node implementing the
     ``common/code/abstractions/fsm/fsm.dml:fsm`` template) to collect:
       a. FSM-level FUNCTION nodes (direct children) with call-chain context.
       b. The events GROUP (name ends with ``<fsm_name>.events``); its source
          text is parsed to extract the list of event names.
       c. GROUP nodes the FSM CONTAINS that IMPLEMENT ``fsm_init_state`` template
          → initial states.
       d. GROUP nodes the FSM CONTAINS that IMPLEMENT ``fsm_state`` template
          → FSM states.
       e. For each state (init + regular), the GROUP nodes it CONTAINS that
          IMPLEMENT ``fsm_event_handler`` template → event handlers.
       f. For each event handler, all FUNCTION children with call chains;
          the ``handle`` FUNCTION is highlighted as the state-transition handler.
       g. Entry points — FUNCTION nodes that call ``<fsm_name>.events.<event>.run_now``
          or ``<fsm_name>.events.<event>.run_delayed`` anywhere in the project.

  3. Sends the assembled context to an LLM which produces:
       - flowchart : Mermaid ``stateDiagram-v2`` diagram of state transitions.
       - feature   : 5-10 sentence hardware reference entry covering what hardware
                     capability the FSM models, how states represent hardware
                     conditions, what events represent as hardware signals, and
                     how the FSM drives device behavior.
       - keywords  : 2-5 short hardware concept names.

  4. Merges FSM keywords into the device-level ``capability_keywords`` in storage.

Output::

    {
      "device_name":    "<name>",
      "project_id":     "<uuid>",
      "total_fsms":     N,
      "done":           N,
      "failed":         N,
      "total_keywords": N,
      "status":         "complete"
    }

The full per-FSM analysis results (flowchart, feature, keywords, states,
event_triggering_points, etc.) are persisted to device storage and can be retrieved
via the list_fsm tool.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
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
# Constants
# ---------------------------------------------------------------------------

_BATCH_SIZE: int = 3  # default max concurrent in-flight LLM requests
_DEFAULT_CHUNK_LIMIT: int = 10  # default max state-nodes per LLM map chunk
_MAX_CALLED_BY: int = 10
_MAX_CALLS: int = 10
_MAX_LLM_RETRIES: int = 3

# FSM template name (fully-qualified)
_FSM_TEMPLATE = "common/code/abstractions/fsm/fsm.dml:fsm"

# Template name suffixes for state/handler templates (matched with ENDS WITH)
_FSM_INIT_STATE_SUFFIX = "fsm_init_state"
_FSM_STATE_SUFFIX = "fsm_state"
_FSM_EVENT_HANDLER_SUFFIX = "fsm_event_handler"

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Analyze the simulated hardware finite-state machines (FSMs) in a Simics DML device \
and produce a flowchart, 5-10 sentence feature description, and capability keywords for each FSM.

For each FSM the tool:
  - Gathers FSM-level functions, event declarations, state definitions, per-state
    event handlers, and call-chain context from the Neo4j code graph.
  - Finds entry points — the call sites in the broader codebase that trigger FSM
    events via ``<fsm>.events.<event>.run_now`` / ``run_delayed``.
  - Sends the assembled context to an LLM which produces:
      • flowchart : Mermaid stateDiagram-v2 diagram showing every state and the
                    events that trigger each transition.
      • feature   : 5-10 sentence hardware-level description of the capability
                    simulated by the FSM.
      • keywords  : 2-5 short hardware concept names in hyphenated kebab-case.

FSM keywords are merged into the device-level capability_keywords in storage.

:param project_id:   string — Potpie project UUID.
:param device_name:  string — DML device name (case-insensitive partial match).
:param refresh:      bool   — When true, re-query FSM structural data even if
                              already cached (default false).

Returns a summary dict with the list of per-FSM analysis results.
"""

# ---------------------------------------------------------------------------
# LLM output schema
# ---------------------------------------------------------------------------


class FsmAnalysisOutput(BaseModel):
    """Structured output for a single FSM analysis."""

    flowchart: str = Field(
        description=(
            "Mermaid stateDiagram-v2 diagram showing all FSM states and the event "
            "names that trigger each state transition.  Must be valid Mermaid syntax."
        )
    )
    feature: str = Field(
        description=(
            "5 to 10 sentences describing: what hardware capability or protocol the FSM "
            "models, how each state represents a hardware condition, what each event "
            "represents as a hardware signal or action, and how the FSM drives the "
            "device's behavior. Reference the actual state names and event names. "
            "Write 'N/A' if insufficient context is available."
        )
    )
    keywords: List[str] = Field(
        description="2-5 short hardware concept names in hyphenated kebab-case."
    )
    code_map: str = Field(
        default="",
        description=(
            "Source-file index for this FSM.  Each line is either:\n"
            "  Defines: <file_path> — <state/event/method/variable it declares>\n"
            "  Uses:    <file_path> — <template/method/register it calls or instantiates>\n"
            "Include every file referenced in the FSM CONTEXT above.  Empty string if none."
        ),
    )


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeFsmInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name or partial name (case-insensitive match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, re-query FSM structural data (runs ExploreSimicsDeviceTool "
            "with refresh=True) before analysing, even if already cached."
        ),
    )
    chunk_limit: int = Field(
        default=_DEFAULT_CHUNK_LIMIT,
        description=(
            "Maximum number of state nodes (init_states + states combined) sent to "
            "the LLM in a single map chunk.  When the FSM has more states than this "
            "value a map-reduce strategy is used: each chunk is analysed independently "
            "and the partial results are merged in a final reduce LLM call."
        ),
        ge=1,
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=(
            "Maximum number of parallel in-flight LLM requests at any one time.  "
            "Controls both the FSM-level parallelism and the chunk-level parallelism "
            "within the map phase of map-reduce."
        ),
        ge=1,
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeFsmTool:
    """LLM analysis of all Simics DML finite-state machines in a device.

    Traversal paths used:
      DEVICE -[:CONTAINS]-> BANK(fsm) -[:IMPLEMENTS]-> TEMPLATE(fsm.dml:fsm)
      BANK(fsm) -[:CONTAINS]-> FUNCTION
      BANK(fsm) -[:CONTAINS]-> GROUP(events)
      BANK(fsm) -[:CONTAINS]-> GROUP(state) -[:IMPLEMENTS]-> TEMPLATE(fsm_state)
      BANK(fsm) -[:CONTAINS]-> GROUP(init)  -[:IMPLEMENTS]-> TEMPLATE(fsm_init_state)
      GROUP(state) -[:CONTAINS]-> GROUP(handler) -[:IMPLEMENTS]-> TEMPLATE(fsm_event_handler)
      GROUP(handler) -[:CONTAINS]-> FUNCTION(handle)
    """

    name = "analyze_fsm"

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
            output_type=FsmAnalysisOutput,
            instructions=(
                "You are a Simics DML hardware model analyst specialising in "
                "finite-state machines built with the DML 'fsm' template.\n\n"
                "For each FSM, produce: (1) a Mermaid stateDiagram-v2 flowchart "
                "showing all states and event-driven transitions, (2) 5-10 concise "
                "sentences covering what hardware capability the FSM models, how "
                "each state represents a hardware condition, what each event "
                "represents as a hardware signal or action, and how the FSM drives "
                "device behavior — reference the actual state and event names, "
                "(3) 2-5 hardware concept keywords.  "
                "Write 'N/A' for feature if no meaningful context is available.  "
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
        chunk_limit: int = _DEFAULT_CHUNK_LIMIT,
        batch_size: int = _BATCH_SIZE,
    ) -> Dict[str, Any]:
        """Run the full FSM analysis pipeline (async)."""
        logger.info(
            f"AnalyzeFsmTool: starting for device='{device_name}' project_id={project_id} refresh={refresh} "
            f"chunk_limit={chunk_limit} batch_size={batch_size}"
        )
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.FSM_ANALYSIS)
        try:
            # Guard: refuse to start a second concurrent run.
            if not refresh and step_status == StepStatus.PROCESSING:
                logger.info(
                    f"AnalyzeFsmTool: FSM analysis already in progress "
                    f"for device='{device_name}'"
                )
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "status": StepStatus.PROCESSING,
                    "message": "FSM analysis is already in progress. Please check result later.",
                }

            # Fast path: return cached results when refresh is not requested and
            # the step is already marked READY.
            if not refresh and step_status == StepStatus.READY:
                done_recs = storage.get_fsms_by_status(FsmStatus.DONE)
                failed_recs = storage.get_fsms_by_status(FsmStatus.FAILED)
                keyword_map = storage.get_capability_keywords()
                if done_recs or storage.get_structure().get("no_fsms"):
                    logger.info(
                        f"AnalyzeFsmTool: returning cached results "
                        f"({len(done_recs)} done) for device='{device_name}'"
                    )
                    return {
                        "device_name": device_name,
                        "project_id": project_id,
                        "total_fsms": len(done_recs) + len(failed_recs),
                        "done": len(done_recs),
                        "failed": len(failed_recs),
                        "total_keywords": len(keyword_map),
                        "cached": True,
                        "status": "complete",
                    }

            # Step 1 — ensure exploration is complete.
            # Re-explore only when structure is absent; refresh=True means
            # "re-analyse FSMs from scratch" but does NOT force a structural
            # re-query — callers that need fresh graph data (e.g. AnalyzeCapabilityTool
            # with refresh_all=True) must invoke ExploreSimicsDeviceTool first.
            ready, missing = storage.structure_is_populated()
            if not ready and "fsms" in missing:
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

            # Step 2 — check for confirmed-empty FSM section.
            structure = storage.get_structure()
            if structure.get("no_fsms"):
                storage.set_step_status(PipelineStep.FSM_ANALYSIS, StepStatus.READY)
                storage.save()
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_fsms": 0,
                    "done": 0,
                    "failed": 0,
                    "message": f"No FSMs found in device '{device_name}'.",
                }

            # Reset pipeline flag before starting analysis.
            storage.reset_fsm_processing(all=refresh)
            storage.set_step_status(PipelineStep.FSM_ANALYSIS, StepStatus.PROCESSING)
            storage.save()

            fsms: List[Dict[str, Any]] = structure.get("fsms", [])
            # Skip FSMs already DONE (incremental — consistent with register/interface analyzers).
            fsm_items = storage.all_fsms()
            to_analyse = [
                fsm
                for fsm in fsms
                if fsm_items.get(fsm["node_id"], {}).get("status") != FsmStatus.DONE
            ]
            already_done = len(fsms) - len(to_analyse)

            logger.info(
                f"AnalyzeFsmTool: {len(fsms)} FSM(s) found for device '{device_name}' "
                f"({already_done} already done, {len(to_analyse)} to analyse)"
            )

            # Step 3 — analyse each FSM in parallel batches.
            results: List[Dict[str, Any]] = []
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                # Mark all FSMs in this batch as PROCESSING before launching tasks.
                for fsm in batch:
                    storage.mark_fsm_processing(fsm["node_id"])
                storage.save()

                batch_results = await asyncio.gather(
                    *[
                        self._analyse_fsm(
                            storage,
                            project_id,
                            device_name,
                            fsm,
                            chunk_limit=chunk_limit,
                            batch_size=batch_size,
                            max_retries=_MAX_LLM_RETRIES,
                        )
                        for fsm in batch
                    ],
                    return_exceptions=False,
                )

                results.extend(batch_results)
                logger.info(
                    f"AnalyzeFsmTool: batch {batch_start}–{batch_start + len(batch) - 1} complete"
                )

            # Step 4 — merge FSM keywords into capability_keywords and persist
            #          FSM analysis results into storage.
            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for r in results:
                if "error" in r:
                    continue
                fsm_ref = {
                    "node_id": r.get("node_id", ""),
                    "name": r.get("name", ""),
                    "type": "fsm",
                }
                for kw in r.get("keywords") or []:
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(fsm_ref)
            storage.remove_capability_keyword_nodes("fsm")
            storage.upsert_capability_keywords(keyword_map)

            # Persist full FSM analysis results and mark step READY.
            storage.set_step_status(PipelineStep.FSM_ANALYSIS, StepStatus.READY)
            storage.save()
            logger.info(
                f"AnalyzeFsmTool: saved {len(results)} FSM analysis result(s) and merged "
                f"keywords ({len(keyword_map)} total keywords) for device='{device_name}'"
            )

            # Return a compact summary only.  The full fsm_analyses (flowchart,
            # feature, states, event_triggering_points, etc.) are already persisted to
            # storage via upsert_fsms() above and must NOT be included here:
            # they can push the tool-result back into the LLM prompt well above
            # the model's context limit.
            done_count = sum(1 for r in results if "error" not in r)
            failed_count = sum(1 for r in results if "error" in r)
            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_fsms": len(fsms),
                "done": done_count + already_done,
                "failed": failed_count,
                "total_keywords": len(keyword_map),
                "status": "complete",
            }

        except Exception as exc:
            for nid in list(storage.get_fsms_by_status(FsmStatus.PROCESSING)):
                storage.mark_fsm_failed(nid, f"aborted: {exc}")
            storage.set_step_status(PipelineStep.FSM_ANALYSIS, StepStatus.FAILED)
            storage.save()
            logger.exception(
                f"AnalyzeFsmTool: unexpected error for device='{device_name}' project_id={project_id}: {exc}"
            )
            return {"error": str(exc)}

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
        chunk_limit: int = _DEFAULT_CHUNK_LIMIT,
        batch_size: int = _BATCH_SIZE,
    ) -> Dict[str, Any]:
        """Synchronous wrapper: runs arun() in an event loop."""
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=refresh,
            chunk_limit=chunk_limit,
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

    async def _query_function_chain(
        self,
        project_id: str,
        fn_id: str,
        max_called_by: int = _MAX_CALLED_BY,
        max_calls: int = _MAX_CALLS,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Return (called_by_list, calls_list) for a FUNCTION node."""
        fp = {"project_id": project_id, "fn_id": fn_id}
        called_by = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                  -[:REFERENCES]->(fn:NODE {repoId: $project_id, node_id: $fn_id})
            RETURN DISTINCT caller.name AS name, caller.text AS text,
                   caller.docstring AS docstring, caller.file_path AS file_path
            ORDER BY caller.name
            LIMIT $limit
            """,
            {**fp, "limit": max_called_by},
        )
        calls = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (fn:NODE {repoId: $project_id, node_id: $fn_id})
                  -[:REFERENCES]->(callee:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN DISTINCT callee.name AS name, callee.text AS text,
                   callee.docstring AS docstring, callee.file_path AS file_path
            ORDER BY callee.name
            LIMIT $limit
            """,
            {**fp, "limit": max_calls},
        )
        return (
            [
                {
                    "name": r.get("name", ""),
                    "description": (r.get("docstring") or "").strip(),
                    "source": (r.get("text") or "").strip(),
                    "file_path": (r.get("file_path") or "").strip(),
                }
                for r in called_by
            ],
            [
                {
                    "name": r.get("name", ""),
                    "description": (r.get("docstring") or "").strip(),
                    "source": (r.get("text") or "").strip(),
                    "file_path": (r.get("file_path") or "").strip(),
                }
                for r in calls
            ],
        )

    async def _query_functions_for_node(
        self,
        project_id: str,
        node_id: str,
    ) -> List[Dict[str, Any]]:
        """Return all FUNCTION children of *node_id* with call chains."""
        rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $node_id})
                  -[:CONTAINS]->(fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN fn.node_id AS id, fn.name AS name, fn.text AS text,
                   fn.docstring AS docstring, fn.file_path AS file_path
            ORDER BY fn.name
            """,
            {"project_id": project_id, "node_id": node_id},
        )
        results = []
        for row in rows:
            fn_id = row.get("id", "")
            called_by, calls = await self._query_function_chain(project_id, fn_id)
            results.append(
                {
                    "node_id": fn_id,
                    "name": self._short_name(row.get("name", "")),
                    "full_name": row.get("name", ""),
                    "file_path": (row.get("file_path") or "").strip(),
                    "description": (row.get("docstring") or "").strip(),
                    "function_source": (row.get("text") or "").strip(),
                    "called_by": called_by,
                    "calls": calls,
                }
            )
        return results

    async def _query_fsm_context(
        self,
        project_id: str,
        fsm: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Query the Neo4j graph for all context data for a single FSM.

        Returns a dict with keys:
          functions, events_source, event_names, unconditional_handlers,
          init_states, states, event_triggering_points, implemented_templates.

        Structural FSM data (events, states, unconditional_handlers) is
        gathered via :meth:`_query_fsm_structure_for_node` so the logic is
        defined in exactly one place.  If the bank has no direct structure,
        the method falls back to a template that itself implements ``fsm``
        before querying entry points — ensuring entry point resolution uses
        the correct (possibly template-derived) event names.
        """
        fsm_id = fsm["node_id"]
        fsm_short_name = self._short_name(fsm.get("name", ""))

        # ---- a. FSM-level functions and template list (independent queries) --
        fsm_functions, implemented_templates = await asyncio.gather(
            self._query_functions_for_node(project_id, fsm_id),
            self._query_implemented_templates(project_id, fsm_id),
        )

        # ---- b–e. Structural FSM data via shared helper ---------------------
        struct = await self._query_fsm_structure_for_node(project_id, fsm_id)

        event_group_node_id = struct["event_group_node_id"]
        events_source = struct["events_source"]
        event_names = struct["event_names"]
        unconditional_handlers = struct["unconditional_handlers"]
        init_states = struct["init_states"]
        states = struct["states"]

        # ---- f. Fallback: if the bank has no direct events/states/init_states,
        #         look for FSM structure in a base template that itself implements
        #         the fsm template.  This happens when a shared DML template
        #         (e.g. "template my_fsm is fsm { ... }") defines all states and
        #         events and the bank only carries "is my_fsm".
        #         NOTE: fallback runs BEFORE entry-point lookup so that
        #         _query_event_triggering_points uses the correct (template-derived) event names.
        if not event_group_node_id and not init_states and not states:
            for tmpl in implemented_templates:
                if not tmpl.get("implements_fsm"):
                    continue
                tmpl_struct = await self._query_fsm_structure_for_node(
                    project_id, tmpl["id"]
                )
                if (
                    tmpl_struct["event_group_node_id"]
                    or tmpl_struct["init_states"]
                    or tmpl_struct["states"]
                ):
                    event_group_node_id = tmpl_struct["event_group_node_id"]
                    events_source = tmpl_struct["events_source"]
                    event_names = tmpl_struct["event_names"]
                    unconditional_handlers = tmpl_struct["unconditional_handlers"]
                    init_states = tmpl_struct["init_states"]
                    states = tmpl_struct["states"]
                    logger.debug(
                        f"AnalyzeFsmTool: fsm='{fsm_short_name}' has no direct FSM structure; "
                        f"falling back to template '{tmpl['name']}'"
                    )
                    break

        # ---- g. Entry points (uses final event_names after fallback) ---------
        event_triggering_points = await self._query_event_triggering_points(
            project_id, fsm_short_name, event_names
        )

        return {
            "functions": fsm_functions,
            "events_source": events_source,
            "event_names": event_names,
            "event_group_node_id": event_group_node_id,
            "unconditional_handlers": unconditional_handlers,
            "init_states": init_states,
            "states": states,
            "event_triggering_points": event_triggering_points,
            "implemented_templates": implemented_templates,
        }

    async def _query_event_handlers_for_state(
        self,
        project_id: str,
        state_id: str,
    ) -> List[Dict[str, Any]]:
        """Return all event handlers (fsm_event_handler groups) inside a state node.

        Each handler dict includes its name, docstring, and all FUNCTION children
        with call chains.  The ``handle`` function (if present) is flagged.
        """
        handler_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (state:NODE {repoId: $project_id, node_id: $state_id})
                  -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            WHERE t.name ENDS WITH ':fsm_event_handler' OR t.name = 'fsm_event_handler'
            RETURN DISTINCT g.node_id AS id, g.name AS name, g.text AS text,
                   g.docstring AS docstring, g.file_path AS file_path
            ORDER BY g.name
            """,
            {"project_id": project_id, "state_id": state_id},
        )

        handlers = []
        for row in handler_rows:
            hid = row.get("id", "")
            short_name = self._short_name(row.get("name", ""))

            # The handler group's leaf name IS the event name it responds to.
            # DML post_init() binds handlers to event triggers by matching names:
            # "group power_on is fsm_event_handler" handles the "power_on" event.
            event_name = short_name.rsplit(".", 1)[-1]

            fns = await self._query_functions_for_node(project_id, hid)
            # Flag the `handle` function
            for fn in fns:
                fn["is_handle"] = fn["name"] in ("handle",) or fn["name"].endswith(
                    ".handle"
                )

            handlers.append(
                {
                    "node_id": hid,
                    "name": short_name,
                    "event_name": event_name,
                    "file_path": (row.get("file_path") or "").strip(),
                    "docstring": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                    "functions": fns,
                }
            )
        return handlers

    async def _query_unconditional_handlers(
        self,
        project_id: str,
        fsm_id: str,
    ) -> List[Dict[str, Any]]:
        """Return all unconditional event handlers directly inside the FSM bank.

        An ``fsm_unconditional_event_handler`` GROUP is placed directly inside the
        FSM BANK (not inside any state).  Its ``handle()`` fires for the named event
        regardless of ``current_state``.  During dispatch, unconditional handlers
        are checked BEFORE state-scoped handlers.

        The handler group's leaf name IS the event name it responds to — DML binds
        handlers to triggers by name during ``post_init()``.
        """
        handler_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (fsm:NODE {repoId: $project_id, node_id: $fsm_id})
                  -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            WHERE t.name ENDS WITH ':fsm_unconditional_event_handler'
               OR t.name = 'fsm_unconditional_event_handler'
            RETURN DISTINCT g.node_id AS id, g.name AS name, g.text AS text,
                   g.docstring AS docstring, g.file_path AS file_path
            ORDER BY g.name
            """,
            {"project_id": project_id, "fsm_id": fsm_id},
        )

        handlers = []
        for row in handler_rows:
            hid = row.get("id", "")
            short_name = self._short_name(row.get("name", ""))
            event_name = short_name.rsplit(".", 1)[-1]

            fns = await self._query_functions_for_node(project_id, hid)
            for fn in fns:
                fn["is_handle"] = fn["name"] in ("handle",) or fn["name"].endswith(
                    ".handle"
                )

            handlers.append(
                {
                    "node_id": hid,
                    "name": short_name,
                    "event_name": event_name,
                    "file_path": (row.get("file_path") or "").strip(),
                    "docstring": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                    "functions": fns,
                }
            )
        return handlers

    async def _query_implemented_templates(
        self,
        project_id: str,
        fsm_id: str,
    ) -> List[Dict[str, Any]]:
        """Return TEMPLATE nodes that the FSM bank IMPLEMENTS (excluding the base fsm template).

        Each result dict has keys: id, name, docstring, text, implements_fsm.
        ``implements_fsm`` is True when the template itself also implements the
        ``fsm`` template, meaning it is a reusable FSM base template that may carry
        its own events group, init_states, states, and unconditional handlers.
        """
        rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (fsm:NODE {repoId: $project_id, node_id: $fsm_id})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            WHERE NOT (t.name ENDS WITH ':fsm' OR t.name = 'fsm')
            OPTIONAL MATCH (t)-[:IMPLEMENTS]->(ft:NODE {type: 'TEMPLATE'})
            WHERE ft.name ENDS WITH ':fsm' OR ft.name = 'fsm'
            WITH t, count(ft) AS fsm_count
            RETURN t.node_id AS id, t.name AS name,
                   t.docstring AS docstring, t.text AS text,
                   t.file_path AS file_path,
                   fsm_count > 0 AS implements_fsm
            ORDER BY t.name
            """,
            {"project_id": project_id, "fsm_id": fsm_id},
        )
        return [
            {
                "id": (r.get("id") or "").strip(),
                "name": (r.get("name") or "").strip(),
                "docstring": (r.get("docstring") or "").strip(),
                "text": (r.get("text") or "").strip(),
                "file_path": (r.get("file_path") or "").strip(),
                "implements_fsm": bool(r.get("implements_fsm")),
            }
            for r in rows
            if (r.get("id") or "").strip()
        ]

    async def _query_fsm_structure_for_node(
        self,
        project_id: str,
        node_id: str,
    ) -> Dict[str, Any]:
        """Query FSM structural elements (events, init_states, states,
        unconditional_handlers) owned by *node_id*.

        Runs the same graph queries as ``_query_fsm_context`` but targeting an
        arbitrary node — typically a TEMPLATE node.  Used as a fallback when the
        FSM bank has no direct CONTAINS edges to events or states because the
        structure is declared in a shared base template.

        Returns a dict with keys:
          event_group_node_id, events_source, event_names,
          unconditional_handlers, init_states, states.
        """
        pid = {"project_id": project_id, "fsm_id": node_id}

        events_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $fsm_id})
                  -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
            WHERE g.name ENDS WITH '.events'
            RETURN g.node_id AS node_id, g.text AS text
            LIMIT 1
            """,
            pid,
        )
        event_group_node_id: str = (
            (events_rows[0].get("node_id") or "").strip() if events_rows else ""
        )
        events_source = (
            (events_rows[0].get("text") or "").strip() if events_rows else ""
        )
        event_names: List[str] = re.findall(
            r"\bgroup\s+(\w+)\s*(?:\[[^\]]*\])?\s*(?:is\s+\w+\s*)?[;{]", events_source
        )

        unconditional_handlers = await self._query_unconditional_handlers(
            project_id, node_id
        )

        init_state_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $fsm_id})
                  -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            WHERE t.name ENDS WITH ':fsm_init_state' OR t.name = 'fsm_init_state'
            RETURN DISTINCT g.node_id AS id, g.name AS name, g.text AS text,
                   g.docstring AS docstring, g.file_path AS file_path
            ORDER BY g.name
            """,
            pid,
        )
        state_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (n:NODE {repoId: $project_id, node_id: $fsm_id})
                  -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
            WHERE (t.name ENDS WITH ':fsm_state' OR t.name = 'fsm_state')
              AND NOT (t.name ENDS WITH ':fsm_init_state' OR t.name = 'fsm_init_state')
            RETURN DISTINCT g.node_id AS id, g.name AS name, g.text AS text,
                   g.docstring AS docstring, g.file_path AS file_path
            ORDER BY g.name
            """,
            pid,
        )

        init_ids_tmpl: Set[str] = {r.get("id", "") for r in init_state_rows}

        async def _enrich(row: Dict[str, Any], is_init: bool) -> Dict[str, Any]:
            sid = row.get("id", "")
            handlers = await self._query_event_handlers_for_state(project_id, sid)
            return {
                "node_id": sid,
                "name": self._short_name(row.get("name", "")),
                "file_path": (row.get("file_path") or "").strip(),
                "docstring": (row.get("docstring") or "").strip(),
                "source": (row.get("text") or "").strip(),
                "is_init": is_init,
                "event_handlers": handlers,
            }

        init_states_tmpl = list(
            await asyncio.gather(*[_enrich(r, True) for r in init_state_rows])
        )
        states_tmpl = list(
            await asyncio.gather(
                *[
                    _enrich(r, False)
                    for r in state_rows
                    if r.get("id", "") not in init_ids_tmpl
                ]
            )
        )

        return {
            "event_group_node_id": event_group_node_id,
            "events_source": events_source,
            "event_names": event_names,
            "unconditional_handlers": unconditional_handlers,
            "init_states": init_states_tmpl,
            "states": states_tmpl,
        }

    async def _query_event_triggering_points(
        self,
        project_id: str,
        fsm_short_name: str,
        event_names: List[str],
    ) -> List[Dict[str, Any]]:
        """Find FUNCTION nodes that trigger the FSM by calling run_now/run_delayed.

        For every event name in *event_names* three Cypher text-search queries
        are issued against ``fn.text`` (the stored DML source code):

          * ``events.<event>.run_now``
          * ``events.<event>.run_delayed``
          * ``events.<event>.run_delayed_override``

        WHY CYPHER TEXT SEARCH INSTEAD OF VECTOR SEARCH
        ------------------------------------------------
        The ``docstring_embedding`` vector index stores embeddings of
        LLM-generated *docstrings*, not source code.  A function that calls
        ``events.q_req_b_high.run_now()`` in its body has that pattern in
        ``fn.text``; its auto-generated docstring may say something abstract
        like "Initiates the Q-channel request" — the identifier never appears.
        Vector similarity on the query string is therefore near zero and returns
        the wrong nodes.  Exact substring search on ``fn.text`` is the correct
        mechanism for finding call sites.

        When *fsm_short_name* is non-empty it is also required to appear in
        ``fn.text``, narrowing results to functions that explicitly reference
        that specific FSM bank (e.g. ``power_ctrl.events.q_req_b_high.run_now``).

        All pattern searches run in parallel via ``asyncio.gather``.
        Results are deduplicated on the ``(node_id, event_name)`` pair.

        Returns an empty list immediately when *event_names* is empty.
        """
        if not event_names:
            logger.error(
                f"AnalyzeFsmTool._query_event_triggering_points: no event names found for FSM '{fsm_short_name}', "
                "skipping entry point queries"
            )
            return []

        # Build tagged query list: (event_name, pattern)
        tagged_queries: List[Tuple[str, str]] = []
        for ev in event_names:
            tagged_queries.append((ev, f"events.{ev}.run_now"))
            tagged_queries.append((ev, f"events.{ev}.run_delayed"))
            tagged_queries.append((ev, f"events.{ev}.run_delayed_override"))

        cypher_with_fsm = """
            MATCH (fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            WHERE fn.text CONTAINS $pattern
              AND fn.text CONTAINS $fsm_name
            RETURN fn.node_id   AS node_id,
                   fn.name      AS name,
                   fn.file_path AS file_path,
                   fn.text      AS text,
                   fn.type      AS type
            ORDER BY fn.name
        """
        cypher_no_fsm = """
            MATCH (fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            WHERE fn.text CONTAINS $pattern
            RETURN fn.node_id   AS node_id,
                   fn.name      AS name,
                   fn.file_path AS file_path,
                   fn.text      AS text,
                   fn.type      AS type
            ORDER BY fn.name
        """

        def _text_search(pattern: str) -> List[Dict[str, Any]]:
            if fsm_short_name:
                return self._run_cypher(
                    cypher_with_fsm,
                    {
                        "project_id": project_id,
                        "pattern": pattern,
                        "fsm_name": fsm_short_name,
                    },
                )
            return self._run_cypher(
                cypher_no_fsm,
                {"project_id": project_id, "pattern": pattern},
            )

        all_hits = await asyncio.gather(
            *[
                asyncio.to_thread(_text_search, pattern)
                for _, pattern in tagged_queries
            ],
            return_exceptions=True,
        )

        # Collect unique (node_id, event_name) candidates from FUNCTION nodes.
        # Cypher already constrains type='FUNCTION', so no redundant type check.
        seen: Set[Tuple[str, str]] = set()
        event_triggering_points: List[Dict[str, Any]] = []

        for (event_name, pattern), hits in zip(tagged_queries, all_hits):
            if isinstance(hits, BaseException):
                logger.debug(
                    f"AnalyzeFsmTool._query_event_triggering_points: "
                    f"pattern='{pattern}' search failed: {hits}"
                )
                continue
            for item in hits:
                nid = (item.get("node_id") or "").strip()
                if not nid:
                    continue
                dedup_key = (nid, event_name)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                event_triggering_points.append(
                    {
                        "node_id": nid,
                        "name": self._short_name(item.get("name", "")),
                        "file_path": (item.get("file_path") or "").strip(),
                        "text": (item.get("text") or "").strip(),
                        "event_name": event_name,
                    }
                )

        logger.debug(
            f"AnalyzeFsmTool._query_event_triggering_points: fsm='{fsm_short_name}' "
            f"{len(event_names)} event(s) × 3 patterns → {len(event_triggering_points)} entry points"
        )
        return event_triggering_points

    # ------------------------------------------------------------------
    # Context renderer (text for LLM prompt)
    # ------------------------------------------------------------------

    def _render_function(
        self,
        fn: Dict[str, Any],
        indent: str = "",
        label: Optional[str] = None,
    ) -> List[str]:
        """Render one function dict as text lines."""
        lines: List[str] = []
        fn_label = label or fn.get("name", "")
        flag = " [handle — state-transition handler]" if fn.get("is_handle") else ""
        fpath = fn.get("file_path", "")
        fpath_tag = f"  [file: {fpath}]" if fpath else ""
        lines.append(f"{indent}--- FUNCTION: {fn_label}{flag}{fpath_tag} ---")
        if fn.get("description"):
            lines.append(f"{indent}Description: {fn['description']}")
        src = fn.get("function_source", "").strip()
        if src:
            for line in src.splitlines():
                lines.append(f"{indent}{line}")
        for c in fn.get("called_by", []):
            suffix = f" — {c['description']}" if c.get("description") else ""
            cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
            lines.append(f"{indent}[called-by] {c['name']}{cfpath}{suffix}")
            if c.get("source"):
                for line in c["source"].splitlines():
                    lines.append(f"{indent}  {line}")
        for c in fn.get("calls", []):
            suffix = f" — {c['description']}" if c.get("description") else ""
            cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
            lines.append(f"{indent}[calls] {c['name']}{cfpath}{suffix}")
            if c.get("source"):
                for line in c["source"].splitlines():
                    lines.append(f"{indent}  {line}")
        return lines

    def _build_context_text(
        self,
        fsm: Dict[str, Any],
        context: Dict[str, Any],
    ) -> str:
        """Render the full FSM context as a text block for the LLM prompt."""
        lines: List[str] = []

        # Implemented templates (excluding the base fsm template)
        impl_templates = context.get("implemented_templates", [])
        if impl_templates:
            lines.append("== IMPLEMENTED TEMPLATES ==")
            lines.append(
                "These DML templates are inherited by this FSM bank (the base 'fsm' "
                "template is excluded).  Templates marked [provides FSM structure] "
                "define the bank's states and events when the bank itself has none."
            )
            for tmpl in impl_templates:
                tmpl_short = self._short_name(tmpl.get("name", ""))
                role_note = (
                    " [provides FSM structure]" if tmpl.get("implements_fsm") else ""
                )
                fpath = tmpl.get("file_path", "")
                fpath_tag = f"  [file: {fpath}]" if fpath else ""
                lines.append(f"\n[TEMPLATE] {tmpl_short}{role_note}{fpath_tag}")
                if tmpl.get("docstring"):
                    lines.append(f"  Description: {tmpl['docstring']}")
                if tmpl.get("text"):
                    lines.append("  Source:")
                    for line in tmpl["text"].splitlines():
                        lines.append(f"  {line}")

        # Events
        lines.append("\n== EVENTS ==" if impl_templates else "== EVENTS ==")
        lines.append(
            "Each entry in 'events' is an fsm_event_trigger.  External code fires"
            " events via run_now() (immediate) or run_delayed() (posted to the"
            " Simics time queue).  The FSM routes each event to matching"
            " unconditional handlers first, then to the current-state handler."
        )
        event_names = context.get("event_names", [])
        if event_names:
            for ev in event_names:
                lines.append(f"  event: {ev}")
        else:
            lines.append("  (no event declarations found in source)")
        # events_source = context.get("events_source", "")
        # if events_source:
        #     lines.append("\nEvents group DML source:")
        #     lines.append(events_source)

        # Unconditional event handlers
        unconditional = context.get("unconditional_handlers", [])
        if unconditional:
            lines.append("\n== UNCONDITIONAL EVENT HANDLERS ==")
            lines.append(
                "These handlers respond to their named event regardless of"
                " current_state.  They are checked BEFORE state-scoped handlers"
                " during dispatch and fire even while the FSM is in any state."
            )
            for h in unconditional:
                lines.append(f"\n[UNCONDITIONAL HANDLER for event '{h['event_name']}']")
                if h.get("file_path"):
                    lines.append(f"  file: {h['file_path']}")
                if h.get("docstring"):
                    lines.append(f"  Description: {h['docstring']}")
                if h.get("source"):
                    lines.append(f"  Source:\n{h['source']}")
                for fn in h.get("functions", []):
                    lines.extend(self._render_function(fn, indent="  "))

        # States (init + regular combined)
        lines.append("\n== STATES ==")
        lines.append(
            "Exactly one fsm_init_state is required; it is marked [init] below."
            "  On startup, init() calls set_fsm_state() on it, setting"
            " current_state to this state."
        )
        init_states = context.get("init_states", [])
        states = context.get("states", [])
        all_states = [(st, True) for st in init_states] + [(st, False) for st in states]
        if all_states:
            for st, is_init in all_states:
                init_tag = " [init]" if is_init else ""
                lines.append(f"\n[STATE] {st['name']}{init_tag}")
                if st.get("file_path"):
                    lines.append(f"  file: {st['file_path']}")
                if st.get("docstring"):
                    lines.append(f"  Description: {st['docstring']}")
                if st.get("source"):
                    lines.append(f"  Source:\n{st['source']}")
                for h in st.get("event_handlers", []):
                    lines.append(
                        f"\n  [event_handler for '{h['event_name']}'"
                        f" — active only when current_state={st['name']}]"
                    )
                    if h.get("file_path"):
                        lines.append(f"    file: {h['file_path']}")
                    if h.get("docstring"):
                        lines.append(f"    Description: {h['docstring']}")
                    for fn in h.get("functions", []):
                        lines.extend(self._render_function(fn, indent="    "))
        else:
            lines.append("  (no states found)")

        # FSM-level functions
        fsm_fns = context.get("functions", [])
        if fsm_fns:
            lines.append("\n== FSM-LEVEL FUNCTIONS ==")
            for fn in fsm_fns:
                lines.extend(self._render_function(fn))

        # Entry points
        event_triggering_points = context.get("event_triggering_points", [])
        if event_triggering_points:
            lines.append("\n== ENTRY POINTS (external code that fires FSM events) ==")
            lines.append(
                "These FUNCTION nodes call run_now() or run_delayed() on this"
                " FSM's events, driving the FSM from outside the bank:"
            )
            for ep in event_triggering_points:
                lines.append(f"\n  [entry-point] {ep.get('name', '')}")
                if ep.get("file_path"):
                    lines.append(f"    file: {ep['file_path']}")
                if ep.get("event_name"):
                    lines.append(f"    → fires event: {ep['event_name']}")
                if ep.get("text"):
                    lines.append("    Source:")
                    for src_line in ep["text"].splitlines():
                        lines.append(f"      {src_line}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # LLM prompt
    # ------------------------------------------------------------------

    def _build_prompt(
        self,
        fsm: Dict[str, Any],
        device_name: str,
        context_text: str,
    ) -> str:
        fsm_name = self._short_name(fsm.get("name", ""))
        fsm_doc = (fsm.get("docstring") or "").strip()
        doc_section = f"\nDocstring: {fsm_doc}\n" if fsm_doc else ""

        return f"""\
You are a Simics DML hardware model analyst.

SIMICS FSM ABSTRACTION — BACKGROUND
------------------------------------
  States: GROUP children of the FSM bank implementing fsm_init_state (exactly one,
          set on startup) or fsm_state. Handler group leaf name = event name it handles.
  Events: GROUPs under the 'events' sub-group → each is an fsm_event_trigger.
  Dispatch: unconditional handlers (any state) checked first → current-state handler.
  Transition: handle() calls <target>.set_fsm_state(); run_now()=sync, run_delayed()=queued.
  Multi-wait: fsm_handle_after_all_events fires action only after all state handlers fired.
  Array events: group ev[i < N] — index carries integer payload into FSM.

DEVICE AND FSM
--------------
Device: {device_name}
FSM:    {fsm_name}{doc_section}
FSM CONTEXT
-----------
{context_text}

TASKS
-----
Using ONLY the information above, complete all four tasks:

1. flowchart
   Draw a Mermaid ``stateDiagram-v2`` diagram of this FSM.
   Requirements:
   - Mark the initial state: ``[*] --> <init_state_name>``
   - For each state-scoped event handler in a state, determine the transition
     target from the ``set_fsm_state()`` call inside ``handle()``:
         ``<source_state> --> <dest_state> : <event_name>``
     If the target is undeterminable from the code shown, draw a self-loop with
     a ``?`` label.
   - For each unconditional handler, show the transition applying from EVERY
     state using a note or the ``[unconditional]`` annotation:
         ``<any_state> --> <dest_state> : <event_name> [unconditional]``
   - Include ALL states (init + regular) and ALL events visible in the context.
   - For array events, label transitions with the base event name and annotate
     the index where relevant (e.g., ``power_on[i]``).
   - Output ONLY the Mermaid block (no surrounding markdown fences).
   Example:
     stateDiagram-v2
       [*] --> off
       off --> on : power_on
       on --> off : power_off
       on --> off : reset [unconditional]
       off --> off : reset [unconditional]

2. feature
   Write exactly 5–10 sentences (no more, no bullet lists, no headers) describing:
   (a) what hardware capability or protocol this FSM models,
   (b) what each state (use the actual state names) represents as a hardware condition,
   (c) what each event (use the actual event names) represents as a hardware signal
       or action and which state transitions it causes,
   (d) if unconditional handlers exist, what cross-cutting hardware role they play,
   (e) how the FSM drives device behavior end-to-end.
   Use precise hardware-architecture language. Do not cite DML/Simics internal API
   names (set_fsm_state, run_now, run_delayed) — translate to hardware meaning.
   Write "N/A" if the context provides no meaningful hardware information.

3. keywords
   List 2-5 short hardware concept or signal names that best characterise the
   hardware capability this FSM implements.

   Rules (strictly enforced):
   - Use consistent hyphenated kebab-case (e.g. "power-gating" not "power gating").
   - Only include hardware concepts DIRECTLY relevant to this FSM's function:
     signal names, protocol standards, power domains, clocking terms, hardware
     handshake names, state-machine names.
   - MUST contain 2–5 entries — no more, no fewer.
   Do NOT include:
     - The FSM's own name or other node names.
     - Generic structural terms: 'state-machine', 'fsm', 'state', 'event',
       'transition', 'handler'.
     - Generic hardware meta-descriptors: 'hardware-capability', 'hardware-feature',
       'hardware-interface', 'hardware-signal'.  Name the SPECIFIC signal or protocol.
     - Negative meta-descriptors: 'no side effect', 'passive'.
     - Platform or tool names: 'Simics', 'DML', 'OSDML' — STRICTLY FORBIDDEN.
     - DML internal function names, template names, or variable names.
     - Software artifacts: 'state-variable', 'software-state', 'callback'.
   Examples: ["Q-channel", "Q-active"], ["power-gating", "PKGC"],
             ["reset-handshake", "warm-reset"], ["clock-gating", "idle-detect"].

4. code_map
   For each source file visible in the FSM CONTEXT above, add one or more lines:
     Defines: <file_path> — <state/event/method/variable declared in that file>
     Uses:    <file_path> — <template/method/register it calls or instantiates>
   Optionally include a short code snippet per file (critical DML lines only):
     ```
     // <file_path>: <method_name>
     <critical DML lines — omit boilerplate>
     ```
   If no source files are visible: N/A

Populate all four fields in your structured response.
"""

    # ------------------------------------------------------------------
    # Map-reduce LLM pipeline
    # ------------------------------------------------------------------

    async def _map_reduce_llm(
        self,
        fsm: Dict[str, Any],
        device_name: str,
        context: Dict[str, Any],
        chunk_limit: int,
        batch_size: int,
        max_retries: int,
    ) -> FsmAnalysisOutput:
        """Analyse an FSM with many states via a map-reduce strategy.

        Map phase  — the combined list of init_states + states is split into
                     chunks of *chunk_limit* nodes.  Each chunk is sent to the
                     LLM independently (up to *batch_size* chunks in parallel).
                     Shared context (events, FSM-level functions, entry points)
                     is included in every chunk prompt.

        Reduce phase — the partial ``FsmAnalysisOutput`` objects from all chunks
                       are fed back to the LLM to be merged into one coherent
                       final ``FsmAnalysisOutput``.
        """
        all_states: List[Dict[str, Any]] = list(context.get("init_states", [])) + list(
            context.get("states", [])
        )
        shared_context = {
            "functions": context.get("functions", []),
            "events_source": context.get("events_source", ""),
            "event_names": context.get("event_names", []),
            "unconditional_handlers": context.get("unconditional_handlers", []),
            "event_triggering_points": context.get("event_triggering_points", []),
        }

        state_chunks = [
            all_states[i : i + chunk_limit]
            for i in range(0, len(all_states), chunk_limit)
        ]
        n_chunks = len(state_chunks)
        logger.info(
            f"AnalyzeFsmTool: map-reduce for fsm='{self._short_name(fsm.get('name', ''))}': {len(all_states)} states → {n_chunks} chunks "
            f"(chunk_limit={chunk_limit}, batch_size={batch_size})"
        )

        async def _map_chunk(
            chunk_idx: int, state_chunk: List[Dict[str, Any]]
        ) -> FsmAnalysisOutput:
            chunk_context = {
                **shared_context,
                "init_states": [s for s in state_chunk if s.get("is_init")],
                "states": [s for s in state_chunk if not s.get("is_init")],
            }
            context_text = self._build_context_text(fsm, chunk_context)
            note = (
                f"\n\nNOTE: This is CHUNK {chunk_idx + 1} of {n_chunks} "
                "(partial context — only a subset of states is shown).\n"
                "Produce a PARTIAL flowchart and feature description covering "
                "ONLY the states listed above.  A separate reduce pass will "
                "merge all chunks into the final output."
            )
            prompt = self._build_prompt(fsm, device_name, context_text) + note
            return await self._call_llm(prompt, max_retries)

        # Map — run chunks in parallel batches of batch_size
        partial_outputs: List[FsmAnalysisOutput] = []
        for batch_start in range(0, n_chunks, batch_size):
            batch_chunks = state_chunks[batch_start : batch_start + batch_size]
            batch_results = await asyncio.gather(
                *[
                    _map_chunk(batch_start + i, chunk)
                    for i, chunk in enumerate(batch_chunks)
                ],
            )
            partial_outputs.extend(batch_results)
            logger.info(
                f"AnalyzeFsmTool: map-reduce chunks {batch_start}–{batch_start + len(batch_chunks) - 1} done"
            )

        # Reduce — single call to merge all partials
        if len(partial_outputs) == 1:
            return partial_outputs[0]

        reduce_prompt = self._build_reduce_prompt(
            fsm, device_name, context, partial_outputs
        )
        logger.info(
            f"AnalyzeFsmTool: map-reduce reduce pass for fsm='{self._short_name(fsm.get('name', ''))}' ({len(partial_outputs)} partials)"
        )
        return await self._call_llm(reduce_prompt, max_retries)

    def _build_reduce_prompt(
        self,
        fsm: Dict[str, Any],
        device_name: str,
        context: Dict[str, Any],
        partial_outputs: List[FsmAnalysisOutput],
    ) -> str:
        """Build the reduce-phase prompt that merges partial FSM analyses."""
        fsm_name = self._short_name(fsm.get("name", ""))
        all_state_names: List[str] = [
            self._short_name(s.get("name", "")) for s in context.get("init_states", [])
        ] + [self._short_name(s.get("name", "")) for s in context.get("states", [])]
        all_events = context.get("event_names", [])

        parts: List[str] = []
        for i, out in enumerate(partial_outputs, 1):
            kws = ", ".join(out.keywords) if out.keywords else "(none)"
            parts.append(
                f"--- PARTIAL ANALYSIS {i} of {len(partial_outputs)} ---\n"
                f"Flowchart:\n{out.flowchart}\n\n"
                f"Feature description:\n{out.feature}\n\n"
                f"Keywords: {kws}\n"
                f"Code map:\n{out.code_map if out.code_map else '(none)'}\n"
            )

        states_line = (
            ", ".join(all_state_names) if all_state_names else "(see partials)"
        )
        events_line = ", ".join(all_events) if all_events else "(see partials)"

        return f"""\
You are a Simics DML hardware model analyst specialising in finite-state machines.

TASK
----
You have received {len(partial_outputs)} PARTIAL analyses of the FSM "{fsm_name}"
in device "{device_name}".  Each partial analysis covers a subset of the FSM's
states.  You must synthesise them into ONE coherent, complete final analysis.

COMPLETE STATE LIST : {states_line}
COMPLETE EVENT LIST : {events_line}

PARTIAL ANALYSES
----------------
{"".join(parts)}

SYNTHESIS INSTRUCTIONS
----------------------
1. flowchart
   Merge ALL partial flowcharts into a single complete Mermaid stateDiagram-v2.
   - Include every state and every event-driven transition from all partials.
   - Mark initial states with ``[*] --> <state_name>``.
   - Output ONLY the Mermaid block (no surrounding markdown fences).

2. feature
   Merge ALL partial feature descriptions into one coherent 5-10 sentence
   hardware-level description. Deduplicate repeated points; preserve every
   unique hardware insight. Reference the actual state names and event names.
   Apply the same style rules: hardware-architecture language, no hedging,
   no DML/Simics internal API names, no bullet lists or headers.
   Write "N/A" if no meaningful hardware information is present.

3. keywords
   Select 2-5 hardware concept keywords (hyphenated kebab-case) that best
   characterise the ENTIRE FSM across all partials.  Apply the same keyword
   rules as before (no FSM/state/event generic terms, no Simics/DML names,
   no meta-descriptors, must be 2-5 entries).

4. code_map
   Merge all partial code_map entries into a single deduplicated list.
   Format each line as either:
     Defines: <file_path> — <state/event/method/variable it declares>
     Uses:    <file_path> — <template/method/register it calls or instantiates>
   If none of the partials contained code_map data: N/A

Populate all four fields in your structured response.
"""

    # ------------------------------------------------------------------
    # Per-FSM analysis
    # ------------------------------------------------------------------

    async def _call_llm(
        self,
        prompt: str,
        max_retries: int = _MAX_LLM_RETRIES,
    ) -> FsmAnalysisOutput:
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
                        f"AnalyzeFsmTool._call_llm: attempt {attempt}/{max_retries} failed (will retry): {exc}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeFsmTool._call_llm: all {max_retries} attempts failed: {exc}"
                    )
        raise last_exc

    async def _analyse_fsm(
        self,
        storage,
        project_id: str,
        device_name: str,
        fsm: Dict[str, Any],
        chunk_limit: int = _DEFAULT_CHUNK_LIMIT,
        batch_size: int = _BATCH_SIZE,
        max_retries: int = _MAX_LLM_RETRIES,
    ) -> Dict[str, Any]:
        """Analyse one FSM node and return the result dict.

        Uses a direct single-LLM-call strategy when the total number of states
        does not exceed *chunk_limit*, and a map-reduce strategy otherwise.
        """
        fsm_name = self._short_name(fsm.get("name", fsm.get("node_id", "")))
        try:
            context = await self._query_fsm_context(project_id, fsm)

            # Choose direct or map-reduce based on state count vs chunk_limit
            total_states = len(context.get("init_states", [])) + len(
                context.get("states", [])
            )
            if total_states <= chunk_limit:
                # Direct path — single LLM call
                context_text = self._build_context_text(fsm, context)
                prompt = self._build_prompt(fsm, device_name, context_text)
                output = await self._call_llm(prompt, max_retries)
            else:
                # Map-reduce path — chunk states and merge
                logger.info(
                    f"AnalyzeFsmTool: fsm='{fsm_name}' has {total_states} states > chunk_limit={chunk_limit}, "
                    f"using map-reduce"
                )
                output = await self._map_reduce_llm(
                    fsm,
                    device_name,
                    context,
                    chunk_limit=chunk_limit,
                    batch_size=batch_size,
                    max_retries=max_retries,
                )

            keywords = [
                re.sub(r"\s+", "-", kw.strip().lower())
                for kw in output.keywords
                if kw.strip()
            ]
            storage.upsert_fsm_result(
                fsm["node_id"],
                name=fsm_name,
                docstring=(fsm.get("docstring") or "").strip(),
                event_names=context.get("event_names", []),
                init_states=[
                    {
                        "node_id": s["node_id"],
                        "name": s["name"],
                        "docstring": s["docstring"],
                    }
                    for s in context.get("init_states", [])
                ],
                states=[
                    {
                        "node_id": s["node_id"],
                        "name": s["name"],
                        "docstring": s["docstring"],
                    }
                    for s in context.get("states", [])
                ],
                event_triggering_points=[
                    {
                        "node_id": ep["node_id"],
                        "name": ep["name"],
                        "file_path": ep["file_path"],
                        "event_name": ep["event_name"],
                    }
                    for ep in context.get("event_triggering_points", [])
                ],
                unconditional_handlers=[
                    {
                        "node_id": h["node_id"],
                        "name": h["name"],
                        "event_name": h["event_name"],
                    }
                    for h in context.get("unconditional_handlers", [])
                ],
                flowchart=output.flowchart.strip(),
                feature=output.feature.strip(),
                keywords=keywords,
                code_map=output.code_map.strip() if output.code_map else "",
            )
            storage.mark_fsm_done(fsm["node_id"])

            logger.debug(f"AnalyzeFsmTool: done fsm='{fsm_name}' keywords={keywords}")
            return {
                "node_id": fsm["node_id"],
                "name": fsm_name,
                "docstring": (fsm.get("docstring") or "").strip(),
                "flowchart": output.flowchart.strip(),
                "feature": output.feature.strip(),
                "keywords": keywords,
                # structural node-id metadata (used by AnalyzeCapabilityTool)
                "event_group_node_id": context.get("event_group_node_id", ""),
                "event_names": context.get("event_names", []),
                "unconditional_handlers": [
                    {
                        "node_id": h["node_id"],
                        "name": h["name"],
                        "event_name": h["event_name"],
                    }
                    for h in context.get("unconditional_handlers", [])
                ],
                "init_states": [
                    {
                        "node_id": s["node_id"],
                        "name": s["name"],
                        "docstring": s["docstring"],
                    }
                    for s in context.get("init_states", [])
                ],
                "states": [
                    {
                        "node_id": s["node_id"],
                        "name": s["name"],
                        "docstring": s["docstring"],
                    }
                    for s in context.get("states", [])
                ],
                "event_triggering_points": [
                    {
                        "node_id": ep["node_id"],
                        "name": ep["name"],
                        "file_path": ep["file_path"],
                        "event_name": ep["event_name"],
                    }
                    for ep in context.get("event_triggering_points", [])
                ],
            }

        except Exception as exc:
            storage.mark_fsm_failed(fsm["node_id"], str(exc))
            logger.warning(f"AnalyzeFsmTool: failed to analyse fsm='{fsm_name}': {exc}")
            return {
                "node_id": fsm["node_id"],
                "name": fsm_name,
                "error": str(exc),
            }

    # ------------------------------------------------------------------

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# LangChain factory
# ---------------------------------------------------------------------------


def get_analyze_fsm_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeFsmTool."""
    tool = AnalyzeFsmTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeFsmTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeFsmInput,
    )
