"""Small, dependency-light metric helpers for calibration and evaluation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


def wilson_interval(successes: int, total: int, z: float = 1.959964) -> tuple[float, float]:
    """95% Wilson score interval for a proportion (robust at 0 and 1, small n)."""
    if total == 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Confusion:
    tp: int = 0
    fp: int = 0
    tn: int = 0
    fn: int = 0

    @classmethod
    def from_predictions(cls, labels: Sequence[int], preds: Sequence[int]) -> Confusion:
        c = cls()
        for y, p in zip(labels, preds, strict=False):
            if y == 1 and p == 1:
                c.tp += 1
            elif y == 0 and p == 1:
                c.fp += 1
            elif y == 0:
                c.tn += 1
            else:
                c.fn += 1
        return c

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0

    @property
    def fpr(self) -> float:
        return self.fp / (self.fp + self.tn) if self.fp + self.tn else 0.0

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p + r else 0.0

    def summary(self) -> dict:
        out = {"tp": self.tp, "fp": self.fp, "tn": self.tn, "fn": self.fn}
        if self.tp + self.fn:
            lo, hi = wilson_interval(self.tp, self.tp + self.fn)
            out.update(recall=round(self.recall, 4), recall_ci95=[round(lo, 4), round(hi, 4)])
        if self.fp + self.tn:
            lo, hi = wilson_interval(self.fp, self.fp + self.tn)
            out.update(fpr=round(self.fpr, 4), fpr_ci95=[round(lo, 4), round(hi, 4)])
        if self.tp + self.fn and self.fp + self.tn:
            out.update(precision=round(self.precision, 4), f1=round(self.f1, 4))
        return out


def mcnemar_exact(a_correct: Sequence[bool], b_correct: Sequence[bool]) -> dict:
    """Exact (binomial) McNemar test on paired correctness.

    b = A right and B wrong, c = A wrong and B right.
    """
    from scipy.stats import binomtest

    b = sum(1 for x, y in zip(a_correct, b_correct, strict=False) if x and not y)
    c = sum(1 for x, y in zip(a_correct, b_correct, strict=False) if not x and y)
    n = b + c
    p_value = 1.0 if n == 0 else float(binomtest(b, n, 0.5, alternative="two-sided").pvalue)
    return {"a_only_correct": b, "b_only_correct": c, "discordant": n, "p_value": p_value}
