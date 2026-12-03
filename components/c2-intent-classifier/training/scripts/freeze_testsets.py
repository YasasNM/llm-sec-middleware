#!/usr/bin/env python3
"""Hash HC-AttackCorpus splits and the frozen test sets into data/manifest.json (G4, K29).

Run once when the test sets are frozen, then tag the commit (e.g. ``c2-frozen-v1``).
After that, evaluation/run_frozen.py records the same hashes in every report, so a
changed file is visible.

    python training/scripts/freeze_testsets.py --corpus data/corpus \
        --frozen data/frozen_eval --version c2-frozen-v1
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.offline import sha256_file  # noqa: E402

MANIFEST = COMPONENT / "data" / "manifest.json"


def describe(path: Path, role: str) -> dict:
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    attacks = sum(1 for r in rows if str(r.get("label")).strip() in {"1", "attack"})
    return {
        "path": path.name,
        "role": role,
        "rows": len(rows),
        "attack": attacks,
        "benign": len(rows) - attacks,
        "sha256": sha256_file(path),
        "in_git": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--corpus", type=Path, default=COMPONENT / "data" / "corpus")
    parser.add_argument("--frozen", type=Path, default=COMPONENT / "data" / "frozen_eval")
    parser.add_argument("--version", required=True)
    parser.add_argument("--location", default="Google Drive MyDrive/LLM-C2/")
    args = parser.parse_args()

    files = [describe(p, "train_val") for p in sorted(args.corpus.glob("*.csv"))]
    files += [describe(p, "frozen_test") for p in sorted(args.frozen.glob("*.csv"))]
    if not any(f["role"] == "frozen_test" for f in files):
        raise SystemExit(f"no frozen test CSVs in {args.frozen}")
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.is_file() else {}
    manifest.update(
        {
            "corpus": "HC-AttackCorpus",
            "version": args.version,
            "frozen_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "location": args.location,
            "files": files,
        }
    )
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
