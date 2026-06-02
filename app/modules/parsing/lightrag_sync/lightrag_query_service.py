"""Query ingested LightRAG stores (same workspace layout as ``LightRAGIngestService``)."""

from __future__ import annotations

import atexit
import asyncio
import json
import os
import re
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


def _make_llm_func(
    temperature: float | None = None,
    extra_system_prompt: str | None = None,
):
    """Factory that returns a LightRAG-compatible async LLM function.

    Args:
        temperature: Fixed temperature to use.  ``None`` reads the
            ``LIGHTRAG_QUERY_TEMPERATURE`` environment variable (default 0.3).
        extra_system_prompt: Optional text appended to the system prompt before
            every call.  Use this to inject extraction guidance without mutating
            the global ``lightrag.prompt.PROMPTS`` dict.
    """
    async def _func(
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list | None = None,
        **kwargs: Any,
    ) -> str:
        kwargs.pop("hashing_kv", None)
        kwargs.pop("llm_instance", None)

        model = config_provider.get_lightrag_query_model()

        # Inject extra system prompt if provided
        effective_system = system_prompt
        if extra_system_prompt:
            effective_system = (
                (system_prompt + "\n\n" + extra_system_prompt)
                if system_prompt
                else extra_system_prompt
            )

        # copilot_cli/* models use the Copilot CLI SDK, not litellm.
        if model.startswith("copilot_cli/"):
            return await _copilot_complete(model, prompt, effective_system, history_messages)

        import litellm

        # Silently drop parameters unsupported by the target model
        # (e.g. temperature != 1 for gpt-5 family models).
        litellm.drop_params = True

        messages: list[dict[str, str]] = []
        if effective_system:
            messages.append({"role": "system", "content": effective_system})
        if history_messages:
            for m in history_messages:
                if not isinstance(m, dict):
                    continue
                role = m.get("role", "user")
                content = m.get("content", "")
                if role in ("system", "user", "assistant") and content:
                    messages.append({"role": role, "content": str(content)})
        messages.append({"role": "user", "content": prompt})

        _temp = (
            temperature
            if temperature is not None
            else float(os.getenv("LIGHTRAG_QUERY_TEMPERATURE", "0.3"))
        )
        completion_kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": _temp,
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

    return _func


# Default adapter used by the query service (respects LIGHTRAG_QUERY_TEMPERATURE)
_litellm_llm_model_func = _make_llm_func()


def _normalize_entity_name(name: str) -> str:
    """Aggressive name normalization for cheap pre-merge.

    Produces a canonical key that collapses common naming variants:
      * case differences       → ``USB_ctrl`` = ``USB_CTRL``
      * underscore/space/dash  → ``USB CTRL`` = ``USB-CTRL`` = ``USB_CTRL``
      * leading/trailing junk  → ``_USB_CTRL_`` = ``USB_CTRL``
      * multiple separators    → ``USB__CTRL`` = ``USB_CTRL``
      * digit-suffix stripping → ``FIFO`` (numeric suffixes kept; we only
        collapse repeated separators, not remove numbers).

    Intentionally does NOT stem or expand abbreviations — that's what the
    LLM step is for.
    """
    s = name.strip().upper()
    # Map any non-alphanumeric run to a single underscore
    s = re.sub(r"[^A-Z0-9]+", "_", s)
    s = s.strip("_")
    return s


def _merge_by_normalization(
    keys_only_a: list[str],
    keys_only_b: list[str],
) -> dict[str, str]:
    """Match A→B keys whose normalized forms are identical.

    Runs before any LLM call.  Handles the common cases where the LLM emits
    the same entity with trivial formatting differences across chunks.
    """
    norm_b: dict[str, str] = {}
    for b in keys_only_b:
        norm_b.setdefault(_normalize_entity_name(b), b)

    mapping: dict[str, str] = {}
    for a in keys_only_a:
        b = norm_b.get(_normalize_entity_name(a))
        if b is not None and b != a:
            mapping[a] = b
    return mapping


async def _llm_converge_keys(
    keys_only_a: list[str],
    keys_only_b: list[str],
    desc_a: dict[str, str] | None = None,
    desc_b: dict[str, str] | None = None,
    top_k: int = 5,
    batch_size: int = 60,
) -> dict[str, str]:
    """Identify semantically equivalent entity names across two knowledge graphs.

    Pipeline:
      1. **Normalization pre-merge** (no LLM): collapse trivial formatting
         differences (case, underscores vs dashes, etc.).
      2. **Embedding pre-filter**: for each remaining A-key, keep only the
         ``top_k`` most similar B-keys by cosine similarity of name+description
         embeddings.  This makes the problem scale to thousands of entities.
      3. **LLM judgment**: send batches of candidate pairs *with their
         descriptions* to the LLM for a high-confidence yes/no on equivalence.

    Args:
        keys_only_a: Entity names present in spec A but absent in spec B.
        keys_only_b: Entity names present in spec B but absent in spec A.
        desc_a: ``name → description`` map for spec A entities (optional but
            strongly recommended — descriptions are the single biggest signal).
        desc_b: ``name → description`` map for spec B entities.
        top_k: Candidate B-keys to consider per A-key during LLM judgment.
        batch_size: Max A-keys per LLM call (each with ``top_k`` candidates).

    Returns:
        Mapping of ``a_key`` → ``b_key`` for equivalent pairs.
    """
    # -----------------------------------------------------------------
    # Step 1: cheap normalization pre-merge
    # -----------------------------------------------------------------
    mapping: dict[str, str] = _merge_by_normalization(keys_only_a, keys_only_b)
    if mapping:
        logger.debug(f"Normalization pre-merge matched {len(mapping)} pair(s)")

    remaining_a = [k for k in keys_only_a if k not in mapping]
    used_b = set(mapping.values())
    remaining_b = [k for k in keys_only_b if k not in used_b]

    if not remaining_a or not remaining_b:
        return mapping

    desc_a = desc_a or {}
    desc_b = desc_b or {}

    # -----------------------------------------------------------------
    # Step 2: embedding-based candidate pre-filter
    # -----------------------------------------------------------------
    def _embed_input(name: str, desc_map: dict[str, str]) -> str:
        d = (desc_map.get(name) or "").strip().replace("\n", " ")
        if len(d) > 400:
            d = d[:400]
        return f"{name}: {d}" if d else name

    try:
        texts_a = [_embed_input(k, desc_a) for k in remaining_a]
        texts_b = [_embed_input(k, desc_b) for k in remaining_b]
        emb_a, emb_b = await asyncio.gather(
            _embed_texts(texts_a),
            _embed_texts(texts_b),
        )
        emb_a = np.asarray(emb_a, dtype=np.float32)
        emb_b = np.asarray(emb_b, dtype=np.float32)
        # Normalize for cosine similarity
        emb_a /= np.linalg.norm(emb_a, axis=1, keepdims=True) + 1e-9
        emb_b /= np.linalg.norm(emb_b, axis=1, keepdims=True) + 1e-9
        sim = emb_a @ emb_b.T  # (|A|, |B|)

        k = min(top_k, len(remaining_b))
        # For each A-key, indices of the top-k most similar B-keys
        top_idx = np.argpartition(-sim, kth=k - 1, axis=1)[:, :k]
        # Reorder so highest sim comes first within each row
        row_idx = np.arange(top_idx.shape[0])[:, None]
        top_idx = top_idx[
            row_idx,
            np.argsort(-sim[row_idx, top_idx], axis=1),
        ]

        candidates: list[tuple[str, list[str]]] = []
        for i, a_key in enumerate(remaining_a):
            b_keys = [remaining_b[j] for j in top_idx[i]]
            candidates.append((a_key, b_keys))
    except Exception as exc:
        logger.warning(
            f"Embedding pre-filter failed ({exc}); falling back to all-pairs"
        )
        candidates = [(a, remaining_b[: top_k * 3]) for a in remaining_a]

    # -----------------------------------------------------------------
    # Step 3: LLM judgment in batches
    # -----------------------------------------------------------------
    set_remaining_a = set(remaining_a)
    set_remaining_b = set(remaining_b)

    def _fmt_entry(name: str, desc_map: dict[str, str]) -> str:
        d = (desc_map.get(name) or "").strip().replace("\n", " ")
        if len(d) > 200:
            d = d[:200] + "…"
        return f'"{name}": {d}' if d else f'"{name}"'

    for batch_start in range(0, len(candidates), batch_size):
        batch = candidates[batch_start : batch_start + batch_size]
        prompt_parts = [
            "You are comparing two hardware IP specification knowledge graphs.",
            "For each Spec-A entity below, candidate Spec-B entities are listed.",
            "Decide which (if any) Spec-B candidate represents the SAME hardware",
            "entity as the Spec-A entity — same register, same signal, same block,",
            "same protocol interface.  Use the descriptions as the primary signal;",
            "names may differ by abbreviation, wording, or formatting.",
            "",
            "MATCH RULES:",
            "  • Only match if you are highly confident they refer to the same thing.",
            "  • DO NOT match entities that are merely related (e.g. parent/child,",
            "    'CLK' vs 'CLK_DIVIDER', 'TX_FIFO' vs 'RX_FIFO').",
            "  • If no candidate is a match, omit that A-key from the output.",
            "",
            "Entities to judge:",
        ]
        for a_key, b_keys in batch:
            prompt_parts.append(f"\nSpec-A — {_fmt_entry(a_key, desc_a)}")
            prompt_parts.append("Spec-B candidates:")
            for b in b_keys:
                prompt_parts.append(f"  • {_fmt_entry(b, desc_b)}")

        prompt_parts.append(
            "\nReturn ONLY a JSON object mapping matched Spec-A names to their "
            "Spec-B equivalents (omit unmatched A-keys).  No prose, no code fences."
        )
        prompt = "\n".join(prompt_parts)

        try:
            raw = await _litellm_llm_model_func(prompt)
            raw = raw.strip()
            if raw.startswith("```"):
                parts = raw.split("```")
                raw = parts[1] if len(parts) > 1 else raw
                if raw.startswith("json"):
                    raw = raw[4:]
            parsed = json.loads(raw.strip())
            if not isinstance(parsed, dict):
                continue
            for k_, v_ in parsed.items():
                if (
                    isinstance(k_, str) and isinstance(v_, str)
                    and k_ in set_remaining_a and v_ in set_remaining_b
                    and v_ not in mapping.values()
                    and k_ not in mapping
                ):
                    mapping[k_] = v_
        except Exception as exc:
            logger.warning(
                f"Key convergence LLM batch {batch_start // batch_size} failed: {exc}"
            )
            continue

    if mapping:
        logger.debug(
            f"Key convergence total: {len(mapping)} pair(s) "
            f"({len(_merge_by_normalization(keys_only_a, keys_only_b))} via "
            "normalization, rest via LLM)"
        )
    return mapping


async def _llm_filter_semantic_changes(
    pairs: list[tuple[str, str, str]],
    *,
    kind: str = "entity",
    batch_size: int = 30,
) -> set[str]:
    """Filter candidate "changed" items down to those with real semantic deltas.

    Two descriptions for the same entity/relationship can differ purely in
    wording (re-phrasing, reordered clauses, formatting, synonyms) without any
    actual change in hardware behaviour.  This helper asks the LLM to inspect
    each candidate pair and decide whether the change is *semantic* (different
    behaviour, different fields, different widths/values, different protocol,
    etc.) versus *cosmetic* (same meaning, different words).

    Args:
        pairs: Iterable of ``(key, desc_base, desc_new)`` tuples.  ``key`` is
            an opaque identifier returned in the result set when the change is
            judged semantic.
        kind: Human-readable noun used in the prompt ("entity" or
            "relationship").
        batch_size: Max pairs per LLM call.

    Returns:
        Set of ``key`` values whose descriptions represent a real semantic
        change.  On any LLM failure, the affected batch is conservatively
        treated as semantic (keys are kept) so we never silently drop a real
        change.
    """
    if not pairs:
        return set()

    # Trivially identical descriptions are obviously not semantic changes.
    nontrivial: list[tuple[str, str, str]] = [
        (k, a, b) for (k, a, b) in pairs if (a or "").strip() != (b or "").strip()
    ]
    if not nontrivial:
        return set()

    semantic_keys: set[str] = set()

    def _trim(s: str, limit: int = 600) -> str:
        s = (s or "").strip().replace("\n", " ")
        return s if len(s) <= limit else s[:limit] + "…"

    for batch_start in range(0, len(nontrivial), batch_size):
        batch = nontrivial[batch_start : batch_start + batch_size]
        # Use stable index labels so the LLM doesn't have to echo long keys.
        prompt_parts = [
            "You are comparing two hardware IP specification knowledge graphs.",
            f"For each {kind} below, two descriptions are given (Base vs New).",
            "Decide whether the change is SEMANTIC (different hardware",
            "behaviour, different register/field, different width or reset",
            "value, different protocol, different signal direction, added or",
            "removed functionality, etc.) or COSMETIC (same meaning, only",
            "wording, ordering, punctuation, casing or formatting differs).",
            "",
            "Be strict: when in doubt, prefer SEMANTIC.",
            "",
            f"{kind.capitalize()} pairs to judge:",
        ]
        for idx, (_key, da, db) in enumerate(batch):
            prompt_parts.append(f"\n[{idx}]")
            prompt_parts.append(f"  Base: {_trim(da)}")
            prompt_parts.append(f"  New:  {_trim(db)}")

        prompt_parts.append(
            "\nReturn ONLY a JSON array of the indices (integers) whose change "
            "is SEMANTIC.  No prose, no code fences."
        )
        prompt = "\n".join(prompt_parts)

        try:
            raw = (await _litellm_llm_model_func(prompt)).strip()
            if raw.startswith("```"):
                parts = raw.split("```")
                raw = parts[1] if len(parts) > 1 else raw
                if raw.startswith("json"):
                    raw = raw[4:]
            parsed = json.loads(raw.strip())
            if not isinstance(parsed, list):
                raise ValueError(f"expected JSON array, got {type(parsed).__name__}")
            kept = {int(i) for i in parsed if isinstance(i, (int, str))}
            for idx, (key, _da, _db) in enumerate(batch):
                if idx in kept:
                    semantic_keys.add(key)
        except Exception as exc:
            logger.warning(
                f"Semantic-change filter batch {batch_start // batch_size} "
                f"failed ({exc}); keeping all pairs in batch as semantic."
            )
            for key, _da, _db in batch:
                semantic_keys.add(key)

    return semantic_keys


_SUMMARIZE_PROMPT = '''---Role---
You are an expert SoC Architect and Digital Design Engineer.

---Task---
Provide a comprehensive technical summary of the Hardware IP described in the indexed specification graph.

---Instructions---
Please analyze the relationships and entity definitions in the graph to provide a structured overview consisting of the following three sections:

1. Architectural Construction: Describe the internal hierarchy, sub-modules, and the underlying logic structure. How is the IP physically or logically partitioned?
2. Core Functionalities: Detail the primary purpose of the IP, its modes of operation, and any specialized hardware accelerators or state machines it contains.
3. Interface Specification (I/O): Tabulate or list the primary interfaces. Include clock/reset signals, data buses (e.g., AXI, AHB, APB), and functional I/O. Identify the signaling protocols and width where specified in the graph.

---Output---
Use clear headings and bullet points. Ensure technical accuracy and highlight any dependencies between the sub-modules and the I/O.
'''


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
        summarize: bool = False,
    ) -> str:
        from lightrag import QueryParam

        effective_question = _SUMMARIZE_PROMPT if summarize else question
        rag = await self._get_or_create_rag(user_id, project_id)
        param = QueryParam(mode=mode, only_need_context=only_need_context)
        return await rag.aquery(effective_question, param=param)

    async def query_with_context(
        self,
        question: str,
        *,
        user_id: str,
        project_id: str,
        mode: QueryMode = "hybrid",
        summarize: bool = False,
    ) -> dict:
        """Run a query and return both the LightRAG context and the LLM answer.

        Performs two ``rag.aquery()`` calls:
        1. ``only_need_context=True``  — retrieves the raw knowledge-graph context
           (entities, relations, source chunks) without an LLM call.
        2. Normal query — uses the same context internally and calls the LLM for
           the answer (LightRAG may cache the embedding/retrieval internally).

        Returns:
            dict with keys ``question``, ``answer``, and ``context`` (raw string).
        """
        from lightrag import QueryParam

        effective_question = _SUMMARIZE_PROMPT if summarize else question
        rag = await self._get_or_create_rag(user_id, project_id)
        context = await rag.aquery(effective_question, param=QueryParam(mode=mode, only_need_context=True))
        answer = await rag.aquery(effective_question, param=QueryParam(mode=mode))
        return {"question": question, "answer": answer or "", "context": context or ""}

    async def diff(
        self,
        *,
        user_id: str,
        project_id_a: str,
        project_id_b: str,
        mode: QueryMode = "hybrid",
        summarize: bool = False,
    ) -> str:
        """Query two LightRAG workspaces and return an LLM-generated delta.

        Traverses both knowledge graphs directly, computes the structural delta
        via set operations, then asks the LLM to narrate the changes.

        Args:
            user_id: User ID shared by both workspaces.
            project_id_a: Potpie project UUID for the base (first) spec.
            project_id_b: Potpie project UUID for the new (second) spec.
            mode: LightRAG query mode.  Default ``hybrid``.
            summarize: When ``True`` (default) produce a high-level feature
                summary grouped under broad headings.  When ``False`` produce
                signal-level detail: exact register/field/signal names, bit
                widths, reset values, and precise behavioural differences.

        Returns:
            LLM-generated delta string comparing the two specs.
        """
        rag_a, rag_b = await asyncio.gather(
            self._get_or_create_rag(user_id, project_id_a),
            self._get_or_create_rag(user_id, project_id_b),
        )

        (nodes_a, edges_a), (nodes_b, edges_b) = await asyncio.gather(
            asyncio.gather(
                rag_a.chunk_entity_relation_graph.get_all_nodes(),
                rag_a.chunk_entity_relation_graph.get_all_edges(),
            ),
            asyncio.gather(
                rag_b.chunk_entity_relation_graph.get_all_nodes(),
                rag_b.chunk_entity_relation_graph.get_all_edges(),
            ),
        )

        # Build name → description maps (entity names are already uppercased by LightRAG)
        desc_a: dict[str, str] = {n["id"]: n.get("description", "") for n in nodes_a}
        desc_b: dict[str, str] = {n["id"]: n.get("description", "") for n in nodes_b}

        keys_a, keys_b = set(desc_a), set(desc_b)

        # --- LLM-based key convergence ---
        # Entity names that are semantically identical but textually different
        # (e.g. "USB_CTRL" vs "USB_CONTROLLER") would otherwise be counted as
        # spurious add/remove pairs.  Ask the LLM to find equivalent pairs among
        # the unmatched keys and remap desc_a to use the canonical names from
        # desc_b so that the subsequent set-difference logic treats them as the
        # same entity.
        _only_a = sorted(keys_a - keys_b)
        _only_b = sorted(keys_b - keys_a)
        _node_mapping: dict[str, str] = {}
        if _only_a and _only_b:
            _node_mapping = await _llm_converge_keys(
                _only_a, _only_b, desc_a=desc_a, desc_b=desc_b,
            )
            if _node_mapping:
                for a_key, b_key in _node_mapping.items():
                    # Remap desc_a: give the entry the canonical name from spec B
                    if a_key in desc_a and b_key not in desc_a:
                        desc_a[b_key] = desc_a.pop(a_key)
                keys_a = set(desc_a)

        removed_nodes = keys_a - keys_b
        added_nodes = keys_b - keys_a
        # Candidate changed nodes: descriptions differ textually.  Then ask
        # the LLM to drop pairs whose differences are merely cosmetic so we
        # don't report re-phrasings as real spec changes.
        candidate_changed_nodes = [
            k for k in keys_a & keys_b if desc_a[k] != desc_b[k]
        ]
        changed_nodes = await _llm_filter_semantic_changes(
            [(k, desc_a[k], desc_b[k]) for k in candidate_changed_nodes],
            kind="entity",
        )

        # Build (source, target) → description maps for edges
        def _edge_key(e: dict) -> tuple[str, str]:
            return (e.get("source", ""), e.get("target", ""))

        rel_a: dict[tuple[str, str], str] = {_edge_key(e): e.get("description", "") for e in edges_a}
        rel_b: dict[tuple[str, str], str] = {_edge_key(e): e.get("description", "") for e in edges_b}

        # Remap edge source/target names in rel_a to match the converged node names
        if _node_mapping:
            remapped_rel_a: dict[tuple[str, str], str] = {}
            for (s, t), desc in rel_a.items():
                new_s = _node_mapping.get(s, s)
                new_t = _node_mapping.get(t, t)
                remapped_rel_a[(new_s, new_t)] = desc
            rel_a = remapped_rel_a

        ekeys_a, ekeys_b = set(rel_a), set(rel_b)
        removed_edges = ekeys_a - ekeys_b
        added_edges = ekeys_b - ekeys_a
        # Same LLM-based semantic filter for relationships: drop edges whose
        # description change is only cosmetic.
        candidate_changed_edges = [
            k for k in ekeys_a & ekeys_b if rel_a[k] != rel_b[k]
        ]
        _changed_edge_keys = await _llm_filter_semantic_changes(
            [
                (f"{s}\x00{t}", rel_a[(s, t)], rel_b[(s, t)])
                for (s, t) in candidate_changed_edges
            ],
            kind="relationship",
        )
        changed_edges = {
            (s, t)
            for (s, t) in candidate_changed_edges
            if f"{s}\x00{t}" in _changed_edge_keys
        }

        # --- token-budget-aware chunking ---
        # Rough heuristic: 1 token ≈ 4 characters.
        # Leave headroom for the prompt wrapper (~300 tokens).
        max_chunk_tokens = 16000
        max_chunk_chars = max_chunk_tokens * 4

        # Build chunks directly while constructing the delta, so no large
        # intermediate section strings need to be split after the fact.
        chunks: list[str] = []
        _cur_parts: list[str] = []
        _cur_chars = 0

        def _flush_chunk() -> None:
            nonlocal _cur_parts, _cur_chars
            if _cur_parts:
                chunks.append("\n\n".join(_cur_parts))
                _cur_parts = []
                _cur_chars = 0

        def _add_section(header: str, items: list[str]) -> None:
            """Append *items* under *header* into chunks, splitting when needed.

            Each element of *items* is one logical bullet (may span multiple
            lines, e.g. the three-line changed-entity format).  Items are never
            broken across chunks.
            """
            nonlocal _cur_parts, _cur_chars
            header_len = len(header) + 1  # header + \n
            batch: list[str] = []
            batch_chars = header_len

            for item in items:
                item_chars = len(item) + 1  # +1 for \n separator between items
                if batch and batch_chars + item_chars > max_chunk_chars:
                    sub = header + "\n" + "\n".join(batch)
                    sub_sep = len(sub) + 2  # +2 for \n\n between parts
                    if _cur_parts and _cur_chars + sub_sep > max_chunk_chars:
                        _flush_chunk()
                    _cur_parts.append(sub)
                    _cur_chars += sub_sep
                    batch = [item]
                    batch_chars = header_len + item_chars
                else:
                    batch.append(item)
                    batch_chars += item_chars

            if batch:
                sub = header + "\n" + "\n".join(batch)
                sub_sep = len(sub) + 2
                if _cur_parts and _cur_chars + sub_sep > max_chunk_chars:
                    _flush_chunk()
                _cur_parts.append(sub)
                _cur_chars += sub_sep

        if removed_nodes:
            _add_section(
                "### Removed entities",
                [f"- **{n}**: {desc_a[n]}" for n in sorted(removed_nodes)],
            )
        if added_nodes:
            _add_section(
                "### Added entities",
                [f"- **{n}**: {desc_b[n]}" for n in sorted(added_nodes)],
            )
        if changed_nodes:
            _add_section(
                "### Changed entities",
                [
                    f"- **{n}**\n  - Base: {desc_a[n]}\n  - New:  {desc_b[n]}"
                    for n in sorted(changed_nodes)
                ],
            )
        if removed_edges:
            _add_section(
                "### Removed relationships",
                [f"- {s} → {t}: {rel_a[(s, t)]}" for s, t in sorted(removed_edges)],
            )
        if added_edges:
            _add_section(
                "### Added relationships",
                [f"- {s} → {t}: {rel_b[(s, t)]}" for s, t in sorted(added_edges)],
            )
        if changed_edges:
            _add_section(
                "### Changed relationships",
                [
                    f"- {s} → {t}\n  - Base: {rel_a[(s, t)]}\n  - New:  {rel_b[(s, t)]}"
                    for s, t in sorted(changed_edges)
                ],
            )
        _flush_chunk()

        if not chunks:
            return "No structural differences found between the two specifications."

        if summarize:
            _PARTIAL_PREFIX = (
                "You are a senior SoC architect reviewing a hardware IP specification change.\n"
                "Below is a partial structured delta (base → new) extracted from knowledge graphs.\n"
                "The delta contains up to three categories — process each category as follows:\n"
                "  • ### Added entities / ### Added relationships → list under 'New Features': "
                "describe what capability or interface was introduced and its purpose.\n"
                "  • ### Removed entities / ### Removed relationships → list under 'Removed Features': "
                "note what was deprecated or dropped and flag any potential breaking changes.\n"
                "  • ### Changed entities / ### Changed relationships → list under 'Modified Features': "
                "explain what changed at the feature level (e.g. register layout, protocol behaviour, "
                "interface contract) and why it matters; skip entries whose descriptions are identical.\n"
                "Group output under the headings 'New Features', 'Removed Features', 'Modified Features'. "
                "Add sub-headings 'Register/Field Changes', 'Interface Changes', or 'Behavioural Changes' "
                "inside 'Modified Features' when appropriate. Be concise.\n\n"
            )
            _MERGE_PREFIX = (
                "You are a senior SoC architect. "
                "The following are partial high-level summaries of changes between two hardware IP "
                "specification versions. "
                "Merge them into a single coherent feature-level summary organised under the headings "
                "'New Features', 'Removed Features', and 'Modified Features'. "
                "De-duplicate overlapping points; do not repeat information that is identical across parts. "
                "Preserve sub-headings (Register/Field Changes, Interface Changes, Behavioural Changes) "
                "inside 'Modified Features' where present.\n\n"
            )
        else:
            _PARTIAL_PREFIX = (
                "You are a senior digital design engineer performing a detailed hardware IP change review.\n"
                "Below is a partial structured delta (base → new) extracted from knowledge graphs.\n"
                "The delta contains up to three categories — apply the following analysis rules per category:\n"
                "  • ### Added entities / ### Added relationships → section 'Added': "
                "document all new register/field/signal names, bit widths, reset values, encodings, "
                "and protocol roles. Use tables where appropriate.\n"
                "  • ### Removed entities / ### Removed relationships → section 'Removed': "
                "list every removed register/field/signal with its last-known bit width, reset value, "
                "and encoding; note any protocol or timing impact of the removal.\n"
                "  • ### Changed entities / ### Changed relationships → section 'Changed': "
                "for each entry provide a side-by-side comparison (Base vs New) covering name, "
                "bit width, reset value, encoding, protocol timing, and behavioural differences. "
                "Use a table with columns 'Attribute | Base | New | Impact' where possible.\n"
                "Do not summarise or omit technical specifics. Preserve exact names and values.\n\n"
            )
            _MERGE_PREFIX = (
                "You are a senior digital design engineer. "
                "The following are partial micro architectural change reports for a hardware IP specification delta. "
                "Combine them into a single detailed technical report with three top-level sections: "
                "'Added', 'Removed', and 'Changed'. "
                "Within 'Changed', retain all side-by-side comparison tables (Base vs New). "
                "De-duplicate repeated entries but preserve every unique signal name, "
                "bit width, reset value, encoding, and behavioural detail.\n\n"
            )

        # Summarise all chunks concurrently
        partial_summaries: list[str] = list(
            await asyncio.gather(
                *[
                    _litellm_llm_model_func(prompt=_PARTIAL_PREFIX + chunk)
                    for chunk in chunks
                ]
            )
        )

        if len(partial_summaries) == 1:
            return partial_summaries[0]

        # Merge partial summaries into a final answer
        merge_body = "\n\n---\n\n".join(
            f"## Part {i + 1}\n{s}" for i, s in enumerate(partial_summaries)
        )
        return await _litellm_llm_model_func(prompt=_MERGE_PREFIX + merge_body)

