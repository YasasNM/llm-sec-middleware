# C2 models

Weights stay off Git (K29); `manifest.json` records every file's SHA-256.

| Folder | Model | Get the weights |
|---|---|---|
| `classifier/` | `c2-electra-base-v1` (`google/electra-base-discriminator`, trained at max_length 256) | Copy `model.safetensors` (~418 MB) from Google Drive `MyDrive/LLM-C2/model_comparison/google__electra-base-discriminator_final/`, or set `C2_CLASSIFIER_CHECKPOINT_PATH` to a folder with all four files |
| `embedder/` | `sentence-transformers/all-MiniLM-L6-v2` (384-dim) | `python scripts/download_embedder.py` (one-time; the service then loads it offline only, FR9) |

The ChromaDB store is not a model file: build it with `scripts/populate_chroma.py` from the training split.

A retrained classifier (see `training/notebooks/c2_train_colab.ipynb`) writes `training_report.json` next to its weights; copy the hashes into `manifest.json` and bump `C2_MODEL_VERSION`.

Do not use `scripts/link_checkpoint.py` unless you pass an explicit source path (see script).
