"""list_simics_device_feature.py — Unified listing of Simics DML device analysis results.

Consolidates the six per-feature list tools into one entry point:

  * ``attribute`` — ATTRIBUTE node feature descriptions + keywords
  * ``register``  — register side-effects (write/read) + capability keywords
  * ``event``     — Simics time-event feature descriptions + keywords
  * ``fsm``       — FSM state diagrams (Mermaid), feature text, states + keywords
  * ``interface`` — PORT/CONNECT interface feature descriptions + keywords
  * ``keyword``   — keyword-only feature and capability summaries

Multiple features can be requested at once by joining with ``+``, e.g.
``feature="register+event"`` or ``feature="all"`` (all six).

Each feature section is fetched from device storage; if the corresponding
analysis pipeline has not been run yet, it is triggered automatically before
the results are returned.

Return value schema
-------------------
When a **single** feature is requested the matching section is returned
**flat** at the top level together with the common header fields.

When **multiple** features are requested the per-feature data lives under a
``"features"`` key::

    {
      "device_name":  "<resolved device name>",
      "project_id":   "<project uuid>",
      "features": {
        "attribute": {
          "cached": true,
          "generated": false,
          "total_attributes": <int>,
          "done":  <int>,
          "failed": <int>,
          "status_counts": {...},
          "attributes": [
            {
              "node_id":  "<neo4j node id>",
              "name":     "<attribute name>",
              "feature":  "<hardware/config description>",
              "keywords": ["...", ...]
            },
            ...
          ]
        },
        "register": {
          "cached": true,
          "generated": false,
          "banks": {
            "<bank_name>": {
              "<reg_name>": {
                "write_side_effect":  "<text or null>",
                "read_side_effect":   "<text or null>",
                "keywords":           ["<keyword>", ...]
              }
            }
          },
          "summary": {
            "total_banks":      <int>,
            "total_registers":  <int>,
            "total_done":       <int>,
            "total_pending":    <int>,
            "total_processing": <int>,
            "total_failed":     <int>
          }
        },
        "event": {
          "cached": true,
          "generated": false,
          "total_events": <int>,
          "done":  <int>,
          "failed": <int>,
          "status_counts": {...},
          "events": [
            {
              "node_id":  "<neo4j node id>",
              "name":     "<event name>",
              "feature":  "<hardware description>",
              "keywords": ["...", ...]
            },
            ...
          ]
        },
        "fsm": {
          "cached": true,
          "generated": false,
          "total_fsms": <int>,
          "done":  <int>,
          "failed": <int>,
          "status_counts": {...},
          "fsms": [
            {
              "node_id":   "<node id>",
              "name":      "<fsm name>",
              "docstring": "<fsm docstring>",
              "flowchart": "<mermaid stateDiagram-v2 text>",
              "feature":   "<hardware description>",
              "keywords":  ["...", ...],
              "event_names": ["<event_name>", ...],
              "event_triggering_points": [...],
              "unconditional_handlers":  [...],
              "states": [
                {"node_id": "...", "name": "...", "docstring": "...", "kind": "init_state|state"}
              ],
              "code_map": "<str>"
            },
            ...
          ]
        },
        "interface": {
          "cached": true,
          "generated": false,
          "total_ports":    <int>,
          "total_connects": <int>,
          "done":   <int>,
          "failed": <int>,
          "status_counts": {...},
          "interfaces": [
            {
              "node_id":  "<node id>",
              "name":     "<port or connect name>",
              "kind":     "port" | "connect",
              "feature":  "<hardware description>",
              "keywords": ["...", ...]
            },
            ...
          ]
        }
      }
    }

When a single feature is requested the ``"features"`` wrapper is omitted and
the feature's fields are merged into the top-level dict.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from typing import Any, Dict, List, Literal, Optional, Union

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.modules.intelligence.tools.simics_device_tools.device_storage import (
    FsmStatus,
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

_VALID_FEATURES = frozenset({"attribute", "register", "event", "fsm", "interface", "keyword"})

# ---------------------------------------------------------------------------
# Tool description
# ---------------------------------------------------------------------------

_TOOL_DESCRIPTION = """\
List hardware analysis results for a Simics DML device.

Use the ``feature`` parameter to choose what to return:
  - "attribute" — per-attribute feature descriptions and capability keywords
                  (configuration params, checkpoint state, pseudo attributes)
  - "register"  — per-register write/read side-effects and capability keywords,
                  grouped by bank
  - "event"     — per-event feature descriptions and capability keywords
  - "fsm"       — per-FSM state diagrams (Mermaid stateDiagram-v2), feature
                  descriptions, states, and capability keywords
  - "interface" — per-interface (PORT/CONNECT) feature descriptions and
                  capability keywords
  - "keyword"   — device-level capability keyword map derived from register
                  side-effect analysis
  - Combine with "+" e.g. "register+event+fsm" or use "all" for all six.

If the requested analysis pipeline has not been run yet for the device,
the tool triggers it automatically before returning results.

:param project_id:  Potpie project UUID.
:param device_name: DML device name (case-insensitive partial match).
:param feature:     Which feature(s) to return (see above).

Returns a dict with device_name, project_id, and either flat top-level fields
(single feature) or a "features" dict (multiple features).
"""

# ---------------------------------------------------------------------------
# Input schema
# ---------------------------------------------------------------------------


class ListSimicsDeviceFeatureInput(BaseModel):
    project_id: str = Field(..., description="Potpie project UUID.")
    device_name: str = Field(
        ..., description="DML device name (case-insensitive partial match)."
    )
    feature: str = Field(
        default="all",
        description=(
            'Which feature(s) to return.  One of "attribute", "register", "event", "fsm", '
            '"interface", "keyword", a "+" joined combination such as "register+event", '
            'or "all" for all six.'
        ),
    )

    @field_validator("feature", mode="before")
    @classmethod
    def _normalise(cls, v: str) -> str:
        v = v.strip().lower()
        if v == "all":
            return "+".join(sorted(_VALID_FEATURES))
        # Validate each token
        tokens = [t.strip() for t in v.split("+") if t.strip()]
        unknown = [t for t in tokens if t not in _VALID_FEATURES]
        if unknown:
            raise ValueError(
                f"Unknown feature(s): {unknown!r}. "
                f"Valid choices: {sorted(_VALID_FEATURES)}"
            )
        return "+".join(sorted(set(tokens)))


# ---------------------------------------------------------------------------
# Per-feature output formatters (aligned with device_storage record shapes)
# ---------------------------------------------------------------------------


def _build_attribute_section(storage) -> Dict[str, Any]:
    """Build the 'attribute' feature dict from device storage.

    Storage record shape (attributes dict, keyed by node_id)::

        {
          "node_id":     "...",
          "name":        "<attribute name>",
          "docstring":   "...",
          "device_name": "...",
          "project_id":  "...",
          "status":      "done",
          "feature":     "<LLM description>",
          "keywords":    ["watchdog-timeout-config", ...],
          "error_msg":   null
        }
    """
    all_items = storage.all_attributes()
    counts: Dict[str, int] = {
        RegStatus.PENDING: 0,
        RegStatus.PROCESSING: 0,
        RegStatus.DONE: 0,
        RegStatus.FAILED: 0,
    }
    for rec in all_items.values():
        s = rec.get("status", RegStatus.PENDING)
        if s in counts:
            counts[s] += 1

    done_items = storage.get_attributes_by_status(RegStatus.DONE)
    attributes_out: List[Dict[str, Any]] = sorted(
        [
            {
                "node_id": rec.get("node_id", nid),
                "name": rec.get("name", ""),
                "feature": rec.get("feature") or "",
                "keywords": rec.get("keywords") or [],
            }
            for nid, rec in done_items.items()
        ],
        key=lambda x: x["name"],
    )
    structure = storage.get_structure()
    return {
        "total_attributes": len(structure.get("attributes", [])),
        "done": counts[RegStatus.DONE],
        "failed": counts[RegStatus.FAILED],
        "status_counts": counts,
        "attributes": attributes_out,
    }


def _build_register_section(storage) -> Dict[str, Any]:
    """Build the 'register' feature dict from device storage.

    Storage record shape (registers dict, keyed by node_id)::

        {
          "node_id":     "...",
          "reg_name":    "WDOGLOAD",
          "bank_name":   "regs",
          "device_name": "...",
          "project_id":  "...",
          "status":      "done",
          "write_effect": "...",
          "read_effect":  "...",
          "keywords":     ["watchdog", "counter"],
          "error_msg":    null
        }
    """
    all_registers = storage.all_registers()
    status_counts = storage.get_register_status_counts()

    banks: Dict[str, Dict[str, Any]] = {}
    for _nid, rec in all_registers.items():
        if rec.get("status") != RegStatus.DONE:
            continue
        bank_name = rec.get("bank_name") or ""
        reg_name = rec.get("reg_name") or _nid
        banks.setdefault(bank_name, {})[reg_name] = {
            "write_side_effect": rec.get("write_effect"),
            "read_side_effect": rec.get("read_effect"),
            "keywords": rec.get("keywords") or [],
        }

    sorted_banks = {
        bank: dict(sorted(regs.items())) for bank, regs in sorted(banks.items())
    }
    return {
        "banks": sorted_banks,
        "summary": {
            "total_banks": len(sorted_banks),
            "total_registers": status_counts.get("all", 0),
            "total_done": status_counts.get(RegStatus.DONE, 0),
            "total_pending": status_counts.get(RegStatus.PENDING, 0),
            "total_processing": status_counts.get(RegStatus.PROCESSING, 0),
            "total_failed": status_counts.get(RegStatus.FAILED, 0),
        },
    }


def _build_event_section(storage) -> Dict[str, Any]:
    """Build the 'event' feature dict from device storage.

    Storage record shape (events dict, keyed by node_id)::

        {
          "node_id":     "...",
          "name":        "<event name>",
          "docstring":   "...",
          "text":        "...",
          "device_name": "...",
          "project_id":  "...",
          "status":      "done",
          "feature":     "<LLM description>",
          "keywords":    ["watchdog-timer", ...],
          "error_msg":   null
        }
    """
    all_items = storage.all_events()
    counts: Dict[str, int] = {
        FsmStatus.PENDING: 0,
        FsmStatus.PROCESSING: 0,
        FsmStatus.DONE: 0,
        FsmStatus.FAILED: 0,
    }
    for rec in all_items.values():
        s = rec.get("status", FsmStatus.PENDING)
        if s in counts:
            counts[s] += 1

    done_items = storage.get_events_by_status(FsmStatus.DONE)
    events_out: List[Dict[str, Any]] = sorted(
        [
            {
                "node_id": rec.get("node_id", nid),
                "name": rec.get("name", ""),
                "feature": rec.get("feature") or "",
                "keywords": rec.get("keywords") or [],
            }
            for nid, rec in done_items.items()
        ],
        key=lambda x: x["name"],
    )
    structure = storage.get_structure()
    return {
        "total_events": len(structure.get("events", [])),
        "done": counts[FsmStatus.DONE],
        "failed": counts[FsmStatus.FAILED],
        "status_counts": counts,
        "events": events_out,
    }


def _build_fsm_section(storage) -> Dict[str, Any]:
    """Build the 'fsm' feature dict from device storage.

    FSM storage record shape (fsms dict, keyed by node_id)::

        {
          "node_id":     "...",
          "name":        "<fsm name>",
          "docstring":   "...",
          "device_name": "...",
          "project_id":  "...",
          "status":      "done",
          "flowchart":   "<mermaid stateDiagram-v2 block>",
          "feature":     "<LLM description>",
          "keywords":    ["watchdog-countdown", "timeout-reset"],
          "event_names": ["wdog_timeout", "wdog_reload"],
          "init_states": [{"node_id": "...", "name": "...", "docstring": "..."}],
          "states":      [{"node_id": "...", "name": "...", "docstring": "..."}],
          "unconditional_handlers":  [{"node_id": "...", "name": "...", "event_name": "..."}],
          "event_triggering_points": [{"node_id": "...", "name": "...", "file_path": "...", "event_name": "..."}],
          "code_map":    "<str>",
          "error_msg":   null
        }
    """
    all_items = storage.all_fsms()
    counts: Dict[str, int] = {
        FsmStatus.PENDING: 0,
        FsmStatus.PROCESSING: 0,
        FsmStatus.DONE: 0,
        FsmStatus.FAILED: 0,
    }
    for rec in all_items.values():
        s = rec.get("status", FsmStatus.PENDING)
        if s in counts:
            counts[s] += 1

    # Build output sorted by name; combine init_states + states with a "kind" tag.
    fsms_out: List[Dict[str, Any]] = []
    for rec in sorted(all_items.values(), key=lambda r: r.get("name", "")):
        if rec.get("status") != FsmStatus.DONE:
            continue
        states_out: List[Dict[str, Any]] = [
            {
                "node_id": s.get("node_id", ""),
                "name": s.get("name", ""),
                "docstring": s.get("docstring", ""),
                "kind": "init_state",
            }
            for s in (rec.get("init_states") or [])
        ] + [
            {
                "node_id": s.get("node_id", ""),
                "name": s.get("name", ""),
                "docstring": s.get("docstring", ""),
                "kind": "state",
            }
            for s in (rec.get("states") or [])
        ]
        fsms_out.append(
            {
                "node_id": rec.get("node_id", ""),
                "name": rec.get("name", ""),
                "docstring": rec.get("docstring", ""),
                "flowchart": rec.get("flowchart", "") or "",
                "feature": rec.get("feature", "") or "",
                "keywords": rec.get("keywords", []) or [],
                "event_names": rec.get("event_names", []) or [],
                "event_triggering_points": rec.get("event_triggering_points", []) or [],
                "unconditional_handlers": rec.get("unconditional_handlers", []) or [],
                "states": states_out,
                "code_map": rec.get("code_map", "") or "",
            }
        )

    structure = storage.get_structure()
    return {
        "total_fsms": len(structure.get("fsms", [])),
        "done": counts[FsmStatus.DONE],
        "failed": counts[FsmStatus.FAILED],
        "status_counts": counts,
        "fsms": fsms_out,
    }


def _build_interface_section(storage) -> Dict[str, Any]:
    """Build the 'interface' feature dict from device storage.

    Interface storage record shape (interfaces dict, keyed by node_id)::

        {
          "node_id":     "...",
          "name":        "int_line",
          "kind":        "port" | "connect",
          "docstring":   "...",
          "device_name": "...",
          "project_id":  "...",
          "status":      "done",
          "feature":     "<LLM description>",
          "keywords":    ["interrupt-output", "signal"],
          "error_msg":   null
        }
    """
    all_recs = storage.all_interfaces()
    done_recs = storage.get_interfaces_by_status(RegStatus.DONE)
    counts = storage.get_interface_status_counts()

    total_ports = sum(1 for r in all_recs.values() if r.get("kind") == "port")
    total_connects = sum(1 for r in all_recs.values() if r.get("kind") == "connect")

    interfaces_out: List[Dict[str, Any]] = sorted(
        [
            {
                "node_id": rec.get("node_id", nid),
                "name": rec.get("name", ""),
                "kind": rec.get("kind", ""),
                "feature": rec.get("feature") or "",
                "keywords": rec.get("keywords") or [],
            }
            for nid, rec in done_recs.items()
        ],
        key=lambda x: (x["kind"], x["name"]),
    )
    return {
        "total_ports": total_ports,
        "total_connects": total_connects,
        "done": counts.get(RegStatus.DONE, 0),
        "failed": counts.get(RegStatus.FAILED, 0),
        "status_counts": counts,
        "interfaces": interfaces_out,
    }


# ---------------------------------------------------------------------------
# Per-feature dispatch: (pipeline_step, analyser_module, analyser_class, builder_fn, no_flag)
# ---------------------------------------------------------------------------

_FEATURE_DISPATCH: Dict[str, Dict[str, Any]] = {
    "attribute": {
        "step": PipelineStep.ATTRIBUTE_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_attribute_tool",
        "analyser_cls": "AnalyzeAttributeTool",
        "builder": _build_attribute_section,
        "no_flag": "no_attributes",
        "empty_result": {
            "total_attributes": 0,
            "done": 0,
            "failed": 0,
            "status_counts": {
                FsmStatus.PENDING: 0,
                FsmStatus.PROCESSING: 0,
                FsmStatus.DONE: 0,
                FsmStatus.FAILED: 0,
            },
            "attributes": [],
        },
    },
    "register": {
        "step": PipelineStep.REGISTER_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool",
        "analyser_cls": "AnalyzeRegisterSideEffectTool",
        "builder": _build_register_section,
        "no_flag": "no_registers",
        "empty_result": {
            "banks": {},
            "summary": {
                "total_banks": 0,
                "total_registers": 0,
                "total_done": 0,
                "total_pending": 0,
                "total_processing": 0,
                "total_failed": 0,
            },
        },
    },
    "event": {
        "step": PipelineStep.EVENT_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_event_tool",
        "analyser_cls": "AnalyzeEventTool",
        "builder": _build_event_section,
        "no_flag": "no_events",
        "empty_result": {
            "total_events": 0,
            "done": 0,
            "failed": 0,
            "status_counts": {
                FsmStatus.PENDING: 0,
                FsmStatus.PROCESSING: 0,
                FsmStatus.DONE: 0,
                FsmStatus.FAILED: 0,
            },
            "events": [],
        },
    },
    "fsm": {
        "step": PipelineStep.FSM_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_fsm_tool",
        "analyser_cls": "AnalyzeFsmTool",
        "builder": _build_fsm_section,
        "no_flag": "no_fsms",
        "empty_result": {
            "total_fsms": 0,
            "done": 0,
            "failed": 0,
            "status_counts": {
                FsmStatus.PENDING: 0,
                FsmStatus.PROCESSING: 0,
                FsmStatus.DONE: 0,
                FsmStatus.FAILED: 0,
            },
            "fsms": [],
        },
    },
    "interface": {
        "step": PipelineStep.INTERFACE_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_interface_tool",
        "analyser_cls": "AnalyzeInterfaceTool",
        "builder": _build_interface_section,
        "no_flag": "no_interfaces",
        "empty_result": {
            "total_ports": 0,
            "total_connects": 0,
            "done": 0,
            "failed": 0,
            "status_counts": {},
            "interfaces": [],
        },
    },
    "keyword": {
        "step": PipelineStep.REGISTER_ANALYSIS,
        "analyser_mod": "app.modules.intelligence.tools.simics_device_tools.analyze_register_side_effect_tool",
        "analyser_cls": "AnalyzeRegisterSideEffectTool",
        "builder": lambda storage: {"capability_keywords": storage.get_capability_keywords()},
        "no_flag": None,
        "empty_result": {"capability_keywords": {}},
    },
}


# ---------------------------------------------------------------------------
# Core async implementation
# ---------------------------------------------------------------------------


async def _fetch_feature(
    feature: str,
    storage,
    sql_db: Session,
    user_id: str,
    project_id: str,
    device_name: str,
) -> Dict[str, Any]:
    """Fetch one feature section — trigger analysis if not READY.

    Returns a dict with at least ``cached`` and ``generated`` bool fields
    plus the feature-specific payload keys.
    """
    dispatch = _FEATURE_DISPATCH[feature]
    step: str = dispatch["step"]
    builder = dispatch["builder"]
    no_flag: Optional[str] = dispatch["no_flag"]
    empty_result: Dict[str, Any] = dispatch["empty_result"]

    structure = storage.get_structure()

    # Short-circuit: exploration confirmed this feature type is absent.
    if no_flag and structure.get(no_flag):
        logger.info(
            f"ListSimicsDeviceFeature: {no_flag} set for device='{device_name}' "
            f"— skipping {feature} analysis."
        )
        return {
            "cached": True,
            "generated": False,
            "message": f"Device '{device_name}' has no {feature} nodes.",
            **empty_result,
        }

    step_status = storage.get_step_status(step)

    if step_status == StepStatus.READY:
        logger.info(
            f"ListSimicsDeviceFeature: {feature} analysis READY for "
            f"device='{device_name}' — returning cached results."
        )
        return {"cached": True, "generated": False, **builder(storage)}

    if step_status == StepStatus.PROCESSING:
        logger.info(
            f"ListSimicsDeviceFeature: {feature} analysis in progress for "
            f"device='{device_name}'."
        )
        return {
            "cached": False,
            "generated": False,
            "message": (
                f"{feature.capitalize()} analysis is currently in progress. "
                "Call again once it completes."
            ),
            **empty_result,
        }

    # NOT_READY or FAILED: trigger the analyser.
    logger.info(
        f"ListSimicsDeviceFeature: {feature} analysis not ready for "
        f"device='{device_name}' (status={step_status}) — running analyser."
    )
    mod_path = dispatch["analyser_mod"]
    cls_name = dispatch["analyser_cls"]
    import importlib

    mod = importlib.import_module(mod_path)
    analyser = getattr(mod, cls_name)(sql_db=sql_db, user_id=user_id)

    result = await analyser.arun(
        project_id=project_id,
        device_name=device_name,
        refresh=False,
    )

    if "error" in result:
        logger.error(
            f"ListSimicsDeviceFeature: {cls_name} failed for "
            f"device='{device_name}': {result['error']}"
        )
        return {
            "cached": False,
            "generated": False,
            **empty_result,
            "error": result["error"],
        }

    storage.reload()
    return {"cached": False, "generated": True, **builder(storage)}


# ---------------------------------------------------------------------------
# Tool implementation
# ---------------------------------------------------------------------------


class ListSimicsDeviceFeatureTool:
    """Unified listing of Simics DML device analysis results."""

    name = "list_simics_device_feature"
    description = _TOOL_DESCRIPTION

    def __init__(self, sql_db: Session, user_id: str) -> None:
        self._sql_db = sql_db
        self._user_id = user_id

    async def arun(
        self,
        project_id: str,
        device_name: str,
        feature: str = "all",
    ) -> Dict[str, Any]:
        """Return requested feature analyses for the device.

        Parameters
        ----------
        project_id:
            Potpie project UUID.
        device_name:
            DML device name (case-insensitive partial match).
        feature:
            One of ``"register"``, ``"event"``, ``"fsm"``, ``"interface"``,
            a ``"+"``-joined combination, or ``"all"``.
        """
        # Normalise via the validator (handles "all" + dedup + sort).
        _inp = ListSimicsDeviceFeatureInput(
            project_id=project_id, device_name=device_name, feature=feature
        )
        features_requested = _inp.feature.split("+")

        storage = get_device_storage(project_id=project_id, device_name=device_name)

        # Fetch all requested features concurrently.
        tasks = {
            feat: _fetch_feature(
                feat, storage, self._sql_db, self._user_id, project_id, device_name
            )
            for feat in features_requested
        }
        results = {}
        for feat, coro in tasks.items():
            results[feat] = await coro

        resolved_device_name = getattr(storage, "device_name", None) or device_name
        header: Dict[str, Any] = {
            "device_name": resolved_device_name,
            "project_id": project_id,
        }

        # Single feature → flat response (backward-compatible with old tools).
        if len(features_requested) == 1:
            return {**header, **results[features_requested[0]]}

        # Multiple features → nested under "features".
        return {**header, "features": results}

    def run(
        self,
        project_id: str,
        device_name: str,
        feature: str = "all",
    ) -> Dict[str, Any]:
        """Synchronous wrapper around :meth:`arun`."""
        coro = self.arun(
            project_id=project_id, device_name=device_name, feature=feature
        )
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    return pool.submit(asyncio.run, coro).result()
            return loop.run_until_complete(coro)
        except RuntimeError:
            return asyncio.run(coro)


# ---------------------------------------------------------------------------
# LangChain StructuredTool factory
# ---------------------------------------------------------------------------


def get_list_simics_device_feature_tool(
    sql_db: Session, user_id: str
) -> StructuredTool:
    """Return a LangChain :class:`StructuredTool` wrapping
    :class:`ListSimicsDeviceFeatureTool`."""
    tool = ListSimicsDeviceFeatureTool(sql_db=sql_db, user_id=user_id)
    return StructuredTool.from_function(
        coroutine=tool.arun,
        func=tool.run,
        name=tool.name,
        description=tool.description,
        args_schema=ListSimicsDeviceFeatureInput,
        return_direct=False,
    )
