# ScrapeGuard AI — Project Status & Handoff

**Last updated:** 2026-12-24 (launch-ready release, v0.2.0)
**Current branch:** `main` (feature work on short-lived branches)
**Remote repository:** `https://github.com/Nagarajdevanagvi/scrapeguard-ai`

For setup, architecture, and demo instructions, see [`README.md`](README.md)
and [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). This file is the engineering
log — what's actually done, what broke, and what's still open.

## What's actually done (verified, not assumed)

- **Backend** ([`backend/app/main.py`](backend/app/main.py)): FastAPI +
  SQLite. Source registration, ingestion, field normalization, contract
  validation, health scoring, incident creation, **automatic incident
  resolution on a subsequent passing run** (this was the key missing piece —
  originally incidents never closed themselves), and a recovery timeline
  (`detect` → `heal` → `recover`) persisted per incident. Verified live end
  to end with `curl`: bad data opens an incident, a later good run resolves
  it and the dashboard flips to healthy automatically.
- **Frontend**: Dashboard, Scraper Health, Job Intelligence, and Incidents
  pages fetch live from the backend (with mock-data fallback only if the
  backend is unreachable). Incidents page KPI cards (open count, resolved
  today, critical count, avg recovery time) were hardcoded literal text
  before today — now computed from live incident data. Verified visually in
  a real browser, not just via `tsc`.
- **Self-Healing Center page**: still a scripted interactive simulator, not
  wired to live incidents. Left as-is — it's a reasonable "click to watch a
  simulated recovery" demo piece regardless, and wiring it up would need a
  data shape (multi-stage pipeline state, live logs) the backend doesn't
  produce yet.
- **Bright Data**: the original collector (`c_mt5gcvr895y7zea7e`) is
  **retired** — see "Collector incident" below. Current collector:
  `c_mt5vcktj27revhtp8n`. Produced a real 271-record run
  ([`examples/cutshort-live-run.json`](examples/cutshort-live-run.json)),
  which correctly failed our data contract (company field ~72% complete).
  We ran a real `bdata scraper heal` + `approve` cycle against it (both
  succeeded; the heal's preview showed company correctly populated), but
  the full batch re-run to verify the fix across all 271 records hit a
  flaky `fetch failed` error in the CLI's polling and didn't finish before
  we had to move on. [`examples/cutshort-healed-run.json`](examples/cutshort-healed-run.json)
  is a real, passing 196-record subset of the original run (every required
  field present) used to demo the resolution flow instead.

## Collector incident (why the Collector ID changed)

The original collector (`c_mt5gcvr895y7zea7e`) got stuck mid-heal in an
earlier session (HTTP 409, "another refactor job still in progress"). On
inspection via the Bright Data dashboard, the collector was left in a broken
state: "No inputs added yet," "Source: Required" stuck on Loading forever,
"No scraping activity has been logged yet" despite runs actually triggering,
and — the clearest signal — the dashboard's own generated API example
contained `dataset_id=undefined`. The collector's dataset was unlinked on
Bright Data's backend; this wasn't fixable from the client side (CLI or
dashboard). A fresh collector with the identical prompt and target URL
(`c_mt5vcktj27revhtp8n`) was created instead and worked immediately. Full
details in [`docs/BRIGHT_DATA_SETUP.md`](docs/BRIGHT_DATA_SETUP.md).

Separately: the Bright Data CLI's batch-mode polling (`bdata scraper run` /
`heal` against a large page like `cutshort.io/jobs`) intermittently throws
`fetch failed` a few polls in — happened 2 of 4 times today, unrelated to
collector health (confirmed via direct `curl`/Node `fetch` loops against the
same endpoint succeeding reliably). Just retry the command if it happens;
it's a CLI/network flakiness issue, not a sign anything is broken.

## Post-hackathon changes (Week 1, 2026-12-12)

- **Tests and CI:** pytest suite in `backend/tests/` (34 tests) covering
  normalization, the data contract (including the real Cutshort runs),
  incident open → resolve, dashboard stats, and the heal endpoint with the
  Bright Data CLI mocked. GitHub Actions runs it plus a frontend typecheck
  and build on every push and PR.
- **Real dashboard numbers:** companies tracked, successful runs (total and
  today), incidents resolved today, mean recovery time, health trend, per-source
  success rate and run history were hardcoded zeros or single-run values; all
  are now computed from stored runs and incidents. Jobs tracked counts distinct
  listings, so re-runs no longer double-count.
- **Bug fix:** `/api/scrapers` chose each source's "latest" run with `MAX(id)`,
  but run IDs are random, so it returned an arbitrary run. It now orders by
  `completed_at`. A regression test covers this.
- **Honest demo wording:** `scripts/seed_demo.sh` and `docs/DEMO_SCRIPT.md` now
  say plainly that `cutshort-healed-run.json` is a 196-record clean subset of
  the original run, not a post-heal re-run.
- **Cleanup:** removed AI Studio template leftovers (`metadata.json`, Gemini
  env vars, HMR comments), unused frontend dependencies (`@google/genai`,
  `express`, `dotenv`, `motion`), stray empty `develop` files, and switched the
  frontend to a committed npm lockfile. FastAPI startup uses `lifespan`
  instead of the deprecated `on_event`.

## Week 2, part A: drift detection (2026-12-12)

- Each run is compared with the median of the source's last 7 **healthy** runs.
  ScrapeGuard flags a record count below 50% of usual, and any field (required
  or optional) whose coverage drops 25+ percentage points from a usual 50%+.
- Drift opens an incident titled "Unusual change from recent runs" and
  resolves automatically like contract incidents. Broken runs never become
  the new baseline, so a lasting break keeps being flagged.
- Thresholds are constants at the top of `backend/app/main.py`; 11 tests in
  `backend/tests/test_drift.py`.

## Week 2, parts B and C: alerts and scheduled runs (2026-12-12)

- **Alerts** (`backend/app/notify.py`): Slack and Discord incoming webhooks,
  configured by environment variables. Messages on incident opened, incident
  resolved, and scheduled run starting to fail. Sent on a background thread;
  webhook failures are logged and never break a run.
  `POST /api/notifications/test` checks the setup.
- **One incident per outage:** while a source has an open incident, further
  failing runs are added to its timeline instead of opening new incidents, so
  repeated scheduled runs don't spam alerts.
- **Scheduled runs:** `schedules` table, `PUT/DELETE /api/sources/{id}/schedule`,
  `GET /api/schedules`, and a background loop (FastAPI lifespan) that triggers
  due Bright Data collectors. Off by default per source; 60-minute minimum,
  360 default. A failing collector is retried at the next interval, not every
  poll, and alerts once.
- Verified end to end against a live server with a fake webhook receiver and
  a fake Bright Data CLI. 19 new tests (64 total).

## Weeks 3–4: works with any scraper (2026-12-12)

- `POST /api/ingest`: any scraper sends results by source **name**; the source
  is created on first use. Each run records which tool produced it (shown on
  the dashboard instead of the hardcoded "Bright Data Scraper Studio").
- Python SDK `scrapeguard` (`sdk/python`, standard library only, name free on
  PyPI): `report()` for any Python scraper, and `ScrapeGuardPipeline` for
  Scrapy (settings only). Never crashes the scraper if ScrapeGuard is down.
- Apify: `POST /api/integrations/apify?source=...` handles run webhooks,
  downloads the dataset with `APIFY_TOKEN`, alerts on failed/timed-out runs.
- `SCRAPEGUARD_API_KEY`: when set, every data-changing request needs the
  `X-ScrapeGuard-Key` header; reads stay open for the dashboard.
- Proof: `examples/integrations/` demo job board + real Scrapy 2.20 spider.
  Scrapy reports the "redesigned" crawl as finished with 24 items; ScrapeGuard
  flags company 0% and salary drift, alerts, and resolves on the next good
  crawl. This also surfaced (and fixed) Scrapy 2.20 calling pipelines
  without the spider argument.
- 94 tests (SDK tests run against the real app in-process); CI also builds
  the SDK wheel.

## Launch-ready release (2026-12-24, v0.2.0)

- **Fix suggestions for any scraper** (`backend/app/suggest.py`,
  `GET /api/incidents/{id}/suggestions`): scrapers can attach up to 3 page
  snapshots per run; the Scrapy pipeline sends the first 2 automatically.
  When a field breaks, ScrapeGuard finds where the last healthy run's values
  appear on the new page and suggests the selector, with match counts. On
  the demo redesign it suggests `span.employer-name::text` (24/24) for
  company and `article[data-pay]::attr(data-pay)` (24/24) for salary.
  Snapshots are kept for the last 10 runs per source.
- **Dashboard shows real data only:** Self-Healing page lists real incidents
  with diagnosis, timeline and suggested fixes (the old simulator only
  appears, labelled, when the backend is offline). Settings page shows real
  server status (alerts, API key, scheduler, Apify), sources with their tool
  and schedule, and copy-paste connection snippets. Removed hardcoded
  placeholders from the dashboard, sidebar, header and footer ("99.2%",
  "12.4k", "Pipeline SLA 98.7%", "12m ago", "SYSTEM HEALTHY" while degraded).
  Field null counts are now real.
- **Backend:** `GET /api/system` (never returns secrets), incident text no
  longer assumes Bright Data, drift fields listed as affected,
  `SCRAPEGUARD_CORS_ORIGINS` for hosting.
- **Docker:** `docker compose up --build` runs backend + dashboard. CI builds
  the images and runs a smoke test through the stack.
- **PyPI:** `release-sdk.yml` publishes the SDK on `sdk-v*` tags with
  trusted publishing. SDK version 0.2.0.
- 113 tests.

## License and read protection (2026-12-24)

- MIT license (`LICENSE`, also shipped in the SDK package).
- `SCRAPEGUARD_PROTECT_READS=true` makes every request except `/api/health`
  need the API key; fails closed (503) if no key is set. The dashboard shows
  an access-key screen on 401 and keeps the key in that browser.
- Fixed middleware order so 401/503 replies carry CORS headers (otherwise the
  browser hides them and the dashboard can't react).
- "Use responsibly" note in the README.

## Not yet complete

- **Real post-heal verification run.** Re-run collector `c_mt5vcktj27revhtp8n`
  after the approved heal and save it as the passing example, replacing the
  filtered subset. Highest-value open item.
- Changing schedules and alerts from the dashboard (shown read-only; set
  with the API and environment variables).
- Publish the SDK to PyPI: one-time trusted-publisher setup on pypi.org,
  then push tag `sdk-v0.2.0`.
- PostgreSQL, user accounts, multi-tenancy, hosted deployment.
