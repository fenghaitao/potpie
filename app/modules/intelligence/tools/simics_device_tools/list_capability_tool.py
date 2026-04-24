"""list_capability_tool.py — List hardware capabilities for a Simics DML device.

Retrieves capability descriptions from device storage.  If no capabilities have
been generated yet, automatically invokes :class:`AnalyzeCapabilityTool` to run
the full MAP/REDUCE pipeline first, then returns the resulting list.

Return value schema
-------------------
::

    {
      "device_name":  "<resolved device name>",
      "project_id":   "<project uuid>",
      "cached":       true | false,
      "generated":    true | false,
      "capability_status": "pending|processing|done",
      "capabilities": {
        "<capability_name>": {
          "overview":        "<overview text>",
          "features":        "<### FEATURE blocks>",
          "signal_behavior": "<signal table>",
          "code_map":        "<defines/uses listing>",
          "code_snippets":   ["<snippet1>", ...]
        },
        ...
      }
    }

``cached``    — True when capabilities were already stored (no analysis ran).
``generated`` — True when this call ran :class:`AnalyzeCapabilityTool` to
                produce the capabilities for the first time.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    CapabilityStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Maps the markdown H2 heading text used by _compose_spec → output key name.
_SECTION_HEADING_MAP = {
    "Overview":              "overview",
    "Features":              "features",
    "Output Signal Behavior": "signal_behavior",
    "Code Map":              "code_map",
}


def _parse_spec(spec: str) -> Dict[str, Any]:
    """Split a capability spec markdown string into its constituent sections.

    The spec produced by ``_compose_spec`` in ``analyze_capability_tool.py``
    uses ``## <Heading>`` markers to delineate sections.  This function
    extracts each section by name and additionally pulls every fenced code
    block (``` ... ```) from the *Features* section as a flat list under
    ``code_snippets``.

    Returns a dict with keys: ``overview``, ``features``, ``signal_behavior``,
    ``code_map``, ``code_snippets``.  Missing sections default to empty string /
    empty list.
    """
    sections: Dict[str, str] = {v: "" for v in _SECTION_HEADING_MAP.values()}

    # Split on ## headings — keep the heading text with each block
    blocks = re.split(r"\n(?=## )", spec.strip())
    for block in blocks:
        m = re.match(r"^## (.+?)\n([\s\S]*)", block)
        if not m:
            continue
        heading = m.group(1).strip()
        body    = m.group(2).strip()
        key = _SECTION_HEADING_MAP.get(heading)
        if key:
            sections[key] = body

    # Extract fenced code snippets from the Features section
    code_snippets: List[str] = re.findall(
        r"```[^\n]*\n([\s\S]*?)```", sections["features"]
    )
    # Strip leading/trailing blank lines from each snippet
    code_snippets = [s.strip() for s in code_snippets if s.strip()]

    return {**sections, "code_snippets": code_snippets}


def _structured_capabilities(capabilities: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Flatten the storage list and parse each spec into structured sections.

    Storage format::

        [{"<capability_name>": {"spec": "...", "nodes": [...]}}, ...]

    Returns::

        {
          "<capability_name>": {
            "overview":        "...",
            "features":        "...",
            "signal_behavior": "...",
            "code_map":        "...",
            "code_snippets":   ["..."]
          },
          ...
        }
    """
    result: Dict[str, Any] = {}
    for entry in capabilities:
        for cap_name, cap_data in entry.items():
            spec = cap_data.get("spec", "") if isinstance(cap_data, dict) else str(cap_data)
            result[cap_name] = _parse_spec(spec)
    return result


# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
List all hardware capability descriptions for a Simics DML device.

Looks up capability descriptions in device storage for the given device
(project_id + device_name).  If none have been generated yet, automatically
runs the full capability-analysis pipeline (which requires register side-effect
analysis to have been completed first) and returns the newly generated list.

Returns a dict with: device_name, project_id, cached (bool), generated (bool),
capability_status (str), capabilities (dict).  ``capabilities`` is a mapping of
capability name → structured spec dict with keys: overview, features,
signal_behavior, code_map, code_snippets.

Prerequisites
-------------
- analyze_register_side_effect must have been run for this device so that
  capability_keywords are populated in device storage.

:param project_id: Potpie project UUID.
:param device_name: DML device name (case-insensitive partial match).
"""


# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class ListCapabilityInput(BaseModel):
    project_id: str = Field(..., description="Potpie project UUID.")
    device_name: str = Field(
        ..., description="DML device name (case-insensitive partial match)."
    )


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------


class ListCapabilityTool:
    """Return existing capability descriptions or generate them on first call."""

    name = "list_capability"
    description = _TOOL_DESCRIPTION

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self._sql_db = sql_db
        self._user_id = user_id

    # ------------------------------------------------------------------
    # Public async entry-point
    # ------------------------------------------------------------------

    async def arun(
        self,
        project_id: str,
        device_name: str,
    ) -> Dict[str, Any]:
        """Return capabilities, generating them if not yet available.

        Parameters
        ----------
        project_id:
            Potpie project UUID.
        device_name:
            DML device name (case-insensitive partial match).
        """
        # ── Step 1: Load storage and check for existing capabilities ──────
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        existing = storage.get_capabilities()
        cap_status = storage.get_capability_status()

        if existing:
            logger.info(
                f"ListCapabilityTool: found {len(existing)} cached capability(s) "
                f"for device='{device_name}' project='{project_id}' status='{cap_status}'"
            )
            return {
                "device_name":       device_name,
                "project_id":        project_id,
                "cached":            True,
                "generated":         False,
                "capability_status": cap_status,
                "capabilities":      _structured_capabilities(existing),
            }

        # If analysis is already running in another process/request, surface that info
        if cap_status == CapabilityStatus.PROCESSING:
            logger.info(
                f"ListCapabilityTool: capability analysis already in progress for "
                f"device='{device_name}' project='{project_id}' — returning current state."
            )
            return {
                "device_name":       device_name,
                "project_id":        project_id,
                "cached":            False,
                "generated":         False,
                "capability_status": cap_status,
                "capabilities":      {},
                "message":           "Capability analysis is currently in progress. "
                                     "Call list_capability again once it completes.",
            }

        # ── Step 2: No capabilities found — run the analysis pipeline ────
        logger.info(
            f"ListCapabilityTool: no capabilities found for device='{device_name}' "
            f"project='{project_id}' — running AnalyzeCapabilityTool automatically."
        )

        from app.modules.intelligence.tools.simics_device_tools.analyze_capability_tool import (
            AnalyzeCapabilityTool,
        )

        analyser = AnalyzeCapabilityTool(sql_db=self._sql_db, user_id=self._user_id)
        result = await analyser.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=False,
        )

        if "error" in result:
            logger.error(
                f"ListCapabilityTool: AnalyzeCapabilityTool failed for "
                f"device='{device_name}': {result['error']}"
            )
            return result  # propagate the error dict as-is

        capabilities: List[Dict[str, Any]] = result.get("capabilities", [])
        logger.info(
            f"ListCapabilityTool: generated {len(capabilities)} capability(s) "
            f"for device='{device_name}'"
        )
        return {
            "device_name":       device_name,
            "project_id":        project_id,
            "cached":            False,
            "generated":         True,
            "capability_status": result.get("capability_status", CapabilityStatus.DONE),
            "capabilities":      _structured_capabilities(capabilities),
        }

    # ------------------------------------------------------------------
    # Synchronous wrapper (for use outside async contexts / LangChain)
    # ------------------------------------------------------------------

    def run(
        self,
        project_id: str,
        device_name: str,
    ) -> Dict[str, Any]:
        coro = self.arun(project_id=project_id, device_name=device_name)
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    return pool.submit(asyncio.run, coro).result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)


# ---------------------------------------------------------------------------
# LangChain StructuredTool factory
# ---------------------------------------------------------------------------


def get_list_capability_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Return a LangChain :class:`StructuredTool` wrapping :class:`ListCapabilityTool`."""
    tool = ListCapabilityTool(sql_db=sql_db, user_id=user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=tool.name,
        description=tool.description,
        args_schema=ListCapabilityInput,
        return_direct=False,
    )
