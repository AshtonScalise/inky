"""Verify and apply Attendee webhooks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import threading
import time

from .chat_format import comparable, for_platform
from .providers.attendee import parse_utterance, platform_from_url
from .store import ENDED_STATES, Store

log = logging.getLogger("inky.webhooks")


def sign(payload: dict, secret: bytes) -> str:
    """Attendee's scheme: HMAC-SHA256 over key-sorted, compact JSON (UTF-8, no ASCII escaping), base64."""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return base64.b64encode(hmac.new(secret, canonical.encode("utf-8"), hashlib.sha256).digest()).decode()


def verify(payload: dict, signature: str | None, secret: bytes) -> bool:
    if not signature or not secret:
        return False
    # compare as bytes: compare_digest raises on non-ASCII str, which would turn a bad header into a 500
    return hmac.compare_digest(signature.encode("utf-8", "replace"), sign(payload, secret).encode("ascii"))


class SentChatTracker:
    """Remembers what the bot recently said in chat, so its own messages can be recognised when they come
    back as webhooks (Attendee disguises the bot's display name, so names can't be trusted).

    Entries expire after `ttl_s`: an echo arrives within seconds, and a stale entry could otherwise make a
    human who later types the same text (e.g. "Yes?") look like the bot."""

    def __init__(self, ttl_s: float = 120.0, clock=time.monotonic):
        self.ttl_s = ttl_s
        self._clock = clock
        self._pending: dict[str, list[tuple[float, str]]] = {}
        self._lock = threading.Lock()

    def _live(self, meeting_id: str) -> list[tuple[float, str]]:
        now = self._clock()
        items = [(t, s) for t, s in self._pending.get(meeting_id, []) if now - t < self.ttl_s]
        if items:
            self._pending[meeting_id] = items
        else:
            self._pending.pop(meeting_id, None)
        return items

    def remember(self, meeting_id: str, text: str) -> None:
        with self._lock:
            self._live(meeting_id)
            self._pending.setdefault(meeting_id, []).append((self._clock(), comparable(text)))

    def claim(self, meeting_id: str, text: str) -> bool:
        """True (and the entry is used up) if the bot recently sent this text."""
        with self._lock:
            items, wanted = self._live(meeting_id), comparable(text)
            for i, (_, s) in enumerate(items):
                if s == wanted:
                    del items[i]
                    return True
            return False

    def clear(self, meeting_id: str) -> None:
        with self._lock:
            self._pending.pop(meeting_id, None)


def send_tracked(provider, sent_chat: SentChatTracker, meeting: dict, text: str) -> None:
    """Send a chat message (Markdown, formatted for the meeting's platform) as the bot, remembering it so its echo
    is recognised. If the send fails the entry is dropped again: otherwise a human typing the same text could be
    mistaken for the bot."""
    text = for_platform(platform_from_url(meeting.get("meeting_url") or ""), text)
    sent_chat.remember(meeting["id"], text)
    try:
        provider.send_chat(meeting["provider_bot_id"], text)
    except Exception:
        sent_chat.claim(meeting["id"], text)
        raise


def apply_webhook(store: Store, body: dict, sent_chat: SentChatTracker, wake=None, now: float | None = None) -> str:
    """Apply one webhook to the store, and pass new human speech/chat to the wake service if given.
    Returns a short outcome string for logging/testing.

    The delivery is recorded only after it was processed, so if processing fails Attendee's retry is not
    mistaken for a duplicate. (Processing is idempotent, so a rare double delivery is harmless.)"""
    key = body.get("idempotency_key")
    trigger = body.get("trigger", "")
    bot_id = body.get("bot_id")

    meeting = store.meeting_by_bot(bot_id) if bot_id else None
    if meeting is None:
        return "unknown_bot"
    if key and store.delivery_seen(key):
        return "duplicate"
    try:
        outcome = _apply(store, meeting, trigger, body.get("data") or {}, sent_chat, wake, now, key)
    except _Malformed as exc:
        log.warning("malformed %s webhook for %s: %s", trigger, meeting["id"], exc)
        outcome = "malformed"
    if key:
        store.mark_delivery(key, trigger)
    return outcome


class _Malformed(Exception):
    """A payload we can't make sense of: acknowledged (so Attendee stops retrying) but not applied."""


def _timestamp(data: dict) -> int:
    try:
        return int(data.get("timestamp_ms") or 0)
    except (TypeError, ValueError) as exc:
        raise _Malformed(f"bad timestamp_ms {data.get('timestamp_ms')!r}") from exc


def _apply(store: Store, meeting: dict, trigger: str, data: dict, sent_chat: SentChatTracker, wake,
           now: float | None, key: str | None = None) -> str:
    meeting_id = meeting["id"]
    if not isinstance(data, dict):
        raise _Malformed(f"data is {type(data).__name__}")

    if trigger == "transcript.update":
        try:
            u = parse_utterance(data)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise _Malformed(f"{type(exc).__name__}: {exc}") from exc
        if not u.text:
            return "empty"
        is_new = store.upsert_utterance(meeting_id, u.speaker_name, u.speaker_id, u.speaker_is_host,
                                        u.timestamp_ms, u.duration_ms, u.text, source="webhook")
        if is_new and wake is not None:
            wake.on_utterance(meeting, u.speaker_id, u.speaker_name, u.text, u.timestamp_ms, now or time.time())
        return "utterance_added" if is_new else "utterance_updated"

    if trigger == "bot.state_change":
        new_state = data.get("new_state")
        if new_state:
            store.set_state(meeting_id, new_state)
            just_joined = str(new_state).startswith("joined") and not (meeting.get("state") or "").startswith("joined")
            if just_joined and wake is not None:
                wake.on_joined(meeting_id)
            if new_state in ENDED_STATES:
                sent_chat.clear(meeting_id)
                if wake is not None:
                    wake.forget(meeting_id)
        return f"state:{new_state}"

    if trigger == "chat_messages.update":
        text = data.get("text") or ""
        if not isinstance(text, str):
            raise _Malformed(f"chat text is {type(text).__name__}")
        ts = _timestamp(data)
        sender_id = data.get("sender_uuid")
        known_bot = meeting.get("bot_speaker_id")
        from_bot = (known_bot is not None and sender_id == known_bot) or sent_chat.claim(meeting_id, text)
        if from_bot and sender_id and not known_bot:
            store.set_bot_speaker_id(meeting_id, sender_id)
        is_new = store.add_chat(data.get("id") or key or f"{sender_id}:{ts}", meeting_id,
                                data.get("sender_name"), sender_id, text, ts, from_bot)
        if is_new and not from_bot and wake is not None:
            wake.on_chat(meeting, sender_id, data.get("sender_name"), text, ts, now or time.time())
        return "chat_from_bot" if from_bot else "chat_added"

    return f"ignored:{trigger}"
