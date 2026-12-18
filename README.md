# Inky

Puts your Google ADK agent in a live meeting. Inky joins an online meeting, keeps a live transcript, and listens
for its name. When someone says "Hey Inky, ..." (or "..., Inky?", or types `@inky ...` in chat), the question goes
to your ADK agent along with the two minutes of conversation before it, and the answer is posted in the meeting
chat.

ADK can already serve agents in Teams *chat* (its experimental `TeamsRunner`); what it lacks is a presence in the
live meeting itself: hearing a spoken question, knowing what was just said, and answering while the meeting goes
on. That is the gap Inky fills. The agent is yours: bring one with your own tools, RAG or MCP servers, and Inky
bridges it into the meeting.

| Platform | Status |
|---|---|
| Microsoft Teams (free, teams.live.com) | Tested live: captions, spoken and chat wake, formatted answers, join notice |
| Microsoft Teams (work accounts) | Untested; the tenant may block guest bots, so check with IT |
| Google Meet, Zoom | Supported by Attendee and wired up here, but not yet tried in a real meeting |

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
- **agent** (`agent/inky_agent/`) is a sample ADK agent; point `INKY_ADK_APP` at your own to replace it. Its tools
  read the meeting (`get_transcript`, `search_transcript`, `get_meeting_info`), indexed code (`search_code`,
  `read_code`) and git history (`list_commits`, `show_commit`).

When Inky joins it says so in chat ("I read this meeting's live captions, no audio is recorded"; change or turn off
with `INKY_JOIN_MESSAGE`). Answers are formatted for each chat: bold, lists and links in Teams, plain text
elsewhere. Inky leaves by itself after a minute alone in the meeting, 10 quiet minutes, or 10 minutes unadmitted
in the lobby.

Status: a working prototype, run on Windows. See [PLAN.md](PLAN.md) for the plan and the phase findings.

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

## Bring your own agent and tools

Inky passes each question to an ADK app; set `INKY_ADK_APP` (and `INKY_ADK_URL`) to use yours instead of the
sample. Its tools are its own business: RAG, search, or any MCP server through ADK's `McpToolset` (needs
`pip install mcp`). Keep tools read-only, or allow only the read-only ones, because anyone in the meeting can ask
Inky to use them:

```python
from google.adk.tools.mcp_tool import McpToolset, StdioConnectionParams
from mcp import StdioServerParameters

docs = McpToolset(
    connection_params=StdioConnectionParams(server_params=StdioServerParameters(command="my-docs-mcp-server")),
    tool_filter=["search_docs", "read_doc"],   # only these tools reach the agent
)
root_agent = Agent(name="my_agent", model="gemini-3.5-flash", instruction="...", tools=[docs])
```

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
reads the meeting's captions. It announces itself in chat when it joins; still tell people that Inky is listening.

## License

Inky is licensed under the [Apache License 2.0](LICENSE).

Attendee is a separate project under the Elastic License 2.0, cloned and run next to Inky, not included in it. That
license is fine for personal and internal use, but does not allow offering Attendee to others as a hosted service.
