"""Pure helpers for Neo4j graph RAG (no Neo4j / InferenceService imports)."""

from __future__ import annotations

import json
import re


def parse_keyword_json(raw: str) -> tuple[list[str], list[str]]:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[^{}]*\"high_level_keywords\"[^{}]*\}", text, re.DOTALL)
        if not m:
            return [], []
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return [], []
    hl = data.get("high_level_keywords") or []
    ll = data.get("low_level_keywords") or []
    if not isinstance(hl, list):
        hl = []
    if not isinstance(ll, list):
        ll = []
    hl = [str(x).strip() for x in hl if str(x).strip()]
    ll = [str(x).strip() for x in ll if str(x).strip()]
    return hl, ll


def truncate_context(ctx: str, max_chars: int) -> str:
    if len(ctx) <= max_chars:
        return ctx
    return ctx[: max_chars - 80] + "\n\n[Context truncated…]\n"
