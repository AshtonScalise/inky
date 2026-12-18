# Phase 1 findings (2026-12-17)

Setup: Attendee at commit `2b59e3e`, running locally in Docker (dev compose). Free personal Teams meeting ("Atlas bot test") hosted from teams.live.com. A second participant ("Alex Guest" in the fixtures) joined from Chrome to provide speech. Bot `bot_VrG7BkPMTd0UeX1p`, created with `recording_settings.format = "none"`, Teams closed captions (`en-us`), and a bot-level webhook to `http://host.docker.internal:8080/webhooks/attendee`.

**Verdict: go.** Attendee is good enough for the prototype. No fallback needed.

| # | Spike | Result | Notes |
|---|---|---|---|
| 1 | Guest bot joins free Teams | ✅ | Bot appears in the lobby as "Test Bot (Unverified)". The host must admit it. The `waiting_room` state is **not** reported unless `ENABLE_WAITING_ROOM_STATE_FOR_WEB_BOTS` is enabled: the bot stays `joining` while in the lobby. |
| 2 | Runs without real AWS | ✅ | Dummy AWS values + recording `none`: no storage errors. MinIO not needed. (State still reads `joined_recording`.) |
| 3 | Transcript from Teams captions | ✅ | Captions are enabled automatically by the bot. Free, no speech-to-text provider needed. |
| 4 | Webhooks to the host over http | ✅ | `REQUIRE_HTTPS_WEBHOOKS=false` + `host.docker.internal` works without a tunnel. Every request carries `X-Webhook-Signature`. |
| 5 | Bot sends chat | ✅ | `POST /bots/{id}/send_chat_message {"to": "everyone", "message": ...}` → 200, shows in Teams chat as "Test Bot (Guest)". |
| 6 | Bot receives chat | ✅ | `chat_messages.update` webhook fires for human messages, and also for the bot's own messages. |

## Latency
- Final caption line → webhook: about 1–2 s after the speaker pauses.
- Teams emits partial captions about every 300 ms (`CaptionUpdate` with `isFinal: false`, visible in worker logs); Attendee forwards only finals. That's a possible future speed-up for wake detection.

## Payloads (see `bot_service/tests/fixtures/webhooks/`, 24 samples)
- `transcript.update.data`: `speaker_name`, `speaker_uuid`, `speaker_user_uuid` (null for guests), `speaker_is_host`, `timestamp_ms`, `duration_ms`, `transcription.transcript`. **No word-level timings** with captions.
- `chat_messages.update.data`: `id`, `text`, `to`, `sender_name`, `sender_uuid`, `sender_user_uuid`, `timestamp_ms`.
- Speaker ids look like `8:guest:<uuid>` for guests and `8:live:<account>` for signed-in personal accounts.
- Each caption line came as exactly one webhook in this test; no revised re-sends were observed. Still upsert by (`meeting`, `speaker_uuid`, `timestamp_ms`) to be safe.

## Gotchas
- **Bot display name is disguised:** Attendee replaced letters in "Bot" with Cyrillic look-alikes (`Test Воt`, U+0412 U+043E). Identify the bot's own messages and lines by its `sender_uuid` (learned from its first chat message or participant events), **never by name**.
- The bot receives its own chat messages: filter them out or it could trigger itself.
- An embedded browser without microphone permission can still host the meeting and admit people; use a normal browser to speak.

## Wake-name test (Teams captions, one speaker, en-us)

| Said | Caption | Verdict |
|---|---|---|
| Hey Nyx, what's on the agenda today? | "Hey, Nix. What's on the agenda today?" | alias needed |
| Hey Juno, summarize… | "Hey, Juno, summarize…" | ✅ |
| Hey Muse, what did I just say? | "…Amuse." + separate line "What did I just say?" | ❌ |
| Hey Dot, write that down. | "Hey dot write that down." | ⚠️ common word |
| Hey Quill, any action items? | "Hey Quill, any action items?" | ✅ |
| Hey Moxie, who's talking right now? | "In Moxie, who's talking right now?" | ⚠️ "Hey" misheard |
| Hey Vex, are you listening? | "Hey, vex, are you listening?" | ✅ |
| We should ship this on Friday. Can we do that, Nyx? | "We should ship this Friday." / "Can we do that next?" | ❌ trailing name lost |
| I was telling Juno about the budget yesterday. | "I was telling Juno about the budget yesterday." | ✅ passing mention, must not trigger |

**Recommendation:** Juno (best), Quill or Vex. Avoid Nyx ("next"), Muse ("amuse") and Dot.

**Detector implications (Phase 3):**
- The prefix can be misheard ("In Moxie"): also accept the name as the first word of a line, and a fuzzy prefix.
- A question can arrive on the next caption line: keep listening to the same speaker after a bare wake word.
- Support a trailing name (`…, Juno?`) that refers back to the preceding sentence(s).
- A mid-sentence mention ("telling Juno about") must not trigger.
- Always attach recent context (the last few lines / ~2 min before the wake word) to each request.
