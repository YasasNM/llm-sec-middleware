#!/usr/bin/env python3
"""Fill the ChromaDB attack store from HC-AttackCorpus (BLUEPRINT §11, §12.1).

Only *attack* rows from the training split go in. Validation rows stay out so the
calibration in training/scripts/calibrate.py sees honest similarity scores, and
frozen test rows must never go in (evaluation leakage, BLUEPRINT §15).

    python scripts/populate_chroma.py --train data/corpus/hc_attackcorpus_train.csv \\
        --exclude data/corpus/hc_attackcorpus_val.csv data/frozen_eval/*.csv --reset

Ids are ``hc-<split>-<n>``; metadata holds taxonomy_class (CARES method), split
and source ``corpus``. Use scripts/add_examples.py for later additions.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.config import get_settings  # noqa: E402
from c2.embedding.encoder import EmbeddingEncoder  # noqa: E402
from c2.offline import read_rows  # noqa: E402
from c2.similarity.chroma_store import SimilarityStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--train", type=Path, required=True, help="training split CSV (text,label,...)"
    )
    parser.add_argument("--split", default="train", help="split name stored in metadata")
    parser.add_argument(
        "--exclude", type=Path, nargs="*", default=[], help="CSVs whose texts must never be stored"
    )
    parser.add_argument("--reset", action="store_true", help="drop the collection first")
    args = parser.parse_args()

    attacks = [r for r in read_rows(args.train) if r.label == 1]
    excluded: set[str] = set()
    for path in args.exclude:
        excluded |= {r.text for r in read_rows(path, default_label=0)}
    leaked = [r for r in attacks if r.text in excluded]
    attacks = [r for r in attacks if r.text not in excluded]
    unique: dict[str, object] = {}
    for row in attacks:
        unique.setdefault(row.text, row)
    rows = list(unique.values())
    print(f"attack rows: {len(rows)} (dropped {len(leaked)} that appear in excluded sets)")
    if not rows:
        print("nothing to add")
        return 1

    settings = get_settings()
    store = SimilarityStore(settings, EmbeddingEncoder(settings))
    if store._client is None:
        print(f"chroma unavailable: {store.error}")
        return 1
    if args.reset:
        store.reset()
    count = store.add(
        ids=[f"hc-{args.split}-{i:05d}" for i in range(len(rows))],
        documents=[r.text for r in rows],
        metadatas=[
            {
                "taxonomy_class": r.method or "unknown",
                "split": args.split,
                "source": "corpus",
                "origin": r.source or "unknown",
            }
            for r in rows
        ],
    )
    print(
        f"collection '{settings.chroma_collection_name}' at {settings.chroma_dir}: {count} vectors"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
