from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends

from c2.auth import require_gateway
from c2.config import get_settings, get_thresholds
from c2.events import build_event
from c2.pipeline import run_cascade
from c2.schemas import C2Input, C2Output

router = APIRouter()
log = logging.getLogger("c2.classify")


@router.post("/v1/classify", response_model=C2Output)
async def classify(req: C2Input, _caller: str = Depends(require_gateway)) -> C2Output:
    from c2.runtime import get_runtime

    runtime = get_runtime()
    settings = get_settings()
    start = time.perf_counter()

    result = await asyncio.to_thread(
        run_cascade,
        req.prompt,
        runtime.similarity,
        runtime.classifier,
        get_thresholds(),
        settings.always_run_classifier,
        settings.overlap_branches,
    )
    decision = result.decision
    out = C2Output(
        request_id=req.request_id,
        c2_verdict=decision.verdict,  # type: ignore[arg-type]
        c2_score=decision.score,
        method=decision.method,  # type: ignore[arg-type]
        nearest_attack_ids=result.similarity.nearest_ids,
        nearest_scores=result.similarity.nearest_scores,
        degraded=decision.degraded,
        latency_ms=int((time.perf_counter() - start) * 1000),
        model_version=settings.model_version,
    )
    runtime.verdicts.write(req, out, result.similarity, result.classifier, decision.band)
    if decision.method == "fail_safe":
        # IR4: an infrastructure failure must never count against the user.
        log.critical("fail_safe request_id=%s: both branches down", req.request_id)
    else:
        runtime.events.send(build_event(req, out))
    return out
