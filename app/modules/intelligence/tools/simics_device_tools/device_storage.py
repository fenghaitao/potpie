"""device_storage.py — Persistent JSON storage for a Simics DML device.

Adapted from the register-side-effect skill's ``JsonRegDocStorage`` (which was
itself inspired by LightRAG's ``JsonDocStatusStorage``).  This version is a
proper app module that stores *all* information collected for a single Simics
DML device under one unified JSON file:

  Structural inventory (from SimicsDeviceListBanksTool)
  ├── banks[]
  │   ├── {node_id, name, docstring}
  │   └── registers[]
  │       ├── {node_id, name, docstring}
  │       └── fields[]
  │           └── {node_id, name, docstring}
  │
  Register analysis pipeline (from the register-side-effect skill)
  └── registers{}  (keyed by register node_id)
      ├── identity:  reg_name, bank_name, device_name, project_id
      ├── pipeline:  status, created_at, updated_at
      ├── output:    write_effect, read_effect, keywords
      └── error:     error_msg (on failure)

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

    # After SimicsDeviceListBanksTool returns:
    storage.upsert_structure(banks=banks_list)
    storage.save()

    # After extract_registers: register all active registers as "pending"
    new_ids = storage.filter_keys({r["node_id"] for r in register_rows})
    storage.upsert_pending(new_ids, meta_by_id)
    storage.save()

    # During analysis loop:
    storage.mark_processing(node_id)
    storage.save()
    storage.upsert_result(node_id, write_effect, read_effect, keywords)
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

    PENDING    = "pending"      # structural node registered; analysis not started
    PROCESSING = "processing"   # LLM analysis in flight
    DONE       = "done"         # analysis completed successfully
    FAILED     = "failed"       # analysis raised an exception


ALL_STATUSES: tuple = (
    RegStatus.PENDING,
    RegStatus.PROCESSING,
    RegStatus.DONE,
    RegStatus.FAILED,
)


class CapabilityStatus:
    """Lifecycle states for the device-level capability analysis pipeline."""

    PENDING    = "pending"     # capability analysis not yet started
    PROCESSING = "processing"  # capability analysis in flight
    DONE       = "done"        # capability descriptions have been generated


CAP_STATUSES: tuple = (
    CapabilityStatus.PENDING,
    CapabilityStatus.PROCESSING,
    CapabilityStatus.DONE,
)

# Sentinel values used in build_output() to detect "no side-effect" registers.
# These must stay aligned with the strings emitted by the register side-effect
# analyzer so exact-match checks in build_output() correctly identify
# pure-storage registers and skip them when appropriate.
_NO_WRITE = "No write side-effect simulated."
_NO_READ  = "No read side-effect simulated."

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
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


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

          "structure": [ ... ],       # list of bank dicts from SimicsDeviceListBanksTool
                                      # each bank: {node_id, name, docstring, registers[]}
                                      # each register: {node_id, name, docstring, fields[]}
                                      # each field:    {node_id, name, docstring}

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
          }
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
        self._path: Path = root / project_id / f"{device_name}-storage.json"
        self._lock = threading.Lock()
        self._dirty = False

        # In-memory document -------------------------------------------------
        raw = _load_json_file(self._path)
        self._device_name: str  = raw.get("device_name", device_name)
        self._project_id:  str  = raw.get("project_id",  project_id)
        self._created_at:  str  = raw.get("created_at",  "")
        self._structure:   list = raw.get("structure",   [])
        # registers dict: node_id → record
        self._registers: Dict[str, Dict[str, Any]] = raw.get("registers", {})
        # device-level capability keywords map (written by AnalyzeRegisterSideEffectTool)
        # Format: {keyword: [{"node_id": ..., "reg_name": ...}, ...]}
        self._capability_keywords: Dict[str, List[Dict[str, str]]] = raw.get("capability_keywords", {})
        # capabilities written by AnalyzeCapabilityTool
        # Format: [{capability_name: {spec: ..., nodes: [node_id, ...]}}]
        self._capabilities: List[Dict[str, Any]] = raw.get("capabilities", [])
        # lifecycle status for the capability analysis pipeline
        self._capability_status: str = raw.get("capability_status", CapabilityStatus.PENDING)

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

    def upsert_structure(self, banks: list) -> None:
        """Store the full bank/register/field hierarchy returned by SimicsDeviceListBanksTool.

        Replaces any previously stored structure for this device.  Also
        auto-populates the ``registers`` dict with ``status=pending`` for
        every REGISTER node found in *banks* that is not yet tracked —
        identical to calling :meth:`upsert_pending` for every register.

        Parameters
        ----------
        banks:
            The list of bank dicts returned by ``SimicsDeviceListBanksTool.run()``.
        """
        with self._lock:
            self._structure = banks

            now = _now_iso()
            if not self._created_at:
                self._created_at = now
            self._dirty = True

        # Auto-register every register node found in the structure as "pending".
        meta: Dict[str, Dict[str, Any]] = {}
        for bank in banks:
            bank_name = bank.get("name", "")
            for reg in bank.get("registers", []):
                nid = reg.get("node_id", "")
                if nid:
                    meta[nid] = {
                        "reg_name":    reg.get("name",    ""),
                        "bank_name":   bank_name,
                        "device_name": self._device_name,
                        "project_id":  self._project_id,
                    }

        # upsert_pending skips already-tracked node_ids
        self.upsert_pending(set(meta.keys()), meta)

    def get_structure(self) -> list:
        """Return a shallow copy of the stored bank/register/field structure."""
        with self._lock:
            return list(self._structure)

    def structure_is_populated(self) -> bool:
        """Return ``True`` if a structural inventory has been stored."""
        with self._lock:
            return bool(self._structure)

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

    def get_registers_by_ids(
        self, node_ids: List[str]
    ) -> List[Optional[Dict[str, Any]]]:
        """Return records for each id in *node_ids* (``None`` when absent)."""
        with self._lock:
            return [
                (self._registers[nid].copy() if nid in self._registers else None)
                for nid in node_ids
            ]

    def get_by_status(self, status: str) -> Dict[str, Dict[str, Any]]:
        """Return ``{node_id: record}`` for all register records with *status*."""
        with self._lock:
            return {
                nid: rec.copy()
                for nid, rec in self._registers.items()
                if rec.get("status") == status
            }

    def filter_keys(self, node_ids: Set[str]) -> Set[str]:
        """Return the subset of *node_ids* not yet tracked in the register store.

        Mirrors LightRAG's ``filter_keys``: use this to avoid re-registering
        nodes across re-runs.  To re-process a ``failed`` register, call
        :meth:`delete_registers` first.
        """
        with self._lock:
            return node_ids - set(self._registers.keys())

    def get_status_counts(self) -> Dict[str, int]:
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

    def set_capability_keywords(
        self, keyword_map: Dict[str, List[Dict[str, str]]]
    ) -> None:
        """Save the device-level capability keyword map.

        The map associates each keyword with the list of nodes whose
        side-effect analysis produced that keyword::

            {
              "watchdog-reset": [
                {"node_id": "abc", "name": "WDOGCONTROL", "type": "register"},
                ...
              ],
              ...
            }

        Replaces any previously stored capability keywords.  Call :meth:`save`
        afterwards to persist.
        """
        with self._lock:
            self._capability_keywords = {
                kw: list(regs)
                for kw, regs in sorted(keyword_map.items())
            }
            self._dirty = True

    def get_capability_keywords(self) -> Dict[str, List[Dict[str, str]]]:
        """Return the stored capability keyword map (empty dict if not yet set)."""
        with self._lock:
            return dict(self._capability_keywords)

    def set_capabilities(self, capabilities: List[Dict[str, Any]]) -> None:
        """Store the final capability descriptions generated by AnalyzeCapabilityTool.

        Format::

            [
              {"watchdog-reset": {"spec": "...", "nodes": ["node_id_0", ...]}},
              ...
            ]

        Replaces any previously stored capabilities. Call :meth:`save` to persist.
        """
        with self._lock:
            self._capabilities = list(capabilities)
            self._dirty = True

    def get_capabilities(self) -> List[Dict[str, Any]]:
        """Return stored capabilities list (empty list if not yet generated)."""
        with self._lock:
            return list(self._capabilities)

    # ------------------------------------------------------------------
    # Capability analysis lifecycle status
    # ------------------------------------------------------------------

    def set_capability_status(self, status: str) -> None:
        """Set the capability analysis lifecycle status.

        Valid values are the ``CapabilityStatus`` string constants:
        ``"pending"``, ``"processing"``, ``"done"``.

        Call :meth:`save` afterwards to persist.
        """
        if status not in CAP_STATUSES:
            raise ValueError(
                f"Invalid capability status '{status}'. "
                f"Valid values: {CAP_STATUSES}"
            )
        with self._lock:
            self._capability_status = status
            self._dirty = True

    def get_capability_status(self) -> str:
        """Return the current capability analysis lifecycle status.

        Returns one of ``CapabilityStatus.PENDING``, ``PROCESSING``, or ``DONE``.
        """
        with self._lock:
            return self._capability_status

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
            if not self._registers:
                return False
            for rec in self._registers.values():
                if rec.get("status") in (RegStatus.PENDING, RegStatus.PROCESSING):
                    return False
            return bool(self._capability_keywords)

    def is_empty(self) -> bool:
        """``True`` when neither structure nor registers have been stored."""
        with self._lock:
            return not self._structure and not self._registers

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
                record.setdefault("node_id",    node_id)
                record.setdefault("created_at", now)
                record["updated_at"] = now
                self._registers[node_id] = record
            self._dirty = True

    def upsert_pending(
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
            Set of register node_ids to register — typically the output of
            :meth:`filter_keys`.
        meta:
            ``{node_id: {reg_name, bank_name, device_name, project_id, ...}}``.
            Missing keys default to ``""``.
        """
        to_insert = self.filter_keys(node_ids)
        if not to_insert:
            return
        payload: Dict[str, Dict[str, Any]] = {}
        for nid in to_insert:
            m = meta.get(nid, {})
            payload[nid] = {
                "node_id":       nid,
                "reg_name":      m.get("reg_name",    ""),
                "bank_name":     m.get("bank_name",   ""),
                "device_name":   m.get("device_name", self._device_name),
                "project_id":    m.get("project_id",  self._project_id),
                "status":        RegStatus.PENDING,
                "write_effect":  None,
                "read_effect":   None,
                "keywords":      [],
                "error_msg":     None,
            }
        self.upsert_registers(payload)

    def mark_processing(self, node_id: str) -> None:
        """Transition a single register record to ``status=processing``."""
        self.upsert_registers({node_id: {"status": RegStatus.PROCESSING}})

    def upsert_result(
        self,
        node_id: str,
        write_effect: str,
        read_effect:  str,
        keywords:     List[str],
    ) -> None:
        """Save LLM analysis output and set ``status=done`` for *node_id*."""
        self.upsert_registers({
            node_id: {
                "status":       RegStatus.DONE,
                "write_effect": write_effect,
                "read_effect":  read_effect,
                "keywords":     keywords,
                "error_msg":    None,
            }
        })

    def mark_failed(self, node_id: str, error_msg: str) -> None:
        """Set ``status=failed`` with an error message for *node_id*."""
        self.upsert_registers({
            node_id: {
                "status":    RegStatus.FAILED,
                "error_msg": error_msg,
            }
        })

    def delete_registers(self, node_ids: List[str]) -> None:
        """Remove register records for *node_ids* (in-memory only; call :meth:`save`)."""
        with self._lock:
            any_deleted = any(
                self._registers.pop(nid, None) is not None for nid in node_ids
            )
            if any_deleted:
                self._dirty = True

    def reset_processing(self) -> int:
        """Move all ``processing`` records back to ``pending``.

        Safe to call after a crash to unblock stuck analyses.

        Returns
        -------
        int
            Number of records reset.
        """
        recs = self.get_by_status(RegStatus.PROCESSING)
        for nid in recs:
            self.upsert_registers({nid: {"status": RegStatus.PENDING}})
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
                "device_name":        self._device_name,
                "project_id":         self._project_id,
                "created_at":         self._created_at or _now_iso(),
                "updated_at":         _now_iso(),
                "structure":          self._structure,
                "registers":          self._registers,
                "capability_keywords": self._capability_keywords,
                "capabilities":        self._capabilities,
                "capability_status":   self._capability_status,
            }
            _write_json_file(doc, self._path)
            self._dirty = False

    def reload(self) -> None:
        """Re-read the backing file into memory, discarding unsaved changes."""
        with self._lock:
            raw = _load_json_file(self._path)
            self._device_name = raw.get("device_name", self._device_name)
            self._project_id  = raw.get("project_id",  self._project_id)
            self._created_at         = raw.get("created_at",  "")
            self._structure          = raw.get("structure",   [])
            self._registers          = raw.get("registers",   {})
            self._capability_keywords = raw.get("capability_keywords", {})
            self._capabilities        = raw.get("capabilities", [])
            self._capability_status   = raw.get("capability_status", CapabilityStatus.PENDING)
            self._dirty               = False

    def drop(self) -> None:
        """Clear ALL stored data (in-memory only; call :meth:`save`)."""
        with self._lock:
            self._structure           = []
            self._registers           = {}
            self._created_at          = ""
            self._capability_keywords = {}
            self._capabilities        = []
            self._capability_status   = CapabilityStatus.PENDING
            self._dirty               = True

    # =========================================================================
    # Output builder — SKILL.md output schema
    # =========================================================================

    def build_output(
        self,
        no_write: str = _NO_WRITE,
        no_read:  str = _NO_READ,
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
        done_recs = self.get_by_status(RegStatus.DONE)

        banks_map: Dict[str, list] = {}
        all_keywords: Set[str] = set()

        for _nid, r in sorted(
            done_recs.items(),
            key=lambda kv: (kv[1].get("bank_name", ""), kv[1].get("reg_name", "")),
        ):
            we  = r.get("write_effect") or no_write
            re_ = r.get("read_effect")  or no_read
            if we == no_write and re_ == no_read:
                continue  # pure storage register — omit
            kws: List[str] = r.get("keywords") or []
            all_keywords.update(kws)
            bank = r.get("bank_name", "_unknown")
            reg  = r.get("reg_name",  "_unknown")
            banks_map.setdefault(bank, []).append({
                reg: {
                    "node_id":      r.get("node_id", _nid),
                    "write_effect": we,
                    "read_effect":  re_,
                    "keywords":     kws,
                }
            })

        output: list = [{bank: regs} for bank, regs in banks_map.items()]
        output.append({"_summary": {"all_keywords": sorted(all_keywords)}})
        return output

    # =========================================================================
    # Summary / repr
    # =========================================================================

    def summary(self) -> Dict[str, Any]:
        """Return a human-readable summary dict of the storage contents."""
        counts = self.get_status_counts()
        structure = self.get_structure()
        total_banks = len(structure)
        total_regs  = sum(len(b.get("registers", [])) for b in structure)
        total_fields = sum(
            len(r.get("fields", []))
            for b in structure
            for r in b.get("registers", [])
        )
        return {
            "device_name":         self._device_name,
            "project_id":          self._project_id,
            "storage_file":        str(self._path),
            "structure": {
                "banks":     total_banks,
                "registers": total_regs,
                "fields":    total_fields,
            },
            "analysis":            counts,
            "capability_keywords": self.get_capability_keywords(),
        }

    def __repr__(self) -> str:
        counts = self.get_status_counts()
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
    parser.add_argument("--project-id",  required=True, help="Potpie project UUID")
    parser.add_argument("--device-name", required=True, help="DML device name")
    parser.add_argument(
        "--storage-root", default=None,
        help=f"Override storage root (default: $SIMICS_DEVICE_STORAGE_DIR or '{_DEFAULT_STORAGE_ROOT}')",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("summary",   help="Print storage summary (structure + analysis counts).")
    sub.add_parser("counts",    help="Print register analysis status counts.")
    sub.add_parser("structure", help="Print full structural inventory (banks/registers/fields).")
    sub.add_parser("build",     help="Print the final register-side-effect output JSON.")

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
        print(json.dumps(storage.get_status_counts(), indent=2))

    elif args.cmd == "structure":
        print(json.dumps(storage.get_structure(), indent=2))

    elif args.cmd == "build":
        print(json.dumps(storage.build_output(), indent=2))

    elif args.cmd == "list":
        print(json.dumps(storage.get_by_status(args.status), indent=2))

    elif args.cmd == "get":
        rec = storage.get_register(args.node_id)
        if rec:
            print(json.dumps(rec, indent=2))
        else:
            print(f"Not found: {args.node_id}", file=sys.stderr)
            sys.exit(1)

    elif args.cmd == "reset-processing":
        n = storage.reset_processing()
        storage.save()
        print(f"Reset {n} 'processing' record(s) to 'pending'.")


if __name__ == "__main__":
    _cli()
