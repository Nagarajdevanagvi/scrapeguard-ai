"""ScrapeGuard AI: API for source contracts, scraper runs, and recovery evidence.

The service intentionally keeps the collector boundary small: Bright Data owns
extraction, while ScrapeGuard persists the result and verifies the data
contract before downstream customers can consume it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import uuid
from contextlib import asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from collections.abc import AsyncIterator
from typing import Any

import urllib.parse
import urllib.request

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, HttpUrl

from backend.app import notify
from backend.app.suggest import suggest_selectors

log = logging.getLogger("scrapeguard")


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.getenv("SCRAPEGUARD_DATA_DIR", ROOT / "data"))
DB_PATH = DATA_DIR / "scrapeguard.db"
DEFAULT_REQUIRED_FIELDS = ["title", "company", "location", "source_url"]

# Drift detection: compare each run with the source's recent *healthy* runs.
BASELINE_RUNS = 7            # how many recent healthy runs form "normal"
VOLUME_DROP_RATIO = 0.5      # flag if records fall below 50% of the usual count
FIELD_DROP_POINTS = 25.0     # flag if a field's coverage falls by 25+ percentage points...
FIELD_BASELINE_MIN = 50.0    # ...but only for fields that were usually at least 50% filled


def now() -> str:
    return datetime.now(UTC).isoformat()


def time_ago(timestamp: str) -> str:
    then = datetime.fromisoformat(timestamp)
    seconds = max(0, (datetime.now(UTC) - then).total_seconds())
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minute{'s' if minutes != 1 else ''} ago"
    hours = int(minutes // 60)
    if hours < 24:
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    days = int(hours // 24)
    return f"{days} day{'s' if days != 1 else ''} ago"


def human_time(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).strftime("%b %d, %H:%M UTC")


@contextmanager
def db() -> Any:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def init_db() -> None:
    with db() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS sources (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, target_url TEXT NOT NULL,
              collector_id TEXT UNIQUE, required_fields TEXT NOT NULL,
              min_records INTEGER NOT NULL DEFAULT 3, alert_threshold INTEGER NOT NULL DEFAULT 80,
              status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
              id TEXT PRIMARY KEY, source_id TEXT NOT NULL, started_at TEXT NOT NULL,
              completed_at TEXT NOT NULL, status TEXT NOT NULL, record_count INTEGER NOT NULL,
              health_score REAL NOT NULL, validation TEXT NOT NULL, raw_payload TEXT NOT NULL,
              FOREIGN KEY(source_id) REFERENCES sources(id)
            );
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, source_id TEXT NOT NULL, run_id TEXT NOT NULL,
              title TEXT, company TEXT, location TEXT, description TEXT, skills TEXT,
              salary TEXT, employment_type TEXT, source_url TEXT, raw_record TEXT NOT NULL,
              scraped_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS incidents (
              id TEXT PRIMARY KEY, source_id TEXT NOT NULL, run_id TEXT NOT NULL,
              status TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL,
              diagnosis TEXT NOT NULL, health_before REAL, health_during REAL, health_after REAL,
              created_at TEXT NOT NULL, resolved_at TEXT
            );
            CREATE TABLE IF NOT EXISTS recovery_events (
              id TEXT PRIMARY KEY, incident_id TEXT NOT NULL, stage TEXT NOT NULL,
              message TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS snapshots (
              id TEXT PRIMARY KEY, run_id TEXT NOT NULL, source_id TEXT NOT NULL,
              url TEXT, html TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS schedules (
              source_id TEXT PRIMARY KEY, interval_minutes INTEGER NOT NULL, next_run_at TEXT NOT NULL,
              last_run_at TEXT, last_status TEXT, last_error TEXT,
              FOREIGN KEY(source_id) REFERENCES sources(id)
            );
            """
        )


class SourceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    target_url: HttpUrl
    collector_id: str | None = Field(default=None, pattern=r"^c_[A-Za-z0-9_-]+$")
    required_fields: list[str] = Field(default_factory=lambda: DEFAULT_REQUIRED_FIELDS.copy())
    min_records: int = Field(default=3, ge=1, le=100000)
    alert_threshold: int = Field(default=80, ge=1, le=100)


TOOL_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,39}$"
MAX_SNAPSHOT_PAGES = 3
MAX_SNAPSHOT_CHARS = 2_000_000
SNAPSHOT_RUNS_KEPT = 10  # per source


class PageSnapshot(BaseModel):
    """Raw HTML of a page the scraper fetched, used to suggest selector fixes."""
    url: str | None = Field(default=None, max_length=2000)
    html: str = Field(max_length=MAX_SNAPSHOT_CHARS)


class IngestPayload(BaseModel):
    records: list[dict[str, Any]]
    raw_payload: Any | None = None
    tool: str | None = Field(default=None, pattern=TOOL_PATTERN, description="Which scraper produced the data, e.g. scrapy, playwright, apify")
    pages: list[PageSnapshot] = Field(default_factory=list, max_length=MAX_SNAPSHOT_PAGES)


class ReportPayload(BaseModel):
    """Results from any scraper, identified by source name. The source is created on first use."""
    source: str = Field(min_length=2, max_length=100)
    records: list[dict[str, Any]]
    tool: str | None = Field(default=None, pattern=TOOL_PATTERN)
    target_url: HttpUrl | None = None
    required_fields: list[str] | None = None
    min_records: int | None = Field(default=None, ge=1, le=100000)
    pages: list[PageSnapshot] = Field(default_factory=list, max_length=MAX_SNAPSHOT_PAGES)


class BrightDataCommand(BaseModel):
    """Explicitly opt in to shelling out to the locally authenticated bdata CLI."""
    target_url: HttpUrl | None = None
    failure_description: str | None = Field(default=None, max_length=1000)


def parse_bright_data_json(output: str) -> list[dict[str, Any]]:
    """Accept either a JSON array or an object containing a records/data array."""
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError as exc:
        raise HTTPException(502, "Bright Data run did not return parseable JSON") from exc
    if isinstance(parsed, list) and all(isinstance(item, dict) for item in parsed):
        return parsed
    if isinstance(parsed, dict):
        for key in ("records", "data", "results"):
            value = parsed.get(key)
            if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                return value
    raise HTTPException(502, "Bright Data JSON did not contain a list of records")


def normalize(record: dict[str, Any]) -> dict[str, Any]:
    aliases = {
        "title": ("title", "job_title", "position", "role"),
        "company": ("company", "company_name", "employer"),
        "location": ("location", "job_location"),
        "description": ("description", "job_description", "summary"),
        "skills": ("skills", "technologies", "tags"),
        "salary": ("salary", "compensation"),
        "employment_type": ("employment_type", "job_type", "type"),
        "source_url": ("source_url", "url", "job_url", "link"),
    }
    output: dict[str, Any] = {}
    for canonical, options in aliases.items():
        value = next((record[key] for key in options if record.get(key) not in (None, "", [])), None)
        if canonical == "skills" and isinstance(value, str):
            value = [skill.strip() for skill in value.split(",") if skill.strip()]
        output[canonical] = value
    return output


def validate(records: list[dict[str, Any]], required_fields: list[str], min_records: int) -> dict[str, Any]:
    normalized = [normalize(record) for record in records]
    field_quality = {
        field: round(sum(bool(row.get(field)) for row in normalized) / len(normalized) * 100, 1) if normalized else 0
        for field in required_fields
    }
    record_keys = ["|".join(str(row.get(key) or "").lower().strip() for key in ("title", "company", "source_url")) for row in normalized]
    duplicates = len(record_keys) - len(set(record_keys)) if record_keys else 0
    duplicate_rate = duplicates / len(record_keys) if record_keys else 1
    completeness = sum(field_quality.values()) / (100 * len(required_fields)) if required_fields else 1
    count_score = min(1, len(normalized) / min_records)
    health = round(max(0, 100 * (0.55 * completeness + 0.35 * count_score + 0.10 * (1 - duplicate_rate))), 1)
    issues: list[str] = []
    if len(normalized) < min_records:
        issues.append(f"Only {len(normalized)} records returned; contract requires at least {min_records}.")
    for field, quality in field_quality.items():
        if quality < 90:
            issues.append(f"{field} completeness is {quality}% (minimum 90%).")
    if duplicate_rate > 0.10:
        issues.append(f"Duplicate rate is {round(duplicate_rate * 100, 1)}% (maximum 10%).")
    # Coverage of every known field (required or optional), used for drift detection.
    field_coverage = {
        field: round(sum(bool(row.get(field)) for row in normalized) / len(normalized) * 100, 1) if normalized else 0
        for field in (normalized[0].keys() if normalized else [])
    }
    return {
        "passed": not issues,
        "health_score": health,
        "record_count": len(normalized),
        "field_quality": field_quality,
        "field_coverage": field_coverage,
        "duplicate_rate": round(duplicate_rate * 100, 1),
        "issues": issues,
        "normalized": normalized,
    }


def median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def detect_drift(contract: dict[str, Any], baselines: list[dict[str, Any]]) -> list[str]:
    """Compare one run with recent healthy runs and describe any sudden drops.

    Fixed contract rules miss problems like an optional field (salary) going from
    80% filled to 0%, or 270 records shrinking to 40 while staying above the
    minimum. This catches those by comparing with what was normal for this source.
    """
    if not baselines:
        return []  # nothing to compare with yet
    issues: list[str] = []

    usual_count = median([baseline["record_count"] for baseline in baselines])
    if usual_count and contract["record_count"] < usual_count * VOLUME_DROP_RATIO:
        drop = round(100 * (1 - contract["record_count"] / usual_count))
        issues.append(f"Record count dropped to {contract['record_count']} from a usual {usual_count:g} ({drop}% fewer).")

    already_reported = {issue.split(" ")[0] for issue in contract["issues"]}
    for field, current in contract.get("field_coverage", {}).items():
        history = [baseline["field_coverage"][field] for baseline in baselines if field in baseline.get("field_coverage", {})]
        if not history or field in already_reported:
            continue
        usual = median(history)
        if usual >= FIELD_BASELINE_MIN and current <= usual - FIELD_DROP_POINTS:
            issues.append(f"{field} coverage dropped from a usual {usual:g}% to {current}%.")
    return issues


def source_or_404(source_id: str) -> sqlite3.Row:
    with db() as connection:
        source = connection.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    if not source:
        raise HTTPException(404, "Source not found")
    return source


def row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    task = None
    if os.getenv("SCRAPEGUARD_SCHEDULER", "on").lower() != "off":
        task = asyncio.create_task(scheduler_loop())
    yield
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="ScrapeGuard AI API", version="0.2.0", lifespan=lifespan)
# Dashboard origins allowed to call the API (comma-separated), e.g. https://scrapeguard.example.com
CORS_ORIGINS = [origin.strip() for origin in os.getenv("SCRAPEGUARD_CORS_ORIGINS", "http://localhost:3000").split(",") if origin.strip()]

API_KEY_HEADER = "X-ScrapeGuard-Key"
READ_ONLY_METHODS = {"GET", "HEAD", "OPTIONS"}


ALWAYS_OPEN_PATHS = {"/api/health"}  # for load balancers and container health checks


def reads_protected() -> bool:
    return os.getenv("SCRAPEGUARD_PROTECT_READS", "").strip().lower() in {"1", "true", "yes", "on"}


@app.middleware("http")
async def require_api_key(request: Request, call_next: Any) -> Any:
    """When SCRAPEGUARD_API_KEY is set, every request that changes data must send it.

    With SCRAPEGUARD_PROTECT_READS=true, reads need it too: use that on any server
    other people can reach, or they can read all your scraped data. The dashboard
    then asks for the key once and keeps it in the browser. Without either env var
    (local development, the demo) nothing is required.
    """
    path = request.url.path
    if not path.startswith("/api/") or path in ALWAYS_OPEN_PATHS or request.method == "OPTIONS":
        return await call_next(request)
    expected = os.getenv("SCRAPEGUARD_API_KEY", "").strip()
    is_read = request.method in READ_ONLY_METHODS
    if reads_protected() and not expected:
        # Fail closed: protection was asked for but there is no key to check against.
        return JSONResponse({"detail": "SCRAPEGUARD_PROTECT_READS is on but SCRAPEGUARD_API_KEY is not set"}, status_code=503)
    if expected and (not is_read or reads_protected()):
        given = request.headers.get(API_KEY_HEADER, "")
        if not secrets.compare_digest(given.encode(), expected.encode()):
            return JSONResponse({"detail": f"Missing or wrong {API_KEY_HEADER} header"}, status_code=401)
    return await call_next(request)


# Added after the key check so it wraps it: refusals (401/503) still carry CORS
# headers, otherwise the browser hides them and the dashboard can't ask for a key.
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "scrapeguard-api", "time": now()}


@app.post("/api/sources", status_code=201)
def create_source(payload: SourceCreate) -> dict[str, Any]:
    source_id = f"src_{uuid.uuid4().hex[:10]}"
    timestamp = now()
    source = payload.model_dump(mode="json")
    with db() as connection:
        connection.execute(
            "INSERT INTO sources VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (source_id, source["name"], source["target_url"], source["collector_id"], json.dumps(source["required_fields"]), source["min_records"], source["alert_threshold"], timestamp, timestamp),
        )
    return {"id": source_id, **source, "status": "pending", "created_at": timestamp}


@app.get("/api/sources")
def list_sources() -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute("SELECT * FROM sources ORDER BY created_at DESC").fetchall()
    return [{**row_dict(row), "required_fields": json.loads(row["required_fields"])} for row in rows]


def find_or_create_source(name: str, target_url: str | None, required_fields: list[str] | None, min_records: int | None) -> tuple[str, bool]:
    with db() as connection:
        row = connection.execute("SELECT id FROM sources WHERE name = ? ORDER BY created_at LIMIT 1", (name,)).fetchone()
    if row:
        return row["id"], False
    created = create_source(SourceCreate(
        name=name,
        target_url=target_url or "https://unknown.invalid/",
        required_fields=required_fields or DEFAULT_REQUIRED_FIELDS.copy(),
        min_records=min_records or 3,
    ))
    return created["id"], True


@app.post("/api/ingest", status_code=201)
def report(payload: ReportPayload) -> dict[str, Any]:
    """Scraper-agnostic entry point: any scraper can send results by source name."""
    source_id, created = find_or_create_source(
        payload.source, str(payload.target_url) if payload.target_url else None, payload.required_fields, payload.min_records
    )
    result = ingest(source_id, IngestPayload(records=payload.records, tool=payload.tool, pages=payload.pages))
    return {"source_id": source_id, "source_created": created, **result}


@app.post("/api/sources/{source_id}/ingest", status_code=201)
def ingest(source_id: str, payload: IngestPayload) -> dict[str, Any]:
    source = source_or_404(source_id)
    contract = validate(payload.records, json.loads(source["required_fields"]), source["min_records"])
    with db() as connection:
        baseline_rows = connection.execute(
            "SELECT validation FROM runs WHERE source_id = ? AND status = 'healthy' ORDER BY completed_at DESC LIMIT ?",
            (source_id, BASELINE_RUNS),
        ).fetchall()
    drift = detect_drift(contract, [json.loads(row["validation"]) for row in baseline_rows])
    rule_issues = list(contract["issues"])
    contract["drift"] = drift
    contract["baseline_runs"] = len(baseline_rows)
    contract["tool"] = payload.tool
    contract["issues"] = rule_issues + drift
    contract["passed"] = not contract["issues"]
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    status = "healthy" if contract["passed"] else "degraded"
    completed_at = now()
    with db() as connection:
        previous = connection.execute("SELECT health_score FROM runs WHERE source_id = ? ORDER BY completed_at DESC LIMIT 1", (source_id,)).fetchone()
        connection.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (run_id, source_id, completed_at, completed_at, status, contract["record_count"], contract["health_score"], json.dumps({key: value for key, value in contract.items() if key != "normalized"}), json.dumps(payload.raw_payload if payload.raw_payload is not None else payload.records)))
        for raw, job in zip(payload.records, contract["normalized"]):
            connection.execute("INSERT INTO jobs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (f"job_{uuid.uuid4().hex[:12]}", source_id, run_id, job["title"], job["company"], job["location"], job["description"], json.dumps(job["skills"] or []), job["salary"], job["employment_type"], job["source_url"], json.dumps(raw), completed_at))
        connection.execute("UPDATE sources SET status = ?, updated_at = ? WHERE id = ?", (status, completed_at, source_id))
        for page in payload.pages:
            connection.execute(
                "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?)",
                (f"snap_{uuid.uuid4().hex[:10]}", run_id, source_id, page.url, page.html, completed_at),
            )
        if payload.pages:  # keep snapshots for the source's most recent runs only
            connection.execute(
                "DELETE FROM snapshots WHERE source_id = ? AND run_id NOT IN "
                "(SELECT id FROM runs WHERE source_id = ? ORDER BY completed_at DESC LIMIT ?)",
                (source_id, source_id, SNAPSHOT_RUNS_KEPT),
            )
        incident = None
        resolved_incidents: list[str] = []
        alerts: list[str] = []
        already_open = connection.execute(
            "SELECT id, severity FROM incidents WHERE source_id = ? AND status IN ('open', 'healing') ORDER BY created_at DESC LIMIT 1", (source_id,)
        ).fetchone()
        if not contract["passed"] and already_open:
            # The source is still broken: add this run to the open incident instead of
            # opening (and alerting on) a new one every time a scheduled run fails.
            diagnosis = " ".join(contract["issues"])
            connection.execute(
                "INSERT INTO recovery_events VALUES (?, ?, 'detect', ?, ?)",
                (f"evt_{uuid.uuid4().hex[:10]}", already_open["id"], f"Run {run_id} still failing: {diagnosis}", completed_at),
            )
            incident = {"id": already_open["id"], "severity": already_open["severity"], "diagnosis": diagnosis, "ongoing": True}
        elif not contract["passed"]:
            incident_id = f"inc_{uuid.uuid4().hex[:10]}"
            diagnosis = " ".join(contract["issues"])
            severity = "critical" if contract["health_score"] < source["alert_threshold"] else "warning"
            title = "Data contract violation detected" if rule_issues else "Unusual change from recent runs"
            connection.execute(
                "INSERT INTO incidents VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, NULL, ?, NULL)",
                (incident_id, source_id, run_id, severity, title, diagnosis, previous["health_score"] if previous else None, contract["health_score"], completed_at),
            )
            connection.execute("INSERT INTO recovery_events VALUES (?, ?, 'detect', ?, ?)", (f"evt_{uuid.uuid4().hex[:10]}", incident_id, diagnosis, completed_at))
            incident = {"id": incident_id, "severity": severity, "diagnosis": diagnosis, "ongoing": False}
            icon = "🔴" if severity == "critical" else "🟠"
            alerts.append(
                f"{icon} ScrapeGuard {severity} incident on {source['name']}: {title}\n"
                f"{diagnosis}\nRun {run_id}: {contract['record_count']} records, health {contract['health_score']}."
            )
        else:
            # A healthy run closes the loop: any incident still open/healing for this
            # source is the one this run just proved recovered from.
            open_incidents = connection.execute(
                "SELECT id, created_at FROM incidents WHERE source_id = ? AND status IN ('open', 'healing')", (source_id,)
            ).fetchall()
            for row in open_incidents:
                connection.execute(
                    "UPDATE incidents SET status = 'resolved', health_after = ?, resolved_at = ? WHERE id = ?",
                    (contract["health_score"], completed_at, row["id"]),
                )
                connection.execute(
                    "INSERT INTO recovery_events VALUES (?, ?, 'recover', ?, ?)",
                    (f"evt_{uuid.uuid4().hex[:10]}", row["id"], f"Run {run_id} passed the data contract (health {contract['health_score']}). Incident resolved.", completed_at),
                )
                resolved_incidents.append(row["id"])
                alerts.append(
                    f"✅ ScrapeGuard incident resolved on {source['name']}: run {run_id} passed "
                    f"(health {contract['health_score']}) after {round(minutes_between(row['created_at'], completed_at), 1)} min."
                )
    for message in alerts:
        notify.notify(message)
    return {"run_id": run_id, "status": status, "validation": {key: value for key, value in contract.items() if key != "normalized"}, "incident": incident, "resolved_incidents": resolved_incidents}


@app.post("/api/sources/{source_id}/run", status_code=201)
def run_collector(source_id: str, payload: BrightDataCommand) -> dict[str, Any]:
    """Run the configured collector through the authenticated Bright Data CLI, then ingest it."""
    return collect(source_or_404(source_id), payload.target_url)


def collect(source: sqlite3.Row, target_url: HttpUrl | str | None = None) -> dict[str, Any]:
    """Run a source's Bright Data collector via the CLI and ingest the result."""
    source_id = source["id"]
    if not source["collector_id"]:
        raise HTTPException(409, "This source has no Bright Data Collector ID yet")
    target_url = str(target_url or source["target_url"])
    command = ["npx", "-p", "@brightdata/cli", "bdata", "scraper", "run", source["collector_id"], target_url, "--pretty"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Bright Data collector timed out") from exc
    if result.returncode:
        raise HTTPException(502, f"Bright Data run failed: {result.stderr.strip() or result.stdout.strip()}")
    records = parse_bright_data_json(result.stdout)
    return ingest(source_id, IngestPayload(records=records, raw_payload=records, tool="brightdata"))


def today_start() -> str:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()


def minutes_between(start: str, end: str) -> float:
    return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60


def incident_stats(connection: sqlite3.Connection) -> dict[str, Any]:
    """Open/resolved counts and mean time to recovery, computed from stored incidents."""
    open_count = connection.execute("SELECT COUNT(*) AS value FROM incidents WHERE status != 'resolved'").fetchone()["value"]
    resolved = connection.execute("SELECT created_at, resolved_at FROM incidents WHERE status = 'resolved' AND resolved_at IS NOT NULL").fetchall()
    start = today_start()
    durations = [minutes_between(row["created_at"], row["resolved_at"]) for row in resolved]
    return {
        "open": open_count,
        "resolved_today": sum(1 for row in resolved if row["resolved_at"] >= start),
        "avg_recovery_minutes": round(sum(durations) / len(durations), 1) if durations else 0,
    }


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    start = today_start()
    with db() as connection:
        sources = connection.execute("SELECT COUNT(*) AS value FROM sources").fetchone()["value"]
        # Every run stores its own copy of the jobs it saw, so count distinct
        # listings/companies rather than raw rows (re-runs would double-count).
        jobs = connection.execute("SELECT COUNT(DISTINCT COALESCE(source_url, id)) AS value FROM jobs").fetchone()["value"]
        companies = connection.execute("SELECT COUNT(DISTINCT LOWER(TRIM(company))) AS value FROM jobs WHERE company IS NOT NULL AND TRIM(company) != ''").fetchone()["value"]
        successful_runs = connection.execute("SELECT COUNT(*) AS value FROM runs WHERE status = 'healthy'").fetchone()["value"]
        successful_today = connection.execute("SELECT COUNT(*) AS value FROM runs WHERE status = 'healthy' AND completed_at >= ?", (start,)).fetchone()["value"]
        incident_summary = incident_stats(connection)
        incidents = incident_summary["open"]
        recent_runs = connection.execute("SELECT * FROM runs ORDER BY completed_at DESC LIMIT 2").fetchall()
        latest = recent_runs[0] if recent_runs else None
        previous = recent_runs[1] if len(recent_runs) > 1 else None
        source = connection.execute("SELECT * FROM sources ORDER BY updated_at DESC LIMIT 1").fetchone()
        history = source_history(connection, source["id"]) if source else []
    validation = json.loads(latest["validation"]) if latest else {"field_quality": {}}
    field_qualities = [
        {"name": field.replace("_", " ").title(), "key": "job_title" if field == "title" else field, "percentage": percentage, "expectedType": "string", "nullCount": round((100 - percentage) / 100 * latest["record_count"]) if latest else 0, "totalRecords": latest["record_count"] if latest else 0, "status": "optimal" if percentage >= 90 else "warning" if percentage >= 70 else "critical"}
        for field, percentage in validation.get("field_quality", {}).items()
    ]
    health_score = latest["health_score"] if latest else 0
    health_trend = round(latest["health_score"] - previous["health_score"], 1) if latest and previous else 0
    primary_scraper = None
    if source:
        primary_scraper = source_to_scraper(source, history)
    return {
        "stats": {
            "jobsTracked": jobs, "jobsTrackedTrend": 0, "companiesCount": companies, "companiesTrend": 0,
            "pipelineHealth": health_score, "pipelineHealthTrend": health_trend,
            "successfulRuns": successful_runs, "successfulRunsToday": successful_today,
            "systemStatus": "healthy" if not incidents else "degraded", "openIncidentsCount": incidents,
            "resolvedIncidentsToday": incident_summary["resolved_today"], "avgRecoveryTimeMinutes": incident_summary["avg_recovery_minutes"],
        },
        "fieldQualities": field_qualities,
        "primaryScraper": primary_scraper,
        "latest_run": row_dict(latest) if latest else None,
        "sources": sources,
    }


HISTORY_LIMIT = 30


def source_history(connection: sqlite3.Connection, source_id: str) -> list[sqlite3.Row]:
    """A source's most recent runs, newest first."""
    return connection.execute(
        "SELECT * FROM runs WHERE source_id = ? ORDER BY completed_at DESC LIMIT ?", (source_id, HISTORY_LIMIT)
    ).fetchall()


TOOL_LABELS = {"brightdata": "Bright Data Scraper Studio", "scrapy": "Scrapy", "playwright": "Playwright", "apify": "Apify", "python": "Python"}


def source_to_scraper(source: sqlite3.Row, history: list[sqlite3.Row]) -> dict[str, Any]:
    target_domain = source["target_url"].split("/")[2] if "://" in source["target_url"] else source["target_url"]
    if target_domain == "unknown.invalid":
        target_domain = "not set"
    latest = history[0] if history else None
    validation = json.loads(latest["validation"]) if latest else {"field_quality": {}}
    tool = validation.get("tool") or ("brightdata" if source["collector_id"] else None)
    tool_label = TOOL_LABELS.get(tool, tool) if tool else "Custom scraper"
    success_rate = round(100 * sum(run["status"] == "healthy" for run in history) / len(history), 1) if history else 0
    return {
        "id": source["id"], "name": source["name"], "targetDomain": target_domain, "collectorId": source["collector_id"] or "pending", "status": source["status"],
        "healthScore": latest["health_score"] if latest else 0, "lastRunTime": latest["completed_at"] if latest else source["updated_at"], "lastRunRecords": latest["record_count"] if latest else 0,
        "avgLatencySeconds": 0, "successRate": success_rate, "proxyNetwork": tool_label,
        "totalJobsExtracted": sum(run["record_count"] for run in history), "schemaVersion": "v1",
        "fields": [{"field": field, "type": "string", "required": True, "expected": True, "actual": percentage > 0, "sampleValue": "Validated" if percentage else "Missing", "matchRate": percentage} for field, percentage in validation.get("field_quality", {}).items()],
        # Oldest first so charts read left-to-right in time order.
        "metricsHistory": [
            {"timestamp": run["completed_at"], "timeLabel": human_time(run["completed_at"]), "health": run["health_score"], "latency": 0, "recordsExtracted": run["record_count"], "successRate": 100 if run["status"] == "healthy" else 0}
            for run in reversed(history)
        ],
    }


@app.get("/api/scrapers")
def scrapers() -> list[dict[str, Any]]:
    with db() as connection:
        sources = connection.execute("SELECT * FROM sources ORDER BY updated_at DESC").fetchall()
        # Run IDs are random, so "latest" must come from completed_at, not MAX(id).
        histories = {source["id"]: source_history(connection, source["id"]) for source in sources}
    return [source_to_scraper(source, histories[source["id"]]) for source in sources]


def job_to_view(row: sqlite3.Row, source: sqlite3.Row | None) -> dict[str, Any]:
    skills = json.loads(row["skills"]) if row["skills"] else []
    location = row["location"] or ""
    quality_fields = [row["title"], row["company"], row["location"], row["source_url"]]
    quality_score = round(sum(bool(field) for field in quality_fields) / len(quality_fields) * 100)
    return {
        "id": row["id"],
        "title": row["title"] or "Untitled role",
        "company": row["company"] or "Unknown company",
        "location": location or "Not specified",
        "isRemote": "remote" in location.lower(),
        "experience": "Not specified",
        "salary": row["salary"] or "Not disclosed",
        "skills": skills,
        "description": row["description"] or "",
        "source": source["name"] if source else "Unknown source",
        "sourceUrl": row["source_url"] or "",
        "collectorId": source["collector_id"] if source and source["collector_id"] else "pending",
        "lastSeen": row["scraped_at"],
        "scrapedAt": row["scraped_at"],
        "qualityScore": quality_score,
        "fieldValidity": {
            "job_title": bool(row["title"]),
            "company": bool(row["company"]),
            "location": bool(row["location"]),
            "experience": False,
            "salary": bool(row["salary"]),
            "skills": len(skills) > 0,
            "description": bool(row["description"]),
        },
    }


@app.get("/api/jobs")
def jobs(limit: int = 100) -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute("SELECT * FROM jobs ORDER BY scraped_at DESC LIMIT ?", (min(limit, 500),)).fetchall()
        sources = {row["id"]: row for row in connection.execute("SELECT * FROM sources").fetchall()}
    return [job_to_view(row, sources.get(row["source_id"])) for row in rows]


STAGE_TITLES = {
    "detect": "Contract violation detected",
    "heal": "Bright Data heal requested",
    "heal_failed": "Bright Data heal attempt failed",
    "recover": "Recovery verified",
}


def event_to_view(event: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": event["id"],
        "timestamp": event["created_at"],
        "timeFormatted": human_time(event["created_at"]),
        "title": STAGE_TITLES.get(event["stage"], event["stage"].replace("_", " ").title()),
        "description": event["message"],
        "stage": "heal" if event["stage"] == "heal_failed" else event["stage"],
        "status": "done",
    }


def incident_to_view(row: sqlite3.Row, source: sqlite3.Row | None, record_count: int, events: list[sqlite3.Row]) -> dict[str, Any]:
    required_fields = json.loads(source["required_fields"]) if source else []
    known_fields = list(dict.fromkeys([*required_fields, *JOB_COLUMNS, "skills"]))
    affected_fields = [field for field in known_fields if re.search(rf"\b{re.escape(field)} (completeness|coverage)", row["diagnosis"])]
    is_resolved = row["status"] == "resolved"
    bright_data = bool(source and source["collector_id"])
    return {
        "id": row["id"],
        "title": row["title"],
        "source": source["name"] if source else "Unknown source",
        "collectorId": source["collector_id"] if source and source["collector_id"] else "pending",
        "severity": row["severity"],
        "status": row["status"],
        "detectedAt": row["created_at"],
        "resolvedAt": row["resolved_at"],
        "timeAgo": time_ago(row["created_at"]),
        "affectedFields": affected_fields,
        "healthBefore": row["health_before"] if row["health_before"] is not None else row["health_during"],
        "healthDuring": row["health_during"],
        "healthAfter": row["health_after"] if row["health_after"] is not None else row["health_during"],
        "recordsAffected": record_count,
        "rootCause": row["diagnosis"],
        "repairSummary": (
            (f"A later run of collector {source['collector_id']} passed the {source['name']} contract." if bright_data
             else f"A later run passed the {source['name'] if source else ''} contract.")
            if is_resolved
            else ("Awaiting a Bright Data heal and a passing re-run." if bright_data
                  else "Awaiting a passing run. See suggested selector fixes.")
        ),
        "recoveryStatus": "Recovered" if is_resolved else row["status"].replace("_", " ").title(),
        "tool": "brightdata" if bright_data else "custom",
        "timeline": [event_to_view(event) for event in events],
    }


@app.get("/api/incidents")
def incidents() -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute("SELECT * FROM incidents ORDER BY created_at DESC").fetchall()
        sources = {row["id"]: row for row in connection.execute("SELECT * FROM sources").fetchall()}
        runs = {row["id"]: row for row in connection.execute("SELECT * FROM runs").fetchall()}
        events = connection.execute("SELECT * FROM recovery_events ORDER BY created_at ASC").fetchall()
    events_by_incident: dict[str, list[sqlite3.Row]] = {}
    for event in events:
        events_by_incident.setdefault(event["incident_id"], []).append(event)
    return [
        incident_to_view(
            row,
            sources.get(row["source_id"]),
            runs[row["run_id"]]["record_count"] if row["run_id"] in runs else 0,
            events_by_incident.get(row["id"], []),
        )
        for row in rows
    ]


@app.post("/api/incidents/{incident_id}/heal")
def heal(incident_id: str, payload: BrightDataCommand) -> dict[str, Any]:
    with db() as connection:
        incident = connection.execute("SELECT incidents.*, sources.collector_id FROM incidents JOIN sources ON sources.id = incidents.source_id WHERE incidents.id = ?", (incident_id,)).fetchone()
    if not incident:
        raise HTTPException(404, "Incident not found")
    if not incident["collector_id"]:
        raise HTTPException(409, "This source has no Bright Data Collector ID yet")
    failure = payload.failure_description or incident["diagnosis"]
    # This command intentionally uses an argument list; no user-provided text is passed to a shell.
    command = ["npx", "-p", "@brightdata/cli", "bdata", "scraper", "heal", incident["collector_id"], failure]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180)
    message = result.stdout.strip() or result.stderr.strip()
    stage = "heal" if result.returncode == 0 else "heal_failed"
    with db() as connection:
        connection.execute("INSERT INTO recovery_events VALUES (?, ?, ?, ?, ?)", (f"evt_{uuid.uuid4().hex[:10]}", incident_id, stage, message, now()))
        connection.execute("UPDATE incidents SET status = ? WHERE id = ?", ("healing" if result.returncode == 0 else "open", incident_id))
    if result.returncode:
        raise HTTPException(502, f"Bright Data heal command failed: {message}")
    return {"incident_id": incident_id, "collector_id": incident["collector_id"], "status": "healing", "output": message}


# --- Alerts ---------------------------------------------------------------


@app.post("/api/notifications/test")
def test_notifications() -> dict[str, Any]:
    """Send a test message to every configured alert channel."""
    if not notify.configured_channels():
        raise HTTPException(409, "No alert channels configured. Set SCRAPEGUARD_SLACK_WEBHOOK_URL and/or SCRAPEGUARD_DISCORD_WEBHOOK_URL.")
    return {"results": notify.deliver("👋 ScrapeGuard test alert: notifications are working.")}


# --- Scheduled runs -------------------------------------------------------
# Off by default for every source, because each run uses Bright Data credits.

SCHEDULER_POLL_SECONDS = int(os.getenv("SCRAPEGUARD_SCHEDULER_POLL_SECONDS", "60"))
MIN_INTERVAL_MINUTES = 60
SUGGESTED_INTERVAL_MINUTES = 360  # every 6 hours


class ScheduleUpdate(BaseModel):
    interval_minutes: int = Field(default=SUGGESTED_INTERVAL_MINUTES, ge=MIN_INTERVAL_MINUTES, le=7 * 24 * 60)


def schedule_view(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in ("source_id", "interval_minutes", "next_run_at", "last_run_at", "last_status", "last_error")}


@app.put("/api/sources/{source_id}/schedule")
def set_schedule(source_id: str, payload: ScheduleUpdate) -> dict[str, Any]:
    """Run this source's collector every `interval_minutes`. The first run is one interval from now."""
    source = source_or_404(source_id)
    if not source["collector_id"]:
        raise HTTPException(409, "Only sources with a Bright Data Collector ID can be scheduled")
    next_run_at = (datetime.now(UTC) + timedelta(minutes=payload.interval_minutes)).isoformat()
    with db() as connection:
        connection.execute(
            "INSERT INTO schedules (source_id, interval_minutes, next_run_at) VALUES (?, ?, ?) "
            "ON CONFLICT(source_id) DO UPDATE SET interval_minutes = excluded.interval_minutes, next_run_at = excluded.next_run_at",
            (source_id, payload.interval_minutes, next_run_at),
        )
        row = connection.execute("SELECT * FROM schedules WHERE source_id = ?", (source_id,)).fetchone()
    return schedule_view(row)


@app.delete("/api/sources/{source_id}/schedule", status_code=204)
def clear_schedule(source_id: str) -> None:
    source_or_404(source_id)
    with db() as connection:
        connection.execute("DELETE FROM schedules WHERE source_id = ?", (source_id,))


@app.get("/api/schedules")
def list_schedules() -> list[dict[str, Any]]:
    with db() as connection:
        rows = connection.execute("SELECT * FROM schedules ORDER BY next_run_at").fetchall()
    return [schedule_view(row) for row in rows]


def scheduler_tick(current: datetime | None = None) -> list[dict[str, Any]]:
    """Run every source whose schedule is due. Returns one summary per run attempted."""
    current = current or datetime.now(UTC)
    with db() as connection:
        due = connection.execute(
            "SELECT schedules.*, sources.name FROM schedules JOIN sources ON sources.id = schedules.source_id WHERE next_run_at <= ?",
            (current.isoformat(),),
        ).fetchall()
        # Book the next slot *before* running, so a failing collector is retried
        # at the next interval rather than every poll.
        for row in due:
            connection.execute(
                "UPDATE schedules SET next_run_at = ?, last_run_at = ? WHERE source_id = ?",
                ((current + timedelta(minutes=row["interval_minutes"])).isoformat(), current.isoformat(), row["source_id"]),
            )

    summaries = []
    for row in due:
        error = None
        try:
            status = collect(source_or_404(row["source_id"]))["status"]
        except HTTPException as exc:
            status, error = "failed", str(exc.detail)
        except Exception as exc:  # keep the scheduler alive whatever one collector does
            status, error = "failed", f"{exc.__class__.__name__}: {exc}"
        if error and row["last_status"] != "failed":  # alert once when runs start failing, not every time
            notify.notify(f"⚠️ ScrapeGuard scheduled run failed for {row['name']}: {error[:500]}")
        if error:
            log.warning("Scheduled run for %s failed: %s", row["source_id"], error)
        with db() as connection:
            connection.execute(
                "UPDATE schedules SET last_status = ?, last_error = ? WHERE source_id = ?", (status, error, row["source_id"])
            )
        summaries.append({"source_id": row["source_id"], "status": status, "error": error})
    return summaries


async def scheduler_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(scheduler_tick)
        except Exception:
            log.exception("Scheduler tick failed")
        await asyncio.sleep(SCHEDULER_POLL_SECONDS)


# --- Apify integration ----------------------------------------------------
# In Apify Console > Actor (or task) > Integrations > Webhook:
#   URL:     https://<your-scrapeguard>/api/integrations/apify?source=<source name>
#   Events:  ACTOR.RUN.SUCCEEDED (plus FAILED / TIMED_OUT / ABORTED for failure alerts)
#   Headers template: {"X-ScrapeGuard-Key": "<SCRAPEGUARD_API_KEY>"}
# Apify does not sign webhooks, so set SCRAPEGUARD_API_KEY before exposing this.
# ScrapeGuard then downloads the run's dataset with APIFY_TOKEN.

APIFY_API = "https://api.apify.com/v2"
APIFY_MAX_ITEMS = 50_000
APIFY_ID_PATTERN = re.compile(r"^[A-Za-z0-9]{5,40}$")
APIFY_FAILURE_EVENTS = {"ACTOR.RUN.FAILED", "ACTOR.RUN.TIMED_OUT", "ACTOR.RUN.ABORTED"}


def fetch_apify_items(dataset_id: str, token: str) -> list[dict[str, Any]]:
    url = f"{APIFY_API}/datasets/{dataset_id}/items?" + urllib.parse.urlencode({"clean": "true", "format": "json", "limit": APIFY_MAX_ITEMS})
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "ScrapeGuard-AI"})
    with urllib.request.urlopen(request, timeout=60) as response:
        items = json.loads(response.read())
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ValueError("Apify dataset did not return a list of objects")
    return items


@app.post("/api/integrations/apify")
def apify_webhook(source: str, event: dict[str, Any]) -> dict[str, Any]:
    event_type = event.get("eventType", "")
    run = event.get("resource") or {}
    source_id, created = find_or_create_source(source, None, None, None)

    if event_type in APIFY_FAILURE_EVENTS:
        notify.notify(f"⚠️ ScrapeGuard: Apify run {run.get('id', '?')} for {source} ended as {event_type.rsplit('.', 1)[-1]}.")
        return {"source_id": source_id, "status": "apify_run_failed", "event": event_type}
    if event_type == "TEST":  # Apify's "Test" button in the webhook settings
        return {"source_id": source_id, "status": "test_received", "event": event_type}
    if event_type != "ACTOR.RUN.SUCCEEDED":
        return {"source_id": source_id, "status": "ignored", "event": event_type}

    dataset_id = str(run.get("defaultDatasetId") or "")
    if not APIFY_ID_PATTERN.match(dataset_id):
        raise HTTPException(422, "Webhook payload has no valid resource.defaultDatasetId; keep {{resource}} in the payload template")
    token = os.getenv("APIFY_TOKEN", "").strip()
    if not token:
        raise HTTPException(409, "Set APIFY_TOKEN so ScrapeGuard can download the run's dataset")
    try:
        items = fetch_apify_items(dataset_id, token)
    except Exception as exc:
        raise HTTPException(502, f"Could not download Apify dataset {dataset_id}: {exc.__class__.__name__}") from exc
    result = ingest(source_id, IngestPayload(records=items, tool="apify"))
    return {"source_id": source_id, "source_created": created, "apify_run_id": run.get("id"), **result}


# --- Fix suggestions for any scraper --------------------------------------

JOB_COLUMNS = ("title", "company", "location", "description", "salary", "employment_type", "source_url")
KNOWN_VALUES_LIMIT = 500


def broken_fields(validation: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """Fields that fail the contract, or whose coverage collapsed compared with the last healthy run."""
    broken = [name for name, quality in validation.get("field_quality", {}).items() if quality < 90]
    usual = baseline.get("field_coverage", {})
    for name, current in validation.get("field_coverage", {}).items():
        if name not in broken and usual.get(name, 0) >= FIELD_BASELINE_MIN and current <= usual[name] - FIELD_DROP_POINTS:
            broken.append(name)
    return broken


@app.get("/api/incidents/{incident_id}/suggestions")
def incident_suggestions(incident_id: str) -> dict[str, Any]:
    """Suggest new selectors for the incident's broken fields, learned from the last healthy run.

    Needs page snapshots from a failing run (send `pages` when reporting) and an
    earlier healthy run whose listings overlap with the failing page.
    """
    with db() as connection:
        incident = connection.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if not incident:
            raise HTTPException(404, "Incident not found")
        failing = connection.execute(
            "SELECT runs.* FROM runs WHERE source_id = ? AND status = 'degraded' AND completed_at >= ? "
            "AND EXISTS (SELECT 1 FROM snapshots WHERE snapshots.run_id = runs.id) ORDER BY completed_at DESC LIMIT 1",
            (incident["source_id"], incident["created_at"]),
        ).fetchone()
        healthy = connection.execute(
            "SELECT * FROM runs WHERE source_id = ? AND status = 'healthy' AND completed_at < ? ORDER BY completed_at DESC LIMIT 1",
            (incident["source_id"], incident["created_at"]),
        ).fetchone()
        if not failing:
            return {"incident_id": incident_id, "suggestions": [], "unresolved": [],
                    "note": "No page snapshot from a failing run yet. Send `pages` with your report (the Scrapy pipeline does this automatically)."}
        if not healthy:
            return {"incident_id": incident_id, "run_id": failing["id"], "suggestions": [], "unresolved": [],
                    "note": "No earlier healthy run to learn correct values from."}
        fields = broken_fields(json.loads(failing["validation"]), json.loads(healthy["validation"]))
        pages = [row["html"] for row in connection.execute("SELECT html FROM snapshots WHERE run_id = ?", (failing["id"],))]
        known: dict[str, list[Any]] = {}
        for name in fields:
            if name in JOB_COLUMNS:
                rows = connection.execute(
                    f"SELECT DISTINCT {name} AS value FROM jobs WHERE run_id = ? AND {name} IS NOT NULL LIMIT ?",  # name is from a fixed allowlist
                    (healthy["id"], KNOWN_VALUES_LIMIT),
                ).fetchall()
                known[name] = [row["value"] for row in rows]
            else:
                rows = connection.execute("SELECT raw_record FROM jobs WHERE run_id = ? LIMIT ?", (healthy["id"], KNOWN_VALUES_LIMIT)).fetchall()
                known[name] = [json.loads(row["raw_record"]).get(name) for row in rows]

    found = suggest_selectors(pages, known)
    return {
        "incident_id": incident_id,
        "run_id": failing["id"],
        "learned_from_run_id": healthy["id"],
        "suggestions": [{"field": name, **found[name]} for name in fields if found.get(name)],
        "unresolved": [name for name in fields if not found.get(name)],
        "note": "Selectors use Scrapy/Parsel syntax. Check them before changing your scraper.",
    }


# --- System status for the dashboard -------------------------------------


@app.get("/api/system")
def system_status() -> dict[str, Any]:
    """What is configured on this server. Never returns secret values."""
    with db() as connection:
        schedules = connection.execute("SELECT COUNT(*) AS n FROM schedules").fetchone()["n"]
        sources = connection.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"]
    return {
        "version": app.version,
        "alerts": {name: name in notify.configured_channels() for name in notify.CHANNELS},
        "apiKeyRequired": bool(os.getenv("SCRAPEGUARD_API_KEY", "").strip()),
        "readsProtected": reads_protected(),
        "schedulerRunning": os.getenv("SCRAPEGUARD_SCHEDULER", "on").lower() != "off",
        "schedulerPollSeconds": SCHEDULER_POLL_SECONDS,
        "apifyConfigured": bool(os.getenv("APIFY_TOKEN", "").strip()),
        "sources": sources,
        "schedules": schedules,
    }
