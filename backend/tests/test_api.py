"""End-to-end tests for the detect -> heal -> recover loop through the HTTP API."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.tests.conftest import good_records, records_missing_company


def ingest(client: TestClient, source_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    response = client.post(f"/api/sources/{source_id}/ingest", json={"records": records})
    assert response.status_code == 201, response.text
    return response.json()


def test_health_endpoint(client: TestClient) -> None:
    assert client.get("/api/health").json()["status"] == "ok"


class TestSources:
    def test_rejects_invalid_collector_id(self, client: TestClient) -> None:
        response = client.post("/api/sources", json={"name": "Bad", "target_url": "https://example.com", "collector_id": "rm -rf /"})
        assert response.status_code == 422

    def test_ingest_into_unknown_source_is_404(self, client: TestClient) -> None:
        response = client.post("/api/sources/src_missing/ingest", json={"records": []})
        assert response.status_code == 404

    def test_created_source_is_listed(self, client: TestClient, source_id: str) -> None:
        sources = client.get("/api/sources").json()
        assert [source["id"] for source in sources] == [source_id]
        assert sources[0]["required_fields"] == main.DEFAULT_REQUIRED_FIELDS


class TestIncidentLifecycle:
    def test_bad_run_opens_an_incident(self, client: TestClient, source_id: str) -> None:
        result = ingest(client, source_id, records_missing_company(10, missing=3))
        assert result["status"] == "degraded"
        assert result["incident"] is not None
        assert "company completeness" in result["incident"]["diagnosis"]

        incidents = client.get("/api/incidents").json()
        assert len(incidents) == 1
        assert incidents[0]["status"] != "resolved"

    def test_good_run_after_bad_run_resolves_the_incident(self, client: TestClient, source_id: str) -> None:
        bad = ingest(client, source_id, records_missing_company(10, missing=3))
        good = ingest(client, source_id, good_records(10))

        assert good["status"] == "healthy"
        assert good["resolved_incidents"] == [bad["incident"]["id"]]

        incident = client.get("/api/incidents").json()[0]
        assert incident["status"] == "resolved"
        stages = [event["stage"] for event in incident["timeline"]]
        assert stages == ["detect", "recover"]

    def test_good_run_without_open_incident_resolves_nothing(self, client: TestClient, source_id: str) -> None:
        assert ingest(client, source_id, good_records(10))["resolved_incidents"] == []

    def test_severity_is_critical_below_alert_threshold(self, client: TestClient, source_id: str) -> None:
        result = ingest(client, source_id, [{"title": "only titles"}] * 3)
        assert result["incident"]["severity"] == "critical"


class TestDashboard:
    def test_empty_dashboard(self, client: TestClient) -> None:
        stats = client.get("/api/dashboard").json()["stats"]
        assert stats["jobsTracked"] == 0
        assert stats["successfulRuns"] == 0
        assert stats["systemStatus"] == "healthy"

    def test_stats_are_computed_not_hardcoded(self, client: TestClient, source_id: str) -> None:
        ingest(client, source_id, records_missing_company(10, missing=3))
        ingest(client, source_id, good_records(10))
        ingest(client, source_id, good_records(10))

        body = client.get("/api/dashboard").json()
        stats = body["stats"]
        assert stats["jobsTracked"] == 10  # same 10 listings seen in 3 runs
        assert stats["companiesCount"] == 10
        assert stats["successfulRuns"] == 2
        assert stats["successfulRunsToday"] == 2
        assert stats["openIncidentsCount"] == 0
        assert stats["resolvedIncidentsToday"] == 1
        assert stats["avgRecoveryTimeMinutes"] >= 0
        assert stats["systemStatus"] == "healthy"

        history = body["primaryScraper"]["metricsHistory"]
        assert len(history) == 3
        assert [point["successRate"] for point in history] == [0, 100, 100]  # oldest first

    def test_health_trend_compares_last_two_runs(self, client: TestClient, source_id: str) -> None:
        bad = ingest(client, source_id, records_missing_company(10, missing=5))
        good = ingest(client, source_id, good_records(10))
        trend = client.get("/api/dashboard").json()["stats"]["pipelineHealthTrend"]
        expected = round(good["validation"]["health_score"] - bad["validation"]["health_score"], 1)
        assert trend == expected > 0


class TestScrapers:
    def test_latest_run_is_the_newest_not_max_id(self, client: TestClient, source_id: str) -> None:
        """Regression: run IDs are random, so MAX(id) used to pick an arbitrary run."""
        for count in (4, 5, 6, 7, 8):
            ingest(client, source_id, good_records(count))
        scraper = client.get("/api/scrapers").json()[0]
        assert scraper["lastRunRecords"] == 8
        assert scraper["totalJobsExtracted"] == 4 + 5 + 6 + 7 + 8
        assert scraper["successRate"] == 100.0


class TestHeal:
    def _open_incident(self, client: TestClient, source_id: str) -> str:
        return ingest(client, source_id, records_missing_company(10, missing=3))["incident"]["id"]

    def test_successful_heal_marks_incident_healing(self, client: TestClient, source_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[list[str]] = []

        def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="heal queued", stderr="")

        monkeypatch.setattr(main.subprocess, "run", fake_run)
        incident_id = self._open_incident(client, source_id)
        response = client.post(f"/api/incidents/{incident_id}/heal", json={})

        assert response.status_code == 200
        assert response.json()["status"] == "healing"
        # Arguments are passed as a list (no shell), with the collector ID from the source.
        assert calls[0][:6] == ["npx", "-p", "@brightdata/cli", "bdata", "scraper", "heal"]
        assert calls[0][6] == "c_test123"

    def test_failed_heal_keeps_incident_open(self, client: TestClient, source_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            main.subprocess, "run",
            lambda command, **_: subprocess.CompletedProcess(command, 1, stdout="", stderr="fetch failed"),
        )
        incident_id = self._open_incident(client, source_id)
        response = client.post(f"/api/incidents/{incident_id}/heal", json={})

        assert response.status_code == 502
        assert "fetch failed" in response.json()["detail"]
        assert client.get("/api/incidents").json()[0]["status"] != "resolved"

    def test_unknown_incident_is_404(self, client: TestClient) -> None:
        assert client.post("/api/incidents/inc_missing/heal", json={}).status_code == 404
