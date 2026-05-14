"""list_register_side_effect_tool.py — List side-effects for all registers in a Simics DML device.

Readiness check
---------------
Before listing, the tool checks whether all registers have been analysed
(status ``done`` or ``failed``).  If any register is still ``pending`` or
``processing``, it runs :class:`AnalyzeRegisterSideEffectTool` and waits until
every register reaches a terminal state (``done`` | ``failed``).

If the device has no stored structure yet, the analyser's ``_ensure_structure``
step will call ``SimicsDeviceListBanksTool`` first (same automatic fallback as
:class:`GetRegisterSideEffectTool`).

Output format
-------------
::

    {
      "device_name": "<device>",
      "project_id":  "<uuid>",
      "banks": {
        "<bank_name>": {
          "<register_name>": {
            "write_side_effect":  "<text or null>",
            "read_side_effect":   "<text or null>",
          "capability_keyword": ["<keyword>", ...]
          },
          ...
        },
        ...
      },
      "summary": {
        "total_banks":      <int>,
        "total_registers":  <int>,
        "total_done":       <int>,
        "total_pending":    <int>,
        "total_processing": <int>,
        "total_failed":     <int>
      }
    }

Only registers with status ``done`` appear under ``banks``.
``failed`` registers are counted in ``summary.total_failed`` but omitted from
the listing since they have no valid side-effect text.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Any, Dict

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    RegStatus,
    get_device_storage,
)
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
List all register side-effects for a Simics DML device, grouped by bank.

Readiness check: if any registers have not yet been analysed (status pending or
processing), the tool triggers the register side-effect analyser and waits for
all registers to reach a terminal state (done or failed) before returning.

:param project_id:   string — Potpie project UUID.
:param device_name:  string — DML device name (case-insensitive partial match).

Returns a dict with:
  - device_name   (string)
  - project_id    (string)
  - banks         (dict) — keyed by bank name; each value maps register_name to
                           {write_side_effect, read_side_effect, capability_keyword}
  - summary       (dict) — {total_banks, total_registers, total_done,
                             total_pending, total_processing, total_failed}
"""


# ---------------------------------------------------------------------------
# Pydantic input schema
# ---------------------------------------------------------------------------


class ListRegisterSideEffectInput(BaseModel):
    project_id:  str = Field(..., description="Potpie project UUID.")
    device_name: str = Field(..., description="DML device name (case-insensitive partial match).")


# ---------------------------------------------------------------------------
# Tool class
# ---------------------------------------------------------------------------


class ListRegisterSideEffectTool:
    """List all analysed register side-effects for a device, running analysis first if needed."""

    name = "list_register_side_effect"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db  = sql_db
        self.user_id = user_id
        self._analyser = None

    # ------------------------------------------------------------------
    # Lazy analyser access (avoids circular import at module load)
    # ------------------------------------------------------------------

    def _get_analyser(self):
        if self._analyser is None:
            from app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool import (
                AnalyzeRegisterSideEffectTool,
            )
            self._analyser = AnalyzeRegisterSideEffectTool(self.sql_db, self.user_id)
        return self._analyser

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    async def arun(self, project_id: str, device_name: str) -> Dict[str, Any]:
        """Return all register side-effects grouped by bank (async).

        Triggers analysis if any registers are not yet in a terminal state.
        """
        storage = get_device_storage(project_id=project_id, device_name=device_name)
        analyser = self._get_analyser()

        # Ensure the bank/register structure is populated first.
        if not storage.structure_is_populated():
            logger.info(
                "ListRegisterSideEffectTool: structure missing — populating for device='{}'",
                device_name,
            )
            await analyser._ensure_structure(storage, project_id, device_name)
            storage.reload()

        # Check whether all registers are in a terminal state.
        counts = storage.get_status_counts()
        non_terminal = counts.get(RegStatus.PENDING, 0) + counts.get(RegStatus.PROCESSING, 0)

        if non_terminal > 0:
            logger.info(
                "ListRegisterSideEffectTool: {} register(s) not yet analysed for device='{}' — running analyser …",
                non_terminal,
                device_name,
            )
            await analyser.arun(
                project_id=project_id,
                device_name=device_name,
                refresh=False,  # only pending/failed registers are processed
            )
            storage.reload()

        return _build_output(storage)

    def run(self, project_id: str, device_name: str) -> Dict[str, Any]:
        """Return all register side-effects grouped by bank (sync wrapper)."""
        coro = self.arun(project_id=project_id, device_name=device_name)
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    return pool.submit(asyncio.run, coro).result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)

    # ------------------------------------------------------------------
    # LangChain StructuredTool factory
    # ------------------------------------------------------------------

    def as_tool(self) -> StructuredTool:
        """Return a :class:`langchain_core.tools.StructuredTool` wrapping this tool."""
        return StructuredTool.from_function(
            func=self.run,
            coroutine=self.arun,
            name=self.name,
            description=_TOOL_DESCRIPTION,
            args_schema=ListRegisterSideEffectInput,
        )


# ---------------------------------------------------------------------------
# Output builder
# ---------------------------------------------------------------------------


def _build_output(storage) -> Dict[str, Any]:
    """Reshape done register records into the bank-grouped output dict."""
    all_registers = storage.all_registers()
    status_counts = storage.get_status_counts()

    banks: Dict[str, Dict[str, Dict[str, Any]]] = {}

    for _node_id, rec in all_registers.items():
        if rec.get("status") != RegStatus.DONE:
            continue

        bank_name = rec.get("bank_name") or ""
        reg_name  = rec.get("reg_name")  or _node_id

        banks.setdefault(bank_name, {})[reg_name] = {
            "write_side_effect":  rec.get("write_effect"),
            "read_side_effect":   rec.get("read_effect"),
            "capability_keyword": rec.get("keywords") or [],
        }

    # Stable alphabetical ordering
    sorted_banks = {
        bank: dict(sorted(regs.items()))
        for bank, regs in sorted(banks.items())
    }

    return {
        "device_name": storage._device_name,
        "project_id":  storage._project_id,
        "banks":       sorted_banks,
        "summary": {
            "total_banks":      len(sorted_banks),
            "total_registers":  status_counts.get("all", 0),
            "total_done":       status_counts.get(RegStatus.DONE, 0),
            "total_pending":    status_counts.get(RegStatus.PENDING, 0),
            "total_processing": status_counts.get(RegStatus.PROCESSING, 0),
            "total_failed":     status_counts.get(RegStatus.FAILED, 0),
        },
    }


# ---------------------------------------------------------------------------
# Factory helper (mirrors get_register_side_effect_tool pattern)
# ---------------------------------------------------------------------------


def list_register_side_effect_tool(sql_db: Session, user_id: str) -> StructuredTool:
    """Convenience function returning a ready-to-use :class:`StructuredTool`."""
    return ListRegisterSideEffectTool(sql_db, user_id).as_tool()

