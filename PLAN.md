# Plan: Teams meeting bot with wake word -> Google ADK agent (prototype on personal PC)

Drafted 2026-12-17. Docs checked that day: docs.attendee.dev (guides, OpenAPI spec), the Attendee repo (README, `LICENSE`, `init_env.py`, `attendee/settings/base.py`) and the ADK api-server docs. Check exact field names against your own Attendee checkout (`/api/v1` OpenAPI) before relying on them.

Status: phases 0-4 are done. Sections 2 and 4 describe the code as built; the rest is the original plan, with notes added as phases finished. Findings per phase: `bot_service/PHASE1_FINDINGS.md`, `bot_service/PHASE3_FINDINGS.md`, `agent/PHASE4_FINDINGS.md`.

## 0. Findings from the docs

| Topic | Docs say | Effect on plan |
|---|---|---|
| Teams chat send | `POST /api/v1/bots/{id}/send_chat_message` documents Teams explicitly (basic HTML `<p> <br> <b> <i> <a>` allowed); settings has `TEAMS_SEND_CHAT_MESSAGES_PROGRAMMATICALLY` | Likely works; Phase 1 confirms it |
| HTTPS webhooks | Enforced by env `REQUIRE_HTTPS_WEBHOOKS` (default true); `REQUIRE_PUBLIC_WEBHOOK_URLS` defaults false | Self-hosted: set it to `false` and post to `http://host.docker.internal:<port>`. No tunnel needed for webhooks |
| AWS needed? | `recording_settings.format` accepts `"none"`; `AWS_ENDPOINT_URL` exists (S3-compatible, so MinIO); `STORAGE_PROTOCOL=azure` is the alternative | Try recording `none` with dummy AWS values first; MinIO is the fallback |
| ADK session create | `POST /apps/{app}/users/{user}/sessions` with body `{"sessionId": "...", "state": {...}}`; a duplicate returns "Session already exists" | Treat "already exists" as success |
| ADK run body | camelCase: `appName`, `userId`, `sessionId`, `newMessage{role, parts[{text}]}`; `/run_sse` adds `streaming` | Use camelCase |
| Closed captions on Teams | `transcription_settings.meeting_closed_captions.teams_language` exists (it changes caption language for everyone in the meeting) | Free speech-to-text path for Teams; verify on a personal-Teams meeting |
| Realtime audio URL | `websocket_settings.audio.url` must start with `wss://`; no env override found | The audio phase needs a tunnel or local TLS |
| Bot speech | `/speech` requires Google TTS settings; `/output_audio` takes base64 `audio/mp3` | TTS without Google: synthesise yourself and use `/output_audio` |
| Teams audio | Teams web exposes one mixed stream; diarisation uses speaker events | Per-participant audio is probably unavailable on Teams |
| Auth | `Authorization: Token <API_KEY>`; `Content-Type: application/json` | - |
| Webhook signing | HMAC-SHA256, base64 digest, over canonical JSON (sorted keys, compact separators); the secret is base64 and must be decoded first; 3 retries with backoff; 10 s timeout; max 2 webhooks per bot or project | Copy the docs' sample verification code exactly |
| Platform | README roadmap lists ARM64 as not done | The PC must be x86-64 |
| License | Elastic License 2.0 (source-available, not OSI open source) | Fine for personal and internal use; not for offering as a hosted service |

Not verified: whether free Teams meetings give live captions to a guest, and whether `development.py` overrides any `base.py` defaults.

## 1. Architecture

```
 Teams meeting (personal, guest join)
        ^  chat / (later) audio            | captions or audio
        |                                  v
 +----------------------------------------------------+
 | Attendee (Docker: app + worker + Postgres + Redis) |
 |  headless Chrome bot, STT or captions, REST API    |
 +----------------------------------------------------+
   ^ REST: create bot, send_chat_message,   | webhooks: transcript.update,
   |       transcript, leave, output_audio  v bot.state_change, chat_messages.update
 +----------------------------------------------------+
 | bot-service (FastAPI, ours)                        |
 |  webhook receiver + signature check                |
 |  transcript store (SQLite)                         |
 |  wake-word detector + per-meeting state machine    |
 |  ADK client, responder (ack + answer)              |
 |  GET /meetings/{id}/transcript                     |
 +----------------------------------------------------+
   | POST /run (HTTP)            ^ tool calls (HTTP): get_transcript
   v                             |
 +----------------------------------------------------+
 | ADK agent (`adk api_server`, Python)               |
 |  tools: get_transcript, search_docs*, search_code* |
 +----------------------------------------------------+   * stubs for later
```

- **Attendee** owns everything Teams-specific: joining, lobby, captions or STT, chat send, audio in and out.
- **bot-service** owns meeting state, the transcript, wake logic and orchestration. It has no LLM code.
- **ADK agent** owns reasoning and tools. It only knows the bot-service transcript API, never Attendee.
- **MeetingProvider interface** in bot-service (`create_bot`, `send_chat`, `get_transcript`, `leave`, `speak`) wraps Attendee, so a Playwright scraper or a Microsoft Graph bot can replace it later.

## 2. Repo layout

```
inky/
  .env.example                 # every setting, no values (.env itself is git-ignored)
  infra/attendee/README.md     # pinned Attendee commit, setup and env overrides
  scripts/                     # set-attendee-key.ps1, set-gemini-key.ps1, capture_webhooks.py
  assets/                      # logo, camera-tile PNG and the HTML it is rendered from
  bot_service/
    app/
      main.py                  # FastAPI app: routes, auth middleware, background loops
      config.py                # Settings from env / .env
      webhooks.py              # signature check, apply webhooks, bot chat echo tracking
      store.py                 # SQLite: meetings, utterances, chat, requests
      agent_client.py          # AgentBackend interface + ADK HTTP client
      providers/base.py        # MeetingProvider interface
      providers/attendee.py    # Attendee REST client
      wake/matcher.py          # find the wake name in one caption line
      wake/detector.py         # per-speaker state machine
      wake/service.py          # detectors -> requests -> agent -> chat
    tests/                     # pytest; fixtures/webhooks/*.json are Phase 1 captures (anonymised)
  agent/
    inky_agent/agent.py        # root_agent
    inky_agent/tools.py        # get_transcript, search_transcript, get_meeting_info
```
## 3. Phases

### Phase 0: Environment (0.5-1 day)
- Confirm the PC is x86-64. Install Docker Desktop with the WSL2 backend (works on Windows 11 Home).
- Clone Attendee inside the WSL filesystem (or set `core.autocrlf=input`) to avoid CRLF script breakage. Pin a commit.
- Build: `docker compose -f dev.docker-compose.yaml build`.
- Create the env file: `docker compose -f dev.docker-compose.yaml run --rm attendee-app-local python init_env.py`, saving the output as `.env` in UTF-8.
- `up`, then `exec attendee-app-local python manage.py migrate`.
- Sign up at localhost:8000 (the confirmation link is in the server logs) and create an API key.
- Add `REQUIRE_HTTPS_WEBHOOKS=false` to `.env`.
- **Deliverable:** `infra/attendee/README.md` with exact steps and the pinned commit.
- **Done when:** `GET http://localhost:8000/api/v1/bots` with the token returns 200.

### Phase 1: Verification spikes (1-2 days). Go/no-go for Attendee.
1. **Join:** create a free Teams meeting. `POST /api/v1/bots` with `meeting_url`, `bot_name`, `recording_settings: {"format": "none"}`, `transcription_settings: {"meeting_closed_captions": {"teams_language": "en-us"}}`. Admit it from the lobby. Watch the states `joining -> waiting_room -> joined_*`.
2. **Storage:** does the bot run with recording `none` and dummy AWS values? If not, add MinIO and set `AWS_ENDPOINT_URL`.
3. **Transcript:** does `GET /bots/{id}/transcript` fill up from captions? If free Teams has no captions for the guest, switch to Deepgram (free credit), then local faster-whisper via `OPENAI_BASE_URL`.
4. **Webhooks:** run a 20-line FastAPI echo on the host and register a bot-level webhook at `http://host.docker.internal:8080/webhooks/attendee`. Save raw bodies and headers as fixtures. Note whether a revised caption re-sends the utterance, and the latency from speech to webhook.
5. **Chat out:** call `send_chat_message` and confirm it appears in Teams chat. If not, try `TEAMS_SEND_CHAT_MESSAGES_PROGRAMMATICALLY=true`, then a signed-in bot.
6. **Chat in:** confirm `chat_messages.update` fires. This gives a typed "@Inky ..." trigger almost for free.
- **Deliverable:** a findings note and a fixtures folder.
- **Done when:** every risk in section 6 marked "Phase 1" has an answer. If join or transcript fails outright, switch to the Playwright fallback behind the same `MeetingProvider`.

### Phase 2: Transcript store and API (1-2 days)
- FastAPI skeleton, signature verification, idempotent ingest, SQLite schema.
- `POST /meetings` (creates the bot and registers webhooks), `GET /meetings/{id}/transcript`.
- A reconcile loop every 15-30 s using `transcript?updated_after=` to catch missed webhooks. Meeting status from `bot.state_change`.
- **Deliverable:** the running service and `scripts/join.py <teams-url>`.
- **Done when:** during a live call, `/meetings/{id}/transcript?format=text` shows the conversation with speakers within about 5 s, and replaying fixtures twice creates no duplicates.

### Phase 3: Wake-word detector (2-3 days)
- Normaliser, alias and fuzzy matcher, state machine (section 5), and table-driven unit tests built from real STT output from Phase 1.
- **Deliverable:** the `wake/` module, emitting `WakeRequest(meeting_id, speaker, question, utterance_ids)` to an asyncio queue.
- **Done when:** tests cover each edge case in section 5, and in a live call 9 of 10 "Hey Inky, ..." prompts trigger, with no trigger across 10 minutes of normal talk.

### Phase 4: ADK agent and integration (1-2 days)
- A minimal `root_agent` (Gemini via an AI Studio key) with a `get_transcript` tool.
- Run `adk api_server --port 8001` (port 8000 is taken by Attendee).
- `agent_client` creates a session per meeting, calls `/run`, and extracts the final text from the last model event.
- **Deliverable:** a curl-able agent, and a bot-service integration test with a fake ADK.
- **Done when:** a manual `POST /run` of "summarise the last 5 minutes" makes a tool call to bot-service and returns a correct summary.

### Phase 5: Response delivery (1 day). MVP.
- On wake, immediately post "Looking into it...", then the answer when ready.
- Convert markdown to the allowed HTML subset and escape the rest; split long answers; time out at 60 s with an apology; record each request in the `requests` table.
- **Done when:** end to end, a spoken question produces an ack in under 3 s and an answer in chat.

### Phase 6: Hardening (2-3 days)
- Cooldown, per-meeting queue, retries with backoff on Attendee and ADK calls, structured logs, `/healthz`.
- Graceful handling of `fatal_error` and `ended`; chat commands (`@Inky stop`, `@Inky leave`); a retention job.
- One-command start (compose for our two services); a join announcement in chat ("Inky is transcribing this meeting").
- **Done when:** a 60-minute test call survives a bot-service restart with no lost or duplicated utterances.

### Phase 7 (optional): Voice out, audio wake word (3-5 days)
- **TTS:** synthesise locally (Piper or edge-tts) to mp3 and send via `/output_audio`. Keep spoken answers to 2-3 sentences; post the full text in chat.
- **Audio wake word:** only if text-based wake is too slow or inaccurate. Needs a `wss://` endpoint (cloudflared), mixed audio at 16 kHz, and openWakeWord with a custom model. Teams audio is mixed, so speaker attribution comes from speech-start events.
- **Done when:** the bot speaks an answer and does not trigger on its own voice.

### Phase 8: RAG and repo hooks (later; interface only)
- Fill in the `search_docs` and `search_code` stubs. No bot-service changes.
- **Done when:** the agent cites a document or file path in an answer.

### Phase 9: Work-readiness decision (2-4 days of paperwork, not code)
- One-page brief for IT: data flow, where the transcript lives, retention, participant notice, license position, which LLM receives meeting content.
- Decision tree:
  1. Anonymous join allowed and IT accepts a browser bot: run Attendee on an internal VM or Kubernetes, with self-hosted STT or tenant captions.
  2. Anonymous join blocked: use an Attendee signed-in bot. This needs a dedicated account with 2FA disabled, which IT is likely to object to.
  3. Neither acceptable: build a Microsoft Graph Communications application-hosted media bot (C#/.NET, Windows Server, Azure Bot, `Calls.JoinGroupCall.All` and `Calls.AccessMedia.All` with admin consent, `updateRecordingStatus`). About 3-6 weeks. Only the `MeetingProvider` implementation changes.
  4. Lighter official option: Graph transcript APIs or Teams' own transcription. Not real-time enough for a wake word, but covers "get the transcript".

## 4. Interfaces

### bot-service HTTP

Everything except the webhook and `/healthz` answers only this machine (addressed as `localhost`), or any caller with `Authorization: Bearer $INKY_API_TOKEN` when that is set.

| Method and path | Purpose |
|---|---|
| `POST /meetings` `{meeting_url, bot_name?}` | Send a bot into a meeting; returns `{meeting_id, bot_id, state}` |
| `GET /meetings`, `GET /meetings/{id}` | Status |
| `GET /meetings/{id}/transcript?last_n=&last_minutes=&since_ms=&until_ms=&speaker=&contains=&format=json\|text` | Transcript at any time |
| `GET /meetings/{id}/requests` | Wake requests, each with the transcript just before it |
| `GET /meetings/{id}/chat`, `POST /meetings/{id}/chat {message}` | Meeting chat |
| `POST /meetings/{id}/ask {question, speaker?}` | Ask the agent directly (testing; nothing is posted) |
| `POST /meetings/{id}/leave` | Leave |
| `POST /webhooks/attendee` | Signed webhook sink |
| `GET /healthz` | Liveness |

**ADK calls:** one session per meeting, id `meeting-<sha256>`, created with state `{"meeting_id": ...}`; then `POST /run` (camelCase body). The message carries the speaker, how the question arrived, the two minutes of transcript before it, and the current date and time. Tools read `meeting_id` from session state, so the model cannot ask for another meeting.

**Data model:** see `SCHEMA` in `bot_service/app/store.py`.
## 5. Wake-word design

### Matching
- Normalise: lowercase, strip punctuation, collapse whitespace.
- Alias list seeded from real STT output in Phase 1, e.g. `inky, inkie, inkey` (seed from a spoken test; never "in key" or "inky black" as triggers; avoid aliases that match a participant's name).
- Fuzzy matching (rapidfuzz ratio about 85 or higher) only on the one or two tokens after a trigger prefix.
- Strict mode (default): require a prefix (`hey|hi|ok|okay|yo`) plus the name, or the name as the first token followed by a comma or pause. A bare "inky" mid-sentence does not trigger.
- Pick a name that is uncommon in your domain. If "Inky" is a product name at work, change it.

### Updates from Phase 1 (see `bot_service/PHASE1_FINDINGS.md`)
- Name candidates that survived Teams captions: Juno, Quill, Vex. Nyx became "next", Muse became "amuse".
- **Chosen name: Inky** (2026-12-17), with a squid mascot. A web check found no AI/meeting product using it (Quill, Juno, Nib, Scribbl, Jottoo all collide). Inky still needs its own spoken caption test.
- "Hey" was misheard once ("In Moxie"): accept the name as the first word of a line too, with a fuzzy prefix.
- **Backward-looking trigger:** support the name at the end of a sentence (`…can we do that, Juno?`). The question is the preceding sentence(s) from the same speaker.
- Every request carries recent context (last few lines / ~2 minutes before the wake word), so "that" and "what Sam just said" resolve.
- Identify the bot's own lines and chat by `sender_uuid`, never by name: Attendee disguises "Bot" with Cyrillic look-alikes.

### State machine per meeting: `IDLE -> ARMED(speaker, deadline) -> DISPATCHED -> IDLE`
- **Wake and question in one utterance:** the text after the name is the question. Wait about 1.5 s for a continuation from the same speaker, then dispatch.
- **Wake only ("Hey Inky."):** go to ARMED and collect that speaker's following utterances until 2 s of silence or a 10 s cap. If nothing arrives in 8 s, say no question was caught and disarm. (Built: "Listening" is posted as soon as the bare wake is heard.)
- **Revised utterances:** captions may re-emit the same utterance with more text. Key on the utterance, restart the settle timer on each update, and never dispatch the same utterance twice.

### Edge cases

| Case | Handling |
|---|---|
| Another speaker interjects while ARMED | Collect only the waker's utterances; others go to the transcript only |
| Two people wake at once | Each gets their own request and ack; the agent answers one meeting at a time |
| Repeat trigger | 5 s cooldown per speaker; identical questions within 30 s are ignored |
| False positive | Strict prefix rule; the chat ack makes it visible; "Inky cancel" / "never mind" cancels |
| Name in third person ("ask Inky later") | No trigger: no prefix, not sentence-initial |
| Bot hears its own TTS or chat | Mark bot utterances (`is_bot`) and exclude them; suspend the detector while audio plays plus 1 s; ignore the bot's own chat |
| Long-running answer | Ack immediately; 60 s timeout; newer questions queue |
| Late STT | Order by `timestamp_ms`, not arrival time |
| Typed trigger | `@inky` or `inky:` in chat goes through the same pipeline, exact match |

## 6. Risks and unknowns

| Risk | Verify | Mitigation |
|---|---|---|
| Guest bot cannot join personal Teams, or gets stuck in the lobby | Phase 1 | Admit manually; signed-in bot; Playwright fallback |
| Attendee will not run without real S3 | Phase 1 | MinIO with `AWS_ENDPOINT_URL` |
| No live captions for a guest in free Teams | Phase 1 | Deepgram, or local Whisper via `OPENAI_BASE_URL` |
| Caption latency or quality hurts wake detection | Phase 1 | Deepgram with keyterms for the name; audio wake word in Phase 7 |
| Teams chat send fails for guests | Phase 1 | `TEAMS_SEND_CHAT_MESSAGES_PROGRAMMATICALLY`; signed-in bot; speak the answer |
| Teams UI change breaks the bot | Ongoing | Pin an Attendee commit; `MeetingProvider` abstraction |
| Signature mismatch from canonicalisation | Phase 2 | Copy the docs' sample exactly; test with fixtures |
| Docker on Windows: CRLF, Chrome memory | Phase 0 | Clone in WSL; give WSL 6-8 GB; one bot at a time |
| `wss://`-only audio | Phase 7 | cloudflared tunnel |
| Docs were machine-read | Phase 0-1 | Check `/api/v1` OpenAPI on your instance |
| Work tenant blocks anonymous or bot participants; consent and recording rules | Phase 9 | Decision tree; never join work meetings from the prototype |

## 7. Effort (one developer)

| Phase | Days |
|---|---|
| 0 Environment | 0.5-1 |
| 1 Spikes | 1-2 |
| 2 Store and API | 1-2 |
| 3 Wake word | 2-3 |
| 4 ADK | 1-2 |
| 5 Delivery | 1 |
| 6 Hardening | 2-3 |
| **MVP (0-5)** | **about 6-11** |
| **Solid prototype (0-6)** | **about 8-14** |
| 7 Voice (optional) | 3-5 |
| 8 RAG | separate project |
| 9 Work-readiness | 2-4, plus waiting on IT |

Working evenings, expect 2-4 weeks to the MVP. The risk is in the Phase 1 unknowns, not the code.

## 8. Cost

- Attendee self-hosted, Postgres, Redis, SQLite, cloudflared quick tunnels, personal Teams: free.
- Closed-caption transcription: free.
- Deepgram: free starting credit (check current terms); after that roughly a few tenths of a dollar per meeting hour.
- Local Whisper: free, but slow without a GPU.
- Gemini for ADK: the AI Studio free tier is enough for prototyping, but free-tier prompts may be used for training, so never send work content through it.
- TTS: Piper or edge-tts free; Google TTS has a free monthly tier.
- Work deployment: a VM or cluster plus paid LLM and STT under company agreements; the Graph route adds Azure Bot and Windows Server hosting.
