"""Incident alerts to Slack and Discord through incoming webhooks.

Configure with environment variables (leave unset to disable a channel):

    SCRAPEGUARD_SLACK_WEBHOOK_URL    https://hooks.slack.com/services/...
    SCRAPEGUARD_DISCORD_WEBHOOK_URL  https://discord.com/api/webhooks/...

Alerts are sent on a background thread so a slow or broken webhook never
delays or fails a scraper run. Delivery failures are logged, never raised.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request
from collections.abc import Callable

log = logging.getLogger("scrapeguard.notify")

# channel name -> (environment variable, JSON key the service expects for the message text)
CHANNELS: dict[str, tuple[str, str]] = {
    "slack": ("SCRAPEGUARD_SLACK_WEBHOOK_URL", "text"),
    "discord": ("SCRAPEGUARD_DISCORD_WEBHOOK_URL", "content"),
}
TIMEOUT_SECONDS = 10
MAX_MESSAGE_CHARS = 1900  # Discord rejects messages over 2000 characters


def configured_channels() -> list[str]:
    return [name for name, (env_var, _) in CHANNELS.items() if os.getenv(env_var, "").strip()]


def post_json(url: str, payload: dict[str, str]) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ScrapeGuard-AI"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        response.read()


def deliver(message: str) -> dict[str, str]:
    """Send one message to every configured channel. Returns {channel: "sent" | "failed"}."""
    if len(message) > MAX_MESSAGE_CHARS:
        message = message[: MAX_MESSAGE_CHARS - 1] + "…"
    results: dict[str, str] = {}
    for name, (env_var, key) in CHANNELS.items():
        url = os.getenv(env_var, "").strip()
        if not url:
            continue
        try:
            post_json(url, {key: message})
            results[name] = "sent"
        except Exception as exc:  # never let an alert failure break a run
            # Log the error type only: the webhook URL is a secret and may appear in messages.
            log.warning("Alert to %s failed: %s", name, exc.__class__.__name__)
            results[name] = "failed"
    return results


def run_in_background(task: Callable[[], object]) -> None:
    threading.Thread(target=task, daemon=True).start()


def notify(message: str) -> None:
    """Fire-and-forget alert. Does nothing when no channel is configured."""
    if configured_channels():
        run_in_background(lambda: deliver(message))
