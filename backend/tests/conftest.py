"""Shared fixtures: every test gets its own empty SQLite database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import main

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = REPO_ROOT / "examples"


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Tests drive the scheduler by hand and must never send real alerts.
    monkeypatch.setenv("SCRAPEGUARD_SCHEDULER", "off")
    monkeypatch.delenv("SCRAPEGUARD_SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SCRAPEGUARD_DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DB_PATH", tmp_path / "test.db")
    with TestClient(main.app) as test_client:  # runs the lifespan, which creates tables
        yield test_client


def make_job(index: int, **overrides: Any) -> dict[str, Any]:
    job = {
        "title": f"Engineer {index}",
        "company": f"Company {index}",
        "location": "Bengaluru",
        "source_url": f"https://example.com/jobs/{index}",
    }
    job.update(overrides)
    return job


def good_records(count: int = 10) -> list[dict[str, Any]]:
    return [make_job(i) for i in range(count)]


def records_missing_company(count: int = 10, missing: int = 3) -> list[dict[str, Any]]:
    return [make_job(i, company=None) if i < missing else make_job(i) for i in range(count)]


def load_example(name: str) -> Any:
    return json.loads((EXAMPLES / name).read_text())


@pytest.fixture()
def source_id(client: TestClient) -> str:
    response = client.post(
        "/api/sources",
        json={"name": "Test Jobs", "target_url": "https://example.com/jobs", "collector_id": "c_test123", "min_records": 3},
    )
    assert response.status_code == 201
    return response.json()["id"]


@pytest.fixture()
def sent_alerts(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, str]]]:
    """Configure fake Slack and Discord webhooks and capture what would be posted."""
    from backend.app import notify

    posted: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setenv("SCRAPEGUARD_SLACK_WEBHOOK_URL", "https://hooks.slack.test/abc")
    monkeypatch.setenv("SCRAPEGUARD_DISCORD_WEBHOOK_URL", "https://discord.test/api/webhooks/xyz")
    monkeypatch.setattr(notify, "post_json", lambda url, payload: posted.append((url, payload)))
    monkeypatch.setattr(notify, "run_in_background", lambda task: task())  # deliver synchronously
    return posted
