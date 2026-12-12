"""Drift detection: catching sudden changes that fixed contract rules miss."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from backend.app.main import DEFAULT_REQUIRED_FIELDS, detect_drift, median, validate
from backend.tests.conftest import good_records, make_job


def with_salary(count: int, filled: int) -> list[dict[str, Any]]:
    """`count` good jobs where only the first `filled` have a salary."""
    return [make_job(i, salary="10-15 LPA") if i < filled else make_job(i) for i in range(count)]


def ingest(client: TestClient, source_id: str, records: list[dict[str, Any]]) -> dict[str, Any]:
    response = client.post(f"/api/sources/{source_id}/ingest", json={"records": records})
    assert response.status_code == 201, response.text
    return response.json()


def check(records: list[dict[str, Any]]) -> dict[str, Any]:
    return validate(records, DEFAULT_REQUIRED_FIELDS, min_records=3)


class TestDetectDrift:
    def test_no_history_means_no_drift(self) -> None:
        assert detect_drift(check(good_records(10)), []) == []

    def test_volume_drop_is_flagged(self) -> None:
        baselines = [check(good_records(100))] * 3
        issues = detect_drift(check(good_records(30)), baselines)
        assert issues == ["Record count dropped to 30 from a usual 100 (70% fewer)."]

    def test_small_volume_change_is_ignored(self) -> None:
        baselines = [check(good_records(100))] * 3
        assert detect_drift(check(good_records(80)), baselines) == []

    def test_optional_field_collapse_is_flagged(self) -> None:
        """salary isn't a required field, so only drift detection can catch this."""
        baselines = [check(with_salary(10, filled=8))] * 3
        current = check(with_salary(10, filled=0))
        assert current["passed"] is True  # the fixed rules see nothing wrong
        assert detect_drift(current, baselines) == ["salary coverage dropped from a usual 80% to 0.0%."]

    def test_rarely_filled_field_is_not_flagged(self) -> None:
        """A field that was usually mostly empty going to 0% isn't a meaningful signal."""
        baselines = [check(with_salary(10, filled=3))] * 3
        assert detect_drift(check(with_salary(10, filled=0)), baselines) == []

    def test_field_already_failing_the_contract_is_not_reported_twice(self) -> None:
        baselines = [check(good_records(10))] * 3
        current = check([make_job(i, company=None) for i in range(10)])
        assert any(issue.startswith("company completeness") for issue in current["issues"])
        assert not any(issue.startswith("company coverage") for issue in detect_drift(current, baselines))

    def test_median_ignores_one_odd_run(self) -> None:
        assert median([100, 100, 5]) == 100
        assert median([10, 20]) == 15


class TestDriftThroughTheApi:
    def test_salary_collapse_opens_a_drift_incident(self, client: TestClient, source_id: str) -> None:
        for _ in range(3):
            assert ingest(client, source_id, with_salary(10, filled=8))["status"] == "healthy"

        result = ingest(client, source_id, with_salary(10, filled=0))

        assert result["status"] == "degraded"
        assert result["validation"]["drift"] == ["salary coverage dropped from a usual 80% to 0.0%."]
        assert result["validation"]["baseline_runs"] == 3
        incident = client.get("/api/incidents").json()[0]
        assert incident["status"] != "resolved"

    def test_drift_incident_resolves_when_data_returns_to_normal(self, client: TestClient, source_id: str) -> None:
        for _ in range(2):
            ingest(client, source_id, with_salary(10, filled=8))
        broken = ingest(client, source_id, with_salary(10, filled=0))
        fixed = ingest(client, source_id, with_salary(10, filled=8))

        assert fixed["status"] == "healthy"
        assert fixed["resolved_incidents"] == [broken["incident"]["id"]]

    def test_broken_runs_do_not_become_the_new_normal(self, client: TestClient, source_id: str) -> None:
        """Only healthy runs form the baseline, so a lasting break keeps being flagged."""
        ingest(client, source_id, good_records(100))
        for _ in range(5):
            assert ingest(client, source_id, good_records(20))["status"] == "degraded"

    def test_first_run_of_a_source_has_no_drift(self, client: TestClient, source_id: str) -> None:
        result = ingest(client, source_id, good_records(10))
        assert result["validation"]["drift"] == []
        assert result["validation"]["baseline_runs"] == 0
