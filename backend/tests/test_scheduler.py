"""Scheduled collector runs (Bright Data CLI mocked)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.tests.conftest import good_records


@pytest.fixture()
def fake_cli(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the Bright Data CLI. Set state['fail'] to make it error."""
    state: dict[str, Any] = {"calls": 0, "fail": False, "records": good_records(10)}

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        state["calls"] += 1
        if state["fail"]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="fetch failed")
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(state["records"]), stderr="")

    monkeypatch.setattr(main.subprocess, "run", run)
    return state


def later(hours: float) -> datetime:
    return datetime.now(UTC) + timedelta(hours=hours)


class TestScheduleEndpoints:
    def test_default_interval_is_six_hours(self, client: TestClient, source_id: str) -> None:
        schedule = client.put(f"/api/sources/{source_id}/schedule", json={}).json()
        assert schedule["interval_minutes"] == 360
        assert schedule["last_run_at"] is None

    def test_intervals_under_an_hour_are_rejected(self, client: TestClient, source_id: str) -> None:
        assert client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 5}).status_code == 422

    def test_source_without_collector_cannot_be_scheduled(self, client: TestClient) -> None:
        source = client.post("/api/sources", json={"name": "Manual", "target_url": "https://example.com"}).json()
        assert client.put(f"/api/sources/{source['id']}/schedule", json={}).status_code == 409

    def test_schedules_can_be_listed_updated_and_removed(self, client: TestClient, source_id: str) -> None:
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 120})
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 180})
        assert [s["interval_minutes"] for s in client.get("/api/schedules").json()] == [180]
        assert client.delete(f"/api/sources/{source_id}/schedule").status_code == 204
        assert client.get("/api/schedules").json() == []


class TestSchedulerTick:
    def test_nothing_runs_before_it_is_due(self, client: TestClient, source_id: str, fake_cli: dict) -> None:
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 360})
        assert main.scheduler_tick(later(1)) == []
        assert fake_cli["calls"] == 0

    def test_due_source_runs_and_is_ingested(self, client: TestClient, source_id: str, fake_cli: dict) -> None:
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 360})
        assert main.scheduler_tick(later(7)) == [{"source_id": source_id, "status": "healthy", "error": None}]
        assert fake_cli["calls"] == 1
        assert client.get("/api/dashboard").json()["stats"]["successfulRuns"] == 1

        schedule = client.get("/api/schedules").json()[0]
        assert schedule["last_status"] == "healthy"
        # Next run is booked one interval after this one.
        assert datetime.fromisoformat(schedule["next_run_at"]) > later(12)

    def test_unscheduled_sources_never_run(self, client: TestClient, source_id: str, fake_cli: dict) -> None:
        assert main.scheduler_tick(later(1000)) == []
        assert fake_cli["calls"] == 0

    def test_collector_failure_is_recorded_and_alerted_once(
        self, client: TestClient, source_id: str, fake_cli: dict, sent_alerts: list
    ) -> None:
        fake_cli["fail"] = True
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 60})

        first = main.scheduler_tick(later(2))
        main.scheduler_tick(later(4))  # still failing

        assert first[0]["status"] == "failed"
        assert "fetch failed" in first[0]["error"]
        assert client.get("/api/schedules").json()[0]["last_status"] == "failed"
        assert len(sent_alerts) == 2  # first failure only, to Slack + Discord
        assert "scheduled run failed for Test Jobs" in sent_alerts[0][1]["text"]

    def test_scheduler_recovers_after_failures(self, client: TestClient, source_id: str, fake_cli: dict) -> None:
        fake_cli["fail"] = True
        client.put(f"/api/sources/{source_id}/schedule", json={"interval_minutes": 60})
        main.scheduler_tick(later(2))
        fake_cli["fail"] = False
        assert main.scheduler_tick(later(4))[0]["status"] == "healthy"
