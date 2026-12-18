# Phase 3 findings: wake word (2026-12-17)

## What was built

- `app/wake/matcher.py`: finds the wake name in one caption line.
  - **Leading:** "Hey Inky, …", "Okay Inky …", "Inky, …", fillers first ("So, hey Inky").
  - **Trailing:** "…, Inky?" and "… inky?". The comma is optional, but a mention word must not come before the name ("Did you tell Inky?" doesn't trigger).
  - **Mishearings by position:**
    - "Yankee" counts only after hey/ok.
    - Merged forms ("Hankey", "Henke", "Hinky") count only as the first word.
    - Ingy and Inky spellings count anywhere a name may be.
  - Cancel phrases ("Inky, never mind").
  - Chat triggers: `@inky …` and `inky: …`.
- `app/wake/detector.py`: a state machine for each meeting and speaker.
  - **Settle:** waits 1.5 s so the same speaker can finish the question.
  - **Armed:** after a bare "Hey Inky", posts "Listening" at once, waits 8 s for the next line, then says it didn't catch a question.
  - **Separate speakers:** other people's lines never join someone's question.
  - **Limits:** a 20 s cap on one question, a 5 s cooldown per speaker, and a 30 s duplicate filter.
- `app/wake/service.py`: stores each request with the **2 minutes of transcript before the wake word** as context. With no agent configured it posts "Heard X: “…”" in chat; Phase 4 sends the question to ADK.
  - It never wakes on the bot's own speech or chat.
- The backfill loop also checks lines younger than 30 s, so a lost webhook doesn't lose a question.
- `GET /meetings/{id}/requests` lists the heard requests.
- Settings: `INKY_WAKE_NAME`, `INKY_WAKE_ALIASES`, `INKY_ACK_IN_CHAT`.

## How Teams captions "Hey Inky" (three live runs, one speaker)

| Captioned as | Times | Handled |
|---|---|---|
| Hey, Inky / Hey, inky / Hey, Inki | 5 | ✅ |
| Hey, Yankee | 8 | ✅ (after a prefix only) |
| Hankey / Hanky / Henke (merged) | 3 | ✅ (first word only) |
| inky? at the end without a comma | 2 | ✅ |
| "PG." | 1 | ❌ too garbled |

- **Final run:** 6 of 7 spoken wakes caught live ("Henke" was added afterwards), and both questions came through correctly.
- **Mentions:** "I was telling Inkie about the budget" was correctly ignored.
- **The biggest risk is "Yankee":** Teams prefers that real word over "Inky". It's limited to "hey/ok + Yankee" to avoid baseball talk. Further mishearings will need to be logged and added from real meetings.
- **Pacing:** a clear pause after the name helps. "Hey Inky." on its own line, followed by the question, works well (armed mode).

## Other findings

- **Free Teams ends meetings at 60 minutes.** Attendee kept reporting `joined_recording` for the dead meeting; the bot didn't notice the meeting had ended. → Phase 6: detect when a meeting ends (no captions or participants for N minutes, or check the bot's page).
- **Restarting the service drops webhooks** (no retry seen). The backfill loop fills the gap; wake checks now cover lines younger than 30 s.
- **Chat:** curly quotes and other UTF-8 show correctly in Teams. PowerShell 5.1 garbles them only in its own output, because the JSON has no charset.
- **Not live-tested:** the typed `@inky` chat trigger. It's covered by tests, but no `@inky` message was sent during the runs.

## Ideas for later

- Keep a log of near-misses (lines with a word close to the name that didn't trigger) to grow the alias list from real meetings.
- A short earcon or reaction emoji instead of a chat message when armed ("Listening"), so the chat stays clean.
