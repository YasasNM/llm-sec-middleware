#!/usr/bin/env python3
"""Exact McNemar test between two configurations in a run_frozen predictions CSV (BLUEPRINT §22).

    python evaluation/mcnemar.py evaluation/results/frozen_predictions.csv cascade classifier_only
    python evaluation/mcnemar.py evaluation/results/frozen_predictions.csv cascade similarity_only \
        --set c1_residual_test

Offline only; never part of the live decision path.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.metrics import mcnemar_exact  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("predictions", type=Path)
    parser.add_argument("config_a")
    parser.add_argument("config_b")
    parser.add_argument("--set", dest="subset", default=None, help="restrict to one test set")
    args = parser.parse_args()

    with open(args.predictions, newline="") as handle:
        rows = [r for r in csv.DictReader(handle) if args.subset is None or r["set"] == args.subset]
    a = [int(r[f"pred_{args.config_a}"]) == int(r["label"]) for r in rows]
    b = [int(r[f"pred_{args.config_b}"]) == int(r["label"]) for r in rows]
    result = {
        "rows": len(rows),
        "set": args.subset or "all",
        "a": args.config_a,
        "b": args.config_b,
        "a_accuracy": round(sum(a) / len(a), 4),
        "b_accuracy": round(sum(b) / len(b), 4),
        **mcnemar_exact(a, b),
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
