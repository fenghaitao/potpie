"""analyze_event_tool.py — LLM analysis of Simics DML time events in a device.

For a given Simics DML device this tool:

  1. Retrieves all EVENT nodes from ``storage.structure['events']``.

  2. For each EVENT node, collects context from the Neo4j code graph:
       a. TEMPLATE nodes it IMPLEMENTS, with 1-hop fan-in FUNCTION nodes that
          REFERENCES the template's functions, and 1-hop fan-out FUNCTION nodes
          that the template's functions REFERENCES.
       b. All FUNCTION nodes CONTAINED by the EVENT, with 1-hop fan-in FUNCTION
          nodes that REFERENCES each function, and 1-hop fan-out FUNCTION nodes
          that each function REFERENCES.
       c. Semantic search results for four event management queries, all run
          in parallel:
            - ``"{event_name}.post"``   — call sites that schedule the event.
            - ``"{event_name}.remove"`` — call sites that remove it from the queue.
            - ``"{event_name}.posted"`` — call sites that check if it is queued.
            - ``"{event_name}.next"``   — call sites that read time-to-fire.

  3. Sends the assembled DML context to an LLM which produces:
       - feature:  5-8 sentence hardware reference entry covering what timer or
                   deferred action is modelled, what triggers it, what happens
                   on fire, when it is cancelled, and which files implement it.
       - keywords: 2-5 short hardware concept names characterising the event
                   (e.g. "watchdog-timeout", "periodic-interrupt",
                   "power-down-sequence").

  4. Persists results to device storage under ``event_items`` and merges
     keywords into the device-level ``capability_keywords``.

Output::

    {
      "device_name":    "<name>",
      "project_id":     "<uuid>",
      "total_events":   N,
      "done":           N,
      "failed":         N,
      "total_keywords": N,
      "status":         "complete"
    }

The full per-event analysis results (feature, keywords) are persisted to
device storage under ``event_items`` (keyed by node_id) and can be retrieved
via the storage API.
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

_BATCH_SIZE: int = 5
_MAX_CALLED_BY: int = 10
_MAX_CALLS: int = 10
_MAX_LLM_RETRIES: int = 3
_SEMANTIC_TOP_K: int = 10

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
Analyze the simulated hardware timing events in a Simics DML device and \
persist per-event feature descriptions and capability keywords to device storage.

For each EVENT node the tool determines:
  - feature:  5-8 sentence hardware reference entry covering what timer or
              deferred action is modelled, what triggers it, what happens on
              fire, when it is cancelled, and which files implement it
  - keywords: 2-5 short hardware concept names (e.g. "watchdog-timer",
              "periodic-interrupt", "power-down-sequence")

Context gathered per event:
  a. TEMPLATE nodes it IMPLEMENTS with 1-hop fan-in/fan-out FUNCTION call chains.
  b. FUNCTION nodes directly CONTAINED by the EVENT with 1-hop call chains.
  c. Semantic search for "{event_name}.post", "{event_name}.remove",
     "{event_name}.posted", and "{event_name}.next" to find all call sites
     that schedule, remove, guard, or time-query this event.

:param project_id:   string — Potpie project UUID.
:param device_name:  string — DML device name (case-insensitive partial match).
:param refresh:      bool   — When true, re-analyse all events (default false).
:param batch_size:   int    — Max parallel analyses per batch (default 5).

Returns a summary dict; full per-event results are persisted to device storage.
"""

# ---------------------------------------------------------------------------
# LLM output schema
# ---------------------------------------------------------------------------


class EventAnalysisOutput(BaseModel):
    """Structured output for a single DML event analysis."""

    feature: str = Field(
        description=(
            "5-8 sentence hardware reference entry describing: what hardware timer "
            "or deferred action this event models, what hardware conditions trigger "
            "scheduling it and what determines the delay, what happens when it fires "
            "(register updates, interrupts, FSM transitions; label as RECURRING if "
            "the body re-posts itself), under what conditions it is cancelled (omit "
            "if no remove callers), and which source files implement it.  "
            "Write as flowing prose — no headers, no bullet lists."
        )
    )
    keywords: List[str] = Field(
        description="2-5 short hardware concept names in hyphenated kebab-case."
    )
    code_map: str = Field(
        default="",
        description=(
            "Source-file index for this event.  Each line is either:\n"
            "  Defines: <file_path> — <event/method/variable it declares>\n"
            "  Uses:    <file_path> — <register/template/method it calls>\n"
            "Include every file referenced in the EVENT CONTEXT above.  Empty string if none."
        ),
    )


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class AnalyzeEventInput(BaseModel):
    project_id: str = Field(description="Potpie project UUID")
    device_name: str = Field(
        description="DML device name or partial name (case-insensitive match)"
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When true, reset all event records to 'pending' and re-analyse "
            "everything (default false — skip already-done records)."
        ),
    )
    batch_size: int = Field(
        default=_BATCH_SIZE,
        description=(
            f"Maximum number of events analysed in parallel per batch "
            f"(default {_BATCH_SIZE})"
        ),
    )


# ---------------------------------------------------------------------------
# Main tool class
# ---------------------------------------------------------------------------


class AnalyzeEventTool:
    """LLM analysis of all Simics DML time events in a device.

    Traversal paths used:
      EVENT -[:IMPLEMENTS]-> TEMPLATE
        FUNCTION -[:REFERENCES]-> TEMPLATE_FUNCTION  (fan-in)
        TEMPLATE_FUNCTION -[:REFERENCES]-> FUNCTION  (fan-out)
      EVENT -[:CONTAINS]-> FUNCTION
        FUNCTION -[:REFERENCES]-> EVENT_FUNCTION     (fan-in)
        EVENT_FUNCTION -[:REFERENCES]-> FUNCTION     (fan-out)
      semantic search: "{event_name}.post", "{event_name}.remove", "{event_name}.posted", "{event_name}.next"
    """

    name = "analyze_event"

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
            output_type=EventAnalysisOutput,
            instructions=(
                "You are a Simics DML hardware model analyst specialising in "
                "time-based events and hardware timing sequences.\n\n"
                "For each EVENT node, write a concise hardware reference entry: "
                "5-8 sentences covering what timer or deferred action it models, "
                "what hardware conditions trigger it and determine the delay, "
                "what happens when it fires (register updates, interrupts, FSM "
                "transitions; mark as RECURRING if it re-posts itself), when it "
                "is cancelled, and which files implement it.  "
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
        """Run the full event analysis pipeline (async)."""
        logger.info(
            f"AnalyzeEventTool: starting for device='{device_name}' "
            f"project_id={project_id} refresh={refresh}, batch_size={batch_size}"
        )
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        step_status = storage.get_step_status(PipelineStep.EVENT_ANALYSIS)
        try:
            # Guard: refuse to start a second concurrent run.
            if not refresh:
                if step_status == StepStatus.PROCESSING:
                    logger.info(
                        f"AnalyzeEventTool: event analysis already in progress "
                        f"for device='{device_name}'"
                    )
                    return {
                        "device_name": device_name,
                        "project_id": project_id,
                        "cached": False,
                        "status": StepStatus.PROCESSING,
                        "message": "Event analysis is already in progress. Please check result later.",
                    }

                # Fast path: return cached results when refresh is not requested and
                # the step is already marked READY with at least one done event record.
                if step_status == StepStatus.READY:
                    done_recs = storage.get_events_by_status(FsmStatus.DONE)
                    failed_recs = storage.get_events_by_status(FsmStatus.FAILED)
                    keyword_map = storage.get_capability_keywords()
                    if done_recs or storage.get_structure().get("no_events"):
                        logger.info(
                            f"AnalyzeEventTool: returning cached results "
                            f"({len(done_recs)} done) for device='{device_name}'"
                        )
                        return {
                            "device_name": device_name,
                            "project_id": project_id,
                            "total_events": len(done_recs) + len(failed_recs),
                            "done": len(done_recs),
                            "failed": len(failed_recs),
                            "total_keywords": len(keyword_map),
                            "cached": True,
                            "status": StepStatus.READY,
                            "message": f"Returned cached results for device '{device_name}'.",
                        }

            # Step 1 — ensure exploration is complete.
            # Re-explore only when structure is absent; refresh=True means
            # "re-analyse events from scratch" but does NOT force a structural
            # re-query — callers that need fresh graph data (e.g. AnalyzeCapabilityTool
            # with refresh_all=True) must invoke ExploreSimicsDeviceTool first.
            ready, missing = storage.structure_is_populated()
            if not ready and "events" in missing:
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

            # Check for confirmed-empty events section.
            structure = storage.get_structure()
            if structure.get("no_events"):
                storage.set_step_status(PipelineStep.EVENT_ANALYSIS, StepStatus.READY)
                storage.save()
                return {
                    "device_name": device_name,
                    "project_id": project_id,
                    "total_events": 0,
                    "done": 0,
                    "failed": 0,
                    "status_counts": {},
                    "cached": False,
                    "status": StepStatus.READY,
                    "message": f"No events found in device '{device_name}'.",
                }

            # Crash recovery: reset stuck 'processing' records.
            storage.set_step_status(PipelineStep.EVENT_ANALYSIS, StepStatus.PROCESSING)
            storage.reset_event_processing(all=refresh)
            storage.save()

            events: List[Dict[str, Any]] = structure.get("events", [])
            all_event_items = storage.all_events()
            # Build list of events needing analysis (skip already-done).
            to_analyse: List[Dict[str, Any]] = [
                ev
                for ev in events
                if all_event_items.get(ev["node_id"], {}).get("status")
                != FsmStatus.DONE
            ]
            already_done = len(events) - len(to_analyse)

            logger.info(
                f"AnalyzeEventTool: {len(events)} total event(s) "
                f"({already_done} already done, {len(to_analyse)} to analyse)"
            )

            # Step 2 — analyse in parallel batches.
            for batch_start in range(0, len(to_analyse), batch_size):
                batch = to_analyse[batch_start : batch_start + batch_size]

                for ev in batch:
                    storage.mark_event_processing(ev["node_id"])
                storage.save()

                await asyncio.gather(
                    *[
                        self._analyse_event(
                            storage=storage,
                            event=ev,
                            project_id=project_id,
                            device_name=device_name,
                        )
                        for ev in batch
                    ],
                    return_exceptions=False,
                )
                storage.save()
                logger.info(
                    f"AnalyzeEventTool: batch "
                    f"{batch_start}–{batch_start + len(batch) - 1} complete"
                )

            # Step 3 — merge event keywords into capability_keywords.
            done_recs = storage.get_events_by_status(FsmStatus.DONE)
            failed_recs = storage.get_events_by_status(FsmStatus.FAILED)

            keyword_map: Dict[str, List[Dict[str, str]]] = {}
            for rec in done_recs.values():
                event_ref = {
                    "node_id": rec.get("node_id", ""),
                    "name": rec.get("name", ""),
                    "type": "event",
                }
                for kw in rec.get("keywords") or []:
                    norm_kw = re.sub(r"\s+", "-", kw.strip().lower())
                    if norm_kw:
                        keyword_map.setdefault(norm_kw, []).append(event_ref)
            storage.remove_capability_keyword_nodes("event")
            storage.upsert_capability_keywords(keyword_map)
            storage.set_step_status(PipelineStep.EVENT_ANALYSIS, StepStatus.READY)
            storage.save()
            logger.info(
                f"AnalyzeEventTool: merged event keywords into capability_keywords "
                f"({len(keyword_map)} total keywords) for device='{device_name}'"
            )

            return {
                "device_name": device_name,
                "project_id": project_id,
                "total_events": len(events),
                "done": len(done_recs) + already_done,
                "failed": len(failed_recs),
                "total_keywords": len(keyword_map),
                "cached": False,
                "status": StepStatus.READY,
                "message": f"Event analysis complete for device '{device_name}'.",
            }

        except Exception as exc:
            for nid in list(storage.get_events_by_status(FsmStatus.PROCESSING)):
                storage.mark_event_failed(nid, f"aborted: {exc}")
            storage.set_step_status(PipelineStep.EVENT_ANALYSIS, StepStatus.FAILED)
            storage.save()
            logger.exception(
                f"AnalyzeEventTool: unexpected error for device='{device_name}' "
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

    async def _query_event_context(
        self,
        project_id: str,
        event: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Query Neo4j + semantic search for all context data for one EVENT node.

        Returns a dict with keys:
          templates, functions, post_callers, remove_callers,
          posted_callers, next_callers.
        """
        node_id = event["node_id"]
        event_name = self._short_name(event.get("name", ""))
        pid = {"project_id": project_id, "node_id": node_id}

        # ---- a. TEMPLATE nodes via IMPLEMENTS --------------------------------
        tmpl_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (ev:NODE {repoId: $project_id, node_id: $node_id})
                  -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE'})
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
            if tmpl_id in seen_tmpl_ids:
                continue
            seen_tmpl_ids.add(tmpl_id)

            # 1-hop fan-in: FUNCTIONs that REFERENCES the template's functions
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
                {**pid, "tmpl_id": tmpl_id, "limit": _MAX_CALLED_BY},
            )
            # 1-hop fan-out: FUNCTIONs that the template's functions REFERENCES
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
                {**pid, "tmpl_id": tmpl_id, "limit": _MAX_CALLS},
            )
            templates.append(
                {
                    "node_id": tmpl_id,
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

        # ---- b. FUNCTION nodes via CONTAINS ----------------------------------
        fn_rows = await asyncio.to_thread(
            self._run_cypher,
            """
            MATCH (ev:NODE {repoId: $project_id, node_id: $node_id})
                  -[:CONTAINS]->(fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            RETURN fn.node_id AS id, fn.name AS name, fn.text AS text,
                   fn.docstring AS docstring, fn.file_path AS file_path
            ORDER BY fn.name
            """,
            pid,
        )

        functions: List[Dict[str, Any]] = []
        for row in fn_rows:
            fn_id = row.get("id", "")
            fp = {**pid, "fn_id": fn_id}

            # 1-hop fan-in: FUNCTIONs that REFERENCES this function
            callers = await asyncio.to_thread(
                self._run_cypher,
                """
                MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                      -[:REFERENCES]->(fn:NODE {repoId: $project_id, node_id: $fn_id})
                RETURN DISTINCT caller.name AS name, caller.text AS text,
                       caller.docstring AS docstring, caller.file_path AS file_path
                ORDER BY caller.name
                LIMIT $limit
                """,
                {**fp, "limit": _MAX_CALLED_BY},
            )
            # 1-hop fan-out: FUNCTIONs that this function REFERENCES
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

        # ---- c. Cypher text-search for post / remove / posted / next callers ----
        # WHY TEXT SEARCH INSTEAD OF VECTOR SEARCH:
        # The docstring_embedding index stores embeddings of LLM-generated
        # docstrings, not source code.  Patterns like "<event>.post" appear only
        # in fn.text (DML source), so vector similarity on docstrings returns
        # near-zero scores and misses the real callers.  Exact CONTAINS on fn.text
        # is the correct mechanism for finding call sites.
        _cypher_text_search = """
            MATCH (fn:NODE {repoId: $project_id, type: 'FUNCTION'})
            WHERE fn.text CONTAINS $pattern
            RETURN fn.node_id   AS node_id,
                   fn.name      AS name,
                   fn.file_path AS file_path,
                   fn.type      AS type,
                   fn.text      AS text
            ORDER BY fn.name
        """

        def _text_search(pattern: str) -> List[Dict[str, Any]]:
            try:
                return self._run_cypher(
                    _cypher_text_search,
                    {"project_id": project_id, "pattern": pattern},
                )
            except Exception as exc:
                logger.debug(
                    f"AnalyzeEventTool._text_search: pattern={pattern!r} failed: {exc}"
                )
                return []

        post_hits, remove_hits, posted_hits, next_hits = await asyncio.gather(
            asyncio.to_thread(_text_search, f"{event_name}.post"),
            asyncio.to_thread(_text_search, f"{event_name}.remove"),
            asyncio.to_thread(_text_search, f"{event_name}.posted"),
            asyncio.to_thread(_text_search, f"{event_name}.next"),
        )

        def _dedup_hits(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            seen: Set[str] = set()
            out: List[Dict[str, Any]] = []
            for h in hits:
                nid = h.get("node_id", "")
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                out.append(
                    {
                        "node_id": nid,
                        "name": self._short_name(h.get("name", "")),
                        "file_path": (h.get("file_path") or "").strip(),
                        "type": h.get("type", ""),
                        "source_code": (h.get("text") or "").strip(),
                    }
                )
            return out

        return {
            "templates": templates,
            "functions": functions,
            "post_callers": _dedup_hits(post_hits),
            "remove_callers": _dedup_hits(remove_hits),
            "posted_callers": _dedup_hits(posted_hits),
            "next_callers": _dedup_hits(next_hits),
        }

    # ------------------------------------------------------------------
    # Context renderer (text for LLM prompt)
    # ------------------------------------------------------------------

    def _build_context_text(
        self,
        event: Dict[str, Any],
        context: Dict[str, Any],
    ) -> str:
        """Render the full event context as a text block for the LLM prompt."""
        lines: List[str] = []

        # Event node source text
        event_src = (event.get("text") or "").strip()
        event_fpath = (event.get("file_path") or "").strip()
        if event_src:
            header = "== EVENT NODE SOURCE =="
            if event_fpath:
                header += f"  [file: {event_fpath}]"
            lines.append(header)
            lines.append(event_src)

        # Implemented templates
        templates = context.get("templates", [])
        if templates:
            lines.append("\n== IMPLEMENTED TEMPLATES ==")
            for tmpl in templates:
                tmpl_short = self._short_name(tmpl.get("name", ""))
                fpath = tmpl.get("file_path", "")
                fpath_tag = f"  [file: {fpath}]" if fpath else ""
                lines.append(f"\n[TEMPLATE] {tmpl_short}{fpath_tag}")
                if tmpl.get("description"):
                    lines.append(f"  Description: {tmpl['description']}")
                if tmpl.get("source"):
                    lines.append("  Source:")
                    for line in tmpl["source"].splitlines():
                        lines.append(f"  {line}")
                for c in tmpl.get("called-by", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"  [called-by] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"    {line}")
                for c in tmpl.get("calls", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"  [calls] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"    {line}")

        # Event's own functions
        functions = context.get("functions", [])
        if functions:
            lines.append("\n== EVENT FUNCTIONS ==")
            for fn in functions:
                fpath = fn.get("file_path", "")
                fpath_tag = f"  [file: {fpath}]" if fpath else ""
                lines.append(f"\n--- FUNCTION: {fn.get('name', '')}{fpath_tag} ---")
                if fn.get("description"):
                    lines.append(f"Description: {fn['description']}")
                src = fn.get("function_source", "").strip()
                if src:
                    lines.append(src)
                for c in fn.get("called-by", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[called-by] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"  {line}")
                for c in fn.get("calls", []):
                    suffix = f" — {c['description']}" if c.get("description") else ""
                    cfpath = f" [file: {c['file_path']}]" if c.get("file_path") else ""
                    lines.append(f"[calls] {c['name']}{cfpath}{suffix}")
                    if c.get("source"):
                        for line in c["source"].splitlines():
                            lines.append(f"  {line}")

        # Post callers (code that schedules this event)
        post_callers = context.get("post_callers", [])
        if post_callers:
            lines.append("\n== POST CALLERS (code that schedules this event) ==")
            lines.append(
                "These nodes call <event>.post() to schedule this event on the "
                "Simics time queue or cycle queue, i.e., they start the hardware timer:"
            )
            for ep in post_callers:
                lines.append(f"  [{ep.get('type', 'NODE')}] {ep.get('name', '')}")
                if ep.get("file_path"):
                    lines.append(f"    file: {ep['file_path']}")
                if ep.get("source_code"):
                    for line in ep["source_code"].splitlines():
                        lines.append(f"    {line}")

        # Remove callers (code that removes this event before it fires)
        remove_callers = context.get("remove_callers", [])
        if remove_callers:
            lines.append("\n== REMOVE CALLERS (code that removes this event) ==")
            lines.append(
                "These nodes call <event>.remove() to remove this event from the "
                "Simics time queue before or cycle queue it fires, i.e., they abort the hardware timer:"
            )
            for ep in remove_callers:
                lines.append(f"  [{ep.get('type', 'NODE')}] {ep.get('name', '')}")
                if ep.get("file_path"):
                    lines.append(f"    file: {ep['file_path']}")
                if ep.get("source_code"):
                    for line in ep["source_code"].splitlines():
                        lines.append(f"    {line}")

        # Posted callers (code that checks whether this event is queued)
        posted_callers = context.get("posted_callers", [])
        if posted_callers:
            lines.append("\n== POSTED CALLERS (code that checks if event is queued) ==")
            lines.append(
                "These nodes call <event>.posted() to query whether this event is "
                "currently in the time queue, e.g., guard conditions or scheduling logic:"
            )
            for ep in posted_callers:
                lines.append(f"  [{ep.get('type', 'NODE')}] {ep.get('name', '')}")
                if ep.get("file_path"):
                    lines.append(f"    file: {ep['file_path']}")
                if ep.get("source_code"):
                    for line in ep["source_code"].splitlines():
                        lines.append(f"    {line}")

        # Next callers (code that reads time remaining until this event fires)
        next_callers = context.get("next_callers", [])
        if next_callers:
            lines.append(
                "\n== NEXT CALLERS (code that reads time or cycles remaining) =="
            )
            lines.append(
                "These nodes call <event>.next() to read the simulated time or cycles remaining "
                "until this event fires, e.g., timeout calculations or status registers:"
            )
            for ep in next_callers:
                lines.append(f"  [{ep.get('type', 'NODE')}] {ep.get('name', '')}")
                if ep.get("file_path"):
                    lines.append(f"    file: {ep['file_path']}")
                if ep.get("source_code"):
                    for line in ep["source_code"].splitlines():
                        lines.append(f"    {line}")

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # LLM prompt
    # ------------------------------------------------------------------

    def _build_prompt(
        self,
        event: Dict[str, Any],
        device_name: str,
        context_text: str,
    ) -> str:
        event_name = self._short_name(event.get("name", ""))
        event_doc = (event.get("docstring") or "").strip()
        doc_section = f"\nDocstring: {event_doc}\n" if event_doc else ""

        return f"""\
You are a Simics DML hardware model analyst.

SIMICS DML EVENT — BACKGROUND
------------------------------
  post(delay)      → schedule the event to fire after `delay` simulated seconds (start timer).
  remove()         → cancel a pending event before it fires (abort timer).
  event()/callback() → the method body executed on fire; models the hardware timer expiry response.
                     If it calls post() on itself → RECURRING / PERIODIC TIMER.
  posted()         → returns true if the event is currently pending (guard checks).
  next()           → returns simulated time remaining until fire (timeout status reads).
  Templates: simple_time_event (basic); hard_time_event (checkpoint-safe); custom_time_event (parameterised).

DEVICE AND EVENT
----------------
Device: {device_name}
Event:  {event_name}{doc_section}
EVENT CONTEXT
-------------
{context_text}

TASKS
-----
Using ONLY the information above, complete all three tasks:

1. feature
   Write 5-8 sentences (flowing prose, no headers, no bullet lists) covering:
   (a) what hardware timer or deferred action this event models,
   (b) what hardware conditions trigger scheduling it and what determines the delay,
   (c) what happens when it fires (register updates, signal assertions, FSM
       transitions, interrupt generation, downstream events; label as RECURRING if
       the event body re-posts itself and identify the period source),
   (d) when and why it is cancelled — omit entirely if no remove callers exist,
   (e) which source files contain the trigger sites and the fire body.

   If there is genuinely no meaningful context to describe, write "N/A".

2. keywords
   List 2-5 short hardware concept or signal names that best characterise the
   hardware timing capability this event implements.

   Rules (strictly enforced):
   - Use consistent hyphenated kebab-case (e.g. "watchdog-timeout").
   - Only include hardware concepts DIRECTLY relevant to this event's role:
     timer names, timeout types, power-management sequences, clock domains,
     interrupt types, or hardware protocol names.
   - MUST contain 2-5 entries — no more, no fewer.
   Do NOT include:
   - The event's own name or other node names.
   - Generic structural terms: 'event', 'timer', 'callback', 'queue'.
   - Generic hardware meta-descriptors: 'hardware-capability', 'hardware-event',
     'hardware-timer', 'hardware-timeout'. Name the SPECIFIC timer or action.
   - Platform or tool names: 'Simics', 'DML', 'OSDML' — STRICTLY FORBIDDEN.
   - DML internal function names, template names, or variable names.
   Examples: ["watchdog-timeout", "reset-trigger"],
             ["link-training-timer", "PCIe-timeout"],
             ["power-down-sequence", "clock-gate"].

3. code_map
   For each source file that appears in the EVENT CONTEXT above, add one or more lines:
     Defines: <file_path> — <event/method/variable declared in that file>
     Uses:    <file_path> — <register/template/method it calls or references>
   Include files from ALL context sections: EVENT NODE SOURCE, IMPLEMENTED TEMPLATES,
   EVENT FUNCTIONS, POST/REMOVE/POSTED/NEXT CALLERS.
   Optionally include a short code snippet per file (critical DML lines only):
     ```
     // <file_path>: <method_name>
     <critical DML lines — omit boilerplate>
     ```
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
    ) -> EventAnalysisOutput:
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
                        f"AnalyzeEventTool._call_llm: attempt {attempt}/{max_retries} "
                        f"failed (will retry): {exc}"
                    )
                else:
                    logger.warning(
                        f"AnalyzeEventTool._call_llm: all {max_retries} attempts failed: {exc}"
                    )
        raise last_exc

    # ------------------------------------------------------------------
    # Per-event analysis
    # ------------------------------------------------------------------

    async def _analyse_event(
        self,
        storage,
        event: Dict[str, Any],
        project_id: str,
        device_name: str,
    ) -> None:
        """Analyse one EVENT node and update storage with the result."""
        node_id = event["node_id"]
        event_name = self._short_name(event.get("name", node_id))

        try:
            context = await self._query_event_context(project_id, event)
            context_text = self._build_context_text(event, context)
            prompt = self._build_prompt(event, device_name, context_text)
            output = await self._call_llm(prompt)

            keywords = [
                re.sub(r"\s+", "-", kw.strip().lower())
                for kw in output.keywords
                if kw.strip()
            ]
            storage.upsert_event_result(
                node_id,
                output.feature.strip(),
                keywords,
                code_map=output.code_map.strip(),
            )
            logger.debug(
                f"AnalyzeEventTool: done event='{event_name}' keywords={keywords}"
            )

        except Exception as exc:
            logger.warning(
                f"AnalyzeEventTool: failed to analyse event='{event_name}': {exc}"
            )
            storage.mark_event_failed(node_id, str(exc))

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# LangChain factory
# ---------------------------------------------------------------------------


def get_analyze_event_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping AnalyzeEventTool."""
    tool = AnalyzeEventTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=AnalyzeEventTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=AnalyzeEventInput,
    )
