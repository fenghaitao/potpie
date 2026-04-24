"""get_register_side_effect_tool.py — Return the simulated side effects for one register.

Looks up the register in :class:`SimicsDeviceStorage` by bank + register name.

* If status is ``done``     → returns the cached side-effect immediately.
* If status is not ``done`` → runs :class:`AnalyzeRegisterSideEffectTool` scoped
  to just that one register (by resetting its status to ``pending`` and triggering
  the analyser with ``batch_size=1``), then returns the result.

If the device has no stored structure yet, the analyser's ``_ensure_structure``
step will call ``SimicsDeviceListBanksTool`` first (same automatic fallback).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.intelligence.tools.simics_device_tools.device_storage import RegStatus, get_device_storage
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

_TOOL_DESCRIPTION = """\
Return the simulated read/write side effects for a single DML register.

Looks up the register in device storage:
  - If analysis is already done (status=done) the cached result is returned immediately.
  - Otherwise the register is analysed on-demand (calls the LLM) before returning.

If the device has no structure cached yet, the bank/register/field hierarchy is
fetched from the Neo4j code graph first.

:param project_id:   string — Potpie project UUID.
:param device_name:  string — DML device name (case-insensitive partial match).
:param bank_name:    string — bank that contains the register (e.g. "regs").
:param register_name: string — register name (e.g. "WDOGLOAD").

Returns a dict with: node_id, reg_name, bank_name, write_effect, read_effect, keywords.
"""


class GetRegisterSideEffectInput(BaseModel):
    project_id:    str = Field(description="Potpie project UUID")
    device_name:   str = Field(description="DML device name (case-insensitive partial match)")
    bank_name:     str = Field(description="Bank that contains the register, e.g. 'regs'")
    register_name: str = Field(description="Register name, e.g. 'WDOGLOAD'")


class GetRegisterSideEffectTool:
    name = "get_register_side_effect"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db  = sql_db
        self.user_id = user_id
        # Lazy-init to avoid circular imports at module load time
        self._analyser = None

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

    async def arun(
        self,
        project_id:    str,
        device_name:   str,
        bank_name:     str,
        register_name: str,
    ) -> Dict[str, Any]:
        storage = get_device_storage(project_id=project_id, device_name=device_name)

        # Ensure structure exists first — the analyser handles this, but we need it
        # to look up the register by name.
        analyser = self._get_analyser()
        if not storage.structure_is_populated():
            logger.info(
                f"GetRegisterSideEffectTool: structure missing — populating for device='{device_name}'"
            )
            await analyser._ensure_structure(storage, project_id, device_name)

        # Find the register node_id by bank + register name
        node_id = _find_register_node_id(storage, bank_name, register_name)
        if node_id is None:
            return {
                "error": (
                    f"Register '{register_name}' not found in bank '{bank_name}' "
                    f"for device '{device_name}'. "
                    "Check that the bank and register names are correct."
                )
            }

        rec = storage.get_register(node_id)

        # Already done → fast path
        if rec and rec.get("status") == RegStatus.DONE:
            return _format_result(rec)

        # Not done → reset to pending and run the analyser for just this register
        logger.info(
            f"GetRegisterSideEffectTool: register {bank_name}/{register_name} not yet analysed — running analyser"
        )
        storage.upsert_registers({node_id: {"status": RegStatus.PENDING}})
        storage.save()

        await analyser.arun(
            project_id=project_id,
            device_name=device_name,
            refresh=False,  # only pending/failed registers are processed
            batch_size=1,   # single register
        )

        # Re-read result from storage
        storage.reload()
        rec = storage.get_register(node_id)
        if rec and rec.get("status") == RegStatus.DONE:
            return _format_result(rec)
        if rec and rec.get("status") == RegStatus.FAILED:
            return {
                "error": f"Analysis failed for register '{register_name}': {rec.get('error_msg', 'unknown error')}",
            }
        return {"error": f"Analysis did not complete for register '{register_name}'."}

    def run(
        self,
        project_id:    str,
        device_name:   str,
        bank_name:     str,
        register_name: str,
    ) -> Dict[str, Any]:
        coro = self.arun(
            project_id=project_id,
            device_name=device_name,
            bank_name=bank_name,
            register_name=register_name,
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


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _find_register_node_id(storage, bank_name: str, register_name: str):
    """Search the stored structure for a register by (bank_name, register_name).

    Matching is case-insensitive.  Returns the node_id string or ``None``.
    """
    bank_lower = bank_name.strip().lower()
    reg_lower  = register_name.strip().lower()

    for bank in storage.get_structure():
        if bank.get("name", "").lower() != bank_lower:
            continue
        for reg in bank.get("registers", []):
            if reg.get("name", "").lower() == reg_lower:
                return reg.get("node_id")
    return None


def _format_result(rec: dict) -> Dict[str, Any]:
    return {
        "node_id":      rec.get("node_id", ""),
        "reg_name":     rec.get("reg_name", ""),
        "bank_name":    rec.get("bank_name", ""),
        "device_name":  rec.get("device_name", ""),
        "write_effect": rec.get("write_effect", ""),
        "read_effect":  rec.get("read_effect", ""),
        "keywords":     rec.get("keywords", []),
    }


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_register_side_effect_tool(sql_db: Session, user_id: str) -> StructuredTool:
    tool = GetRegisterSideEffectTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=GetRegisterSideEffectTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=GetRegisterSideEffectInput,
    )
