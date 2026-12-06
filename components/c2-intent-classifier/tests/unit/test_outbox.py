"""Event outbox: retry, resend after a C4 outage, no infinite retry on a rejected event."""

import json

import pytest
from conftest import RecordingTransport, db_rows, request_body

from c2.events import EventSender, build_event
from c2.schemas import C2Input, C2Output


def _event(request_id="req_20261203_000001"):
    req = C2Input.model_validate(request_body(request_id=request_id))
    out = C2Output(
        request_id=req.request_id,
        c2_verdict="PASS",
        c2_score=0.1,
        method="ensemble",
        degraded=False,
        latency_ms=5,
        model_version="test",
    )
    return build_event(req, out)


def _status(settings, event_id):
    return db_rows(
        settings.outbox_path, f"SELECT status FROM outbox WHERE event_id = '{event_id}'"
    )[0][0]


@pytest.mark.parametrize("code", [202, 200])
def test_accepted_or_duplicate_counts_as_sent(settings, code):
    transport = RecordingTransport([code])
    sender = EventSender(settings, transport=transport, retry_delays=(0.0,))
    event = _event()
    sender.send(event)
    assert sender.deliver_now(event.event_id) == "sent"
    call = transport.calls[0]
    assert call["endpoint"] == "http://c4.invalid:8004/v1/events/c2"
    assert call["headers"] == {"X-Service-Key": "test-c2-key"}
    assert set(call["payload"]) == {
        "event_id",
        "org_id",
        "user_id",
        "request_id",
        "session_id",
        "event_timestamp",
        "c2_verdict",
        "c2_score",
    }


def test_c4_down_keeps_event_pending_then_flush_delivers(settings):
    transport = RecordingTransport([503, 503, 503, 202])
    sender = EventSender(settings, transport=transport, retry_delays=(0.0, 0.0, 0.0))
    event = _event()
    sender.send(event)
    assert sender.drain() == 1
    assert sender.pending_count() == 1
    assert len(transport.calls) == 3
    # C4 is back: the sweep re-queues and delivers.
    assert sender.flush_pending() == 1
    assert sender.drain() == 1
    assert sender.pending_count() == 0
    assert _status(settings, event.event_id) == "sent"


def test_network_error_is_retried(settings):
    attempts = []

    def flaky(endpoint, payload, headers):
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("refused")
        return 202

    sender = EventSender(settings, transport=flaky, retry_delays=(0.0, 0.0))
    event = _event()
    sender.send(event)
    assert sender.deliver_now(event.event_id) == "sent"


@pytest.mark.parametrize("code", [401, 403, 422])
def test_non_retryable_rejection_is_not_retried_forever(settings, code):
    transport = RecordingTransport([code])
    sender = EventSender(settings, transport=transport, retry_delays=(0.0, 0.0, 0.0))
    event = _event()
    sender.send(event)
    sender.drain()
    assert _status(settings, event.event_id) == "rejected"
    assert len(transport.calls) == 1
    assert sender.flush_pending() == 0


def test_background_worker_delivers(settings):
    import time

    transport = RecordingTransport([202])
    sender = EventSender(settings, transport=transport, retry_delays=(0.0,))
    sender.start()
    try:
        event = _event()
        sender.send(event)
        deadline = time.time() + 3
        while time.time() < deadline and _status(settings, event.event_id) != "sent":
            time.sleep(0.02)
        assert _status(settings, event.event_id) == "sent"
    finally:
        sender.stop()


def test_startup_sweep_resends_events_left_from_previous_run(settings):
    import time

    first = EventSender(settings, transport=RecordingTransport([503]), retry_delays=(0.0,))
    event = _event()
    first.send(event)
    first.deliver_now(event.event_id)
    assert first.pending_count() == 1

    second = EventSender(settings, transport=RecordingTransport([202]), retry_delays=(0.0,))
    second.start()
    try:
        deadline = time.time() + 3
        while time.time() < deadline and second.pending_count():
            time.sleep(0.02)
        assert second.pending_count() == 0
    finally:
        second.stop()


def test_outbox_payload_has_no_prompt_text(settings):
    sender = EventSender(settings, transport=RecordingTransport([202]), retry_delays=(0.0,))
    sender.send(_event())
    payload = json.loads(db_rows(settings.outbox_path, "SELECT payload_json FROM outbox")[0][0])
    assert "prompt" not in payload and "metformin" not in json.dumps(payload)
