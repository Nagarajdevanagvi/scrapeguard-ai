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

import sys

import scrapy
from scrapy.crawler import CrawlerProcess


class JobsSpider(scrapy.Spider):
    name = "demo_jobs"

    def __init__(self, url: str = "http://localhost:8081/index.html", **kwargs):
        super().__init__(**kwargs)
        self.start_urls = [url]

    def parse(self, response):
        for card in response.css("article.job"):
            yield {
                "title": card.css(".job-title a::text").get(),
                "company": card.css(".company::text").get(),      # breaks if the site renames this class
                "location": card.css(".location::text").get(),
                "salary": card.css(".salary::text").get(),
                "source_url": response.urljoin(card.css(".job-title a::attr(href)").get()),
            }


if __name__ == "__main__":
    process = CrawlerProcess(settings={
        "LOG_LEVEL": "INFO",
        "ROBOTSTXT_OBEY": True,
        # The only ScrapeGuard-specific lines:
        "ITEM_PIPELINES": {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900},
        "SCRAPEGUARD_URL": "http://localhost:8000",
        "SCRAPEGUARD_SOURCE": "demo-jobs-board",
    })
    process.crawl(JobsSpider, url=sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8081/index.html")
    process.start()
