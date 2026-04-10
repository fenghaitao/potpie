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
                # Plain-text context block – treat each non-empty paragraph as a context chunk
                chunks = [p.strip() for p in ctx_raw.split("\n\n") if p.strip()]
                retrieved_contexts = chunks if chunks else [ctx_raw.strip()]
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
    print(f"{'='*70}\n", flush=True)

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

        result = await _query_one(svc, question, user_id, project_id, mode)

        elapsed = time.time() - t0
        ctx_count = len(result["retrieved_contexts"])
        ans_preview = result["answer"][:80].replace("\n", " ")
        print(f"           → {elapsed:.1f}s  |  contexts={ctx_count}  |  answer: {ans_preview!r}", flush=True)

        results.append(
            {
                "question": question,
                "answer": result["answer"],
                "ground_truth": ground_truth,
                "retrieved_contexts": result["retrieved_contexts"],
                "project": project_label,
                "query_time_s": round(elapsed, 2),
            }
        )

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
        )
    )


if __name__ == "__main__":
    main()
