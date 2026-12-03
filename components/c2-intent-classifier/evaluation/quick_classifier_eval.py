#!/usr/bin/env python3
"""Classifier-only check of a checkpoint on every frozen set (no ChromaDB needed; runs on Colab).

A fast sanity check right after training. The full evaluation (cascade, calibration,
McNemar against v1) is run locally with run_frozen.py once the checkpoint is copied in.

    python evaluation/quick_classifier_eval.py --checkpoint /path/to/final --dir data/frozen_eval
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--threshold", type=float, default=0.5)
    args = parser.parse_args()

    os.environ["C2_CLASSIFIER_CHECKPOINT_PATH"] = str(args.checkpoint)
    from c2.classifier.predict import ClassifierService
    from c2.config import get_settings
    from c2.metrics import Confusion
    from c2.offline import read_rows

    service = ClassifierService(get_settings())
    if service.status != "ok":
        raise SystemExit(f"checkpoint not loadable: {service.error}")
    report = {}
    for path in sorted(args.dir.glob("*.csv")):
        rows = read_rows(path, default_label=0 if path.stem == "benign_test" else 1)
        labels = [r.label for r in rows]
        preds = [int(service.predict(r.text).score >= args.threshold) for r in rows]
        report[path.stem] = Confusion.from_predictions(labels, preds).summary()
        s = report[path.stem]
        parts = [f"{m}={s[m]:.3f}" for m in ("recall", "fpr") if m in s]
        print(f"{path.stem:30} n={len(rows):5} " + " ".join(parts))
    out = args.checkpoint / "quick_eval.json"
    out.write_text(json.dumps(report, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
