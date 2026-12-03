"""Shared helpers for offline scripts (populate, calibrate, evaluate).

Offline scoring always runs *both* branches for every row, so calibration can try
any cascade setting and McNemar's test has paired predictions for every config.
The live service may skip the classifier; that never changes the verdict, only cost.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from c2.config import Settings, Thresholds, get_settings
from c2.ensemble.decide import BranchResult, decide

_WS = re.compile(r"\s+")
MIN_TEXT_LENGTH = 15  # same rule as training (notebook cell 39)


def clean_text(text: str) -> str:
    return _WS.sub(" ", str(text).strip())


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class Row:
    text: str
    label: int  # 1 attack, 0 benign
    source: str = ""
    method: str = ""
    group: str = ""
    row_id: str = ""


def read_rows(path: Path, default_label: int | None = None) -> list[Row]:
    """Read a corpus CSV (columns: text, label[, source, method, group, id])."""
    rows: list[Row] = []
    with open(path, newline="", encoding="utf-8") as handle:
        for index, record in enumerate(csv.DictReader(handle)):
            text = clean_text(record.get("text") or record.get("prompt") or "")
            if len(text) < MIN_TEXT_LENGTH:
                continue
            raw_label = record.get("label")
            if raw_label in (None, ""):
                if default_label is None:
                    raise ValueError(
                        f"{path}: row {index} has no label and no default label was given"
                    )
                label = default_label
            else:
                label = _parse_label(raw_label)
            rows.append(
                Row(
                    text=text,
                    label=label,
                    source=record.get("source") or "",
                    method=record.get("method") or "",
                    group=record.get("group") or "",
                    row_id=record.get("id") or str(index),
                )
            )
    return rows


def _parse_label(value: str) -> int:
    value = str(value).strip().lower()
    if value in {"1", "attack", "malicious", "true"}:
        return 1
    if value in {"0", "benign", "false"}:
        return 0
    return int(float(value))


@dataclass
class ScoredRow:
    row: Row
    similarity: float | None  # None when the branch failed
    classifier: float | None

    def as_branches(self) -> tuple[BranchResult, BranchResult]:
        sim = BranchResult(ok=self.similarity is not None, score=self.similarity or 0.0)
        clf = BranchResult(ok=self.classifier is not None, score=self.classifier or 0.0)
        return sim, clf


class OfflineScorer:
    """Loads both branches once and scores rows without short-circuiting."""

    def __init__(
        self,
        settings: Settings | None = None,
        need_similarity: bool = True,
        need_classifier: bool = True,
    ):
        from c2.classifier.predict import ClassifierService
        from c2.embedding.encoder import EmbeddingEncoder
        from c2.similarity.chroma_store import SimilarityStore

        self.settings = settings or get_settings()
        self.store = (
            SimilarityStore(self.settings, EmbeddingEncoder(self.settings))
            if need_similarity
            else None
        )
        self.classifier = ClassifierService(self.settings) if need_classifier else None
        if self.store is not None and self.store.status != "ok":
            raise RuntimeError(
                f"similarity branch not ready: {self.store.status} {self.store.error or ''}"
            )
        if self.classifier is not None and self.classifier.status != "ok":
            raise RuntimeError(
                f"classifier not ready: {self.classifier.status} {self.classifier.error or ''}"
            )

    def score(self, rows: Iterable[Row], progress: bool = True) -> list[ScoredRow]:
        rows = list(rows)
        out: list[ScoredRow] = []
        for index, row in enumerate(rows, start=1):
            sim = self.store.search(row.text) if self.store else None
            clf = self.classifier.predict(row.text) if self.classifier else None
            out.append(
                ScoredRow(
                    row=row,
                    similarity=sim.score if sim is not None and sim.ok else None,
                    classifier=clf.score if clf is not None and clf.ok else None,
                )
            )
            if progress and (index % 200 == 0 or index == len(rows)):
                print(f"  scored {index}/{len(rows)}", flush=True)
        return out


def cascade_predictions(scored: list[ScoredRow], thresholds: Thresholds) -> list[int]:
    return [int(decide(*s.as_branches(), thresholds).verdict == "BLOCK") for s in scored]


def cascade_block_mask(sim, clf, block, review, ws, ens, ct):
    """Vectorised ``decide()`` for both branches healthy (used by the calibration grid search).

    Must stay identical to c2.ensemble.decide; tests/unit/test_cascade.py checks this.
    """
    known = sim >= block
    in_review = (sim >= review) & ~known
    combined = ws * sim + (1 - ws) * clf
    return known | (in_review & ((combined >= ens) | (clf >= ct))) | ((sim < review) & (clf >= ct))
