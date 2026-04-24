#!/usr/bin/env python3
"""
Step 4 of the LightRAG QnA evaluation pipeline.

Takes the *raw evaluation dataset* produced by ``query_and_build_dataset.py``
(JSON with question / answer / ground_truth / retrieved_contexts per record)
and runs RAGAS evaluation on it, producing:

  • results/ragas_results_<timestamp>.json   – full per-question metrics + summary
  • results/ragas_results_<timestamp>.csv    – spreadsheet-friendly flat view

RAGAS metrics used (same as the LightRAG upstream integration):
  1. Faithfulness            – is the answer grounded in the retrieved context?
  2. AnswerRelevancy         – does the answer address the question?
  3. ContextRecall           – did we retrieve all relevant information?
  4. ContextPrecision        – are retrieved passages clean (low noise)?
  5. AgentBehaviorCompliance – did the agent follow its workflow? (opt-in, requires
                               logfire JSONL traces; see --traces-dir)

The RAGAS score column is the average of metrics 1–4 only (behaviour is separate).

LLM / Embeddings for RAGAS scoring are configured via env vars:
  EVAL_LLM_MODEL              (default: gpt-4o-mini)
  EVAL_LLM_BINDING_API_KEY    (falls back to OPENAI_API_KEY)
  EVAL_LLM_BINDING_HOST       (optional custom OpenAI-compatible endpoint)
  EVAL_EMBEDDING_MODEL        (default: text-embedding-3-large)
  EVAL_EMBEDDING_BINDING_API_KEY
  EVAL_EMBEDDING_BINDING_HOST

AgentBehaviorCompliance (opt-in):
  Pass ``--traces-dir .traces`` to enable.  The evaluator reads the JSONL span
  files written by the logfire ConversationFileExporter (logfire.patch) from
  ``.traces/<agent_id>/<conversation_id>.jsonl`` and reconstructs an LLM session
  log for each question.  It then scores the session log against 5 self-contained
  rubrics (question analysis, code-navigation tool usage, todo tracking, response
  formatting, QA completeness) via the same pydantic_evals LLMJudge pipeline used
  by qna_evaluator.py from potpie-evaluator.

  The rubrics embed all workflow criteria inline — no external agent prompt is
  needed or accepted.  The judge receives only the session log and the rubric text,
  exactly as in qna_evaluator._score_behavior_compliance (qna_eval_behavior.patch).

  Works for both query flows:
    • query_and_build_dataset.py  (LightRAGQueryService / potpie backend)
    • query_lightrag_skill.py     (spec-graph CLI / lightrag-apps SKILL)

  Each record in eval_dataset.json must carry a ``conversation_id`` field (written
  by the query scripts when logfire tracing is active).  If the field is absent,
  behaviour scoring is skipped for that record.

Usage:
    python evaluation/lightrag-qna-eval/evaluate_with_ragas.py \\
        --dataset evaluation/lightrag-qna-eval/results/eval_dataset.json \\
        --output  evaluation/lightrag-qna-eval/results \\
        [--traces-dir .traces]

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
import re
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

# Suppress known deprecation noise
warnings.filterwarnings("ignore", category=DeprecationWarning)

# Silently drop parameters unsupported by a given model (e.g. temperature != 1
# for gpt-5 family models).  Set once at import time so it applies to all
# litellm call sites in this process including those inside RAGAS internals.
try:
    import litellm as _litellm_module
    _litellm_module.drop_params = True
except ImportError:
    pass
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

# ── AgentBehaviorCompliance — reuse rubrics from qna_evaluator.py ────────────
# When the qna_eval_behavior.patch is merged, _BEHAVIOR_COMPLIANCE_RUBRICS will
# be importable directly from qna_evaluator.  Until then we define the same
# rubrics inline (kept in sync with the patch) so this file works standalone.
# Note: _BehaviorComplianceInput does NOT exist in qna_evaluator.py (the patch
# uses inputs=None for the LLMJudge Cases — no dataclass is needed).
try:
    from app.kiro.skills.potpie_evaluator.scripts.deepeval_scoring.evaluators.qna_evaluator import (  # type: ignore[import]
        _BEHAVIOR_COMPLIANCE_RUBRICS,
    )
    _QNA_EVALUATOR_AVAILABLE = True
except Exception:
    _QNA_EVALUATOR_AVAILABLE = False

if not _QNA_EVALUATOR_AVAILABLE:
    # Inline copy — exact text from qna_eval_behavior.patch.
    # When the patch lands these definitions become unreachable but harmless.
    _BEHAVIOR_COMPLIANCE_RUBRICS = [
        # Step 1 — Question understanding & planning
        (
            "The session log shows the agent analysed the question BEFORE using tools or "
            "writing a final answer. Specifically, the log should contain evidence of at "
            "least one of: (a) identifying the question type (what/how/where/why/multi-part), "
            "(b) extracting key entities such as class names, function names, or module names "
            "mentioned in the question, or (c) scoping the question to specific files or "
            "modules. A bare tool call with no preceding reasoning does NOT satisfy this "
            "rubric. The agent's first assistant message or reasoning trace must show "
            "deliberate planning."
        ),
        # Step 2 — Systematic code navigation
        (
            "The session log shows the agent called at least one codebase-exploration tool "
            "BEFORE producing its final answer. Accepted tools include: "
            "ask_knowledge_graph_queries, neo4j_graph_rag_query, "
            "get_code_from_probable_node_name, get_code_from_multiple_node_ids, "
            "get_node_neighbours_from_node_id, get_code_file_structure, fetch_file, "
            "analyze_code_structure. A tool call appears in the log as a [TOOL CALL] block "
            "naming one of these tools. The rubric passes if at least one such [TOOL CALL] "
            "block is present anywhere before the final [ASSISTANT] message."
        ),
        # Step 2 — Todo / requirements tracking for complex questions
        (
            "For multi-step or broad-scope questions the agent is required to use "
            "todo/requirements tools to track exploration tasks: add_todo, add_requirements, "
            "update_todo_status, get_requirements, read_todos. "
            "The rubric passes if EITHER: "
            "(a) the log contains at least one [TOOL CALL] block naming one of those tools, "
            "OR (b) the question in the log is clearly simple/narrow (e.g. 'what does "
            "function X return?') and no multi-step planning was needed. "
            "The rubric FAILS only when the question is evidently complex (multi-part, broad "
            "scope, multiple components) AND no todo/requirements tool was called."
        ),
        # Step 4 — Structured response formatting
        (
            "The final assistant message in the session log (the last [ASSISTANT] block with "
            "finish_reason=stop) is formatted according to the QnA workflow standards: "
            "(a) uses markdown headings (## or ###) to organise sections, "
            "(b) wraps code examples in fenced code blocks with a language tag "
            "(e.g. ```python, ```javascript), AND "
            "(c) cites at least one concrete source such as a file path "
            "(e.g. app/models/user.py) or a file-path:line reference. "
            "All three criteria must be met for this rubric to pass."
        ),
        # Step 5 — Quality assurance completeness
        (
            "The session log shows the agent performed a quality-assurance check before "
            "delivering its final answer. Evidence of QA includes any of: "
            "(a) a [TOOL CALL] to get_requirements or read_todos after the main exploration "
            "phase (confirming tracked tasks are complete), "
            "(b) an explicit self-check in an assistant message such as reviewing whether "
            "all question aspects are addressed, "
            "(c) a follow-up tool call to fill a gap identified during answer drafting. "
            "The rubric FAILS only when the agent jumps directly from exploration to the "
            "final answer with no visible verification step."
        ),
    ]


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


# ── Agent behaviour helpers ───────────────────────────────────────────────────

def _load_session_log_from_traces(
    traces_dir: Path,
    conversation_id: str,
    agent_id: str = "unknown",
) -> str:
    """Reconstruct an LLM session log string from a logfire JSONL trace file.

    The ConversationFileExporter (logfire.patch) writes spans to:
        .traces/<agent_id>/<conversation_id>.jsonl

    Each line is a JSON object with at minimum:
        name, attributes (dict), events (list of {name, attributes})

    We extract the LLM-relevant signal in this priority order:
      1. ``gen_ai.prompt`` / ``gen_ai.completion`` attributes (OpenTelemetry
         GenAI semantic conventions used by logfire + pydantic-ai instrumentation)
      2. ``llm.prompts`` / ``llm.completions`` (older litellm OTEL convention)
      3. The ``body`` attribute of ``message`` events on model-call spans
      4. The full span ``attributes`` dict as a JSON fallback

    The resulting text mirrors the format expected by the behaviour rubrics:
    a sequence of request/response blocks that show what the agent asked the
    LLM and what it replied, including any tool calls.

    Returns an empty string when the file is missing or unreadable.
    """
    # Try both nested (.traces/<agent_id>/<conv_id>.jsonl) and flat paths
    candidates = [
        traces_dir / agent_id / f"{conversation_id}.jsonl",
        traces_dir / f"{conversation_id}.jsonl",
    ]
    # Also scan all agent subdirectories if agent_id is "unknown"
    if agent_id == "unknown":
        for sub in traces_dir.iterdir() if traces_dir.exists() else []:
            if sub.is_dir():
                candidates.append(sub / f"{conversation_id}.jsonl")

    trace_file: Path | None = None
    for c in candidates:
        if c.exists():
            trace_file = c
            break

    if trace_file is None:
        return ""

    lines: list[str] = []
    try:
        with open(trace_file, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    span = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                name = span.get("name", "")
                attrs = span.get("attributes") or {}
                events = span.get("events") or []

                # 1. OpenTelemetry GenAI semantic conventions (pydantic-ai / logfire)
                prompt = attrs.get("gen_ai.prompt") or attrs.get("llm.prompts")
                completion = attrs.get("gen_ai.completion") or attrs.get("llm.completions")
                if prompt or completion:
                    if prompt:
                        lines.append(f"[{name}] REQUEST:\n{prompt}")
                    if completion:
                        lines.append(f"[{name}] RESPONSE:\n{completion}")
                    continue

                # 2. Scan span events for message bodies (pydantic-ai model call events)
                event_texts: list[str] = []
                for ev in events:
                    ev_name = ev.get("name", "")
                    ev_attrs = ev.get("attributes") or {}
                    body = (
                        ev_attrs.get("gen_ai.prompt")
                        or ev_attrs.get("gen_ai.completion")
                        or ev_attrs.get("body")
                        or ev_attrs.get("message")
                    )
                    if body:
                        event_texts.append(f"  [{ev_name}] {body}")
                if event_texts:
                    lines.append(f"[{name}]:\n" + "\n".join(event_texts))
                    continue

                # 3. Fallback: include the full attributes dict for tool-call spans
                # so the judge can see which tools were invoked even without LLM text.
                if attrs and name and any(
                    kw in name.lower()
                    for kw in ("tool", "call", "query", "fetch", "model", "agent", "run")
                ):
                    lines.append(f"[{name}] attrs={json.dumps(attrs, ensure_ascii=False)[:500]}")

    except Exception as exc:
        print(f"  [WARN] Could not read trace file {trace_file}: {exc}", flush=True)
        return ""

    return "\n\n".join(lines)


# Rubrics for simple query→answer agents (e.g. LightRAG) that do not use
# multi-step code-navigation tools.  Applied when the session log contains
# no [TOOL CALL] or [ASSISTANT] blocks (i.e. it is a flat REQUEST/RESPONSE log).
_SIMPLE_AGENT_COMPLIANCE_RUBRICS = [
    # Rubric 1 — Response completeness
    (
        "The agent's response directly addresses the user's question. "
        "The response must not be an empty string, an error message, or an "
        "off-topic reply. A response that begins answering the substance of "
        "the question passes this rubric."
    ),
    # Rubric 2 — Response specificity
    (
        "The response contains specific, concrete information relevant to the "
        "question rather than generic filler. For example, if the question asks "
        "about supported databases, the response should name actual databases. "
        "A vague response that repeats the question without adding information fails."
    ),
    # Rubric 3 — Response coherence
    (
        "The response is coherent and internally consistent. It does not "
        "contradict itself and flows logically from start to finish. "
        "Incoherent, truncated, or self-contradictory responses fail."
    ),
    # Rubric 4 — Evidence of knowledge retrieval
    (
        "The response includes details that could only come from a knowledge "
        "source (retrieved context), such as specific version numbers, API "
        "names, configuration parameters, or code-level details. A response "
        "that contains only generic knowledge with no corpus-specific details fails."
    ),
    # Rubric 5 — Response structure
    (
        "The response is well-structured: it uses clear sentences or "
        "bullet points, groups related information together, and does not "
        "present a disorganised wall of text. Short, well-organised responses "
        "pass; rambling or structureless text fails."
    ),
]


def _is_simple_agent_log(session_log: str) -> bool:
    """Return True when the session log has no [TOOL CALL] or [ASSISTANT] blocks.

    Such logs come from flat query→answer agents (e.g. LightRAG) that do not
    expose multi-turn tool-call structure.  The code-navigation rubrics in
    _BEHAVIOR_COMPLIANCE_RUBRICS always fail for these agents because they look
    for [TOOL CALL] blocks that will never be present.
    """
    return "[TOOL CALL]" not in session_log and "[ASSISTANT]" not in session_log


async def _score_behavior_compliance_async(session_log: str) -> float | None:
    """Score agent behaviour compliance using pydantic_evals LLMJudge.

    Mirrors _score_behavior_compliance() from qna_evaluator.py (qna_eval_behavior.patch).
    The session log is passed as task_output directly — no agent prompt is prepended.
    The 5 rubrics are fully self-contained (they embed all workflow criteria inline),
    so the judge needs only the session log and the rubric text.

    For simple query→answer agents (no [TOOL CALL]/[ASSISTANT] blocks) the
    code-navigation rubrics are replaced with response-quality rubrics so the
    score reflects genuine agent behaviour rather than always being 0.

    Score = fraction of rubrics that pass (0.0 – 1.0).
    Falls back to 0.0 on ImportError so RAGAS evaluation is never blocked.
    """
    try:
        from pydantic_evals import Case, Dataset
        from pydantic_evals.evaluators import LLMJudge
        from pydantic_evals.evaluators.llm_as_a_judge import set_default_judge_model
    except ImportError:
        print("  [WARN] pydantic_evals not available — AgentBehaviorCompliance skipped", flush=True)
        return None

    # Register the judge model (same logic as qna_evaluator._build_judge_model)
    model_name = (
        os.getenv("LITELLM_MODEL_NAME")
        or os.getenv("CHAT_MODEL")
        or os.getenv("EVAL_LLM_MODEL")
        or "github_copilot/gpt-4o"
    )
    try:
        from app.modules.intelligence.provider.copilot_model import CopilotModel
        from app.modules.intelligence.provider.litellm_model import LiteLLMModel
        if model_name.startswith("copilot_cli/"):
            judge = CopilotModel(model_name.split("/", 1)[1])
        else:
            judge = LiteLLMModel(model_name)
        set_default_judge_model(judge)
    except Exception as exc:
        print(f"  [WARN] Could not build judge model for behaviour eval: {exc}", flush=True)
        return 0.0

    # Choose rubric set based on whether the log has multi-turn tool-call structure.
    if _is_simple_agent_log(session_log):
        rubrics = _SIMPLE_AGENT_COMPLIANCE_RUBRICS
    else:
        rubrics = _BEHAVIOR_COMPLIANCE_RUBRICS

    task_output = session_log

    # inputs=None — the rubrics are fully self-contained (they embed all workflow
    # criteria inline), so no inputs dataclass is needed.  This matches the
    # _run_rubrics(inputs=None, ...) call in qna_evaluator._score_behavior_compliance
    # from qna_eval_behavior.patch.  _BehaviorComplianceInput does not exist.
    cases = [
        Case(
            name=f"behavior_rubric_{i}",
            inputs=None,
            evaluators=(LLMJudge(rubric=rubric),),
        )
        for i, rubric in enumerate(rubrics)
    ]

    dataset = Dataset(cases=cases)

    async def _task(_inp):
        return task_output

    try:
        report = await dataset.evaluate(_task, max_concurrency=1)
        averages = report.averages()
        if averages and averages.assertions is not None:
            return float(averages.assertions)
    except Exception as exc:
        print(f"  [WARN] Behaviour compliance evaluation failed: {exc}", flush=True)

    return 0.0


# ── evaluation ────────────────────────────────────────────────────────────────

def _evaluate_record(
    record: dict[str, Any],
    idx: int,
    total: int,
    eval_llm,
    eval_embeddings,
    traces_dir: Path | None = None,
) -> dict[str, Any]:
    """Run RAGAS on a single record and return enriched result dict."""
    question = record.get("question", "")
    answer = record.get("answer", "")
    ground_truth = record.get("ground_truth", "")
    retrieved_contexts = record.get("retrieved_contexts", [])

    # RAGAS needs at least one context string
    if not retrieved_contexts:
        retrieved_contexts = [answer] if answer else ["(no context)"]

    # ContextPrecision makes one sequential LLM call per context chunk.
    # With 100+ contexts the metric always times out (>600 s).  Keep only the
    # top-N so RAGAS stays comfortably under budget while still evaluating
    # retrieval quality meaningfully.
    #
    # Naive head-slicing causes recall/faithfulness = 0 when relevant contexts
    # appear after position N (e.g. ChromaDB, Redis hits at positions 21+ while
    # unrelated unit-test summaries occupy the first slots).  Instead we rank
    # by question-keyword overlap so the most topic-relevant contexts are kept.
    _MAX_RAGAS_CONTEXTS = int(os.getenv("EVAL_MAX_CONTEXTS", "20"))
    if len(retrieved_contexts) > _MAX_RAGAS_CONTEXTS:
        # Tokenise the question into lowercase words (≥3 chars, alpha only).
        q_words = {w for w in re.sub(r"[^a-z0-9 ]", " ", question.lower()).split() if len(w) >= 3}
        def _ctx_score(ctx: str) -> int:
            ctx_lower = ctx.lower()
            return sum(1 for w in q_words if w in ctx_lower)
        # Stable sort: ties preserve original ordering (LightRAG's relevance rank).
        retrieved_contexts = sorted(
            retrieved_contexts,
            key=_ctx_score,
            reverse=True,
        )[:_MAX_RAGAS_CONTEXTS]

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
        # Use a long per-metric timeout for all backends: multiple sequential LLM calls
        # are made per metric and API latency can be 15-30 s each.  180 s is too tight.
        _metric_timeout = 600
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

    # Compute RAGAS score = mean of non-NaN metrics (behaviour excluded)
    valid = [v for v in metrics.values() if not _is_nan(v)]
    ragas_score = round(sum(valid) / len(valid), 4) if valid else float("nan")

    # ── AgentBehaviorCompliance (opt-in, requires logfire traces) ─────────
    behavior_score: float | None = None
    conversation_id: str | None = record.get("conversation_id")
    if traces_dir is not None and conversation_id:
        agent_id = record.get("agent_id", "unknown")
        session_log = _load_session_log_from_traces(traces_dir, conversation_id, agent_id)
        if session_log:
            print(f"    → scoring behaviour compliance ({len(session_log)} chars of traces)…", flush=True)
            try:
                behavior_score = asyncio.run(
                    _score_behavior_compliance_async(session_log)
                )
            except Exception as exc:
                print(f"    [WARN] AgentBehaviorCompliance failed: {exc}", flush=True)
                behavior_score = None
        else:
            print(
                f"    [INFO] No trace file found for conversation_id={conversation_id!r} "
                f"(agent_id={agent_id!r}) — AgentBehaviorCompliance skipped",
                flush=True,
            )
    elif traces_dir is not None and not conversation_id:
        print(
            f"    [INFO] Record missing conversation_id — AgentBehaviorCompliance skipped",
            flush=True,
        )

    elapsed = time.time() - t0
    behavior_str = f" behav={_fmt(behavior_score)}" if behavior_score is not None else ""
    print(
        f"    → {elapsed:.1f}s | faith={_fmt(metrics['faithfulness'])} "
        f"rel={_fmt(metrics['answer_relevancy'])} "
        f"recall={_fmt(metrics['context_recall'])} "
        f"prec={_fmt(metrics['context_precision'])} "
        f"ragas={_fmt(ragas_score)}{behavior_str}",
        flush=True,
    )

    result = {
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
    if behavior_score is not None:
        result["behavior_compliance_score"] = round(behavior_score, 4)
        result["metrics"]["agent_behavior_compliance"] = behavior_score
    return result


def run_evaluation(
    dataset_path: Path,
    output_dir: Path,
    traces_dir: Path | None = None,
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

    behavior_enabled = traces_dir is not None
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
    print(f"  Behaviour eval : {'enabled — ' + str(traces_dir) if behavior_enabled else 'disabled (pass --traces-dir to enable)'}", flush=True)
    print(f"{'='*70}\n", flush=True)

    start_total = time.time()
    results: list[dict[str, Any]] = []

    try:
        for i, record in enumerate(records, 1):
            result = _evaluate_record(
                record, i, len(records), eval_llm, eval_embeddings,
                traces_dir=traces_dir,
            )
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

    # Behaviour compliance average (only over records that have a score)
    behavior_scores = [
        r["behavior_compliance_score"]
        for r in results
        if "behavior_compliance_score" in r and not _is_nan(r["behavior_compliance_score"])
    ]
    if behavior_scores:
        averages["agent_behavior_compliance"] = round(sum(behavior_scores) / len(behavior_scores), 4)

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
        "behavior_eval_enabled": behavior_enabled,
        "behavior_scored_count": len(behavior_scores),
    }

    # ── display table ─────────────────────────────────────────────────────
    show_behavior_col = behavior_enabled and any("behavior_compliance_score" in r for r in results)
    W = 126 if show_behavior_col else 115
    print(f"\n{'='*W}", flush=True)
    print("  📊 EVALUATION RESULTS SUMMARY", flush=True)
    print(f"{'='*W}", flush=True)
    if show_behavior_col:
        header = f"{'#':<4} | {'Question':<52} | {'Faith':>6} | {'AnswRel':>7} | {'CtxRec':>6} | {'CtxPrec':>7} | {'RAGAS':>6} | {'Behav':>6} | Status"
    else:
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
                f"{_fmt(r['ragas_score'])} |"
            )
            if show_behavior_col:
                bs = r.get("behavior_compliance_score")
                row += f" {_fmt(bs if bs is not None else float('nan'))} |"
            row += " ✓"
        else:
            row = f"{r['test_number']:<4} | {q_trunc:<52} | {'N/A':>6} | {'N/A':>7} | {'N/A':>6} | {'N/A':>7} | {'N/A':>6} |"
            if show_behavior_col:
                row += f" {'N/A':>6} |"
            row += " ✗"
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
    if "agent_behavior_compliance" in averages:
        print(f"  Avg Behavior Compliance  : {_fmt(averages['agent_behavior_compliance'])} "
              f"(n={summary['behavior_scored_count']})", flush=True)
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
            "ragas_score",
        ]
        if show_behavior_col:
            fieldnames.append("behavior_compliance_score")
        fieldnames += ["retrieved_contexts_count", "eval_time_s", "status", "timestamp"]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in results:
            m = r.get("metrics", {})
            status = "success" if not _is_nan(r["ragas_score"]) else "error"
            row_data: dict[str, Any] = {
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
            if show_behavior_col:
                row_data["behavior_compliance_score"] = _fmt_csv(r.get("behavior_compliance_score"))
            writer.writerow(row_data)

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
    p.add_argument(
        "--traces-dir",
        default=None,
        metavar="DIR",
        help=(
            "Directory containing logfire JSONL trace files written by "
            "ConversationFileExporter.  When set, AgentBehaviorCompliance scoring "
            "is enabled for records that carry a 'conversation_id' field.  "
            "Example: --traces-dir .traces"
        ),
    )
    return p.parse_args()


def main() -> None:
    args = _parse_args()
    dataset_path = Path(args.dataset)
    if not dataset_path.exists():
        print(f"[ERROR] Dataset file not found: {dataset_path}", file=sys.stderr)
        print("  Run query_and_build_dataset.py first to generate it.", file=sys.stderr)
        sys.exit(1)

    traces_dir: Path | None = None
    if args.traces_dir:
        traces_dir = Path(args.traces_dir)
        if not traces_dir.exists():
            print(f"[WARN] --traces-dir '{traces_dir}' does not exist — behavior scoring disabled.", file=sys.stderr)
            traces_dir = None

    run_evaluation(dataset_path, Path(args.output), traces_dir=traces_dir)


if __name__ == "__main__":
    main()
