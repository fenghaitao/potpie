#!/usr/bin/env python3
"""
Step 4 of the LightRAG QnA evaluation pipeline.

Takes the *raw evaluation dataset* produced by ``query_and_build_dataset.py``
(JSON with question / answer / ground_truth / retrieved_contexts per record)
and runs RAGAS evaluation on it, producing:

  • results/ragas_results_<timestamp>.json   – full per-question metrics + summary
  • results/ragas_results_<timestamp>.csv    – spreadsheet-friendly flat view

RAGAS metrics used (same as the LightRAG upstream integration):
  1. Faithfulness       – is the answer grounded in the retrieved context?
  2. AnswerRelevancy    – does the answer address the question?
  3. ContextRecall      – did we retrieve all relevant information?
  4. ContextPrecision   – are retrieved passages clean (low noise)?

The RAGAS score column is the average of the four metrics.

LLM / Embeddings for RAGAS scoring are configured via env vars:
  EVAL_LLM_MODEL              (default: gpt-4o-mini)
  EVAL_LLM_BINDING_API_KEY    (falls back to OPENAI_API_KEY)
  EVAL_LLM_BINDING_HOST       (optional custom OpenAI-compatible endpoint)
  EVAL_EMBEDDING_MODEL        (default: text-embedding-3-large)
  EVAL_EMBEDDING_BINDING_API_KEY
  EVAL_EMBEDDING_BINDING_HOST

Usage:
    python evaluation/lightrag-qna-eval/evaluate_with_ragas.py \\
        --dataset evaluation/lightrag-qna-eval/results/eval_dataset.json \\
        --output  evaluation/lightrag-qna-eval/results

Score thresholds (per LightRAG reference):
    >= 0.80  ✅  Excellent
    >= 0.60  ⚠️  Good
    >= 0.40  ❌  Poor
    <  0.40  🔴  Critical
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

# Suppress known deprecation noise
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=UserWarning, message=".*token usage.*")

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

# ── RAGAS imports ─────────────────────────────────────────────────────────────
try:
    from datasets import Dataset
    from ragas import evaluate
    from ragas.run_config import RunConfig as RagasRunConfig
    # ragas < 0.4 and 0.4 compat metrics that accept llm=None
    # (ragas.metrics.collections requires InstructorLLM which is incompatible
    # with LangchainLLMWrapper; the legacy ragas.metrics._* classes work fine)
    import warnings as _w
    with _w.catch_warnings():
        _w.filterwarnings("ignore", category=DeprecationWarning)
        from ragas.metrics import (
            Faithfulness,
            AnswerRelevancy,
            ContextRecall,
            ContextPrecision,
        )
    from ragas.llms import LangchainLLMWrapper
    from ragas.llms.base import BaseRagasLLM
    from ragas.embeddings.base import LangchainEmbeddingsWrapper
    from langchain_core.outputs import LLMResult
    from langchain_core.outputs.chat_generation import ChatGeneration
    from langchain_core.messages import AIMessage
    RAGAS_AVAILABLE = True
except ImportError as _e:
    RAGAS_AVAILABLE = False
    _RAGAS_IMPORT_ERROR = str(_e)

# ── optional provider imports (loaded lazily in _build_ragas_llm_and_embeddings)
try:
    from langchain_openai import ChatOpenAI, OpenAIEmbeddings  # type: ignore[assignment]
    _LANGCHAIN_OPENAI_AVAILABLE = True
except ImportError:
    _LANGCHAIN_OPENAI_AVAILABLE = False


# ── CopilotRagasLLM ───────────────────────────────────────────────────────────
if RAGAS_AVAILABLE:
    from dataclasses import dataclass as _ragas_dc
    import threading as _threading

    @_ragas_dc
    class CopilotRagasLLM(BaseRagasLLM):  # type: ignore[misc]
        """RAGAS LLM backend that calls CopilotModel (pydantic-ai / GitHub Copilot
        CLI SDK) directly, bypassing LiteLLM entirely.

        CopilotModel uses asyncio streams tied to a specific event loop.  To
        avoid conflicts with RAGAS's own nest_asyncio-patched loop, all Copilot
        I/O runs on a **dedicated background thread / event loop**.  RAGAS's loop
        submits work there via ``run_coroutine_threadsafe`` and waits
        non-blockingly via ``run_in_executor``.
        """

        bare_model_name: str = "gpt-5-mini"

        def __post_init__(self) -> None:
            super().__post_init__()

            # Start a dedicated event loop in a background daemon thread.
            # All CopilotModel I/O (subprocess streams) will be bound to this loop.
            self._copilot_loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
            self._copilot_thread: _threading.Thread = _threading.Thread(
                target=self._copilot_loop.run_forever,
                daemon=True,
                name=f"copilot-ragas-{self.bare_model_name}",
            )
            self._copilot_thread.start()

            from app.modules.intelligence.provider.copilot_model import CopilotModel
            from pydantic_ai import Agent

            self._copilot_model: Any = CopilotModel(self.bare_model_name)
            self._agent: Any = Agent(
                self._copilot_model,
                system_prompt="You are a helpful AI assistant.",
            )

        # ── internal helper ────────────────────────────────────────────────
        async def _do_generate(self, prompt_text: str, n: int) -> "LLMResult":
            """Run actual Copilot inference – MUST be called from the Copilot loop."""
            generations = []
            for _ in range(n):
                result = await self._agent.run(prompt_text)
                text = str(result.output).strip()
                generations.append(
                    ChatGeneration(text=text, message=AIMessage(content=text))
                )
            return LLMResult(generations=[generations])

        # ── BaseRagasLLM interface ─────────────────────────────────────────
        async def agenerate_text(
            self,
            prompt: Any,
            n: int = 1,
            temperature: Any = 0.01,
            stop: Any = None,
            callbacks: Any = None,
        ) -> "LLMResult":
            """Called by RAGAS from its own (nest_asyncio-patched) event loop.

            Submits the coroutine to the dedicated Copilot loop and waits for the
            result via ``run_in_executor`` so RAGAS's loop stays unblocked.
            """
            prompt_text = (
                prompt.to_string() if hasattr(prompt, "to_string") else str(prompt)
            )
            fut = asyncio.run_coroutine_threadsafe(
                self._do_generate(prompt_text, n),
                self._copilot_loop,
            )
            ragas_loop = asyncio.get_running_loop()
            return await ragas_loop.run_in_executor(None, fut.result)

        def generate_text(
            self,
            prompt: Any,
            n: int = 1,
            temperature: float = 0.01,
            stop: Any = None,
            callbacks: Any = None,
        ) -> "LLMResult":
            """Sync fallback – not called by RAGAS 0.4 but required by the interface."""
            prompt_text = (
                prompt.to_string() if hasattr(prompt, "to_string") else str(prompt)
            )
            fut = asyncio.run_coroutine_threadsafe(
                self._do_generate(prompt_text, n),
                self._copilot_loop,
            )
            return fut.result()

        def is_finished(self, response: Any) -> bool:
            return True

        async def cleanup(self) -> None:
            """Stop the CopilotModel subprocess and the background event loop."""
            loop = getattr(self, "_copilot_loop", None)
            if loop is None or not loop.is_running():
                return

            async def _stop() -> None:
                model = getattr(self, "_copilot_model", None)
                if model is not None:
                    await model.cleanup()
                    self._copilot_model = None
                    self._agent = None

            fut = asyncio.run_coroutine_threadsafe(_stop(), loop)
            ragas_loop = asyncio.get_running_loop()
            await ragas_loop.run_in_executor(None, lambda: fut.result(timeout=15))
            loop.call_soon_threadsafe(loop.stop)
            thread = self._copilot_thread
            self._copilot_loop = None
            await ragas_loop.run_in_executor(None, lambda: thread.join(timeout=5))


# ── helpers ───────────────────────────────────────────────────────────────────

def _is_nan(v: Any) -> bool:
    return isinstance(v, float) and math.isnan(v)


def _safe_float(v: Any, default: float = float("nan")) -> float:
    """Convert *v* to float, returning *default* on None / NaN / conversion error.

    The default is intentionally ``float('nan')`` so that missing or
    indeterminate RAGAS metric values (e.g. ContextPrecision with no
    retrieved contexts) stay as NaN and are excluded from averages /
    ragas_score rather than silently pulling them toward 0.
    Pass ``default=0.0`` explicitly only when a concrete fallback is
    semantically correct for the call site.
    """
    if v is None or _is_nan(v):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _fmt_csv(v: Any) -> str:
    """Format a metric value for CSV output: NaN / None become "N/A." string."""
    val = _safe_float(v)  # None → nan (default), non-parseable → nan
    return "N/A." if _is_nan(val) else f"{val:.4f}"


def _fmt(v: float, width: int = 6) -> str:
    if _is_nan(v):
        return "N/A.".center(width)
    return f"{v:.4f}".rjust(width)


# ── config ────────────────────────────────────────────────────────────────────

def _build_ragas_llm_and_embeddings():
    """Build RAGAS LLM + Embeddings from env vars.

    Three paths are supported:
      1. OpenAI-compatible (requires an explicit API key):
           EVAL_LLM_BINDING_API_KEY or OPENAI_API_KEY must be set.
           Uses ChatOpenAI + OpenAIEmbeddings (from langchain-openai).
      2. copilot_cli/* (no API key, copilot_cli/ prefix in model name):
           Uses CopilotRagasLLM which wraps CopilotModel (pydantic-ai / GitHub
           Copilot CLI SDK) directly — no LiteLLM involved.
           Embeddings: local HuggingFace sentence-transformers model.
      3. Other LiteLLM models (no API key, non-copilot model):
           Uses ChatLiteLLM (from langchain-community) + sentence-transformers
           for embeddings (HuggingFaceEmbeddings with the model configured via
           LIGHTRAG_EMBEDDING_MODEL, defaulting to all-MiniLM-L6-v2).

    Returns a 6-tuple: (llm, embeddings, llm_model_name, emb_model_name, llm_base_url, backend_name)
    """
    api_key = os.getenv("EVAL_LLM_BINDING_API_KEY") or os.getenv("OPENAI_API_KEY")
    llm_model = (
        os.getenv("EVAL_LLM_MODEL")
        or os.getenv("CHAT_MODEL")
        or os.getenv("INFERENCE_MODEL")
        or "gpt-4o-mini"
    )
    llm_base_url = os.getenv("EVAL_LLM_BINDING_HOST")
    emb_model = os.getenv("EVAL_EMBEDDING_MODEL", "text-embedding-3-large")

    # ── path 2: copilot_cli/* → CopilotRagasLLM (SDK direct, no LiteLLM) ────
    if not api_key and llm_model.startswith("copilot_cli/"):
        try:
            from langchain_community.embeddings import HuggingFaceEmbeddings  # type: ignore[import]
        except ImportError:
            try:
                from langchain_huggingface import HuggingFaceEmbeddings  # type: ignore[import,no-redef]
            except ImportError as exc:
                raise ImportError(
                    "langchain-community or langchain-huggingface is required for "
                    "local embeddings when running without an API key.\n"
                    "Install with: uv pip install langchain-community"
                ) from exc

        bare_model = llm_model[len("copilot_cli/"):]
        local_emb_model = os.getenv("LIGHTRAG_EMBEDDING_MODEL", "all-MiniLM-L6-v2")
        if os.getenv("EVAL_EMBEDDING_MODEL"):
            local_emb_model = os.getenv("EVAL_EMBEDDING_MODEL", local_emb_model)
        emb_model = local_emb_model

        copilot_llm = CopilotRagasLLM(bare_model_name=bare_model)  # type: ignore[name-defined]
        # Faithfulness / ContextPrecision each make N sequential Copilot calls.
        # GitHub Copilot API latency per call can be 10-30 s, so the default
        # 180 s timeout is too tight.  Use 10 minutes per metric call.
        from ragas.run_config import RunConfig as _RunConfig
        copilot_llm.run_config = _RunConfig(timeout=600)
        embeddings = HuggingFaceEmbeddings(model_name=local_emb_model)
        try:
            wrapped_embeddings = LangchainEmbeddingsWrapper(embeddings=embeddings)
        except TypeError:
            wrapped_embeddings = embeddings

        return copilot_llm, wrapped_embeddings, llm_model, emb_model, llm_base_url, "Copilot SDK"

    if api_key:
        # ── path 1: OpenAI-compatible ────────────────────────────────────────
        if not _LANGCHAIN_OPENAI_AVAILABLE:
            raise ImportError(
                "langchain-openai is required for OpenAI-compatible RAGAS evaluation.\n"
                "Install with: uv pip install langchain-openai"
            )

        emb_api_key = (
            os.getenv("EVAL_EMBEDDING_BINDING_API_KEY")
            or api_key
        )
        emb_base_url = (
            os.getenv("EVAL_EMBEDDING_BINDING_HOST")
            or llm_base_url
        )

        llm_kwargs: dict[str, Any] = {
            "model": llm_model,
            "api_key": api_key,
            "max_retries": int(os.getenv("EVAL_LLM_MAX_RETRIES", "5")),
            "request_timeout": int(os.getenv("EVAL_LLM_TIMEOUT", "180")),
        }
        if llm_base_url:
            llm_kwargs["base_url"] = llm_base_url

        emb_kwargs: dict[str, Any] = {
            "model": emb_model,
            "api_key": emb_api_key,
        }
        if emb_base_url:
            emb_kwargs["base_url"] = emb_base_url

        base_llm = ChatOpenAI(**llm_kwargs)  # type: ignore[name-defined]
        embeddings = OpenAIEmbeddings(**emb_kwargs)  # type: ignore[name-defined]
        backend_name = "OpenAI-compatible"

    else:
        # ── path 3: LiteLLM (no API key, non-copilot_cli model) ──────────────
        try:
            from langchain_community.chat_models import ChatLiteLLM  # type: ignore[import]
        except ImportError as exc:
            raise ImportError(
                "langchain-community is required for LiteLLM-based RAGAS evaluation.\n"
                "Install with: uv pip install langchain-community"
            ) from exc

        try:
            from langchain_community.embeddings import HuggingFaceEmbeddings  # type: ignore[import]
        except ImportError:
            try:
                from langchain_huggingface import HuggingFaceEmbeddings  # type: ignore[import,no-redef]
            except ImportError as exc:
                raise ImportError(
                    "langchain-community or langchain-huggingface is required for "
                    "local embeddings when no API key is set.\n"
                    "Install with: uv pip install langchain-community"
                ) from exc

        llm_kwargs = {"model": llm_model}
        if llm_base_url:
            llm_kwargs["api_base"] = llm_base_url  # type: ignore[assignment]

        # Local sentence-transformers model for embeddings (no API key needed).
        local_emb_model = os.getenv("LIGHTRAG_EMBEDDING_MODEL", "all-MiniLM-L6-v2")
        if os.getenv("EVAL_EMBEDDING_MODEL"):
            local_emb_model = os.getenv("EVAL_EMBEDDING_MODEL", local_emb_model)
        emb_model = local_emb_model

        base_llm = ChatLiteLLM(**llm_kwargs)
        embeddings = HuggingFaceEmbeddings(model_name=local_emb_model)
        backend_name = "LiteLLM"

    try:
        wrapped_llm = LangchainLLMWrapper(langchain_llm=base_llm, bypass_n=True)
    except TypeError:
        wrapped_llm = LangchainLLMWrapper(langchain_llm=base_llm)

    try:
        wrapped_embeddings = LangchainEmbeddingsWrapper(embeddings=embeddings)
    except TypeError:
        wrapped_embeddings = embeddings

    return wrapped_llm, wrapped_embeddings, llm_model, emb_model, llm_base_url, backend_name


# ── evaluation ────────────────────────────────────────────────────────────────

def _evaluate_record(
    record: dict[str, Any],
    idx: int,
    total: int,
    eval_llm,
    eval_embeddings,
) -> dict[str, Any]:
    """Run RAGAS on a single record and return enriched result dict."""
    question = record.get("question", "")
    answer = record.get("answer", "")
    ground_truth = record.get("ground_truth", "")
    retrieved_contexts = record.get("retrieved_contexts", [])

    # RAGAS needs at least one context string
    if not retrieved_contexts:
        retrieved_contexts = [answer] if answer else ["(no context)"]

    print(f"  [{idx}/{total}] Evaluating: {question[:70]}{'...' if len(question)>70 else ''}", flush=True)
    t0 = time.time()

    # Build HuggingFace Dataset (legacy datasets API – works with ragas 0.3 & 0.4)
    try:
        # ragas >= 0.4 prefers EvaluationDataset / SingleTurnSample
        from ragas.dataset_schema import SingleTurnSample, EvaluationDataset

        samples = [
            SingleTurnSample(
                user_input=question,
                response=answer,
                reference=ground_truth,
                retrieved_contexts=retrieved_contexts,
            )
        ]
        eval_dataset = EvaluationDataset(samples=samples)
    except ImportError:
        # ragas < 0.4 fallback
        eval_dataset = Dataset.from_dict(
            {
                "question": [question],
                "answer": [answer],
                "contexts": [retrieved_contexts],
                "ground_truth": [ground_truth],
            }
        )

    try:
        # Use a longer per-metric timeout for CopilotRagasLLM: Faithfulness /
        # ContextPrecision make multiple sequential LLM calls and Copilot API
        # latency can be 15-30 s each.  The default 180 s is too tight.
        _metric_timeout = (
            600
            if RAGAS_AVAILABLE and isinstance(eval_llm, CopilotRagasLLM)  # type: ignore[name-defined]
            else 180
        )
        eval_result = evaluate(
            dataset=eval_dataset,
            metrics=[
                Faithfulness(llm=eval_llm),
                AnswerRelevancy(llm=eval_llm, embeddings=eval_embeddings),
                ContextRecall(llm=eval_llm),
                ContextPrecision(llm=eval_llm),
            ],
            run_config=RagasRunConfig(timeout=_metric_timeout),
            raise_exceptions=False,
            show_progress=False,
        )
        df = eval_result.to_pandas()
        row = df.iloc[0]

        metrics = {
            "faithfulness": _safe_float(row.get("faithfulness")),
            "answer_relevancy": _safe_float(row.get("answer_relevancy")),
            "context_recall": _safe_float(row.get("context_recall")),
            "context_precision": _safe_float(row.get("context_precision")),
        }
    except Exception as e:
        print(f"    [WARN] RAGAS evaluation failed: {e}", flush=True)
        metrics = {
            "faithfulness": float("nan"),
            "answer_relevancy": float("nan"),
            "context_recall": float("nan"),
            "context_precision": float("nan"),
        }

    # Compute RAGAS score = mean of non-NaN metrics
    valid = [v for v in metrics.values() if not _is_nan(v)]
    ragas_score = round(sum(valid) / len(valid), 4) if valid else float("nan")

    elapsed = time.time() - t0
    print(
        f"    → {elapsed:.1f}s | faith={_fmt(metrics['faithfulness'])} "
        f"rel={_fmt(metrics['answer_relevancy'])} "
        f"recall={_fmt(metrics['context_recall'])} "
        f"prec={_fmt(metrics['context_precision'])} "
        f"ragas={_fmt(ragas_score)}",
        flush=True,
    )

    return {
        "test_number": idx,
        "question": question,
        "answer": answer,
        "ground_truth": ground_truth,
        "project": record.get("project", ""),
        "retrieved_contexts_count": len(retrieved_contexts),
        "metrics": metrics,
        "ragas_score": ragas_score,
        "eval_time_s": round(elapsed, 2),
        "query_time_s": record.get("query_time_s"),
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }


def run_evaluation(
    dataset_path: Path,
    output_dir: Path,
) -> dict[str, Any]:
    if not RAGAS_AVAILABLE:
        print(f"[ERROR] RAGAS is not available: {_RAGAS_IMPORT_ERROR}", file=sys.stderr)
        sys.exit(1)

    # Load dataset
    with open(dataset_path) as f:
        payload = json.load(f)

    meta = payload.get("meta", {})
    records = payload.get("records", [])
    if not records:
        print("[ERROR] No records found in dataset.", file=sys.stderr)
        sys.exit(1)

    # Build eval LLM + embeddings
    eval_llm, eval_embeddings, llm_model, emb_model, llm_base_url, llm_backend_name = (
        _build_ragas_llm_and_embeddings()
    )

    print(f"\n{'='*70}", flush=True)
    print(f"  RAGAS Evaluation of LightRAG QnA", flush=True)
    print(f"{'='*70}", flush=True)
    print(f"  LLM model      : {llm_model}", flush=True)
    print(f"  Embed model    : {emb_model}", flush=True)
    print(f"  LLM backend    : {llm_backend_name}", flush=True)
    endpoint_label = llm_base_url or ("OpenAI official" if llm_backend_name == "OpenAI-compatible" else "N/A")
    print(f"  LLM endpoint   : {endpoint_label}", flush=True)
    print(f"  Records        : {len(records)}", flush=True)
    print(f"  Dataset        : {dataset_path}", flush=True)
    print(f"  Output dir     : {output_dir}", flush=True)
    print(f"{'='*70}\n", flush=True)

    start_total = time.time()
    results: list[dict[str, Any]] = []

    try:
        for i, record in enumerate(records, 1):
            result = _evaluate_record(record, i, len(records), eval_llm, eval_embeddings)
            results.append(result)
    finally:
        # Shut down Copilot CLI subprocess if we used CopilotRagasLLM
        if hasattr(eval_llm, "cleanup"):
            try:
                asyncio.run(eval_llm.cleanup())
            except Exception as _cleanup_exc:
                print(f"[WARN] LLM cleanup failed: {_cleanup_exc}", flush=True)

    total_time = time.time() - start_total

    # ── summary stats ─────────────────────────────────────────────────────
    valid_results = [r for r in results if not _is_nan(r["ragas_score"])]
    metric_keys = ["faithfulness", "answer_relevancy", "context_recall", "context_precision", "ragas_score"]

    averages: dict[str, float] = {}
    for mk in metric_keys:
        if mk == "ragas_score":
            vals = [r["ragas_score"] for r in valid_results if not _is_nan(r["ragas_score"])]
        else:
            vals = [r["metrics"][mk] for r in valid_results if not _is_nan(r["metrics"].get(mk, float("nan")))]
        averages[mk] = round(sum(vals) / len(vals), 4) if vals else float("nan")

    ragas_scores_valid = [r["ragas_score"] for r in valid_results if not _is_nan(r["ragas_score"])]

    summary = {
        "total_tests": len(results),
        "successful_tests": len(valid_results),
        "failed_tests": len(results) - len(valid_results),
        "success_rate": round(len(valid_results) / len(results) * 100, 2) if results else 0.0,
        "average_metrics": averages,
        "min_ragas_score": round(min(ragas_scores_valid), 4) if ragas_scores_valid else float("nan"),
        "max_ragas_score": round(max(ragas_scores_valid), 4) if ragas_scores_valid else float("nan"),
        "total_eval_time_s": round(total_time, 2),
    }

    # ── display table ─────────────────────────────────────────────────────
    W = 115
    print(f"\n{'='*W}", flush=True)
    print("  📊 EVALUATION RESULTS SUMMARY", flush=True)
    print(f"{'='*W}", flush=True)
    header = f"{'#':<4} | {'Question':<52} | {'Faith':>6} | {'AnswRel':>7} | {'CtxRec':>6} | {'CtxPrec':>7} | {'RAGAS':>6} | Status"
    print(header, flush=True)
    print("-" * W, flush=True)
    for r in results:
        q_trunc = (r["question"][:49] + "...") if len(r["question"]) > 52 else r["question"]
        m = r.get("metrics", {})
        if not _is_nan(r["ragas_score"]):
            row = (
                f"{r['test_number']:<4} | {q_trunc:<52} | "
                f"{_fmt(m.get('faithfulness', 0))} | "
                f"{_fmt(m.get('answer_relevancy', 0), 7)} | "
                f"{_fmt(m.get('context_recall', 0))} | "
                f"{_fmt(m.get('context_precision', 0), 7)} | "
                f"{_fmt(r['ragas_score'])} | ✓"
            )
        else:
            row = f"{r['test_number']:<4} | {q_trunc:<52} | {'N/A':>6} | {'N/A':>7} | {'N/A':>6} | {'N/A':>7} | {'N/A':>6} | ✗"
        print(row, flush=True)
    print(f"{'='*W}\n", flush=True)

    # ── benchmark summary ─────────────────────────────────────────────────
    print(f"{'='*70}", flush=True)
    print("  📈 BENCHMARK RESULTS (Average)", flush=True)
    print(f"{'='*70}", flush=True)
    print(f"  Average Faithfulness     : {_fmt(averages['faithfulness'])}", flush=True)
    print(f"  Average Answer Relevancy : {_fmt(averages['answer_relevancy'])}", flush=True)
    print(f"  Average Context Recall   : {_fmt(averages['context_recall'])}", flush=True)
    print(f"  Average Context Precision: {_fmt(averages['context_precision'])}", flush=True)
    print(f"  Average RAGAS Score      : {_fmt(averages['ragas_score'])}", flush=True)
    print(f"  {'-'*60}", flush=True)
    print(f"  Min RAGAS Score          : {_fmt(summary['min_ragas_score'])}", flush=True)
    print(f"  Max RAGAS Score          : {_fmt(summary['max_ragas_score'])}", flush=True)
    print(f"  Total Tests              : {summary['total_tests']}", flush=True)
    print(f"  Successful               : {summary['successful_tests']}", flush=True)
    print(f"  Success Rate             : {summary['success_rate']:.2f}%", flush=True)
    print(f"  Elapsed Time             : {total_time:.2f}s", flush=True)
    print(f"{'='*70}", flush=True)

    # ── save outputs ──────────────────────────────────────────────────────
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    json_out = output_dir / f"ragas_results_{ts}.json"
    full_output = {
        "meta": {
            **meta,
            "eval_llm_model": llm_model,
            "eval_embedding_model": emb_model,
            "evaluated_at": datetime.utcnow().isoformat() + "Z",
        },
        "summary": summary,
        "results": results,
    }
    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(full_output, f, indent=2, ensure_ascii=False, default=str)

    csv_out = output_dir / f"ragas_results_{ts}.csv"
    with open(csv_out, "w", newline="", encoding="utf-8") as f:
        fieldnames = [
            "test_number", "question", "project",
            "faithfulness", "answer_relevancy", "context_recall", "context_precision",
            "ragas_score", "retrieved_contexts_count", "eval_time_s", "status", "timestamp",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            m = r.get("metrics", {})
            status = "success" if not _is_nan(r["ragas_score"]) else "error"
            writer.writerow(
                {
                    "test_number": r["test_number"],
                    "question": r["question"],
                    "project": r.get("project", ""),
                    "faithfulness": _fmt_csv(m.get('faithfulness')),
                    "answer_relevancy": _fmt_csv(m.get('answer_relevancy')),
                    "context_recall": _fmt_csv(m.get('context_recall')),
                    "context_precision": _fmt_csv(m.get('context_precision')),
                    "ragas_score": _fmt_csv(r.get('ragas_score')),
                    "retrieved_contexts_count": r.get("retrieved_contexts_count", 0),
                    "eval_time_s": r.get("eval_time_s", ""),
                    "status": status,
                    "timestamp": r.get("timestamp", ""),
                }
            )

    print(f"\n  📁 Results saved:", flush=True)
    print(f"     JSON : {json_out}", flush=True)
    print(f"     CSV  : {csv_out}", flush=True)

    return full_output


# ── CLI ───────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Run RAGAS evaluation on a pre-built LightRAG QnA dataset.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument(
        "--dataset", "-d",
        default=str(_REPO_ROOT / "evaluation" / "lightrag-qna-eval" / "results" / "eval_dataset.json"),
        help="Path to eval_dataset.json produced by query_and_build_dataset.py",
    )
    p.add_argument(
        "--output", "-o",
        default=str(_REPO_ROOT / "evaluation" / "lightrag-qna-eval" / "results"),
        help="Output directory for ragas_results_*.json / .csv",
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"[ERROR] Dataset file not found: {dataset_path}", file=sys.stderr)
        print("  Run query_and_build_dataset.py first to generate it.", file=sys.stderr)
        sys.exit(1)
    run_evaluation(dataset_path, Path(args.output))


if __name__ == "__main__":
    main()
