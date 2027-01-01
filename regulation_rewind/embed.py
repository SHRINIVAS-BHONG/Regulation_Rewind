"""Turn text into vectors that are close together when the meaning is similar.

There is no fallback. If a model cannot be loaded the program stops, because search with
the wrong vectors looks healthy and returns nonsense.

The model is only read, never trained: there is no code here that could change it. It runs
in this program, so no text leaves the computer.
"""

from __future__ import annotations

import os
from functools import lru_cache

import numpy as np

MODEL = os.environ.get("STRATA_MODEL", "BAAI/bge-small-en-v1.5")
CACHE = os.environ.get("STRATA_MODEL_CACHE", "data/models")
# BGE models were trained to expect this in front of a query, but not in front of passages.
PREFIX = (
    "Represent this sentence for searching relevant passages: " if "bge-" in MODEL.lower() else ""
)


@lru_cache(maxsize=1)
def _model():
    import onnxruntime
    from fastembed import TextEmbedding

    onnxruntime.disable_telemetry_events()  # on by default on Windows
    return TextEmbedding(MODEL, cache_dir=CACHE)


def passages(texts: list[str]) -> np.ndarray:
    if not texts:
        return np.zeros((0, 384), dtype=np.float32)
    # Similar lengths together, so little work is wasted on padding.
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    vectors = np.zeros((len(texts), 384), dtype=np.float32)
    vectors[order] = np.stack(list(_model().embed([texts[i] for i in order], batch_size=32)))
    return vectors


def query(text: str) -> np.ndarray:
    return next(iter(_model().embed([PREFIX + text]))).astype(np.float32)


def is_word(word: str) -> bool:
    """Is this in the model's own list of about 30,000 common English words and word pieces?"""
    return _model().model.tokenizer.token_to_id(word.lower()) is not None
