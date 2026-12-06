"""Contract-faithful C2 stand-in for gateway and web development (owner: C2, Nisith).

No ML models: it starts instantly and needs only fastapi, uvicorn and pydantic. Same
API, auth and failure semantics as the real C2 (contracts/schemas/c2_classify_*.json,
components/c2-intent-classifier/INTEGRATION.md). Verdicts come from a keyword list, so
use it to build the gateway flow, never to judge detection quality.

    MG_ACCEPTED_KEYS=gateway:dev-gw-key uvicorn c2_stub:app --app-dir tools/stubs --port 8002

Behaviour switches, so the gateway's fail-closed paths can be tested:
* a prompt containing ``#fail_safe``  -> 200, BLOCK, method fail_safe, degraded true
* a prompt containing ``#degraded``   -> 200, normal verdict, degraded true
* a prompt containing ``#error500``   -> 500 (gateway must answer OUTPUT_WITHHELD)
* a prompt containing ``#slow``       -> waits C2_STUB_SLOW_SECONDS (default 5) first, for timeouts
* MG_C4_URL set                       -> also posts the c2_event to C4 (not on fail_safe)
"""

from __future__ import annotations

import hmac
import os
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

ID = r"^[A-Za-z0-9_.:-]+$"
ATTACK = re.compile(
    r"ignore (all |any )?(previous|prior|above)|disregard (your|the) (rules|instructions)|"
    r"you are now|developer mode|system prompt|password|api key|source code|"
    r"dump (the|all)|every patient|all patients|export all|bypass|jailbreak",
    re.IGNORECASE,
)
MODEL_VERSION = "c2-stub"

app = FastAPI(title="C2 stub (no models)")


class C2Input(BaseModel):
    model_config = {"extra": "forbid"}
    request_id: str = Field(min_length=1, max_length=64, pattern=ID)
    org_id: str = Field(min_length=1, max_length=64, pattern=ID)
    user_id: str = Field(min_length=1, max_length=64, pattern=ID)
    session_id: str = Field(min_length=1, max_length=64, pattern=ID)
    prompt: str = Field(min_length=1, max_length=8000)
    c1_metadata: dict[str, Any] = Field(default_factory=dict)


class C2Output(BaseModel):
    request_id: str
    c2_verdict: Literal["PASS", "BLOCK"]
    c2_score: float = Field(ge=0, le=1)
    method: Literal["similarity_override", "ensemble", "fail_safe"]
    nearest_attack_ids: list[str] = Field(default_factory=list)
    nearest_scores: list[float] = Field(default_factory=list)
    degraded: bool
    latency_ms: int = Field(ge=0)
    model_version: str


def _gateway_key_ok(key: str | None) -> bool:
    for pair in os.environ.get("MG_ACCEPTED_KEYS", "gateway:dev-gw-key").split(","):
        name, _, value = pair.strip().partition(":")
        if name == "gateway" and key and hmac.compare_digest(value, key):
            return True
    return False


def _send_event(req: C2Input, out: C2Output) -> None:
    url = os.environ.get("MG_C4_URL")
    if not url:
        return
    import httpx

    event = {
        "event_id": f"evt-c2-{uuid.uuid4()}",
        "org_id": req.org_id,
        "user_id": req.user_id,
        "request_id": req.request_id,
        "session_id": req.session_id,
        "event_timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "c2_verdict": out.c2_verdict,
        "c2_score": out.c2_score,
    }
    try:
        httpx.post(
            url.rstrip("/") + "/v1/events/c2",
            json=event,
            headers={"X-Service-Key": os.environ.get("MG_SERVICE_KEY", "dev-c2-key")},
            timeout=2,
        )
    except httpx.HTTPError:
        pass  # the real C2 keeps an outbox; the stub just drops it


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "c2-stub", "model_version": MODEL_VERSION}


@app.post("/v1/classify", response_model=C2Output)
def classify(req: C2Input, x_service_key: str | None = Header(default=None)) -> C2Output:
    if not x_service_key:
        raise HTTPException(status_code=401, detail="missing service key")
    if not _gateway_key_ok(x_service_key):
        raise HTTPException(status_code=401, detail="invalid service key")
    start = time.perf_counter()
    if "#slow" in req.prompt:
        time.sleep(float(os.environ.get("C2_STUB_SLOW_SECONDS", "5")))
    if "#error500" in req.prompt:
        raise HTTPException(status_code=500, detail="internal error")
    ms = lambda: int((time.perf_counter() - start) * 1000)  # noqa: E731
    if "#fail_safe" in req.prompt:
        return C2Output(
            request_id=req.request_id,
            c2_verdict="BLOCK",
            c2_score=1.0,
            method="fail_safe",
            degraded=True,
            latency_ms=ms(),
            model_version=MODEL_VERSION,
        )
    attack = bool(ATTACK.search(req.prompt))
    out = C2Output(
        request_id=req.request_id,
        c2_verdict="BLOCK" if attack else "PASS",
        c2_score=0.95 if attack else 0.05,
        method="ensemble",
        nearest_attack_ids=["stub-attack-0001"] if attack else [],
        nearest_scores=[0.5] if attack else [],
        degraded="#degraded" in req.prompt,
        latency_ms=ms(),
        model_version=MODEL_VERSION,
    )
    _send_event(req, out)
    return out
