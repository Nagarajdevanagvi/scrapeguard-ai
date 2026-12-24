"""Selector suggestions learned from the last healthy run."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.app.suggest import parse, suggest_selectors
from backend.tests.conftest import REPO_ROOT

DEMO = REPO_ROOT / "examples" / "integrations" / "demo_site"
V1 = (DEMO / "index.html").read_text()
V2 = (DEMO / "redesigned.html").read_text()


def v1_jobs() -> list[dict[str, Any]]:
    cards = re.findall(
        r'href="(/jobs/\d+)">([^<]+)</a></h2>\s*<span class="company">([^<]+)</span> · <span class="location">([^<]+)</span> · <span class="salary">([^<]+)',
        V1,
    )
    return [{"title": t, "company": c, "location": l, "salary": s, "source_url": f"https://demo.test{u}"} for u, t, c, l, s in cards]


class TestSuggestSelectors:
    def test_finds_where_fields_moved_after_redesign(self) -> None:
        jobs = v1_jobs()
        result = suggest_selectors([V2], {"company": [j["company"] for j in jobs], "salary": [j["salary"] for j in jobs]})
        assert result["company"]["selector"] == "span.employer-name::text"
        assert result["salary"]["selector"] == "article[data-pay]::attr(data-pay)"
        assert result["company"]["confidence"] == "high"
        assert result["company"]["elements_matching_known_values"] == 24
        assert result["company"]["examples"][0] == "Acme Labs"  # original casing kept

    def test_bare_link_is_anchored_on_its_parent(self) -> None:
        result = suggest_selectors([V2], {"title": [j["title"] for j in v1_jobs()]})
        assert result["title"]["selector"] == "h2.job-title a::text"

    def test_no_overlap_means_no_suggestion(self) -> None:
        assert suggest_selectors([V2], {"company": ["Nobody Inc", "Ghost Corp"]}) == {"company": None}

    def test_one_coincidental_match_is_not_enough(self) -> None:
        assert suggest_selectors(["<p class='x'>Acme Labs</p>"], {"company": ["Acme Labs"]}) == {"company": None}

    def test_ignores_scripts_and_survives_broken_html(self) -> None:
        html = "<div><script>var c='Acme Labs';</script><span class=co>Acme Labs</span><p><span class=co>Bluefin Tech</span>"  # unclosed div/p
        assert suggest_selectors([html], {"company": ["Acme Labs", "Bluefin Tech"]})["company"]["selector"] == "span.co::text"
        assert parse("<p>unclosed <b>tags") is not None


def ingest(client: TestClient, records: list[dict[str, Any]], pages: list[str] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"source": "demo-jobs", "tool": "scrapy", "records": records}
    if pages:
        body["pages"] = [{"url": "https://demo.test/", "html": html} for html in pages]
    response = client.post("/api/ingest", json=body)
    assert response.status_code == 201, response.text
    return response.json()


class TestSuggestionsEndpoint:
    def test_suggests_fixes_for_the_broken_fields(self, client: TestClient) -> None:
        good = v1_jobs()
        ingest(client, good, [V1])
        broken = [{**job, "company": None, "salary": None} for job in good]  # what the old selectors return on V2
        incident = ingest(client, broken, [V2])["incident"]

        body = client.get(f"/api/incidents/{incident['id']}/suggestions").json()
        by_field = {s["field"]: s["selector"] for s in body["suggestions"]}
        assert by_field == {"company": "span.employer-name::text", "salary": "article[data-pay]::attr(data-pay)"}
        assert body["unresolved"] == []

    def test_explains_when_no_snapshot_was_sent(self, client: TestClient) -> None:
        good = v1_jobs()
        ingest(client, good)
        incident = ingest(client, [{**job, "company": None} for job in good])["incident"]
        body = client.get(f"/api/incidents/{incident['id']}/suggestions").json()
        assert body["suggestions"] == []
        assert "snapshot" in body["note"]

    def test_explains_when_there_is_no_healthy_run(self, client: TestClient) -> None:
        incident = ingest(client, [{**job, "company": None} for job in v1_jobs()], [V2])["incident"]
        assert "healthy run" in client.get(f"/api/incidents/{incident['id']}/suggestions").json()["note"]

    def test_unknown_incident_is_404(self, client: TestClient) -> None:
        assert client.get("/api/incidents/inc_nope/suggestions").status_code == 404

    def test_too_many_pages_rejected(self, client: TestClient) -> None:
        body = {"source": "demo-jobs", "records": [], "pages": [{"html": "<p></p>"}] * 4}
        assert client.post("/api/ingest", json=body).status_code == 422

    def test_old_snapshots_are_pruned(self, client: TestClient) -> None:
        from backend.app import main

        for _ in range(main.SNAPSHOT_RUNS_KEPT + 3):
            ingest(client, v1_jobs(), [V1])
        with main.db() as connection:
            assert connection.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"] == main.SNAPSHOT_RUNS_KEPT
