# Phase 4 findings: ADK agent and bridge (2026-12-17)

## What was built

**Agent** (`agent/inky_agent/`, served by `adk api_server --host 127.0.0.1 --port 8001 .` from `agent/`):
- `root_agent` "inky", with instructions for short chat answers: say who said what, never invent quotes or decisions, and read past caption errors.
- **Tools** (`tools.py`) read the bot service over HTTP. Each one finds its meeting from the ADK session state `meeting_id`, so the model never handles ids.
  - `get_transcript(last_n, last_minutes, speaker)`
  - `search_transcript(query)`
  - `get_meeting_info()` (speakers and line counts)
- **Model:** `INKY_MODEL`. Default `gemini-3.5-flash-lite`, using `GOOGLE_API_KEY` from `inky/.env`. Any name containing `/` runs through LiteLLM, e.g. `ollama_chat/qwen2.5:7b`.
- ADK 2.17.1 and LiteLLM 1.114 are in `agent/.venv`.

**Bridge** (`bot_service/app/agent_client.py`): a generic ADK client that works with any ADK app via `INKY_ADK_URL` and `INKY_ADK_APP`.
- **Sessions:** one per meeting (id `meeting-<sha256>`; a timeout moves the meeting to a fresh one), created with `{"meeting_id"}` state. A 409 means the session already exists, which is fine; a 404 on `/run` (ADK restarted with in-memory sessions) recreates it once.
- **One run at a time** per session.
- **Answer extraction:** the final text after the last tool call, skipping thoughts and partials.
- **In the wake service:** each request runs in a 4-thread pool. The question goes with the 2 minutes of transcript before it, and the answer is posted in chat. On failure Inky posts an apology, and the status is recorded (`running`, `answered`, `failed`, `heard`).
- **Testing endpoint:** `POST /meetings/{id}/ask {"question"}` asks without posting in the meeting.
- `INKY_ADK_URL=none` turns the agent off (Inky just echoes what it heard).
- Tests include a fake ADK server that speaks the real wire format.

## Live results

| Question | Tools | Time | Correct |
|---|---|---|---|
| Summarise the meeting so far (`/ask`) | get_meeting_info, get_transcript | 17.6 s | ✅ |
| Who has spoken, and how much? (`/ask`) | get_meeting_info | 5.6 s | ✅ |
| What did the host ask about first? (`/ask`) | get_transcript | 4.5 s | ✅ |
| **Spoken:** "Hey Inky, summarize the meeting so far." | get_transcript | 13.0 s | ✅ answered in Teams chat |

## Gotchas

- **`gemini-2.5-flash` is closed to new API keys:** "no longer available to new users". Plan for model names changing.
- **Free-tier full Flash models** (`gemini-3.5/3.6/3.7/3.8-flash`, `gemini-flash-latest`) returned 503 "high demand" or timed out after 30 s. The Flash-Lite models answered in about 0.6 s. → Phase 6: a fallback model list, or retry with backoff.
- **Free-tier Gemini prompts may be used by Google.** Only use test meetings until a paid or Vertex key or a local model is in place.
- **ADK 2.17 request bodies** accept both camelCase and snake_case (`alias_generator=to_camel`, `populate_by_name`).
- **`adk api_server` on Windows** forces `--no-reload`, which is harmless.
- **Latency:** 5–18 s, mostly from the model and multi-tool turns. Without a quick ack, people will think Inky missed them. → Phase 5: post "Looking into it…" right away.
- **Sessions are in memory:** history is lost when ADK restarts (the bridge recreates the session). A persistent `--session_service_uri` (e.g. sqlite) is an option for Phase 6.

## Not done here

- **Ollama** (the local or private fallback) isn't installed yet; it's waiting on the user's OK for the downloads (about 1 GB app plus a 4.7 GB model). The code path (LiteLLM) is ready.
- **A2A** exposure of the agent (for the generic Teams bridge story) isn't built yet.
