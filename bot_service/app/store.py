"""SQLite storage for meetings, transcript lines, chat messages and wake requests.

One connection guarded by a lock: simple and safe for a single-process prototype.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass

ENDED_STATES = ("ended", "fatal_error", "data_deleted")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id              TEXT PRIMARY KEY,           -- our id; equals the provider bot id
    provider        TEXT NOT NULL,
    provider_bot_id TEXT NOT NULL UNIQUE,
    meeting_url     TEXT NOT NULL,
    bot_name        TEXT,
    state           TEXT NOT NULL,
    bot_speaker_id  TEXT,                       -- the bot's own participant/sender id, once known
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    ended_at        REAL
);
CREATE TABLE IF NOT EXISTS utterances (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id    TEXT NOT NULL REFERENCES meetings(id),
    speaker_name  TEXT,
    speaker_id    TEXT NOT NULL,
    speaker_is_host INTEGER,
    timestamp_ms  INTEGER NOT NULL,
    duration_ms   INTEGER,
    text          TEXT NOT NULL,
    source        TEXT NOT NULL,                -- webhook | reconcile
    created_at    REAL NOT NULL,
    updated_at    REAL NOT NULL,
    UNIQUE (meeting_id, speaker_id, timestamp_ms)
);
CREATE INDEX IF NOT EXISTS utterances_by_time ON utterances(meeting_id, timestamp_ms);
CREATE TABLE IF NOT EXISTS chat_messages (
    id            TEXT PRIMARY KEY,             -- provider message id
    meeting_id    TEXT NOT NULL REFERENCES meetings(id),
    sender_name   TEXT,
    sender_id     TEXT,
    text          TEXT NOT NULL,
    timestamp_ms  INTEGER NOT NULL,
    from_bot      INTEGER NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id        TEXT NOT NULL REFERENCES meetings(id),
    speaker_name      TEXT,
    speaker_id        TEXT,
    kind              TEXT NOT NULL,            -- leading | trailing | followup | chat
    question          TEXT NOT NULL,
    wake_timestamp_ms INTEGER NOT NULL,
    context_json      TEXT NOT NULL,            -- transcript lines just before the wake word
    status            TEXT NOT NULL,            -- pending | running | answered | failed | cancelled | heard (no agent)
    answer            TEXT,
    created_at        REAL NOT NULL,
    completed_at      REAL
);
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    idempotency_key TEXT PRIMARY KEY,
    trigger         TEXT NOT NULL,
    received_at     REAL NOT NULL
);
"""


@dataclass
class Utterance:
    id: int
    meeting_id: str
    speaker_name: str | None
    speaker_id: str
    timestamp_ms: int
    duration_ms: int | None
    text: str

    def as_dict(self) -> dict:
        return {"id": self.id, "speaker": self.speaker_name, "speaker_id": self.speaker_id,
                "timestamp_ms": self.timestamp_ms, "duration_ms": self.duration_ms, "text": self.text}


class Store:
    def __init__(self, path: str = ":memory:"):
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def _all(self, sql: str, params=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def _one(self, sql: str, params=()) -> dict | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def _write(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    # ---------- meetings ----------
    def create_meeting(self, meeting_id: str, provider: str, provider_bot_id: str, meeting_url: str,
                       bot_name: str | None, state: str) -> None:
        now = time.time()
        self._write("INSERT OR IGNORE INTO meetings (id, provider, provider_bot_id, meeting_url, bot_name, state,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (meeting_id, provider, provider_bot_id, meeting_url, bot_name, state, now, now))

    def get_meeting(self, meeting_id: str) -> dict | None:
        return self._one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))

    def meeting_by_bot(self, provider_bot_id: str) -> dict | None:
        return self._one("SELECT * FROM meetings WHERE provider_bot_id = ?", (provider_bot_id,))

    def list_meetings(self) -> list[dict]:
        return self._all("SELECT * FROM meetings ORDER BY created_at DESC")

    def active_meetings(self) -> list[dict]:
        return self._all(f"SELECT * FROM meetings WHERE state NOT IN ({','.join('?' * len(ENDED_STATES))})",
                         ENDED_STATES)

    def set_state(self, meeting_id: str, state: str) -> None:
        now = time.time()
        self._write("UPDATE meetings SET state = ?, updated_at = ?, ended_at = COALESCE(ended_at, ?) WHERE id = ?",
                    (state, now, now if state in ENDED_STATES else None, meeting_id))

    def set_bot_speaker_id(self, meeting_id: str, speaker_id: str) -> None:
        self._write("UPDATE meetings SET bot_speaker_id = ? WHERE id = ? AND bot_speaker_id IS NULL",
                    (speaker_id, meeting_id))

    # ---------- webhook idempotency ----------
    def delivery_seen(self, idempotency_key: str) -> bool:
        return self._one("SELECT 1 FROM webhook_deliveries WHERE idempotency_key = ?", (idempotency_key,)) is not None

    def mark_delivery(self, idempotency_key: str, trigger: str) -> None:
        self._write("INSERT OR IGNORE INTO webhook_deliveries (idempotency_key, trigger, received_at) VALUES (?, ?, ?)",
                    (idempotency_key, trigger, time.time()))

    # ---------- utterances ----------
    def upsert_utterance(self, meeting_id: str, speaker_name: str | None, speaker_id: str, speaker_is_host: bool | None,
                         timestamp_ms: int, duration_ms: int | None, text: str, source: str) -> bool:
        """Insert a transcript line, or update its text if the same line arrives again. Returns True if new."""
        now = time.time()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id, text FROM utterances WHERE meeting_id = ? AND speaker_id = ? AND timestamp_ms = ?",
                (meeting_id, speaker_id, timestamp_ms),
            ).fetchone()
            if existing:
                if existing["text"] != text:
                    self._conn.execute("UPDATE utterances SET text = ?, duration_ms = ?, updated_at = ? WHERE id = ?",
                                       (text, duration_ms, now, existing["id"]))
                    self._conn.commit()
                return False
            self._conn.execute(
                "INSERT INTO utterances (meeting_id, speaker_name, speaker_id, speaker_is_host, timestamp_ms, duration_ms,"
                " text, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (meeting_id, speaker_name, speaker_id, None if speaker_is_host is None else int(speaker_is_host),
                 timestamp_ms, duration_ms, text, source, now, now),
            )
            self._conn.commit()
            return True

    def transcript(self, meeting_id: str, *, since_ms: int | None = None, until_ms: int | None = None,
                   last_minutes: float | None = None, last_n: int | None = None, speaker: str | None = None,
                   contains: str | None = None, include_bot: bool = False,
                   now_ms: int | None = None) -> list[Utterance]:
        """Transcript lines in time order, with optional filters.

        last_minutes counts back from now_ms (default: the current time).
        last_n keeps only the most recent n lines after the other filters.
        speaker / contains match the speaker name / the text, case-insensitively (substring).
        """
        clauses = ["meeting_id = ?"]
        params: list = [meeting_id]
        if since_ms is not None:
            clauses.append("timestamp_ms >= ?")
            params.append(since_ms)
        if until_ms is not None:
            clauses.append("timestamp_ms <= ?")
            params.append(until_ms)
        if last_minutes is not None:
            ref = now_ms if now_ms is not None else int(time.time() * 1000)
            clauses.append("timestamp_ms >= ?")
            params.append(ref - int(last_minutes * 60_000))
        if speaker:
            clauses.append("LOWER(COALESCE(speaker_name, '')) LIKE ?")
            params.append(f"%{speaker.lower()}%")
        if contains:
            clauses.append("INSTR(LOWER(text), ?) > 0")  # INSTR, not LIKE: '%' and '_' in a query are literal
            params.append(contains.lower())
        if not include_bot:
            clauses.append("speaker_id IS NOT (SELECT bot_speaker_id FROM meetings WHERE id = ?)")
            params.append(meeting_id)
        sql = "SELECT * FROM utterances WHERE " + " AND ".join(clauses)
        if last_n is not None:
            sql = f"SELECT * FROM ({sql} ORDER BY timestamp_ms DESC, id DESC LIMIT ?)"
            params.append(last_n)
        rows = self._all(sql + " ORDER BY timestamp_ms ASC, id ASC", params)
        return [Utterance(r["id"], r["meeting_id"], r["speaker_name"], r["speaker_id"], r["timestamp_ms"],
                          r["duration_ms"], r["text"]) for r in rows]

    # ---------- chat ----------
    def add_chat(self, message_id: str, meeting_id: str, sender_name: str | None, sender_id: str | None, text: str,
                 timestamp_ms: int, from_bot: bool) -> bool:
        cur = self._write("INSERT OR IGNORE INTO chat_messages (id, meeting_id, sender_name, sender_id, text,"
                          " timestamp_ms, from_bot, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (message_id, meeting_id, sender_name, sender_id, text, timestamp_ms, int(from_bot),
                           time.time()))
        return cur.rowcount == 1

    def chat(self, meeting_id: str, include_bot: bool = True) -> list[dict]:
        bot_filter = "" if include_bot else " AND from_bot = 0"
        return self._all(f"SELECT * FROM chat_messages WHERE meeting_id = ?{bot_filter} ORDER BY timestamp_ms ASC",
                         (meeting_id,))

    # ---------- wake requests ----------
    def add_request(self, meeting_id: str, speaker_name: str | None, speaker_id: str | None, kind: str, question: str,
                    wake_timestamp_ms: int, context: list[dict]) -> int:
        cur = self._write("INSERT INTO requests (meeting_id, speaker_name, speaker_id, kind, question, wake_timestamp_ms,"
                          " context_json, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                          (meeting_id, speaker_name, speaker_id, kind, question, wake_timestamp_ms,
                           json.dumps(context, ensure_ascii=False), time.time()))
        return cur.lastrowid

    def requests(self, meeting_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM requests WHERE meeting_id = ? ORDER BY id", (meeting_id,))
        for r in rows:
            r["context"] = json.loads(r.pop("context_json"))
        return rows

    def update_request(self, request_id: int, status: str, answer: str | None = None) -> bool:
        """Set a request's status. A cancelled request is never changed; returns False in that case."""
        done = time.time() if status in ("answered", "failed", "cancelled", "heard") else None
        cur = self._write("UPDATE requests SET status = ?, answer = COALESCE(?, answer),"
                          " completed_at = COALESCE(?, completed_at) WHERE id = ? AND status != 'cancelled'",
                          (status, answer, done, request_id))
        return cur.rowcount == 1

    def fail_open_requests(self, reason: str) -> int:
        """Mark every pending/running request as failed (service shutting down or restarting)."""
        return self._write("UPDATE requests SET status = 'failed', answer = COALESCE(answer, ?), completed_at = ?"
                           " WHERE status IN ('pending', 'running')", (reason, time.time())).rowcount

    def cancel_requests(self, meeting_id: str, speaker_id: str) -> int:
        return self._write("UPDATE requests SET status = 'cancelled', completed_at = ? WHERE meeting_id = ?"
                           " AND speaker_id = ? AND status IN ('pending', 'running')",
                           (time.time(), meeting_id, speaker_id)).rowcount


def format_line(timestamp_ms: int, speaker: str | None, text: str) -> str:
    """[HH:MM:SS] Speaker: text (UTC)."""
    return f"[{time.strftime('%H:%M:%S', time.gmtime(timestamp_ms / 1000))}] {speaker or 'Unknown'}: {text}"


def format_transcript(lines: list[Utterance]) -> str:
    return "\n".join(format_line(u.timestamp_ms, u.speaker_name, u.text) for u in lines)
