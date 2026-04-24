#!/usr/bin/env python3
"""
Step 2 of the lightrag-apps-SKILL evaluation pipeline.

Reads questions + ground-truths from a dataset JSON file, queries the
LightRAG knowledge graph (built by ``spec-graph index``) for every
question via ``uv run spec-graph query``, and writes a *raw evaluation
dataset* JSON with:

    question | answer (from spec-graph) | ground_truth | retrieved_contexts

The output format is identical to the one produced by
``query_and_build_dataset.py`` so that ``evaluate_with_ragas.py`` (Step 3)
can consume it without any changes.

Usage:
    python evaluation/lightrag-qna-eval/query_lightrag_skill.py \\
        --skill-dir  .kiro/skills/lightrag-apps \\
        --working-dir ./spec_graph_storage \\
        --dataset    evaluation/lightrag-qna-eval/sample_dataset.json \\
        --output     evaluation/lightrag-qna-eval/results/eval_dataset.json \\
        --mode       hybrid \\
        [--logfire]

Notes:
  * ``--skill-dir`` must be the directory that contains the lightrag-apps
    ``pyproject.toml`` (the ``--directory`` value for ``uv run``).
  * ``--working-dir`` must point to the on-disk LightRAG graph directory
    previously built by ``spec-graph index``.
  * The ``spec-graph query`` command writes the answer to stdout.  Any
    lines that look like progress / info output (starting with ``[``, ``#``,
    or purely whitespace) are stripped before the answer is captured.
  * Retrieved contexts are not directly exposed by ``spec-graph query``
    so the answer text itself is used as the single context passage — the
    same fallback used by ``query_and_build_dataset.py`` when context-only
    mode returns nothing useful.
  * Pass ``--logfire`` to enable OTEL tracing via
    ``app.modules.intelligence.tracing.logfire_tracer``.  One synthetic span
    per question (name ``lightrag_query``) is written to
    ``.traces/lightrag_skill_agent/<conversation_id>.jsonl`` so that
    ``evaluate_with_ragas.py --traces-dir`` can score AgentBehaviorCompliance.
    Requires ``LOGFIRE_TOKEN`` to be *unset* (otherwise spans go to Logfire
    cloud and are not written to disk).  Each output record gains a
    ``conversation_id`` field used by the evaluator to locate the trace file.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

# ── path setup ────────────────────────────────────────────────────────────────
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_EVAL_DIR = Path(__file__).resolve().parent


# ── helpers ───────────────────────────────────────────────────────────────────

def _load_dataset(path: Path) -> list[dict[str, str]]:
    with open(path) as f:
        data = json.load(f)
    cases = data.get("test_cases", [])
    if not cases:
        raise ValueError(f"No 'test_cases' found in {path}")
    return cases


def _query_one(
    skill_dir: Path,
    working_dir: Path,
    question: str,
    mode: str,
) -> dict[str, str | list[str]]:
    """Run ``uv run spec-graph query`` for a single question.

    Returns a dict with:
      ``answer``             – the synthesised answer text
      ``retrieved_contexts`` – list of context passages (falls back to [answer])
    """
    cmd = [
        "uv", "run",
        "--directory", str(skill_dir),
        "spec-graph", "query",
        "--working-dir", str(working_dir),
        "--mode", mode,
        question,
    ]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=str(_REPO_ROOT),
    )

    raw_stdout = result.stdout or ""
    raw_stderr = result.stderr or ""

    if result.returncode != 0:
        # Non-zero exit: treat stderr as the error message
        error_msg = raw_stderr.strip() or f"spec-graph query exited with code {result.returncode}"
        return {
            "answer": f"[ERROR: {error_msg[:500]}]",
            "retrieved_contexts": [],
        }

    # Strip diagnostic / progress lines that spec-graph prints before the answer.
    # The spec-graph query output format is:
    #   ===...===
    #   CUSTOM QUERY MODE
    #   ===...===
    #   Spec graph directory: ...
    #   Query: ...
    #   Mode: ...
    #   (blank)
    #   ===...===
    #   QUERY RESULT
    #   ===...===
    #   <actual answer>
    # We skip everything up to and including the "QUERY RESULT" separator block,
    # then keep everything after.
    _SKIP_PREFIXES = ("[INFO]", "[WARN]", "[ERROR]", "#", "Querying", "Loading",
                      "CUSTOM QUERY MODE", "QUERY RESULT",
                      "Spec graph directory:", "Query:", "Mode:")
    answer_lines = []
    for line in raw_stdout.splitlines():
        stripped = line.rstrip()
        # Separator lines (=====, -----, etc.)
        if stripped and len(set(stripped)) == 1 and stripped[0] in "=-*~":
            if answer_lines:
                # A separator *after* we've started collecting = end of answer block
                # (unlikely but defensive); keep collecting
                answer_lines.append(stripped)
            # else: still in header — skip
            continue
        if stripped.startswith(_SKIP_PREFIXES):
            continue
        # Skip blank lines at the very start
        if not answer_lines and not stripped:
            continue
        answer_lines.append(stripped)

    answer = "\n".join(answer_lines).strip()
    if not answer:
        answer = raw_stdout.strip() or "[ERROR: empty response from spec-graph query]"

    # spec-graph query does not expose raw retrieved passages directly.
    # Use the answer itself as the single context passage — identical
    # fallback to query_and_build_dataset.py when context-only mode fails.
    retrieved_contexts = [answer] if answer and not answer.startswith("[ERROR") else []

    return {"answer": answer, "retrieved_contexts": retrieved_contexts}


# Agent ID written into .traces/ sub-directory when logfire tracing is active
_LOGFIRE_AGENT_ID = "lightrag_skill_agent"


def _init_logfire():
    """Initialize logfire / OTEL tracing for this process.

    Returns a 3-tuple ``(ok, tracer, set_ctx_fn, end_ctx_fn)``:
      * ``ok``          – False if initialization failed (caller should skip tracing)
      * ``tracer``      – opentelemetry Tracer instance
      * ``set_ctx_fn``  – ``set_conversation_context`` bound function
      * ``end_ctx_fn``  – ``end_conversation_span`` bound function
    """
    try:
        from opentelemetry import trace as otel_trace
        from app.modules.intelligence.tracing.logfire_tracer import (
            initialize_logfire_tracing,
            set_conversation_context,
            end_conversation_span,
        )
        ok = initialize_logfire_tracing()
        if not ok:
            print(
                "[WARN] logfire initialization returned False — trace files will not be written.",
                flush=True,
            )
        tracer = otel_trace.get_tracer("lightrag.skill.evaluation")
        return ok, tracer, set_conversation_context, end_conversation_span
    except Exception as exc:
        print(f"[WARN] Could not initialize logfire tracing: {exc}", flush=True)
        return False, None, None, None


def build_dataset(
    skill_dir: Path,
    working_dir: Path,
    dataset_path: Path,
    output_path: Path,
    mode: str,
    enable_logfire: bool = False,
) -> list[dict]:
    test_cases = _load_dataset(dataset_path)

    print(f"\n{'='*70}", flush=True)
    print("  LightRAG-SKILL QnA Dataset Builder", flush=True)
    print(f"{'='*70}", flush=True)
    print(f"  Skill dir  : {skill_dir}", flush=True)
    print(f"  Working dir: {working_dir}", flush=True)
    print(f"  Mode       : {mode}", flush=True)
    print(f"  Questions  : {len(test_cases)}", flush=True)
    print(f"  Dataset    : {dataset_path}", flush=True)
    print(f"  Logfire    : {'enabled — traces written to .traces/' if enable_logfire else 'disabled'}", flush=True)
    print(f"{'='*70}\n", flush=True)

    # ── logfire setup (once per run) ──────────────────────────────────────
    _lf_ok = False
    _lf_tracer = None
    _lf_set_ctx = None
    _lf_end_ctx = None
    if enable_logfire:
        _lf_ok, _lf_tracer, _lf_set_ctx, _lf_end_ctx = _init_logfire()

    start_total = time.time()
    results = []

    for i, case in enumerate(test_cases, 1):
        question = case.get("question", "").strip()
        ground_truth = case.get("ground_truth", "").strip()
        project_label = case.get("project", "")

        if not question:
            print(f"  [{i}/{len(test_cases)}] SKIP – empty question", flush=True)
            continue

        print(
            f"  [{i}/{len(test_cases)}] {question[:80]}{'...' if len(question) > 80 else ''}",
            flush=True,
        )
        t0 = time.time()

        # ── per-question logfire context ──────────────────────────────────
        conversation_id: str | None = None
        if _lf_ok and _lf_set_ctx is not None:
            conversation_id = str(uuid.uuid4())
            try:
                _lf_set_ctx(conversation_id, agent_id=_LOGFIRE_AGENT_ID)
            except Exception as exc:
                print(f"  [WARN] set_conversation_context failed: {exc}", flush=True)
                conversation_id = None

        result = _query_one(skill_dir, working_dir, question, mode)

        elapsed = time.time() - t0

        # ── write synthetic span so session-log slicer finds this query ───
        if conversation_id and _lf_tracer is not None:
            try:
                from opentelemetry import trace as _otel_trace
                _span = _lf_tracer.start_span("lightrag_query")
                _span.set_attribute("gen_ai.prompt", question)
                _span.set_attribute("gen_ai.completion", result.get("answer", ""))
                _span.set_attribute("conversation_id", conversation_id)
                _span.set_attribute("potpie.agent_id", _LOGFIRE_AGENT_ID)
                _span.end()
            except Exception as exc:
                print(f"  [WARN] logfire span creation failed: {exc}", flush=True)
            try:
                _lf_end_ctx(conversation_id)
            except Exception as exc:
                print(f"  [WARN] end_conversation_span failed: {exc}", flush=True)

        ctx_count = len(result["retrieved_contexts"])
        ans_preview = result["answer"][:80].replace("\n", " ")
        print(
            f"           → {elapsed:.1f}s  |  contexts={ctx_count}  |  answer: {ans_preview!r}",
            flush=True,
        )

        record: dict = {
            "question": question,
            "answer": result["answer"],
            "ground_truth": ground_truth,
            "retrieved_contexts": result["retrieved_contexts"],
            "project": project_label,
            "query_time_s": round(elapsed, 2),
        }
        if conversation_id:
            record["conversation_id"] = conversation_id

        results.append(record)

    total_time = time.time() - start_total
    print(f"\n  Done – {len(results)} records in {total_time:.1f}s", flush=True)

    # ── write output (same schema as query_and_build_dataset.py) ──────────
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": {
            "skill_dir": str(skill_dir),
            "working_dir": str(working_dir),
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

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Query the lightrag-apps SKILL graph for each question and build an eval JSON.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--skill-dir", "-s",
        default=str(_REPO_ROOT / ".kiro" / "skills" / "lightrag-apps"),
        help="Path to the lightrag-apps skill directory (contains pyproject.toml). "
             "Default: .kiro/skills/lightrag-apps",
    )
    p.add_argument(
        "--working-dir", "-w",
        default=str(_REPO_ROOT / "spec_graph_storage"),
        help="Path to the LightRAG on-disk graph directory built by spec-graph index. "
             "Default: spec_graph_storage/ under the repo root",
    )
    p.add_argument(
        "--dataset", "-d",
        default=str(_EVAL_DIR / "sample_dataset.json"),
        help="Path to the dataset JSON (default: sample_dataset.json next to this script)",
    )
    p.add_argument(
        "--output", "-o",
        default=str(_EVAL_DIR / "results" / "eval_dataset.json"),
        help="Output path for the built dataset JSON (default: results/eval_dataset.json)",
    )
    p.add_argument(
        "--mode", "-m",
        default="hybrid",
        choices=["local", "global", "hybrid", "mix", "naive"],
        help="LightRAG retrieval mode (default: hybrid)",
    )
    p.add_argument(
        "--logfire",
        action="store_true",
        default=False,
        help="Enable OTEL/logfire tracing. For each question a synthetic span is written "
             "to .traces/lightrag_skill_agent/<conversation_id>.jsonl and a "
             "'conversation_id' field is added to every output record so that "
             "evaluate_with_ragas.py can score AgentBehaviorCompliance. "
             "Requires LOGFIRE_TOKEN to be unset (file-exporter mode).",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()

    skill_dir   = Path(args.skill_dir).resolve()
    working_dir = Path(args.working_dir).resolve()
    dataset     = Path(args.dataset)
    output      = Path(args.output)

    if not skill_dir.exists():
        print(f"[ERROR] Skill directory not found: {skill_dir}", file=sys.stderr)
        sys.exit(1)
    if not working_dir.exists():
        print(
            f"[ERROR] LightRAG graph directory not found: {working_dir}\n"
            "  Run 'spec-graph index --repo <path>' first.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not dataset.exists():
        print(f"[ERROR] Dataset not found: {dataset}", file=sys.stderr)
        sys.exit(1)

    build_dataset(
        skill_dir=skill_dir,
        working_dir=working_dir,
        dataset_path=dataset,
        output_path=output,
        mode=args.mode,
        enable_logfire=args.logfire,
    )


if __name__ == "__main__":
    main()
