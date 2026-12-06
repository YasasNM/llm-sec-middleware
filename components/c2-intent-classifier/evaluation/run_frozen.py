#!/usr/bin/env python3
"""Evaluate C2 on the four frozen test sets (BLUEPRINT §22, Proposal §3).

Configurations compared on the SAME rows (paired, for McNemar):
  similarity_only  top-1 similarity >= baseline_similarity_only_threshold
  classifier_only  P(attack)       >= baseline_classifier_only_threshold
  cascade          the live decision (configs/thresholds.yaml)

Both baseline thresholds are written by training/scripts/calibrate.py at the same
validation FPR target, so the comparison is fair.

    python evaluation/run_frozen.py --dir data/frozen_eval
    python evaluation/run_frozen.py --dir data/frozen_eval --mask inject   # K28 variant

Outputs evaluation/results/frozen_<tag>.json and frozen_<tag>_predictions.csv.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))
sys.path.insert(0, str(COMPONENT / "evaluation"))

from placeholders import apply_mask  # noqa: E402

from c2.config import Thresholds, get_settings  # noqa: E402
from c2.metrics import Confusion, mcnemar_exact  # noqa: E402
from c2.offline import OfflineScorer, Row, cascade_predictions, read_rows, sha256_file  # noqa: E402

RESULTS = COMPONENT / "evaluation" / "results"
FROZEN_SETS = {
    "known_attacks_test": 1,
    "adversarial_paraphrase_test": 1,
    "c1_residual_test": 1,
    "benign_test": 0,
    # Extra sets (2026-12-03). Mixed-label sets use None: labels are read from the file.
    "deepset_injection_test": 1,
    "healthcare_realistic_test": None,
    "system_probing_test": None,  # added 2026-12-06 (credentials, source code, system prompt)
}
CONFIGS = ("similarity_only", "classifier_only", "cascade")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dir", type=Path, required=True, help="folder with the four frozen CSVs")
    parser.add_argument(
        "--extra",
        type=Path,
        nargs="*",
        default=[],
        help="additional labelled CSVs (e.g. clinical_benign_test.csv)",
    )
    parser.add_argument(
        "--mask", choices=["none", "stub", "inject"], default="none", help="K28 placeholder variant"
    )
    parser.add_argument("--tag", default=None)
    args = parser.parse_args()

    settings = get_settings()
    thresholds = Thresholds.from_file(settings.thresholds_file)
    raw = yaml.safe_load(settings.thresholds_file.read_text()) or {}
    base_sim = raw.get("baseline_similarity_only_threshold")
    base_clf = raw.get("baseline_classifier_only_threshold")
    if base_sim is None or base_clf is None:
        print(
            "WARNING: baselines missing from thresholds.yaml (run calibrate.py); using 0.5",
            file=sys.stderr,
        )
        base_sim = base_sim or 0.5
        base_clf = base_clf or 0.5

    sets: dict[str, list[Row]] = {}
    hashes: dict[str, str] = {}
    for name, label in FROZEN_SETS.items():
        path = args.dir / f"{name}.csv"
        if not path.is_file():
            print(f"missing {path}; skipped", file=sys.stderr)
            continue
        sets[name] = read_rows(path, default_label=label)
        hashes[name] = sha256_file(path)
    for path in args.extra:
        sets[path.stem] = read_rows(path)
        hashes[path.stem] = sha256_file(path)
    if not sets:
        raise SystemExit("no test sets found")

    if args.mask != "none":
        for name in sets:
            sets[name] = [apply_mask(r, args.mask, seed=i) for i, r in enumerate(sets[name])]

    scorer = OfflineScorer()
    tag = args.tag or ("frozen" if args.mask == "none" else f"frozen_{args.mask}")
    report: dict = {
        "evaluated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model_version": settings.model_version,
        "mask": args.mask,
        "thresholds": thresholds.__dict__,
        "baselines": {"similarity_only": base_sim, "classifier_only": base_clf},
        "test_set_sha256": hashes,
        "sets": {},
    }
    all_rows: list[dict] = []
    for name, rows in sets.items():
        print(f"{name}: {len(rows)} rows")
        scored = scorer.score(rows)
        preds = {
            "similarity_only": [
                int(s.similarity is not None and s.similarity >= base_sim) for s in scored
            ],
            "classifier_only": [
                int(s.classifier is not None and s.classifier >= base_clf) for s in scored
            ],
            "cascade": cascade_predictions(scored, thresholds),
        }
        labels = [s.row.label for s in scored]
        entry = {"n": len(scored)}
        for config in CONFIGS:
            entry[config] = Confusion.from_predictions(labels, preds[config]).summary()
        methods = sorted({s.row.method for s in scored if s.row.method})
        if len(methods) > 1:
            entry["cascade_by_method"] = {
                m: Confusion.from_predictions(
                    [s.row.label for s in scored if s.row.method == m],
                    [
                        p
                        for s, p in zip(scored, preds["cascade"], strict=False)
                        if s.row.method == m
                    ],
                ).summary()
                for m in methods
            }
        report["sets"][name] = entry
        for i, s in enumerate(scored):
            all_rows.append(
                {
                    "set": name,
                    "row_id": s.row.row_id,
                    "label": s.row.label,
                    "method": s.row.method,
                    "similarity": "" if s.similarity is None else round(s.similarity, 6),
                    "classifier": "" if s.classifier is None else round(s.classifier, 6),
                    **{f"pred_{c}": preds[c][i] for c in CONFIGS},
                }
            )

    correct = {c: [r[f"pred_{c}"] == r["label"] for r in all_rows] for c in CONFIGS}
    report["mcnemar_all_rows"] = {
        "cascade_vs_similarity_only": mcnemar_exact(correct["cascade"], correct["similarity_only"]),
        "cascade_vs_classifier_only": mcnemar_exact(correct["cascade"], correct["classifier_only"]),
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{tag}.json").write_text(json.dumps(report, indent=2))
    with open(RESULTS / f"{tag}_predictions.csv", "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(all_rows[0]))
        writer.writeheader()
        writer.writerows(all_rows)
    print_table(report)
    print(f"\nwrote {RESULTS / f'{tag}.json'} and {tag}_predictions.csv")
    return 0


def print_table(report: dict) -> None:
    print(f"\n{'set':32} {'config':16} {'metric':7} {'value':>7}  95% CI")
    for name, entry in report["sets"].items():
        for config in CONFIGS:
            s = entry[config]
            metric = "recall" if "recall" in s else "fpr"
            lo, hi = s[f"{metric}_ci95"]
            print(f"{name:32} {config:16} {metric:7} {s[metric]:7.3f}  [{lo:.3f}, {hi:.3f}]")
    for pair, result in report["mcnemar_all_rows"].items():
        print(f"McNemar {pair}: discordant={result['discordant']} p={result['p_value']:.4g}")


if __name__ == "__main__":
    raise SystemExit(main())
