"""Shared helpers for the evaluation tests: a synthetic query cache built through the mock
embedding endpoint. The vectors are deterministic noise: tests check harnesses, not quality."""

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import SecretStr

from app.rag.embeddings import GeminiEmbedder
from app.rag.index import IndexManifest
from evaluation.dataset import Dataset
from evaluation.query_cache import build_query_cache, write_query_cache

from .rag_support import GEMINI_KEY, FakeEmbeddings


def synthetic_cache(
    directory: Path,
    dataset: Dataset,
    manifest: IndexManifest,
    fake: FakeEmbeddings | None = None,
) -> Path:
    fake = fake or FakeEmbeddings()

    async def run() -> tuple[Any, np.ndarray]:
        async with fake.client() as client:
            embedder = GeminiEmbedder(
                api_key=SecretStr(GEMINI_KEY),
                model=manifest.model,
                dimensions=manifest.dimensions,
                client=client,
            )
            return await build_query_cache(dataset, embedder, manifest, timeout=5.0)

    cache_manifest, vectors = asyncio.run(run())
    write_query_cache(directory, cache_manifest, vectors)
    return directory
