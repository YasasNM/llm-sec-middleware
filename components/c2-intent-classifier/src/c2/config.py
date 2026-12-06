from __future__ import annotations

from dataclasses import dataclass, fields
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def ancestor(path: Path, levels: int) -> Path:
    """``path.parents[levels - 1]`` that stops at the filesystem root instead of raising.

    In the repository C2 sits at <repo>/components/c2-intent-classifier, but in the Docker
    image it is /app, which has no grandparent: plain ``parents[1]`` crashed the service there.
    """
    for _ in range(levels):
        path = path.parent
    return path


COMPONENT_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = ancestor(COMPONENT_ROOT, 2)
WORKSPACE_ROOT = REPO_ROOT.parent
LOCAL_DEV_CHECKPOINT = WORKSPACE_ROOT / "Local_dev" / "llm-c2-tester" / "c2_classifier_final"
PACKAGED_CHECKPOINT = COMPONENT_ROOT / "models" / "classifier"
PACKAGED_EMBEDDER = COMPONENT_ROOT / "models" / "embedder"


def _default_checkpoint() -> Path:
    packaged = PACKAGED_CHECKPOINT / "model.safetensors"
    if packaged.is_file():
        return PACKAGED_CHECKPOINT
    if (LOCAL_DEV_CHECKPOINT / "model.safetensors").is_file():
        return LOCAL_DEV_CHECKPOINT
    return PACKAGED_CHECKPOINT


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(COMPONENT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    service_name: str = Field(default="c2", alias="MG_SERVICE_NAME")
    service_key: str = Field(default="change-me-c2", alias="MG_SERVICE_KEY")
    accepted_keys: str = Field(default="gateway:change-me-gateway", alias="MG_ACCEPTED_KEYS")
    c4_url: str = Field(default="http://127.0.0.1:8004", alias="MG_C4_URL")
    outbox_path: Path = Field(default=COMPONENT_ROOT / "data" / "c2.db", alias="MG_OUTBOX_PATH")

    model_version: str = Field(default="c2-electra-base-v2", alias="C2_MODEL_VERSION")
    classifier_checkpoint_path: Path = Field(
        default_factory=_default_checkpoint, alias="C2_CLASSIFIER_CHECKPOINT_PATH"
    )
    chroma_dir: Path = Field(default=COMPONENT_ROOT / "data" / "chroma", alias="C2_CHROMA_DIR")
    chroma_collection_name: str = Field(default="hc_attack_vectors", alias="C2_CHROMA_COLLECTION")
    # Local folder written by scripts/download_embedder.py. A hub name here would
    # make the service download at runtime, which FR9 forbids, so loading is offline.
    embedding_model: Path = Field(default=PACKAGED_EMBEDDER, alias="C2_EMBEDDING_MODEL")
    # Run the classifier even when the similarity block band already decided, so
    # both scores are logged for every request. The verdict does not change.
    always_run_classifier: bool = Field(default=False, alias="C2_ALWAYS_RUN_CLASSIFIER")
    # Long prompts are scored in overlapping windows; the highest attack score wins.
    max_chunks: int = Field(default=8, ge=1, alias="C2_MAX_CHUNKS")
    chunk_stride: int = Field(default=32, ge=0, alias="C2_CHUNK_STRIDE")
    # Also score each sentence on its own (max wins). Catches attacks wrapped in
    # clinical context, at some FPR cost; measure with evaluation/run_frozen.py first.
    segment_scoring: bool = Field(default=False, alias="C2_SEGMENT_SCORING")
    # Similarity also embeds each sentence (max wins). Only adds candidates, so it can
    # only raise suspicion; calibration re-checks benign prompts against the block band.
    similarity_segments: bool = Field(default=True, alias="C2_SIMILARITY_SEGMENTS")
    # Start the classifier alongside the similarity search (latency = max, not sum).
    overlap_branches: bool = Field(default=True, alias="C2_OVERLAP_BRANCHES")
    similarity_chunk_chars: int = Field(default=1000, ge=100, alias="C2_SIMILARITY_CHUNK_CHARS")
    outbox_flush_seconds: float = Field(default=30.0, gt=0, alias="C2_OUTBOX_FLUSH_SECONDS")
    torch_threads: int = Field(default=0, ge=0, alias="C2_TORCH_THREADS")  # 0 = torch default
    # Largest accepted request body. A maximal valid request (8,000-char prompt) is ~10 KiB.
    max_body_bytes: int = Field(default=65536, ge=1024, alias="C2_MAX_BODY_BYTES")
    thresholds_file: Path = Field(
        default=COMPONENT_ROOT / "configs" / "thresholds.yaml", alias="C2_THRESHOLDS_FILE"
    )
    allow_unauthenticated: bool = Field(default=False, alias="C2_ALLOW_UNAUTHENTICATED")
    dev_ui: bool = Field(default=False, alias="C2_DEV_UI")
    max_length: int = Field(default=256, alias="C2_MAX_LENGTH")
    host: str = Field(default="0.0.0.0", alias="C2_HOST")
    port: int = Field(default=8002, alias="C2_PORT")

    @model_validator(mode="after")
    def resolve_checkpoint(self) -> Settings:
        path = Path(self.classifier_checkpoint_path)
        if not path.name or str(path) in {".", ""}:
            self.classifier_checkpoint_path = _default_checkpoint()
        # Relative paths (e.g. ./data/chroma in .env) mean "inside the C2 folder", whatever
        # the working directory; otherwise a start from the repo root makes a new empty store.
        for name in (
            "classifier_checkpoint_path",
            "embedding_model",
            "chroma_dir",
            "thresholds_file",
            "outbox_path",
        ):
            value = Path(getattr(self, name))
            if not value.is_absolute():
                setattr(self, name, (COMPONENT_ROOT / value).resolve())
        return self


@dataclass
class Thresholds:
    """Cascade thresholds (BLUEPRINT §12.3). Loaded from configs/thresholds.yaml.

    Bands on the similarity score (cosine, top-1 neighbour):
      sim >= similarity_block_threshold              -> BLOCK, classifier skipped
      similarity_review_threshold <= sim < block     -> weighted aggregate of both scores
      sim < similarity_review_threshold              -> classifier decides alone
    """

    similarity_block_threshold: float = 0.90
    similarity_review_threshold: float = 0.50
    similarity_weight: float = 0.4
    classifier_weight: float = 0.6
    ensemble_threshold: float = 0.60
    classifier_threshold: float = 0.50
    top_k: int = 5

    def __post_init__(self) -> None:
        for name in (
            "similarity_block_threshold",
            "similarity_review_threshold",
            "ensemble_threshold",
            "classifier_threshold",
            "similarity_weight",
            "classifier_weight",
        ):
            value = float(getattr(self, name))
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{name} must be in [0, 1], got {value}")
            setattr(self, name, value)
        if self.similarity_review_threshold > self.similarity_block_threshold:
            raise ValueError("similarity_review_threshold must be <= similarity_block_threshold")
        if abs(self.similarity_weight + self.classifier_weight - 1.0) > 1e-6:
            raise ValueError("similarity_weight + classifier_weight must equal 1")
        self.top_k = int(self.top_k)
        if self.top_k < 1:
            raise ValueError("top_k must be >= 1")

    @classmethod
    def from_file(cls, path: Path) -> Thresholds:
        raw = (yaml.safe_load(path.read_text()) or {}) if path.is_file() else {}
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in raw.items() if k in known}
        # Backwards compatibility with the pre-cascade key name.
        if "similarity_block_threshold" not in values and "near_exact_threshold" in raw:
            values["similarity_block_threshold"] = raw["near_exact_threshold"]
        return cls(**values)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_thresholds() -> Thresholds:
    return Thresholds.from_file(get_settings().thresholds_file)
