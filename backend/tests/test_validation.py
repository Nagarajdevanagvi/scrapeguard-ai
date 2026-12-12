"""Unit tests for record normalization and the data contract."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from backend.app.main import DEFAULT_REQUIRED_FIELDS, normalize, parse_bright_data_json, validate
from backend.tests.conftest import good_records, load_example, make_job, records_missing_company


class TestNormalize:
    def test_maps_common_aliases_to_canonical_fields(self) -> None:
        row = normalize({"job_title": "Android Dev", "company_name": "Acme", "job_location": "Pune", "url": "https://x.io/1"})
        assert row["title"] == "Android Dev"
        assert row["company"] == "Acme"
        assert row["location"] == "Pune"
        assert row["source_url"] == "https://x.io/1"

    def test_skips_empty_values_and_uses_next_alias(self) -> None:
        row = normalize({"title": "", "job_title": "Backend Dev"})
        assert row["title"] == "Backend Dev"

    def test_missing_fields_become_none(self) -> None:
        row = normalize({"title": "Only a title"})
        assert row["company"] is None
        assert row["salary"] is None

    def test_comma_separated_skills_become_a_clean_list(self) -> None:
        assert normalize({"skills": "Python, FastAPI , ,SQL"})["skills"] == ["Python", "FastAPI", "SQL"]


class TestValidate:
    def test_clean_records_pass_with_full_health(self) -> None:
        result = validate(good_records(10), DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["passed"] is True
        assert result["issues"] == []
        assert result["health_score"] == 100.0
        assert all(value == 100.0 for value in result["field_quality"].values())

    def test_missing_company_fails_below_90_percent(self) -> None:
        result = validate(records_missing_company(10, missing=3), DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["passed"] is False
        assert result["field_quality"]["company"] == 70.0
        assert any("company completeness is 70.0%" in issue for issue in result["issues"])

    def test_exactly_90_percent_still_passes(self) -> None:
        result = validate(records_missing_company(10, missing=1), DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["field_quality"]["company"] == 90.0
        assert result["passed"] is True

    def test_too_few_records_fails(self) -> None:
        result = validate(good_records(2), DEFAULT_REQUIRED_FIELDS, min_records=5)
        assert result["passed"] is False
        assert any("Only 2 records" in issue for issue in result["issues"])

    def test_high_duplicate_rate_fails(self) -> None:
        records = good_records(5) + [make_job(0)] * 5
        result = validate(records, DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["duplicate_rate"] == 50.0
        assert any("Duplicate rate" in issue for issue in result["issues"])

    def test_empty_run_fails_without_crashing(self) -> None:
        result = validate([], DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["passed"] is False
        assert result["record_count"] == 0

    def test_real_cutshort_run_fails_on_company_field(self) -> None:
        """The captured Bright Data run that motivated the project must keep failing."""
        result = validate(load_example("cutshort-live-run.json"), DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["record_count"] == 271
        assert result["passed"] is False
        assert result["field_quality"]["company"] < 90

    def test_clean_cutshort_subset_passes(self) -> None:
        result = validate(load_example("cutshort-healed-run.json"), DEFAULT_REQUIRED_FIELDS, min_records=3)
        assert result["record_count"] == 196
        assert result["passed"] is True


class TestParseBrightDataJson:
    def test_accepts_a_plain_list(self) -> None:
        assert parse_bright_data_json('[{"title": "a"}]') == [{"title": "a"}]

    @pytest.mark.parametrize("key", ["records", "data", "results"])
    def test_accepts_wrapped_lists(self, key: str) -> None:
        assert parse_bright_data_json(f'{{"{key}": [{{"title": "a"}}]}}') == [{"title": "a"}]

    @pytest.mark.parametrize("payload", ["not json", '{"other": 1}', '["string"]'])
    def test_rejects_unusable_output(self, payload: str) -> None:
        with pytest.raises(HTTPException) as error:
            parse_bright_data_json(payload)
        assert error.value.status_code == 502
