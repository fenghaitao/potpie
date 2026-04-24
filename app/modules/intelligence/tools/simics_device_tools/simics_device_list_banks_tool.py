"""simics_device_list_banks_tool.py — List all banks, registers, and fields of a Simics DML device.

Traverses the potpie Neo4j code graph for a named DML device and returns the
full structural inventory:

    DEVICE → BANK → REGISTER → (FIELD)+

Each node is returned with its **node_id** (Neo4j UUID), **name**, and **docstring**
so callers can feed node_ids directly into other potpie tools (e.g.
get_code_from_node_id) or into the register-side-effect extraction scripts.

Output schema (JSON-serialisable list of bank dicts)::

    [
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
    ]

Registers with no FIELD children have an empty ``fields`` list.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from langchain_core.tools import StructuredTool
from neo4j import GraphDatabase, READ_ACCESS
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config_provider import config_provider
from app.modules.intelligence.tools.simics_device_tools.device_storage import get_device_storage
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Description (shared between class and factory)
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """List all banks, registers, and fields of a Simics DML device model.

Queries the Neo4j code graph and returns the full structural inventory of the
named device: every bank it contains, every register in each bank, and every
bit-field in each register — together with their Neo4j node_id, name, and
docstring.

Use this tool to:
- Discover what registers are available before running a register-side-effect analysis.
- Obtain node_ids for further node-level queries (get_code_from_node_id, etc.).
- Understand the bank/register/field hierarchy of a DML hardware model.

:param project_id: string — the Potpie project UUID (from `potpie-cli parse repo`).
:param device_name: string — DML device name or partial name (case-insensitive match),
    e.g. "watchdog", "sp_timer", "cbb_punit_wb_m4".
:param refresh: boolean (default false) — when false, return the cached structural
    inventory from storage if one already exists for this device (fast path, no
    Neo4j query).  Set to true to force a fresh traversal of the code graph and
    overwrite the stored structure.

Returns a JSON list of bank objects.  Each bank contains:
  - node_id   : Neo4j UUID of the BANK node
  - name      : bank name as it appears in the DML source
  - docstring : documentation string (may be empty)
  - registers : list of register objects, each containing:
      - node_id   : Neo4j UUID of the REGISTER node
      - name      : register name
      - docstring : documentation string (may be empty)
      - fields    : list of field objects (may be empty), each containing:
          - node_id   : Neo4j UUID of the FIELD node
          - name      : field name
          - docstring : documentation string (may be empty)

On error returns {"error": "<message>"}.

Example input:
    {"project_id": "550e8400-e29b-41d4-a716-446655440000", "device_name": "watchdog"}
"""


# ---------------------------------------------------------------------------
# Pydantic input schema
# ---------------------------------------------------------------------------


class SimicsDeviceListBanksInput(BaseModel):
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
            "When False (default), return the cached structural inventory from "
            "storage if one already exists — no Neo4j query is made. "
            "Set to True to force a fresh graph traversal and overwrite the cache."
        ),
    )


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------


class SimicsDeviceListBanksTool:
    """List banks / registers / fields of a Simics DML device from the Neo4j graph."""

    name = "Simics Device: List Banks, Registers and Fields"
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
        self, project_id: str, device_name: str, refresh: bool = False
    ) -> Any:
        return await asyncio.to_thread(self.run, project_id, device_name, refresh)

    def run(
        self, project_id: str, device_name: str, refresh: bool = False
    ) -> Any:
        # ------------------------------------------------------------------
        # Cache-hit fast path: return stored structure when refresh=False
        # ------------------------------------------------------------------
        if not refresh:
            try:
                storage = get_device_storage(
                    project_id=project_id,
                    device_name=device_name,
                )
                if storage.structure_is_populated():
                    logger.info(
                        f"SimicsDeviceListBanksTool: returning cached structure "
                        f"for device '{device_name}' (project_id={project_id}). "
                        f"Pass refresh=True to re-query the graph."
                    )
                    return storage.get_structure()
            except Exception:
                # If storage lookup fails, fall through to a live query
                logger.warning(
                    "SimicsDeviceListBanksTool: storage lookup failed for "
                    "device '%s' (project_id=%s); falling back to graph query.",
                    device_name, project_id, exc_info=True,
                )

        # ------------------------------------------------------------------
        # Live query path: traverse Neo4j and persist the result
        # ------------------------------------------------------------------
        try:
            resolved_name, result = self._query(project_id, device_name)
        except Exception:
            logger.exception(
                "SimicsDeviceListBanksTool: unexpected error",
                project_id=project_id,
                device_name=device_name,
            )
            return {"error": "An unexpected error occurred while querying the graph."}

        if isinstance(result, list):
            try:
                storage = get_device_storage(
                    project_id=project_id,
                    device_name=resolved_name,
                )
                storage.upsert_structure(result)
                storage.save()
                logger.info(
                    f"SimicsDeviceListBanksTool: structure saved to {storage.path}"
                )
            except Exception:
                # Storage failure must never break the tool response
                logger.warning(
                    "SimicsDeviceListBanksTool: failed to persist structure "
                    "for device '%s' (project_id=%s)",
                    resolved_name, project_id, exc_info=True,
                )

        return result

    # ------------------------------------------------------------------
    # Core graph traversal
    # ------------------------------------------------------------------

    def _query(self, project_id: str, device_name: str) -> tuple:
        """Return ``(resolved_device_name, banks_list_or_error_dict)``."""
        with self._driver.session(default_access_mode=READ_ACCESS) as session:
            # ----------------------------------------------------------------
            # Step 1: find the DEVICE node (case-insensitive partial match)
            # ----------------------------------------------------------------
            device_rows = list(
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

            if not device_rows:
                return device_name, {
                    "error": (
                        f"No DEVICE node found matching '{device_name}' "
                        f"in project {project_id}. "
                        "Check that the project has been parsed and the device name is correct."
                    )
                }

            device_id: str = device_rows[0]["id"]
            device_name_resolved: str = device_rows[0]["name"]

            # ----------------------------------------------------------------
            # Step 2: single-pass traversal
            #   DEVICE → BANK → REGISTER → (FIELD)?
            # We use OPTIONAL MATCH for FIELD so registers without fields are
            # included with an empty fields list.
            # ----------------------------------------------------------------
            rows = list(
                session.run(
                    """
                    MATCH (d:NODE {repoId: $project_id, node_id: $device_id})
                          -[:CONTAINS]->(b:NODE {repoId: $project_id, type: 'BANK'})
                          -[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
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

            # ----------------------------------------------------------------
            # Fallback: some DML devices have no direct DEVICE→BANK edges;
            # fall back to all BANK nodes in the project (same as extract_registers.py).
            # ----------------------------------------------------------------
            if not rows:
                logger.info(
                    f"SimicsDeviceListBanksTool: no BANK children found directly under "
                    f"DEVICE '{device_name_resolved}'; falling back to project-wide BANK query."
                )
                rows = list(
                    session.run(
                        """
                        MATCH (b:NODE {repoId: $project_id, type: 'BANK'})
                              -[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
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
                    )
                )

        # --------------------------------------------------------------------
        # Assemble nested Python structure from flat rows
        # Each row = (bank, register, optional_field)
        # Use OrderedDicts keyed by id to preserve Neo4j ORDER BY ordering.
        # --------------------------------------------------------------------
        # banks_map: bank_id → bank_dict
        banks_map: Dict[str, Dict[str, Any]] = OrderedDict()
        # regs_map: reg_id → reg_dict (for fast field appending)
        regs_map: Dict[str, Dict[str, Any]] = {}
        # Track which (reg_id, field_id) pairs have been added (OPTIONAL MATCH may repeat rows)
        seen_fields: set = set()

        for row in rows:
            bank_id        = row["bank_id"]
            bank_name      = (row["bank_name"] or "").rsplit(":", 1)[-1]
            bank_docstring = (row["bank_docstring"] or "").strip()
            reg_id         = row["reg_id"]
            reg_name       = (row["reg_name"] or "").rsplit(":", 1)[-1]
            reg_docstring  = (row["reg_docstring"] or "").strip()
            field_id       = row["field_id"]       # may be None
            field_name     = row["field_name"]     # may be None
            field_docstring = row["field_docstring"]  # may be None

            # Ensure bank entry exists
            if bank_id not in banks_map:
                banks_map[bank_id] = {
                    "node_id":   bank_id,
                    "name":      bank_name,
                    "docstring": bank_docstring,
                    "registers": [],
                    "_reg_ids":  [],  # insertion-order tracker (removed before return)
                }

            bank_entry = banks_map[bank_id]

            # Ensure register entry under this bank
            if reg_id not in regs_map:
                reg_entry: Dict[str, Any] = {
                    "node_id":   reg_id,
                    "name":      reg_name,
                    "docstring": reg_docstring,
                    "fields":    [],
                }
                regs_map[reg_id] = reg_entry
                bank_entry["_reg_ids"].append(reg_id)
                bank_entry["registers"].append(reg_entry)

            # Append field if present and not yet seen
            if field_id is not None:
                pair = (reg_id, field_id)
                if pair not in seen_fields:
                    seen_fields.add(pair)
                    regs_map[reg_id]["fields"].append({
                        "node_id":   field_id,
                        "name":      (field_name or "").rsplit(":", 1)[-1].strip(),
                        "docstring": (field_docstring or "").strip(),
                    })

        if not banks_map:
            return device_name_resolved, {
                "error": (
                    f"No banks found for device '{device_name_resolved}' "
                    f"(project_id={project_id}). "
                    "The device may not have been parsed yet, or may use "
                    "a bank structure not captured by CONTAINS edges."
                )
            }

        # Clean up internal tracking fields before returning
        result: List[Dict[str, Any]] = []
        for bank in banks_map.values():
            bank.pop("_reg_ids", None)
            result.append(bank)

        return device_name_resolved, result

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


def get_simics_device_list_banks_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain StructuredTool wrapping SimicsDeviceListBanksTool."""
    tool = SimicsDeviceListBanksTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name="Simics Device: List Banks, Registers and Fields",
        description=_TOOL_DESCRIPTION,
        args_schema=SimicsDeviceListBanksInput,
    )
