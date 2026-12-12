"""Send scraper results to ScrapeGuard AI.

    from scrapeguard import report
    report("naukri-jobs", records)

ScrapeGuard checks the records against the source's data contract and its
recent history, opens an incident (and alerts) when something looks wrong,
and resolves it automatically once a later run is healthy again.
"""

from __future__ import annotations

from scrapeguard.client import Report, ScrapeGuard, ScrapeGuardError, report

__all__ = ["Report", "ScrapeGuard", "ScrapeGuardError", "report"]
__version__ = "0.1.0"
