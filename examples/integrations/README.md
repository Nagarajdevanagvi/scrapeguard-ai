# Demo: a real Scrapy spider with ScrapeGuard

`demo_site/` is a small job board with a normal page (`index.html`) and a
"redesigned" one (`redesigned.html`) where the company class was renamed and
the salary moved into an attribute. `scrapy_jobs_spider.py` is a normal Scrapy
spider with ScrapeGuard switched on through two settings. `demo_video.py`
plays the whole story step by step, which is handy for a recorded demo.

## 1. Start ScrapeGuard

**With Docker** (Docker Desktop installed), from the repo root:

```bash
docker compose up --build
```

**Without Docker** (Python 3.11+, Node 18+), two terminals from the repo root:

```bash
# terminal 1: backend
python -m venv .venv
.venv/bin/pip install -r backend/requirements.txt          # Windows: .venv\Scripts\pip
.venv/bin/uvicorn backend.app.main:app --port 8000          # Windows: .venv\Scripts\uvicorn

# terminal 2: dashboard
cd frontend
npm ci
npm run dev
```

Dashboard: http://localhost:3000 · API: http://localhost:8000/docs

## 2. Install the scraper side

In a third terminal (any Python environment):

```bash
pip install scrapy scrapeguard
```

## 3. Run the demo

From the repo root:

```bash
python examples/integrations/demo_video.py
```

It serves the demo site on port 8081 itself, waits for Enter before each scene
and shows what to say. Rehearse with `--no-pause`.

| Scene | What runs | What you see |
|---|---|---|
| 1 | Crawl `index.html` twice | Scrapy: finished, 24 items · ScrapeGuard: healthy |
| 2 | Crawl `redesigned.html` | Scrapy: **finished, 24 items** · ScrapeGuard: **degraded** (company 0%, salary dropped from 100% to 0%) |
| 3 | Ask for the fix | `company -> span.employer-name::text`, 24/24 matched |
| 4 | Crawl again with the suggested selectors | healthy, incident **resolved** |

To see a Slack or Discord alert during the demo, set
`SCRAPEGUARD_SLACK_WEBHOOK_URL` or `SCRAPEGUARD_DISCORD_WEBHOOK_URL` before
starting the backend (in `.env` for Docker).

## Start again from a clean slate

The demo learns from earlier runs, so reset before each recording:

- **Docker:** `docker compose down -v` then `docker compose up`
- **Without Docker:** stop the backend, delete the `backend/data` folder, start it again
- **Or** keep the data and use a new source name: `SCRAPEGUARD_SOURCE=demo-jobs-2 python examples/integrations/demo_video.py`

## Run the spider by hand

```bash
python -m http.server 8081 --directory examples/integrations/demo_site
python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/index.html
python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/redesigned.html
python examples/integrations/scrapy_jobs_spider.py http://localhost:8081/redesigned.html \
  --selectors '{"company": "span.employer-name::text", "salary": "article[data-pay]::attr(data-pay)"}'
```

If your server sets `SCRAPEGUARD_API_KEY`, export the same variable before running
the spider or the demo.
