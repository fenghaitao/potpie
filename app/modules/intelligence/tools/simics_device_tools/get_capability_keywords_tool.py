"""get_capability_keywords_tool.py — Return the device-level capability keyword set.

Returns the ``capability_keywords`` list stored in :class:`SimicsDeviceStorage`.

* If the keyword list is already populated → returns it immediately.
* If empty (analysis has not run yet) → runs :class:`AnalyzeRegisterSideEffectTool`
  for the whole device first, then returns the merged keyword set.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.modules.intelligence.tools.simics_device_tools.device_storage import get_device_storage
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

_TOOL_DESCRIPTION = """\
Return the capability keyword set for a Simics DML device.

The capability keywords are a deduplicated union of all short hardware concept
names (e.g. "Q-channel", "interrupt", "watchdog-reset") extracted from every
active register's side-effect analysis.

  - If analysis has already been run for this device the stored keyword list is
    returned immediately (no LLM calls).
  - If the keyword list is empty, the full register-side-effect analysis is run
    first and the result is returned.

:param project_id:  string — Potpie project UUID.
:param device_name: string — DML device name (case-insensitive partial match).

Returns a dict with: device_name, project_id, capability_keywords (sorted list).
"""


class GetCapabilityKeywordsInput(BaseModel):
    project_id:  str = Field(description="Potpie project UUID")
    device_name: str = Field(description="DML device name (case-insensitive partial match)")


class GetCapabilityKeywordsTool:
    name = "get_capability_keywords"

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self.sql_db  = sql_db
        self.user_id = user_id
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
        project_id:  str,
        device_name: str,
    ) -> Dict[str, Any]:
        storage = get_device_storage(project_id=project_id, device_name=device_name)

        # Fast path: already have keywords
        keywords = storage.get_capability_keywords()
        if keywords:
            logger.info(
                f"GetCapabilityKeywordsTool: returning cached capability_keywords "
                f"({len(keywords)} keywords) for device='{device_name}'"
            )
            return _format_result(device_name, project_id, keywords)

        # No keywords yet — run full analysis
        logger.info(
            f"GetCapabilityKeywordsTool: capability_keywords not found for "
            f"device='{device_name}' — running full analysis."
        )
        analyser_result = await self._get_analyser().arun(
            project_id=project_id,
            device_name=device_name,
            refresh=False,
        )

        if "error" in analyser_result:
            return {"error": analyser_result["error"]}

        # Re-read from storage (analyser persists the merged keywords)
        storage.reload()
        keywords = storage.get_capability_keywords()
        return _format_result(device_name, project_id, keywords)

    def run(
        self,
        project_id:  str,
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
# Helper
# ---------------------------------------------------------------------------


def _format_result(
    device_name: str, project_id: str, keywords: Dict[str, Any]
) -> Dict[str, Any]:
    return {
        "device_name":         device_name,
        "project_id":          project_id,
        "capability_keywords": keywords,
        "count":               len(keywords),
    }


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_capability_keywords_tool(sql_db: Session, user_id: str) -> StructuredTool:
    tool = GetCapabilityKeywordsTool(sql_db, user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=GetCapabilityKeywordsTool.name,
        description=_TOOL_DESCRIPTION,
        args_schema=GetCapabilityKeywordsInput,
    )
