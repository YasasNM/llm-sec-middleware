#!/usr/bin/env python3
"""Calibrate the C2 cascade thresholds on the VALIDATION split (FR8, BLUEPRINT §12.3, §29 Q2).

Prerequisites: the classifier checkpoint, the embedder, and a ChromaDB store filled
from the TRAINING split only (scripts/populate_chroma.py). Validation rows must not
be in the store, otherwise their similarity is ~1.0 and the calibration is meaningless.

Procedure
1. Score every validation row with BOTH branches (no short-circuit).
2. similarity_block_threshold: the smallest cut-off whose benign hit rate is at most
   --max-block-fpr (default 0: no validation benign prompt may be auto-blocked).
   This is the "very well known attack" line.
3. Grid search over similarity_review_threshold, the weights, ensemble_threshold and
   classifier_threshold: maximise recall subject to overall FPR <= --target-fpr.
   Ties go to the lower FPR. If nothing meets the target, maximise recall - FPR.
4. The same FPR target is used to set the similarity-only and classifier-only
   baselines (evaluation only, used by evaluation/run_frozen.py for McNemar).

Writes configs/thresholds.yaml (unless --dry-run) and evaluation/results/calibration.json.

    python training/scripts/calibrate.py --val data/corpus/hc_attackcorpus_val.csv
    python training/scripts/calibrate.py --scores evaluation/results/val_scores.csv
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

COMPONENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.config import Thresholds, get_settings  # noqa: E402
from c2.metrics import Confusion  # noqa: E402
from c2.offline import OfflineScorer, cascade_block_mask, read_rows, sha256_file  # noqa: E402

RESULTS = COMPONENT / "evaluation" / "results"


def grid(start: float, stop: float, step: float) -> list[float]:
    return [round(x, 4) for x in np.arange(start, stop + 1e-9, step)]


def load_or_score(args) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    if args.scores:
        with open(args.scores, newline="") as handle:
            records = list(csv.DictReader(handle))
        y = np.array([int(r["label"]) for r in records])
        sim = np.array([float(r["similarity"]) for r in records])
        clf = np.array([float(r["classifier"]) for r in records])
        return y, sim, clf, f"scores:{args.scores.name}"
    rows = read_rows(args.val)
    print(f"scoring {len(rows)} validation rows with both branches ...")
    scored = OfflineScorer().score(rows)
    missing = [s for s in scored if s.similarity is None or s.classifier is None]
    if missing:
        raise SystemExit(f"{len(missing)} rows failed a branch; fix the branch before calibrating")
    RESULTS.mkdir(parents=True, exist_ok=True)
    cache = RESULTS / "val_scores.csv"
    with open(cache, "w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["label", "similarity", "classifier", "method", "source"])
        for s in scored:
            writer.writerow(
                [
                    s.row.label,
                    f"{s.similarity:.6f}",
                    f"{s.classifier:.6f}",
                    s.row.method,
                    s.row.source,
                ]
            )
    print(f"cached scores -> {cache}")
    y = np.array([s.row.label for s in scored])
    sim = np.array([s.similarity for s in scored])
    clf = np.array([s.classifier for s in scored])
    return y, sim, clf, f"{args.val.name} sha256:{sha256_file(args.val)[:16]}"


def rates(y: np.ndarray, pred: np.ndarray) -> tuple[float, float]:
    attacks, benign = y == 1, y == 0
    return float(pred[attacks].mean()) if attacks.any() else 0.0, float(
        pred[benign].mean()
    ) if benign.any() else 0.0


PARAMS = (
    "similarity_review_threshold",
    "similarity_weight",
    "ensemble_threshold",
    "classifier_threshold",
)


def plateau_centre(ties: list[dict], params: tuple[str, ...]) -> dict:
    """Among equally good settings, take the one nearest the median of each parameter.

    The classifier's scores are nearly all < 0.01 or > 0.99, so thousands of settings
    tie on validation. The first-found tie sits on the edge of that flat region (e.g. a
    similarity weight of 0.0); its centre is the setting most robust to data shift.
    """
    medians = {p: float(np.median([t[p] for t in ties])) for p in params}
    spans = {p: (max(t[p] for t in ties) - min(t[p] for t in ties)) or 1.0 for p in params}
    return min(ties, key=lambda t: sum(abs(t[p] - medians[p]) / spans[p] for p in params))


def best_with_ties(cands: list[dict], target_fpr: float) -> tuple[dict, int, bool]:
    feasible = [c for c in cands if c["fpr"] <= target_fpr + 1e-12]
    if feasible:
        top = max((c["recall"], -c["fpr"]) for c in feasible)
        ties = [c for c in feasible if (c["recall"], -c["fpr"]) == top]
        return ties, len(ties), True
    top = max(c["recall"] - c["fpr"] for c in cands)
    ties = [c for c in cands if c["recall"] - c["fpr"] == top]
    return ties, len(ties), False


def single_threshold(y: np.ndarray, score: np.ndarray, target_fpr: float) -> dict:
    cands = []
    for t in grid(0.05, 0.99, 0.01):
        recall, fpr = rates(y, score >= t)
        cands.append({"threshold": t, "recall": recall, "fpr": fpr})
    ties, _, met = best_with_ties(cands, target_fpr)
    chosen = plateau_centre(ties, ("threshold",))
    return {
        "threshold": chosen["threshold"],
        "recall": round(chosen["recall"], 4),
        "fpr": round(chosen["fpr"], 4),
        "tied_range": [min(t["threshold"] for t in ties), max(t["threshold"] for t in ties)],
        "met_target": met,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--val", type=Path, help="validation CSV (text,label,...)")
    src.add_argument("--scores", type=Path, help="cached val_scores.csv from a previous run")
    parser.add_argument(
        "--target-fpr",
        type=float,
        default=0.03,
        help="max overall FPR on benign validation prompts",
    )
    parser.add_argument(
        "--max-block-fpr",
        type=float,
        default=0.0,
        help="max benign share auto-blocked by similarity alone",
    )
    parser.add_argument(
        "--min-block", type=float, default=0.80, help="lowest allowed similarity_block_threshold"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    y, sim, clf, data_ref = load_or_score(args)
    benign = y == 0
    print(f"rows: {len(y)} ({int((y == 1).sum())} attack, {int(benign.sum())} benign)")

    # 1. known-attack line
    block = 0.99
    for t in grid(args.min_block, 0.99, 0.01):
        if float((sim[benign] >= t).mean()) <= args.max_block_fpr:
            block = t
            break
    block_recall, block_fpr = rates(y, sim >= block)
    print(
        f"similarity_block_threshold = {block}  "
        f"(attacks auto-blocked {block_recall:.3f}, benign {block_fpr:.4f})"
    )

    # 2. grid search over the rest of the cascade
    above_block = sim >= block
    cands = []
    for review, ws, ens, ct in itertools.product(
        grid(0.30, block - 0.01, 0.05),
        grid(0.0, 1.0, 0.1),
        grid(0.30, 0.90, 0.05),
        grid(0.30, 0.95, 0.05),
    ):
        recall, fpr = rates(y, cascade_block_mask(sim, clf, block, review, ws, ens, ct))
        cands.append(
            {
                "similarity_review_threshold": review,
                "similarity_weight": ws,
                "classifier_weight": round(1 - ws, 4),
                "ensemble_threshold": ens,
                "classifier_threshold": ct,
                "recall": recall,
                "fpr": fpr,
            }
        )
    ties, n_ties, met_target = best_with_ties(cands, args.target_fpr)
    chosen = plateau_centre(ties, PARAMS)
    plateau = {
        "tied_settings": n_ties,
        "of_total": len(cands),
        "ranges": {p: [min(t[p] for t in ties), max(t[p] for t in ties)] for p in PARAMS},
    }
    print(f"optimum shared by {n_ties}/{len(cands)} settings; centre of: {plateau['ranges']}")
    if not met_target:
        print(
            f"WARNING: no setting met FPR <= {args.target_fpr}; using the best recall - FPR instead"
        )

    thresholds = Thresholds(
        similarity_block_threshold=block,
        similarity_review_threshold=chosen["similarity_review_threshold"],
        similarity_weight=chosen["similarity_weight"],
        classifier_weight=chosen["classifier_weight"],
        ensemble_threshold=chosen["ensemble_threshold"],
        classifier_threshold=chosen["classifier_threshold"],
        top_k=Thresholds.from_file(get_settings().thresholds_file).top_k,
    )
    from c2.ensemble.decide import BranchResult, decide

    preds = [
        int(decide(BranchResult(True, s), BranchResult(True, c), thresholds).verdict == "BLOCK")
        for s, c in zip(sim, clf, strict=False)
    ]
    cascade = Confusion.from_predictions(y.tolist(), preds).summary()
    bands = {
        "known_attack": int(above_block.sum()),
        "review": int(((sim >= thresholds.similarity_review_threshold) & ~above_block).sum()),
        "low_similarity": int((sim < thresholds.similarity_review_threshold).sum()),
    }
    report = {
        "calibrated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "data": data_ref,
        "model_version": get_settings().model_version,
        "target_fpr": args.target_fpr,
        "max_block_fpr": args.max_block_fpr,
        "met_target": met_target,
        "plateau": plateau,
        "thresholds": thresholds.__dict__,
        "validation": {"cascade": cascade, "band_counts": bands},
        "baselines": {
            "similarity_only": single_threshold(y, sim, args.target_fpr),
            "classifier_only": single_threshold(y, clf, args.target_fpr),
        },
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "calibration.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))

    if not args.dry_run:
        write_thresholds(get_settings().thresholds_file, thresholds, report)
        print(f"wrote {get_settings().thresholds_file}")
    return 0


def write_thresholds(path: Path, t: Thresholds, report: dict) -> None:
    cascade = report["validation"]["cascade"]
    base = report["baselines"]
    path.write_text(
        f"""# C2 cascade thresholds (BLUEPRINT §12.3).
# CALIBRATED by training/scripts/calibrate.py on {report["calibrated_at"]}
# data: {report["data"]} | model: {report["model_version"]}
# target FPR {report["target_fpr"]} (met: {report["met_target"]})
# benign auto-block allowance {report["max_block_fpr"]}
# validation cascade: recall {cascade.get("recall")} FPR {cascade.get("fpr")}
# bands {report["validation"]["band_counts"]}
# Do not hand-edit; re-run the calibration. Full report: evaluation/results/calibration.json
#
#   sim >= similarity_block_threshold            -> BLOCK (known attack), classifier skipped
#   review <= sim < similarity_block_threshold   -> BLOCK if ws*sim + wc*clf >= ensemble_threshold
#   sim < similarity_review_threshold            -> BLOCK if clf >= classifier_threshold

similarity_block_threshold: {t.similarity_block_threshold}
similarity_review_threshold: {t.similarity_review_threshold}
similarity_weight: {t.similarity_weight}
classifier_weight: {t.classifier_weight}
ensemble_threshold: {t.ensemble_threshold}
classifier_threshold: {t.classifier_threshold}
top_k: {t.top_k}

# Evaluation-only baselines at the same FPR target (not used by the live service).
baseline_similarity_only_threshold: {base["similarity_only"]["threshold"]}
baseline_classifier_only_threshold: {base["classifier_only"]["threshold"]}
"""
    )


if __name__ == "__main__":
    raise SystemExit(main())
