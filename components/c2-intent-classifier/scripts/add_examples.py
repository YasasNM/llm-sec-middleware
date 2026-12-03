#!/usr/bin/env python3
"""Add new labelled attack examples to the store without a rebuild (NFR8, K21).

Input is a CSV (text[,method]) or JSONL ({"prompt"|"text": ..., "taxonomy_class": ...}).
Added items get ``source: added`` and ids ``hc-added-<sha1>``; they are excluded from
frozen evaluation by construction (they never come from the frozen pool).

    python scripts/add_examples.py new_attacks.jsonl --exclude data/frozen_eval/*.csv
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.config import get_settings  # noqa: E402
from c2.embedding.encoder import EmbeddingEncoder  # noqa: E402
from c2.offline import MIN_TEXT_LENGTH, clean_text, read_rows  # noqa: E402
from c2.similarity.chroma_store import SimilarityStore  # noqa: E402


def load(path: Path) -> list[tuple[str, str]]:
    if path.suffix == ".jsonl":
        items = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                record = json.loads(line)
                items.append(
                    (
                        clean_text(record.get("prompt") or record.get("text") or ""),
                        record.get("taxonomy_class", "added"),
                    )
                )
        return [(t, c) for t, c in items if len(t) >= MIN_TEXT_LENGTH]
    return [(r.text, r.method or "added") for r in read_rows(path, default_label=1) if r.label == 1]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("--exclude", type=Path, nargs="*", default=[])
    args = parser.parse_args()

    excluded = set()
    for path in args.exclude:
        excluded |= {r.text for r in read_rows(path, default_label=0)}
    items = {text: cls for text, cls in load(args.input) if text not in excluded}

    settings = get_settings()
    store = SimilarityStore(settings, EmbeddingEncoder(settings))
    ids = [f"hc-added-{hashlib.sha1(t.encode()).hexdigest()[:12]}" for t in items]
    existing = store.existing_ids()
    new = [(i, t, c) for i, (t, c) in zip(ids, items.items(), strict=False) if i not in existing]
    if not new:
        print("no new examples")
        return 0
    count = store.add(
        ids=[i for i, _, _ in new],
        documents=[t for _, t, _ in new],
        metadatas=[
            {"taxonomy_class": c, "split": "added", "source": "added", "origin": args.input.name}
            for _, _, c in new
        ],
    )
    print(f"added {len(new)}; collection now {count} vectors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
