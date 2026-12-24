"""Plays the ScrapeGuard demo story step by step, for recording a video.

Needs: the ScrapeGuard backend running (docker compose up, or uvicorn), and
`pip install scrapy scrapeguard`. Then, from the repo root:

    python examples/integrations/demo_video.py

It serves the bundled demo job board itself, runs a real Scrapy spider against
it, and waits for Enter before each scene so you can talk while recording.
Use --no-pause to run straight through (for a rehearsal).

Scenes:
  1. Two normal crawls                          -> healthy
  2. The site is redesigned (one CSS class renamed)
     Scrapy: "finished, 24 items"                 -> ScrapeGuard: degraded + alert
  3. ScrapeGuard's suggested fix
  4. Crawl again with the suggested selectors   -> healthy, incident resolved
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPIDER = HERE / "scrapy_jobs_spider.py"
SITE_DIR = HERE / "demo_site"
SITE_PORT = 8081

API = os.getenv("SCRAPEGUARD_URL", "http://localhost:8000").rstrip("/")
KEY = os.getenv("SCRAPEGUARD_API_KEY", "")
SOURCE = os.getenv("SCRAPEGUARD_SOURCE", "demo-jobs-board")

BOLD, DIM, GREEN, RED, CYAN, YELLOW, END = "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[36m", "\033[33m", "\033[0m"
if os.name == "nt":
    os.system("")  # turn on colours in the Windows terminal
PAUSE = True


def api(path: str) -> object:
    request = urllib.request.Request(API + path, headers={"X-ScrapeGuard-Key": KEY} if KEY else {})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read())


def scene(number: int, title: str, say: str) -> None:
    print(f"\n{CYAN}{BOLD}{'=' * 64}\n  Scene {number}: {title}\n{'=' * 64}{END}")
    print(f"{DIM}  Say: {say}{END}")
    if PAUSE:
        input(f"{DIM}  [press Enter to run]{END}")


def crawl(page: str, selectors: dict | None = None) -> None:
    command = [sys.executable, str(SPIDER), f"http://localhost:{SITE_PORT}/{page}"]
    if selectors:
        command += ["--selectors", json.dumps(selectors)]
    shown = f"scrapy crawl  ->  {page}" + ("  (with the suggested selectors)" if selectors else "")
    print(f"\n  {BOLD}$ {shown}{END}")
    output = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "SCRAPY_LOG_LEVEL": "INFO"}).stderr
    items = re.search(r"'item_scraped_count': (\d+)", output)
    finish = re.search(r"'finish_reason': '(\w+)'", output)
    verdict = re.search(r"ScrapeGuard: (.*)", output)
    print(f"  Scrapy says:      {GREEN}{finish.group(1) if finish else '?'}, {items.group(1) if items else 0} items{END}")
    if verdict:
        text = verdict.group(1).replace(f"{SOURCE} ", "", 1)
        colour = GREEN if text.startswith("healthy") else RED
        print(f"  ScrapeGuard says: {colour}{text}{END}")
    else:
        print(f"  {YELLOW}ScrapeGuard didn't answer. Is the backend running at {API}?{END}")


def serve_demo_site() -> None:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(SITE_DIR))
    http.server.SimpleHTTPRequestHandler.log_message = lambda *_: None  # keep the screen clean
    server = http.server.ThreadingHTTPServer(("127.0.0.1", SITE_PORT), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main() -> None:
    global PAUSE
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-pause", action="store_true", help="run straight through without waiting for Enter")
    PAUSE = not parser.parse_args().no_pause

    try:
        api("/api/health")
    except (urllib.error.URLError, OSError):
        sys.exit(f"ScrapeGuard isn't reachable at {API}. Start it first: docker compose up  (or uvicorn backend.app.main:app --port 8000)")
    try:
        import scrapeguard, scrapy  # noqa: F401
    except ImportError:
        sys.exit("Install the scraper side first: pip install scrapy scrapeguard")
    if any(s.get("name") == SOURCE for s in api("/api/sources")):
        print(f"{YELLOW}Note: '{SOURCE}' already has runs from an earlier rehearsal. For a clean video, reset the data first"
              f" (see examples/integrations/README.md), or run with SCRAPEGUARD_SOURCE=demo-jobs-2.{END}")
    serve_demo_site()

    scene(1, "A normal day", "This is a normal Scrapy spider. Two settings lines switch ScrapeGuard on. Let's crawl a job board twice.")
    crawl("index.html")
    crawl("index.html")

    scene(2, "The website changes", "Now the site gets redesigned. One CSS class is renamed. Watch what Scrapy reports.")
    crawl("redesigned.html")
    print(f"\n  {DIM}Scrapy reported success. ScrapeGuard caught the wrong data and opened an incident (plus a Slack/Discord alert, if set up).{END}")

    incidents = [i for i in api("/api/incidents") if i["status"] != "resolved" and i["source"] == SOURCE]
    if not incidents:
        sys.exit("No open incident was found, so there is nothing to fix. Reset the data and try again.")
    incident = incidents[0]

    scene(3, "The fix", "ScrapeGuard remembers the values from the last good run and finds where they moved on the new page.")
    found = api(f"/api/incidents/{incident['id']}/suggestions")
    for s in found["suggestions"]:
        print(f"  {BOLD}{s['field']:<9}{END} ->  {CYAN}{s['selector']:<40}{END} "
              f"{s['elements_matching_known_values']}/{s['elements_with_selector']} matched, {s['confidence']} confidence")
    print(f"\n  {DIM}Also on the dashboard: Self-Healing page, incident {incident['id']}{END}")

    scene(4, "Apply it", "Let's give the spider the suggested selectors and crawl the redesigned site again.")
    crawl("redesigned.html", {s["field"]: s["selector"] for s in found["suggestions"]})
    status = next(i for i in api("/api/incidents") if i["id"] == incident["id"])["status"]
    print(f"\n  Incident {incident['id']}: {GREEN if status == 'resolved' else RED}{status}{END}")
    print(f"\n{BOLD}  pip install scrapeguard  ·  github.com/Nagarajdevanagvi/scrapeguard-ai{END}\n")


if __name__ == "__main__":
    main()
