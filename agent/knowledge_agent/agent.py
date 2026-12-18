"""A local RAG agent for Inky: runs on a local model (Ollama) and gets its knowledge over MCP.

Nothing leaves the machine: the model runs in Ollama, and documents, code and git history come from the Inky
knowledge MCP server (inky_knowledge/server.py), which this agent starts itself over stdio. Swap that server for
any other MCP server to give the agent different knowledge.

Use it with Inky by setting INKY_ADK_APP=knowledge_agent. Model: INKY_KNOWLEDGE_MODEL (default
ollama_chat/qwen3:8b); any LiteLLM model name works, e.g. a Gemini one, to compare.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading

import httpx

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmRequest, LlmResponse
from google.adk.models.lite_llm import LiteLlm
from google.genai import types
from google.adk.tools.mcp_tool import McpToolset, StdioConnectionParams
from mcp import StdioServerParameters

from inky_agent import tools as meeting_tools
from inky_knowledge.knowledge_index import OLLAMA_URL

log = logging.getLogger("inky.knowledge_agent")
MODEL = os.getenv("INKY_KNOWLEDGE_MODEL", "ollama_chat/qwen3:8b")
LOCAL = MODEL.startswith("ollama")
KEEP_ALIVE = "2h"   # Ollama unloads an idle model after 5 minutes; reloading it takes ~30-60 s


def _warm_up() -> None:
    """Load the local model onto the GPU now, in the background, so a meeting's first question isn't slow."""
    try:
        httpx.post(f"{OLLAMA_URL}/api/generate", json={"model": MODEL.split("/", 1)[1], "keep_alive": KEEP_ALIVE},
                   timeout=180)
    except httpx.HTTPError:
        pass  # Ollama not running: the first question will say so


if LOCAL:
    threading.Thread(target=_warm_up, daemon=True, name="ollama-warm-up").start()

knowledge = McpToolset(
    connection_params=StdioConnectionParams(
        server_params=StdioServerParameters(command=sys.executable, args=["-m", "inky_knowledge.server"]),
        timeout=30,
    ),
    # all of the server's tools are read-only; listing them keeps it that way if the server ever grows
    tool_filter=["list_sources", "search_knowledge", "read_source", "search_code", "read_code", "list_commits",
                 "show_commit"],
)

_QUESTION = re.compile(r'"(.+)"')


_BACK_REFERENCE = re.compile(r"\b(chime in|weigh in|answer (that|this|it|him|her|them)|help (him|her|them)|"
                             r"(last|earlier|previous|that|their|his|her|the) question|'s question|"
                             r"what (did )?\w+ (just )?asked?)\b", re.I)
_TRANSCRIPT_LINE = re.compile(r"^\[\d\d:\d\d:\d\d\] (?P<speaker>[^:]+): (?P<text>.+)$", re.M)


def referenced_question(question: str, message: str) -> str | None:
    """For a request that points back at an earlier question ("Inky, can you chime in on Sam's last question?"),
    the most recent question in the transcript that came with it, from the person named if one is; else None."""
    if not _BACK_REFERENCE.search(question):
        return None
    lines = [(m["speaker"].removesuffix(" (chat)").strip(), m["text"].strip())
             for m in _TRANSCRIPT_LINE.finditer(message)]
    asked = [(who, text) for who, text in lines if text.endswith("?") and "inky" not in text.lower()]
    words = {w.lower().removesuffix("'s") for w in re.findall(r"[\w']+", question)}
    by_name = [(who, text) for who, text in asked if any(n.lower() in words for n in who.split())]
    pick = (by_name or asked or [None])[-1]
    if not pick:
        return None
    return re.findall(r"[^.!?]*\?", pick[1])[-1].strip()  # just the question, not the line around it


async def _call(tool_name: str, **args) -> dict:
    tool = next(t for t in await knowledge.get_tools() if t.name == tool_name)
    result = await tool.run_async(args=args, tool_context=None)
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


async def search_first(callback_context: CallbackContext, llm_request: LlmRequest) -> None:
    """Always retrieve before the model answers a new question (classic RAG), through the MCP server's
    search_knowledge and search_code tools. Small local models often skip an optional search and answer from
    memory; this makes the search unconditional and saves the model a round trip. It can still call any tool."""
    last = llm_request.contents[-1] if llm_request.contents else None
    if not last or last.role != "user" or not last.parts or not last.parts[0].text:
        return None  # a tool result coming back, not a new question
    message = last.parts[0].text
    first_line = message.splitlines()[0]
    m = _QUESTION.search(first_line)
    query = m.group(1) if m else first_line
    earlier = referenced_question(query, message)
    if earlier:  # "chime in on Sam's question": search for Sam's question, not for these words
        query = earlier
    found = []
    try:
        docs = await _call("search_knowledge", query=query)
        found += [f"[document {p['path']}, {p['section'].split(' > ', 1)[-1]}]\n{p['text']}"
                  for p in docs.get("passages", [])[:4]]
        code = await _call("search_code", query=query)
        found += [f"[code {c['path']}, lines {c['lines']}]\n{c['code'][:1200]}" for c in code.get("matches", [])[:3]]
    except Exception as exc:  # retrieval failing must not stop the answer
        log.warning("search before answering failed: %s", exc)
    about = f' (the earlier question "{earlier}")' if earlier else ""
    last.parts.append(types.Part(text=(
        f"\n\nSearch results for this question{about} (from search_knowledge and search_code). Answer from these "
        "if they answer it; otherwise use another tool or say you couldn't find it. Never fill gaps from memory.\n\n"
        + ("\n\n".join(found) or "(no matches)"))))
    return None


_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")


def drop_links(callback_context: CallbackContext, llm_response: LlmResponse) -> None:
    """Small models invent plausible URLs (e.g. https://example.com/runbook). None of the sources have URLs, so
    any Markdown link in an answer is made up: keep its text, drop the target."""
    for part in (llm_response.content.parts if llm_response.content and llm_response.content.parts else []):
        if part.text:
            part.text = _MD_LINK.sub(r"\1", part.text)
    return None


INSTRUCTION = """You are Inky, an assistant in a live online meeting, with access to the team's own knowledge.
People talk to you by saying your name; their question arrives with the few minutes of transcript before it.

Where answers come from:
- Each question arrives with search results already found for it: passages from the team's documents and
  snippets of code. Answer questions about the team's systems, processes, policies, error codes or terms only
  from the documents, and name the document and section. If the results don't answer it, call search_knowledge
  or search_code with other words once; if that fails too, say you couldn't find it. Never guess a number, name,
  place or policy, and never reuse an earlier answer instead of the new search results.
- Questions about code ("where is X handled"): answer from the code snippets with the file path and lines; use
  read_code to see more. About changes ("what did we commit recently", "what did that commit do"):
  list_commits, then show_commit.
- Questions about this meeting ("what did Sam say", "summarise"): get_transcript or search_transcript.
- "Chime in on Sam's question" / "can you answer that?": find that earlier question in the transcript that came
  with the request (lines marked (chat) were typed), then answer it as if Sam had asked you, addressing Sam by
  name. If it isn't in the transcript, use search_transcript.
- You have no internet access and no web search.

How to answer: in the meeting chat, short and direct, 1-4 sentences or a few bullets. Cite sources in plain text,
e.g. (error-codes.md, Tidehub and Currentline error codes) or (bot_service/app/chat_format.py, lines 70-80).
Never write a link or URL unless a tool returned that exact URL. Each question ends with the current date and
time for reference; don't repeat it. /no_think
"""

root_agent = Agent(
    name="inky_knowledge",
    # 127.0.0.1, not LiteLLM's default "localhost", which costs ~2 s per call on Windows (IPv6 tried first)
    model=(LiteLlm(model=MODEL, api_base=OLLAMA_URL, num_ctx=16384, keep_alive=KEEP_ALIVE) if LOCAL
           else LiteLlm(model=MODEL)),
    description="Answers questions from the team's documents, code and git history, and about the live meeting.",
    instruction=INSTRUCTION,
    before_model_callback=search_first,
    after_model_callback=drop_links,
    tools=[knowledge, meeting_tools.get_transcript, meeting_tools.search_transcript, meeting_tools.get_meeting_info],
)
