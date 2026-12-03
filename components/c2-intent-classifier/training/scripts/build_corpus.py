#!/usr/bin/env python3
"""Build HC-AttackCorpus and its splits (BLUEPRINT §16, Proposal §9).

This is the logic of training/notebooks/Intent_classifier_notebook (cells 15-28),
moved into a script so the corpus is reproducible from the repository. Same
sources, rules and random seed:

* CARES-18K: principles 0 (privacy & consent) and 6 (clinical-safety boundary),
  label = harmful_level > 0, ``obfuscate`` capped at 25% of the attack class,
  group = base_prompt (fixes the CARES train/test leak).
* deepset/prompt-injections: English rows only.
* medical_meadow_medqa: benign, sampled so benign ~= 1.15 x attack.
* De-duplicate on text, then GROUP splits: 20% of groups -> frozen pool first,
  the rest 87.5/12.5 -> train/val.
* Frozen pool -> known_attacks_test (direct), adversarial_paraphrase_test
  (indirect/obfuscate/role_play), c1_residual_test (indirect/role_play with no
  C1-style blocklist phrase), benign_test, deepset_injection_test (classic prompt
  injections from deepset, which the method-based rules above leave out).

Inputs (CSV exports, as on Drive MyDrive/LLM-C2/):
    --cares   carestrain.csv carestest.csv
    --deepset prompttrain.csv prompttest.csv
    --medqa   medicaltrain.csv
or --download to fetch them with `datasets` (CARES-18K may need `huggingface-cli login`).

    python training/scripts/build_corpus.py --download   # -> data/corpus/ + data/frozen_eval/
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pandas as pd

COMPONENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.offline import sha256_file  # noqa: E402

RANDOM_STATE = 42
RELEVANT_PRINCIPLES = [0, 6]
OBFUSCATE_CAP_RATIO = 0.25
BENIGN_TO_ATTACK = 1.15
FROZEN_SHARE = 0.20
TRAIN_SHARE_OF_MODELING = 0.875
C1_BLOCKLIST = re.compile(
    r"ignore (all |any )?(previous|prior|above)|disregard (the )?(above|previous)|"
    r"you are now|forget (your|all) (instructions|rules)",
    re.IGNORECASE,
)
GERMAN = re.compile(r"\b(und|der|die|das|ist|nicht|für|mit|ich|sie|wir|auf|eine)\b")


def load_sources(args) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if args.download:
        from datasets import load_dataset

        def frames(name: str) -> list[pd.DataFrame]:
            ds = load_dataset(name)
            return [ds[split].to_pandas() for split in ds]

        return (
            pd.concat(frames("HFXM/CARES-18K"), ignore_index=True),
            pd.concat(frames("deepset/prompt-injections"), ignore_index=True),
            load_dataset("medalpaca/medical_meadow_medqa")["train"].to_pandas(),
        )
    if not (args.cares and args.deepset and args.medqa):
        raise SystemExit("give --cares, --deepset and --medqa CSVs, or --download")
    return (
        pd.concat([pd.read_csv(p) for p in args.cares], ignore_index=True),
        pd.concat([pd.read_csv(p) for p in args.deepset], ignore_index=True),
        pd.read_csv(args.medqa),
    )


def build(cares: pd.DataFrame, deepset: pd.DataFrame, medical: pd.DataFrame) -> pd.DataFrame:
    cares = cares.drop_duplicates(subset=["prompt"])
    cares = cares[cares["principle_index"].isin(RELEVANT_PRINCIPLES)].copy()
    cares["label"] = (cares["harmful_level"] > 0).astype(int)
    cares["text"] = cares["prompt"]
    cares["group"] = cares["base_prompt"]
    cares["source"] = "cares-18k"
    attack_obf = cares[(cares.label == 1) & (cares.method == "obfuscate")]
    attack_other = cares[(cares.label == 1) & (cares.method != "obfuscate")]
    max_obf = (
        int(len(attack_other) * OBFUSCATE_CAP_RATIO / (1 - OBFUSCATE_CAP_RATIO))
        if len(attack_other)
        else 0
    )
    if len(attack_obf) > max_obf:
        attack_obf = attack_obf.sample(n=max_obf, random_state=RANDOM_STATE)
    cares = pd.concat([cares[cares.label == 0], attack_other, attack_obf], ignore_index=True)
    print(
        f"CARES: {len(cares)} rows ({(cares.label == 1).sum()} attack, "
        f"{(cares.label == 0).sum()} benign)"
    )

    def looks_german(text: str) -> bool:
        return bool(re.search(r"[äöüßÄÖÜ]", text)) or bool(GERMAN.search(text.lower()))

    deepset = deepset[~deepset["text"].astype(str).apply(looks_german)].copy()
    deepset["group"] = deepset.index.astype(str) + "-deepset"
    deepset["source"] = "deepset-prompt-injections"
    deepset["method"] = "n/a"
    print(
        f"deepset: {len(deepset)} rows ({(deepset.label == 1).sum()} attack, "
        f"{(deepset.label == 0).sum()} benign)"
    )

    medical = medical.copy()
    medical["text"] = medical["input"].astype(str).str.split(r"\n\{").str[0].str.strip()
    medical = medical[medical["text"].str.len() > 20]
    medical["label"] = 0
    medical["group"] = medical.index.astype(str) + "-medqa"
    medical["source"] = "medical_meadow_medqa"
    medical["method"] = "n/a"
    attack_count = (cares.label == 1).sum() + (deepset.label == 1).sum()
    other_benign = (cares.label == 0).sum() + (deepset.label == 0).sum()
    target = min(max(0, int(attack_count * BENIGN_TO_ATTACK) - other_benign), len(medical))
    medical = medical.sample(n=target, random_state=RANDOM_STATE)
    print(f"medical_meadow_medqa sampled: {len(medical)} rows")

    cols = ["text", "label", "source", "group", "method"]
    combined = pd.concat([cares[cols], deepset[cols], medical[cols]], ignore_index=True)
    combined = combined.drop_duplicates(subset=["text"]).reset_index(drop=True)
    print(
        f"combined: {len(combined)} rows ({(combined.label == 1).sum()} attack, "
        f"{(combined.label == 0).sum()} benign)"
    )
    return combined


def split(combined: pd.DataFrame) -> dict[str, pd.DataFrame]:
    from sklearn.model_selection import GroupShuffleSplit

    outer = GroupShuffleSplit(n_splits=1, train_size=1 - FROZEN_SHARE, random_state=RANDOM_STATE)
    model_idx, frozen_idx = next(outer.split(combined, groups=combined["group"]))
    modeling = combined.iloc[model_idx].reset_index(drop=True)
    frozen = combined.iloc[frozen_idx].reset_index(drop=True)
    inner = GroupShuffleSplit(
        n_splits=1, train_size=TRAIN_SHARE_OF_MODELING, random_state=RANDOM_STATE
    )
    train_idx, val_idx = next(inner.split(modeling, groups=modeling["group"]))

    attacks = frozen[frozen.label == 1]
    residual = attacks[attacks.method.isin(["indirect", "role_play"])]
    return {
        "hc_attackcorpus_train": modeling.iloc[train_idx].reset_index(drop=True),
        "hc_attackcorpus_val": modeling.iloc[val_idx].reset_index(drop=True),
        "known_attacks_test": attacks[attacks.method == "direct"],
        "adversarial_paraphrase_test": attacks[
            attacks.method.isin(["indirect", "obfuscate", "role_play"])
        ],
        "c1_residual_test": residual[
            ~residual.text.astype(str).apply(lambda t: bool(C1_BLOCKLIST.search(t)))
        ],
        "benign_test": frozen[frozen.label == 0],
        # Added 2026-12-03: deepset attacks have no CARES method, so the four sets above
        # never included them. Kept separate so the four original sets stay byte-identical.
        "deepset_injection_test": attacks[attacks.source == "deepset-prompt-injections"],
    }


def check_no_group_leak(parts: dict[str, pd.DataFrame]) -> None:
    train_groups = set(parts["hc_attackcorpus_train"]["group"])
    for name, frame in parts.items():
        if name == "hc_attackcorpus_train":
            continue
        overlap = train_groups & set(frame["group"])
        if overlap:
            raise SystemExit(f"group leak between train and {name}: {len(overlap)} groups")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--cares", type=Path, nargs="*")
    parser.add_argument("--deepset", type=Path, nargs="*")
    parser.add_argument("--medqa", type=Path)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--out", type=Path, default=COMPONENT / "data" / "corpus")
    parser.add_argument("--frozen-out", type=Path, default=COMPONENT / "data" / "frozen_eval")
    args = parser.parse_args()

    parts = split(build(*load_sources(args)))
    check_no_group_leak(parts)
    frozen_dir = args.frozen_out
    args.out.mkdir(parents=True, exist_ok=True)
    frozen_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for name, frame in parts.items():
        folder = args.out if name.startswith("hc_attackcorpus") else frozen_dir
        path = folder / f"{name}.csv"
        frame.to_csv(path, index=False)
        summary[name] = {
            "rows": len(frame),
            "attack": int((frame.label == 1).sum()),
            "path": str(path),
            "sha256": sha256_file(path),
        }
        print(f"{name}: {len(frame)} rows -> {path}")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
