from __future__ import annotations

import os
from pathlib import Path

from c2.config import Settings

EMBEDDING_DIM = 384  # all-MiniLM-L6-v2


class EmbeddingEncoder:
    """Sentence-transformer encoder, loaded from a local folder only (FR9: no runtime downloads).

    Fetch the model once with ``python scripts/download_embedder.py``.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._model = None
        self.status = "not_loaded"
        self.error: str | None = None

    @property
    def ready(self) -> bool:
        return self._model is not None

    def load(self) -> None:
        path = Path(self.settings.embedding_model)
        if not (path / "modules.json").is_file():
            self.status = "missing"
            self.error = f"embedder not found at {path} (run scripts/download_embedder.py)"
            return
        try:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(str(path), device="cpu", local_files_only=True)
            self.status = "ok"
            self.error = None
        except Exception as exc:  # noqa: BLE001
            self.status = "error"
            self.error = str(exc)
            self._model = None

    def encode(self, text: str) -> list[float]:
        return self.encode_many([text])[0]

    def encode_many(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        if self._model is None:
            raise RuntimeError(self.error or "embedder not loaded")
        vectors = self._model.encode(
            texts, batch_size=batch_size, normalize_embeddings=True, show_progress_bar=False
        )
        return vectors.tolist()
