"""Tiny HTTP client for ScrapeGuard. Standard library only."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

log = logging.getLogger("scrapeguard")

DEFAULT_URL = "http://localhost:8000"

# (url, body bytes, headers, timeout) -> (status code, response bytes). Swappable for tests.
Transport = Callable[[str, bytes, "dict[str, str]", float], "tuple[int, bytes]"]


MAX_PAGES = 3
MAX_PAGE_CHARS = 1_900_000


def to_page(page: Any) -> dict[str, Any]:
    if isinstance(page, str):
        url, html = None, page
    elif isinstance(page, Mapping):
        url, html = page.get("url"), page.get("html", "")
    else:
        url, html = page
    return {"url": url, "html": str(html)[:MAX_PAGE_CHARS]}


class ScrapeGuardError(Exception):
    """Raised only when the client was created with raise_on_error=True."""


@dataclass
class Report:
    """What ScrapeGuard concluded about one batch of records."""

    source_id: str
    run_id: str
    status: str  # "healthy" or "degraded"
    health_score: float
    record_count: int
    issues: list[str] = field(default_factory=list)
    incident_id: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def passed(self) -> bool:
        return self.status == "healthy"


def urllib_transport(url: str, body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def to_plain(record: Any) -> dict[str, Any]:
    """Accept dicts, Scrapy items, dataclasses or anything with keys()/__dict__."""
    if isinstance(record, Mapping):
        return dict(record)
    if hasattr(record, "keys"):
        return {key: record[key] for key in record.keys()}
    if hasattr(record, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(record)
    if hasattr(record, "__dict__"):
        return dict(vars(record))
    raise TypeError(f"Cannot send record of type {type(record).__name__}; use dicts")


class ScrapeGuard:
    """Client for a ScrapeGuard server.

    By default, a problem reaching ScrapeGuard is logged and `report()` returns
    None, so monitoring can never crash your scraper. Pass raise_on_error=True
    if you would rather fail loudly.
    """

    def __init__(
        self,
        url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        timeout: float = 30,
        raise_on_error: bool = False,
        transport: Transport = urllib_transport,
    ) -> None:
        self.url = (url or os.getenv("SCRAPEGUARD_URL") or DEFAULT_URL).rstrip("/")
        self.api_key = api_key or os.getenv("SCRAPEGUARD_API_KEY") or None
        self.timeout = timeout
        self.raise_on_error = raise_on_error
        self.transport = transport

    def report(
        self,
        source: str,
        records: Iterable[Any],
        *,
        tool: str = "python",
        target_url: Optional[str] = None,
        required_fields: Optional[list[str]] = None,
        min_records: Optional[int] = None,
        pages: Optional[Iterable[Any]] = None,
    ) -> Optional[Report]:
        """Send one run's records. The source is created on first use.

        pages: optional HTML of up to 3 pages the scraper fetched, as strings,
        (url, html) tuples or {"url", "html"} dicts. If a field breaks later,
        ScrapeGuard uses them to suggest a new selector.
        """
        body: dict[str, Any] = {"source": source, "records": [to_plain(r) for r in records], "tool": tool}
        if target_url:
            body["target_url"] = target_url
        if required_fields:
            body["required_fields"] = list(required_fields)
        if min_records:
            body["min_records"] = int(min_records)
        if pages:
            body["pages"] = [to_page(page) for page in list(pages)[:MAX_PAGES]]

        headers = {"Content-Type": "application/json", "User-Agent": "scrapeguard-python/0.2.0"}
        if self.api_key:
            headers["X-ScrapeGuard-Key"] = self.api_key
        try:
            status, raw = self.transport(
                f"{self.url}/api/ingest", json.dumps(body, default=str).encode(), headers, self.timeout
            )
            payload = json.loads(raw or b"{}")
            if status >= 400:
                detail = payload.get("detail") if isinstance(payload, dict) else payload
                raise ScrapeGuardError(f"ScrapeGuard returned HTTP {status}: {detail}")
        except Exception as error:
            if self.raise_on_error:
                raise error if isinstance(error, ScrapeGuardError) else ScrapeGuardError(str(error)) from error
            log.warning("Could not report %d records for %r to ScrapeGuard: %s", len(body["records"]), source, error)
            return None

        validation = payload.get("validation", {})
        result = Report(
            source_id=payload.get("source_id", ""),
            run_id=payload.get("run_id", ""),
            status=payload.get("status", "unknown"),
            health_score=validation.get("health_score", 0.0),
            record_count=validation.get("record_count", 0),
            issues=list(validation.get("issues", [])),
            incident_id=(payload.get("incident") or {}).get("id"),
            raw=payload,
        )
        if result.passed:
            log.info("ScrapeGuard: %s healthy (%d records, health %s)", source, result.record_count, result.health_score)
        else:
            log.warning("ScrapeGuard: %s degraded: %s", source, " ".join(result.issues))
        return result


_default: Optional[ScrapeGuard] = None


def report(source: str, records: Iterable[Any], **options: Any) -> Optional[Report]:
    """Send records with a client configured from SCRAPEGUARD_URL / SCRAPEGUARD_API_KEY."""
    global _default
    if _default is None:
        _default = ScrapeGuard()
    return _default.report(source, records, **options)
