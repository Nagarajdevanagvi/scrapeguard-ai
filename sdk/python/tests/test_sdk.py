"""SDK tests: the client is pointed at the real FastAPI app in-process."""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend.tests.conftest import good_records, records_missing_company
from scrapeguard import ScrapeGuard, ScrapeGuardError
from scrapeguard.scrapy_pipeline import ScrapeGuardPipeline


def in_process(client: TestClient, seen: list | None = None):
    """A transport that sends the SDK's requests straight to the test app."""

    def transport(url: str, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
        if seen is not None:
            seen.append((url, headers))
        response = client.post(url.replace("http://sg.test", ""), content=body, headers=headers)
        return response.status_code, response.content

    return transport


@pytest.fixture()
def sdk(client: TestClient) -> ScrapeGuard:
    return ScrapeGuard("http://sg.test/", transport=in_process(client))


class TestReport:
    def test_healthy_run(self, sdk: ScrapeGuard) -> None:
        result = sdk.report("naukri-jobs", good_records(10), tool="playwright")
        assert result is not None and result.passed
        assert result.record_count == 10
        assert result.incident_id is None

    def test_degraded_run_carries_issues_and_incident(self, sdk: ScrapeGuard) -> None:
        sdk.report("naukri-jobs", good_records(10))
        result = sdk.report("naukri-jobs", records_missing_company(10, 4))
        assert result is not None and not result.passed
        assert result.incident_id
        assert any("company" in issue for issue in result.issues)

    def test_accepts_dataclasses_and_non_json_values(self, sdk: ScrapeGuard) -> None:
        from datetime import date

        @dataclass
        class Job:
            title: str
            company: str
            location: str
            source_url: str
            posted: date

        jobs = [Job(f"t{i}", f"c{i}", "Pune", f"https://x.test/{i}", date(2026, 12, 1)) for i in range(5)]
        assert sdk.report("dc", jobs).passed

    def test_api_key_header_is_sent(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCRAPEGUARD_API_KEY", "k1")  # server requires it
        seen: list = []
        good = ScrapeGuard("http://sg.test", api_key="k1", transport=in_process(client, seen))
        assert good.report("keyed", good_records(5)).passed
        assert seen[0][0] == "http://sg.test/api/ingest"
        assert seen[0][1]["X-ScrapeGuard-Key"] == "k1"

    def test_reads_url_and_key_from_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCRAPEGUARD_URL", "https://sg.example.com/")
        monkeypatch.setenv("SCRAPEGUARD_API_KEY", "env-key")
        client = ScrapeGuard()
        assert (client.url, client.api_key) == ("https://sg.example.com", "env-key")


class TestNeverCrashesTheScraper:
    def test_server_down_returns_none(self) -> None:
        def down(*_: Any) -> tuple[int, bytes]:
            raise ConnectionRefusedError("no server")

        assert ScrapeGuard("http://sg.test", transport=down).report("x", good_records(3)) is None

    def test_rejected_key_returns_none(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCRAPEGUARD_API_KEY", "right")
        wrong = ScrapeGuard("http://sg.test", api_key="wrong", transport=in_process(client))
        assert wrong.report("x1", good_records(3)) is None

    def test_raise_on_error_raises(self) -> None:
        def down(*_: Any) -> tuple[int, bytes]:
            raise ConnectionRefusedError("no server")

        with pytest.raises(ScrapeGuardError, match="no server"):
            ScrapeGuard("http://sg.test", raise_on_error=True, transport=down).report("x", [])

    def test_real_urllib_transport_against_closed_port(self) -> None:
        assert ScrapeGuard("http://127.0.0.1:9", timeout=2).report("x", good_records(3)) is None


class FakeSettings(dict):
    def getlist(self, key: str) -> list:
        value = self.get(key)
        return list(value) if value else []

    def getint(self, key: str, default: int = 0) -> int:
        value = self.get(key, default)
        return int(value if value is not None else default)


class TestScrapyPipeline:
    def make(self, client: TestClient, **settings: Any) -> ScrapeGuardPipeline:
        pipeline = ScrapeGuardPipeline.from_crawler(SimpleNamespace(settings=FakeSettings(SCRAPEGUARD_URL="http://sg.test", **settings)))
        pipeline.client.transport = in_process(client)
        return pipeline

    def crawl(self, pipeline: ScrapeGuardPipeline, items: list[dict], name: str = "jobs_spider") -> None:
        spider = SimpleNamespace(name=name, logger=SimpleNamespace(info=lambda *a: None, warning=lambda *a: None))
        pipeline.open_spider(spider)
        for item in items:
            assert pipeline.process_item(item, spider) is item  # items pass through untouched
        pipeline.close_spider(spider)

    def test_reports_whole_crawl_under_spider_name(self, client: TestClient) -> None:
        pipeline = self.make(client)
        self.crawl(pipeline, good_records(8))
        assert pipeline.last_report.passed and pipeline.last_report.record_count == 8
        source = client.get("/api/sources").json()[0]
        assert source["name"] == "jobs_spider"
        assert client.get("/api/scrapers").json()[0]["proxyNetwork"] == "Scrapy"

    def test_newer_scrapy_without_spider_argument_uses_crawler_spider_name(self, client: TestClient) -> None:
        crawler = SimpleNamespace(settings=FakeSettings(SCRAPEGUARD_URL="http://sg.test"), spider=SimpleNamespace(name="naukri_spider"))
        pipeline = ScrapeGuardPipeline.from_crawler(crawler)
        pipeline.client.transport = in_process(client)
        pipeline.open_spider()
        for item in good_records(5):
            pipeline.process_item(item)
        pipeline.close_spider()
        assert client.get("/api/sources").json()[0]["name"] == "naukri_spider"

    def test_settings_override_source_and_contract(self, client: TestClient) -> None:
        pipeline = self.make(client, SCRAPEGUARD_SOURCE="naukri", SCRAPEGUARD_REQUIRED_FIELDS=["title"], SCRAPEGUARD_MIN_RECORDS=20)
        self.crawl(pipeline, good_records(8))
        source = client.get("/api/sources").json()[0]
        assert (source["name"], source["required_fields"], source["min_records"]) == ("naukri", ["title"], 20)
        assert not pipeline.last_report.passed  # 8 < 20

    def test_each_crawl_is_a_separate_run(self, client: TestClient) -> None:
        pipeline = self.make(client)
        self.crawl(pipeline, good_records(5))
        self.crawl(pipeline, good_records(7))
        assert pipeline.last_report.record_count == 7
        assert client.get("/api/dashboard").json()["stats"]["successfulRuns"] == 2


class FakeSignals:
    def __init__(self) -> None:
        self.handlers: list = []

    def connect(self, handler: Any, signal: Any) -> None:
        self.handlers.append(handler)


def fake_response(url: str, html: str, content_type: bytes = b"text/html; charset=utf-8") -> Any:
    return SimpleNamespace(url=url, text=html, headers={b"Content-Type": content_type})


class TestSnapshots:
    def test_report_sends_pages_in_any_shape(self, client: TestClient) -> None:
        seen: list = []

        def capture(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, bytes]:
            seen.append(json.loads(body))
            return in_process(client)(url, body, headers, timeout)

        sdk = ScrapeGuard("http://sg.test", transport=capture)
        sdk.report("pages", good_records(5), pages=["<p>a</p>", ("https://x.test/2", "<p>b</p>"), {"url": "u3", "html": "<p>c</p>"}, "<p>dropped</p>"])
        assert seen[0]["pages"] == [
            {"url": None, "html": "<p>a</p>"},
            {"url": "https://x.test/2", "html": "<p>b</p>"},
            {"url": "u3", "html": "<p>c</p>"},
        ]  # at most 3

    def test_scrapy_pipeline_keeps_first_html_pages(self, client: TestClient) -> None:
        pytest.importorskip("scrapy")
        crawler = SimpleNamespace(settings=FakeSettings(SCRAPEGUARD_URL="http://sg.test"), signals=FakeSignals(), spider=SimpleNamespace(name="s1"))
        pipeline = ScrapeGuardPipeline.from_crawler(crawler)
        pipeline.client.transport = in_process(client)
        pipeline.open_spider()
        on_response = crawler.signals.handlers[0]
        on_response(fake_response("https://x.test/feed.json", "{}", b"application/json"))  # not HTML: skipped
        for i in range(4):
            on_response(fake_response(f"https://x.test/p{i}", f"<html>{i}</html>"))
        assert [page["url"] for page in pipeline.pages] == ["https://x.test/p0", "https://x.test/p1"]

    def test_snapshots_can_be_turned_off(self) -> None:
        crawler = SimpleNamespace(settings=FakeSettings(SCRAPEGUARD_SNAPSHOT_PAGES=0), signals=FakeSignals())
        ScrapeGuardPipeline.from_crawler(crawler)
        assert crawler.signals.handlers == []
