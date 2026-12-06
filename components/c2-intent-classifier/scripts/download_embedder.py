#!/usr/bin/env python3
"""Download the sentence-transformer once into models/embedder/ (gitignored weights, K29).

The service loads it offline only (FR9). After downloading, the script prints the
SHA-256 of every file; record them in models/manifest.json.

    python scripts/download_embedder.py                      # all-MiniLM-L6-v2
    python scripts/download_embedder.py --model BAAI/bge-small-en-v1.5
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

COMPONENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPONENT / "src"))

from c2.offline import sha256_file  # noqa: E402

DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--revision", default=None, help="pin a hub commit for reproducibility")
    parser.add_argument("--out", type=Path, default=COMPONENT / "models" / "embedder")
    args = parser.parse_args()

    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(args.model, revision=args.revision, device="cpu")
    args.out.mkdir(parents=True, exist_ok=True)
    model.save(str(args.out))
    dim = model.get_sentence_embedding_dimension()

    files = []
    for path in sorted(p for p in args.out.rglob("*") if p.is_file()):
        files.append(
            {
                "path": str(path.relative_to(COMPONENT / "models")),
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }
        )
    summary = {
        "model": args.model,
        "revision": args.revision,
        "dimension": dim,
        "saved_to": str(args.out),
        "files": files,
    }
    print(json.dumps(summary, indent=2))
    print("\nAdd the 'embedder' entries above to models/manifest.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
