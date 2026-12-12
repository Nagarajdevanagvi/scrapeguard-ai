# ScrapeGuard AI

[![CI](https://github.com/Nagarajdevanagvi/scrapeguard-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/Nagarajdevanagvi/scrapeguard-ai/actions/workflows/ci.yml)

**One data-quality checkpoint for all your scrapers**, whichever tool or
provider they use: Bright Data, Apify, Scrapy, Playwright or plain Python. It
catches wrong data, not just failed runs, and keeps a record of every fix.

Built for the [WeMakeDevs × Bright Data "Into the Scrape-Verse" Hackathon](https://www.wemakedevs.org/hackathons/scrape-verse).

## The problem

Scrapers don't usually crash when a target site changes its layout — they
keep running and quietly start returning empty or malformed fields. Nobody
notices until a human eyeballs the data days later.

## What this does

ScrapeGuard AI sits between "the scraper ran" and "someone uses that data":

1. **Watches** every run from any scraper against a data contract (required fields,
   minimum record count, duplicate rate).
2. **Detects** violations and opens an incident with a transparent, rule-based
   diagnosis (not an LLM guess) as soon as a run fails the contract.
   It also compares each run with the source's recent healthy runs, so it
   catches sudden changes that fixed rules miss, such as an optional field
   like `salary` dropping from 80% filled to 0%, or 270 records becoming 40.
3. **Heals** by asking Bright Data's AI to fix the same collector in place —
   never rebuilding it from scratch.
4. **Verifies** the fix by re-running the same collector and re-checking the
   contract.
5. **Resolves** the incident automatically the moment a run passes again, and
   keeps a full detect → heal → recover timeline.

Cutshort job listings are the demo use case, but the source contract and
backend aren't Cutshort-specific — any source that can be normalized into a
JSON records array can be monitored the same way.

## Proof this actually works

- **Collector ID:** `c_mt5vcktj27revhtp8n` ([view in Bright Data](https://brightdata.com/cp/scrapers/c_mt5vcktj27revhtp8n))
- **Real run:** [`examples/cutshort-live-run.json`](examples/cutshort-live-run.json) — 271 real job records scraped from `cutshort.io/jobs`. The `company` field was only ~72% complete, which correctly fails our data contract (90% minimum) and opens an incident.
- **Real heal, applied and approved:** we asked Bright Data's AI to fix the `company` extraction on this same collector, and approved the resulting fix through the CLI (`bdata scraper heal` / `approve` — see `docs/BRIGHT_DATA_SETUP.md`). The full live batch re-run to verify it end-to-end kept hitting an intermittent `fetch failed` error in Bright Data's batch-polling endpoint (confirmed as a CLI/network flakiness issue, not a collector problem). [`examples/cutshort-healed-run.json`](examples/cutshort-healed-run.json) is a real, passing 196-record subset of the same live run (every required field present) used to demonstrate the resolution flow without blocking on that flaky poll.
- Full writeup of what broke on the original collector and how it was diagnosed: [`docs/BRIGHT_DATA_SETUP.md`](docs/BRIGHT_DATA_SETUP.md).

## Architecture

```
Customer adds a source
        |
Bright Data Collector (Scraper Studio)
        |
FastAPI  ->  normalize  ->  validate against data contract  ->  SQLite
        |
   contract passes?  -- yes -->  dashboard shows healthy
        |
        no
        |
Incident opened (severity, diagnosis, health score)
        |
Bright Data heal (same collector, AI-assisted) + human approval
        |
Re-run same collector  ->  re-validate
        |
   passes now?  -- yes -->  incident auto-resolved, recovery timeline recorded
```

Frontend (React + TypeScript) reads live from the FastAPI backend for the
Dashboard, Scraper Health, Job Intelligence, and Incidents pages, with mock
data as an offline fallback only. The Self-Healing Center page is currently a
scripted interactive simulator, not wired to live incidents.

## Quickstart (fresh clone)

You need Python 3.11+ and Node 18+.

```bash
# 1. Backend
python3 -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
.venv/bin/uvicorn backend.app.main:app --reload --port 8000
```

```bash
# 2. Frontend (new terminal)
cd frontend
npm ci
npm run dev
```

Open `http://localhost:3000`. It talks to the backend at
`http://localhost:8000` by default (see `.env.example`).

```bash
# 3. Seed it with real Bright Data evidence (new terminal, from repo root)
./scripts/seed_demo.sh
```

This registers the Cutshort source and replays the two real Bright Data runs
above: the first opens an incident (company field gap), the second resolves
it. It pauses between steps so you can narrate over the UI — see
[`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) for exactly what to say.

You do **not** need a Bright Data account or CLI login to run the demo — the
seed script replays already-captured real output. The CLI is only needed if
you want to trigger a fresh live run or heal yourself (see
[`docs/BRIGHT_DATA_SETUP.md`](docs/BRIGHT_DATA_SETUP.md)).

## Connect any scraper

**Python scrapers (Requests, BeautifulSoup, Playwright, ...)** with the SDK in
[`sdk/python`](sdk/python):

```python
from scrapeguard import report            # pip install ./sdk/python  (PyPI release coming)

report("naukri-jobs", jobs, tool="playwright")   # jobs = your list of dicts
```

**Scrapy**, with no spider changes, in `settings.py`:

```python
ITEM_PIPELINES = {"scrapeguard.scrapy_pipeline.ScrapeGuardPipeline": 900}
SCRAPEGUARD_URL = "http://localhost:8000"
```

**Apify:** in Apify Console, open your Actor or task > Integrations > add a
webhook:
- URL: `https://<your-scrapeguard>/api/integrations/apify?source=<source name>`
- Events: `ACTOR.RUN.SUCCEEDED` (add `FAILED`, `TIMED_OUT`, `ABORTED` for failure alerts)
- Headers template: `{"X-ScrapeGuard-Key": "<your SCRAPEGUARD_API_KEY>"}`

Set `APIFY_TOKEN` on the ScrapeGuard server so it can download the run's dataset.

**Anything else** (Node, Go, n8n, ...): `POST /api/ingest` with
`{"source": "<name>", "tool": "<tool>", "records": [...]}`. A source is
created the first time it reports.

**Bright Data Scraper Studio** works as before: register the collector ID and
use scheduled runs or `POST /api/sources/{id}/run`.

### Try it in 2 minutes with a real Scrapy spider

[`examples/integrations/`](examples/integrations) has a small demo job board
and a normal Scrapy spider with ScrapeGuard switched on through settings. The
demo site also has a "redesigned" page where one CSS class changed. Scrapy
reports that crawl as a success; ScrapeGuard flags it:

```
ScrapeGuard: demo-jobs-board degraded: company completeness is 0.0% (minimum 90%).
salary coverage dropped from a usual 100% to 0.0%.
```

Instructions are at the top of
[`scrapy_jobs_spider.py`](examples/integrations/scrapy_jobs_spider.py).

### Protecting the API

Set `SCRAPEGUARD_API_KEY` on the server. Every request that changes data
(sending results, creating sources, scheduling, healing) must then send it in
the `X-ScrapeGuard-Key` header; the SDK reads it from `SCRAPEGUARD_API_KEY`.
Read-only requests stay open, so the dashboard keeps working. Full user
accounts are on the roadmap.

## Alerts and scheduled runs

**Alerts.** Set `SCRAPEGUARD_SLACK_WEBHOOK_URL` and/or
`SCRAPEGUARD_DISCORD_WEBHOOK_URL` before starting the backend (see
`.env.example`). ScrapeGuard posts a message when an incident opens, when it
resolves, and when a scheduled run starts failing. While an incident is open,
further failing runs are added to it instead of opening new incidents, so one
outage means one alert. Check your setup with:

```bash
curl -X POST http://localhost:8000/api/notifications/test
```

**Scheduled runs.** Off by default for every source, because each run uses
Bright Data credits. Turn it on per source (minimum 60 minutes, default 360):

```bash
curl -X PUT http://localhost:8000/api/sources/<source_id>/schedule \
  -H 'Content-Type: application/json' -d '{"interval_minutes": 360}'
curl http://localhost:8000/api/schedules            # status of every schedule
curl -X DELETE http://localhost:8000/api/sources/<source_id>/schedule
```

The first run happens one interval after you turn it on. Scheduled runs need
the Bright Data CLI to be logged in on the machine running the backend.

## Running the tests

```bash
.venv/bin/pip install -r backend/requirements-dev.txt -e sdk/python
.venv/bin/python -m pytest
```

The suite covers normalization, the data contract (including the real
Cutshort runs in `examples/`), the incident open → resolve loop, dashboard
statistics, and the heal endpoint (with the Bright Data CLI mocked). CI runs
it, plus a frontend typecheck and build, on every push and pull request.

## Repo layout

```
backend/app/main.py     FastAPI service: sources, ingestion, validation,
                         health scoring, incidents, healing, recovery timeline
frontend/src/           React dashboard (Dashboard, Jobs, Incidents,
                         Scraper Health, Self-Healing, Settings)
scraper/collector.json  Public Collector ID + contract configuration
examples/                Real captured Bright Data runs + data contract
docs/BRIGHT_DATA_SETUP.md  Collector create/run/heal instructions + incident
                            history (why the collector ID changed mid-hackathon)
docs/DEMO_SCRIPT.md     Narration script for the demo recording
scripts/seed_demo.sh    Replays real evidence into a fresh local backend
sdk/python/             `scrapeguard` Python SDK + Scrapy pipeline
examples/integrations/  Demo job board + Scrapy spider reporting to ScrapeGuard
backend/tests/          pytest suite
.github/workflows/ci.yml  CI: backend tests + frontend typecheck/build
```

## Current scope

This is a hackathon MVP, not the production build. Deliberately out of scope
for now: PostgreSQL (SQLite is enough to prove the loop), auth, and
multi-tenancy. Tests, CI, drift detection, alerts and scheduled runs were
added after the hackathon. The plan is to keep
building this into a real product after the hackathon — see
[`PROJECT_STATUS.md`](PROJECT_STATUS.md) for the detailed handoff notes.
