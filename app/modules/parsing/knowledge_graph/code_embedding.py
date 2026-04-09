"""SentenceTransformer singleton for code/docstring embeddings.

Kept separate from ``inference_service`` so Neo4j graph RAG and similar paths
avoid importing LLM provider stacks (e.g. instructor → mistralai).
"""

from __future__ import annotations

import threading
from typing import List

from sentence_transformers import SentenceTransformer

from app.modules.utils.logger import setup_logger

logger = setup_logger(__name__)

_embedding_model: SentenceTransformer | None = None
_embedding_model_lock = threading.Lock()


def get_embedding_model() -> SentenceTransformer:
    """Thread-safe singleton SentenceTransformer (all-MiniLM-L6-v2, CPU)."""
    global _embedding_model
    if _embedding_model is not None:
        return _embedding_model
    with _embedding_model_lock:
        if _embedding_model is None:
            logger.info("Loading SentenceTransformer model (first time only)")
            _embedding_model = SentenceTransformer("all-MiniLM-L6-v2", device="cpu")
            logger.info("SentenceTransformer model loaded successfully")
    return _embedding_model


def encode_text(text: str) -> List[float]:
    """Encode a single string to the same vector format used for Neo4j indexes."""
    embedding = get_embedding_model().encode(text)
    return embedding.tolist()


def preload_embedding_model() -> bool:
    """
    Load and cache the embedding model in the current process.
    Returns True if loaded or already cached, False on error.
    """
    try:
        get_embedding_model()
        return True
    except Exception as e:
        logger.warning("Failed to preload embedding model: %s", e)
        return False
