"""Slack/Discord alerts and one-incident-per-outage behaviour."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import notify
from backend.tests.conftest import good_records, records_missing_company


def ingest(client: TestClient, source_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    response = client.post(f"/api/sources/{source_id}/ingest", json={"records": records})
    assert response.status_code == 201, response.text
    return response.json()


def messages(sent: list[tuple[str, dict[str, str]]]) -> list[str]:
    return [payload.get("text") or payload.get("content") for _, payload in sent]


class TestDeliver:
    def test_nothing_is_sent_without_configuration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SCRAPEGUARD_SLACK_WEBHOOK_URL", raising=False)
        monkeypatch.delenv("SCRAPEGUARD_DISCORD_WEBHOOK_URL", raising=False)
        assert notify.configured_channels() == []
        assert notify.deliver("hello") == {}

    def test_uses_each_services_message_key(self, sent_alerts: list) -> None:
        assert notify.deliver("hello") == {"slack": "sent", "discord": "sent"}
        assert sent_alerts == [
            ("https://hooks.slack.test/abc", {"text": "hello"}),
            ("https://discord.test/api/webhooks/xyz", {"content": "hello"}),
        ]

    def test_long_messages_are_trimmed_for_discord(self, sent_alerts: list) -> None:
        notify.deliver("x" * 5000)
        assert all(len(text) <= notify.MAX_MESSAGE_CHARS for text in messages(sent_alerts))

    def test_a_failing_webhook_is_reported_not_raised(self, sent_alerts: list, monkeypatch: pytest.MonkeyPatch) -> None:
        def flaky(url: str, payload: dict[str, str]) -> None:
            if "slack" in url:
                raise TimeoutError("slow")
            sent_alerts.append((url, payload))

        monkeypatch.setattr(notify, "post_json", flaky)
        assert notify.deliver("hello") == {"slack": "failed", "discord": "sent"}


class TestIncidentAlerts:
    def test_opening_an_incident_alerts_with_the_reason(self, client: TestClient, source_id: str, sent_alerts: list) -> None:
        ingest(client, source_id, records_missing_company(10, missing=3))
        texts = messages(sent_alerts)
        assert len(texts) == 2  # once to Slack, once to Discord
        assert "incident on Test Jobs" in texts[0]
        assert "company completeness is 70.0%" in texts[0]

    def test_resolving_an_incident_alerts(self, client: TestClient, source_id: str, sent_alerts: list) -> None:
        ingest(client, source_id, records_missing_company(10, missing=3))
        sent_alerts.clear()
        ingest(client, source_id, good_records(10))
        assert "incident resolved on Test Jobs" in messages(sent_alerts)[0]

    def test_healthy_runs_send_nothing(self, client: TestClient, source_id: str, sent_alerts: list) -> None:
        ingest(client, source_id, good_records(10))
        assert sent_alerts == []

    def test_repeated_failures_join_the_open_incident_and_alert_once(self, client: TestClient, source_id: str, sent_alerts: list) -> None:
        first = ingest(client, source_id, records_missing_company(10, missing=3))
        second = ingest(client, source_id, records_missing_company(10, missing=4))
        third = ingest(client, source_id, records_missing_company(10, missing=5))

        assert first["incident"]["ongoing"] is False
        assert second["incident"] == {**second["incident"], "id": first["incident"]["id"], "ongoing": True}
        assert third["incident"]["id"] == first["incident"]["id"]
        assert len(client.get("/api/incidents").json()) == 1
        assert len(sent_alerts) == 2  # only the first failure alerted (Slack + Discord)

        timeline = client.get("/api/incidents").json()[0]["timeline"]
        assert len(timeline) == 3  # one entry per failing run


class TestTestEndpoint:
    def test_reports_missing_configuration(self, client: TestClient) -> None:
        response = client.post("/api/notifications/test")
        assert response.status_code == 409
        assert "SCRAPEGUARD_SLACK_WEBHOOK_URL" in response.json()["detail"]

    def test_sends_to_configured_channels(self, client: TestClient, sent_alerts: list) -> None:
        response = client.post("/api/notifications/test")
        assert response.json() == {"results": {"slack": "sent", "discord": "sent"}}
