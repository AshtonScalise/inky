"""Inky bot service: HTTP API + webhook receiver.

Run:  .venv\\Scripts\\python -m uvicorn app.main:build_app --factory --host 0.0.0.0 --port 8090
      (listens on all interfaces so Attendee in Docker can reach the webhook; every other route is
      local-only, or needs INKY_API_TOKEN, see require_local_or_token)
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import time
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

from .config import Settings
from .providers.attendee import AttendeeProvider
from .providers.base import MeetingProvider, ProviderError
from .store import Store, format_transcript
from .agent_client import AdkClient, AgentBackend, AgentError
from .wake.service import WakeService, build_prompt
from .webhooks import SentChatTracker, apply_webhook, send_tracked, verify

log = logging.getLogger("inky")


class CreateMeeting(BaseModel):
    meeting_url: str
    bot_name: str | None = None


class ChatMessage(BaseModel):
    message: str


class AskBody(BaseModel):
    question: str
    speaker: str | None = None


PUBLIC_PATHS = {"/healthz", "/webhooks/attendee"}
LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}  # accepted as both the peer address and the Host header


def host_name(host_header: str) -> str:
    """'localhost:8090' -> 'localhost', '[::1]:8090' -> '::1'."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[1:h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


RECONCILE_WAKE_MAX_AGE_MS = 30_000  # backfilled lines younger than this still go through the wake check


def reconcile_once(store: Store, provider: MeetingProvider, wake: WakeService | None = None,
                   now: float | None = None) -> int:
    """Backfill transcript lines that a missed webhook would otherwise lose. Returns lines added.
    Recent backfilled lines are also checked for the wake word, so a lost webhook doesn't lose a question."""
    added = 0
    now = now or time.time()
    for meeting in store.active_meetings():
        try:
            lines = provider.get_transcript(meeting["provider_bot_id"])
        except Exception as exc:  # provider down, bot gone: try again next round
            log.warning("reconcile failed for %s: %s", meeting["id"], exc)
            continue
        for u in lines:
            if u.text and store.upsert_utterance(meeting["id"], u.speaker_name, u.speaker_id, u.speaker_is_host,
                                                 u.timestamp_ms, u.duration_ms, u.text, source="reconcile"):
                added += 1
                if wake is not None and now * 1000 - u.timestamp_ms <= RECONCILE_WAKE_MAX_AGE_MS:
                    wake.on_utterance(meeting, u.speaker_id, u.speaker_name, u.text, u.timestamp_ms, now)
    if added:
        log.info("reconcile added %d missed lines", added)
    return added


async def every(seconds: float, fn, *args) -> None:
    """Run fn in a thread every `seconds`, forever. An error is logged and the loop keeps going."""
    while True:
        await asyncio.sleep(seconds)
        try:
            await asyncio.to_thread(fn, *args)
        except Exception:
            log.exception("background %s failed", fn.__name__)


def create_app(settings: Settings | None = None, store: Store | None = None,
               provider: MeetingProvider | None = None, run_reconciler: bool = True,
               agent: AgentBackend | None = None) -> FastAPI:
    settings = settings or Settings.load()
    store = store or Store(settings.db_path)
    if provider is None:
        image = None
        if settings.bot_image_path and Path(settings.bot_image_path).is_file():
            image = Path(settings.bot_image_path).read_bytes()
        provider = AttendeeProvider(settings.attendee_url, settings.attendee_api_key, bot_image_png=image)
    if agent is None and settings.adk_url:
        agent = AdkClient(settings.adk_url, settings.adk_app, timeout_s=settings.adk_timeout_s)
    sent_chat = SentChatTracker()
    wake = WakeService(store, provider, sent_chat, wake=settings.wake_config(), ack_in_chat=settings.ack_in_chat,
                       agent=agent, join_message=settings.join_message.replace("{name}", settings.bot_name))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        stale = await asyncio.to_thread(store.fail_open_requests, "service restarted before an answer was ready")
        if stale:
            log.warning("marked %d requests left over from a previous run as failed", stale)
        tasks = []
        if run_reconciler:
            # the tick fires settled questions and "didn't catch that" prompts when their time windows run out
            tasks.append(asyncio.create_task(every(0.25, wake.tick)))
            if settings.reconcile_interval_s > 0:
                tasks.append(asyncio.create_task(every(settings.reconcile_interval_s, reconcile_once, store,
                                                       provider, wake)))
        if agent is not None:
            ok = await asyncio.to_thread(agent.healthy)
            log.info("ADK agent %s at %s: %s", settings.adk_app, settings.adk_url, "reachable" if ok else "NOT reachable")
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)  # no tick may add a request after the final sweep
        await asyncio.to_thread(wake.shutdown)

    app = FastAPI(title="Inky bot service", version="0.1.0", lifespan=lifespan)

    @app.middleware("http")
    async def require_local_or_token(request: Request, call_next):
        """The API can read transcripts, post in meeting chat and send bots into meetings, so it is not open
        to the network. The webhook (HMAC-signed) and /healthz are public; everything else needs either the
        shared INKY_API_TOKEN as a Bearer token or, when no token is configured, a request from this machine."""
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        if settings.api_token:
            auth = request.headers.get("Authorization", "")
            expected = f"Bearer {settings.api_token}"
            if hmac.compare_digest(auth.encode("utf-8", "replace"), expected.encode("utf-8")):
                return await call_next(request)
            return JSONResponse({"detail": "missing or wrong API token"}, status_code=401)
        peer = request.client.host if request.client else ""
        # The Host check stops a web page from reaching the API through DNS rebinding. Behind a reverse proxy or
        # tunnel every caller looks local, so always set INKY_API_TOKEN there.
        if peer in LOOPBACK_HOSTS and host_name(request.headers.get("host", "")) in LOOPBACK_HOSTS:
            return await call_next(request)
        return JSONResponse({"detail": "API is local-only; set INKY_API_TOKEN to allow remote access"},
                            status_code=403)

    @app.exception_handler(ProviderError)
    async def provider_failed(request: Request, exc: ProviderError):
        return JSONResponse({"detail": {"provider_status": exc.status, "provider_error": exc.detail}}, 502)

    app.state.store = store
    app.state.wake = wake

    def meeting_or_404(meeting_id: str) -> dict:
        meeting = store.get_meeting(meeting_id)
        if not meeting:
            raise HTTPException(404, "meeting not found")
        return meeting

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/meetings", status_code=201)
    def create_meeting(req: CreateMeeting):
        bot_name = req.bot_name or settings.bot_name
        bot = provider.create_bot(req.meeting_url, bot_name, settings.public_webhook_url)
        store.create_meeting(bot.bot_id, provider.name, bot.bot_id, req.meeting_url, bot_name, bot.state)
        return {"meeting_id": bot.bot_id, "bot_id": bot.bot_id, "state": bot.state}

    @app.get("/meetings")
    def list_meetings():
        return store.list_meetings()

    @app.get("/meetings/{meeting_id}")
    def get_meeting(meeting_id: str):
        return meeting_or_404(meeting_id)

    @app.get("/meetings/{meeting_id}/transcript")
    def get_transcript(
        meeting_id: str,
        last_n: int | None = Query(None, ge=1, description="Only the most recent N lines"),
        last_minutes: float | None = Query(None, gt=0, description="Only lines from the last N minutes"),
        since_ms: int | None = Query(None, description="Lines at or after this epoch-ms timestamp"),
        until_ms: int | None = Query(None, description="Lines at or before this epoch-ms timestamp"),
        speaker: str | None = Query(None, description="Speaker name contains this (case-insensitive)"),
        contains: str | None = Query(None, description="Line text contains this (case-insensitive)"),
        format: Literal["json", "text"] = "json",
    ):
        meeting_or_404(meeting_id)
        lines = store.transcript(meeting_id, since_ms=since_ms, until_ms=until_ms, last_minutes=last_minutes,
                                 last_n=last_n, speaker=speaker, contains=contains)
        if format == "text":
            return PlainTextResponse(format_transcript(lines))
        return {"meeting_id": meeting_id, "count": len(lines), "utterances": [u.as_dict() for u in lines]}

    @app.get("/meetings/{meeting_id}/requests")
    def get_requests(meeting_id: str):
        """Wake-word requests heard in this meeting, each with the transcript just before it."""
        meeting_or_404(meeting_id)
        return store.requests(meeting_id)

    @app.get("/meetings/{meeting_id}/chat")
    def get_chat(meeting_id: str, include_bot: bool = True):
        meeting_or_404(meeting_id)
        return store.chat(meeting_id, include_bot=include_bot)

    @app.post("/meetings/{meeting_id}/ask")
    def ask(meeting_id: str, body: AskBody):
        """Ask the agent about a meeting directly (for testing; nothing is posted in the meeting)."""
        meeting_or_404(meeting_id)
        if agent is None:
            raise HTTPException(503, "no ADK agent configured (INKY_ADK_URL)")
        context = [u.as_dict() for u in store.transcript(meeting_id, last_minutes=2)]
        prompt = build_prompt(body.speaker, body.question, "chat", int(time.time() * 1000), context)
        try:
            ans = agent.ask(meeting_id, prompt, state={"meeting_id": meeting_id})
        except AgentError as exc:
            raise HTTPException(502, str(exc))
        return {"answer": ans.text, "tool_calls": ans.tool_calls, "seconds": ans.seconds}

    @app.post("/meetings/{meeting_id}/chat")
    def send_chat(meeting_id: str, req: ChatMessage):
        send_tracked(provider, sent_chat, meeting_or_404(meeting_id), req.message)
        return {"sent": True}

    @app.post("/meetings/{meeting_id}/leave")
    def leave(meeting_id: str):
        provider.leave(meeting_or_404(meeting_id)["provider_bot_id"])
        return {"leaving": True}

    @app.post("/webhooks/attendee")
    async def attendee_webhook(request: Request):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "invalid JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "expected a JSON object")
        if settings.verify_signatures and not verify(body, request.headers.get("X-Webhook-Signature"),
                                                      settings.webhook_secret):
            raise HTTPException(401, "bad signature")
        outcome = await asyncio.to_thread(apply_webhook, store, body, sent_chat, wake)
        log.info("webhook %s -> %s", body.get("trigger"), outcome)
        return JSONResponse({"outcome": outcome})

    return app


def build_app() -> FastAPI:
    """Entry point for `uvicorn app.main:build_app --factory`. Tests call create_app() directly."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
