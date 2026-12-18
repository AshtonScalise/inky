# Inky

A meeting bot for Google ADK agents. Inky joins an online meeting, keeps a live transcript, and listens for its
name. When someone says "Hey Inky, ..." (or "..., Inky?", or types `@inky ...` in chat), the question goes to an
ADK agent along with the two minutes of conversation before it, and the answer is posted in the meeting chat.

```
meeting (Teams / Meet / Zoom)
   ^ chat answers          | captions, chat
   |                       v
Attendee (Docker, :8000)  -- signed webhooks -->  bot service (:8090)  -- /run -->  ADK agent (:8001)
   headless browser bot                            transcript, wake word            tools read the transcript
                                                                         <-- HTTP --
```

- **Attendee** ([attendee-labs/attendee](https://github.com/attendee-labs/attendee), self-hosted) joins the meeting
  and supplies captions and chat. It sits behind a `MeetingProvider` interface, so it can be replaced.
- **bot service** (`bot_service/`) stores the transcript, detects the wake word and talks to the agent. Any ADK app
  served by `adk api_server` works (`INKY_ADK_APP`).
- **agent** (`agent/inky_agent/`) is a small ADK agent. Its tools read the meeting (`get_transcript`,
  `search_transcript`, `get_meeting_info`) and indexed code (`search_code`, `read_code`).

Status: a working prototype on Windows with Teams. See [PLAN.md](PLAN.md) for the plan and the phase findings.

## Setup (once)

Needs Windows with Docker Desktop (WSL2) and Python 3.11+.

1. **Attendee:** follow [infra/attendee/README.md](infra/attendee/README.md). It clones Attendee next to this repo,
   builds it, and creates an account and API key at http://localhost:8000.
2. **Settings:** copy `.env.example` to `.env`, then run:
   ```powershell
   .\scripts\set-attendee-key.ps1
   ```
   ```powershell
   .\scripts\set-gemini-key.ps1
   ```
   Both prompt for the key without showing it. Also paste the webhook secret from Attendee's project settings
   into `.env` as `ATTENDEE_WEBHOOK_SECRET`. A free Gemini key comes from https://aistudio.google.com/apikey.
   Free-tier prompts may be used by Google, so use test meetings only.
3. **Python environments:**
   ```powershell
   py -3.12 -m venv bot_service\.venv; bot_service\.venv\Scripts\pip install -e "bot_service[dev]"
   ```
   ```powershell
   py -3.12 -m venv agent\.venv; agent\.venv\Scripts\pip install -e "agent[dev]"
   ```
   Add `-e "agent[litellm]"` instead to use non-Gemini models such as Ollama (`INKY_MODEL=ollama_chat/qwen2.5:7b`).

## Run

```powershell
.\scripts\start.ps1
```

This starts Attendee, the agent and the bot service, and waits until they answer. Logs go to `.run\`. Stop with
`.\scripts\start.ps1 -Stop`; add `-All` to stop Attendee's containers too.

Send Inky into a meeting, then admit it from the lobby:

```powershell
Invoke-RestMethod -Method Post http://localhost:8090/meetings -ContentType application/json -Body '{"meeting_url": "<meeting link>"}'
```

In the meeting, say "Hey Inky, what have we decided so far?" Inky posts "Listening" or "On it" in chat at once,
then the answer.

## Ask about code (sample)

Inky can also answer questions about code, using a local keyword index of one or more git repositories. As a
sample, index Inky's own repo:

```powershell
agent\.venv\Scripts\inky-index . --name inky
```

Then ask in a meeting: "Hey Inky, where do we check webhook signatures?" The agent uses `search_code` to find the
right lines and `read_code` to read more of a file, and answers with file paths and line numbers.

Only files git tracks are indexed (never `.env`), and indexes stay on this machine in `agent/.index/`. Re-run the
command after code changes; the running agent picks the new index up by itself. To search work repos, index them
the same way. The index is deliberately simple (see `agent/inky_agent/code_index.py`), so it can be swapped for
embeddings or a hosted search without changing the tools.

## API

The API answers only this machine, unless `INKY_API_TOKEN` is set; then send it as `Authorization: Bearer <token>`.

| | |
|---|---|
| `GET /meetings/{id}/transcript?last_n=&last_minutes=&speaker=&contains=&format=text` | The transcript at any time |
| `GET /meetings/{id}/requests` | Questions heard, with their context and answers |
| `POST /meetings/{id}/ask {"question"}` | Ask the agent directly; nothing is posted |
| `POST /meetings/{id}/chat {"message"}`, `POST /meetings/{id}/leave` | Talk or leave |

All routes: [PLAN.md, section 4](PLAN.md#4-interfaces). All settings: [.env.example](.env.example).

## Tests

```powershell
cd bot_service; .\.venv\Scripts\python -m pytest -q
```

```powershell
cd agent; .\.venv\Scripts\python -m pytest -q
```

The bot service tests replay real (anonymised) Attendee webhooks from `bot_service/tests/fixtures`, and use a fake ADK
server, so they need no network, keys or Docker.

## Data and privacy

Transcripts, chat and questions are stored in `bot_service/inky.db`, and agent sessions in
`agent/inky_agent/.adk/`. Both stay on this machine and are git-ignored, as is `.env`. Inky records no audio: it
reads the meeting's captions. Tell people in the meeting that Inky is listening.

Attendee is under the Elastic License 2.0: fine for personal and internal use, but not for offering as a hosted
service.
