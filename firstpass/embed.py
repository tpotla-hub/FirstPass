"""Local embeddings (sentence-transformers). Free: runs on this machine."""

from __future__ import annotations

from functools import lru_cache

import numpy as np

MODEL_NAME = "BAAI/bge-small-en-v1.5"
DIM = 384


@lru_cache(maxsize=2)
def get_model(name: str = MODEL_NAME):
    import torch
    from sentence_transformers import SentenceTransformer
    device = "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")
    return SentenceTransformer(name, device=device)


def embed_texts(texts: list[str], name: str = MODEL_NAME, batch_size: int = 32) -> np.ndarray:
    """L2-normalized embeddings (cosine similarity = dot product). Issue-to-issue
    similarity is symmetric, so no bge query instruction prefix is used."""
    return get_model(name).encode(texts, batch_size=batch_size, normalize_embeddings=True,
                                  convert_to_numpy=True, show_progress_bar=False)


def token_lengths(texts: list[str], name: str = MODEL_NAME) -> list[int]:
    tok = get_model(name).tokenizer
    return [len(ids) for ids in tok(texts, add_special_tokens=True, truncation=False)["input_ids"]]


def max_tokens(name: str = MODEL_NAME) -> int:
    return get_model(name).max_seq_length
