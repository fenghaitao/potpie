"""Query ingested LightRAG stores (same workspace layout as ``LightRAGIngestService``)."""

from __future__ import annotations

import json
import os
from typing import Any, Literal

import numpy as np

from app.core.config_provider import config_provider
from app.modules.parsing.knowledge_graph.code_embedding import get_embedding_model
from app.modules.parsing.lightrag_sync.custom_kg_builder import workspace_for_user_project
from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

QueryMode = Literal["local", "global", "hybrid", "mix", "naive", "bypass"]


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


async def _litellm_llm_model_func(
    prompt: str,
    system_prompt: str | None = None,
    history_messages: list | None = None,
    **kwargs: Any,
) -> str:
    """LLM adapter for LightRAG ``aquery`` (uses same env as Potpie chat/inference)."""
    kwargs.pop("hashing_kv", None)
    kwargs.pop("llm_instance", None)

    import litellm

    model = config_provider.get_lightrag_query_model()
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
    """Load LightRAG workspace from disk and run ``aquery``."""

    async def query(
        self,
        question: str,
        *,
        user_id: str,
        project_id: str,
        mode: QueryMode = "hybrid",
        only_need_context: bool = False,
    ) -> str:
        from lightrag import LightRAG, QueryParam
        from lightrag.utils import EmbeddingFunc

        working_dir = os.path.abspath(config_provider.get_lightrag_working_dir())
        workspace = workspace_for_user_project(user_id, project_id)
        embedding_dim = config_provider.get_lightrag_embedding_dim()
        embed_model_name = config_provider.get_lightrag_embedding_model()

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
            llm_model_name=config_provider.get_lightrag_query_model(),
            enable_llm_cache=True,
        )
        await rag.initialize_storages()
        param = QueryParam(mode=mode, only_need_context=only_need_context)
        return await rag.aquery(question, param=param)
