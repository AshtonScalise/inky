"""Generic client for any Google ADK agent served with `adk api_server` (or `get_fast_api_app`).

One ADK session per meeting, created with state {"meeting_id": ...} so the agent's tools know which meeting
they are about. Nothing here is specific to Inky's own agent: point INKY_ADK_URL / INKY_ADK_APP at any ADK app.

`AgentBackend` is the interface the rest of the service uses, so other ways of reaching an agent (an in-process
ADK Runner, A2A) can be added without touching the wake/answer flow.
"""
from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from typing import Protocol

import httpx


class AgentError(Exception):
    pass


@dataclass
class AgentAnswer:
    text: str
    tool_calls: list[str]
    seconds: float


class AgentBackend(Protocol):
    def ask(self, meeting_id: str, text: str, state: dict | None = None) -> AgentAnswer: ...
    def forget(self, meeting_id: str) -> None: ...
    def healthy(self) -> bool: ...


def final_text(events: list[dict]) -> tuple[str, list[str]]:
    """Pull the answer out of /run's event list: text parts from model events after the last tool call.
    Returns (answer, names of tools called). Raises AgentError if the run reported an error."""
    tools: list[str] = []
    last_tool_idx = -1
    for i, ev in enumerate(events):
        code = ev.get("errorCode") or ev.get("error_code")
        message = ev.get("errorMessage") or ev.get("error_message")
        if code or message:
            # text emitted before a failure is not a trustworthy answer
            raise AgentError(f"agent run failed: {code or ''} {message or ''}".strip())
        for part in ((ev.get("content") or {}).get("parts") or []):
            call = part.get("functionCall") or part.get("function_call")
            if call:
                tools.append(call.get("name", "?"))
                last_tool_idx = i
            if part.get("functionResponse") or part.get("function_response"):
                last_tool_idx = i
    texts = []
    for ev in events[last_tool_idx + 1:]:
        content = ev.get("content") or {}
        if content.get("role") not in (None, "model") or ev.get("partial"):
            continue
        for part in content.get("parts") or []:
            if part.get("text") and not part.get("thought"):
                texts.append(part["text"])
    return "\n".join(t.strip() for t in texts if t.strip()), tools


def session_id_for(meeting_id: str, generation: int = 0) -> str:
    """Stable, service-safe ADK session id. Provider ids may contain characters that some session services
    reject, so hash them (the same approach as ADK's own TeamsRunner)."""
    digest = hashlib.sha256(f"{meeting_id}#{generation}".encode()).hexdigest()[:32]
    return f"meeting-{digest}"


class AdkClient:
    """AgentBackend over ADK's HTTP API (`adk api_server`)."""

    def __init__(self, base_url: str, app_name: str, user_id: str = "inky", timeout_s: float = 60.0,
                 transport: httpx.BaseTransport | None = None):
        self.app_name = app_name
        self.user_id = user_id
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport)
        self._sessions: set[str] = set()                 # ADK session ids known to exist
        self._generation: dict[str, int] = {}            # meeting -> session generation (bumped on timeout)
        self._locks: dict[str, threading.Lock] = {}      # meeting -> one run at a time
        self._guard = threading.Lock()

    def _lock(self, meeting_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(meeting_id, threading.Lock())

    def session_id(self, meeting_id: str) -> str:
        with self._guard:
            return session_id_for(meeting_id, self._generation.get(meeting_id, 0))

    def _ensure_session(self, session_id: str, state: dict) -> None:
        if session_id in self._sessions:
            return
        path = f"/apps/{self.app_name}/users/{self.user_id}/sessions"
        r = self._http.post(path, json={"sessionId": session_id, "state": state})
        if r.status_code not in (200, 409):  # 409: already exists (e.g. after our restart)
            raise AgentError(f"create session failed: {r.status_code} {r.text[:300]}")
        self._sessions.add(session_id)

    def ask(self, meeting_id: str, text: str, state: dict | None = None) -> AgentAnswer:
        """Send one message and wait for the final answer. Calls for the same meeting run one at a time
        (an ADK session handles one invocation at a time). Every failure is raised as AgentError."""
        state = dict(state or {})
        state.setdefault("meeting_id", meeting_id)
        with self._lock(meeting_id):
            session_id = self.session_id(meeting_id)
            body = {"appName": self.app_name, "userId": self.user_id, "sessionId": session_id,
                    "newMessage": {"role": "user", "parts": [{"text": text}]}, "stateDelta": state}
            t0 = time.monotonic()
            try:
                self._ensure_session(session_id, state)
                r = self._http.post("/run", json=body)
                if r.status_code == 404 and "session" in r.text.lower():
                    self._sessions.discard(session_id)  # ADK restarted with in-memory sessions: recreate once
                    self._ensure_session(session_id, state)
                    r = self._http.post("/run", json=body)
                if r.status_code != 200:
                    raise AgentError(f"/run failed: {r.status_code} {r.text[:300]}")
                answer, tools = final_text(r.json())
            except httpx.TimeoutException as exc:
                # The run may still be going on the server. Move this meeting to a fresh session so the next
                # question doesn't overlap it (history is in the transcript anyway).
                with self._guard:
                    self._generation[meeting_id] = self._generation.get(meeting_id, 0) + 1
                raise AgentError("the agent took too long to answer") from exc
            except httpx.HTTPError as exc:
                raise AgentError(f"ADK server unreachable: {exc}") from exc
            except AgentError:
                raise
            except Exception as exc:  # bad JSON or anything unexpected: never leak past this boundary
                raise AgentError(f"unexpected agent response: {type(exc).__name__}: {exc}") from exc
            if not answer:
                raise AgentError("the agent returned no text")
            return AgentAnswer(answer, tools, round(time.monotonic() - t0, 2))

    def forget(self, meeting_id: str) -> None:
        """Drop per-meeting bookkeeping once a meeting has ended. The meeting's lock is kept on purpose: a thread
        may already hold a reference to it, and replacing it would let two runs overlap (a lock is tiny)."""
        with self._guard:
            gen = self._generation.pop(meeting_id, 0)
            for g in range(gen + 1):
                self._sessions.discard(session_id_for(meeting_id, g))

    def healthy(self) -> bool:
        try:
            return self._http.get("/list-apps", timeout=3).status_code == 200
        except httpx.HTTPError:
            return False
