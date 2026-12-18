"""Meeting tools for any ADK agent. They read the live meeting from the Inky bot service.

The bridge creates one ADK session per meeting with state {"meeting_id": ...}, so the tools know which
meeting they are about without the model having to pass an id around.
"""
from __future__ import annotations

import os
from collections import Counter

import httpx
from google.adk.tools import ToolContext

SERVICE_URL = os.getenv("INKY_SERVICE_URL", "http://localhost:8090").rstrip("/")
MAX_CHARS = 20_000  # keep tool output well inside the model's context


class _ToolError(Exception):
    pass


def _get(tool_context: ToolContext, path: str = "", **params) -> httpx.Response:
    """GET /meetings/{this meeting}{path} from the bot service."""
    mid = tool_context.state.get("meeting_id")
    if not mid:
        raise _ToolError("No meeting is linked to this conversation.")
    token = os.getenv("INKY_API_TOKEN", "")  # the bot service requires it when one is configured
    try:
        r = httpx.get(f"{SERVICE_URL}/meetings/{mid}{path}", timeout=10.0,
                      params={k: v for k, v in params.items() if v not in (None, "", 0)},
                      headers={"Authorization": f"Bearer {token}"} if token else {})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise _ToolError(f"Transcript service unavailable: {exc}") from exc
    return r


def _error(exc: _ToolError) -> dict:
    return {"status": "error", "error": str(exc)}


def _clip(text: str) -> str:
    return text if len(text) <= MAX_CHARS else "[earlier lines cut for length]\n" + text[-MAX_CHARS:]


def get_transcript(tool_context: ToolContext, last_n: int = 0, last_minutes: float = 0, speaker: str = "") -> dict:
    """Get the live transcript of the current meeting, oldest line first.

    Args:
        last_n: only the last N lines (0 = no limit). "What did Sam just say" -> speaker="Sam", last_n=1.
        last_minutes: only lines from the last N minutes (0 = no limit). "Summarise the last 5 minutes" -> 5.
        speaker: only lines from speakers whose name contains this text (case-insensitive).

    Returns:
        {"status": "ok", "lines": int, "transcript": "[HH:MM:SS] Speaker: text" lines (UTC)} or an error.
    """
    try:
        text = _get(tool_context, "/transcript", last_n=last_n, last_minutes=last_minutes, speaker=speaker,
                    format="text").text
    except _ToolError as exc:
        return _error(exc)
    return {"status": "ok", "lines": text.count("\n") + 1 if text else 0,
            "transcript": _clip(text) or "(no matching lines)"}


def search_transcript(tool_context: ToolContext, query: str) -> dict:
    """Find transcript lines in the current meeting that mention a word or phrase (case-insensitive),
    e.g. "budget" or "Friday". Use it for "when did we talk about X" or "what was said about X".

    Args:
        query: the word or phrase to look for.
    """
    if not query.strip():
        return {"status": "error", "error": "Give a word or phrase to search for."}
    try:
        text = _get(tool_context, "/transcript", contains=query.strip(), format="text").text
    except _ToolError as exc:
        return _error(exc)
    return {"status": "ok", "matches": text.count("\n") + 1 if text else 0,
            "transcript": _clip(text) or "(no matches)"}


def get_meeting_info(tool_context: ToolContext) -> dict:
    """Who has spoken in the current meeting, how much, and how long it has been going."""
    try:
        meeting = _get(tool_context).json()
        utterances = _get(tool_context, "/transcript").json()["utterances"]
    except _ToolError as exc:
        return _error(exc)
    span_min = 0.0
    if utterances:
        span_min = round((utterances[-1]["timestamp_ms"] - utterances[0]["timestamp_ms"]) / 60000, 1)
    return {"status": "ok", "state": meeting.get("state"), "transcript_lines": len(utterances),
            "minutes_of_speech": span_min,
            "lines_by_speaker": dict(Counter(u["speaker"] or "Unknown" for u in utterances)),
            "note": "Only people who have spoken are listed; silent participants are not visible yet."}
