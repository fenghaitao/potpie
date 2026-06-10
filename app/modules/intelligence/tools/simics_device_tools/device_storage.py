"""device_storage.py — Persistent JSON storage for a Simics DML device.

Adapted from the register-side-effect skill's ``JsonRegDocStorage`` (which was
itself inspired by LightRAG's ``JsonDocStatusStorage``).  This version is a
proper app module that stores *all* information collected for a single Simics
DML device under one unified JSON file:

  Structural inventory (from ExploreSimicsDeviceTool)
  ├── banks[]
  │   ├── {node_id, name, docstring}
  │   └── registers[]
  │       ├── {node_id, name, docstring}
  │       └── fields[]
  │           └── {node_id, name, docstring}
  ├── fsms[]        — BANK nodes implementing the FSM template
  │   └── {node_id, name, docstring}
  ├── events[]      — EVENT nodes directly contained by the device
  │   └── {node_id, name, docstring, text}
  ├── attributes[]  — ATTRIBUTE nodes directly contained by the device
  │   └── {node_id, name, docstring}
  └── interfaces{}
      ├── input[]   — PORT nodes
      │   └── {node_id, name, docstring}
      └── output[]  — CONNECT nodes
          └── {node_id, name, docstring}
  │
  Register analysis pipeline (from the register-side-effect skill)
  └── registers{}  (keyed by register node_id)
      ├── identity:  reg_name, bank_name, device_name, project_id
      ├── pipeline:  status, created_at, updated_at
      ├── output:    write_effect, read_effect, keywords
      └── error:     error_msg (on failure)
  │
  FSM analysis pipeline (from AnalyzeFsmTool)
  └── fsm_analyses[]
      └── {node_id, name, docstring, flowchart, feature, keywords[],
           event_names[], init_states[], states[], event_triggering_points[]}

Storage location
----------------
One file per (project_id, device_name):

    {SIMICS_DEVICE_STORAGE_DIR}/{project_id}/{device_name}-storage.json

``SIMICS_DEVICE_STORAGE_DIR`` is read from the environment (default:
``simics_device_storage``).

Usage
-----
::

    from app.modules.intelligence.tools.simics_device_tools.device_storage import SimicsDeviceStorage

    storage = SimicsDeviceStorage(project_id="...", device_name="watchdog")

    # After ExploreSimicsDeviceTool returns:
    storage.upsert_structure(banks=banks_list)
    storage.save()

    # After extract_registers: register all active registers as "pending"
    storage.upsert_register_pending({r["node_id"] for r in register_rows}, meta_by_id)
    storage.save()

    # During analysis loop:
    storage.mark_register_processing(node_id)
    storage.save()
    storage.upsert_register_result(node_id, write_effect, read_effect, keywords, code_map)
    storage.save()

    # Build the final device-reg.json output:
    output = storage.build_output()
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

# ---------------------------------------------------------------------------
# Storage root (overridable via env var)
# ---------------------------------------------------------------------------

_DEFAULT_STORAGE_ROOT = "simics_device_storage"


def _storage_root() -> Path:
    """Return the root directory for all device storage files."""
    return Path(os.getenv("SIMICS_DEVICE_STORAGE_DIR", _DEFAULT_STORAGE_ROOT))


# ---------------------------------------------------------------------------
# Register-analysis pipeline status constants
# ---------------------------------------------------------------------------


class RegStatus:
    """Pipeline-processing status values for a register analysis record.

    Mirrors LightRAG's ``DocStatus`` enum.
    """

    PENDING = "pending"  # structural node registered; analysis not started
    PROCESSING = "processing"  # LLM analysis in flight
    DONE = "done"  # analysis completed successfully
    FAILED = "failed"  # analysis raised an exception


ALL_STATUSES: tuple = (
    RegStatus.PENDING,
    RegStatus.PROCESSING,
    RegStatus.DONE,
    RegStatus.FAILED,
)


class FsmStatus:
    """Lifecycle states for the per-FSM analysis pipeline.

    Each FSM entry in ``structure["fsms"]`` carries a ``status`` field that
    tracks progress through the AnalyzeFsmTool pipeline:

    ``PENDING``    — FSM discovered by ExploreSimicsDeviceTool; analysis not started.
    ``PROCESSING`` — LLM analysis task is in flight.
    ``DONE``       — Analysis completed successfully; result stored in fsm_analyses.
    ``FAILED``     — Analysis raised an exception; error recorded in fsm_analyses.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


FSM_STATUSES: tuple = (
    FsmStatus.PENDING,
    FsmStatus.PROCESSING,
    FsmStatus.DONE,
    FsmStatus.FAILED,
)


class StepStatus:
    """Readiness flag values for each top-level pipeline step.

    Used by :attr:`SimicsDeviceStorage.pipeline_flags` to record whether a
    pipeline step has ever been executed and whether it succeeded.

    ``NOT_READY``  — step has never been run for this device (initial value).
    ``PROCESSING`` — step is currently in flight.
    ``READY``      — step completed successfully; its outputs are available.
    ``FAILED``     — step was attempted but raised an exception.
    """

    NOT_READY = "not_ready"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


STEP_STATUSES: tuple = (
    StepStatus.NOT_READY,
    StepStatus.PROCESSING,
    StepStatus.READY,
    StepStatus.FAILED,
)


class PipelineStep:
    """Canonical string keys for the three-step Simics device analysis pipeline.

    Step 1  — :attr:`EXPLORATION`
        Run by ``ExploreSimicsDeviceTool``.  Discovers all banks, registers,
        fields, FSMs, events, and interface nodes (PORT / CONNECT) and stores
        them as the structural inventory.

    Step 2  — component analysis (one sub-step key per analyser):
        :attr:`REGISTER_ANALYSIS`  — run by ``AnalyzeRegisterSideEffectTool``;
            produces per-register write/read side-effects and keywords.
        :attr:`INTERFACE_ANALYSIS` — run by ``AnalyzeInterfaceTool``;
            produces per-interface feature and keywords.
        :attr:`FSM_ANALYSIS`       — run by ``AnalyzeFsmTool``;
            produces per-FSM state diagram, feature, and keywords.
        :attr:`EVENT_ANALYSIS`     — run by ``AnalyzeEventTool``;
            produces per-event feature and keywords.

    Step 3  — :attr:`CAPABILITY_ANALYSIS`
        Run by ``AnalyzeCapabilityTool``.  Combines all component keywords into
        named capability domains with full descriptions.

    New component analysers added in the future should define their step key
    here and register their ``StepStatus`` transitions via
    :meth:`SimicsDeviceStorage.set_step_status`.
    """

    # Step 1
    EXPLORATION = "exploration"
    # Step 2 sub-steps
    REGISTER_ANALYSIS = "register_analysis"
    INTERFACE_ANALYSIS = "interface_analysis"
    FSM_ANALYSIS = "fsm_analysis"
    EVENT_ANALYSIS = "event_analysis"
    ATTRIBUTE_ANALYSIS = "attribute_analysis"
    # Step 3
    CAPABILITY_ANALYSIS = "capability_analysis"


ALL_PIPELINE_STEPS: tuple = (
    PipelineStep.EXPLORATION,
    PipelineStep.REGISTER_ANALYSIS,
    PipelineStep.INTERFACE_ANALYSIS,
    PipelineStep.FSM_ANALYSIS,
    PipelineStep.EVENT_ANALYSIS,
    PipelineStep.ATTRIBUTE_ANALYSIS,
    PipelineStep.CAPABILITY_ANALYSIS,
)

# Sentinel values used in build_output() to detect "no side-effect" registers.
# These must stay aligned with the strings emitted by the register side-effect
# analyzer so exact-match checks in build_output() correctly identify
# pure-storage registers and skip them when appropriate.
_NO_WRITE = "No write side-effect simulated."
_NO_READ = "No read side-effect simulated."

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_json_file(path: Path) -> Dict[str, Any]:
    """Load a JSON file; return ``{}`` if absent or malformed."""
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _write_json_file(data: Dict[str, Any], path: Path) -> None:
    """Atomically write *data* to *path* using a temporary-file rename."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Main storage class
# ---------------------------------------------------------------------------


class SimicsDeviceStorage:
    """Unified JSON-backed storage for all data collected about one Simics DML device.

    Thread-safe for single-process use.

    The stored JSON document has the shape::

        {
          "device_name": "<resolved Neo4j name>",
          "project_id":  "<UUID>",
          "created_at":  "<ISO-8601>",
          "updated_at":  "<ISO-8601>",

          "pipeline_flags": {        # readiness of each analysis step
            "exploration":          "not_ready",   # Step 1 — ExploreSimicsDeviceTool
            "register_analysis":    "not_ready",   # Step 2a — AnalyzeRegisterSideEffectTool
            "interface_analysis":   "not_ready",   # Step 2b — AnalyzeInterfaceTool
            "fsm_analysis":         "not_ready",   # Step 2c — AnalyzeFsmTool
            "capability_analysis":  "not_ready"    # Step 3  — AnalyzeCapabilityTool
          },

          "structure": {           # dict returned by ExploreSimicsDeviceTool (Step 1 output)
            "banks": [...],         # list of bank dicts (node_id/name/docstring/registers)
            "fsms":  [...],         # BANK nodes implementing the FSM template
                                    #   {node_id, name, docstring, status}
            "events": [...],        # EVENT nodes directly contained by the device
                                    #   {node_id, name, docstring, text}
            "interfaces": {
              "input":  [...],      # PORT node stubs    {node_id, name, docstring}
              "output": [...]       # CONNECT node stubs {node_id, name, docstring}
            },
            "no_registers":   false, # true when graph confirmed no REGISTER children
            "no_interfaces":  false, # true when graph confirmed no PORT/CONNECT nodes
            "no_fsms":        false, # true when graph confirmed no FSM banks
            "no_events":      false, # true when graph confirmed no EVENT nodes
            "no_attributes":  false  # true when graph confirmed no ATTRIBUTE nodes
          },

          "registers": {              # keyed by REGISTER node_id
            "<node_id>": {
              "node_id":     "...",
              "reg_name":    "WDOGLOAD",
              "bank_name":   "regs",
              "device_name": "watchdog",
              "project_id":  "...",
              "status":      "done",         # pending|processing|done|failed
              "created_at":  "...",
              "updated_at":  "...",
              "write_effect": "...",
              "read_effect":  "...",
              "keywords":     ["watchdog", "counter"],
              "error_msg":    null
            }
          },

          "interfaces": {             # keyed by PORT/CONNECT node_id (Step 2b output)
            "<node_id>": {
              "node_id":     "...",
              "name":        "int_line",
              "kind":        "port",          # "port" (input) | "connect" (output)
              "docstring":   "...",
              "device_name": "watchdog",
              "project_id":  "...",
              "status":      "done",          # pending|processing|done|failed
              "created_at":  "...",
              "updated_at":  "...",
              "feature":     "<LLM description of what this interface endpoint does>",
              "keywords":    ["interrupt-output", "signal"],
              "error_msg":   null
            }
          },

          "fsm_analyses": [           # one entry per FSM (Step 2c output)
            {
              "node_id":   "<bank-node-id>",
              "name":      "<fsm-bank-name>",
              "docstring": "...",
              "flowchart": "<mermaid stateDiagram-v2 block>",
              "feature":   "<LLM description of the state machine behaviour>",
              "keywords":  ["watchdog-countdown", "timeout-reset"],
              "event_group_node_id": "<GROUP node-id of the .events sub-group>",
              "event_names":  ["wdog_timeout", "wdog_reload"],
              "init_states":  [{"node_id": "...", "name": "...", "docstring": "..."}],
              "states":       [{"node_id": "...", "name": "...", "docstring": "..."}],
              "unconditional_handlers": [
                {"node_id": "...", "name": "...", "event_name": "..."}
              ],
              "event_triggering_points": [
                {"node_id": "...", "name": "...", "file_path": "...", "event_name": "..."}
              ]
            }
          ],

          "capability_keywords": {    # merged keyword → node list map (register + interface + FSM)
            "<keyword>": [
              {"node_id": "...", "name": "WDOGCONTROL", "type": "register"},
              {"node_id": "...", "name": "int_line",    "type": "interface"},
              {"node_id": "...", "name": "fsm_wdog",    "type": "fsm"}
            ]
          },

          "capabilities": [           # one entry per capability domain (Step 3 output)
            {
              "<capability-name>": {
                "spec":     "<full LLM-generated description>",
                "keywords": ["<keyword>", "..."]
              }
            }
          ]
        }

    Parameters
    ----------
    project_id:
        Potpie project UUID.
    device_name:
        DML device name (as resolved from the Neo4j DEVICE node).
    storage_root:
        Override the directory root.  Defaults to ``$SIMICS_DEVICE_STORAGE_DIR``
        (or ``simics_device_storage``).
    """

    def __init__(
        self,
        project_id: str,
        device_name: str,
        storage_root: Optional[str | Path] = None,
    ) -> None:
        root = Path(storage_root) if storage_root else _storage_root()
        self._path: Path = (root / project_id / f"{device_name}-storage.json").resolve()
        self._lock = threading.RLock()
        self._dirty = False

        # In-memory document -------------------------------------------------
        raw = _load_json_file(self._path)
        self._device_name: str = raw.get("device_name", device_name)
        self._project_id: str = raw.get("project_id", project_id)
        self._created_at: str = raw.get("created_at", _now_iso())
        # pipeline readiness flags (stored BEFORE structure in the JSON)
        raw_flags: Dict[str, str] = raw.get("pipeline_flags", {})
        self._pipeline_flags: Dict[str, str] = {
            step: raw_flags.get(step, StepStatus.NOT_READY)
            for step in ALL_PIPELINE_STEPS
        }
        raw_structure = raw.get("structure", {})
        self._structure: dict = raw_structure
        # registers dict: node_id → record
        self._registers: Dict[str, Dict[str, Any]] = raw.get("registers", {})
        # device-level capability keywords map (written by AnalyzeRegisterSideEffectTool)
        # Format: {keyword: [{"node_id": ..., "reg_name": ...}, ...]}
        self._capability_keywords: Dict[str, List[Dict[str, str]]] = raw.get(
            "capability_keywords", {}
        )
        # capabilities written by AnalyzeCapabilityTool. Format: list of {capability_name: {spec, keywords}} dicts.
        self._capabilities: Dict[str, Dict[str, Any]] = raw.get("capabilities", {})
        # Interfaces analysis result: node_id → record (PORT/CONNECT interface analysis)
        # Format: {node_id: {name, kind, docstring, device_name, project_id,
        #                    status, feature, keywords, error_msg, created_at, updated_at}}
        self._interfaces: Dict[str, Dict[str, Any]] = raw.get("interfaces", {})
        # FSM analysis result: {node_id: {flowchart, feature, keywords, states, event_triggering_points, ...}}
        self._fsms: Dict[str, Dict[str, Any]] = raw.get("fsms", {})
        # Event analysis results: {node_id: {name, docstring, status, feature, keywords, error_msg, ...}}
        self._events: Dict[str, Dict[str, Any]] = raw.get("events", {})
        # Attribute analysis results: {node_id: {name, docstring, status, feature, keywords, error_msg, ...}}
        self._attributes: Dict[str, Dict[str, Any]] = raw.get("attributes", {})

    # ------------------------------------------------------------------
    # Storage file path
    # ------------------------------------------------------------------

    @property
    def path(self) -> Path:
        """Absolute path to the backing JSON file."""
        return self._path

    # =========================================================================
    # Structural inventory  (banks / registers / fields)
    # =========================================================================

    def upsert_structure(self, structure: dict) -> None:
        """Store the full structural inventory returned by ExploreSimicsDeviceTool.

        Accepts the new dict format::

            {
              "banks": [ ... ],
              "fsms":  [ {"node_id": ..., "name": ..., "docstring": ...}, ... ],
              "events": [ {"node_id": ..., "name": ..., "docstring": ..., "text": ...}, ... ],
              "interfaces": {
                "input":  [ {"node_id": ..., "name": ..., "docstring": ...}, ... ],
                "output": [ {"node_id": ..., "name": ..., "docstring": ...}, ... ]
              }
            }

        Side-effects
        ------------
        - Replaces any previously stored structure for this device.
        - Auto-populates the ``registers`` dict with ``status=pending`` for
          every REGISTER node found in the banks list that is not yet tracked.
        - Auto-populates the ``interfaces`` dict with ``status=pending`` for
          every PORT (input) and CONNECT (output) node not yet tracked.
        - Inserts new FSM entries into ``fsm_items`` with ``status=pending``
          (idempotent — existing entries are not overwritten).
        - Inserts new event entries into ``event_items`` with ``status=pending``
          (idempotent — existing entries are not overwritten).

        Call :meth:`save` afterwards to persist.
        """
        # Auto-register REGISTER nodes as pending — only when "banks" was provided.
        if "banks" in structure:
            reg_meta: Dict[str, Dict[str, Any]] = {}
            for bank in structure["banks"]:
                bank_name = bank.get("name", "")
                for reg in bank.get("registers", []):
                    nid = reg.get("node_id", "")
                    if nid:
                        reg_meta[nid] = {
                            "reg_name": reg.get("name", ""),
                            "bank_name": bank_name,
                            "device_name": self._device_name,
                            "project_id": self._project_id,
                        }
            self.upsert_register_pending(set(reg_meta.keys()), reg_meta)

        # Auto-register PORT/CONNECT nodes as pending — only when "interfaces" was provided.
        if "interfaces" in structure:
            iface_meta: Dict[str, Dict[str, Any]] = {}
            for node in structure["interfaces"]:
                nid = node.get("node_id", "")
                if nid:
                    iface_meta[nid] = {
                        "name": node.get("name", ""),
                        "kind": node.get("kind", ""),
                        "docstring": node.get("docstring", ""),
                        "file_path": node.get("file_path", ""),
                        "text": node.get("text", ""),
                        "device_name": self._device_name,
                        "project_id": self._project_id,
                    }
            if iface_meta:
                self.upsert_interface_pending(set(iface_meta.keys()), iface_meta)

        # Auto-register FSM BANK nodes as pending — only when "fsms" was provided.
        if "fsms" in structure:
            fsm_meta: Dict[str, Dict[str, Any]] = {}
            for fsm in structure["fsms"]:
                nid = fsm.get("node_id", "")
                if nid:
                    fsm_meta[nid] = {
                        "name": fsm.get("name", ""),
                        "docstring": fsm.get("docstring", ""),
                        "file_path": fsm.get("file_path", ""),
                        "text": fsm.get("text", ""),
                        "device_name": self._device_name,
                        "project_id": self._project_id,
                    }
            if fsm_meta:
                self.upsert_fsm_pending(set(fsm_meta.keys()), fsm_meta)

        # Auto-register EVENT nodes as pending — only when "events" was provided.
        if "events" in structure:
            event_meta: Dict[str, Dict[str, Any]] = {}
            for event in structure["events"]:
                nid = event.get("node_id", "")
                if nid:
                    event_meta[nid] = {
                        "name": event.get("name", ""),
                        "docstring": event.get("docstring", ""),
                        "file_path": event.get("file_path", ""),
                        "text": event.get("text", ""),
                        "device_name": self._device_name,
                        "project_id": self._project_id,
                    }
            if event_meta:
                self.upsert_event_pending(set(event_meta.keys()), event_meta)

        # Auto-register ATTRIBUTE nodes as pending — only when "attributes" was provided.
        if "attributes" in structure:
            attr_meta: Dict[str, Dict[str, Any]] = {}
            for attr in structure["attributes"]:
                nid = attr.get("node_id", "")
                if nid:
                    attr_meta[nid] = {
                        "name": attr.get("name", ""),
                        "docstring": attr.get("docstring", ""),
                        "file_path": attr.get("file_path", ""),
                        "text": attr.get("text", ""),
                        "device_name": self._device_name,
                        "project_id": self._project_id,
                    }
            if attr_meta:
                self.upsert_attribute_pending(set(attr_meta.keys()), attr_meta)

        # ── Persist the structural inventory ──
        with self._lock:
            self._structure.update(structure)
            self._dirty = True

        # Mark Step 1 (exploration) as ready only when ALL four sections are
        # populated.  upsert_structure may be called with a partial dict (one
        # section at a time by the _explore_xxx helpers), so we must check the
        # full inventory rather than assuming a single call covers everything.
        if self.structure_is_populated()[0]:
            self.set_step_status(PipelineStep.EXPLORATION, StepStatus.READY)

    def get_structure(self) -> dict:
        """Return the stored structural inventory dict.

        Returns a dict with keys ``banks`` and ``interfaces``::

            {
              "banks": [...],
              "interfaces": {"input": [...], "output": [...]}
            }

        Returns an empty dict when no structure has been stored yet.
        """
        with self._lock:
            return dict(self._structure)

    def structure_is_populated(self) -> tuple:
        """Return ``(is_ready, missing)`` for the structural inventory.

        ``is_ready`` is ``True`` when all five sections (registers, interfaces,
        fsms, events, attributes) are either populated or confirmed-empty via the
        corresponding ``no_*`` flag.

        ``missing`` is a list of section names that are not yet populated,
        e.g. ``["registers", "fsms"]``.  The list is empty when ``is_ready``
        is ``True``.

        Section names in ``missing`` correspond directly to the
        ``refresh_*`` axes of :class:`ExploreSimicsDeviceTool`:
        ``"registers"``, ``"interfaces"``, ``"fsms"``, ``"events"``,
        ``"attributes"``.

        Caches stored before the ``fsms``/``events``/``attributes`` feature
        was added will include those sections in ``missing``, triggering a
        fresh query.
        """
        with self._lock:
            s = self._structure
            missing: List[str] = []
            # banks: has data OR confirmed-empty flag set
            if not (bool(s.get("banks")) or bool(s.get("no_registers"))):
                missing.append("registers")
            # interfaces: key present with data, OR confirmed-empty flag set
            if not (bool(s.get("interfaces")) or bool(s.get("no_interfaces"))):
                missing.append("interfaces")
            # fsms/events/attributes: key must be present; empty list OK only with no_* flag
            if not ("fsms" in s and (bool(s.get("fsms")) or bool(s.get("no_fsms")))):
                missing.append("fsms")
            if not (
                "events" in s and (bool(s.get("events")) or bool(s.get("no_events")))
            ):
                missing.append("events")
            if not (
                "attributes" in s
                and (bool(s.get("attributes")) or bool(s.get("no_attributes")))
            ):
                missing.append("attributes")
            return (len(missing) == 0, missing)

    # =========================================================================
    # Register-analysis pipeline  (mirrors JsonRegDocStorage interface)
    # =========================================================================

    # ------------------------------------------------------------------
    # Read helpers
    # ------------------------------------------------------------------

    def get_register(self, node_id: str) -> Optional[Dict[str, Any]]:
        """Return a copy of the register record for *node_id*, or ``None``."""
        with self._lock:
            rec = self._registers.get(node_id)
            return rec.copy() if rec is not None else None

    def get_registers_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return ``{node_id: record}`` for all register records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._registers.items()
                if rec.get("status") == status
            }

    def get_register_status_counts(self) -> Dict[str, int]:
        """Return ``{status: count, "all": total}`` for all register records."""
        counts: Dict[str, int] = {s: 0 for s in ALL_STATUSES}
        with self._lock:
            for rec in self._registers.values():
                s = rec.get("status", "")
                if s in counts:
                    counts[s] += 1
        counts["all"] = sum(v for k, v in counts.items() if k != "all")
        return counts

    def all_registers(self) -> Dict[str, Dict[str, Any]]:
        """Return a shallow copy of the full registers dict."""
        with self._lock:
            return {nid: rec.copy() for nid, rec in self._registers.items()}

    # ------------------------------------------------------------------
    # Device-level capability keywords
    # ------------------------------------------------------------------

    def upsert_capability_keywords(
        self, keyword_map: Dict[str, List[Dict[str, str]]]
    ) -> None:
        """Merge *keyword_map* into the existing capability keyword map.

        For each keyword in *keyword_map*:
        - If the keyword already exists, extend its node list with any new
          nodes (deduplicated by ``node_id``).
        - If the keyword is new, add it with the provided node list.

        Unlike a direct replacement, this does **not** replace
        the existing map — it accumulates entries from multiple analysers
        (registers, interfaces, FSMs, events).  Call :meth:`save` to persist.
        """
        with self._lock:
            for kw, nodes in keyword_map.items():
                if kw in self._capability_keywords:
                    existing_ids = {
                        n.get("node_id") for n in self._capability_keywords[kw]
                    }
                    for node in nodes:
                        if node.get("node_id") not in existing_ids:
                            self._capability_keywords[kw].append(node)
                            existing_ids.add(node.get("node_id"))
                else:
                    self._capability_keywords[kw] = list(nodes)
            self._dirty = True

    def get_capability_keywords(self) -> Dict[str, List[Dict[str, str]]]:
        """Return the stored capability keyword map (empty dict if not yet set)."""
        with self._lock:
            return dict(self._capability_keywords)

    def set_capabilities(self, capabilities: List[Dict[str, Any]]) -> None:
        """Store the final capability descriptions generated by AnalyzeCapabilityTool.

        Accepts either a list of single-key dicts (legacy format)::

            [{"watchdog-reset": {"spec": "...", "keywords": [...]}}, ...]

        or a merged dict (new format)::

            {"watchdog-reset": {"spec": "...", "keywords": [...]}, ...}

        Replaces any previously stored capabilities. Call :meth:`save` to persist.
        """
        with self._lock:
            if isinstance(capabilities, list):
                cap_dict: Dict[str, Any] = {}
                for item in capabilities:
                    if isinstance(item, dict):
                        for cap_name, cap_data in item.items():
                            cap_dict[cap_name] = cap_data
                self._capabilities = cap_dict
            else:
                self._capabilities = dict(capabilities)  # type: ignore[arg-type]
            self._dirty = True

    def get_capabilities(self) -> List[Dict[str, Any]]:
        """Return stored capabilities as a list of single-key dicts (backward compat)."""
        with self._lock:
            return [{name: data} for name, data in self._capabilities.items()]

    # ------------------------------------------------------------------
    # FSM analysis results (read-only helpers)
    # ------------------------------------------------------------------

    def get_fsm_analyses(self) -> List[Dict[str, Any]]:
        """Return stored FSM analysis results (empty list if not yet generated)."""
        with self._lock:
            return list(self._fsms.values())

    # ------------------------------------------------------------------
    # Pipeline readiness flags  (Step 1 / Step 2 sub-steps / Step 3)
    # ------------------------------------------------------------------

    def get_pipeline_flags(self) -> Dict[str, str]:
        """Return a copy of all pipeline readiness flags.

        Keys are :class:`PipelineStep` constants; values are
        :class:`StepStatus` strings (``"not_ready"``, ``"processing"``,
        ``"ready"``, ``"failed"``).

        Example::

            {
              "exploration":         "ready",
              "register_analysis":   "ready",
              "interface_analysis":  "not_ready",
              "fsm_analysis":        "not_ready",
              "capability_analysis": "not_ready",
            }
        """
        with self._lock:
            return dict(self._pipeline_flags)

    def get_step_status(self, step: str) -> str:
        """Return the readiness status for a single pipeline step.

        :param step: One of the :class:`PipelineStep` string constants.
        :returns: A :class:`StepStatus` string, defaulting to
                  ``StepStatus.NOT_READY`` for unknown step names.
        """
        with self._lock:
            return self._pipeline_flags.get(step, StepStatus.NOT_READY)

    def set_step_status(self, step: str, status: str) -> None:
        """Update the readiness flag for a pipeline step.

        :param step:   One of the :class:`PipelineStep` string constants.
                       Unknown step names are accepted to support future
                       component analysers without requiring a storage upgrade.
        :param status: A :class:`StepStatus` string constant.

        Raises :class:`ValueError` if *status* is not a recognised
        :class:`StepStatus` value.

        Call :meth:`save` afterwards to persist.
        """
        if status not in STEP_STATUSES:
            raise ValueError(
                f"Invalid step status '{status}'. Valid values: {STEP_STATUSES}"
            )
        with self._lock:
            self._pipeline_flags[step] = status
            self._dirty = True

    def is_capability_keywords_ready(self) -> bool:
        """Return ``True`` when capability analysis prerequisites are met.

        Conditions that must ALL hold:

        - At least one register exists in the register store.
        - No register is still in ``pending`` or ``processing`` state
          (every register analysis must have completed — either ``done`` or
          ``failed``).
        - The ``capability_keywords`` map is non-empty.

        The check is intentionally strict: even a single unfinished register
        means the keyword extraction is incomplete, so capability analysis
        should wait.
        """
        with self._lock:
            if not self.structure_is_populated()[0]:
                return False
            if not self._registers and not self._structure.get("no_registers", False):
                return False
            for rec in self._registers.values():
                if rec.get("status") in (RegStatus.PENDING, RegStatus.PROCESSING):
                    return False
            if not self._interfaces and not self._structure.get("no_interfaces", False):
                return False
            for rec in self._interfaces.values():
                if rec.get("status") in (RegStatus.PENDING, StepStatus.PROCESSING):
                    return False
            if not self._fsms and not self._structure.get("no_fsms", False):
                return False
            for rec in self._fsms.values():
                if rec.get("status") in (RegStatus.PENDING, StepStatus.PROCESSING):
                    return False
            if not self._events and not self._structure.get("no_events", False):
                return False
            for rec in self._events.values():
                if rec.get("status") in (RegStatus.PENDING, StepStatus.PROCESSING):
                    return False
            if not self._attributes and not self._structure.get("no_attributes", False):
                return False
            for rec in self._attributes.values():
                if rec.get("status") in (RegStatus.PENDING, StepStatus.PROCESSING):
                    return False

            return bool(self._capability_keywords)

    # ------------------------------------------------------------------
    # Write helpers
    # ------------------------------------------------------------------

    def upsert_registers(self, data: Dict[str, Dict[str, Any]]) -> None:
        """Low-level bulk upsert for register records.

        Each value dict is merged into the existing record (if any).
        ``created_at`` is set on first insert; ``updated_at`` is always
        refreshed.  Call :meth:`save` afterwards to persist.
        """
        now = _now_iso()
        with self._lock:
            for node_id, fields in data.items():
                existing = self._registers.get(node_id, {})
                record = {**existing, **fields}
                record.setdefault("node_id", node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._registers[node_id] = record
            self._dirty = True

    def upsert_register_pending(
        self,
        node_ids: Set[str],
        meta: Dict[str, Dict[str, Any]],
    ) -> None:
        """Insert *new* register records with ``status=pending``.

        Only node_ids absent from the store are inserted (idempotent across
        re-runs).

        Parameters
        ----------
        node_ids:
            Set of register node_ids to register.
        meta:
            ``{node_id: {reg_name, bank_name, device_name, project_id, ...}}``.
            Missing keys default to ``""``.
        """
        to_insert = set(node_ids) - set(self._registers.keys())
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id": nid,
                "reg_name": m.get("reg_name", ""),
                "bank_name": m.get("bank_name", ""),
                "device_name": m.get("device_name", self._device_name),
                "project_id": m.get("project_id", self._project_id),
                "status": RegStatus.PENDING,
                "write_effect": None,
                "read_effect": None,
                "keywords": [],
                "error_msg": None,
            }
        self.upsert_registers(payload)

    def mark_register_processing(self, node_id: str) -> None:
        """Transition a single register record to ``status=processing``."""
        self.upsert_registers({node_id: {"status": RegStatus.PROCESSING}})

    def upsert_register_result(
        self,
        node_id: str,
        write_effect: str,
        read_effect: str,
        keywords: List[str],
        code_map: str = "",
    ) -> None:
        """Save LLM analysis output and set ``status=done`` for *node_id*."""
        self.upsert_registers(
            {
                node_id: {
                    "status": RegStatus.DONE,
                    "write_effect": write_effect,
                    "read_effect": read_effect,
                    "keywords": keywords,
                    "code_map": code_map,
                    "error_msg": None,
                }
            }
        )

    def mark_register_failed(self, node_id: str, error_msg: str) -> None:
        """Set ``status=failed`` with an error message for *node_id*."""
        self.upsert_registers(
            {
                node_id: {
                    "status": RegStatus.FAILED,
                    "error_msg": error_msg,
                }
            }
        )

    def reset_register_processing(self, all: bool = False) -> int:
        """Move register records back to ``pending``.

        Safe to call after a crash to unblock stuck or errored analyses.

        Parameters
        ----------
        all:
            When ``True``, reset every register record to ``pending``
            regardless of its current status.  When ``False`` (default),
            only ``processing`` and ``failed`` records are reset.

        Returns
        -------
        int
            Number of records reset.
        """
        recs = (
            self.all_registers()
            if all
            else {
                **self.get_registers_by_status(RegStatus.PROCESSING),
                **self.get_registers_by_status(RegStatus.FAILED),
            }
        )
        if not recs:
            return 0
        with self._lock:
            for nid in recs:
                self._registers.pop(nid, None)
            self._dirty = True
        self.upsert_register_pending(set(recs.keys()), recs)
        return len(recs)

    # =========================================================================
    # Interface analysis pipeline  (PORT / CONNECT nodes)
    # =========================================================================

    def upsert_interfaces(self, data: Dict[str, Dict[str, Any]]) -> None:
        """Bulk upsert for interface records (PORT/CONNECT nodes)."""
        now = _now_iso()
        with self._lock:
            for node_id, fields in data.items():
                existing = self._interfaces.get(node_id, {})
                record = {**existing, **fields}
                record.setdefault("node_id", node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._interfaces[node_id] = record
            self._dirty = True

    def upsert_interface_pending(
        self,
        node_ids: Set[str],
        meta: Dict[str, Dict[str, Any]],
    ) -> None:
        """Insert new interface records with status=pending (idempotent)."""
        to_insert = set(node_ids) - set(self._interfaces.keys())
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id": nid,
                "name": m.get("name", ""),
                "kind": m.get("kind", ""),
                "docstring": m.get("docstring", ""),
                "file_path": m.get("file_path", ""),
                "text": m.get("text", ""),
                "device_name": m.get("device_name", self._device_name),
                "project_id": m.get("project_id", self._project_id),
                "status": RegStatus.PENDING,
                "feature": None,
                "keywords": [],
                "error_msg": None,
            }
        self.upsert_interfaces(payload)

    def mark_interface_processing(self, node_id: str) -> None:
        """Transition a single interface record to status=processing."""
        self.upsert_interfaces({node_id: {"status": RegStatus.PROCESSING}})

    def upsert_interface_result(
        self,
        node_id: str,
        feature: str,
        keywords: List[str],
        code_map: str = "",
    ) -> None:
        """Save LLM analysis output and set status=done for *node_id*."""
        self.upsert_interfaces(
            {
                node_id: {
                    "status": RegStatus.DONE,
                    "feature": feature,
                    "keywords": keywords,
                    "code_map": code_map,
                    "error_msg": None,
                }
            }
        )

    def mark_interface_failed(self, node_id: str, error_msg: str) -> None:
        """Set status=failed with an error message for *node_id*."""
        self.upsert_interfaces(
            {
                node_id: {
                    "status": RegStatus.FAILED,
                    "error_msg": error_msg,
                }
            }
        )

    def get_interfaces_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return {node_id: record} for all interface records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._interfaces.items()
                if rec.get("status") == status
            }

    def all_interfaces(self) -> Dict[str, Dict[str, Any]]:
        """Return a shallow copy of the full interfaces dict."""
        with self._lock:
            return {nid: rec.copy() for nid, rec in self._interfaces.items()}

    def get_interface_status_counts(self) -> Dict[str, int]:
        """Return {status: count, 'all': total} for all interface records."""
        counts: Dict[str, int] = {s: 0 for s in ALL_STATUSES}
        with self._lock:
            for rec in self._interfaces.values():
                s = rec.get("status", "")
                if s in counts:
                    counts[s] += 1
        counts["all"] = sum(v for k, v in counts.items() if k != "all")
        return counts

    def reset_interface_processing(self, all: bool = False) -> int:
        """Move interface records back to 'pending'.

        Safe to call after a crash to unblock stuck or errored analyses.

        Parameters
        ----------
        all:
            When ``True``, reset every interface record to ``pending``
            regardless of its current status.  When ``False`` (default),
            only ``processing`` and ``failed`` records are reset.
        """
        recs = (
            self.all_interfaces()
            if all
            else {
                **self.get_interfaces_by_status(RegStatus.PROCESSING),
                **self.get_interfaces_by_status(RegStatus.FAILED),
            }
        )
        if not recs:
            return 0
        with self._lock:
            for nid in recs:
                self._interfaces.pop(nid, None)
            self._dirty = True
        self.upsert_interface_pending(set(recs.keys()), recs)
        return len(recs)

    # =========================================================================
    # FSM item pipeline  (lifecycle tracking via self._fsms)
    # =========================================================================

    def upsert_fsms(self, data: Dict[str, Dict[str, Any]]) -> None:
        """Low-level bulk upsert for FSM records into ``self._fsms``.

        Each value dict is merged into the existing record (if any).
        ``created_at`` is set on first insert; ``updated_at`` is always
        refreshed.  Call :meth:`save` afterwards to persist.
        """
        now = _now_iso()
        with self._lock:
            for node_id, fields in data.items():
                existing = self._fsms.get(node_id, {})
                record = {**existing, **fields}
                record.setdefault("node_id", node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._fsms[node_id] = record
            self._dirty = True

    def upsert_fsm_pending(
        self,
        node_ids: Set[str],
        meta: Dict[str, Dict[str, Any]],
    ) -> None:
        """Insert new FSM records into ``self._fsms`` with status=pending (idempotent).

        Only node_ids not already present in ``self._fsms`` are inserted.
        Existing entries are left untouched so that in-progress or completed
        analyses are not reset.

        Parameters
        ----------
        node_ids:
            Set of FSM node_ids to register.
        meta:
            ``{node_id: {name, docstring, device_name, project_id, ...}}``.
            Missing keys default to ``""``.
        """
        to_insert = set(node_ids) - set(self._fsms.keys())
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id": nid,
                "name": m.get("name", ""),
                "docstring": m.get("docstring", ""),
                "file_path": m.get("file_path", ""),
                "text": m.get("text", ""),
                "device_name": m.get("device_name", self._device_name),
                "project_id": m.get("project_id", self._project_id),
                "status": FsmStatus.PENDING,
                "event_names": [],
                "init_states": [],
                "states": [],
                "unconditional_handlers": [],
                "event_triggering_points": [],
                "flowchart": None,
                "feature": None,
                "keywords": [],
                "code_map": None,
                "error_msg": None,
            }
        self.upsert_fsms(payload)

    def mark_fsm_processing(self, node_id: str) -> None:
        """Transition a single FSM record to status=processing."""
        self.upsert_fsms({node_id: {"status": FsmStatus.PROCESSING}})

    def upsert_fsm_result(
        self,
        node_id: str,
        name: str,
        docstring: str,
        event_names,
        init_states,
        states,
        unconditional_handlers,
        event_triggering_points,
        flowchart: str,
        feature: str,
        keywords: List[str],
        code_map: str = "",
    ) -> None:
        """Save LLM analysis output and set status=done for *node_id*."""
        self.upsert_fsms(
            {
                node_id: {
                    "name": name,
                    "status": FsmStatus.DONE,
                    "docstring": docstring,
                    "event_names": event_names,
                    "init_states": init_states,
                    "states": states,
                    "unconditional_handlers": unconditional_handlers,
                    "event_triggering_points": event_triggering_points,
                    "flowchart": flowchart,
                    "feature": feature,
                    "keywords": keywords,
                    "code_map": code_map,
                    "error_msg": None,
                }
            }
        )

    def mark_fsm_failed(self, node_id: str, error_msg: str) -> None:
        """Set status=failed with an error message for *node_id*."""
        self.upsert_fsms(
            {
                node_id: {
                    "status": FsmStatus.FAILED,
                    "error_msg": error_msg,
                }
            }
        )

    def get_fsms_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return {node_id: record} for all FSM records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._fsms.items()
                if rec.get("status") == status
            }

    def all_fsms(self) -> Dict[str, Dict[str, Any]]:
        """Return a shallow copy of the full FSMs dict."""
        with self._lock:
            return {nid: rec.copy() for nid, rec in self._fsms.items()}

    def reset_fsm_processing(self, all: bool = False) -> int:
        """Move FSM records back to 'pending'.

        Safe to call after a crash to unblock stuck or errored analyses.

        Parameters
        ----------
        all:
            When ``True``, reset every FSM record to ``pending`` regardless
            of its current status.  When ``False`` (default), only
            ``processing`` and ``failed`` records are reset.

        Returns
        -------
        int
            Number of records reset.
        """
        recs = (
            self.all_fsms()
            if all
            else {
                **self.get_fsms_by_status(FsmStatus.PROCESSING),
                **self.get_fsms_by_status(FsmStatus.FAILED),
            }
        )
        if not recs:
            return 0
        with self._lock:
            for nid in recs:
                self._fsms.pop(nid, None)
            self._dirty = True
        self.upsert_fsm_pending(set(recs.keys()), recs)
        return len(recs)

    # =========================================================================
    # Event item pipeline  (per-event lifecycle tracking)
    # =========================================================================

    def upsert_events(self, data: Dict[str, Dict[str, Any]]) -> None:
        """Bulk upsert for event records."""
        now = _now_iso()
        with self._lock:
            for node_id, fields in data.items():
                existing = self._events.get(node_id, {})
                record = {**existing, **fields}
                record.setdefault("node_id", node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._events[node_id] = record
            self._dirty = True

    def upsert_event_pending(
        self,
        node_ids: Set[str],
        meta: Dict[str, Dict[str, Any]],
    ) -> None:
        """Insert new event records with status=pending (idempotent)."""
        to_insert = set(node_ids) - set(self._events.keys())
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id": nid,
                "name": m.get("name", ""),
                "docstring": m.get("docstring", ""),
                "file_path": m.get("file_path", ""),
                "text": m.get("text", ""),
                "device_name": m.get("device_name", self._device_name),
                "project_id": m.get("project_id", self._project_id),
                "status": FsmStatus.PENDING,
                "error_msg": None,
            }
        self.upsert_events(payload)

    def mark_event_processing(self, node_id: str) -> None:
        """Transition a single event record to status=processing."""
        self.upsert_events({node_id: {"status": FsmStatus.PROCESSING}})

    def upsert_event_result(
        self,
        node_id: str,
        feature: str,
        keywords: List[str],
        code_map: str = "",
    ) -> None:
        """Save LLM analysis output and set status=done for *node_id*."""
        self.upsert_events(
            {
                node_id: {
                    "status": FsmStatus.DONE,
                    "feature": feature,
                    "keywords": keywords,
                    "code_map": code_map,
                    "error_msg": None,
                }
            }
        )

    def mark_event_failed(self, node_id: str, error_msg: str) -> None:
        """Set status=failed with an error message for *node_id*."""
        self.upsert_events(
            {node_id: {"status": FsmStatus.FAILED, "error_msg": error_msg}}
        )

    def get_events_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return {node_id: record} for all event records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._events.items()
                if rec.get("status") == status
            }

    def all_events(self) -> Dict[str, Dict[str, Any]]:
        """Return a shallow copy of the full events dict."""
        with self._lock:
            return {nid: rec.copy() for nid, rec in self._events.items()}

    def reset_event_processing(self, all: bool = False) -> int:
        """Move event records back to pending.

        Safe to call after a crash to unblock stuck or errored analyses.

        Parameters
        ----------
        all:
            When ``True``, reset every event record to ``pending`` regardless
            of its current status.  When ``False`` (default), only
            ``processing`` and ``failed`` records are reset.
        """
        recs = (
            self.all_events()
            if all
            else {
                **self.get_events_by_status(FsmStatus.PROCESSING),
                **self.get_events_by_status(FsmStatus.FAILED),
            }
        )
        if not recs:
            return 0
        with self._lock:
            for nid in recs:
                self._events.pop(nid, None)
            self._dirty = True
        self.upsert_event_pending(set(recs.keys()), recs)
        return len(recs)

    # =========================================================================
    # Attribute item pipeline  (per-attribute lifecycle tracking)
    # =========================================================================

    def upsert_attributes(self, data: Dict[str, Dict[str, Any]]) -> None:
        """Bulk upsert for attribute records."""
        now = _now_iso()
        with self._lock:
            for node_id, fields in data.items():
                existing = self._attributes.get(node_id, {})
                record = {**existing, **fields}
                record.setdefault("node_id", node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._attributes[node_id] = record
            self._dirty = True

    def upsert_attribute_pending(
        self,
        node_ids: Set[str],
        meta: Dict[str, Dict[str, Any]],
    ) -> None:
        """Insert new attribute records with status=pending (idempotent)."""
        to_insert = set(node_ids) - set(self._attributes.keys())
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id": nid,
                "name": m.get("name", ""),
                "docstring": m.get("docstring", ""),
                "file_path": m.get("file_path", ""),
                "text": m.get("text", ""),
                "device_name": m.get("device_name", self._device_name),
                "project_id": m.get("project_id", self._project_id),
                "status": RegStatus.PENDING,
                "feature": None,
                "keywords": [],
                "error_msg": None,
            }
        self.upsert_attributes(payload)

    def mark_attribute_processing(self, node_id: str) -> None:
        """Transition a single attribute record to status=processing."""
        self.upsert_attributes({node_id: {"status": RegStatus.PROCESSING}})

    def upsert_attribute_result(
        self,
        node_id: str,
        feature: str,
        keywords: List[str],
        code_map: str = "",
    ) -> None:
        """Save LLM analysis output and set status=done for *node_id*."""
        self.upsert_attributes(
            {
                node_id: {
                    "status": RegStatus.DONE,
                    "feature": feature,
                    "keywords": keywords,
                    "code_map": code_map,
                    "error_msg": None,
                }
            }
        )

    def mark_attribute_failed(self, node_id: str, error_msg: str) -> None:
        """Set status=failed with an error message for *node_id*."""
        self.upsert_attributes(
            {node_id: {"status": RegStatus.FAILED, "error_msg": error_msg}}
        )

    def get_attributes_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return {node_id: record} for all attribute records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._attributes.items()
                if rec.get("status") == status
            }

    def all_attributes(self) -> Dict[str, Dict[str, Any]]:
        """Return a shallow copy of the full attributes dict."""
        with self._lock:
            return {nid: rec.copy() for nid, rec in self._attributes.items()}

    def get_attribute_status_counts(self) -> Dict[str, int]:
        """Return {status: count, 'all': total} for all attribute records."""
        counts: Dict[str, int] = {s: 0 for s in ALL_STATUSES}
        with self._lock:
            for rec in self._attributes.values():
                s = rec.get("status", "")
                if s in counts:
                    counts[s] += 1
        counts["all"] = sum(v for k, v in counts.items() if k != "all")
        return counts

    def reset_attribute_processing(self, all: bool = False) -> int:
        """Move attribute records back to pending.

        Safe to call after a crash to unblock stuck or errored analyses.

        Parameters
        ----------
        all:
            When ``True``, reset every attribute record to ``pending``
            regardless of its current status.  When ``False`` (default),
            only ``processing`` and ``failed`` records are reset.

        Returns
        -------
        int
            Number of records reset.
        """
        recs = (
            self.all_attributes()
            if all
            else {
                **self.get_attributes_by_status(RegStatus.PROCESSING),
                **self.get_attributes_by_status(RegStatus.FAILED),
            }
        )
        if not recs:
            return 0
        with self._lock:
            for nid in recs:
                self._attributes.pop(nid, None)
            self._dirty = True
        self.upsert_attribute_pending(set(recs.keys()), recs)
        return len(recs)

    # =========================================================================
    # Persistence
    # =========================================================================

    def save(self) -> None:
        """Persist in-memory data to the backing JSON file (atomic rename).

        Mirrors LightRAG's ``index_done_callback``: no-op when nothing has
        changed since the last save.
        """
        with self._lock:
            if not self._dirty:
                return
            doc: Dict[str, Any] = {
                "device_name": self._device_name,
                "project_id": self._project_id,
                "created_at": self._created_at or _now_iso(),
                "updated_at": _now_iso(),
                "pipeline_flags": self._pipeline_flags,
                "structure": self._structure,
                "registers": self._registers,
                "capability_keywords": self._capability_keywords,
                "capabilities": self._capabilities,
                "interfaces": self._interfaces,
                "events": self._events,
                "fsms": self._fsms,
                "attributes": self._attributes,
            }
            _write_json_file(doc, self._path)
            self._dirty = False

    def reload(self) -> None:
        """Re-read the backing file into memory, discarding unsaved changes."""
        with self._lock:
            raw = _load_json_file(self._path)
            self._device_name = raw.get("device_name", self._device_name)
            self._project_id = raw.get("project_id", self._project_id)
            self._created_at = raw.get("created_at", "")
            raw_flags: Dict[str, str] = raw.get("pipeline_flags", {})
            self._pipeline_flags = {
                step: raw_flags.get(step, StepStatus.NOT_READY)
                for step in ALL_PIPELINE_STEPS
            }
            raw_structure = raw.get("structure", {})
            self._structure = raw_structure
            self._registers = raw.get("registers", {})
            self._capability_keywords = raw.get("capability_keywords", {})
            self._capabilities = raw.get("capabilities", {})
            self._interfaces = raw.get("interfaces", {})
            self._events = raw.get("events", {})
            self._fsms = raw.get("fsms", {})
            self._attributes = raw.get("attributes", {})
            self._dirty = False

    def clear_registers(self) -> None:
        """Clear all register-analysis pipeline records and the structural banks section.

        Removes every entry from the ``registers`` dict — statuses, side-effect
        text, keywords, and error messages for all REGISTER nodes.  Also clears
        the ``banks`` and ``no_registers`` keys from the structural inventory so
        that :meth:`structure_is_populated` returns ``False`` for this section,
        forcing a fresh graph traversal on the next explore call.

        Also clears ``capabilities`` (final LLM conclusions derived from this data).

        Resets :attr:`PipelineStep.REGISTER_ANALYSIS` and
        :attr:`PipelineStep.CAPABILITY_ANALYSIS` flags to
        ``StepStatus.NOT_READY``.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._registers = {}
            self._structure.pop("banks", None)
            self._structure.pop("no_registers", None)
            self.remove_capability_keyword_nodes("register")
            self._registers = {}
            self._pipeline_flags[PipelineStep.REGISTER_ANALYSIS] = StepStatus.NOT_READY
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def clear_interfaces(self) -> None:
        """Clear all interface-analysis pipeline records and the structural interfaces section.

        Removes every entry from the ``interfaces`` analysis dict — statuses,
        feature descriptions, keywords, and error messages for all PORT/CONNECT
        nodes.  Also clears the ``interfaces`` and ``no_interfaces`` keys from
        the structural inventory so that :meth:`structure_is_populated` returns
        ``False`` for this section, forcing a fresh graph traversal on the next
        explore call.

        Also clears ``capabilities`` (final LLM conclusions derived from this data).

        Resets :attr:`PipelineStep.INTERFACE_ANALYSIS` and
        :attr:`PipelineStep.CAPABILITY_ANALYSIS` flags to
        ``StepStatus.NOT_READY``.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._interfaces = {}
            self._structure.pop("interfaces", None)
            self._structure.pop("no_interfaces", None)
            self.remove_capability_keyword_nodes("port")
            self.remove_capability_keyword_nodes("connect")
            self._interfaces = {}
            self._pipeline_flags[PipelineStep.INTERFACE_ANALYSIS] = StepStatus.NOT_READY
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def clear_fsms(self) -> None:
        """Clear all FSM analysis pipeline records and the structural FSM section.

        Clears the ``fsms`` analysis dict (LLM results, flowcharts, features)
        and also removes the ``fsms`` and ``no_fsms`` keys from the structural
        inventory so that :meth:`structure_is_populated` returns ``False`` for
        this section, forcing a fresh graph traversal on the next explore call.

        Also clears ``capabilities`` (final LLM conclusions derived from this data).

        Resets :attr:`PipelineStep.FSM_ANALYSIS` and
        :attr:`PipelineStep.CAPABILITY_ANALYSIS` flags to
        ``StepStatus.NOT_READY``.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._fsms = {}
            self._structure.pop("fsms", None)
            self._structure.pop("no_fsms", None)
            self.remove_capability_keyword_nodes("fsm")
            self._fsms = {}
            self._pipeline_flags[PipelineStep.FSM_ANALYSIS] = StepStatus.NOT_READY
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def clear_events(self) -> None:
        """Clear all event analysis pipeline records and the structural events section.

        Removes every entry from the ``events`` analysis dict — statuses,
        feature descriptions, keywords, and error messages for all EVENT nodes.
        Also clears the ``events`` and ``no_events`` keys from the structural
        inventory so that :meth:`structure_is_populated` returns ``False`` for
        this section, forcing a fresh graph traversal on the next explore call.

        Also clears ``capabilities`` (final LLM conclusions derived from this data).

        Resets :attr:`PipelineStep.EVENT_ANALYSIS` and
        :attr:`PipelineStep.CAPABILITY_ANALYSIS` flags to
        ``StepStatus.NOT_READY``.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._events = {}
            self._structure.pop("events", None)
            self._structure.pop("no_events", None)
            self.remove_capability_keyword_nodes("event")
            self._events = {}
            self._pipeline_flags[PipelineStep.EVENT_ANALYSIS] = StepStatus.NOT_READY
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def clear_attributes(self) -> None:
        """Clear all attribute-analysis pipeline records and the structural attributes section.

        Removes every entry from the ``attributes`` analysis dict — statuses,
        feature descriptions, keywords, and error messages for all ATTRIBUTE
        nodes.  Also clears the ``attributes`` and ``no_attributes`` keys from
        the structural inventory so that :meth:`structure_is_populated` returns
        ``False`` for this section, forcing a fresh graph traversal on the next
        explore call.

        Also clears ``capabilities`` (final LLM conclusions derived from this data).

        Resets :attr:`PipelineStep.ATTRIBUTE_ANALYSIS` and
        :attr:`PipelineStep.CAPABILITY_ANALYSIS` flags to
        ``StepStatus.NOT_READY``.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._attributes = {}
            self._structure.pop("attributes", None)
            self._structure.pop("no_attributes", None)
            self.remove_capability_keyword_nodes("attribute")
            self._attributes = {}
            self._pipeline_flags[PipelineStep.ATTRIBUTE_ANALYSIS] = StepStatus.NOT_READY
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def clear_capabilities(self) -> None:
        """Clear capability keywords, capability descriptions, and capability status.

        Resets ``capability_keywords`` to ``{}``, ``capabilities`` to ``[]``,
        and the :attr:`PipelineStep.CAPABILITY_ANALYSIS` flag to
        ``StepStatus.NOT_READY``.  Does **not** affect the structural
        inventory, register-analysis pipeline, or interface-analysis pipeline.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            self._capabilities = {}
            self._pipeline_flags[PipelineStep.CAPABILITY_ANALYSIS] = (
                StepStatus.NOT_READY
            )
            self._dirty = True

    def remove_capability_keyword_nodes(self, node_type: str) -> None:
        """Remove all keyword entries of the given node type, dropping empty keywords.

        Scans ``capability_keywords`` and removes every node reference whose
        ``"type"`` field matches *node_type* (e.g. ``"register"``, ``"interface"``,
        ``"fsm"``, ``"event"``).  Any keyword whose node list becomes empty after
        filtering is removed from the map entirely.

        This is called by the ``_explore_xxx`` helpers so that stale keyword
        entries for a section that is about to be re-queried are cleared before
        the fresh pending records are inserted.

        Call :meth:`save` afterwards to persist.
        """
        with self._lock:
            updated: Dict[str, List[Dict[str, str]]] = {}
            for kw, nodes in self._capability_keywords.items():
                filtered = [n for n in nodes if n.get("type") != node_type]
                if filtered:
                    updated[kw] = filtered
            if updated != self._capability_keywords:
                self._capability_keywords = updated
                self._dirty = True

    # =========================================================================
    # Output builder — SKILL.md output schema
    # =========================================================================

    def build_output(
        self,
        no_write: str = _NO_WRITE,
        no_read: str = _NO_READ,
    ) -> list:
        """Build the final register-side-effect output list (SKILL.md schema).

        Groups ``done`` register records by bank, skips registers with neither
        write nor read side-effect, and appends a ``_summary`` section with
        deduplicated keywords.

        Returns
        -------
        list
            JSON-serialisable list::

                [
                  {"<bank>": [{"<reg>": {"node_id": ..., "write_effect": ...,
                                          "read_effect": ..., "keywords": [...]}}, ...]},
                  ...
                  {"_summary": {"all_keywords": [...]}}
                ]
        """
        done_recs = self.get_registers_by_status(RegStatus.DONE)

        banks_map: Dict[str, list] = {}
        all_keywords: Set[str] = set()

        for _nid, r in sorted(
            done_recs.items(),
            key=lambda kv: (kv[1].get("bank_name", ""), kv[1].get("reg_name", "")),
        ):
            we = r.get("write_effect") or no_write
            re_ = r.get("read_effect") or no_read
            if we == no_write and re_ == no_read:
                continue  # pure storage register — omit
            kws: List[str] = r.get("keywords") or []
            all_keywords.update(kws)
            bank = r.get("bank_name", "_unknown")
            reg = r.get("reg_name", "_unknown")
            banks_map.setdefault(bank, []).append(
                {
                    reg: {
                        "node_id": r.get("node_id", _nid),
                        "write_effect": we,
                        "read_effect": re_,
                        "keywords": kws,
                    }
                }
            )

        output: list = [{bank: regs} for bank, regs in banks_map.items()]
        output.append({"_summary": {"all_keywords": sorted(all_keywords)}})
        return output

    # =========================================================================
    # Summary / repr
    # =========================================================================

    def summary(self) -> Dict[str, Any]:
        """Return a human-readable summary dict of the storage contents."""
        counts = self.get_register_status_counts()
        structure = self.get_structure()
        banks = structure.get("banks", [])
        total_banks = len(banks)
        total_regs = sum(len(b.get("registers", [])) for b in banks)
        total_fields = sum(
            len(r.get("fields", [])) for b in banks for r in b.get("registers", [])
        )
        ifaces = structure.get("interfaces", [])
        port_count = sum(1 for n in ifaces if n.get("kind") == "port")
        connect_count = sum(1 for n in ifaces if n.get("kind") == "connect")
        return {
            "device_name": self._device_name,
            "project_id": self._project_id,
            "storage_file": str(self._path),
            "pipeline_flags": self.get_pipeline_flags(),
            "structure": {
                "banks": total_banks,
                "registers": total_regs,
                "fields": total_fields,
                "fsms": len(structure.get("fsms", [])),
                "events": len(structure.get("events", [])),
                "interfaces": len(ifaces),
                "port_interfaces": port_count,
                "connect_interfaces": connect_count,
            },
            "analysis": counts,
            "capability_keywords": self.get_capability_keywords(),
            "fsm_analyses": len(self._fsms),
        }

    def __repr__(self) -> str:
        counts = self.get_register_status_counts()
        return (
            f"SimicsDeviceStorage("
            f"device={self._device_name!r}, "
            f"project_id={self._project_id!r}, "
            f"pending={counts[RegStatus.PENDING]}, "
            f"processing={counts[RegStatus.PROCESSING]}, "
            f"done={counts[RegStatus.DONE]}, "
            f"failed={counts[RegStatus.FAILED]})"
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_device_storage(
    project_id: str,
    device_name: str,
    storage_root: Optional[str | Path] = None,
) -> SimicsDeviceStorage:
    """Return a :class:`SimicsDeviceStorage` for the given device.

    Parameters
    ----------
    project_id:
        Potpie project UUID.
    device_name:
        DML device name as resolved from the Neo4j DEVICE node.
    storage_root:
        Override the storage root directory (default: ``$SIMICS_DEVICE_STORAGE_DIR``).
    """
    return SimicsDeviceStorage(
        project_id=project_id,
        device_name=device_name,
        storage_root=storage_root,
    )


# ---------------------------------------------------------------------------
# CLI — quick inspection / management of a storage file
# ---------------------------------------------------------------------------


def _cli() -> None:  # pragma: no cover
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Inspect or manage a SimicsDeviceStorage file.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m app.modules.intelligence.tools.simics_device_tools.device_storage summary  \\
      --project-id <uuid> --device-name watchdog

  python -m app.modules.intelligence.tools.simics_device_tools.device_storage counts   \\
      --project-id <uuid> --device-name watchdog

  python -m app.modules.intelligence.tools.simics_device_tools.device_storage list     \\
      --project-id <uuid> --device-name watchdog --status done

  python -m app.modules.intelligence.tools.simics_device_tools.device_storage build    \\
      --project-id <uuid> --device-name watchdog

  python -m app.modules.intelligence.tools.simics_device_tools.device_storage reset-processing \\
      --project-id <uuid> --device-name watchdog
""",
    )
    parser.add_argument("--project-id", required=True, help="Potpie project UUID")
    parser.add_argument("--device-name", required=True, help="DML device name")
    parser.add_argument(
        "--storage-root",
        default=None,
        help=f"Override storage root (default: $SIMICS_DEVICE_STORAGE_DIR or '{_DEFAULT_STORAGE_ROOT}')",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser(
        "summary", help="Print storage summary (structure + analysis counts)."
    )
    sub.add_parser("counts", help="Print register analysis status counts.")
    sub.add_parser(
        "structure", help="Print full structural inventory (banks/registers/fields)."
    )
    sub.add_parser("build", help="Print the final register-side-effect output JSON.")

    lp = sub.add_parser("list", help="List register records by status.")
    lp.add_argument("--status", choices=list(ALL_STATUSES), required=True)

    gp = sub.add_parser("get", help="Print a single register record by node_id.")
    gp.add_argument("node_id")

    sub.add_parser(
        "reset-processing",
        help="Reset all 'processing' register records back to 'pending' (use after crash).",
    )

    args = parser.parse_args()
    storage = SimicsDeviceStorage(
        project_id=args.project_id,
        device_name=args.device_name,
        storage_root=args.storage_root,
    )

    if args.cmd == "summary":
        print(json.dumps(storage.summary(), indent=2))

    elif args.cmd == "counts":
        print(json.dumps(storage.get_register_status_counts(), indent=2))

    elif args.cmd == "structure":
        print(json.dumps(storage.get_structure(), indent=2))

    elif args.cmd == "build":
        print(json.dumps(storage.build_output(), indent=2))

    elif args.cmd == "list":
        print(json.dumps(storage.get_registers_by_status(args.status), indent=2))

    elif args.cmd == "get":
        rec = storage.get_register(args.node_id)
        if rec:
            print(json.dumps(rec, indent=2))
        else:
            print(f"Not found: {args.node_id}", file=sys.stderr)
            sys.exit(1)

    elif args.cmd == "reset-processing":
        n = storage.reset_register_processing()
        storage.save()
        print(f"Reset {n} 'processing' record(s) to 'pending'.")


if __name__ == "__main__":
    _cli()
