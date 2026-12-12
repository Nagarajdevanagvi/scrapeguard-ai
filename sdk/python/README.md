# scrapeguard (Python SDK)

Send your scraper's results to a [ScrapeGuard AI](https://github.com/Nagarajdevanagvi/scrapeguard-ai)
server. ScrapeGuard checks each batch against a data contract and against the
source's recent healthy runs, opens an incident and alerts you (Slack/Discord)
when data looks wrong, and resolves it when a later run is healthy.

Works with any Python scraper. Standard library only.

```bash
pip install scrapeguard
export SCRAPEGUARD_URL=http://localhost:8000
export SCRAPEGUARD_API_KEY=...   # only if your server sets one
```

## Any Python scraper (Requests, BeautifulSoup, Playwright, ...)

```python
from scrapeguard import report

jobs = scrape_jobs()                      # your code: a list of dicts
result = report("naukri-jobs", jobs, tool="playwright")

if result and not result.passed:
    print("ScrapeGuard flagged this run:", result.issues)
```

The source is created the first time you report it. Optional arguments:
`target_url`, `required_fields` (default `title, company, location, source_url`)
and `min_records` (default 3); they apply when the source is created.

If ScrapeGuard can't be reached, `report()` logs a warning and returns `None`:
monitoring never crashes your scraper. Use `ScrapeGuard(raise_on_error=True)`
to fail loudly instead.

## Scrapy (no spider changes)

```python
# settings.py
ITEM_PIPELINES = {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900}
SCRAPEGUARD_URL = "http://localhost:8000"
SCRAPEGUARD_SOURCE = "naukri-jobs"   # optional, defaults to the spider name
```

Every crawl is reported as one run when the spider closes.
