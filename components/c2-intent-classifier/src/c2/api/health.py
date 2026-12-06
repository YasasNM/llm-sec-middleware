from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends

from c2.auth import require_gateway
from c2.config import get_settings, get_thresholds

router = APIRouter()


@router.get("/health")
def health() -> dict:
    """ok = both branches up; degraded = one up; not_ready = none (every request fails safe)."""
    from c2.runtime import get_runtime

    runtime = get_runtime()
    settings = get_settings()
    classifier_ok = runtime.classifier.status == "ok"
    chroma_ok = runtime.similarity.status == "ok"
    status = (
        "ok"
        if classifier_ok and chroma_ok
        else "degraded"
        if classifier_ok or chroma_ok
        else "not_ready"
    )
    return {
        "status": status,
        "service": settings.service_name,
        "model_version": settings.model_version,
        "chroma": runtime.similarity.status,
        "embedder": runtime.similarity.encoder.status,
        "classifier": runtime.classifier.status,
        "vectors": runtime.similarity.vector_count,
        "outbox_pending": runtime.events.pending_count(),
    }


@router.get("/info", dependencies=[Depends(require_gateway)])
def info() -> dict:
    from c2.runtime import get_runtime

    runtime = get_runtime()
    settings = get_settings()
    return {
        "model_version": settings.model_version,
        "classifier": runtime.classifier.status,
        "classifier_error": runtime.classifier.error,
        "chroma": runtime.similarity.status,
        "chroma_error": runtime.similarity.error,
        "embedder": runtime.similarity.encoder.status,
        "vectors": runtime.similarity.vector_count,
        "max_length": settings.max_length,
        "max_chunks": settings.max_chunks,
        "always_run_classifier": settings.always_run_classifier,
        "thresholds": asdict(get_thresholds()),
    }
