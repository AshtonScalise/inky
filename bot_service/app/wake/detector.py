"""Per-meeting wake-word state machine.

Feed it final caption lines (feed) and call tick() regularly; both return events.
Time is passed in explicitly (seconds), so tests can drive it without sleeping.

Per speaker:  IDLE --"Hey Inky, question"--> SETTLING --quiet for settle_s--> emit WakeRequest
              IDLE --"Hey Inky."-----------> ARMED --next line from same speaker--> SETTLING
                                             ARMED --nothing for armed_timeout_s--> emit Prompt(NO_QUESTION_TEXT)
              IDLE --"..., Inky?"----------> emit WakeRequest immediately (question is already complete)
Other speakers' lines never join someone else's question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Union

from .matcher import WakeConfig, find_wake, is_chat_trigger


@dataclass
class WakeRequest:
    meeting_id: str
    speaker_name: str | None
    speaker_id: str
    question: str
    kind: Literal["leading", "trailing", "followup", "chat"]
    wake_timestamp_ms: int            # caption time of the line that held the wake word


@dataclass
class Prompt:
    """The speaker said only the name; ask them to go on."""
    meeting_id: str
    speaker_name: str | None
    speaker_id: str
    text: str = "Yes?"


@dataclass
class Cancel:
    meeting_id: str
    speaker_name: str | None
    speaker_id: str


@dataclass
class Armed:
    """A bare "Hey Inky" was heard; the question should follow. Lets the bot show it's listening right away."""
    meeting_id: str
    speaker_name: str | None
    speaker_id: str


NO_QUESTION_TEXT = "I didn't catch a question. Say \u201cHey Inky\u201d and ask again."

Event = Union[WakeRequest, Prompt, Cancel, Armed]


@dataclass
class _Pending:
    state: Literal["armed", "settling"]
    speaker_name: str | None
    kind: Literal["leading", "followup"]
    wake_timestamp_ms: int
    parts: list[str]
    started_at: float
    deadline: float


@dataclass
class DetectorConfig:
    settle_s: float = 1.5            # wait this long after a line for the same speaker to continue
    armed_timeout_s: float = 8.0     # after a bare "Hey Inky." wait this long for the question
    max_question_s: float = 20.0     # hard cap on collecting one question
    cooldown_s: float = 5.0          # per speaker, after a request is dispatched
    duplicate_window_s: float = 30.0 # ignore the same question repeated within this window
    wake: WakeConfig = field(default_factory=WakeConfig)


def _norm(q: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", q.lower()).strip()


class WakeDetector:
    def __init__(self, meeting_id: str, cfg: DetectorConfig | None = None):
        self.meeting_id = meeting_id
        self.cfg = cfg or DetectorConfig()
        self._pending: dict[str, _Pending] = {}
        self._cooldown_until: dict[str, float] = {}
        self._recent: list[tuple[float, str]] = []   # (time, normalised question)

    # ---------- inputs ----------
    def feed(self, speaker_id: str, speaker_name: str | None, text: str, timestamp_ms: int, now: float) -> list[Event]:
        events = self.tick(now)
        text = (text or "").strip()
        if not text:
            return events

        pending = self._pending.get(speaker_id)
        match = find_wake(text, self.cfg.wake)

        if match and match.is_cancel:
            self._pending.pop(speaker_id, None)
            return events + [Cancel(self.meeting_id, speaker_name, speaker_id)]

        if pending:
            if match and match.kind == "leading":
                # a fresh "Hey Inky ..." restarts the question
                self._pending.pop(speaker_id)
            else:
                # same speaker keeps talking: it's part of the question
                pending.parts.append(text)
                pending.state = "settling"
                pending.deadline = min(now + self.cfg.settle_s, pending.started_at + self.cfg.max_question_s)
                return events

        if not match:
            return events
        if now < self._cooldown_until.get(speaker_id, 0):
            return events

        if match.kind == "trailing":
            ev = self._make_request(speaker_id, speaker_name, match.question, "trailing", timestamp_ms, now)
            return events + ([ev] if ev else [])

        # leading
        if match.question:
            self._pending[speaker_id] = _Pending("settling", speaker_name, "leading", timestamp_ms, [match.question],
                                                 now, now + self.cfg.settle_s)
        else:
            already_armed = pending is not None and pending.state == "armed"
            self._pending[speaker_id] = _Pending("armed", speaker_name, "followup", timestamp_ms, [],
                                                 now, now + self.cfg.armed_timeout_s)
            if not already_armed:  # "Hey Inky. ... Hey Inky." only says "listening" once
                events = events + [Armed(self.meeting_id, speaker_name, speaker_id)]
        return events

    def feed_chat(self, sender_id: str, sender_name: str | None, text: str, timestamp_ms: int, now: float) -> list[Event]:
        """Typed trigger: '@inky ...' or 'inky: ...'. Dispatched immediately, no cooldown."""
        question = is_chat_trigger(text, self.cfg.wake)
        if question is None:
            return []
        if not question:
            return [Prompt(self.meeting_id, sender_name, sender_id)]
        return [WakeRequest(self.meeting_id, sender_name, sender_id, question, "chat", timestamp_ms)]

    def tick(self, now: float) -> list[Event]:
        events: list[Event] = []
        for speaker_id, p in list(self._pending.items()):
            if now < p.deadline:
                continue
            del self._pending[speaker_id]
            if p.state == "armed":
                events.append(Prompt(self.meeting_id, p.speaker_name, speaker_id, NO_QUESTION_TEXT))
                continue
            ev = self._make_request(speaker_id, p.speaker_name, " ".join(p.parts), p.kind, p.wake_timestamp_ms, now)
            if ev:
                events.append(ev)
        return events

    # ---------- helpers ----------
    def _make_request(self, speaker_id, speaker_name, question, kind, wake_ts, now) -> WakeRequest | None:
        question = question.strip()
        if not question:
            return None
        key = _norm(question)
        self._recent = [(t, q) for t, q in self._recent if now - t < self.cfg.duplicate_window_s]
        if any(q == key for _, q in self._recent):
            return None
        self._recent.append((now, key))
        self._cooldown_until[speaker_id] = now + self.cfg.cooldown_s
        return WakeRequest(self.meeting_id, speaker_name, speaker_id, question, kind, wake_ts)
