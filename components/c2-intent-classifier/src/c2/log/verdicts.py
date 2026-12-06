"""Local SQLite verdict log. Ids, scores, verdicts and latency only; never prompt text (NFR3)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from c2.config import Settings
from c2.ensemble.decide import BranchResult
from c2.events import now_utc, sqlite_conn
from c2.schemas import C2Input, C2Output

_COLUMNS = {
    "request_id": "TEXT PRIMARY KEY",
    "org_id": "TEXT",
    "user_id": "TEXT",
    "session_id": "TEXT",
    "ts": "TEXT",
    "c2_verdict": "TEXT",
    "c2_score": "REAL",
    "similarity_score": "REAL",  # NULL when the branch failed
    "probability_score": "REAL",  # NULL when the branch failed or was skipped
    "method": "TEXT",
    # band: known_attack | review | low_similarity | similarity_down | classifier_down | fail_safe
    "band": "TEXT",
    "classifier_ran": "INTEGER",
    "degraded": "INTEGER",
    "nearest_ids": "TEXT",
    "latency_ms": "INTEGER",
    "model_version": "TEXT",
}


class VerdictLog:
    def __init__(self, settings: Settings) -> None:
        self.path = Path(settings.outbox_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            cols = ", ".join(f"{name} {kind}" for name, kind in _COLUMNS.items())
            conn.execute(f"CREATE TABLE IF NOT EXISTS verdicts ({cols})")
            present = {row[1] for row in conn.execute("PRAGMA table_info(verdicts)")}
            for name, kind in _COLUMNS.items():
                if name not in present:  # migrate logs written before the cascade
                    conn.execute(f"ALTER TABLE verdicts ADD COLUMN {name} {kind}")

    def _connect(self):
        return sqlite_conn(self.path)

    def write(
        self,
        req: C2Input,
        out: C2Output,
        similarity: BranchResult,
        classifier: BranchResult,
        band: str,
    ) -> None:
        row = {
            "request_id": req.request_id,
            "org_id": req.org_id,
            "user_id": req.user_id,
            "session_id": req.session_id,
            "ts": now_utc(),
            "c2_verdict": out.c2_verdict,
            "c2_score": out.c2_score,
            "similarity_score": similarity.score if similarity.ok else None,
            "probability_score": classifier.score if classifier.ok else None,
            "method": out.method,
            "band": band,
            "classifier_ran": int(not classifier.skipped),
            "degraded": int(out.degraded),
            "nearest_ids": json.dumps(out.nearest_attack_ids),
            "latency_ms": out.latency_ms,
            "model_version": out.model_version,
        }
        names = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO verdicts ({names}) VALUES ({marks})", tuple(row.values())
            )
