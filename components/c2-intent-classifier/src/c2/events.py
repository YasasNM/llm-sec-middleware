"""C2 event to C4 (contract ``c2_event``) with a SQLite outbox.

* ``send()`` stores the event as ``pending`` and queues it; it never blocks the request.
* One worker thread delivers with 3 attempts and backoff (CONTRACTS §2).
* A sweep every ``C2_OUTBOX_FLUSH_SECONDS`` (and once at start-up) re-queues
  ``pending`` rows, so events written while C4 was down are delivered later.
* ``202`` accepted and ``200`` duplicate both count as delivered. A non-retryable
  ``4xx`` (bad key, bad payload) is marked ``rejected`` and logged, not retried forever.
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from c2.config import Settings, get_settings
from c2.schemas import C2Event, C2Input, C2Output

log = logging.getLogger("c2.events")

RETRY_DELAYS = (0.5, 2.0, 5.0)
RETRYABLE_4XX = {408, 425, 429}

Transport = Callable[[str, dict, dict], int]


def now_utc() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_event_id() -> str:
    return f"evt-c2-{uuid.uuid4()}"


@contextlib.contextmanager
def sqlite_conn(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, timeout=5)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def build_event(req: C2Input, out: C2Output) -> C2Event:
    return C2Event(
        event_id=new_event_id(),
        org_id=req.org_id,
        user_id=req.user_id,
        request_id=req.request_id,
        session_id=req.session_id,
        event_timestamp=now_utc(),
        c2_verdict=out.c2_verdict,
        c2_score=out.c2_score,
    )


def _httpx_transport(endpoint: str, payload: dict, headers: dict) -> int:
    import httpx

    return httpx.post(endpoint, json=payload, headers=headers, timeout=2.0).status_code


class EventSender:
    """Background POST to C4 with a SQLite outbox. Never blocks the request path."""

    def __init__(
        self,
        settings: Settings | None = None,
        transport: Transport | None = None,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
    ) -> None:
        settings = settings or get_settings()
        self.endpoint = f"{settings.c4_url.rstrip('/')}/v1/events/c2"
        self.service_key = settings.service_key
        self.flush_seconds = settings.outbox_flush_seconds
        self.path = Path(settings.outbox_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._transport = transport or _httpx_transport
        self._delays = retry_delays
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._queued: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        with sqlite_conn(self.path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outbox (
                    event_id TEXT PRIMARY KEY,
                    endpoint TEXT,
                    payload_json TEXT,
                    status TEXT,
                    attempts INTEGER,
                    created_at TEXT
                )
                """
            )

    # ---- lifecycle ----

    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        self._threads = [
            threading.Thread(target=self._worker, name="c2-event-worker", daemon=True),
            threading.Thread(target=self._sweeper, name="c2-outbox-sweep", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        self._queue.put(None)
        for thread in self._threads:
            thread.join(timeout)
        self._threads = []

    # ---- public ----

    def send(self, event: C2Event) -> None:
        payload = event.model_dump()
        with sqlite_conn(self.path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO outbox "
                "(event_id, endpoint, payload_json, status, attempts, created_at) "
                "VALUES (?, ?, ?, 'pending', 0, ?)",
                (payload["event_id"], self.endpoint, json.dumps(payload), now_utc()),
            )
        self._enqueue(payload["event_id"])

    def pending_count(self) -> int:
        with sqlite_conn(self.path) as conn:
            row = conn.execute("SELECT COUNT(*) FROM outbox WHERE status = 'pending'").fetchone()
        return int(row[0]) if row else 0

    def flush_pending(self) -> int:
        """Queue every pending event that is not already queued. Returns how many were queued."""
        with sqlite_conn(self.path) as conn:
            ids = [
                r[0]
                for r in conn.execute(
                    "SELECT event_id FROM outbox WHERE status = 'pending' ORDER BY created_at"
                )
            ]
        return sum(self._enqueue(event_id) for event_id in ids)

    def deliver_now(self, event_id: str) -> str:
        """Deliver one stored event synchronously (used by the worker and by tests)."""
        with sqlite_conn(self.path) as conn:
            row = conn.execute(
                "SELECT payload_json, attempts, status FROM outbox WHERE event_id = ?", (event_id,)
            ).fetchone()
        if row is None or row[2] != "pending":
            return row[2] if row else "missing"
        payload, attempts = json.loads(row[0]), int(row[1] or 0)
        status = "pending"
        for index, delay in enumerate(self._delays):
            attempts += 1
            try:
                code = self._transport(self.endpoint, payload, {"X-Service-Key": self.service_key})
            except Exception as exc:  # noqa: BLE001 — network errors are retried
                log.warning("C4 unreachable for %s: %s", event_id, type(exc).__name__)
                code = None
            if code in (200, 202):
                status = "sent"
                break
            if code is not None and 400 <= code < 500 and code not in RETRYABLE_4XX:
                status = "rejected"
                log.error("C4 rejected %s with %s; not retried", event_id, code)
                break
            if index < len(self._delays) - 1 and self._stop.wait(delay):
                break
        with sqlite_conn(self.path) as conn:
            conn.execute(
                "UPDATE outbox SET status = ?, attempts = ? WHERE event_id = ?",
                (status, attempts, event_id),
            )
        return status

    # ---- internals ----

    def _enqueue(self, event_id: str) -> bool:
        with self._lock:
            if event_id in self._queued:
                return False
            self._queued.add(event_id)
        self._queue.put(event_id)
        return True

    def drain(self) -> int:
        """Process everything queued, synchronously (tests, and a final flush on shutdown)."""
        done = 0
        while True:
            try:
                event_id = self._queue.get_nowait()
            except queue.Empty:
                return done
            if event_id is not None:
                self._process(event_id)
                done += 1

    def _process(self, event_id: str) -> None:
        try:
            self.deliver_now(event_id)
        except Exception:  # noqa: BLE001
            log.exception("event delivery crashed for %s", event_id)
        finally:
            with self._lock:
                self._queued.discard(event_id)

    def _worker(self) -> None:
        while not self._stop.is_set():
            event_id = self._queue.get()
            if event_id is None:
                break
            self._process(event_id)

    def _sweeper(self) -> None:
        self.flush_pending()
        while not self._stop.wait(self.flush_seconds):
            try:
                self.flush_pending()
            except Exception:  # noqa: BLE001
                log.exception("outbox sweep failed")
