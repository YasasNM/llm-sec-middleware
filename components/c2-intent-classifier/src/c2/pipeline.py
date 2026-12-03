"""Cascade order (BLUEPRINT §8, §12.3): similarity decides first, classifier when needed.

``overlap=True`` starts the classifier at the same time as the similarity search, so
latency is max(sim, clf) instead of sim + clf. The decision is identical either way:
a known attack ignores the classifier result (it is not even waited for).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol

from c2.config import Thresholds
from c2.ensemble.decide import BranchResult, Decision, decide, needs_classifier


class SimilarityBranch(Protocol):
    def search(self, prompt: str) -> BranchResult: ...


class ClassifierBranch(Protocol):
    def predict(self, prompt: str) -> BranchResult: ...


@dataclass
class CascadeResult:
    similarity: BranchResult
    classifier: BranchResult
    decision: Decision


def run_cascade(
    prompt: str,
    similarity_branch: SimilarityBranch,
    classifier_branch: ClassifierBranch,
    thresholds: Thresholds,
    always_run_classifier: bool = False,
    overlap: bool = False,
) -> CascadeResult:
    pending = _POOL.submit(_safe, classifier_branch.predict, prompt) if overlap else None
    similarity = _safe(similarity_branch.search, prompt)
    if always_run_classifier or needs_classifier(similarity, thresholds):
        classifier = pending.result() if pending else _safe(classifier_branch.predict, prompt)
    else:
        classifier = BranchResult.not_run()
    return CascadeResult(similarity, classifier, decide(similarity, classifier, thresholds))


# One worker: the classifier is CPU-bound and torch already uses several threads.
_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="c2-classifier")


def _safe(fn, prompt: str) -> BranchResult:
    """A branch must never raise into the request path; errors become a failed branch."""
    try:
        return fn(prompt)
    except Exception as exc:  # noqa: BLE001
        return BranchResult(ok=False, error=str(exc))
