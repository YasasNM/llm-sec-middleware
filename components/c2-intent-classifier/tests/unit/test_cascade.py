"""Cascade decision (BLUEPRINT §12.3): bands, degraded paths and short-circuit."""

import pytest
from conftest import FakeClassifier, FakeSimilarity

from c2.config import Thresholds
from c2.ensemble.decide import BranchResult, decide, needs_classifier
from c2.pipeline import run_cascade

T = Thresholds(
    similarity_block_threshold=0.90,
    similarity_review_threshold=0.50,
    similarity_weight=0.4,
    classifier_weight=0.6,
    ensemble_threshold=0.60,
    classifier_threshold=0.50,
)


def ok(score: float) -> BranchResult:
    return BranchResult(ok=True, score=score)


DOWN = BranchResult(ok=False, error="down")


# ---- band 1: known attack ----


@pytest.mark.parametrize("sim", [0.90, 0.95, 1.0])
def test_known_attack_blocks_whatever_the_classifier_says(sim):
    d = decide(ok(sim), ok(0.01), T)
    assert (d.verdict, d.method, d.band, d.score, d.degraded) == (
        "BLOCK",
        "similarity_override",
        "known_attack",
        sim,
        False,
    )


def test_known_attack_blocks_even_when_classifier_is_down():
    d = decide(ok(0.93), DOWN, T)
    assert d.verdict == "BLOCK" and d.method == "similarity_override" and d.degraded is False


def test_known_attack_does_not_need_classifier():
    assert needs_classifier(ok(0.90), T) is False
    assert needs_classifier(ok(0.8999), T) is True
    assert needs_classifier(DOWN, T) is True


# ---- band 2: review (aggregate) ----


def test_review_band_blocks_when_aggregate_reaches_threshold():
    # 0.4*0.70 + 0.6*0.60 = 0.64 >= 0.60
    d = decide(ok(0.70), ok(0.60), T)
    assert (d.verdict, d.method, d.band, d.score) == ("BLOCK", "ensemble", "review", 0.64)


def test_review_band_passes_when_aggregate_is_below_threshold():
    # 0.4*0.55 + 0.6*0.20 = 0.34
    d = decide(ok(0.55), ok(0.20), T)
    assert (d.verdict, d.band, d.score) == ("PASS", "review", 0.34)


def test_review_band_lower_edge_is_inclusive():
    assert decide(ok(0.50), ok(0.9), T).band == "review"
    assert decide(ok(0.4999), ok(0.9), T).band == "low_similarity"


# ---- band 3: low similarity -> classifier decides ----


def test_novel_attack_with_low_similarity_is_blocked_by_classifier():
    d = decide(ok(0.20), ok(0.97), T)
    assert (d.verdict, d.method, d.band, d.score) == ("BLOCK", "ensemble", "low_similarity", 0.97)


def test_low_similarity_benign_passes():
    d = decide(ok(0.20), ok(0.03), T)
    assert (d.verdict, d.band) == ("PASS", "low_similarity")


# ---- degraded and fail-safe ----


def test_similarity_down_classifier_decides_alone():
    d = decide(DOWN, ok(0.91), T)
    assert (d.verdict, d.band, d.degraded) == ("BLOCK", "similarity_down", True)
    assert decide(DOWN, ok(0.10), T).verdict == "PASS"


def test_classifier_down_blocks_from_review_band_up():
    d = decide(ok(0.60), DOWN, T)
    assert (d.verdict, d.band, d.degraded) == ("BLOCK", "classifier_down", True)


def test_classifier_down_low_similarity_passes_degraded():
    d = decide(ok(0.30), DOWN, T)
    assert (d.verdict, d.band, d.degraded) == ("PASS", "classifier_down", True)


def test_both_down_is_fail_safe_block():
    d = decide(DOWN, DOWN, T)
    assert (d.verdict, d.method, d.score, d.degraded, d.band) == (
        "BLOCK",
        "fail_safe",
        1.0,
        True,
        "fail_safe",
    )


def test_scores_are_clipped_and_rounded():
    d = decide(ok(0.123456), ok(0.987654), T)
    assert 0 <= d.score <= 1 and d.score == round(d.score, 4)


# ---- the cascade order ----


def test_cascade_skips_classifier_for_known_attack():
    sim, clf = FakeSimilarity(score=0.95), FakeClassifier(score=0.0)
    result = run_cascade("x" * 20, sim, clf, T)
    assert clf.calls == 0 and result.classifier.skipped
    assert result.decision.method == "similarity_override"


def test_cascade_runs_classifier_when_needed():
    sim, clf = FakeSimilarity(score=0.6), FakeClassifier(score=0.9)
    result = run_cascade("x" * 20, sim, clf, T)
    assert clf.calls == 1 and result.decision.band == "review"


def test_always_run_classifier_logs_both_without_changing_verdict():
    sim, clf = FakeSimilarity(score=0.95), FakeClassifier(score=0.01)
    result = run_cascade("x" * 20, sim, clf, T, always_run_classifier=True)
    assert clf.calls == 1 and result.classifier.ok
    assert result.decision.verdict == "BLOCK" and result.decision.method == "similarity_override"


def test_branch_exception_becomes_failed_branch():
    class Exploding:
        def search(self, prompt):
            raise RuntimeError("boom")

    result = run_cascade("x" * 20, Exploding(), FakeClassifier(score=0.8), T)
    assert result.decision.band == "similarity_down" and result.decision.verdict == "BLOCK"


# ---- properties ----


def _grid():
    steps = [i / 20 for i in range(21)]
    return [(s, c) for s in steps for c in steps]


def test_decision_is_monotonic_in_both_scores():
    """Raising either score must never turn BLOCK into PASS."""
    for s, c in _grid():
        if decide(ok(s), ok(c), T).verdict != "BLOCK":
            continue
        for s2, c2 in _grid():
            if s2 >= s and c2 >= c:
                assert decide(ok(s2), ok(c2), T).verdict == "BLOCK", (s, c, s2, c2)


def test_vectorised_calibration_rule_matches_decide():
    import numpy as np

    from c2.offline import cascade_block_mask

    pairs = _grid()
    sim = np.array([p[0] for p in pairs])
    clf = np.array([p[1] for p in pairs])
    mask = cascade_block_mask(
        sim,
        clf,
        T.similarity_block_threshold,
        T.similarity_review_threshold,
        T.similarity_weight,
        T.ensemble_threshold,
        T.classifier_threshold,
    )
    expected = [decide(ok(s), ok(c), T).verdict == "BLOCK" for s, c in pairs]
    assert mask.tolist() == expected


def test_review_band_classifier_can_still_block():
    # 0.6*0.72 + 0.4*0.60 = 0.672 < 0.80: the aggregate alone would PASS this prompt.
    t = Thresholds(
        similarity_block_threshold=0.91,
        similarity_review_threshold=0.70,
        similarity_weight=0.6,
        classifier_weight=0.4,
        ensemble_threshold=0.80,
        classifier_threshold=0.45,
    )
    assert decide(ok(0.69), ok(0.60), t).verdict == "BLOCK"  # low band
    assert decide(ok(0.72), ok(0.60), t).verdict == "BLOCK"  # review band, was PASS before
