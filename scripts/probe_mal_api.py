"""Read-only contract check of the MyAnimeList API v2. Writes no files.

Usage (needs MAL_CLIENT_ID in the environment):
  python scripts/probe_mal_api.py --season 2024 winter

Reports title count, paging, field coverage, value formats, and any label that is not in the
catalog, for one season (with nsfw=true and nsfw=false) and for the upcoming ranking.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "data" / "processed" / "anime_metadata.parquet"
BASE_URL = "https://api.myanimelist.net/v2/"
PAGE_LIMIT = 500
MAX_PAGES = 20
LABEL_COLUMNS = ("genres", "themes", "demographics")
SEASONS = ("winter", "spring", "summer", "fall")
FIELDS = (
    "id", "title", "main_picture", "alternative_titles", "start_date", "end_date", "synopsis",
    "mean", "rank", "popularity", "num_list_users", "num_scoring_users", "nsfw", "media_type",
    "status", "genres", "num_episodes", "start_season", "source", "rating", "studios",
)
DATE_FORMATS = {
    r"\d{4}-\d{2}-\d{2}": "YYYY-MM-DD",
    r"\d{4}-\d{2}": "YYYY-MM",
    r"\d{4}": "YYYY",
}


class ProbeError(RuntimeError):
    """A failure whose message is safe to print."""


class MalProbe:
    def __init__(self, client_id: str, *, transport: httpx.BaseTransport | None = None, delay: float = 1.0):
        self._client_id = client_id
        self._delay = delay
        self.rate_headers: dict[str, str] = {}
        # Redirects stay off so the client ID header is never forwarded to another host.
        self._client = httpx.Client(
            base_url=BASE_URL,
            headers={"X-MAL-CLIENT-ID": client_id},
            timeout=30,
            transport=transport,
            follow_redirects=False,
        )

    def close(self) -> None:
        self._client.close()

    def _get(self, url: str, params: dict[str, Any] | None) -> dict[str, Any]:
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise ProbeError(f"Request failed: {type(exc).__name__}") from None
        for name, value in response.headers.items():
            if "ratelimit" in name.lower().replace("-", "") or name.lower() == "retry-after":
                self.rate_headers[name] = value
        if response.status_code != 200:
            body = " ".join(response.text.split())[:200].replace(self._client_id, "[client ID]")
            raise ProbeError(f"HTTP {response.status_code} for {response.url.path}: {body}")
        try:
            return response.json()
        except ValueError:
            raise ProbeError(f"Response for {response.url.path} is not JSON") from None

    def list_all(self, path: str, **params: Any) -> tuple[list[dict[str, Any]], list[int]]:
        """Return every title of a listing and the size of each page."""
        nodes: list[dict[str, Any]] = []
        sizes: list[int] = []
        url = path
        query: dict[str, Any] | None = {"limit": PAGE_LIMIT, "fields": ",".join(FIELDS), **params}
        while True:
            if len(sizes) == MAX_PAGES:
                raise ProbeError(f"{path} has more than {MAX_PAGES} pages; stopped")
            payload = self._get(url, query)
            page = [item["node"] for item in payload.get("data", [])]
            nodes.extend(page)
            sizes.append(len(page))
            time.sleep(self._delay)
            next_url = (payload.get("paging") or {}).get("next")
            if not next_url:
                return nodes, sizes
            if not next_url.startswith(BASE_URL):
                raise ProbeError("The next-page link points outside the MAL API; stopped")
            url, query = next_url, None


def value_state(node: dict[str, Any], field: str) -> str:
    if field not in node:
        return "absent"
    value = node[field]
    if value is None:
        return "null"
    if isinstance(value, str) and not value.strip():
        return "empty"
    if isinstance(value, (list, dict)) and not value:
        return "empty"
    return "present"


def date_format(node: dict[str, Any], field: str) -> str:
    state = value_state(node, field)
    if state != "present":
        return state
    for pattern, name in DATE_FORMATS.items():
        if re.fullmatch(pattern, str(node[field])):
            return name
    return "other"


def start_season_split(nodes: list[dict[str, Any]], year: int, season: str) -> Counter[str]:
    result: Counter[str] = Counter()
    for node in nodes:
        start = node.get("start_season")
        if not start:
            result["no start_season"] += 1
        elif (start.get("year"), start.get("season")) == (year, season):
            result["starts this season"] += 1
        else:
            result["starts in another season"] += 1
    return result


def unmapped_labels(nodes: list[dict[str, Any]], known: set[str]) -> dict[str, str]:
    """Map each label missing from the catalog to an example title."""
    result: dict[str, str] = {}
    for node in nodes:
        for genre in node.get("genres") or []:
            if genre["name"] not in known:
                result.setdefault(genre["name"], node["title"])
    return result


def catalog_labels(path: Path = CATALOG_PATH) -> set[str]:
    catalog = pd.read_parquet(path, columns=list(LABEL_COLUMNS))
    return {label for column in LABEL_COLUMNS for row in catalog[column] if row is not None for label in row}


def _counts(values: Iterable[Any]) -> str:
    return ", ".join(f"{value}: {count}" for value, count in Counter(values).most_common()) or "none"


def report_listing(nodes: list[dict[str, Any]], sizes: list[int], known: set[str]) -> None:
    print(f"Titles: {len(nodes)} ({len({n['id'] for n in nodes})} unique) in {len(sizes)} page(s): {sizes}")
    print("Field coverage:")
    for field in FIELDS:
        print(f"  {field:<20} {_counts(value_state(n, field) for n in nodes)}")
    for field in ("start_date", "end_date"):
        print(f"{field} formats: {_counts(date_format(n, field) for n in nodes)}")
    for field in ("media_type", "status", "source", "rating", "nsfw"):
        print(f"{field} values: {_counts(n.get(field) for n in nodes)}")
    labels = Counter(g["name"] for n in nodes for g in n.get("genres") or [])
    print(f"Labels ({len(labels)}): {_counts(labels.elements())}")
    unmapped = unmapped_labels(nodes, known)
    print(f"Labels not in the catalog: {len(unmapped)}")
    for label, title in sorted(unmapped.items()):
        print(f"  {label} (example: {title})")


def run(probe: MalProbe, year: int, season: str, known: set[str]) -> None:
    path = f"anime/season/{year}/{season}"
    nodes, sizes = probe.list_all(path, nsfw="true")
    print(f"== {season} {year}, nsfw=true ==")
    report_listing(nodes, sizes, known)
    print(f"Start season: {_counts(start_season_split(nodes, year, season).elements())}")

    default_nodes, _ = probe.list_all(path)
    safe_nodes, _ = probe.list_all(path, nsfw="false")
    safe_ids = {n["id"] for n in safe_nodes}
    hidden = [n for n in nodes if n["id"] not in safe_ids]
    print("\n== nsfw parameter ==")
    print(f"Titles: true {len(nodes)}, false {len(safe_nodes)}, omitted {len(default_nodes)}")
    print(f"Hidden by nsfw=false, by nsfw value: {_counts(n.get('nsfw') for n in hidden)}")
    print(f"Hidden by nsfw=false, by rating: {_counts(n.get('rating') for n in hidden)}")

    upcoming, sizes = probe.list_all("anime/ranking", ranking_type="upcoming", nsfw="true")
    print("\n== Upcoming ranking, nsfw=true ==")
    report_listing(upcoming, sizes, known)
    undated = [n for n in upcoming if value_state(n, "start_date") != "present"]
    print(f"Upcoming titles with no start date: {len(undated)}")
    for node in undated[:3]:
        print(f"  {node['title']}")

    print(f"\nRate-limit headers seen: {probe.rate_headers or 'none'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only contract check of the MyAnimeList API v2")
    parser.add_argument("--season", nargs=2, metavar=("YEAR", "SEASON"), default=("2024", "winter"))
    args = parser.parse_args(argv)
    year, season = args.season[0], args.season[1].lower()
    if not year.isdigit() or season not in SEASONS:
        parser.error(f"--season takes a year and one of: {', '.join(SEASONS)}")

    client_id = os.environ.get("MAL_CLIENT_ID", "").strip()
    if not client_id:
        print(
            "MAL_CLIENT_ID is not set. Register an app at https://myanimelist.net/apiconfig "
            "and set the variable in this shell.",
            file=sys.stderr,
        )
        return 2
    if not client_id.isascii() or not client_id.isprintable():
        print("MAL_CLIENT_ID contains characters that cannot be sent in a header.", file=sys.stderr)
        return 2

    # Titles are often Japanese, which a cp1252 Windows console cannot print.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    probe = MalProbe(client_id)
    try:
        run(probe, int(year), season, catalog_labels())
    except ProbeError as exc:
        print(f"Probe stopped: {exc}", file=sys.stderr)
        return 1
    finally:
        probe.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
