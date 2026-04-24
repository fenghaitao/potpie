# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "neo4j>=5.0.0",
#   "tiktoken>=0.12.0",
#   "python-dotenv>=1.0.0",
# ]
# ///
"""extract_registers.py — Neo4j graph traversal for the register-side-effect skill.

For each active REGISTER node in a named DML device:
  1. Find TEMPLATE nodes via IMPLEMENTS edges from the register.
  2. Find FUNCTION nodes directly contained by the register (register-level callbacks).
  3. Find FUNCTION nodes on FIELD children of the register (field-level callbacks).
  4. For each function (register-level and field-level), fetch:
       - calls-by  : functions that REFERENCES this function  (who calls it)
       - calls   : functions that this function REFERENCES  (what it calls)

The register's own source text is NOT included — the individual function texts
are sufficient to understand the simulated hardware behavior.

Each register's data is chunked at item boundaries so the caller can dispatch
parallel LLM calls without exceeding context limits.

TWO SUBCOMMANDS
---------------
1. extract — traverse the code graph and write full data to a JSON file,
             then print a summary (bank names + register names) to stdout.

    .venv/bin/python scripts/extract_registers.py extract \\
        --project-id <uuid> \\
        --device-name <name> \\
        [--output-file <path>]              # default: <device-name>-extract.json
        [--bank regs]                       # one bank name
        [--bank regs clk_regs]              # multiple bank names
        [--register WDOGLOAD WDOGVALUE]     # one or more register names
        [--chunk-tokens 15000] \\
        [--max-called-by 10] \\
        [--max-calls  10]

    Prints summary JSON to stdout:
    {
      "device": "watchdog",
      "project_id": "...",
      "output_file": "watchdog-extract.json",
      "banks": [
        {"bank_name": "regs", "registers": ["WDOGLOAD", "WDOGVALUE", "WDOGCTRL"]}
      ]
    }

2. get — load a previously extracted JSON file and return all chunked items
         for a single (bank, register) pair.

    .venv/bin/python scripts/extract_registers.py get \\
        --file <path>                        # path to the extracted JSON file
        --bank <bank_name>
        --register <register_name>

    Prints the full register entry (node_id, chunks, items) to stdout.

Exit code 1 on any error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

# Storage module (same directory)
try:
    from reg_doc_storage import JsonRegDocStorage, RegStatus
except ImportError:
    _REG_STORAGE_DIR = Path(__file__).parent.resolve()
    if str(_REG_STORAGE_DIR) not in sys.path:
        sys.path.insert(0, str(_REG_STORAGE_DIR))
    from reg_doc_storage import JsonRegDocStorage, RegStatus  # type: ignore

# ---------------------------------------------------------------------------
# Bootstrap: make potpie importable
# ---------------------------------------------------------------------------
_SCRIPT_DIR = Path(__file__).parent.resolve()
_REPO_ROOT = _SCRIPT_DIR.parents[3]  # potpie/.kiro/skills/register-side-effect/scripts/

if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    try:
        from dotenv import load_dotenv
        load_dotenv(_ENV_FILE, override=False)
    except ImportError:
        pass


# ---------------------------------------------------------------------------
# Neo4j helpers
# ---------------------------------------------------------------------------

def _get_driver():
    """Create a neo4j driver from environment variables or potpie config."""
    try:
        from app.core.config_provider import config_provider
        cfg = config_provider.get_neo4j_config()
        uri, user, password = cfg["uri"], cfg["username"], cfg["password"]
    except Exception:
        uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
        user = os.environ.get("NEO4J_USERNAME", os.environ.get("NEO4J_USER", "neo4j"))
        password = os.environ.get("NEO4J_PASSWORD", "")

    from neo4j import GraphDatabase
    return GraphDatabase.driver(uri, auth=(user, password))


def _run(driver, cypher: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
    with driver.session() as session:
        result = session.run(cypher, params)
        return [dict(r) for r in result]


# ---------------------------------------------------------------------------
# Token counting (tiktoken with char-based fallback)
# ---------------------------------------------------------------------------

def _make_token_counter():
    """Return a callable(text) -> int using tiktoken if available, else char heuristic."""
    try:
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")  # GPT-4 / Claude-compatible BPE
        def _count(text: str) -> int:
            return max(1, len(enc.encode(text)))
        return _count
    except Exception:
        # tiktoken not installed or encoding unavailable — fall back to char heuristic
        def _count(text: str) -> int:
            return max(1, math.ceil(len(text) / 4))
        return _count


_estimate_tokens = _make_token_counter()


def _item_tokens(item: Dict[str, Any]) -> int:
    """Total tokens for one item (uses tiktoken when available)."""
    base = _estimate_tokens(item.get("description") or "")
    if item["kind"] == "template":
        base += _estimate_tokens(item.get("source") or "")
        for c in item.get("called-by", []):
            base += _estimate_tokens(c.get("source") or "")
            base += _estimate_tokens(c.get("description") or "")
        for c in item.get("calls", []):
            base += _estimate_tokens(c.get("source") or "")
            base += _estimate_tokens(c.get("description") or "")
        return base
    if item["kind"] == "function":
        base += _estimate_tokens(item.get("function_source") or "")
        for c in item.get("called-by", []):
            base += _estimate_tokens(c.get("source") or "")
            base += _estimate_tokens(c.get("description") or "")
        for c in item.get("calls", []):
            base += _estimate_tokens(c.get("source") or "")
            base += _estimate_tokens(c.get("description") or "")
        return base
    return base + _estimate_tokens(item.get("source") or "")


def _chunk_items(
    items: List[Dict[str, Any]],
    chunk_token_limit: int,
) -> List[List[Dict[str, Any]]]:
    """Split *items* into groups where each group's token sum <= chunk_token_limit.

    Splitting happens only at item boundaries — never mid-item.
    An oversized single item gets its own chunk (unfragmented).
    """
    chunks: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    current_tokens = 0

    for item in items:
        tokens = _item_tokens(item)
        if current and current_tokens + tokens > chunk_token_limit:
            chunks.append(current)
            current = [item]
            current_tokens = tokens
        else:
            current.append(item)
            current_tokens += tokens

    if current:
        chunks.append(current)

    return chunks


def _build_items(
    templates: List[Dict[str, Any]],
    functions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Assemble items for chunking in priority order.

    Priority (highest → lowest, so high-priority content lands in early chunks):
      1. template  — IMPLEMENTS templates (default transfer functions)
      2. function  — each register/field function with its calls-by and calls
    """
    items: List[Dict[str, Any]] = []

    for tmpl in templates:
        items.append({
            "kind": "template",
            "name": tmpl.get("name") or "",
            "field": tmpl.get("field") or "",          # empty string for register-level templates
            "description": tmpl.get("description") or "",
            "source": tmpl.get("source") or "",
            "called-by": tmpl.get("called-by") or [],
            "calls": tmpl.get("calls") or [],
        })

    for fn in functions:
        items.append({
            "kind": "function",
            "name": fn.get("name") or "",
            "description": fn.get("description") or "",
            "field": fn.get("field") or "",          # empty string for register-level functions
            "function_source": fn.get("source") or "",
            "called-by": fn.get("called-by") or [],
            "calls": fn.get("calls") or [],
        })

    return items


# ---------------------------------------------------------------------------
# Default templates for skipping registers
DEFAULT_REG_TEMPLATE = {
    "maybe_osdml", "osdml_reg_or_field", "osdml_secret", "osdml_desc_override",
    "osdml_desc_setup", "osdml_field", "osdml_field_templates", "osdml_read",
    "osdml_read_write", "osdml_reset", "osdml_write"
}
# Graph traversal
# ---------------------------------------------------------------------------

def extract(
    project_id: str,
    device_name: str,
    chunk_tokens: int,
    max_called_by: int,
    max_calls: int,
    bank_names: List[str] | None = None,
    register_names: List[str] | None = None,
    output_file: str | None = None,
    status_file: str | None = None,
) -> Dict[str, Any]:
    """Extract register data from Neo4j and (optionally) persist status records.

    When *status_file* is provided (or derived automatically from *output_file*),
    every extracted REGISTER node_id is recorded in a :class:`JsonRegDocStorage`
    file with ``status='pending'``.  Registers already present in the storage are
    *not* overwritten, so re-running extraction safely skips already-processed ones.
    """
    driver = _get_driver()
    pid = {"project_id": project_id}

    # Normalise optional filter sets for O(1) membership tests
    bank_filter: set | None = set(bank_names) if bank_names else None
    reg_filter: set | None = set(register_names) if register_names else None

    # 1. Find DEVICE node by name (case-insensitive partial match)
    device_rows = _run(
        driver,
        """
        MATCH (d:NODE {repoId: $project_id})
        WHERE d.type = 'DEVICE' AND toLower(d.name) CONTAINS toLower($device_name)
        RETURN d.node_id AS id, d.name AS name
        LIMIT 1
        """,
        {**pid, "device_name": device_name},
    )
    if not device_rows:
        return {"error": f"No DEVICE node found matching '{device_name}' in project {project_id}"}

    device = device_rows[0]

    # 2. Find all BANK nodes: DEVICE -[CONTAINS]-> BANK
    bank_rows = _run(
        driver,
        """
        MATCH (d:NODE {repoId: $project_id, node_id: $device_id})-[:CONTAINS]->(b:NODE {repoId: $project_id, type: 'BANK'})
        RETURN b.node_id AS id, b.name AS name
        ORDER BY b.name
        """,
        {**pid, "device_id": device["id"]},
    )

    # Fallback: project-wide banks if device has no direct CONTAINS->BANK edges
    if not bank_rows:
        bank_rows = _run(
            driver,
            """
            MATCH (b:NODE {repoId: $project_id, type: 'BANK'})
            RETURN b.node_id AS id, b.name AS name
            ORDER BY b.name
            """,
            pid,
        )

    # Apply --bank filter
    if bank_filter:
        bank_rows = [b for b in bank_rows if b["name"] in bank_filter]

    banks_out: List[Dict[str, Any]] = []

    for bank in bank_rows:
        # 3. Find active REGISTER nodes in this bank.
        #    Active = has at least one of:
        #      - FUNCTION directly contained by the register
        #      - FIELD child that contains a FUNCTION
        #      - TEMPLATE directly implemented by the register
        #      - FIELD child that implements a TEMPLATE
        active_reg_rows = _run(
            driver,
            """
            MATCH (b:NODE {repoId: $project_id, node_id: $bank_id})-[:CONTAINS]->(r:NODE {repoId: $project_id, type: 'REGISTER'})
            WHERE (r)-[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FUNCTION'})
               OR (r)-[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FUNCTION'})
               OR (r)-[:IMPLEMENTS]->(:NODE {repoId: $project_id, type: 'TEMPLATE'})
               OR (r)-[:CONTAINS]->(:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:IMPLEMENTS]->(:NODE {repoId: $project_id, type: 'TEMPLATE'})
            RETURN r.node_id AS id, r.name AS name
            ORDER BY r.name
            """,
            {**pid, "bank_id": bank["id"]},
        )

        if not active_reg_rows:
            continue

        # Apply --register filter
        if reg_filter:
            active_reg_rows = [r for r in active_reg_rows if r["name"] in reg_filter]
        if not active_reg_rows:
            continue

        registers_out: List[Dict[str, Any]] = []

        for reg in active_reg_rows:
            reg_id = reg["id"]
            rp = {**pid, "reg_id": reg_id}

            # 4. TEMPLATE nodes implemented by the register or its FIELD children
            #    via IMPLEMENTS edges (deduplicated by node_id).
            #    4a. Register-level: REGISTER -[IMPLEMENTS]-> TEMPLATE
            reg_tmpl_rows = _run(
                driver,
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:IMPLEMENTS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
                RETURN t.node_id AS id, t.name AS name, t.text AS text, t.docstring AS docstring, '' AS field_name
                ORDER BY t.name
                """,
                rp,
            )
            #    4b. Field-level: REGISTER -[CONTAINS]-> FIELD -[IMPLEMENTS]-> TEMPLATE
            field_tmpl_rows = _run(
                driver,
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                      -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:IMPLEMENTS]->(t:NODE {repoId: $project_id, type: 'TEMPLATE'})
                RETURN t.node_id AS id, t.name AS name, t.text AS text, t.docstring AS docstring, f.name AS field_name
                ORDER BY t.name
                """,
                rp,
            )
            seen_tmpl_ids: set = set()
            templates = []
            for row in reg_tmpl_rows + field_tmpl_rows:
                if row["id"] in seen_tmpl_ids or not (row.get("text") or "").strip():
                    continue
                seen_tmpl_ids.add(row["id"])
                tmpl_id = row["id"]
                tp = {**pid, "tmpl_id": tmpl_id}

                # Callers: FUNCTION nodes that REFERENCES any FUNCTION inside the template
                tmpl_caller_rows = _run(
                    driver,
                    """
                    MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})
                          -[:REFERENCES]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                          <-[:CONTAINS]-(t:NODE {repoId: $project_id, node_id: $tmpl_id})
                    RETURN DISTINCT caller.name AS name, caller.text AS text, caller.docstring AS docstring
                    ORDER BY caller.name
                    LIMIT $limit
                    """,
                    {**tp, "limit": max_called_by},
                )

                # Called: FUNCTION nodes that any FUNCTION inside the template REFERENCES
                tmpl_called_rows = _run(
                    driver,
                    """
                    MATCH (t:NODE {repoId: $project_id, node_id: $tmpl_id})
                          -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                          -[:REFERENCES]->(calls:NODE {repoId: $project_id, type: 'FUNCTION'})
                    RETURN DISTINCT calls.name AS name, calls.text AS text, calls.docstring AS docstring
                    ORDER BY calls.name
                    LIMIT $limit
                    """,
                    {**tp, "limit": max_calls},
                )

                templates.append({
                    "name": row.get("name") or "",
                    "field": row.get("field_name") or "",  # empty string for register-level templates
                    "description": (row.get("docstring") or "").strip(),
                    "source": (row.get("text") or "").strip(),
                    "called-by": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                        }
                        for r in tmpl_caller_rows
                    ],
                    "calls": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                        }
                        for r in tmpl_called_rows
                    ],
                })

            # 5. Collect all FUNCTION nodes for this register:
            #    5a. Functions directly on the register
            direct_fn_rows = _run(
                driver,
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})-[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text, m.docstring AS docstring, '' AS field_name
                ORDER BY m.name
                """,
                rp,
            )

            #    5b. Functions on FIELD children of the register
            field_fn_rows = _run(
                driver,
                """
                MATCH (r:NODE {repoId: $project_id, node_id: $reg_id})
                      -[:CONTAINS]->(f:NODE {repoId: $project_id, type: 'FIELD'})
                      -[:CONTAINS]->(m:NODE {repoId: $project_id, type: 'FUNCTION'})
                RETURN m.node_id AS id, m.name AS name, m.text AS text, m.docstring AS docstring, f.name AS field_name
                ORDER BY f.name, m.name
                """,
                rp,
            )

            all_fn_rows = direct_fn_rows + field_fn_rows

            functions: List[Dict[str, Any]] = []
            for fn in all_fn_rows:
                fn_id = fn["id"]
                fp = {**pid, "fn_id": fn_id}

                # 6a. Callers: functions that REFERENCES this function
                caller_rows = _run(
                    driver,
                    """
                    MATCH (caller:NODE {repoId: $project_id, type: 'FUNCTION'})-[:REFERENCES]->(target:NODE {repoId: $project_id, node_id: $fn_id})
                    RETURN DISTINCT caller.name AS name, caller.text AS text, caller.docstring AS docstring
                    ORDER BY caller.name
                    LIMIT $limit
                    """,
                    {**fp, "limit": max_called_by},
                )

                # 6b. Called: functions that this function REFERENCES
                called_rows = _run(
                    driver,
                    """
                    MATCH (fn:NODE {repoId: $project_id, node_id: $fn_id})-[:REFERENCES]->(target:NODE {repoId: $project_id, type: 'FUNCTION'})
                    RETURN DISTINCT target.name AS name, target.text AS text, target.docstring AS docstring
                    ORDER BY target.name
                    LIMIT $limit
                    """,
                    {**fp, "limit": max_calls},
                )

                functions.append({
                    "name": fn.get("name") or "",
                    "field": fn.get("field_name") or "",
                    "description": (fn.get("docstring") or "").strip(),
                    "source": (fn.get("text") or "").strip(),
                    "called-by": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                        }
                        for r in caller_rows
                    ],
                    "calls": [
                        {
                            "name": r.get("name") or "",
                            "description": (r.get("docstring") or "").strip(),
                            "source": (r.get("text") or "").strip(),
                        }
                        for r in called_rows
                    ],
                })

            # Skip registers with no functions and only default templates
            reg_tmpl_names = set(t.get("name", "") for t in templates)
            only_default_templates = reg_tmpl_names.issubset(DEFAULT_REG_TEMPLATE)
            if not functions and only_default_templates:
                continue

            # Assemble flat item list (priority ordered) and split into chunks
            all_items = _build_items(
                templates=templates,
                functions=functions,
            )
            total_tokens = sum(_item_tokens(it) for it in all_items)
            raw_chunks = _chunk_items(all_items, chunk_tokens)
            total_chunks = len(raw_chunks)

            chunks_out = []
            for idx, chunk_items in enumerate(raw_chunks):
                chunks_out.append({
                    "chunk_id": idx,
                    "total_chunks": total_chunks,
                    "estimated_tokens": sum(_item_tokens(it) for it in chunk_items),
                    "items": chunk_items,
                })

            registers_out.append({
                "reg_name": reg["name"],
                "node_id": reg_id,
                "total_estimated_tokens": total_tokens,
                "needs_chunking": total_chunks > 1,
                "chunks": chunks_out,
            })

        if registers_out:
            banks_out.append({
                "bank_id": bank["id"],
                "bank_name": bank["name"],
                "registers": registers_out,
            })

    driver.close()

    # Determine output file path
    out_path = Path(output_file) if output_file else Path(f"{device['name']}-extract.json")

    # Write full data to JSON file
    full_data = {
        "device": device["name"],
        "project_id": project_id,
        "banks": banks_out,
    }
    out_path.write_text(json.dumps(full_data, indent=2))

    # -----------------------------------------------------------------------
    # Persist extracted register node_ids to JsonRegDocStorage
    # -----------------------------------------------------------------------
    _status_path = (
        Path(status_file)
        if status_file
        else out_path.with_name(out_path.stem + "-reg-status.json")
    )
    storage = JsonRegDocStorage(_status_path)

    # Collect {node_id: meta} for every register that came from the graph
    all_node_ids: set = set()
    meta_by_id: Dict[str, Dict[str, Any]] = {}
    for bank in banks_out:
        for reg in bank["registers"]:
            nid = reg["node_id"]
            all_node_ids.add(nid)
            meta_by_id[nid] = {
                "reg_name":    reg["reg_name"],
                "bank_name":   bank["bank_name"],
                "device_name": device["name"],
                "project_id":  project_id,
            }

    # Only insert node_ids not already present (idempotent re-runs)
    new_ids = storage.filter_keys(all_node_ids)
    storage.upsert_pending(new_ids, meta_by_id)
    storage.save()

    counts = storage.get_status_counts()
    print(
        f"[storage] {_status_path}: "
        f"{len(new_ids)} new | "
        f"pending={counts['pending']} processing={counts['processing']} "
        f"done={counts['done']} failed={counts['failed']}",
        file=sys.stderr,
    )

    # Return a compact summary: bank names + register names only
    return {
        "device": device["name"],
        "project_id": project_id,
        "output_file":  str(out_path),
        "status_file":  str(_status_path),
        "list_only":    False,          # overridden by caller if --list-only was passed
        "banks": [
            {
                "bank_name": b["bank_name"],
                "registers": [r["reg_name"] for r in b["registers"]],
            }
            for b in banks_out
        ],
    }


# ---------------------------------------------------------------------------
# Lookup helper
# ---------------------------------------------------------------------------

def get_register_items(
    json_file: str,
    bank_name: str,
    register_name: str,
) -> Dict[str, Any]:
    """Load a previously extracted JSON file and return the full data for one register.

    If bank_name is not found directly, retries with '<device_name>.<bank_name>'
    (the qualified form used in some DML device models).

    Returns the register entry dict:
      {
        "reg_name": "WDOGLOAD",
        "node_id": "...",
        "total_estimated_tokens": ...,
        "needs_chunking": ...,
        "chunks": [{"chunk_id": 0, "items": [...]}]
      }

    Returns {"error": "..."} if the bank or register is not found.
    """
    data = json.loads(Path(json_file).read_text())
    banks = data.get("banks", [])

    def _find_bank(name: str):
        for b in banks:
            if b["bank_name"] == name:
                return b
        return None

    bank = _find_bank(bank_name)
    if bank is None:
        # Retry with qualified name: <device_name>.<bank_name>
        device_name = data.get("device", "")
        qualified = f"{device_name}.{bank_name}" if device_name else None
        if qualified:
            bank = _find_bank(qualified)
        if bank is None:
            tried = f"'{bank_name}'" + (f" and '{qualified}'" if qualified else "")
            return {"error": f"Bank {tried} not found in '{json_file}'"}

    for reg in bank.get("registers", []):
        if reg["reg_name"] == register_name:
            return reg
    return {"error": f"Register '{register_name}' not found in bank '{bank['bank_name']}'"}


def list_registers(json_file: str) -> Dict[str, Any]:
    """Read a previously extracted JSON file and return the compact bank/register summary.

    Output matches the summary format printed by the 'extract' subcommand:
      {
        "device": "...",
        "project_id": "...",
        "output_file": "<path>",
        "list_only": false,
        "banks": [
          {"bank_name": "regs", "registers": ["WDOGLOAD", "WDOGVALUE", ...]}
        ]
      }

    Returns {"error": "..."} if the file cannot be read or is not a valid extract file.
    """
    path = Path(json_file)
    if not path.exists():
        return {"error": f"File not found: '{json_file}'"}
    try:
        data = json.loads(path.read_text())
    except Exception as exc:
        return {"error": f"Failed to parse '{json_file}': {exc}"}

    if "banks" not in data:
        return {"error": f"'{json_file}' does not look like an extract file (missing 'banks' key)"}

    return {
        "device":      data.get("device", ""),
        "project_id":  data.get("project_id", ""),
        "output_file": str(path),
        "list_only":   False,
        "banks": [
            {
                "bank_name": b["bank_name"],
                "registers": [r["reg_name"] for r in b.get("registers", [])],
            }
            for b in data["banks"]
        ],
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Extract or query register data from the potpie Neo4j code graph."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # ---- extract subcommand ------------------------------------------------
    ep = sub.add_parser(
        "extract",
        help="Traverse the code graph and write full data to a JSON file.",
    )
    ep.add_argument("--project-id",  required=True, help="Potpie project UUID")
    ep.add_argument("--device-name", required=True, help="DML device name (partial match)")
    ep.add_argument(
        "--output-file", default=None,
        help="Path for the output JSON file (default: <device-name>-extract.json).",
    )
    ep.add_argument(
        "--chunk-tokens", type=int, default=15_000,
        help="Max estimated tokens per chunk (default: 15000).",
    )
    ep.add_argument(
        "--max-called-by", type=int, default=10,
        help="Max caller functions per register function (default: 10).",
    )
    ep.add_argument(
        "--max-calls", type=int, default=10,
        help="Max calls functions per register function (default: 10).",
    )
    ep.add_argument(
        "--bank", dest="bank", nargs="+", metavar="BANK_NAME",
        help="Restrict to these bank name(s).",
    )
    ep.add_argument(
        "--register", dest="register", nargs="+", metavar="REG_NAME",
        help="Restrict to these register name(s).",
    )
    ep.add_argument(
        "--list-only", action="store_true", default=False,
        help="Stop after extraction: print the bank/register summary and exit without running LLM analysis.",
    )
    ep.add_argument(
        "--status-file", default=None,
        help=(
            "Path for the register-status JSON storage file "
            "(default: <output-file-stem>-reg-status.json). "
            "Records each register node_id as 'pending' so the analysis step "
            "can resume interrupted runs."
        ),
    )

    # ---- list subcommand ---------------------------------------------------
    lp = sub.add_parser(
        "list",
        help="Read an existing extracted JSON file and print the bank/register summary.",
    )
    lp.add_argument("--file", required=True, help="Path to the extracted JSON file.")

    # ---- get subcommand ----------------------------------------------------
    gp = sub.add_parser(
        "get",
        help="Return all chunked items for a single (bank, register) pair from an extracted file.",
    )
    gp.add_argument("--file",     required=True, help="Path to the extracted JSON file.")
    gp.add_argument("--bank",     required=True, help="Bank name.")
    gp.add_argument("--register", required=True, help="Register name.")

    args = parser.parse_args()

    if args.command == "extract":
        result = extract(
            args.project_id,
            args.device_name,
            args.chunk_tokens,
            args.max_called_by,
            args.max_calls,
            bank_names=args.bank,
            register_names=args.register,
            output_file=args.output_file,
            status_file=args.status_file,
        )
        if "error" in result:
            print(json.dumps(result, indent=2), file=sys.stderr)
            sys.exit(1)
        result["list_only"] = args.list_only
        print(json.dumps(result, indent=2))

    elif args.command == "list":
        result = list_registers(args.file)
        if "error" in result:
            print(json.dumps(result, indent=2), file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, indent=2))

    elif args.command == "get":
        result = get_register_items(args.file, args.bank, args.register)
        if "error" in result:
            print(json.dumps(result, indent=2), file=sys.stderr)
            sys.exit(1)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
