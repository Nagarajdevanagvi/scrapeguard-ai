"""Scrapy item pipeline: report every crawl to ScrapeGuard, no spider changes needed.

settings.py:

    ITEM_PIPELINES = {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900}
    SCRAPEGUARD_URL = "http://localhost:8000"
    SCRAPEGUARD_API_KEY = "..."            # if the server requires one
    SCRAPEGUARD_SOURCE = "naukri-jobs"     # optional, defaults to the spider name
    SCRAPEGUARD_REQUIRED_FIELDS = ["title", "company", "location", "source_url"]  # optional
    SCRAPEGUARD_MIN_RECORDS = 10           # optional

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
    ) -> None:
        self.client = client
        self.source = source
        self.required_fields = required_fields
        self.min_records = min_records
        self.items: list[dict[str, Any]] = []
        self.last_report: Optional[Report] = None
        self.crawler: Any = None

    @classmethod
    def from_crawler(cls, crawler: Any) -> "ScrapeGuardPipeline":
        settings = crawler.settings
        pipeline = cls(
            client=ScrapeGuard(url=settings.get("SCRAPEGUARD_URL"), api_key=settings.get("SCRAPEGUARD_API_KEY")),
            source=settings.get("SCRAPEGUARD_SOURCE"),
            required_fields=settings.getlist("SCRAPEGUARD_REQUIRED_FIELDS") or None,
            min_records=settings.getint("SCRAPEGUARD_MIN_RECORDS") or None,
        )
        pipeline.crawler = crawler
        return pipeline

    def _spider(self, spider: Any) -> Any:
        # Newer Scrapy versions call pipeline methods without the spider argument.
        return spider if spider is not None else getattr(self.crawler, "spider", None)

    def open_spider(self, spider: Any = None) -> None:
        self.items = []

    def process_item(self, item: Any, spider: Any = None) -> Any:
        self.items.append(to_plain(item))
        return item

    def close_spider(self, spider: Any = None) -> None:
        # The client logs the outcome ("healthy" / "degraded: <issues>") itself.
        source = self.source or getattr(self._spider(spider), "name", None) or "scrapy"
        self.last_report = self.client.report(
            source, self.items, tool="scrapy", required_fields=self.required_fields, min_records=self.min_records
        )
