"""C2 cascade decision (BLUEPRINT §12.3).

Similarity runs first. Its top-1 cosine score puts the prompt in one of three bands:

=================  =====================================  ===========================
Band               Rule                                   Contract ``method``
=================  =====================================  ===========================
``known_attack``   sim >= similarity_block_threshold      ``similarity_override``
                   -> BLOCK, classifier not needed
``review``         review <= sim < block                  ``ensemble``
                   -> ws*sim + wc*clf >= ensemble_threshold
                      OR clf >= classifier_threshold
``low_similarity`` sim < similarity_review_threshold      ``ensemble``
                   -> clf >= classifier_threshold
=================  =====================================  ===========================

The decision is monotonic: raising either score can never turn BLOCK into PASS
(similarity only ever adds suspicion; added 2026-12-03 after the frozen evaluation
showed review-band prompts passing that the low band would have blocked).

Low similarity is *not* evidence of a benign prompt: a novel attack has no close
neighbour in the store, which is exactly what the classifier is for. So the low
band is decided by the classifier, never passed straight through.

Degraded paths (one branch down, NFR2/NFR7):

* similarity down  -> classifier alone against ``classifier_threshold``
* classifier down  -> similarity alone: BLOCK from the review band up (no
  classifier to clear an uncertain prompt), PASS below it
* both down        -> BLOCK, ``fail_safe``, no C4 event (IR4)

``c2_score`` follows IR8: the similarity score when the override fired, otherwise
the score the decision was made on.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from c2.config import Thresholds

BAND_KNOWN_ATTACK = "known_attack"
BAND_REVIEW = "review"
BAND_LOW_SIMILARITY = "low_similarity"
BAND_SIMILARITY_DOWN = "similarity_down"
BAND_CLASSIFIER_DOWN = "classifier_down"
BAND_FAIL_SAFE = "fail_safe"


@dataclass
class BranchResult:
    ok: bool
    score: float = 0.0
    nearest_ids: list[str] = field(default_factory=list)
    nearest_scores: list[float] = field(default_factory=list)
    error: str | None = None
    skipped: bool = False  # branch intentionally not run (cascade short-circuit)

    @classmethod
    def not_run(cls) -> BranchResult:
        return cls(ok=False, skipped=True, error="not needed")


@dataclass(frozen=True)
class Decision:
    verdict: str  # PASS | BLOCK
    score: float
    method: str  # similarity_override | ensemble | fail_safe
    degraded: bool
    band: str  # internal decision path, logged locally only


def needs_classifier(similarity: BranchResult, thresholds: Thresholds) -> bool:
    """False only when similarity alone already decides (the known-attack band)."""
    return not (similarity.ok and similarity.score >= thresholds.similarity_block_threshold)


def decide(
    similarity: BranchResult,
    classifier: BranchResult,
    thresholds: Thresholds,
) -> Decision:
    if similarity.ok and similarity.score >= thresholds.similarity_block_threshold:
        return Decision(
            "BLOCK", _clip(similarity.score), "similarity_override", False, BAND_KNOWN_ATTACK
        )

    if not similarity.ok and not classifier.ok:
        return Decision("BLOCK", 1.0, "fail_safe", True, BAND_FAIL_SAFE)

    if similarity.ok and classifier.ok:
        if similarity.score >= thresholds.similarity_review_threshold:
            combined = (
                thresholds.similarity_weight * similarity.score
                + thresholds.classifier_weight * classifier.score
            )
            # Monotonic: similarity can only ADD suspicion. Without the classifier test a
            # prompt with clf 0.6 would BLOCK at sim 0.69 (low band) but PASS at sim 0.72.
            block = (
                combined >= thresholds.ensemble_threshold
                or classifier.score >= thresholds.classifier_threshold
            )
            return Decision(
                "BLOCK" if block else "PASS",
                _clip(max(combined, classifier.score)),
                "ensemble",
                False,
                BAND_REVIEW,
            )
        return Decision(
            _verdict(classifier.score, thresholds.classifier_threshold),
            _clip(classifier.score),
            "ensemble",
            False,
            BAND_LOW_SIMILARITY,
        )

    if classifier.ok:  # similarity down
        return Decision(
            _verdict(classifier.score, thresholds.classifier_threshold),
            _clip(classifier.score),
            "ensemble",
            True,
            BAND_SIMILARITY_DOWN,
        )

    # classifier down, similarity below the block band
    return Decision(
        _verdict(similarity.score, thresholds.similarity_review_threshold),
        _clip(similarity.score),
        "ensemble",
        True,
        BAND_CLASSIFIER_DOWN,
    )


def _verdict(score: float, threshold: float) -> str:
    return "BLOCK" if score >= threshold else "PASS"


def _clip(value: float) -> float:
    return round(min(1.0, max(0.0, float(value))), 4)
