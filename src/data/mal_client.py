"""Read-only client for the MyAnimeList (MAL) API v2: season and ranking listings, and single titles.

A listing is returned whole or not at all: any failed, malformed or missing page raises, so a
caller never mistakes a partial response for a short one. Error text never holds the client ID.
"""
from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

BASE_URL = "https://api.myanimelist.net/v2/"
CLIENT_ID_ENV = "MAL_CLIENT_ID"
SEASONS = ("winter", "spring", "summer", "fall")
FIELDS = (
    "id", "title", "main_picture", "alternative_titles", "start_date", "end_date", "synopsis",
    "mean", "rank", "popularity", "num_list_users", "nsfw", "media_type", "status", "genres",
    "num_episodes", "start_season", "source", "rating", "studios",
)
PAGE_LIMIT = 500
MAX_PAGES = 100
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_WAIT_SECONDS = 300.0


class MalApiError(RuntimeError):
    """A request that failed. The message is safe to print."""


class MalAccessError(MalApiError):
    """The client ID is missing or was refused."""


class MalNotFoundError(MalApiError):
    """The API has nothing at this address."""


class MalClient:
    def __init__(
        self,
        client_id: str,
        *,
        delay: float = 1.0,
        max_attempts: int = 5,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        client_id = client_id.strip()
        if not client_id:
            raise MalAccessError(
                f"{CLIENT_ID_ENV} is not set. Register an app at https://myanimelist.net/apiconfig"
            )
        if not client_id.isascii() or not client_id.isprintable():
            raise MalAccessError(f"{CLIENT_ID_ENV} contains characters that cannot be sent in a header")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._client_id = client_id
        self._delay = delay
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._started = False
        # Redirects stay off so the client ID header is never forwarded to another host.
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"X-MAL-CLIENT-ID": client_id},
            timeout=30,
            transport=transport,
            follow_redirects=False,
        )

    @classmethod
    def from_env(cls, **kwargs: Any) -> MalClient:
        return cls(os.environ.get(CLIENT_ID_ENV, ""), **kwargs)

    def __enter__(self) -> MalClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def season(self, year: int, season: str) -> list[dict[str, Any]]:
        """Every title listed for a season, including shows continuing from an earlier one.

        MAL answers 404 (``MalNotFoundError``) for a future season that has no titles yet.
        """
        season = season.lower()
        if season not in SEASONS:
            raise ValueError(f"season must be one of: {', '.join(SEASONS)}")
        return self._list_all(f"anime/season/{int(year)}/{season}")

    def ranking(self, ranking_type: str) -> list[dict[str, Any]]:
        """Every title in a ranking, such as "upcoming"."""
        return self._list_all("anime/ranking", ranking_type=ranking_type)

    def anime(self, anime_id: int) -> dict[str, Any]:
        """One title by its MAL ID. A 404 (``MalNotFoundError``) means MAL no longer has it."""
        path = f"anime/{int(anime_id)}"
        node = self._get(path, {"fields": ",".join(FIELDS)})
        if not isinstance(node, dict) or node.get("id") != int(anime_id):
            raise MalApiError(f"Response for {path} does not have the expected shape")
        return node

    def _list_all(self, path: str, **params: Any) -> list[dict[str, Any]]:
        # nsfw=true is needed for completeness: the default also hides titles that are not Rx.
        query: dict[str, Any] | None = {
            "limit": PAGE_LIMIT, "fields": ",".join(FIELDS), "nsfw": "true", **params,
        }
        url = path
        titles: dict[int, dict[str, Any]] = {}
        for _ in range(MAX_PAGES):
            payload = self._get(url, query)
            try:
                for item in payload["data"]:
                    # Offsets can shift between pages, which repeats a title.
                    titles.setdefault(int(item["node"]["id"]), item["node"])
                next_url = (payload.get("paging") or {}).get("next")
            except (KeyError, TypeError, ValueError, AttributeError):
                raise MalApiError(f"Response for {path} does not have the expected shape") from None
            if not next_url:
                return list(titles.values())
            if not str(next_url).startswith(BASE_URL):
                raise MalApiError(f"The next-page link for {path} points outside the MAL API")
            url, query = next_url, None
        raise MalApiError(f"{path} has more than {MAX_PAGES} pages")

    def _get(self, url: str, params: dict[str, Any] | None) -> Any:
        for attempt in range(1, self._max_attempts + 1):
            if self._started:
                self._sleep(self._delay)
            self._started = True
            wait = 2.0 ** (attempt - 1)
            try:
                response = self._http.get(url, params=params)
            except httpx.TransportError as exc:
                failure = f"Request failed ({type(exc).__name__})"
            else:
                if response.status_code == 200:
                    try:
                        return response.json()
                    except ValueError:
                        raise MalApiError(f"Response for {response.url.path} is not JSON") from None
                failure = self._describe(response)
                self._raise_if_permanent(response, failure)
                wait = max(wait, _retry_after_seconds(response.headers.get("Retry-After")))
            if attempt < self._max_attempts:
                if wait > MAX_WAIT_SECONDS:
                    raise MalApiError(f"{failure}; asked to wait {wait:.0f} s, stopped")
                self._sleep(wait)
        raise MalApiError(f"{failure}; gave up after {self._max_attempts} attempts")

    def _describe(self, response: httpx.Response) -> str:
        # Redact before cutting, so a cut can never leave part of the ID behind.
        body = " ".join(response.text.replace(self._client_id, "[client ID]").split())[:200]
        return f"HTTP {response.status_code} for {response.url.path}: {body}"

    @staticmethod
    def _raise_if_permanent(response: httpx.Response, failure: str) -> None:
        status = response.status_code
        # MAL answers an invalid client ID with 400, not the documented 401.
        if status in (401, 403) or (status == 400 and "client id" in response.text.lower()):
            raise MalAccessError(
                f"MAL refused access. Check {CLIENT_ID_ENV}; a 403 can also mean too many requests. {failure}"
            )
        if status == 404:
            raise MalNotFoundError(failure)
        if status not in RETRY_STATUSES:
            raise MalApiError(failure)


def _retry_after_seconds(value: str | None) -> float:
    """Seconds to wait from a Retry-After header, which holds either a number or an HTTP date."""
    if not value:
        return 0.0
    if value.strip().isdecimal():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except ValueError:
        return 0.0
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())
