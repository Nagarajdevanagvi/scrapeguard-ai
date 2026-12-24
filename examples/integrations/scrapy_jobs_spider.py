"""A normal Scrapy spider with ScrapeGuard switched on through settings only.

Try it against the bundled demo site:

    # terminal 1: ScrapeGuard backend (repo root)
    uvicorn backend.app.main:app --port 8000
    # terminal 2: the demo job board
    python -m http.server 8081 --directory examples/integrations/demo_site
    # terminal 3: crawl it (pip install scrapy scrapeguard)
    python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/index.html
    python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/index.html
    # now crawl the "redesigned" page: same spider, but the site renamed a CSS class
    python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/redesigned.html

The spider still "succeeds" on the redesigned page, but ScrapeGuard opens an
incident because company and salary are suddenly empty.

Then ask for the fix (the pipeline sent page snapshots automatically):

    curl http://localhost:8000/api/incidents              # copy the incident id
    curl http://localhost:8000/api/incidents/<id>/suggestions

or open the Self-Healing page in the dashboard.
"""

from __future__ import annotations

import argparse
import json
import os

import scrapy
from scrapy.crawler import CrawlerProcess

# The selectors this spider was written with. --selectors overrides any of them,
# e.g. with the fix ScrapeGuard suggests after a redesign.
DEFAULT_SELECTORS = {
    "title": ".job-title a::text",
    "company": ".company::text",      # breaks if the site renames this class
    "location": ".location::text",
    "salary": ".salary::text",
}


class JobsSpider(scrapy.Spider):
    name = "demo_jobs"

    def __init__(self, url: str = "http://localhost:8081/index.html", selectors: dict | None = None, **kwargs):
        super().__init__(**kwargs)
        self.start_urls = [url]
        self.selectors = {**DEFAULT_SELECTORS, **(selectors or {})}

    def parse(self, response):
        for card in response.css("article.job"):
            item = {field: card.css(selector).get() for field, selector in self.selectors.items()}
            item["source_url"] = response.urljoin(card.css(".job-title a::attr(href)").get())
            yield item


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Crawl the demo job board with ScrapeGuard switched on.")
    parser.add_argument("url", nargs="?", default="http://localhost:8081/index.html")
    parser.add_argument("--selectors", help='JSON object of field -> CSS selector, e.g. \'{"company": "span.employer-name::text"}\'')
    args = parser.parse_args()

    process = CrawlerProcess(settings={
        "LOG_LEVEL": os.getenv("SCRAPY_LOG_LEVEL", "INFO"),
        "ROBOTSTXT_OBEY": True,
        # The only ScrapeGuard-specific lines:
        "ITEM_PIPELINES": {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900},
        "SCRAPEGUARD_URL": os.getenv("SCRAPEGUARD_URL", "http://localhost:8000"),
        "SCRAPEGUARD_API_KEY": os.getenv("SCRAPEGUARD_API_KEY"),
        "SCRAPEGUARD_SOURCE": os.getenv("SCRAPEGUARD_SOURCE", "demo-jobs-board"),
    })
    process.crawl(JobsSpider, url=args.url, selectors=json.loads(args.selectors) if args.selectors else None)
    process.start()
