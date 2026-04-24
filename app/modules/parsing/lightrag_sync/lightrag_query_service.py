"""Query ingested LightRAG stores (same workspace layout as ``LightRAGIngestService``)."""

from __future__ import annotations

import atexit
import asyncio
import json
import os
import weakref
from typing import Any, Literal

import numpy as np

from app.core.config_provider import config_provider
from app.modules.parsing.knowledge_graph.code_embedding import get_embedding_model
from app.modules.parsing.lightrag_sync.custom_kg_builder import workspace_for_user_project
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

QueryMode = Literal["local", "global", "hybrid", "mix", "naive", "bypass"]

# ---------------------------------------------------------------------------
# Module-level LightRAG instance cache  (workspace_key → LightRAG)
#
# Root cause of thread/task accumulation:
#   Every call to LightRAGQueryService.query() was creating a *new* LightRAG
#   instance and calling initialize_storages(), which spawns asyncio worker
#   tasks + a health-check task via the priority-queue decorator.  Those tasks
#   run forever because finalize_storages() / shutdown() was never called.
#   With 6 questions × 2 sub-queries each = 12 LightRAG instances, 12 separate
#   worker-sets piled up — exhausting OS thread budgets via run_in_executor
#   calls and Copilot CLI subprocess spawning.
#
# Fix: cache one LightRAG instance per workspace.  Workers start once and are
# reused across all queries.  finalize_storages() is called at process exit.
# ---------------------------------------------------------------------------
_rag_instance_cache: dict[str, Any] = {}  # workspace_key → LightRAG
# One Lock per event loop – avoids touching the private Lock._loop attribute.
_rag_cache_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def _get_cache_lock() -> asyncio.Lock:
    """Return (or create) the cache lock for the currently running event loop.

    Each event loop gets its own ``asyncio.Lock`` stored in a
    ``WeakKeyDictionary`` so the lock is automatically discarded when the loop
    is garbage-collected.  This avoids relying on the private ``Lock._loop``
    attribute which is not part of the stable asyncio public API.
    """
    loop = asyncio.get_running_loop()
    lock = _rag_cache_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _rag_cache_locks[loop] = lock
    return lock


def _atexit_finalize() -> None:
    """Best-effort finalize of all cached LightRAG instances and CopilotModel
    subprocesses at process exit."""
    try:
        loop = asyncio.new_event_loop()
        async def _finalize_all() -> None:
            for key, rag in list(_rag_instance_cache.items()):
                try:
                    await rag.finalize_storages()
                    logger.debug(f"LightRAG finalized workspace {key}")
                except Exception as exc:
                    logger.warning(f"LightRAG finalize failed for {key}: {exc}")
            # Stop every cached CopilotModel (kills the CLI subprocess tree)
            for name, model in list(_copilot_model_cache.items()):
                try:
                    await model.cleanup()
                    logger.debug(f"CopilotModel cleaned up for {name}")
                except Exception as exc:
                    logger.warning(f"CopilotModel cleanup failed for {name}: {exc}")
            _copilot_model_cache.clear()
        loop.run_until_complete(_finalize_all())
        loop.close()
    except Exception as exc:
        logger.warning(f"atexit finalize error: {exc}")


atexit.register(_atexit_finalize)


# ---------------------------------------------------------------------------
# Singleton CopilotModel (one process per model name, shared across all calls)
# ---------------------------------------------------------------------------
_copilot_model_cache: dict[str, Any] = {}  # bare_model_name → CopilotModel


def _get_copilot_model(bare_model: str) -> Any:
    if bare_model not in _copilot_model_cache:
        from app.modules.intelligence.provider.copilot_model import CopilotModel
        _copilot_model_cache[bare_model] = CopilotModel(bare_model)
    return _copilot_model_cache[bare_model]


def _llm_extra_headers() -> dict[str, str]:
    raw = os.getenv("LLM_EXTRA_HEADERS", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        logger.warning("LLM_EXTRA_HEADERS is not valid JSON; ignoring")
        return {}


async def _embed_texts(texts: list[str]) -> np.ndarray:
    model = get_embedding_model()

    def _encode() -> np.ndarray:
        return model.encode(list(texts), show_progress_bar=False)

    import asyncio

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _encode)


async def _copilot_complete(
    model_str: str,
    prompt: str,
    system_prompt: str | None,
    history_messages: list | None,
) -> str:
    """Use CopilotModel (pydantic-ai) for copilot_cli/* models.

    ``copilot_cli`` is a potpie-internal provider that routes through the
    local GitHub Copilot CLI SDK binary — not through litellm.  LightRAG
    calls the LLM adapter with a plain ``litellm.acompletion`` signature,
    so we bridge that here.

    Uses a module-level singleton CopilotModel so only one Copilot CLI
    subprocess is ever started, even when called from multiple places.
    """
    from pydantic_ai import Agent

    bare_model = model_str.split("/", 1)[1]
    copilot_model = _get_copilot_model(bare_model)
    agent: Agent[None, str] = Agent(
        copilot_model,
        system_prompt=system_prompt or "",
    )
    # Prepend history into the user message (LightRAG uses minimal history)
    user_parts: list[str] = []
    if history_messages:
        for m in history_messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "user")
            content = m.get("content", "")
            if content and role in ("user", "assistant"):
                user_parts.append(f"[{role}]: {content}")
    user_parts.append(prompt)

    result = await agent.run("\n".join(user_parts))
    return str(result.output).strip()


async def _litellm_llm_model_func(
    prompt: str,
    system_prompt: str | None = None,
    history_messages: list | None = None,
    **kwargs: Any,
) -> str:
    """LLM adapter for LightRAG ``aquery`` (uses same env as Potpie chat/inference)."""
    kwargs.pop("hashing_kv", None)
    kwargs.pop("llm_instance", None)

    model = config_provider.get_lightrag_query_model()

    # copilot_cli/* models use the Copilot CLI SDK, not litellm.
    if model.startswith("copilot_cli/"):
        return await _copilot_complete(model, prompt, system_prompt, history_messages)

    import litellm

    # Silently drop parameters unsupported by the target model (e.g.
    # temperature != 1 for gpt-5 family models).
    litellm.drop_params = True

    messages: list[dict[str, str]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    if history_messages:
        for m in history_messages:
            if not isinstance(m, dict):
                continue
            role = m.get("role", "user")
            content = m.get("content", "")
            if role in ("system", "user", "assistant") and content:
                messages.append({"role": role, "content": str(content)})
    messages.append({"role": "user", "content": prompt})

    temperature = float(os.getenv("LIGHTRAG_QUERY_TEMPERATURE", "0.3"))
    completion_kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    api_base = os.getenv("LLM_API_BASE")
    if api_base:
        completion_kwargs["api_base"] = api_base
    api_version = os.getenv("LLM_API_VERSION")
    if api_version:
        completion_kwargs["api_version"] = api_version
    headers = _llm_extra_headers()
    if headers:
        completion_kwargs["extra_headers"] = headers

    resp = await litellm.acompletion(**completion_kwargs)
    choice = resp.choices[0]
    msg = getattr(choice, "message", None)
    content = getattr(msg, "content", None) if msg is not None else None
    return (content or "").strip()


class LightRAGQueryService:
    """Load LightRAG workspace from disk and run ``aquery``.

    A single LightRAG instance (with its worker tasks) is cached per workspace
    for the lifetime of the process.  This avoids spawning new worker asyncio
    tasks on every query call, which previously caused unbounded task/thread
    accumulation.
    """

    async def _get_or_create_rag(
        self,
        user_id: str,
        project_id: str,
    ) -> Any:
        """Return the cached LightRAG instance for this workspace, creating it if needed."""
        from lightrag import LightRAG
        from lightrag.utils import EmbeddingFunc

        workspace = workspace_for_user_project(user_id, project_id)
        cache_key = workspace

        # Fast path – already initialised
        if cache_key in _rag_instance_cache:
            return _rag_instance_cache[cache_key]

        async with _get_cache_lock():
            # Double-checked locking
            if cache_key in _rag_instance_cache:
                return _rag_instance_cache[cache_key]

            working_dir = os.path.abspath(config_provider.get_lightrag_working_dir())
            embedding_dim = config_provider.get_lightrag_embedding_dim()
            embed_model_name = config_provider.get_lightrag_embedding_model()
            llm_model_name = config_provider.get_lightrag_query_model()

            # copilot_cli spawns an Electron/Node.js subprocess per CopilotClient.
            # Serialize calls to one worker to avoid concurrent subprocess exhaustion.
            llm_max_async = 1 if llm_model_name.startswith("copilot_cli/") else int(
                os.getenv("LIGHTRAG_LLM_MAX_ASYNC", "4")
            )

            async def embedding_func(texts: list[str]) -> np.ndarray:
                return await _embed_texts(texts)

            rag = LightRAG(
                working_dir=working_dir,
                workspace=workspace,
                llm_model_func=_litellm_llm_model_func,
                embedding_func=EmbeddingFunc(
                    embedding_dim=embedding_dim,
                    func=embedding_func,
                    max_token_size=8192,
                    model_name=embed_model_name,
                ),
                llm_model_name=llm_model_name,
                llm_model_max_async=llm_max_async,
                enable_llm_cache=True,
            )
            await rag.initialize_storages()
            _rag_instance_cache[cache_key] = rag
            logger.debug(f"LightRAG instance created and cached for workspace {cache_key}")
            return rag

    async def query(
        self,
        question: str,
        *,
        user_id: str,
        project_id: str,
        mode: QueryMode = "hybrid",
        only_need_context: bool = False,
    ) -> str:
        from lightrag import QueryParam

        rag = await self._get_or_create_rag(user_id, project_id)
        param = QueryParam(mode=mode, only_need_context=only_need_context)
        return await rag.aquery(question, param=param)

