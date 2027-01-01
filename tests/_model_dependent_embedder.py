"""Stub vectors that tell the embedding models apart, for tests of a model change.

The default stub (``_stub_model_backends`` in ``tests/conftest.py``) returns zero vectors for every model, so a test
could not see which model made a stored vector. :func:`use_model_dependent_embedder` replaces it for one test.
"""
from __future__ import annotations

import hashlib

import pytest

from archon_search.embedder import ModelEmbedder

_LOADED = object()


def model_vector(model_name: str, text: str, dim: int = 384) -> list[float]:
    """The stub vector of *text* under *model_name*: two of *dim* entries set, all exact in float32."""
    digest = hashlib.sha256(f"{model_name}\0{text}".encode()).digest()
    vector = [0.0] * dim
    vector[int.from_bytes(digest[:4]) % dim] = 1.0
    vector[int.from_bytes(digest[4:8]) % dim] += 0.5
    return vector


def use_model_dependent_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every ``ModelEmbedder`` return :func:`model_vector`."""

    def encode(self: ModelEmbedder, texts: list[str]) -> list[list[float]]:
        if texts:
            self._encoder = _LOADED  # type: ignore[assignment]
        return [model_vector(self.model_name, text, self._spec.dim) for text in texts]

    monkeypatch.setattr(ModelEmbedder, "encode", encode)
