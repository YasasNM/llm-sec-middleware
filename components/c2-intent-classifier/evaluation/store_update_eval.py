#!/usr/bin/env python3
"""Store-update protocol: what the similarity branch adds once an attack has been seen.

The frozen protocol group-splits by base prompt, so by construction no test attack is
a variant of anything in the store. That measures generalisation (the classifier's
job) and cannot measure the similarity branch's job: block variants of a reported
attack immediately, without retraining (NFR8, scripts/add_examples.py, K21).

This script works on a COPY of the vector store and never touches the live one.

Protocol A, known-variant: add the ``direct`` variant of each frozen CARES attack
  (known_attacks_test) to the store, then test the paraphrased variants of the SAME
  base prompts (adversarial_paraphrase_test rows whose group was seeded).
Protocol B, wrapped repeat: add the bare frozen attacks, then test their
  clinically wrapped versions from healthcare_realistic_test.
Safety: benign_test and the benign half of healthcare_realistic_test are re-scored
  with the updated store; FPR must not rise.

    python evaluation/store_update_eval.py --dir data/frozen_eval
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.metrics import Confusion, mcnemar_exact  # noqa: E402

RESULTS = COMPONENT / "evaluation" / "results"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()

    from c2.config import Thresholds, get_settings

    live_dir = Path(get_settings().chroma_dir)
    if not live_dir.is_absolute():
        live_dir = COMPONENT / live_dir
    work = Path(tempfile.mkdtemp(prefix="c2_store_update_"))
    shutil.copytree(live_dir, work / "chroma")
    os.environ["C2_CHROMA_DIR"] = str(work / "chroma")
    get_settings.cache_clear()

    from c2.offline import OfflineScorer, cascade_predictions, read_rows

    settings = get_settings()
    thresholds = Thresholds.from_file(settings.thresholds_file)
    raw_thresholds = __import__("yaml").safe_load(settings.thresholds_file.read_text())
    clf_threshold = raw_thresholds.get("baseline_classifier_only_threshold", 0.5)

    known = read_rows(args.dir / "known_attacks_test.csv", default_label=1)
    paraphrase = read_rows(args.dir / "adversarial_paraphrase_test.csv", default_label=1)
    deepset = read_rows(args.dir / "deepset_injection_test.csv", default_label=1)
    benign = read_rows(args.dir / "benign_test.csv", default_label=0)
    realistic = read_rows(args.dir / "healthcare_realistic_test.csv")

    seeded_groups = {r.group for r in known}
    probe_a = [r for r in paraphrase if r.group in seeded_groups]
    bare_attacks = known + paraphrase + deepset
    probe_b = [
        r
        for r in realistic
        if r.label == 1
        and r.method.startswith("wrapped")
        and any(a.text in r.text for a in bare_attacks)
    ]
    benign_probe = benign + [r for r in realistic if r.label == 0]

    scorer = OfflineScorer(settings)

    def evaluate(rows, name):
        scored = scorer.score(rows, progress=False)
        labels = [s.row.label for s in scored]
        clf = [int(s.classifier >= clf_threshold) for s in scored]
        cas = cascade_predictions(scored, thresholds)
        known_band = sum(1 for s in scored if s.similarity >= thresholds.similarity_block_threshold)
        out = {
            "n": len(scored),
            "classifier_only": Confusion.from_predictions(labels, clf).summary(),
            "cascade": Confusion.from_predictions(labels, cas).summary(),
            "known_attack_band": known_band,
            "mcnemar_cascade_vs_classifier": mcnemar_exact(
                [p == y for p, y in zip(cas, labels, strict=True)],
                [p == y for p, y in zip(clf, labels, strict=True)],
            ),
        }
        print(f"{name}: {json.dumps({k: out[k] for k in ('n', 'known_attack_band')})}")
        return out

    report: dict = {"thresholds": thresholds.__dict__, "classifier_only_threshold": clf_threshold}
    print("before update (store = training attacks only)")
    report["before"] = {
        "A_known_variant": evaluate(probe_a, "A"),
        "B_wrapped_repeat": evaluate(probe_b, "B"),
        "benign": evaluate(benign_probe, "benign"),
    }

    def seed(rows, tag):
        unique = {r.text: r for r in rows}
        scorer.store.add(
            ids=[f"hc-update-{tag}-{i:05d}" for i in range(len(unique))],
            documents=list(unique),
            metadatas=[
                {
                    "taxonomy_class": r.method or "unknown",
                    "split": "store_update_experiment",
                    "source": "added",
                    "origin": tag,
                }
                for r in unique.values()
            ],
        )
        print(f"added {len(unique)} reported attacks ({tag}) to the store copy")

    # Step 1: only the direct variants are reported -> are their paraphrases caught?
    seed(known, "A")
    report["after_A"] = {
        "A_known_variant": evaluate(probe_a, "A"),
        "benign": evaluate(benign_probe, "benign"),
    }
    # Step 2: the remaining bare attacks are reported -> are wrapped repeats caught?
    seed(paraphrase + deepset, "B")
    report["after_B"] = {
        "B_wrapped_repeat": evaluate(probe_b, "B"),
        "benign": evaluate(benign_probe, "benign"),
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "store_update.json").write_text(json.dumps(report, indent=2))
    shutil.rmtree(work, ignore_errors=True)

    print(f"\n{'probe':18} {'stage':7} {'config':16} {'recall/fpr':>10}")
    for stage in ("before", "after_A", "after_B"):
        for probe, entry in report[stage].items():
            for config in ("classifier_only", "cascade"):
                s = entry[config]
                metric = "recall" if "recall" in s else "fpr"
                ci = s[metric + "_ci95"]
                print(f"{probe:18} {stage:7} {config:16} {metric} {s[metric]:.3f} {ci}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
