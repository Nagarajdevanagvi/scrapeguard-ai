"""Scrapy item pipeline: report every crawl to ScrapeGuard, no spider changes needed.

settings.py:

    ITEM_PIPELINES = {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900}
    SCRAPEGUARD_URL = "http://localhost:8000"
    SCRAPEGUARD_API_KEY = "..."            # if the server requires one
    SCRAPEGUARD_SOURCE = "naukri-jobs"     # optional, defaults to the spider name
    SCRAPEGUARD_REQUIRED_FIELDS = ["title", "company", "location", "source_url"]  # optional
    SCRAPEGUARD_MIN_RECORDS = 10           # optional
    SCRAPEGUARD_SNAPSHOT_PAGES = 2         # HTML pages kept for fix suggestions (0 = off)

Items pass through untouched. When the spider closes, all collected items are
sent as one run. This module does not import Scrapy, so it is safe to import
anywhere.
"""

from __future__ import annotations

from typing import Any, Optional

from scrapeguard.client import Report, ScrapeGuard, to_plain


class ScrapeGuardPipeline:
    def __init__(
        self,
        client: ScrapeGuard,
        source: Optional[str] = None,
        required_fields: Optional[list[str]] = None,
        min_records: Optional[int] = None,
        snapshot_pages: int = 2,
    ) -> None:
        self.client = client
        self.source = source
        self.required_fields = required_fields
        self.min_records = min_records
        self.items: list[dict[str, Any]] = []
        self.last_report: Optional[Report] = None
        self.crawler: Any = None
        self.snapshot_pages = snapshot_pages
        self.pages: list[dict[str, Any]] = []

    @classmethod
    def from_crawler(cls, crawler: Any) -> "ScrapeGuardPipeline":
        settings = crawler.settings
        pipeline = cls(
            client=ScrapeGuard(url=settings.get("SCRAPEGUARD_URL"), api_key=settings.get("SCRAPEGUARD_API_KEY")),
            source=settings.get("SCRAPEGUARD_SOURCE"),
            required_fields=settings.getlist("SCRAPEGUARD_REQUIRED_FIELDS") or None,
            min_records=settings.getint("SCRAPEGUARD_MIN_RECORDS") or None,
            snapshot_pages=settings.getint("SCRAPEGUARD_SNAPSHOT_PAGES", 2),
        )
        pipeline.crawler = crawler
        if pipeline.snapshot_pages and getattr(crawler, "signals", None) is not None:
            from scrapy import signals  # only imported when running inside Scrapy

            crawler.signals.connect(pipeline.response_received, signal=signals.response_received)
        return pipeline

    def response_received(self, response: Any, **_: Any) -> None:
        """Keep the first few HTML pages of the crawl for selector suggestions."""
        if len(self.pages) >= self.snapshot_pages:
            return
        content_type = response.headers.get(b"Content-Type", b"").decode("latin-1").lower()
        if "html" in content_type and hasattr(response, "text"):
            self.pages.append({"url": response.url, "html": response.text})

    def _spider(self, spider: Any) -> Any:
        # Newer Scrapy versions call pipeline methods without the spider argument.
        return spider if spider is not None else getattr(self.crawler, "spider", None)

    def open_spider(self, spider: Any = None) -> None:
        self.items = []
        self.pages = []

    def process_item(self, item: Any, spider: Any = None) -> Any:
        self.items.append(to_plain(item))
        return item

    def close_spider(self, spider: Any = None) -> None:
        # The client logs the outcome ("healthy" / "degraded: <issues>") itself.
        source = self.source or getattr(self._spider(spider), "name", None) or "scrapy"
        self.last_report = self.client.report(
            source, self.items, tool="scrapy", required_fields=self.required_fields,
            min_records=self.min_records, pages=self.pages,
        )
