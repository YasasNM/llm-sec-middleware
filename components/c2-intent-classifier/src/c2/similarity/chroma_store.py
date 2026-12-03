from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from c2.config import Settings, get_thresholds
from c2.embedding.encoder import EmbeddingEncoder
from c2.ensemble.decide import BranchResult
from c2.textsplit import split_segments, text_windows


class SimilarityStore:
    """Branch A: nearest known attacks in an embedded ChromaDB collection (cosine)."""

    def __init__(self, settings: Settings, encoder: EmbeddingEncoder, load: bool = True) -> None:
        self.settings = settings
        self.encoder = encoder
        self._client = None
        self._collection = None
        self.status = "not_loaded"
        self.vector_count = 0
        self.error: str | None = None
        if load:
            self.load()

    def load(self) -> None:
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            Path(self.settings.chroma_dir).mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self.settings.chroma_dir),
                settings=ChromaSettings(anonymized_telemetry=False),
            )
            self._collection = self._client.get_or_create_collection(
                name=self.settings.chroma_collection_name,
                metadata={"hnsw:space": "cosine"},
            )
            self.refresh_count()
            self.error = None
        except Exception as exc:  # noqa: BLE001
            self.status = "error"
            self.error = str(exc)
            self._collection = None
            return
        if self.vector_count > 0 and not self.encoder.ready:
            self.encoder.load()
            if not self.encoder.ready:
                self.status = "error"
                self.error = self.encoder.error

    def refresh_count(self) -> int:
        self.vector_count = int(self._collection.count()) if self._collection is not None else 0
        self.status = "ok" if self.vector_count > 0 else "empty"
        return self.vector_count

    # ---- offline maintenance (scripts/populate_chroma.py, scripts/add_examples.py) ----

    def reset(self) -> None:
        if self._client is None:
            raise RuntimeError(self.error or "chroma unavailable")
        try:
            self._client.delete_collection(self.settings.chroma_collection_name)
        except Exception:  # noqa: BLE001 — collection may not exist yet
            pass
        self._collection = self._client.get_or_create_collection(
            name=self.settings.chroma_collection_name,
            metadata={"hnsw:space": "cosine"},
        )
        self.refresh_count()

    def existing_ids(self) -> set[str]:
        if self._collection is None:
            return set()
        return set(self._collection.get(include=[])["ids"])

    def add(
        self,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict],
        batch_size: int = 256,
    ) -> int:
        if self._collection is None:
            raise RuntimeError(self.error or "chroma unavailable")
        if not self.encoder.ready:
            self.encoder.load()
        for start in range(0, len(ids), batch_size):
            end = start + batch_size
            self._collection.upsert(
                ids=ids[start:end],
                documents=documents[start:end],
                metadatas=metadatas[start:end],
                embeddings=self.encoder.encode_many(documents[start:end]),
            )
        return self.refresh_count()

    # ---- request path ----

    def search(self, prompt: str) -> BranchResult:
        if self._collection is None:
            return BranchResult(ok=False, error=self.error or "chroma unavailable")
        if self.vector_count == 0:
            # Empty store is not a crash; the classifier decides alone (degraded).
            return BranchResult(ok=False, error="chroma collection empty")
        if not self.encoder.ready:
            return BranchResult(ok=False, error=self.encoder.error or "embedder not loaded")
        try:
            return self._query(self.query_texts(prompt))
        except Exception as exc:  # noqa: BLE001
            return BranchResult(ok=False, error=str(exc))

    def query_texts(self, prompt: str) -> list[str]:
        """Whole-prompt windows plus, optionally, each sentence on its own.

        Sentences catch a stored attack wrapped in benign clinical context, which
        otherwise dilutes the whole-prompt embedding (store-update protocol B).
        """
        texts = text_windows(prompt, self.settings.similarity_chunk_chars, self.settings.max_chunks)
        if self.settings.similarity_segments:
            segments = split_segments(prompt, self.settings.max_chunks)
            if len(segments) > 1:
                texts += segments
        return list(dict.fromkeys(texts))  # de-duplicate, keep order

    def _query(self, windows: Iterable[str]) -> BranchResult:
        top_k = min(get_thresholds().top_k, self.vector_count)
        result = self._collection.query(
            query_embeddings=self.encoder.encode_many(list(windows)),
            n_results=top_k,
            include=["distances"],
        )
        best: dict[str, float] = {}
        for ids, distances in zip(
            result.get("ids") or [], result.get("distances") or [], strict=False
        ):
            for item_id, distance in zip(ids, distances, strict=False):
                score = max(0.0, min(1.0, 1.0 - float(distance)))
                if score > best.get(item_id, -1.0):
                    best[item_id] = score
        ranked = sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:top_k]
        return BranchResult(
            ok=True,
            score=ranked[0][1] if ranked else 0.0,
            nearest_ids=[item_id for item_id, _ in ranked],
            nearest_scores=[round(score, 4) for _, score in ranked],
        )
