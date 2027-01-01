"""
UTA (Utah Transit Authority) schedule parser.

Reads GTFS routes.txt, fetches each route page concurrently, scrapes PDF links,
and emits /output/uta_schedules.json conforming to schema v1.0.
"""

from __future__ import annotations

import csv
import json
import logging
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

try:
    from .security_utils import fetch_html, make_session, resolve_document_url
except ImportError:  # Direct script execution
    from security_utils import fetch_html, make_session, resolve_document_url

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
ROUTES_FILE = REPO_ROOT / "data" / "uta" / "routes.txt"
OUTPUT_FILE = REPO_ROOT / "output" / "uta_schedules.json"

BASE_URL = "https://www.rideuta.com"
ROUTE_INDEX_URL = f"{BASE_URL}/Rider-Tools/Schedules-and-Maps"
UTA_TIMEZONE = ZoneInfo("America/Denver")
MAX_WORKERS = 10
FETCH_ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 2

# Below this share of routes with a schedule PDF the site or its markup is broken: fail instead of publishing.
MIN_SCHEDULE_SHARE = 0.5

SESSION_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; BusTrack-Schedules/1.0; "
        "+https://github.com/bustrack/schedules)"
    )
}


# ---------------------------------------------------------------------------
# Grouping heuristic
# ---------------------------------------------------------------------------

def _vehicle_type_group(short_name: str) -> str:
    """Return a human-readable vehicle-type group label for a UTA route."""
    s = short_name.upper()

    if s == "750":
        return "Commuter Rail (FrontRunner)"

    # TRAX light rail: 701 (Blue), 703 (Red), 704 (Green), 720 (S-Line)
    if s in {"701", "703", "704", "720"}:
        return "Light Rail (TRAX)"

    # BRT / express identifiers used by UTA (colour-coded routes)
    if s.endswith("X") or s in {"50X", "603X", "830X"}:
        return "Bus Rapid Transit (BRT)"

    # Flex (on-demand) routes are prefixed with F
    if s.startswith("F"):
        return "Flex (On-Demand)"

    return "Bus"


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _make_session() -> requests.Session:
    return make_session(SESSION_HEADERS)


def _fetch_page(session: requests.Session, url: str) -> str | None:
    for attempt in range(1, FETCH_ATTEMPTS + 1):
        try:
            return fetch_html(session, url)
        except (requests.ConnectionError, requests.Timeout) as exc:
            # A slow answer must not publish the route without its PDF.
            log.warning("Attempt %d/%d failed for %s: %s", attempt, FETCH_ATTEMPTS, url, exc)
            if attempt < FETCH_ATTEMPTS:
                time.sleep(attempt * RETRY_PAUSE_SECONDS)
        except (requests.RequestException, ValueError, OSError) as exc:
            log.warning("Failed to fetch %s: %s", url, exc)
            return None
    return None


# ---------------------------------------------------------------------------
# PDF link extraction
# ---------------------------------------------------------------------------

_AGENCY_DOCUMENT_MARKERS = ("feeschedule", "fee-schedule", "fee_schedule", "fare", "/about-uta/")


def _is_agency_document(url: str, text: str) -> bool:
    """True for PDFs that belong to the agency, not to one route (fees, fares)."""
    haystack = f"{url.lower()} {text}"
    return any(marker in haystack for marker in _AGENCY_DOCUMENT_MARKERS) or "fee schedule" in text


def _effective_date(text: str, today: date) -> date | None:
    """Parse "Effective December 6". UTA omits the year, so take the occurrence closest to today."""
    match = re.search(r"effective\s+([a-z]+)\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?", text, re.I)
    if not match:
        return None
    month, day, year = match.groups()
    candidates = []
    for candidate_year in [int(year)] if year else [today.year - 1, today.year, today.year + 1]:
        try:
            candidates.append(datetime.strptime(f"{month[:3]} {day} {candidate_year}", "%b %d %Y").date())
        except ValueError:
            continue
    return min(candidates, key=lambda candidate: abs(candidate - today), default=None)


def _changed_schedule_in_effect(soup: BeautifulSoup, page_url: str, today: date) -> str | None:
    """
    Return the newest "New Schedule" PDF whose effective date has been reached.

    Around a service change UTA lists the old PDF in the page header and the new one in a
    `schedule-changes` block, and may leave the old one there for weeks after the change.
    """
    in_effect: list[tuple[date, str]] = []
    for block in soup.select(".schedule-changes"):
        effective = _effective_date(block.get_text(" ", strip=True), today)
        if effective is None or effective > today:
            continue
        for tag in block.find_all("a", href=True):
            url = resolve_document_url(page_url, tag["href"])
            if url and url.lower().endswith(".pdf") and not _is_agency_document(url, tag.get_text(" ", strip=True).lower()):
                in_effect.append((effective, url))
                break
    return max(in_effect, key=lambda item: item[0])[1] if in_effect else None


def _extract_pdf_links(html: str, page_url: str, today: date | None = None) -> tuple[str | None, str | None]:
    """
    Return (schedule_pdf_url, map_pdf_url) from a route page's HTML.

    Strategy:
      1. Find all <a href="*.pdf"> tags (case-insensitive).
      2. Classify by whether the href/text contains 'schedule' or 'map'.
      3. Fall back to first/second PDF if keywords are absent.
      4. A changed schedule that is already in effect replaces the header's schedule.
    """
    today = today or datetime.now(UTA_TIMEZONE).date()
    soup = BeautifulSoup(html, "lxml")
    schedule_url: str | None = None
    map_url: str | None = None

    pdf_links: list[tuple[str, str]] = []  # (absolute_url, anchor_text)
    for tag in soup.find_all("a", href=True):
        href: str = tag["href"]
        if not href.lower().endswith(".pdf"):
            continue
        absolute = resolve_document_url(page_url, href)
        if absolute:
            pdf_links.append((absolute, tag.get_text(" ", strip=True).lower()))

    # Agency-wide documents (the fee schedule, fare tables) are linked from every route page.
    # "FeeSchedule" also contains "schedule", and the positional fallback made it every route's map.
    pdf_links = [(url, text) for url, text in pdf_links if not _is_agency_document(url, text)]

    for url, text in pdf_links:
        url_lower = url.lower()
        if schedule_url is None and ("schedule" in url_lower or "schedule" in text):
            schedule_url = url
        elif map_url is None and ("map" in url_lower or "map" in text):
            map_url = url

    # Fallback: assign positionally when keyword matching yields nothing
    if schedule_url is None and pdf_links:
        schedule_url = pdf_links[0][0]
    if map_url is None and len(pdf_links) > 1:
        map_url = pdf_links[1][0]

    schedule_url = _changed_schedule_in_effect(soup, page_url, today) or schedule_url

    return schedule_url, map_url


def _parse_route_index(html: str) -> dict[str, str]:
    """Map route short names to their page URL, from UTA's "Schedules & Maps" overview."""
    pages: dict[str, str] = {}
    for row in BeautifulSoup(html, "lxml").select(".js-route[data-route]"):
        link = row.select_one("a.schd-link[href]")
        url = resolve_document_url(ROUTE_INDEX_URL, link["href"]) if link else None
        if url:
            pages.setdefault(row["data-route"].strip().upper(), url)
    return pages


# ---------------------------------------------------------------------------
# Per-route processing (runs in thread pool)
# ---------------------------------------------------------------------------

def _process_route(
    session: requests.Session,
    route: dict[str, str],
    route_index: dict[str, str],
) -> tuple[str, dict]:
    route_id = route["route_id"]
    url = route.get("route_url", "").strip()

    entry: dict = {
        "route_short_name": route.get("route_short_name", "").strip(),
        "route_long_name": route.get("route_long_name", "").strip(),
        "route_color": route.get("route_color", "").strip() or None,
        "schedule_pdf_url": None,
        "map_pdf_url": None,
    }

    # GTFS route_url goes stale when UTA renames a page (the old one then serves a "404" page with
    # status 200), so fall back to the page the overview links for this route.
    for page_url in dict.fromkeys([url, route_index.get(entry["route_short_name"].upper(), "")]):
        if not page_url:
            continue
        html = _fetch_page(session, page_url)
        if html is None:
            continue
        entry["schedule_pdf_url"], entry["map_pdf_url"] = _extract_pdf_links(html, page_url)
        if entry["schedule_pdf_url"]:
            break

    log.info(
        "route_id=%-6s short=%-5s  schedule=%s  map=%s",
        route_id,
        entry["route_short_name"],
        "✓" if entry["schedule_pdf_url"] else "✗",
        "✓" if entry["map_pdf_url"] else "✗",
    )
    return route_id, entry


# ---------------------------------------------------------------------------
# Groupings
# ---------------------------------------------------------------------------

def build_groupings(
    routes_meta: dict[str, dict[str, str]],
) -> dict[str, list[dict]]:
    """Produce the groupings block keyed by 'vehicle_type'."""
    bucket: dict[str, list[str]] = defaultdict(list)
    for route_id, meta in routes_meta.items():
        group = _vehicle_type_group(meta["route_short_name"])
        bucket[group].append(route_id)

    vehicle_type_order = [
        "Commuter Rail (FrontRunner)",
        "Light Rail (TRAX)",
        "Bus Rapid Transit (BRT)",
        "Flex (On-Demand)",
        "Bus",
    ]

    groups: list[dict] = []
    for label in vehicle_type_order:
        if label not in bucket:
            continue
        groups.append(
            {
                "group_id": label.lower()
                .replace(" ", "_")
                .replace("(", "")
                .replace(")", "")
                .replace("/", "_"),
                "name": label,
                "route_ids": sorted(bucket[label]),
            }
        )

    return {"vehicle_type": groups}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    if not ROUTES_FILE.exists():
        log.error("routes.txt not found at %s", ROUTES_FILE)
        sys.exit(1)

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)

    with ROUTES_FILE.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        all_routes = list(reader)

    log.info("Loaded %d routes from %s", len(all_routes), ROUTES_FILE)

    routes_result: dict[str, dict] = {}
    routes_meta: dict[str, dict[str, str]] = {r["route_id"]: r for r in all_routes}

    session = _make_session()

    index_html = _fetch_page(session, ROUTE_INDEX_URL)
    route_index = _parse_route_index(index_html) if index_html else {}
    log.info("Route overview lists %d pages", len(route_index))

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {
            pool.submit(_process_route, session, r, route_index): r["route_id"]
            for r in all_routes
        }
        for future in as_completed(futures):
            route_id, entry = future.result()
            routes_result[route_id] = entry

    with_schedule = sum(1 for entry in routes_result.values() if entry["schedule_pdf_url"])
    if with_schedule < len(routes_result) * MIN_SCHEDULE_SHARE:
        log.error("Only %d of %d routes have a schedule PDF, refusing to publish", with_schedule, len(routes_result))
        sys.exit(1)

    output = {
        "agency_id": "UTA",
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "routes": routes_result,
        "groupings": build_groupings(routes_meta),
    }

    with OUTPUT_FILE.open("w", encoding="utf-8") as fh:
        json.dump(output, fh, indent=2, ensure_ascii=False)

    log.info("Wrote %s (%d routes)", OUTPUT_FILE, len(routes_result))


if __name__ == "__main__":
    main()
