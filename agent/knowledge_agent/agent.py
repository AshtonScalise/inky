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
import subprocess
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
KEEP_ALIVE = "2h"
NUM_CTX = 16384     # every call must ask for the same context size, or Ollama reloads the model (~10 s)   # Ollama unloads an idle model after 5 minutes; reloading it takes ~30-60 s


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
                             r"(last|earlier|previous|that|their|his|her|the|my|our|your) question|'s question|"
                             r"question (about|on|from)\b|what (did )?\w+ (just )?asked?)\b", re.I)
_TRANSCRIPT_LINE = re.compile(r"^\[\d\d:\d\d:\d\d\] (?P<speaker>[^:]+): (?P<text>.+)$", re.M)


_ASKER = re.compile(r"^(?P<name>.+?) (said out loud|typed in the meeting chat) at ")


def referenced_question(question: str, message: str) -> tuple[str, str] | None:
    """For a request that points back at an earlier question ("Inky, can you chime in on Sam's last question?",
    "can you answer my last question?"), that question as found in the transcript that came with it: the latest
    one from the person meant (the asker for "my", else anyone named, else anyone), including the questions
    they asked right before it in the same turn, as (who asked, question). None if the request doesn't point
    back or none is found."""
    if not _BACK_REFERENCE.search(question):
        return None
    lines = [(m["speaker"].removesuffix(" (chat)").strip(), m["text"].strip())
             for m in _TRANSCRIPT_LINE.finditer(message)]
    # earlier tries at this same request ("Hey Anki, can you answer my last question?") are not the question
    lines = [(who, text) for who, text in lines if not _BACK_REFERENCE.search(text)]
    words = {w.lower().removesuffix("'s") for w in re.findall(r"[\w']+", question)}
    asker = _ASKER.match(message)
    if words & {"my", "i", "me"} and asker:
        meant = {asker["name"].lower()}
    else:
        meant = {who.lower() for who, _ in lines if any(n.lower() in words for n in who.split())}
    candidates = [i for i, (who, text) in enumerate(lines) if "?" in text and (not meant or who.lower() in meant)]
    if not candidates:
        return None
    # the latest question line, plus that speaker's question lines just before it (a question split over captions)
    end = start = candidates[-1]
    while start > 0 and lines[start - 1][0] == lines[end][0] and "?" in lines[start - 1][1]:
        start -= 1
    questions = [q.strip() for _, text in lines[start:end + 1] for q in re.findall(r"[^.!?]*\?", text)]
    return (lines[end][0], " ".join(questions)) if questions else None


LIST_QUESTIONS = """List every question asked in these numbered lines from a meeting transcript, in order.
Include indirect questions that have no question mark, such as "I was wondering what the code freeze time is" or
"not sure how often we recalibrate the probes". Rewrite each as one short standalone question. Leave out
greetings and statements.

{lines}

Reply with JSON only: {{"questions": [{{"line": <line number>, "question": "<the question>"}}]}}"""

CHOOSE_QUESTION = """In a meeting, {asker} asked the assistant Inky: "{request}"

Which of these earlier questions does that mean? Live captions mishear words, e.g. "air are in dash 305" for
"error RN-305", so judge by what each question was probably about.

{questions}

Reply with JSON only: {{"index": <number>}}"""

# remarks about the meeting itself, not questions for Inky ("can you confirm my voice is being picked up?")
_META = re.compile(r"\b(hear (me|us)|my (voice|mic|microphone|audio|camera|video)|picked up|see my screen|"
                   r"on mute|muted|still there|you there)\b", re.I)
# a line that holds a question at all: a question mark, or a question word ("I was wondering what ...")
_ASKS = re.compile(r"\?|\b(wonder\w*|what|what's|how|when|where|why|who|which|whether|does|did|do|is|are|can|could|"
                   r"should|would|any ?one know)\b", re.I)
_COMMON = {"did", "you", "manage", "the", "problem", "issue", "where", "was", "were", "have", "has", "had", "with",
           "that", "this", "fix", "fixed", "get", "got", "any", "anyone", "know", "does", "make", "sure", "yet"}
_HINT_STOPWORDS = {"can", "could", "would", "will", "you", "please", "answer", "chime", "in", "on", "weigh", "the",
                   "a", "an", "my", "his", "her", "their", "our", "your", "that", "this", "it", "last", "earlier",
                   "previous", "question", "questions", "about", "from", "i", "me", "asked", "ask", "just", "what",
                   "did", "hey", "inky", "ok", "okay", "so", "and", "to", "of", "for", "help", "him", "them", "is"}


async def _ask_local(prompt: str) -> str:
    """One quick call to the local model, without its reasoning step (under a second)."""
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(f"{OLLAMA_URL}/api/chat", json={
            "model": MODEL.split("/", 1)[1], "messages": [{"role": "user", "content": prompt}], "stream": False,
            "format": "json", "think": False, "keep_alive": KEEP_ALIVE,
            "options": {"temperature": 0, "num_ctx": NUM_CTX}})
        r.raise_for_status()
        return r.json()["message"]["content"]


def _words(text: str) -> set[str]:
    return {w.lower().removesuffix("'s") for w in re.findall(r"[\w'-]+", text)}


def _candidates(lines: list[tuple[str, str]], questions: list[dict],
                meant: set[str] = frozenset()) -> list[tuple[int, str]]:
    """The listed questions worth answering, as (line, question): from the person meant, not remarks about the
    meeting, not requests to Inky, and from lines that really ask something (not a statement made a question)."""
    found = [(int(q["line"]), str(q["question"]).strip()) for q in questions
             if str(q.get("question", "")).strip() and str(q.get("line", "")).isdigit()
             and 0 <= int(q["line"]) < len(lines)]
    return [(i, q) for i, q in found if not _META.search(q) and not _META.search(lines[i][1])
            and not _BACK_REFERENCE.search(q) and _ASKS.search(lines[i][1])
            and (not meant or lines[i][0].lower() in meant)]


def pick_question(request: str, lines: list[tuple[str, str]], questions: list[dict], names: set[str],
                  meant: set[str] = frozenset()) -> tuple[str, str] | None:
    """Choose the question a request means from those found in the transcript lines: not remarks about the
    meeting itself; the one matching a hint in the request ("my question about the error") if there is one;
    otherwise the latest, joined with the question the same person asked on the line straight before it (one
    question spread over two captions: "what's the last commit?" / "where should we go from here?")."""
    found = _candidates(lines, questions, meant)
    if not found:
        return None
    hint = _words(request) - _HINT_STOPWORDS - names
    if hint:
        scored = [(len(hint & (_words(q) | _words(lines[i][1]))), i, q) for i, q in found]
        best = max(scored)
        if best[0]:
            return (lines[best[1]][0], best[2])
    last_line = found[-1][0]
    who = lines[last_line][0]
    first = last_line
    if first > 0 and lines[first - 1][0] == who and any(i == first - 1 for i, _ in found):
        first -= 1  # one question over two captions; no further, or a monologue's asides get glued on
    return (who, " ".join(q for i, q in found if first <= i <= last_line))


async def find_earlier_question(request: str, message: str) -> tuple[str, str] | None:
    """For a request that points back at an earlier question, (who asked it, the question). The local model lists
    the questions in the transcript (captions often drop the question mark: "I was wondering what the code freeze
    time is."), and pick_question chooses one by rule: deciding which question is meant is where a small model
    without its slow reasoning step goes wrong. Falls back to lines with a question mark if the model can't be
    asked."""
    if not _BACK_REFERENCE.search(request):
        return None
    lines = [(m["speaker"].removesuffix(" (chat)").strip(), m["text"].strip())
             for m in _TRANSCRIPT_LINE.finditer(message)]
    lines = [(who, text) for who, text in lines if not _BACK_REFERENCE.search(text)][-25:]
    asker = _ASKER.match(message)
    words = _words(request)
    # "John's question" / "my question": only that person's lines
    if words & {"my", "i", "me"} and asker:
        meant = {asker["name"].lower()}
    else:
        meant = {who.lower() for who, _ in lines if any(n.lower() in words for n in who.split())}
    if not any(who.lower() in meant for who, _ in lines):
        meant = set()
    names = {n.lower() for who, _ in lines for n in who.split()}
    if LOCAL and lines:
        try:
            listed = json.loads(await _ask_local(LIST_QUESTIONS.format(
                lines="\n".join(f"{i}. {who}: {text}" for i, (who, text) in enumerate(lines)))))
            questions = listed.get("questions", [])
            hint = _words(request) - _HINT_STOPWORDS - names
            found = _candidates(lines, questions, meant)
            if hint and len(found) > 1 and not any(hint & (_words(q) | _words(lines[i][1])) for i, q in found):
                # a hint ("about the error") no question shares a word with, often a misheard caption: let the
                # model judge which question it means; choosing from a short list is easy for it
                chosen = json.loads(await _ask_local(CHOOSE_QUESTION.format(
                    asker=asker["name"] if asker else "someone", request=request,
                    questions="\n".join(f"{n}. {q}" for n, (_, q) in enumerate(found)))))
                n = chosen.get("index")
                if isinstance(n, int) and 0 <= n < len(found):
                    return (lines[found[n][0]][0], found[n][1])
            picked = pick_question(request, lines, questions, names, meant)
            if picked:
                return picked
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError) as exc:
            log.warning("listing the earlier questions with the model failed: %s", exc)
    return referenced_question(request, message)


async def _call(tool_name: str, **args) -> dict:
    tool = next(t for t in await knowledge.get_tools() if t.name == tool_name)
    result = await tool.run_async(args=args, tool_context=None)
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


async def _commits_about(question: str) -> str:
    """Commits whose messages share the most key words with a question ("did you fix the problem where Inky's
    answers had no formatting in Teams?" -> "Format answers for each meeting chat ...")."""
    from inky_knowledge.code_tools import _stem
    keys = {_stem(w).lower() for w in re.findall(r"[A-Za-z][\w'-]+", question)
            if w.lower() not in _HINT_STOPWORDS | _COMMON and len(w) > 2}
    listed = await _call("list_commits", search=" ".join(sorted(keys)), limit=30)
    ranked = sorted(listed.get("commits", []),
                    key=lambda c: -sum(k in c["message"].lower() for k in keys))[:5]
    if not ranked:
        return "[commits matching the question, from list_commits]\n(none found)"
    return ("[commits whose messages best match the question, from list_commits; check one with show_commit]\n"
            + "\n".join(f"- commit {c['commit']}, {c['date'][:10]}, {c['author']}: {c['message']}" for c in ranked))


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
    earlier = await find_earlier_question(query, message)
    callback_context.state["temp:answer_to"] = earlier[0].split()[0] if earlier else ""
    if earlier:  # "chime in on Sam's question": search for Sam's question, not for these words
        query = earlier[1]
    found = []
    try:
        docs = await _call("search_knowledge", query=query)
        found += [f"[document {p['path']}, {p['section'].split(' > ', 1)[-1]}]\n{p['text']}"
                  for p in docs.get("passages", [])[:4]]
        code = await _call("search_code", query=query)
        found += [f"[code {c['path']}, lines {c['lines']}]\n{c['code'][:1200]}" for c in code.get("matches", [])[:3]]
        if _WORK_DONE.search(query) and not _LATEST.search(query) and earlier:
            found.append(await _commits_about(query))  # "did Sam fix X?": find that commit for the model
        elif _ABOUT_COMMITS.search(query):  # "what's the last commit?": the model sometimes skips list_commits
            recent = await _call("list_commits", limit=5)
            found.append("[recent commits, newest first, from list_commits]\n" + "\n".join(
                f"- commit {c['commit']}, {c['date'][:10]}, {c['author']}: {c['message']}"
                for c in recent.get("commits", [])))
    except Exception as exc:  # retrieval failing must not stop the answer
        log.warning("search before answering failed: %s", exc)
    about = ""
    if earlier:
        who, asked = earlier
        about = (f'This request is about an earlier question from {who}: "{asked}" Answer only that question, to '
                 f"{who}. Ignore the small talk around it and everyone else's lines: other questions in the "
                 "transcript are unrelated, so don't mention them.")
        if _WORK_DONE.search(asked):
            about += (" It asks whether some work was done: call list_commits with search set to one or two key "
                      "words from it before answering, and say which commit did it, or that you found none. ")
    last.parts.append(types.Part(text=(
        f"\n\n{about}\n\nSearch results (from search_knowledge and search_code). Answer from these if they "
        "answer it; otherwise use another tool or say you couldn't find it. Never fill gaps from memory.\n\n"
        + ("\n\n".join(found) or "(no matches)"))))
    return None


_WORK_DONE = re.compile(r"\b(fix(ed)?|commit(ted)?|merged?|push(ed)?|ship(ped)?|finish(ed)?|done|"
                        r"implement(ed)?|add(ed)?|change[ds]?|land(ed)?)\b", re.I)
_LATEST = re.compile(r"\b(last|latest|newest|recent|recently|most recent)\b", re.I)
_ABOUT_COMMITS = re.compile(r"\b(commit|commits|committed|pushed|merged|recent (changes|work)|what changed)\b",
                            re.I)
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_SOURCE_LINE = re.compile(r"(^|(?<=[.!?)])[ \t]+)[\s*_>-]*(sources?|references?)[\s*_]*:[\s*_]*(?P<items>.*)$",
                          re.I | re.M)
# a real source names a file (doc.md, path/file.py) or a commit id; anything else ("review of all results") isn't
_REAL_SOURCE = re.compile(r"[\w./-]+\.[A-Za-z]{1,5}\b|\b[0-9a-f]{7,40}\b")


def _commit_exists(sha: str) -> bool:
    """Whether a commit id is in the history of an indexed repository (small models invent or misremember ids)."""
    from inky_knowledge.code_tools import _indexes
    for index in _indexes.indexes():
        # in the history of what's checked out, not just somewhere in the object store (old or rewritten commits)
        done = subprocess.run(["git", "-C", str(index.root), "merge-base", "--is-ancestor", sha, "HEAD"],
                              capture_output=True, timeout=5)
        if done.returncode == 0:
            return True
    return False


def tidy_answer(text: str) -> str:
    """Make a small model's answer read well in a narrow chat bubble, whatever it wrote:
    - Markdown links dropped to their text (sources have no URLs, so any link is invented);
    - "Source:" lines gathered into one italic footer, keeping only real sources (files, sections, commits);
    - runs of blank lines squeezed."""
    text = _MD_LINK.sub(r"\1", text)
    sources = []
    for m in _SOURCE_LINE.finditer(text):
        for item in re.split(r";|\n|,\s(?=[\w./-]+\.[A-Za-z]{1,5}\b)", m["items"]):
            item = re.sub(r"[*`]|(?<!\w)_|_(?!\w)", "", item).strip(" .")   # markup, not snake_case
            if item.count("(") > item.count(")"):
                item += ")"
            item = re.sub(r"\s*>\s*(?=lines?\b)", ", ", item)                   # "file.py > lines 3-9"
            item = re.sub(r"\s*>\s*", " › ", item)
            shas = re.findall(r"\b[0-9a-f]{7,40}\b", item)
            if shas and not all(_commit_exists(sha) for sha in shas):
                continue  # an invented commit id
            if _REAL_SOURCE.search(item) and item not in sources:
                sources.append(item)
    body = _SOURCE_LINE.sub("", text)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return f"{body}\n\n*Source: {'; '.join(sources[:3])}*" if sources else body  # the main ones, not a list


def address(text: str, name: str) -> str:
    """Start an answer to someone else's question with their name ("John: ..."), replacing any name the model put
    there itself (small models copy example names from their instructions)."""
    if name:  # drop a name the model put in front itself, whatever its case ("alexg: ...", "**Sam**: ...")
        text = re.sub(r"^\s*\**[A-Za-z][\w-]*\**\s*:\s+", "", text)
    return f"{name}: {text}" if name else text


def tidy(callback_context: CallbackContext, llm_response: LlmResponse) -> None:
    parts = llm_response.content.parts if llm_response.content and llm_response.content.parts else []
    final = not any(p.function_call for p in parts)  # the answer itself, not a step on the way to a tool call
    for part in parts:
        if part.text and not part.thought:
            part.text = tidy_answer(part.text)
            if final:
                part.text = address(part.text, callback_context.state.get("temp:answer_to", ""))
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
  list_commits, then show_commit. "Did Sam fix the bug where foo caused bar?": list_commits with search set to
  one or two key words ("foo", "bar") and author set to the person, then show_commit to check the change. Say
  what you found (commit, date, what it changed) or that you found no such commit; you can't know about
  uncommitted work.
- Questions about this meeting ("what did Sam say", "summarise"): get_transcript or search_transcript.
- "Chime in on Sam's question" / "can you answer that?": find that earlier question in the transcript that came
  with the request (lines marked (chat) were typed), then answer it as if that person had asked you. If it isn't
  in the transcript, use search_transcript.
- You have no internet access and no web search.

How to answer: people read it in a narrow chat panel while the meeting goes on, so
- start with the answer itself in one sentence ("RN-214 means the hub's buffer is over 80% full."), with no name
  or greeting in front (Inky already says who it's answering);
- add at most 3 short bullets, only if they help (steps, a commit's changes); under 70 words in all;
- bold only the one key fact; no headings, no "Message:"/"Author:" labels, no filler such as "check the README
  for details" or "let me know";
- end with one line: "Source: <document> > <section>" or "Source: <file path>, lines <a-b>" or "Source: commit
  <id>", several separated by ";", naming only documents, files or commits a tool returned. No source line if
  you found nothing.
Never write a link or URL. Each question ends with the current date and time for reference; don't repeat it.
/no_think
"""

root_agent = Agent(
    name="inky_knowledge",
    # 127.0.0.1, not LiteLLM's default "localhost", which costs ~2 s per call on Windows (IPv6 tried first)
    model=(LiteLlm(model=MODEL, api_base=OLLAMA_URL, num_ctx=NUM_CTX, keep_alive=KEEP_ALIVE) if LOCAL
           else LiteLlm(model=MODEL)),
    description="Answers questions from the team's documents, code and git history, and about the live meeting.",
    instruction=INSTRUCTION,
    before_model_callback=search_first,
    after_model_callback=tidy,
    tools=[knowledge, meeting_tools.get_transcript, meeting_tools.search_transcript, meeting_tools.get_meeting_info],
)
