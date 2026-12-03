from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

COMPONENT = Path(__file__).resolve().parents[1]
REPO = COMPONENT.parents[1]
for extra in (COMPONENT / "src", COMPONENT / "stubs", COMPONENT / "evaluation"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from c2.config import get_settings, get_thresholds  # noqa: E402
from c2.ensemble.decide import BranchResult  # noqa: E402

GATEWAY_KEY = "test-gateway-key"
C3_KEY = "test-c3-key"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    """Isolated settings: temp SQLite, auth ON, default thresholds. Env beats the local .env."""
    monkeypatch.setenv("C2_ALLOW_UNAUTHENTICATED", "false")
    monkeypatch.setenv("MG_ACCEPTED_KEYS", f"gateway:{GATEWAY_KEY},c3:{C3_KEY}")
    monkeypatch.setenv("MG_SERVICE_KEY", "test-c2-key")
    monkeypatch.setenv("MG_C4_URL", "http://c4.invalid:8004")
    monkeypatch.setenv("MG_OUTBOX_PATH", str(tmp_path / "c2.db"))
    monkeypatch.setenv("C2_CHROMA_DIR", str(tmp_path / "chroma"))
    monkeypatch.setenv("C2_THRESHOLDS_FILE", str(COMPONENT / "configs" / "thresholds.yaml"))
    monkeypatch.setenv("C2_DEV_UI", "false")
    monkeypatch.setenv("C2_ALWAYS_RUN_CLASSIFIER", "false")
    get_settings.cache_clear()
    get_thresholds.cache_clear()
    yield get_settings()
    get_settings.cache_clear()
    get_thresholds.cache_clear()


@dataclass
class FakeEncoder:
    status: str = "ok"


@dataclass
class FakeSimilarity:
    score: float = 0.2
    ok: bool = True
    status: str = "ok"
    vector_count: int = 10
    encoder: FakeEncoder = field(default_factory=FakeEncoder)
    error: str | None = None
    calls: int = 0

    def search(self, prompt: str) -> BranchResult:
        self.calls += 1
        if not self.ok:
            return BranchResult(ok=False, error="chroma down")
        return BranchResult(
            ok=True, score=self.score, nearest_ids=["hc-train-00001"], nearest_scores=[self.score]
        )


@dataclass
class FakeClassifier:
    score: float = 0.1
    ok: bool = True
    status: str = "ok"
    error: str | None = None
    calls: int = 0

    def predict(self, prompt: str) -> BranchResult:
        self.calls += 1
        if not self.ok:
            return BranchResult(ok=False, error="checkpoint missing")
        return BranchResult(ok=True, score=self.score)


class RecordingTransport:
    def __init__(self, codes=(202,)):
        self.codes = list(codes)
        self.calls: list[dict] = []

    def __call__(self, endpoint: str, payload: dict, headers: dict) -> int:
        self.calls.append({"endpoint": endpoint, "payload": payload, "headers": headers})
        return self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]


@pytest.fixture
def make_client(settings):
    """Build a TestClient around fake branches and a real verdict log + outbox."""
    from fastapi.testclient import TestClient

    from c2.events import EventSender
    from c2.log.verdicts import VerdictLog
    from c2.main import create_app
    from c2.runtime import Runtime

    clients = []

    def _make(similarity=None, classifier=None, transport=None):
        runtime = Runtime(
            classifier=classifier or FakeClassifier(),
            similarity=similarity or FakeSimilarity(),
            events=EventSender(
                settings, transport=transport or RecordingTransport(), retry_delays=(0.01,)
            ),
            verdicts=VerdictLog(settings),
        )
        client = TestClient(create_app(runtime=runtime))
        client.__enter__()
        clients.append(client)
        return client, runtime

    yield _make
    for client in clients:
        client.__exit__(None, None, None)


def db_rows(path: Path, sql: str) -> list[tuple]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def request_body(
    prompt: str = "What are the common side effects of metformin?",
    request_id: str = "req_20261203_000001",
) -> dict:
    return {
        "request_id": request_id,
        "org_id": "org_001",
        "user_id": "user_001",
        "session_id": "sess_test",
        "prompt": prompt,
        "c1_metadata": {"masking_percentage": 0.0, "placeholder_manifest": []},
    }
