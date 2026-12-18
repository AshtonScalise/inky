"""Inky's ADK agent: answers questions asked in an online meeting.

Model: INKY_MODEL (default gemini-3.5-flash-lite, needs GOOGLE_API_KEY).
Any LiteLLM name with a provider prefix runs through LiteLLM, e.g. INKY_MODEL=ollama_chat/qwen2.5:7b.
Settings come from inky/.env, which `adk api_server` loads (searching up from the agent folder) before
importing this module.
"""
from __future__ import annotations

import os

from google.adk.agents import Agent

from . import tools


def _model():
    # 2.5-flash is closed to new keys; full Flash models were overloaded on the free tier (2026-12-17)
    name = os.getenv("INKY_MODEL", "gemini-3.5-flash-lite")
    if "/" in name:  # provider-prefixed: route through LiteLLM (e.g. ollama_chat/qwen2.5:7b)
        from google.adk.models.lite_llm import LiteLlm
        return LiteLlm(model=name)
    # The free tier often answers 503 "high demand" or 429: retry with backoff (~1+2+4+8 s) before giving up.
    from google.adk.models import Gemini
    from google.genai import types
    return Gemini(model=name, retry_options=types.HttpRetryOptions(
        attempts=5, initial_delay=1.0, max_delay=8.0, exp_base=2.0, http_status_codes=[429, 500, 503, 504]))


INSTRUCTION = """You are Inky, an assistant listening to a live online meeting (Teams, Google Meet or Zoom).
People talk to you by saying your name; their question arrives with the few minutes of transcript just before it.

How to answer:
- Answer in the meeting chat: short and direct. 1-4 sentences, or a few bullets for lists/summaries.
- Base answers on what was actually said. Use the tools to get more of the transcript when the context given
  is not enough (e.g. "summarise the meeting", "what did Sam say about the budget", "when did we decide X").
- Name who said what. Times in the transcript are UTC; only mention times if asked.
- If the transcript doesn't contain the answer, say so plainly. Never invent quotes, decisions or owners.
- Simple general questions that aren't about the meeting (the date, a definition, quick facts) you may answer
  briefly from what you know; each message ends with the current date and time.
- Captions are imperfect: names and words are sometimes misheard (you may appear as "Yankee" or "Inkie").
  Read past obvious caption errors, but don't guess at important facts.
- You can't see the screen, the chat history, or anything outside this meeting yet.
"""

root_agent = Agent(
    name="inky",
    model=_model(),
    description="Answers questions about the live meeting it is listening to.",
    instruction=INSTRUCTION,
    tools=[tools.get_transcript, tools.search_transcript, tools.get_meeting_info],
)
