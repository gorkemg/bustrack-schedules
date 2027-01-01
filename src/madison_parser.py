"""
Metro Transit (City of Madison) schedule parser.

Reads GTFS routes.txt, finds every route page through the "Routes & Schedules" overview, takes the
"Print Schedule" PDF from each page, and emits output/madison_schedules.json conforming to schema v1.0.
"""

from __future__ import annotations

import csv
import json
import logging
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup

try:
    from .security_utils import make_session, resolve_document_url
    from .uta_parser import _fetch_page
except ImportError:  # Direct script execution
    from security_utils import make_session, resolve_document_url
    from uta_parser import _fetch_page

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
ROUTES_FILE = REPO_ROOT / "data" / "madison" / "routes.txt"
OUTPUT_FILE = REPO_ROOT / "output" / "madison_schedules.json"

ROUTE_INDEX_URL = "https://www.cityofmadison.com/metro/routes-schedules"
MAX_WORKERS = 5

# Below this share of routes with a schedule PDF the site or its markup is broken: fail instead of publishing.
# The five school "Extras" routes never have one.
MIN_SCHEDULE_SHARE = 0.5

SESSION_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; BusTrack-Schedules/1.0; "
        "+https://github.com/bustrack/schedules)"
    )
}

# CSS class of the overview's route icon -> section header used on the website, in display order.
SERVICE_TYPES = {
    "route-rapid-route": "Rapid Route",
    "route-local-route": "Local Routes",
    "route-peak-only": "Peak-only",
    "route-uw-service": "UW Service",
    "route-supplemental-service": "Supplemental Service",
}
OTHER = "Other"


def parse_route_index(html: str) -> dict[str, dict[str, str]]:
    """Map route short names to page URL, name and service type."""
    routes: dict[str, dict[str, str]] = {}
    for item in BeautifulSoup(html, "lxml").select("li.list-icon-item"):
        badge, link = item.select_one(".button--route"), item.select_one("a.heading[href]")
        url = resolve_document_url(ROUTE_INDEX_URL, link["href"]) if badge and link else None
        if not url:
            continue
        classes = item.select_one(".list-icon-icon")["class"]
        routes.setdefault(badge.get_text(strip=True).upper(), {
            "url": url,
            "name": " – ".join(part.strip() for part in link.get_text(" ", strip=True).split("//")),
            "service_type": next((SERVICE_TYPES[name] for name in classes if name in SERVICE_TYPES), OTHER),
        })
    return routes


def extract_schedule_url(html: str, page_url: str) -> str | None:
    """Return the "Print Schedule" PDF; "How To Read Schedules" is linked from every page and is not one."""
    for link in BeautifulSoup(html, "lxml").select(".schedules-print a[href]"):
        url = resolve_document_url(page_url, link["href"])
        if url and url.lower().split("?")[0].endswith(".pdf"):
            return url
    return None


def service_type(route: dict[str, str], index: dict[str, dict[str, str]]) -> str:
    listed = index.get(route["route_short_name"].strip().upper())
    if listed:
        return listed["service_type"]
    # GTFS bundles the school trips as "Gammon Extras" etc.; the website lists them under 6xx numbers.
    return SERVICE_TYPES["route-supplemental-service"] if route["route_long_name"].strip().endswith("Extras") else OTHER


def build_manifest(routes: list[dict[str, str]], index: dict[str, dict[str, str]], schedules: dict[str, str | None]) -> dict:
    entries: dict[str, dict] = {}
    buckets: dict[str, list[str]] = defaultdict(list)
    for route in routes:
        route_id, short_name = route["route_id"], route["route_short_name"].strip()
        entries[route_id] = {
            "route_short_name": short_name,
            "route_long_name": index.get(short_name.upper(), {}).get("name") or route["route_long_name"].strip(),
            "route_color": route.get("route_color", "").strip() or None,
            "schedule_pdf_url": schedules.get(route_id),
            "map_pdf_url": None,
        }
        buckets[service_type(route, index)].append(route_id)
    return {
        "agency_id": "MADISON",
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "routes": entries,
        "groupings": {
            "service_type": [
                {"group_id": name.lower().replace(" ", "_"), "name": name, "route_ids": sorted(buckets[name])}
                for name in [*SERVICE_TYPES.values(), OTHER] if name in buckets
            ]
        },
    }


def main() -> None:
    with ROUTES_FILE.open(newline="", encoding="utf-8-sig") as fh:
        routes = list(csv.DictReader(fh))
    log.info("Loaded %d routes from %s", len(routes), ROUTES_FILE)

    session = make_session(SESSION_HEADERS)
    index_html = _fetch_page(session, ROUTE_INDEX_URL)
    index = parse_route_index(index_html) if index_html else {}
    log.info("Route overview lists %d pages", len(index))

    def schedule(route: dict[str, str]) -> tuple[str, str | None]:
        page = index.get(route["route_short_name"].strip().upper())
        html = _fetch_page(session, page["url"]) if page else None
        return route["route_id"], extract_schedule_url(html, page["url"]) if html else None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        schedules = dict(pool.map(schedule, routes))

    missing = [route["route_short_name"] for route in routes if not schedules[route["route_id"]]]
    log.info("%d of %d routes have a schedule PDF, none for: %s", len(routes) - len(missing), len(routes), ", ".join(missing))
    if len(routes) - len(missing) < len(routes) * MIN_SCHEDULE_SHARE:
        log.error("Too few schedule PDFs, refusing to publish")
        sys.exit(1)

    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_FILE.write_text(json.dumps(build_manifest(routes, index, schedules), indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("Wrote %s (%d routes)", OUTPUT_FILE, len(routes))


if __name__ == "__main__":
    main()
