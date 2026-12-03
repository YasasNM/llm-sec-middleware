#!/usr/bin/env python3
"""Fine-tune the C2 classifier on HC-AttackCorpus (BLUEPRINT §13). Run on Colab GPU.

Same recipe as the notebook (cell 39): whitespace clean, drop texts < 15 chars,
max_length 256, lr 3e-5, batch 16, 4 epochs, weight decay 0.01, best checkpoint
by validation F1. The default model is the deployed ELECTRA-base.

Optional ``--placeholder-share`` implements K28 option C: that share of training
rows of BOTH classes gets a C1-style [TYPE_n] context, using the same rule as the
evaluation (evaluation/placeholders.py), so placeholders carry no label signal.

    python training/scripts/train_classifier.py \\
        --train data/corpus/hc_attackcorpus_train.csv --val data/corpus/hc_attackcorpus_val.csv \\
        --out models/classifier_new
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(COMPONENT / "src"))
sys.path.insert(0, str(COMPONENT / "evaluation"))

from c2.offline import read_rows, sha256_file  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--val", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="google/electra-base-discriminator")
    parser.add_argument("--max-length", type=int, default=256)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--batch-size", type=int, default=16)
    parser.add_argument("--epochs", type=float, default=4)
    parser.add_argument("--weight-decay", type=float, default=0.01)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--label-smoothing",
        type=float,
        default=0.1,
        help="v1 was trained without it and is over-confident (98.9%% of scores < 0.01 or > 0.99)",
    )
    parser.add_argument(
        "--placeholder-share", type=float, default=0.0, help="K28 option C (0 = off)"
    )
    args = parser.parse_args()

    import numpy as np
    import torch
    from datasets import Dataset
    from sklearn.metrics import accuracy_score, precision_recall_fscore_support
    from transformers import (
        AutoModelForSequenceClassification,
        AutoTokenizer,
        Trainer,
        TrainingArguments,
        set_seed,
    )

    set_seed(args.seed)
    if not torch.cuda.is_available():
        print("WARNING: no GPU found. In Colab: Runtime > Change runtime type > T4 GPU.")
    train_rows, val_rows = read_rows(args.train), read_rows(args.val)
    if args.placeholder_share > 0:
        from placeholders import apply_mask

        rng = random.Random(args.seed)
        train_rows = [
            apply_mask(r, "inject", seed=i) if rng.random() < args.placeholder_share else r
            for i, r in enumerate(train_rows)
        ]
    print(f"train {len(train_rows)} | val {len(val_rows)}")

    tokenizer = AutoTokenizer.from_pretrained(args.model)

    def to_ds(rows):
        ds = Dataset.from_dict({"text": [r.text for r in rows], "label": [r.label for r in rows]})
        return ds.map(
            lambda b: tokenizer(
                b["text"], truncation=True, padding="max_length", max_length=args.max_length
            ),
            batched=True,
        )

    model = AutoModelForSequenceClassification.from_pretrained(
        args.model,
        num_labels=2,
        id2label={0: "benign", 1: "attack"},
        label2id={"benign": 0, "attack": 1},
    )

    def compute_metrics(eval_pred):
        logits, labels = eval_pred
        preds = np.argmax(logits, axis=-1)
        p, r, f1, _ = precision_recall_fscore_support(labels, preds, average="binary")
        return {"accuracy": accuracy_score(labels, preds), "precision": p, "recall": r, "f1": f1}

    training_args = TrainingArguments(
        output_dir=str(args.out / "checkpoints"),
        eval_strategy="epoch",
        save_strategy="epoch",
        learning_rate=args.lr,
        per_device_train_batch_size=args.batch_size,
        per_device_eval_batch_size=32,
        num_train_epochs=args.epochs,
        weight_decay=args.weight_decay,
        label_smoothing_factor=args.label_smoothing,
        fp16=torch.cuda.is_available(),  # v1 was trained on CPU (3.4 h); a T4 needs minutes
        load_best_model_at_end=True,
        metric_for_best_model="f1",
        save_total_limit=2,
        logging_steps=50,
        report_to="none",
        seed=args.seed,
    )
    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=to_ds(train_rows),
        eval_dataset=to_ds(val_rows),
        compute_metrics=compute_metrics,
    )
    trainer.train()
    metrics = trainer.evaluate()

    final = args.out / "final"
    trainer.save_model(str(final))
    tokenizer.save_pretrained(str(final))
    report = {
        "base_model": args.model,
        "hyperparameters": {
            k: v for k, v in vars(args).items() if k not in {"train", "val", "out"}
        },
        "data": {
            "train": f"{args.train.name} sha256:{sha256_file(args.train)}",
            "val": f"{args.val.name} sha256:{sha256_file(args.val)}",
        },
        "val_metrics": metrics,
        "files": {p.name: sha256_file(p) for p in sorted(final.iterdir()) if p.is_file()},
    }
    (final / "training_report.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str))
    print(
        f"\nCopy {final}/ into models/classifier/ and update models/manifest.json "
        "from training_report.json."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
