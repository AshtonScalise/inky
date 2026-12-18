"""Connects the wake detector to the store, the meeting and the agent: one detector per meeting, events turned
into stored requests, agent calls and chat replies.

Threading: webhooks, the reconcile loop and the wake tick loop all call in from different threads. Each
meeting's detector is guarded by its own lock; events are handled after the lock is released. Agent calls run in
a small pool, and chat sends go through a single sender thread (keeps them in order and keeps a slow meeting
platform from stalling wake handling)."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait

from ..agent_client import AgentBackend, AgentError
from ..providers.base import MeetingProvider
from ..store import ENDED_STATES, Store, format_line
from ..webhooks import SentChatTracker, send_tracked
from .detector import Armed, Cancel, DetectorConfig, Event, Prompt, WakeDetector, WakeRequest
from .matcher import WakeConfig

log = logging.getLogger("inky.wake")

CONTEXT_WINDOW_MS = 120_000   # transcript attached to each request: the 2 minutes before the wake word
CONTEXT_MAX_LINES = 30
SORRY_TEXT = "Sorry, I couldn't get an answer just now."


def first_name(speaker: str | None) -> str:
    return ((speaker or "").split() or ["there"])[0]


def ack_text(speaker: str | None, question: str) -> str:
    """Posted the moment a question is captured, so people know Inky heard them (and what it heard)."""
    # the quoted question in italics, so it reads as a quote, not as Inky's words ("*" in it would break that)
    return f"\U0001F440 On it, {first_name(speaker)}: *\u201c{question.replace('*', '')}\u201d*"


def listening_text(speaker: str | None) -> str:
    return f"\U0001F442 Listening, {first_name(speaker)}\u2026"


def build_prompt(speaker: str | None, question: str, kind: str, wake_ts_ms: int, context: list[dict]) -> str:
    """The message the agent receives for one wake request."""
    where = "typed in the meeting chat" if kind == "chat" else "said out loud"
    lines = "\n".join(format_line(u["timestamp_ms"], u["speaker"], u["text"]) for u in context)
    now = time.localtime()
    wake_at = time.strftime("%H:%M:%S", time.gmtime(wake_ts_ms / 1000))
    return (f"{speaker or 'Someone'} {where} at {wake_at} UTC: \"{question}\"\n\n"
            f"Transcript from the {CONTEXT_WINDOW_MS // 60000} minutes before the question (spoken, and typed "
            f"lines marked (chat)):\n"
            f"{lines or '(nothing said yet)'}\n\n"
            f"(For reference, not to repeat: it is {time.strftime('%A %d %B %Y, %H:%M', now)} "
            f"{time.strftime('%Z', now)}.)")


class WakeService:
    def __init__(self, store: Store, provider: MeetingProvider, sent_chat: SentChatTracker,
                 wake: WakeConfig | None = None, ack_in_chat: bool = True,
                 agent: AgentBackend | None = None, agent_workers: int = 4, join_message: str = ""):
        self.store = store
        self.provider = provider
        self.sent_chat = sent_chat
        self.ack_in_chat = ack_in_chat
        self.join_message = join_message
        self.agent = agent
        self.detector_cfg = DetectorConfig(wake=wake or WakeConfig())
        self._detectors: dict[str, tuple[WakeDetector, threading.Lock]] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=agent_workers, thread_name_prefix="inky-agent") if agent else None
        self._sender = ThreadPoolExecutor(max_workers=1, thread_name_prefix="inky-chat")
        self._futures: set[Future] = set()   # agent runs + chat sends still in flight

    # ---------- per-meeting detectors ----------
    def _detector(self, meeting_id: str) -> tuple[WakeDetector, threading.Lock]:
        with self._lock:
            if meeting_id not in self._detectors:
                self._detectors[meeting_id] = (WakeDetector(meeting_id, self.detector_cfg), threading.Lock())
            return self._detectors[meeting_id]

    def forget(self, meeting_id: str) -> None:
        """Drop per-meeting state once a meeting has ended (detectors, agent session bookkeeping)."""
        with self._lock:
            self._detectors.pop(meeting_id, None)
        if self.agent is not None:
            self.agent.forget(meeting_id)

    # ---------- inputs ----------
    def on_joined(self, meeting_id: str) -> None:
        """The bot is in the meeting: tell people it is there and what it does."""
        if self.join_message:
            self._say(meeting_id, self.join_message)

    def on_utterance(self, meeting: dict, speaker_id: str, speaker_name: str | None, text: str, timestamp_ms: int,
                     now: float) -> None:
        if meeting.get("bot_speaker_id") and speaker_id == meeting["bot_speaker_id"]:
            return  # never wake on our own voice
        det, lock = self._detector(meeting["id"])
        with lock:
            events = det.feed(speaker_id, speaker_name, text, timestamp_ms, now)
        self.handle(events)

    def on_chat(self, meeting: dict, sender_id: str | None, sender_name: str | None, text: str, timestamp_ms: int,
                now: float) -> None:
        det, lock = self._detector(meeting["id"])
        with lock:
            events = det.feed_chat(sender_id or "chat", sender_name, text, timestamp_ms, now)
        self.handle(events)

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            detectors = list(self._detectors.values())
        events: list[Event] = []
        for det, lock in detectors:
            with lock:
                events += det.tick(now)
        self.handle(events)

    # ---------- outputs ----------
    def handle(self, events: list[Event]) -> None:
        for ev in events:
            try:
                if isinstance(ev, WakeRequest):
                    self._on_request(ev)
                elif isinstance(ev, Armed):
                    self._say(ev.meeting_id, listening_text(ev.speaker_name))
                elif isinstance(ev, Prompt):
                    self._say(ev.meeting_id, ev.text)
                elif isinstance(ev, Cancel):
                    n = self.store.cancel_requests(ev.meeting_id, ev.speaker_id)
                    log.info("cancel from %s (%d open requests)", ev.speaker_name, n)
                    self._say(ev.meeting_id, "Okay, cancelled.")
            except Exception:
                log.exception("failed to handle %r", ev)

    def _track(self, fut: Future) -> None:
        with self._lock:
            self._futures.add(fut)
        fut.add_done_callback(self._untrack)

    def _untrack(self, fut: Future) -> None:
        with self._lock:
            self._futures.discard(fut)

    def _context(self, meeting_id: str, wake_ts_ms: int) -> list[dict]:
        """What was said and typed in the minutes before a question, in time order: captions plus people's chat
        messages (not the bot's), so "Inky, can you answer Sam's question?" works whichever way Sam asked it."""
        since, until = wake_ts_ms - CONTEXT_WINDOW_MS, wake_ts_ms - 1
        lines = [u.as_dict() for u in self.store.transcript(meeting_id, since_ms=since, until_ms=until)]
        lines += [{"speaker": f"{m['sender_name'] or 'Someone'} (chat)", "speaker_id": m["sender_id"],
                   "timestamp_ms": m["timestamp_ms"], "duration_ms": None, "text": m["text"]}
                  for m in self.store.chat(meeting_id, include_bot=False) if since <= m["timestamp_ms"] <= until]
        return sorted(lines, key=lambda u: u["timestamp_ms"])[-CONTEXT_MAX_LINES:]

    def _on_request(self, ev: WakeRequest) -> None:
        context = self._context(ev.meeting_id, ev.wake_timestamp_ms)
        req_id = self.store.add_request(ev.meeting_id, ev.speaker_name, ev.speaker_id, ev.kind, ev.question,
                                        ev.wake_timestamp_ms, context)
        log.info("wake request #%d from %s (%s): %s", req_id, ev.speaker_name, ev.kind, ev.question)
        if self.agent is None:
            # No agent configured: just show what was heard.
            self.store.update_request(req_id, "heard")
            self._say(ev.meeting_id, f"Heard {ev.speaker_name or 'you'}: \u201c{ev.question}\u201d")
            return
        prompt = build_prompt(ev.speaker_name, ev.question, ev.kind, ev.wake_timestamp_ms, context)
        self._say(ev.meeting_id, ack_text(ev.speaker_name, ev.question))  # instant feedback, before the agent thinks
        self._track(self._pool.submit(self._answer, req_id, ev.meeting_id, prompt))

    def _answer(self, req_id: int, meeting_id: str, prompt: str) -> None:
        # update_request() refuses to touch a cancelled request, so each step below is skipped after a cancel
        try:
            if not self.store.update_request(req_id, "running"):
                return  # cancelled while queued
            ans = self.agent.ask(meeting_id, prompt, state={"meeting_id": meeting_id})
        except Exception as exc:  # AgentError or anything unexpected: never leave a request stuck in "running"
            if isinstance(exc, AgentError):
                log.warning("request #%d failed: %s", req_id, exc)
            else:
                log.exception("request #%d crashed", req_id)
            if self.store.update_request(req_id, "failed", answer=str(exc)[:500]):
                self._say(meeting_id, SORRY_TEXT)
            return
        if self.store.update_request(req_id, "answered", answer=ans.text):
            log.info("request #%d answered in %.1fs (tools: %s)", req_id, ans.seconds,
                     ", ".join(ans.tool_calls) or "none")
            self._say(meeting_id, ans.text)

    def _say(self, meeting_id: str, text: str) -> None:
        if self.ack_in_chat:
            self._track(self._sender.submit(self._send_now, meeting_id, text))

    def _send_now(self, meeting_id: str, text: str) -> None:
        try:
            meeting = self.store.get_meeting(meeting_id)
            if meeting and meeting["state"] not in ENDED_STATES:
                send_tracked(self.provider, self.sent_chat, meeting, text)
        except Exception:
            log.exception("chat send failed for %s", meeting_id)

    # ---------- lifecycle ----------
    def flush(self, timeout: float = 10.0) -> None:
        """Wait for in-flight agent runs and chat sends (used by tests and on shutdown)."""
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                pending = set(self._futures)
            if not pending or time.monotonic() >= deadline:
                return
            wait(pending, timeout=max(0.0, deadline - time.monotonic()))

    def shutdown(self, timeout: float = 15.0) -> None:
        """Give in-flight answers a chance to finish, then mark anything left as failed (not stuck 'running')."""
        self.flush(timeout)
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
        self._sender.shutdown(wait=False, cancel_futures=True)
        n = self.store.fail_open_requests("service stopped before an answer was ready")
        if n:
            log.warning("marked %d unfinished requests as failed on shutdown", n)
