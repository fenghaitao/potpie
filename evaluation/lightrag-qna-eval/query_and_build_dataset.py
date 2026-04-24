#!/usr/bin/env python3
"""
Step 3 of the LightRAG QnA evaluation pipeline.

Reads questions + ground-truths from a dataset JSON file, queries the
LightRAG workspace (built by ``potpie-cli lightrag ingest``) for every
question, and writes a *raw evaluation dataset* JSON with:

    question  | answer (from LightRAG) | ground_truth | retrieved_contexts

Usage:
    python evaluation/lightrag-qna-eval/query_and_build_dataset.py \\
        --project-id <id> \\
        --user-id defaultuser \\
        --dataset path/to/sample_dataset.json \\
        --output  evaluation/lightrag-qna-eval/results/eval_dataset.json \\
        --mode    hybrid

The query uses the same LightRAGQueryService + litellm backend that
``potpie-cli lightrag query`` uses, so CHAT_MODEL / INFERENCE_MODEL or
LIGHTRAG_QUERY_MODEL in .env controls the LLM.

To also capture the *retrieved contexts* needed for RAGAS
Context-Precision / Context-Recall, we query in ``only_need_context``
mode first to get the raw context text, then again for the full answer.
If context-only mode returns nothing useful we fall back to the answer
itself as the context.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# ── path setup ────────────────────────────────────────────────────────────────
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_ENV_FILE = _REPO_ROOT / ".env"
if _ENV_FILE.exists():
    try:
        from dotenv import load_dotenv
        load_dotenv(_ENV_FILE, override=False)
    except ImportError:
        pass


# ── helpers ───────────────────────────────────────────────────────────────────

def _write_synthetic_llm_span(
    traces_dir: "Path",
    agent_id: str,
    conversation_id: str,
    question: str,
    answer: str,
) -> None:
    """Append a synthetic LLM query/response span to the trace JSONL file.

    LightRAG runs as an in-process service whose LLM calls are not instrumented
    by the OTEL pipeline in this evaluation script.  To enable AgentBehaviorCompliance
    evaluation, we write a minimal synthetic span that ``_load_session_log_from_traces``
    can read (it looks for ``gen_ai.prompt`` / ``gen_ai.completion`` attributes).
    """
    dest = traces_dir / agent_id / f"{conversation_id}.jsonl"
    span: dict = {
        "name": "lightrag.query",
        "attributes": {
            "gen_ai.prompt": question,
            "gen_ai.completion": answer,
        },
        "events": [],
    }
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(span, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"  [WARN] Failed to write synthetic trace span: {exc}", flush=True)


def _load_dataset(path: Path) -> list[dict[str, str]]:
    with open(path) as f:
        data = json.load(f)
    cases = data.get("test_cases", [])
    if not cases:
        raise ValueError(f"No 'test_cases' found in {path}")
    return cases


async def _query_one(
    svc,
    question: str,
    user_id: str,
    project_id: str,
    mode: str,
) -> dict[str, Any]:
    """
    Run two LightRAG queries for a single question:
      1. only_need_context=True  → extract raw retrieved passages
      2. only_need_context=False → get the synthesised answer

    Returns a dict with 'answer', 'retrieved_contexts'.
    """
    # ── context retrieval ──────────────────────────────────────────────────
    try:
        ctx_raw = await svc.query(
            question,
            user_id=user_id,
            project_id=project_id,
            mode=mode,
            only_need_context=True,
        )
        # LightRAG context-only mode returns a JSON blob or a plain text block
        # Try to parse as JSON first (structure varies by version / mode)
        retrieved_contexts: list[str] = []
        if ctx_raw and ctx_raw.strip():
            try:
                parsed = json.loads(ctx_raw)
                # Some versions return {"entities": [...], "relations": [...], "sources": [...]}
                if isinstance(parsed, dict):
                    for key in ("sources", "chunks", "entities", "relations"):
                        val = parsed.get(key)
                        if isinstance(val, list):
                            for item in val:
                                if isinstance(item, str) and item.strip():
                                    retrieved_contexts.append(item.strip())
                                elif isinstance(item, dict):
                                    text = item.get("content") or item.get("description") or item.get("text") or ""
                                    if text:
                                        retrieved_contexts.append(str(text).strip())
                elif isinstance(parsed, list):
                    retrieved_contexts = [str(x) for x in parsed if x]
            except (json.JSONDecodeError, TypeError):
                # Plain-text context block produced by LightRAG hybrid/local mode.
                # Structure (paragraphs separated by \n\n):
                #   "Knowledge Graph Data (Entity):"          — section header → skip
                #   "```json\n{entity JSON}```"               — extract description
                #   "Knowledge Graph Data (Relationship):"    — section header → skip
                #   "```json\n{relation JSON}```"             — extract description
                #   "Document Chunks (...):"                  — section header → skip
                #   "```json\n{\"content\": \"...\"}```"       — extract content
                #   "Reference Document List (...):"          — section header → skip
                #   "```\n[1] file.py\n[2] file2.py\n```"    — file list → skip
                _SECTION_HEADER_PREFIXES = (
                    "Knowledge Graph Data",
                    "Document Chunks",
                    "Reference Document List",
                    "Textual Content",
                )
                retrieved_contexts = []
                for paragraph in ctx_raw.split("\n\n"):
                    paragraph = paragraph.strip()
                    if not paragraph:
                        continue
                    # Skip bare section headers
                    if any(paragraph.startswith(pfx) for pfx in _SECTION_HEADER_PREFIXES):
                        continue
                    # Strip markdown code fences (```json ... ``` or ``` ... ```)
                    cleaned = paragraph
                    if cleaned.startswith("```"):
                        cleaned = cleaned.lstrip("`")
                        if cleaned.startswith("json"):
                            cleaned = cleaned[4:]
                        if cleaned.endswith("```"):
                            cleaned = cleaned[:-3]
                        cleaned = cleaned.strip()
                    # For JSON code blocks: extract natural-language description/content.
                    # LightRAG emits either a single JSON object or NDJSON (one object
                    # per line). Try single-object parse first, then fall back to
                    # line-by-line NDJSON. Skip the block entirely if all lines are
                    # raw JSON without useful text fields (e.g. structural hashes).
                    if cleaned.startswith("{"):
                        extracted: list[str] = []
                        try:
                            obj = json.loads(cleaned)
                            if isinstance(obj, dict):
                                text = (
                                    obj.get("content")
                                    or obj.get("description")
                                    or obj.get("text")
                                )
                                if text:
                                    extracted.append(str(text).strip())
                        except (json.JSONDecodeError, TypeError):
                            # NDJSON: multiple JSON objects, one per line
                            for line in cleaned.splitlines():
                                line = line.strip()
                                if not line:
                                    continue
                                try:
                                    obj = json.loads(line)
                                    if isinstance(obj, dict):
                                        text = (
                                            obj.get("content")
                                            or obj.get("description")
                                            or obj.get("text")
                                        )
                                        if text:
                                            extracted.append(str(text).strip())
                                except (json.JSONDecodeError, TypeError):
                                    pass
                        # Always skip this paragraph (raw JSON is noise for RAGAS)
                        retrieved_contexts.extend(extracted)
                        continue
                    # Skip reference file-path lists (every non-empty line starts with "[")
                    if cleaned and all(
                        line.strip() == "" or line.strip().startswith("[")
                        for line in cleaned.splitlines()
                    ):
                        continue
                    if cleaned:
                        retrieved_contexts.append(cleaned)
    except Exception as e:
        print(f"  [WARN] context-only query failed ({e}); will use answer as context", flush=True)
        retrieved_contexts = []

    # ── answer synthesis ───────────────────────────────────────────────────
    try:
        answer = await svc.query(
            question,
            user_id=user_id,
            project_id=project_id,
            mode=mode,
            only_need_context=False,
        )
    except Exception as e:
        answer = f"[ERROR: {e}]"

    # Fallback: if no contexts were captured, use the answer text itself
    if not retrieved_contexts and answer and not answer.startswith("[ERROR"):
        retrieved_contexts = [answer]

    return {
        "answer": answer.strip() if answer else "",
        "retrieved_contexts": retrieved_contexts,
    }


async def build_dataset(
    project_id: str,
    user_id: str,
    dataset_path: Path,
    output_path: Path,
    mode: str,
    enable_logfire: bool = False,
) -> list[dict[str, Any]]:
    from app.modules.parsing.lightrag_sync.lightrag_query_service import LightRAGQueryService

    test_cases = _load_dataset(dataset_path)
    svc = LightRAGQueryService()
    results: list[dict[str, Any]] = []

    print(f"\n{'='*70}", flush=True)
    print(f"  LightRAG QnA Dataset Builder", flush=True)
    print(f"{'='*70}", flush=True)
    print(f"  Project   : {project_id}", flush=True)
    print(f"  User      : {user_id}", flush=True)
    print(f"  Mode      : {mode}", flush=True)
    print(f"  Questions : {len(test_cases)}", flush=True)
    print(f"  Dataset   : {dataset_path}", flush=True)
    print(f"  Logfire   : {'enabled — traces written to .traces/' if enable_logfire else 'disabled'}", flush=True)
    print(f"{'='*70}\n", flush=True)

    # ── logfire / OTEL setup (​once per run) ───────────────────────────────
    _lf_ok = False
    _lf_tracer = None
    _lf_set_ctx = None
    _lf_end_ctx = None
    _lf_traces_dir = None
    _lf_agent_id = "lightrag_query_agent"
    if enable_logfire:
        try:
            from opentelemetry import trace as _otel_trace
            from app.modules.intelligence.tracing.logfire_tracer import (
                TRACES_DIR as _TRACES_DIR,
                initialize_logfire_tracing,
                set_conversation_context,
                end_conversation_span,
            )
            _lf_ok = initialize_logfire_tracing()
            if not _lf_ok:
                print(
                    "[WARN] logfire initialization returned False — trace files will not be written.",
                    flush=True,
                )
            _lf_tracer = _otel_trace.get_tracer("lightrag.query.evaluation")
            _lf_set_ctx = set_conversation_context
            _lf_end_ctx = end_conversation_span
            _lf_traces_dir = _TRACES_DIR
        except Exception as exc:
            print(f"[WARN] Could not initialize logfire tracing: {exc}", flush=True)

    start_total = time.time()

    for i, case in enumerate(test_cases, 1):
        question = case.get("question", "").strip()
        ground_truth = case.get("ground_truth", "").strip()
        project_label = case.get("project", "")

        if not question:
            print(f"  [{i}/{len(test_cases)}] SKIP – empty question", flush=True)
            continue

        print(f"  [{i}/{len(test_cases)}] {question[:80]}{'...' if len(question)>80 else ''}", flush=True)
        t0 = time.time()

        # ── per-question logfire context ───────────────────────────────────
        conversation_id: str | None = None
        _unknown_jsonl = (
            _lf_traces_dir / "unknown" / "unknown.jsonl"
            if _lf_traces_dir is not None
            else None
        )
        if _lf_ok and _lf_set_ctx is not None:
            conversation_id = str(uuid.uuid4())
            # Clear stale unknown-span file so only this question's spans accumulate.
            if _unknown_jsonl is not None and _unknown_jsonl.exists():
                _unknown_jsonl.unlink()
            try:
                _lf_set_ctx(conversation_id, agent_id=_lf_agent_id)
            except Exception as exc:
                print(f"  [WARN] set_conversation_context failed: {exc}", flush=True)
                conversation_id = None

        result = await _query_one(svc, question, user_id, project_id, mode)

        elapsed = time.time() - t0

        # ── flush unknown spans → <agent_id>/<conv_id>.jsonl ────────────────
        # LightRAG/LiteLLM spans lack conversation_id so the exporter bins them
        # under unknown/unknown.jsonl.  Move them to the correct file now.
        if (
            conversation_id
            and _lf_traces_dir is not None
            and _unknown_jsonl is not None
            and _unknown_jsonl.exists()
            and _unknown_jsonl.stat().st_size > 0
        ):
            import shutil
            dest_dir = _lf_traces_dir / _lf_agent_id
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"{conversation_id}.jsonl"
            shutil.move(str(_unknown_jsonl), str(dest))

        if conversation_id and _lf_end_ctx is not None:
            # Write a synthetic session-log span so AgentBehaviorCompliance can read it.
            if _lf_traces_dir is not None and result.get("answer"):
                _write_synthetic_llm_span(
                    _lf_traces_dir, _lf_agent_id, conversation_id,
                    question, result["answer"],
                )
            try:
                _lf_end_ctx(conversation_id)
            except Exception as exc:
                print(f"  [WARN] end_conversation_span failed: {exc}", flush=True)

        ctx_count = len(result["retrieved_contexts"])
        ans_preview = result["answer"][:80].replace("\n", " ")
        print(f"           → {elapsed:.1f}s  |  contexts={ctx_count}  |  answer: {ans_preview!r}", flush=True)

        record: dict[str, Any] = {
            "question": question,
            "answer": result["answer"],
            "ground_truth": ground_truth,
            "retrieved_contexts": result["retrieved_contexts"],
            "project": project_label,
            "query_time_s": round(elapsed, 2),
        }
        if conversation_id:
            record["conversation_id"] = conversation_id
            record["agent_id"] = _lf_agent_id
        results.append(record)

    total_time = time.time() - start_total
    print(f"\n  Done – {len(results)} records in {total_time:.1f}s", flush=True)

    # ── write output ──────────────────────────────────────────────────────
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {
            "project_id": project_id,
            "user_id": user_id,
            "mode": mode,
            "dataset_source": str(dataset_path),
            "generated_at": datetime.utcnow().isoformat() + "Z",
            "total_cases": len(results),
            "total_time_s": round(total_time, 2),
        },
        "records": results,
    }
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    print(f"  Written → {output_path}", flush=True)
    return results


# ── CLI ───────────────────────────────────────────────────────────────────────

def _default_dataset_path() -> Path:
    return _REPO_ROOT / "evaluation" / "lightrag-qna-eval" / "sample_dataset.json"


def _default_output_path() -> Path:
    return _REPO_ROOT / "evaluation" / "lightrag-qna-eval" / "results" / "eval_dataset.json"


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Query LightRAG for each question in a dataset and build an evaluation JSON.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("--project-id", "-p", required=False, default=None,
                   help="Potpie project ID (repoId in Neo4j). Falls back to LIGHTRAG_PROJECT_ID.")
    p.add_argument("--user-id", "-u", default="defaultuser",
                   help="User ID for LightRAG workspace (default: defaultuser)")
    p.add_argument("--dataset", "-d", default=None,
                   help="Path to dataset JSON (default: evaluation/lightrag-qna-eval/sample_dataset.json)")
    p.add_argument("--output", "-o", default=None,
                   help="Output path for built dataset JSON (default: results/eval_dataset.json)")
    p.add_argument("--mode", "-m", default="hybrid",
                   choices=["local", "global", "hybrid", "mix", "naive"],
                   help="LightRAG retrieval mode (default: hybrid)")
    p.add_argument(
        "--logfire",
        action="store_true",
        default=False,
        help="Enable OTEL/logfire tracing. Calls initialize_logfire_tracing() so LiteLLM "
             "spans are written to .traces/lightrag_query_agent/<conversation_id>.jsonl. "
             "Adds a 'conversation_id' field to every output record so that "
             "evaluate_with_ragas.py can score AgentBehaviorCompliance. "
             "Requires LOGFIRE_TOKEN to be unset (file-exporter mode).",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()

    project_id = args.project_id or os.getenv("LIGHTRAG_PROJECT_ID", "").strip() or None
    if not project_id:
        print("[ERROR] No project ID supplied. Use --project-id or set LIGHTRAG_PROJECT_ID in .env", file=sys.stderr)
        sys.exit(1)

    dataset_path = Path(args.dataset) if args.dataset else _default_dataset_path()
    output_path = Path(args.output) if args.output else _default_output_path()

    asyncio.run(
        build_dataset(
            project_id=project_id,
            user_id=args.user_id,
            dataset_path=dataset_path,
            output_path=output_path,
            mode=args.mode,
            enable_logfire=args.logfire,
        )
    )


if __name__ == "__main__":
    main()
