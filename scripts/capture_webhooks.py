"""Capture raw Attendee webhooks as test fixtures (how the Phase 1 fixtures were made; reuse it for Meet/Zoom).

Run:  python scripts/capture_webhooks.py [port]   (listens on 0.0.0.0:8080; anonymise the files before committing)
Attendee (in Docker) reaches it at http://host.docker.internal:8080/webhooks/attendee
No signature check here on purpose: the goal is to capture real payloads.
"""
import json
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
FIXTURES = Path(__file__).resolve().parent.parent / "bot_service" / "tests" / "fixtures" / "webhooks"
FIXTURES.mkdir(parents=True, exist_ok=True)
_counter = 0


def summarize(body: dict) -> str:
    trigger = body.get("trigger", "?")
    data = body.get("data") or {}
    if trigger == "transcript.update":
        text = (data.get("transcription") or {}).get("transcript", "")
        return f"[{data.get('speaker_name', '?')} @ {data.get('timestamp_ms')}ms] {text}"
    if trigger == "bot.state_change":
        return f"{data.get('old_state')} -> {data.get('new_state')} ({data.get('event_type')}/{data.get('event_sub_type')})"
    if trigger == "chat_messages.update":
        return f"chat from {data.get('sender_name', '?')}: {data.get('text', '')}"
    if trigger.startswith("participant_events"):
        return f"{data.get('participant_name', '?')}: {data.get('event_type', '')}"
    return json.dumps(data)[:160]


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        global _counter
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        received = time.time()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {"_unparsed": raw.decode("utf-8", "replace")}
        _counter += 1
        trigger = body.get("trigger", "unknown").replace(".", "_")
        out = FIXTURES / f"{datetime.now():%Y%m%d_%H%M%S}_{_counter:04d}_{trigger}.json"
        out.write_text(json.dumps({
            "received_at": received,
            "headers": {k: v for k, v in self.headers.items()},
            "body": body,
        }, indent=2), encoding="utf-8")
        print(f"{datetime.now():%H:%M:%S} {body.get('trigger', '?'):<32} {summarize(body)}", flush=True)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    print(f"Listening on 0.0.0.0:{PORT}; saving to {FIXTURES}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
