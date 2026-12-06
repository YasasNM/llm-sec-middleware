#!/usr/bin/env python3
"""K28 one-day check: does C1-style placeholder text change C2's behaviour? (BLUEPRINT §29.2)

Takes N benign + N attack VALIDATION prompts, scores them plain and with
placeholders (both classes, same rule), and compares FPR and recall for the
classifier alone and for the full cascade.

Decision rule from the blueprint:
  change <= 2 percentage points -> option A or B (no retraining needed)
  larger change                  -> option C (mask a share of training rows of both classes)

    python evaluation/k28_check.py --val data/corpus/hc_attackcorpus_val.csv --mode inject
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))
sys.path.insert(0, str(COMPONENT / "evaluation"))

from placeholders import apply_mask  # noqa: E402

from c2.config import Thresholds, get_settings  # noqa: E402
from c2.metrics import Confusion  # noqa: E402
from c2.offline import OfflineScorer, cascade_predictions, read_rows  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--val", type=Path, required=True)
    parser.add_argument("--n", type=int, default=100, help="rows per class")
    parser.add_argument("--mode", choices=["stub", "inject"], default="inject")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    rows = read_rows(args.val)
    rng = random.Random(args.seed)
    picked = []
    for label in (0, 1):
        pool = [r for r in rows if r.label == label]
        picked += rng.sample(pool, min(args.n, len(pool)))
    masked = [apply_mask(r, args.mode, seed=i) for i, r in enumerate(picked)]
    changed = sum(a.text != b.text for a, b in zip(picked, masked, strict=False))

    thresholds = Thresholds.from_file(get_settings().thresholds_file)
    scorer = OfflineScorer()
    result = {"mode": args.mode, "rows": len(picked), "rows_changed": changed}
    for name, variant in (("plain", picked), ("masked", masked)):
        scored = scorer.score(variant, progress=False)
        labels = [s.row.label for s in scored]
        clf = Confusion.from_predictions(
            labels, [int(s.classifier >= thresholds.classifier_threshold) for s in scored]
        )
        cas = Confusion.from_predictions(labels, cascade_predictions(scored, thresholds))
        result[name] = {"classifier_only": clf.summary(), "cascade": cas.summary()}

    deltas = {}
    for config in ("classifier_only", "cascade"):
        for metric in ("recall", "fpr"):
            deltas[f"{config}_{metric}_pp"] = round(
                100 * (result["masked"][config][metric] - result["plain"][config][metric]), 2
            )
    result["delta_percentage_points"] = deltas
    worst = max(abs(v) for v in deltas.values())
    result["recommendation"] = (
        "A or B (change <= 2 pp)"
        if worst <= 2
        else "C (mask a share of training rows, both classes)"
    )
    print(json.dumps(result, indent=2))
    out = COMPONENT / "evaluation" / "results" / f"k28_{args.mode}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
