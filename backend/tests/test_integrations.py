"""Scraper-agnostic ingestion, API key protection, and the Apify webhook."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.app import main
from backend.tests.conftest import good_records, records_missing_company


def report(client: TestClient, **body: Any) -> Any:
    return client.post("/api/ingest", json=body)


class TestGenericIngest:
    def test_first_report_creates_the_source(self, client: TestClient) -> None:
        body = report(client, source="naukri-jobs", tool="scrapy", records=good_records(10)).json()
        assert body["source_created"] is True
        assert body["status"] == "healthy"
        assert [s["name"] for s in client.get("/api/sources").json()] == ["naukri-jobs"]

    def test_later_reports_reuse_the_source(self, client: TestClient) -> None:
        first = report(client, source="naukri-jobs", records=good_records(10)).json()
        second = report(client, source="naukri-jobs", records=good_records(10)).json()
        assert second["source_created"] is False
        assert second["source_id"] == first["source_id"]
        assert len(client.get("/api/sources").json()) == 1

    def test_custom_contract_is_used_for_new_sources(self, client: TestClient) -> None:
        records = [{"title": "Phone", "price": 9999, "source_url": f"https://shop.test/{i}"} for i in range(5)]
        body = report(client, source="prices", records=records, required_fields=["title", "price"], min_records=5).json()
        # price is not a known job field, so it normalizes to missing -> the contract catches it
        assert body["validation"]["field_quality"] == {"title": 100.0, "price": 0}

    def test_tool_is_recorded_and_shown(self, client: TestClient) -> None:
        report(client, source="naukri-jobs", tool="playwright", records=good_records(10))
        assert client.get("/api/scrapers").json()[0]["proxyNetwork"] == "Playwright"

    def test_unknown_tool_name_is_shown_as_given(self, client: TestClient) -> None:
        report(client, source="my-source", tool="my-crawler", records=good_records(10))
        assert client.get("/api/scrapers").json()[0]["proxyNetwork"] == "my-crawler"

    def test_invalid_tool_name_is_rejected(self, client: TestClient) -> None:
        assert report(client, source="my-source", tool="<script>", records=[]).status_code == 422

    def test_incidents_and_drift_work_for_any_scraper(self, client: TestClient) -> None:
        report(client, source="naukri-jobs", tool="scrapy", records=good_records(10))
        bad = report(client, source="naukri-jobs", tool="scrapy", records=records_missing_company(10, 5)).json()
        assert bad["status"] == "degraded"
        assert bad["incident"]["ongoing"] is False


class TestApiKey:
    @pytest.fixture(autouse=True)
    def key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCRAPEGUARD_API_KEY", "s3cret")

    def test_writes_without_key_are_rejected(self, client: TestClient) -> None:
        response = report(client, source="x", records=[])
        assert response.status_code == 401
        assert client.post("/api/sources", json={"name": "x", "target_url": "https://e.com"}).status_code == 401
        assert client.put("/api/sources/src_x/schedule", json={}).status_code == 401

    def test_wrong_key_is_rejected(self, client: TestClient) -> None:
        response = client.post("/api/ingest", json={"source": "xx", "records": []}, headers={"X-ScrapeGuard-Key": "nope"})
        assert response.status_code == 401

    def test_right_key_is_accepted(self, client: TestClient) -> None:
        response = client.post(
            "/api/ingest", json={"source": "xx", "records": good_records(5)}, headers={"X-ScrapeGuard-Key": "s3cret"}
        )
        assert response.status_code == 201

    def test_reads_stay_open_for_the_dashboard(self, client: TestClient) -> None:
        for path in ("/api/health", "/api/dashboard", "/api/incidents", "/api/jobs", "/api/scrapers"):
            assert client.get(path).status_code == 200, path


def apify_event(event_type: str = "ACTOR.RUN.SUCCEEDED", dataset_id: str = "aBcD3fGh1jKlMn0p") -> dict[str, Any]:
    return {
        "userId": "u1", "createdAt": "2026-12-12T10:00:00.000Z", "eventType": event_type,
        "eventData": {"actorId": "act1", "actorRunId": "run12345"},
        "resource": {"id": "run12345", "status": "SUCCEEDED", "defaultDatasetId": dataset_id},
    }


class TestApify:
    @pytest.fixture()
    def apify(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        state: dict[str, Any] = {"items": good_records(10), "calls": []}
        monkeypatch.setenv("APIFY_TOKEN", "apify_api_test")

        def fetch(dataset_id: str, token: str) -> list[dict[str, Any]]:
            state["calls"].append((dataset_id, token))
            return state["items"]

        monkeypatch.setattr(main, "fetch_apify_items", fetch)
        return state

    def post(self, client: TestClient, event: dict[str, Any]) -> Any:
        return client.post("/api/integrations/apify?source=amazon-prices", json=event)

    def test_succeeded_run_is_downloaded_and_checked(self, client: TestClient, apify: dict) -> None:
        body = self.post(client, apify_event()).json()
        assert apify["calls"] == [("aBcD3fGh1jKlMn0p", "apify_api_test")]
        assert body["status"] == "healthy"
        assert body["apify_run_id"] == "run12345"
        assert client.get("/api/scrapers").json()[0]["proxyNetwork"] == "Apify"

    def test_bad_apify_data_opens_an_incident(self, client: TestClient, apify: dict) -> None:
        apify["items"] = records_missing_company(10, missing=6)
        assert self.post(client, apify_event()).json()["status"] == "degraded"

    def test_failed_run_alerts_without_downloading(self, client: TestClient, apify: dict, sent_alerts: list) -> None:
        body = self.post(client, apify_event("ACTOR.RUN.FAILED")).json()
        assert body["status"] == "apify_run_failed"
        assert apify["calls"] == []
        assert "ended as FAILED" in sent_alerts[0][1]["text"]

    def test_test_button_is_acknowledged(self, client: TestClient, apify: dict) -> None:
        assert self.post(client, {"eventType": "TEST"}).json()["status"] == "test_received"

    def test_suspicious_dataset_id_is_rejected(self, client: TestClient, apify: dict) -> None:
        response = self.post(client, apify_event(dataset_id="../../users/me"))
        assert response.status_code == 422
        assert apify["calls"] == []

    def test_missing_token_is_explained(self, client: TestClient, apify: dict, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("APIFY_TOKEN")
        response = self.post(client, apify_event())
        assert response.status_code == 409
        assert "APIFY_TOKEN" in response.json()["detail"]
