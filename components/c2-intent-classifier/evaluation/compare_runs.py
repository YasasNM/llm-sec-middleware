#!/usr/bin/env python3
"""Compare two models on the same frozen rows (e.g. v1 vs v2), per set, with exact McNemar.

Inputs are run_frozen.py prediction files produced with each model. Rows are paired by
(set, row_id), so both runs must use the same frozen files (check the hashes in the JSON).

    python evaluation/compare_runs.py evaluation/results/frozen_v1_predictions.csv \\
        evaluation/results/frozen_v2_predictions.csv --config cascade
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.metrics import Confusion, mcnemar_exact  # noqa: E402


def load(path: Path, config: str) -> dict[tuple[str, str], tuple[int, int]]:
    with open(path, newline="") as handle:
        return {
            (r["set"], r["row_id"]): (int(r["label"]), int(r[f"pred_{config}"]))
            for r in csv.DictReader(handle)
        }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("run_a", type=Path)
    parser.add_argument("run_b", type=Path)
    parser.add_argument("--config", default="cascade")
    args = parser.parse_args()

    a, b = load(args.run_a, args.config), load(args.run_b, args.config)
    if a.keys() != b.keys():
        raise SystemExit("the two runs do not cover the same rows; re-run both on the same files")
    report = {}
    for name in sorted({k[0] for k in a}):
        keys = [k for k in a if k[0] == name]
        labels = [a[k][0] for k in keys]
        ca = Confusion.from_predictions(labels, [a[k][1] for k in keys]).summary()
        cb = Confusion.from_predictions(labels, [b[k][1] for k in keys]).summary()
        test = mcnemar_exact([a[k][1] == a[k][0] for k in keys], [b[k][1] == b[k][0] for k in keys])
        report[name] = {"a": ca, "b": cb, "mcnemar": test}
        for metric in ("recall", "fpr"):
            if metric in ca:
                print(
                    f"{name:28} {metric:6} A={ca[metric]:.3f} B={cb[metric]:.3f} "
                    f"(A-only {test['a_only_correct']}, B-only {test['b_only_correct']}, "
                    f"p={test['p_value']:.3g})"
                )
    out = (
        COMPONENT
        / "evaluation"
        / "results"
        / f"compare_{args.run_a.stem}_vs_{args.run_b.stem}.json"
    )
    out.write_text(json.dumps(report, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
