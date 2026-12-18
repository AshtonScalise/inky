"""Settings, read from environment variables, falling back to inky/.env."""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values = {}
    # same rules as the agent's loader: tolerate a BOM (PowerShell writes one) and surrounding quotes
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value
    return values


@dataclass
class Settings:
    attendee_url: str = "http://localhost:8000"
    attendee_api_key: str = ""
    # base64 text, exactly as Attendee's project settings page shows it
    webhook_secret_b64: str = ""
    # where Attendee (inside Docker) should send webhooks
    public_webhook_url: str = "http://host.docker.internal:8090/webhooks/attendee"
    db_path: str = str(REPO_ROOT / "bot_service" / "inky.db")
    bot_name: str = "Inky"
    reconcile_interval_s: float = 20.0
    verify_signatures: bool = True
    wake_name: str = "inky"
    wake_aliases: str = ""   # comma-separated caption spellings; empty = the built-in list in wake/matcher.py
    ack_in_chat: bool = True                                   # post what was heard / "Yes?" in meeting chat
    # posted once when the bot joins, so people know it is there; "off" = none. {name} = bot_name
    join_message: str = ("Hi, I'm **{name}**. I read this meeting's live captions (no audio is recorded) so I can "
                         "answer questions about it. Say \"Hey {name}, ...\" or type @{name} in chat.")
    # Google ADK agent (any app served by `adk api_server`); empty URL = no agent, just echo what was heard
    adk_url: str = "http://localhost:8001"
    adk_app: str = "inky_agent"
    adk_timeout_s: float = 60.0
    # Shared secret for the HTTP API (Bearer token). Empty = API only answers requests from this machine.
    api_token: str = ""
    # PNG shown as the bot's camera tile; empty = none
    bot_image_path: str = str(REPO_ROOT / "assets" / "inky-video-tile.png")

    @property
    def webhook_secret(self) -> bytes:
        return base64.b64decode(self.webhook_secret_b64) if self.webhook_secret_b64 else b""

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Settings":
        file_values = _read_env_file(env_file or REPO_ROOT / ".env")

        def get(name: str, default: str) -> str:
            return os.environ.get(name) or file_values.get(name) or default

        adk_url = get("INKY_ADK_URL", cls.adk_url).rstrip("/")
        join_message = get("INKY_JOIN_MESSAGE", cls.join_message)
        return cls(
            join_message="" if join_message.lower() in ("none", "off") else join_message,
            attendee_url=get("ATTENDEE_URL", cls.attendee_url).rstrip("/"),
            attendee_api_key=get("ATTENDEE_API_KEY", ""),
            webhook_secret_b64=get("ATTENDEE_WEBHOOK_SECRET", ""),
            public_webhook_url=get("INKY_PUBLIC_WEBHOOK_URL", cls.public_webhook_url),
            db_path=get("INKY_DB_PATH", cls.db_path),
            bot_name=get("INKY_BOT_NAME", cls.bot_name),
            reconcile_interval_s=float(get("INKY_RECONCILE_INTERVAL_S", str(cls.reconcile_interval_s))),
            verify_signatures=get("INKY_VERIFY_SIGNATURES", "true").lower() != "false",
            wake_name=get("INKY_WAKE_NAME", cls.wake_name).lower(),
            wake_aliases=get("INKY_WAKE_ALIASES", cls.wake_aliases).lower(),
            ack_in_chat=get("INKY_ACK_IN_CHAT", "true").lower() != "false",
            adk_url="" if adk_url.lower() in ("none", "off") else adk_url,
            adk_app=get("INKY_ADK_APP", cls.adk_app),
            bot_image_path=get("INKY_BOT_IMAGE", cls.bot_image_path),
            api_token=get("INKY_API_TOKEN", ""),
            adk_timeout_s=float(get("INKY_ADK_TIMEOUT_S", str(cls.adk_timeout_s))),
        )

    def wake_config(self):
        from .wake.matcher import WakeConfig
        aliases = {a.strip() for a in self.wake_aliases.split(",") if a.strip()} or WakeConfig().aliases
        return WakeConfig(name=self.wake_name, aliases=aliases | {self.wake_name})
