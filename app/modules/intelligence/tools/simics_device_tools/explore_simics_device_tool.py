"""explore_simics_device_tool.py — List all banks, registers, fields, FSMs, events, and interface nodes of a Simics DML device.

Traverses the potpie Neo4j code graph for a named DML device and returns the
full structural inventory:

    DEVICE → BANK → REGISTER → (FIELD)+          — register banks (FSM banks excluded)
    DEVICE → BANK → [:IMPLEMENTS] → FSM_TEMPLATE  — finite-state machines
    DEVICE → EVENT                                 — event nodes
    DEVICE → ATTRIBUTE                             — attribute nodes
    DEVICE → PORT  (direct or via GROUP)           — input interfaces
    DEVICE → CONNECT (direct or via GROUP)         — output interfaces

BANK nodes that implement the FSM template
(``common/code/abstractions/fsm/fsm.dml:fsm``) are excluded from the ``banks``
list and instead reported in the ``fsms`` list.

Each node is returned with its **node_id** (Neo4j UUID), **name**, and **docstring**
so callers can feed node_ids directly into other potpie tools (e.g.
get_code_from_node_id) or into the register/interface analysis pipelines.

Output schema (JSON-serialisable dict)::

    {
      "banks": [
        {
          "node_id":  "<bank-node-id>",
          "name":     "<bank-name>",
          "docstring": "<bank docstring or empty string>",
          "registers": [
            {
              "node_id":  "<register-node-id>",
              "name":     "<register-name>",
              "docstring": "<register docstring or empty string>",
              "fields": [
                {
                  "node_id":  "<field-node-id>",
                  "name":     "<field-name>",
                  "docstring": "<field docstring or empty string>"
                }
              ]
            }
          ]
        }
      ],
      "fsms": [
        {
          "node_id":   "<bank-node-id>",
          "name":      "<bank-name>",
          "docstring": "<bank docstring or empty string>"
        }
      ],
      "events": [
        {
          "node_id":   "<event-node-id>",
          "name":      "<event-name>",
          "docstring": "<event docstring or empty string>",
          "text":      "<event text or empty string>"
        }
      ],
      "attributes": [
        {
          "node_id":   "<attribute-node-id>",
          "name":      "<attribute-name>",
          "docstring": "<attribute docstring or empty string>",
          "text":      "<attribute text or empty string>"
        }
      ],
      "interfaces": {
        "input": [
          {"node_id": "<port-node-id>", "name": "<port-name>", "docstring": ""}
        ],
        "output": [
          {"node_id": "<connect-node-id>", "name": "<connect-name>", "docstring": ""}
        ]
      }
    }

Registers with no FIELD children have an empty ``fields`` list.
The ``interfaces``, ``fsms``, ``events``, and ``attributes`` keys are always
present; their lists may be empty when the device has no matching nodes.

.. note::
   The old return type was a bare list of bank dicts.  It is now a dict with
   a ``banks`` key.  Storage (device_storage.py) and callers that previously
   iterated the return value directly should access ``result["banks"]``.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Set

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Description (shared between class and factory)
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """List all banks, registers, fields, FSMs, events, and interface nodes of a Simics DML device model.

Queries the Neo4j code graph and returns the full structural inventory of the named
device: every register bank it contains (FSM banks excluded), every register in each
bank, every bit-field in each register, every finite-state machine (BANK nodes that
implement the FSM template), every EVENT node, every ATTRIBUTE node, plus all PORT
(input) and CONNECT (output) interface nodes — together with their Neo4j node_id,
name, and docstring.

BANK nodes that implement the template
``common/code/abstractions/fsm/fsm.dml:fsm`` are excluded from the ``banks`` list
and reported separately in the ``fsms`` list.

Use this tool to:
- Discover what registers, FSMs, events, and interface connections are available
  before running analysis pipelines (register side-effect, interface feature analysis).
- Obtain node_ids for further node-level queries (get_code_from_node_id, etc.).
- Understand the full structural hierarchy of a DML hardware model.

:param project_id: string — the Potpie project UUID (from `potpie-cli parse repo`).
:param device_name: string — DML device name or partial name (case-insensitive match),
    e.g. "watchdog", "sp_timer", "cbb_punit_wb_m4".
:param refresh: boolean (default false) — when true, discard all cached structural
    sections (registers, interfaces, fsms, events) and force a fresh graph traversal
    for the entire device.  When false, only sections that are absent from the cache
    are re-queried; fully-populated sections are returned as-is.

Returns a JSON dict with:
  - banks      : list of register-bank objects (FSM banks excluded), each containing
                 node_id, name, docstring, and registers[] (each with node_id, name,
                 docstring, fields[]).
  - fsms       : list of FSM objects {node_id, name, docstring} — BANK nodes that
                 implement ``common/code/abstractions/fsm/fsm.dml:fsm``.
  - events     : list of EVENT objects {node_id, name, docstring, text}.
  - attributes : list of ATTRIBUTE objects {node_id, name, docstring, text}.
  - interfaces : dict with two keys:
      - input  : list of PORT node objects  {node_id, name, docstring}
      - output : list of CONNECT node objects {node_id, name, docstring}

On error returns {"error": "<message>"}.

Example input:
    {"project_id": "550e8400-e29b-41d4-a716-446655440000", "device_name": "watchdog"}
"""


# ---------------------------------------------------------------------------
# Pydantic input schema
# ---------------------------------------------------------------------------


class ExploreSimicsDeviceInput(BaseModel):
    project_id: str = Field(
        description="The Potpie project UUID (from `potpie-cli parse repo`)"
    )
    device_name: str = Field(
        description=(
            "DML device name or partial name (case-insensitive), "
            "e.g. 'watchdog', 'sp_timer', 'cbb_punit_wb_m4'"
        )
    )
    refresh: bool = Field(
        default=False,
        description=(
            "When True, discard all cached structural data and force a fresh "
            "graph traversal for every section (registers, interfaces, fsms, events, attributes). "
            "When False (default), only sections absent from the cache are re-queried."
        ),
    )


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------


class ExploreSimicsDeviceTool:
    """Explore the full structural inventory of a Simics DML device from the Neo4j graph."""

    name = "explore_simics_device"
    description = _TOOL_DESCRIPTION

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db = sql_db
        self.user_id = user_id
        neo4j_cfg = config_provider.get_neo4j_config()
        self._driver = GraphDatabase.driver(
            neo4j_cfg["uri"],
            auth=(neo4j_cfg["username"], neo4j_cfg["password"]),
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def arun(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
    ) -> Any:
        return await asyncio.to_thread(
            self.run,
            project_id,
            device_name,
            refresh,
        )

    def run(
        self,
        project_id: str,
        device_name: str,
        refresh: bool = False,
    ) -> Any:
        # ------------------------------------------------------------------
        # Fast path: no refresh requested and full cache available
        # ------------------------------------------------------------------
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        is_ready, missing = storage.structure_is_populated()
        if not refresh and is_ready:
            logger.info(
                f"ExploreSimicsDeviceTool: returning cached structure "
                f"for device '{device_name}' (project_id={project_id}). "
                f"Pass refresh=True to re-query."
            )
            return storage.get_structure()

        # ------------------------------------------------------------------
        # Resolve device node (lightweight single-node query)
        # ------------------------------------------------------------------
        try:
            resolved_name, device_id, error = self._query_device(
                project_id, device_name
            )
        except Exception:
            logger.exception(
                "ExploreSimicsDeviceTool: unexpected error resolving device",
                project_id=project_id,
                device_name=device_name,
            )
            return {"error": "An unexpected error occurred while querying the graph."}

        if error:
            return error

        # Re-open storage under the canonical resolved name when it differs.
        if resolved_name != device_name:
            storage = get_device_storage(
                project_id=project_id, device_name=resolved_name
            )
            is_ready, missing = storage.structure_is_populated()

        # ------------------------------------------------------------------
        # Determine which sections need (re-)population.
        # refresh=True  → rebuild every section from the graph.
        # refresh=False → query only the sections reported as missing.
        # ------------------------------------------------------------------
        to_explore = (
            {"registers", "interfaces", "fsms", "events", "attributes"} if refresh else set(missing)
        )

        if "registers" in to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: querying registers for '{resolved_name}'…"
            )
            self._explore_registers(storage, project_id, resolved_name, device_id)
            logger.info(
                f"ExploreSimicsDeviceTool: registers done for '{resolved_name}'"
            )

        if "interfaces" in to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: querying interfaces for '{resolved_name}'…"
            )
            self._explore_interfaces(storage, project_id, resolved_name, device_id)
            logger.info(
                f"ExploreSimicsDeviceTool: interfaces done for '{resolved_name}'"
            )

        if "fsms" in to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: querying FSMs for '{resolved_name}'…"
            )
            self._explore_fsms(storage, project_id, resolved_name, device_id)
            logger.info(f"ExploreSimicsDeviceTool: FSMs done for '{resolved_name}'")

        if "events" in to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: querying events for '{resolved_name}'…"
            )
            self._explore_events(storage, project_id, resolved_name, device_id)
            logger.info(f"ExploreSimicsDeviceTool: events done for '{resolved_name}'")

        if "attributes" in to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: querying attributes for '{resolved_name}'…"
            )
            self._explore_attributes(storage, project_id, resolved_name, device_id)
            logger.info(f"ExploreSimicsDeviceTool: attributes done for '{resolved_name}'")

        if not to_explore:
            logger.info(
                f"ExploreSimicsDeviceTool: all sections already cached for '{resolved_name}'; "
                f"nothing to refresh."
            )

        try:
            storage.save()
            logger.info(f"ExploreSimicsDeviceTool: structure saved to {storage.path}")
        except Exception:
            logger.warning(
                f"ExploreSimicsDeviceTool: failed to persist structure "
                f"for device '{resolved_name}' (project_id={project_id})",
                exc_info=True,
            )
        return storage.get_structure()

    # ------------------------------------------------------------------
    # Section-level explore helpers
    # ------------------------------------------------------------------

    def _explore_registers(
        self,
        storage: Any,
        project_id: str,
        resolved_name: str,
        device_id: str,
    ) -> None:
        """Query register banks from Neo4j, update storage, and clean keyword cache.

        1. Clears the existing register-analysis records and structural banks section.
        2. Queries BANK→REGISTER→FIELD hierarchy from the code graph.
        3. Persists the new structural section and auto-populates pending register
           records via :meth:`~device_storage.SimicsDeviceStorage.upsert_register_pending`.
        4. Removes stale ``register``-type nodes from ``capability_keywords``.
        """
        storage.clear_registers()
        banks = self._query_banks(project_id, resolved_name, device_id)
        storage.upsert_structure(
            {
                "banks": banks,
                "no_registers": len(banks) == 0,
            }
        )
        logger.info(
            f"ExploreSimicsDeviceTool: _explore_registers — "
            f"{len(banks)} bank(s) for '{resolved_name}'"
        )

    def _explore_interfaces(
        self,
        storage: Any,
        project_id: str,
        resolved_name: str,
        device_id: str,
    ) -> None:
        """Query PORT/CONNECT nodes from Neo4j, update storage, and clean keyword cache.

        1. Clears the existing interface-analysis records and structural interfaces section.
        2. Queries PORT and CONNECT nodes from the code graph (flat list with ``kind``).
        3. Persists the new structural section and auto-populates pending interface
           records via :meth:`~device_storage.SimicsDeviceStorage.upsert_interface_pending`.
        4. Removes stale ``port``- and ``connect``-type nodes from ``capability_keywords``.
        """
        storage.clear_interfaces()
        interfaces = self._query_interfaces(project_id, device_id, resolved_name)
        storage.upsert_structure(
            {
                "interfaces": interfaces,
                "no_interfaces": len(interfaces) == 0,
            }
        )
        logger.info(
            f"ExploreSimicsDeviceTool: _explore_interfaces — "
            f"{len(interfaces)} interface(s) for '{resolved_name}'"
        )

    def _explore_fsms(
        self,
        storage: Any,
        project_id: str,
        resolved_name: str,
        device_id: str,
    ) -> None:
        """Query FSM BANK nodes from Neo4j, update storage, and clean keyword cache.

        1. Clears the existing FSM analysis records and structural FSM section.
        2. Queries BANK nodes implementing the FSM template from the code graph.
        3. Persists the new structural section and auto-populates pending FSM
           records via :meth:`~device_storage.SimicsDeviceStorage.upsert_fsm_pending`.
        4. Removes stale ``fsm``-type nodes from ``capability_keywords``.
        """
        storage.clear_fsms()
        fsms = self._query_fsms(project_id, device_id, resolved_name)
        storage.upsert_structure(
            {
                "fsms": fsms,
                "no_fsms": len(fsms) == 0,
            }
        )
        logger.info(
            f"ExploreSimicsDeviceTool: _explore_fsms — "
            f"{len(fsms)} FSM(s) for '{resolved_name}'"
        )

    def _explore_events(
        self,
        storage: Any,
        project_id: str,
        resolved_name: str,
        device_id: str,
    ) -> None:
        """Query EVENT nodes from Neo4j, update storage, and clean keyword cache.

        1. Clears the existing event analysis records and structural events section.
        2. Queries EVENT nodes directly contained by the device from the code graph.
        3. Persists the new structural section and auto-populates pending event
           records via :meth:`~device_storage.SimicsDeviceStorage.upsert_event_pending`.
        4. Removes stale ``event``-type nodes from ``capability_keywords``.
        """
        storage.clear_events()
        events = self._query_events(project_id, device_id, resolved_name)
        storage.upsert_structure(
            {
                "events": events,
                "no_events": len(events) == 0,
            }
        )
        logger.info(
            f"ExploreSimicsDeviceTool: _explore_events — "
            f"{len(events)} event(s) for '{resolved_name}'"
        )

    def _explore_attributes(
        self,
        storage: Any,
        project_id: str,
        resolved_name: str,
        device_id: str,
    ) -> None:
        """Query ATTRIBUTE nodes from Neo4j, update storage, and clean keyword cache.

        1. Clears the existing attribute analysis records and structural attributes section.
        2. Queries ATTRIBUTE nodes directly contained by the device from the code graph.
        3. Persists the new structural section and auto-populates pending attribute
           records via :meth:`~device_storage.SimicsDeviceStorage.upsert_attribute_pending`.
        4. Removes stale ``attribute``-type nodes from ``capability_keywords``.
        """
        storage.clear_attributes()
        attributes = self._query_attributes(project_id, device_id, resolved_name)
        storage.upsert_structure(
            {
                "attributes": attributes,
                "no_attributes": len(attributes) == 0,
            }
        )
        logger.info(
            f"ExploreSimicsDeviceTool: _explore_attributes — "
            f"{len(attributes)} attribute(s) for '{resolved_name}'"
        )

    # ------------------------------------------------------------------
    # Core graph traversal
    # ------------------------------------------------------------------

    def _query_attributes(
        self, project_id: str, device_id: str, device_name: str
    ) -> List[Dict[str, Any]]:
        """Return a list of ATTRIBUTE dicts ``{node_id, name, docstring, file_path, text}``.

        ATTRIBUTE nodes are directly contained by the device via a
        ``DEVICE -[:CONTAINS]-> ATTRIBUTE`` path.
        """
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            rows = list(
                session.run(
                    """
                MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                      -[:CONTAINS]->(a:NODE {repoId: $project_id, type: 'ATTRIBUTE'})
                RETURN
                    a.node_id   AS attr_id,
                    a.name      AS attr_name,
                    a.docstring AS attr_docstring,
                    a.file_path AS attr_file_path,
                    a.text      AS attr_text
                ORDER BY a.name
                """,
                    project_id=project_id,
                    device_id=device_id,
                )
            )

        if not rows:
            logger.info(
                f"ExploreSimicsDeviceTool: no ATTRIBUTE nodes found under device '{device_name}'."
            )

        seen: Set[str] = set()
        result = []
        for r in rows:
            nid = r["attr_id"]
            if nid and nid not in seen:
                seen.add(nid)
                result.append(
                    {
                        "node_id": nid,
                        "name": (r["attr_name"] or "").rsplit(":", 1)[-1].strip(),
                        "docstring": (r["attr_docstring"] or "").strip(),
                        "file_path": (r["attr_file_path"] or "").strip(),
                        "text": (r["attr_text"] or "").strip(),
                    }
                )
        return result

    def _query_device(self, project_id: str, device_name: str) -> tuple:
        """Return ``(resolved_name, device_id, None)`` or ``(device_name, "", error_dict)``.

        Lightweight lookup — resolves the canonical DEVICE node name and id
        without traversing any child relationships.
        """
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            rows = list(
                session.run(
                    """
                    MATCH (d:NODE {repoId: $project_id})
                    WHERE d.type = 'DEVICE'
                      AND toLower(d.name) CONTAINS toLower($device_name)
                    RETURN d.node_id AS id, d.name AS name
                    ORDER BY d.name
                    LIMIT 1
                    """,
                    project_id=project_id,
                    device_name=device_name,
                )
            )
        if not rows:
            return (
                device_name,
                "",
                {
                    "error": (
                        f"No DEVICE node found matching '{device_name}' "
                        f"in project {project_id}. "
                        "Check that the project has been parsed and the device name is correct."
                    )
                },
            )
        return rows[0]["name"], rows[0]["id"], None

    def _query_banks(
        self, project_id: str, resolved_name: str, device_id: str
    ) -> List[Dict[str, Any]]:
        """Return the bank list (may be empty) for the given DEVICE node.

        Traverses BANK → REGISTER → (FIELD)? under ``device_id``.
        Falls back to a project-wide BANK scan when no direct DEVICE→BANK edges exist.
        """
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            logger.info(
                f"ExploreSimicsDeviceTool: querying BANKs for DEVICE '{resolved_name}' "
                f"(device_id={device_id}) via direct CONTAINS traversal."
            )
            rows = list(
                session.run(
                    """
                    MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                          -[:CONTAINS]->(b:NODE {repoId: $project_id, type: 'BANK'})
                          -[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
                    WHERE NOT (b)-[:IMPLEMENTS]->(:NODE {type: 'TEMPLATE',
                          name: 'common/code/abstractions/fsm/fsm.dml:fsm'})
                    OPTIONAL MATCH (r)-[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                    RETURN
                        b.node_id  AS bank_id,
                        b.name     AS bank_name,
                        b.docstring AS bank_docstring,
                        r.node_id  AS reg_id,
                        r.name     AS reg_name,
                        r.docstring AS reg_docstring,
                        f.node_id  AS field_id,
                        f.name     AS field_name,
                        f.docstring AS field_docstring
                    ORDER BY b.name, r.name, f.name
                    """,
                    project_id=project_id,
                    device_id=device_id,
                )
            )

            # Fallback: some DML devices have no direct DEVICE→BANK edges;
            # try a multi-hop CONTAINS path from the device node first (up to 5 hops),
            # so we stay scoped to this device rather than scanning the whole project.
            if not rows:
                logger.info(
                    f"ExploreSimicsDeviceTool: no direct BANK children under "
                    f"DEVICE '{resolved_name}'; trying multi-hop CONTAINS traversal."
                )
                rows = list(
                    session.run(
                        """
                        MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                              -[:CONTAINS*1..5]->(b:NODE {repoId: $project_id, type: 'BANK'})
                              -[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
                        WHERE NOT (b)-[:IMPLEMENTS]->(:NODE {type: 'TEMPLATE',
                              name: 'common/code/abstractions/fsm/fsm.dml:fsm'})
                        OPTIONAL MATCH (r)-[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                        RETURN
                            b.node_id  AS bank_id,
                            b.name     AS bank_name,
                            b.docstring AS bank_docstring,
                            r.node_id  AS reg_id,
                            r.name     AS reg_name,
                            r.docstring AS reg_docstring,
                            f.node_id  AS field_id,
                            f.name     AS field_name,
                            f.docstring AS field_docstring
                        ORDER BY b.name, r.name, f.name
                        """,
                        project_id=project_id,
                        device_id=device_id,
                    )
                )

            # Last-resort fallback: device has no reachable BANKs via CONTAINS at all;
            # scan the project but filter by device name prefix to stay reasonably scoped.
            if not rows:
                logger.info(
                    f"ExploreSimicsDeviceTool: multi-hop traversal found no BANKs under "
                    f"DEVICE '{resolved_name}'; falling back to name-filtered project-wide BANK query."
                )
                rows = list(
                    session.run(
                        """
                        MATCH (b:NODE {repoId: $project_id, type: 'BANK'})
                              -[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
                        WHERE NOT (b)-[:IMPLEMENTS]->(:NODE {type: 'TEMPLATE',
                              name: 'common/code/abstractions/fsm/fsm.dml:fsm'})
                          AND (b.name CONTAINS $device_name OR b.file_path CONTAINS $device_name)
                        OPTIONAL MATCH (r)-[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                        RETURN
                            b.node_id  AS bank_id,
                            b.name     AS bank_name,
                            b.docstring AS bank_docstring,
                            r.node_id  AS reg_id,
                            r.name     AS reg_name,
                            r.docstring AS reg_docstring,
                            f.node_id  AS field_id,
                            f.name     AS field_name,
                            f.docstring AS field_docstring
                        ORDER BY b.name, r.name, f.name
                        """,
                        project_id=project_id,
                        device_name=resolved_name,
                    )
                )

        # Assemble nested Python structure from flat rows.
        # Use OrderedDicts keyed by id to preserve Neo4j ORDER BY ordering.
        banks_map: Dict[str, Dict[str, Any]] = OrderedDict()
        regs_map: Dict[str, Dict[str, Any]] = {}
        seen_fields: set = set()

        for row in rows:
            bank_id = row["bank_id"]
            bank_name = (row["bank_name"] or "").rsplit(":", 1)[-1]
            bank_docstring = (row["bank_docstring"] or "").strip()
            reg_id = row["reg_id"]
            reg_name = (row["reg_name"] or "").rsplit(":", 1)[-1]
            reg_docstring = (row["reg_docstring"] or "").strip()
            field_id = row["field_id"]
            field_name = row["field_name"]
            field_docstring = row["field_docstring"]

            if bank_id not in banks_map:
                banks_map[bank_id] = {
                    "node_id": bank_id,
                    "name": bank_name,
                    "docstring": bank_docstring,
                    "registers": [],
                    "_reg_ids": [],
                }

            bank_entry = banks_map[bank_id]

            if reg_id not in regs_map:
                reg_entry: Dict[str, Any] = {
                    "node_id": reg_id,
                    "name": reg_name,
                    "docstring": reg_docstring,
                    "fields": [],
                }
                regs_map[reg_id] = reg_entry
                bank_entry["_reg_ids"].append(reg_id)
                bank_entry["registers"].append(reg_entry)

            if field_id is not None:
                pair = (reg_id, field_id)
                if pair not in seen_fields:
                    seen_fields.add(pair)
                    regs_map[reg_id]["fields"].append(
                        {
                            "node_id": field_id,
                            "name": (field_name or "").rsplit(":", 1)[-1].strip(),
                            "docstring": (field_docstring or "").strip(),
                        }
                    )

        banks_list: List[Dict[str, Any]] = []
        for bank in banks_map.values():
            bank.pop("_reg_ids", None)
            banks_list.append(bank)

        return banks_list

    # ------------------------------------------------------------------
    # Interface node discovery (PORT / CONNECT)
    # ------------------------------------------------------------------

    def _query_interfaces(
        self, project_id: str, device_id: str, device_name: str
    ) -> List[Dict[str, Any]]:
        """Return a flat list of PORT / CONNECT nodes with a ``kind`` field.

        Each entry is ``{node_id, name, docstring, file_path, text, kind}`` where ``kind`` is
        ``"port"`` for PORT nodes and ``"connect"`` for CONNECT nodes.

        Covers two traversal paths per type:
          1. DEVICE -[:CONTAINS]-> PORT / CONNECT  (direct)
          2. DEVICE -[:CONTAINS]-> GROUP -[:CONTAINS]-> PORT / CONNECT  (group-nested)

        Falls back to a project-wide scan when neither path returns results.
        """

        def _fetch(node_type: str) -> List[Dict[str, Any]]:
            with self._driver.session(default_access_mode=READ_ACCESS) as session:
                rows = list(
                    session.run(
                        """
                    MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                          -[:CONTAINS]->(n:NODE {repoId: $project_id, type: $node_type})
                    RETURN n.node_id AS id, n.name AS name, n.docstring AS docstring,
                           n.file_path AS file_path, n.text AS text
                    UNION
                    MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                          -[:CONTAINS]->(g:NODE {repoId: $project_id, type: 'GROUP'})
                          -[:CONTAINS]->(n:NODE {repoId: $project_id, type: $node_type})
                    RETURN n.node_id AS id, n.name AS name, n.docstring AS docstring,
                           n.file_path AS file_path, n.text AS text
                    """,
                        project_id=project_id,
                        device_id=device_id,
                        node_type=node_type,
                    )
                )

            if not rows:
                logger.info(
                    f"ExploreSimicsDeviceTool: no {node_type} nodes under device "
                    f"'{device_name}'; falling back to name-filtered project-wide query."
                )
                with self._driver.session(default_access_mode=READ_ACCESS) as session:
                    rows = list(
                        session.run(
                            """
                        MATCH (n:NODE {repoId: $project_id, type: $node_type})
                        WHERE n.name CONTAINS $device_name OR n.file_path CONTAINS $device_name
                        RETURN n.node_id AS id, n.name AS name, n.docstring AS docstring,
                               n.file_path AS file_path, n.text AS text
                        ORDER BY n.name
                        """,
                            project_id=project_id,
                            node_type=node_type,
                            device_name=device_name,
                        )
                    )

            # Deduplicate by id (UNION already deduplicates, guard edge-cases)
            seen: Set[str] = set()
            result = []
            for r in rows:
                nid = r["id"]
                if nid and nid not in seen:
                    seen.add(nid)
                    result.append(
                        {
                            "node_id": nid,
                            "name": (r["name"] or "").rsplit(":", 1)[-1].strip(),
                            "docstring": (r["docstring"] or "").strip(),
                            "file_path": (r["file_path"] or "").strip(),
                            "text": (r["text"] or "").strip(),
                        }
                    )
            return result

        ports = _fetch("PORT")
        connects = _fetch("CONNECT")
        result: List[Dict[str, Any]] = []
        for node in ports:
            result.append({**node, "kind": "port"})
        for node in connects:
            result.append({**node, "kind": "connect"})
        return result

    # ------------------------------------------------------------------
    # FSM node discovery (BANK nodes implementing the FSM template)
    # ------------------------------------------------------------------

    def _query_fsms(
        self, project_id: str, device_id: str, device_name: str
    ) -> List[Dict[str, Any]]:
        """Return a list of FSM dicts ``{node_id, name, docstring, file_path, text}``.

        FSMs are BANK nodes that implement the template
        ``common/code/abstractions/fsm/fsm.dml:fsm`` via a
        ``DEVICE -[:CONTAINS]-> BANK -[:IMPLEMENTS]-> TEMPLATE`` path.
        """
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            rows = list(
                session.run(
                    """
                MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                      -[:CONTAINS]->(b:NODE {repoId: $project_id, type: 'BANK'})
                      -[:IMPLEMENTS]->(t:NODE {type: 'TEMPLATE',
                          name: 'common/code/abstractions/fsm/fsm.dml:fsm'})
                RETURN b.node_id AS fsm_id, b.name AS fsm_name, b.docstring AS fsm_docstring,
                       b.file_path AS fsm_file_path, b.text AS fsm_text
                ORDER BY b.name
                """,
                    project_id=project_id,
                    device_id=device_id,
                )
            )

        if not rows:
            logger.info(
                f"ExploreSimicsDeviceTool: no FSM banks found under device '{device_name}'."
            )

        seen: Set[str] = set()
        result = []
        for r in rows:
            nid = r["fsm_id"]
            if nid and nid not in seen:
                seen.add(nid)
                result.append(
                    {
                        "node_id": nid,
                        "name": (r["fsm_name"] or "").rsplit(":", 1)[-1].strip(),
                        "docstring": (r["fsm_docstring"] or "").strip(),
                        "file_path": (r["fsm_file_path"] or "").strip(),
                        "text": (r["fsm_text"] or "").strip(),
                    }
                )
        return result

    # ------------------------------------------------------------------
    # Event node discovery (DEVICE → EVENT)
    # ------------------------------------------------------------------

    def _query_events(
        self, project_id: str, device_id: str, device_name: str
    ) -> List[Dict[str, Any]]:
        """Return a list of EVENT dicts ``{node_id, name, docstring, file_path, text}``.

        Events are EVENT nodes directly contained by the device via a
        ``DEVICE -[:CONTAINS]-> EVENT`` path.
        """
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            rows = list(
                session.run(
                    """
                MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                      -[:CONTAINS]->(e:NODE {repoId: $project_id, type: 'EVENT'})
                RETURN
                    e.node_id  AS event_id,
                    e.name     AS event_name,
                    e.docstring AS event_docstring,
                    e.file_path AS event_file_path,
                    e.text     AS event_text
                ORDER BY e.name
                """,
                    project_id=project_id,
                    device_id=device_id,
                )
            )

        if not rows:
            logger.info(
                f"ExploreSimicsDeviceTool: no EVENT nodes found under device '{device_name}'."
            )

        seen: Set[str] = set()
        result = []
        for r in rows:
            nid = r["event_id"]
            if nid and nid not in seen:
                seen.add(nid)
                result.append(
                    {
                        "node_id": nid,
                        "name": (r["event_name"] or "").rsplit(":", 1)[-1].strip(),
                        "docstring": (r["event_docstring"] or "").strip(),
                        "file_path": (r["event_file_path"] or "").strip(),
                        "text": (r["event_text"] or "").strip(),
                    }
                )
        return result

    # ------------------------------------------------------------------

    def __del__(self) -> None:
        if hasattr(self, "_driver"):
            try:
                self._driver.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Factory function (matches the pattern used by all other KG tools)
# ---------------------------------------------------------------------------


def get_explore_simics_device_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping ExploreSimicsDeviceTool."""
    tool = ExploreSimicsDeviceTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name="explore_simics_device",
        description=_TOOL_DESCRIPTION,
        args_schema=ExploreSimicsDeviceInput,
    )
