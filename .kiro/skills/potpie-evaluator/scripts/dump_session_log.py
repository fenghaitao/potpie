#!/usr/bin/env python3
"""Convert a logfire OTEL JSONL trace file into a plain-text session narrative.

This is a lightweight, self-contained companion to ``pydantic-deep traces view``.
While ``traces view`` renders a Rich terminal timeline, this script produces the
structured plain-text format consumed by the potpie QnA evaluator for
``AgentBehaviorCompliance`` scoring.

The output uses the same labelled-block format as ``_load_jsonl_session_for_case``
in ``evaluate_qna.py``:

    ============================================================
    [LLM TURN 1]  span='chat gpt-4o'  status=OK

    [SYSTEM INSTRUCTIONS]
    <system prompt sent to the model>

    [AVAILABLE TOOLS]  tool_a, tool_b, ...

    [USER]
    <user message>

    [TOOL CALL]  name=get_code_from_probable_node_name
    {"query": "..."}

    [TOOL RESULT]  name=get_code_from_probable_node_name
    [QueryResponse(...), ...]

    [ASSISTANT]  finish_reason=stop
    <final answer>

Usage examples
--------------
# Positional file argument
python dump_session_log.py .traces/codebase_qna_agent/abc123.jsonl

# Write to file
python dump_session_log.py .traces/codebase_qna_agent/abc123.jsonl --output session.txt

# Mirror pydantic-deep syntax: --dir + session-id prefix
python dump_session_log.py --dir .traces/codebase_qna_agent abc123
python dump_session_log.py --dir .traces/codebase_qna_agent abc123 --output session.txt

# Batch: convert all JSONL files in a directory to .txt files alongside them
python dump_session_log.py --dir .traces/codebase_qna_agent --all --output-dir session_logs/

Copyright 2025 Intel Corporation
Licensed under the Apache License, Version 2.0
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


# ---------------------------------------------------------------------------
# Core converter — no potpie imports, just stdlib
# ---------------------------------------------------------------------------

def jsonl_to_session_log(jsonl_path: Path) -> str:
    """Read *jsonl_path* and return a structured plain-text session narrative.

    Each span whose ``name`` starts with ``"chat "`` contributes one LLM turn.
    Tool-execution spans (``"running tool"``) are omitted because their data is
    already present in the preceding ``"chat "`` span's ``gen_ai.output.messages``
    (as ``tool_call`` parts) and the following ``"chat "`` span's
    ``gen_ai.input.messages`` (as ``tool_call_response`` parts).

    Returns an empty string if the file does not exist or contains no chat spans.
    """
    if not jsonl_path.exists():
        return ""

    spans: list[dict] = []
    try:
        for line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line:
                try:
                    spans.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    except OSError:
        return ""

    if not spans:
        return ""

    # Sort by start_time so turns follow execution order
    spans.sort(key=lambda s: s.get("start_time") or 0)

    lines: list[str] = []
    turn = 0

    for span in spans:
        name: str = span.get("name", "")
        if not name.startswith("chat "):
            continue  # skip tool-execution spans; content duplicated in adjacent chat spans

        turn += 1
        attrs: dict = span.get("attributes") or {}
        lines.append(f"\n{'='*60}")
        lines.append(f"[LLM TURN {turn}]  span={name!r}  status={span.get('status')}")

        # System instructions (sent only on the first turn)
        raw_sys = attrs.get("gen_ai.system_instructions")
        if raw_sys:
            try:
                parts = json.loads(raw_sys)
                for p in parts:
                    if p.get("type") == "text":
                        lines.append(f"\n[SYSTEM INSTRUCTIONS]\n{p.get('content', '')}")
            except Exception:
                lines.append(f"\n[SYSTEM INSTRUCTIONS]\n{raw_sys}")

        # Tool definitions (only their names — to show what tools were available)
        raw_tools = attrs.get("gen_ai.tool.definitions")
        if raw_tools:
            try:
                tool_names = [t.get("name", "?") for t in json.loads(raw_tools)]
                lines.append(f"\n[AVAILABLE TOOLS]  {', '.join(tool_names)}")
            except Exception:
                pass

        # Input messages (user turns + tool-call responses from previous turns)
        raw_input = attrs.get("gen_ai.input.messages")
        if raw_input:
            try:
                messages = json.loads(raw_input)
                for msg in messages:
                    role = msg.get("role", "?")
                    for part in msg.get("parts", []):
                        ptype = part.get("type", "")
                        if ptype == "text":
                            lines.append(f"\n[{role.upper()}]\n{part.get('content', '')}")
                        elif ptype == "tool_call_response":
                            result = part.get("result", "")
                            if not isinstance(result, str):
                                result = json.dumps(result, ensure_ascii=False)
                            lines.append(
                                f"\n[TOOL RESULT]  name={part.get('name', '?')}\n{result}"
                            )
            except Exception:
                lines.append(f"\n[INPUT]\n{raw_input}")

        # Output messages (assistant text + tool calls this turn)
        raw_output = attrs.get("gen_ai.output.messages")
        if raw_output:
            try:
                messages = json.loads(raw_output)
                for msg in messages:
                    finish = msg.get("finish_reason", "")
                    for part in msg.get("parts", []):
                        ptype = part.get("type", "")
                        if ptype == "text":
                            lines.append(
                                f"\n[ASSISTANT]  finish_reason={finish}\n{part.get('content', '')}"
                            )
                        elif ptype == "tool_call":
                            args = part.get("arguments", "")
                            if not isinstance(args, str):
                                args = json.dumps(args, ensure_ascii=False)
                            lines.append(
                                f"\n[TOOL CALL]  name={part.get('name', '?')}\n{args}"
                            )
            except Exception:
                lines.append(f"\n[OUTPUT]\n{raw_output}")

    if not lines:
        return ""
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Path resolution helpers
# ---------------------------------------------------------------------------

def _resolve_jsonl(session_id: str, traces_dir: Path) -> Path | None:
    """Find the JSONL file for *session_id* inside *traces_dir*.

    Matches by exact filename (``<session_id>.jsonl``) or by prefix when the
    full UUID is not known.  Returns ``None`` if no unique match is found.
    """
    exact = traces_dir / f"{session_id}.jsonl"
    if exact.exists():
        return exact

    # Prefix match (like pydantic-deep traces view)
    matches = list(traces_dir.glob(f"{session_id}*.jsonl"))
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(
            f"[WARN] Ambiguous session ID prefix '{session_id}' matches {len(matches)} files:",
            file=sys.stderr,
        )
        for m in matches:
            print(f"  {m}", file=sys.stderr)
        return None
    return None


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Convert a logfire OTEL JSONL trace to a plain-text session narrative "
            "suitable for potpie QnA AgentBehaviorCompliance scoring."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
examples:
  # Direct file path
  %(prog)s .traces/codebase_qna_agent/abc123.jsonl

  # Save to file
  %(prog)s .traces/codebase_qna_agent/abc123.jsonl --output session.txt

  # pydantic-deep style: --dir + session-id (prefix OK)
  %(prog)s --dir .traces/codebase_qna_agent abc123
  %(prog)s --dir .traces/codebase_qna_agent abc123 --output session.txt

  # Batch: convert all *.jsonl in a directory, write <name>.txt to --output-dir
  %(prog)s --dir .traces/codebase_qna_agent --all --output-dir session_logs/
""",
    )
    parser.add_argument(
        "session_id",
        nargs="?",
        metavar="SESSION_ID_OR_PATH",
        help=(
            "Path to a .jsonl file  OR  a session ID / prefix when --dir is given. "
            "Omit when using --all."
        ),
    )
    parser.add_argument(
        "--dir", "-d",
        metavar="DIR",
        help="Directory containing .jsonl trace files (mirrors pydantic-deep --dir).",
    )
    parser.add_argument(
        "--output", "-o",
        metavar="FILE",
        help="Write plain-text output to FILE (default: stdout).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help=(
            "Batch mode: convert every *.jsonl in --dir. "
            "Requires --output-dir."
        ),
    )
    parser.add_argument(
        "--output-dir",
        metavar="DIR",
        help="Directory for batch output files (used with --all).",
    )
    args = parser.parse_args()

    # ── Batch mode ──────────────────────────────────────────────────────────
    if args.all:
        if not args.dir:
            parser.error("--all requires --dir")
        if not args.output_dir:
            parser.error("--all requires --output-dir")

        in_dir = Path(args.dir)
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        jsonl_files = sorted(in_dir.glob("*.jsonl"))
        if not jsonl_files:
            print(f"[WARN] No *.jsonl files found in {in_dir}", file=sys.stderr)
            sys.exit(0)

        ok = 0
        for jf in jsonl_files:
            text = jsonl_to_session_log(jf)
            out_path = out_dir / jf.with_suffix(".txt").name
            if text:
                out_path.write_text(text, encoding="utf-8")
                print(f"[OK]   {jf.name} → {out_path}")
                ok += 1
            else:
                print(f"[SKIP] {jf.name} (no chat spans)")
        print(f"\nConverted {ok}/{len(jsonl_files)} files → {out_dir}")
        return

    # ── Single-file mode ────────────────────────────────────────────────────
    if not args.session_id:
        parser.error("SESSION_ID_OR_PATH is required (or use --all for batch mode)")

    # Resolve JSONL path
    if args.dir:
        traces_dir = Path(args.dir)
        jsonl_path = _resolve_jsonl(args.session_id, traces_dir)
        if jsonl_path is None:
            print(
                f"[FAIL] No .jsonl file found for session '{args.session_id}' in {traces_dir}",
                file=sys.stderr,
            )
            sys.exit(1)
    else:
        jsonl_path = Path(args.session_id)
        if not jsonl_path.exists():
            print(f"[FAIL] File not found: {jsonl_path}", file=sys.stderr)
            sys.exit(1)

    text = jsonl_to_session_log(jsonl_path)
    if not text:
        print(f"[WARN] No chat spans found in {jsonl_path}", file=sys.stderr)
        sys.exit(0)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"[OK] {jsonl_path} → {out_path}  ({len(text):,} chars)")
    else:
        print(text)


if __name__ == "__main__":
    main()
