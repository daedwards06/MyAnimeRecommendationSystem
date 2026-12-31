"""Tests for the MAL API client, on synthetic responses (no network)."""
from __future__ import annotations

import traceback
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from src.data import mal_client
from src.data.mal_client import MalAccessError, MalApiError, MalClient, MalNotFoundError

CLIENT_ID = "synthetic-client-id"
NEXT_URL = f"{mal_client.BASE_URL}anime/season/2024/winter?offset=2"


def page(ids: list[int], next_url: str | None = None) -> httpx.Response:
    paging = {"next": next_url} if next_url else {}
    return httpx.Response(200, json={"data": [{"node": {"id": i}} for i in ids], "paging": paging})


def make_client(handler, **kwargs) -> tuple[MalClient, list[float]]:
    sleeps: list[float] = []
    client = MalClient(CLIENT_ID, transport=httpx.MockTransport(handler), sleep=sleeps.append, **kwargs)
    return client, sleeps


def replies(*responses):
    """Handler that gives each response in turn; an exception instance is raised."""
    queue = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(queue)
        if isinstance(response, Exception):
            raise response
        return response

    return handler


def test_season_follows_paging_to_the_end_with_a_delay_between_requests():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return page([2, 3]) if "offset" in request.url.params else page([1, 2], NEXT_URL)

    client, sleeps = make_client(handler, delay=1.5)
    assert [node["id"] for node in client.season(2024, "Winter")] == [1, 2, 3]
    assert sleeps == [1.5]
    first = requests[0]
    assert first.url.path == "/v2/anime/season/2024/winter"
    assert first.url.params["nsfw"] == "true"
    assert first.url.params["limit"] == "500"
    assert all(r.headers["X-MAL-CLIENT-ID"] == CLIENT_ID for r in requests)


def test_ranking_sends_its_type():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/anime/ranking"
        assert request.url.params["ranking_type"] == "upcoming"
        return page([7])

    assert make_client(handler)[0].ranking("upcoming") == [{"id": 7}]


def test_one_title_is_looked_up_by_id_with_the_listing_fields():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/anime/7"
        assert request.url.params["fields"] == ",".join(mal_client.FIELDS)
        return httpx.Response(200, json={"id": 7, "title": "Seven"})

    assert make_client(handler)[0].anime(7) == {"id": 7, "title": "Seven"}


def test_a_title_mal_no_longer_has_raises_not_found():
    with pytest.raises(MalNotFoundError):
        make_client(replies(httpx.Response(404, json={"error": "not_found"})))[0].anime(7)


@pytest.mark.parametrize("payload", [{}, [], {"id": 8, "title": "Another title"}])
def test_a_lookup_that_returns_something_else_raises(payload):
    with pytest.raises(MalApiError, match="expected shape"):
        make_client(replies(httpx.Response(200, json=payload)))[0].anime(7)


def test_unknown_season_name_is_rejected():
    with pytest.raises(ValueError, match="winter, spring, summer, fall"):
        make_client(replies())[0].season(2024, "autumn")


def test_retry_waits_for_retry_after_seconds():
    client, sleeps = make_client(replies(httpx.Response(429, headers={"Retry-After": "17"}), page([1])), delay=0)
    assert len(client.season(2024, "winter")) == 1
    assert 17 in sleeps


def test_retry_after_accepts_an_http_date():
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    client, sleeps = make_client(replies(httpx.Response(503, headers={"Retry-After": when}), page([1])))
    client.season(2024, "winter")
    assert 50 < max(sleeps) <= 60


def test_a_very_long_retry_after_stops_instead_of_waiting():
    client, sleeps = make_client(replies(httpx.Response(429, headers={"Retry-After": "86400"})))
    with pytest.raises(MalApiError, match="asked to wait 86400 s"):
        client.season(2024, "winter")
    assert sleeps == []


def test_a_dropped_connection_is_retried():
    client, _ = make_client(replies(httpx.ConnectTimeout("slow"), page([1])))
    assert len(client.season(2024, "winter")) == 1


@pytest.mark.parametrize("failure", [httpx.Response(500), httpx.ConnectError("down")])
def test_retries_are_bounded(failure):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return replies(failure)(request)

    with pytest.raises(MalApiError, match="gave up after 3 attempts"):
        make_client(handler, max_attempts=3)[0].season(2024, "winter")
    assert calls == 3


def test_a_failure_on_a_later_page_returns_nothing():
    client, _ = make_client(replies(page([1, 2], NEXT_URL), *[httpx.Response(500)] * 2), max_attempts=2)
    with pytest.raises(MalApiError):
        client.season(2024, "winter")


def test_404_raises_without_a_retry():
    with pytest.raises(MalNotFoundError, match="HTTP 404"):
        make_client(replies(httpx.Response(404, json={"error": "not_found"})))[0].season(2024, "winter")


@pytest.mark.parametrize(
    "response",
    [httpx.Response(401), httpx.Response(403), httpx.Response(400, json={"message": "Invalid client id"})],
)
def test_access_errors_name_the_variable_and_are_not_retried(response):
    with pytest.raises(MalAccessError, match="MAL_CLIENT_ID"):
        make_client(replies(response))[0].season(2024, "winter")


def test_another_400_is_not_an_access_error():
    with pytest.raises(MalApiError) as excinfo:
        make_client(replies(httpx.Response(400, json={"message": "invalid limit"})))[0].season(2024, "winter")
    assert not isinstance(excinfo.value, MalAccessError)


@pytest.mark.parametrize("status", [400, 403, 404, 418, 500])
@pytest.mark.parametrize("padding", [0, 190])
def test_client_id_is_absent_from_error_text(status, padding):
    # The padding puts the ID across the point where a long body is cut.
    body = "x" * padding + f" {CLIENT_ID}"
    client, _ = make_client(lambda request: httpx.Response(status, text=body), max_attempts=1)
    with pytest.raises(MalApiError) as excinfo:
        client.season(2024, "winter")
    text = "".join(traceback.format_exception(excinfo.value)) + repr(client)
    assert "synthetic" not in text


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={}),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"data": [{}]}),
        httpx.Response(200, json={"data": None}),
    ],
)
def test_a_malformed_response_raises(response):
    with pytest.raises(MalApiError):
        make_client(replies(response))[0].season(2024, "winter")


def test_paging_never_leaves_the_api_host():
    with pytest.raises(MalApiError, match="outside the MAL API"):
        make_client(replies(page([1], "https://example.com/v2/anime")))[0].season(2024, "winter")


def test_endless_paging_stops():
    with pytest.raises(MalApiError, match="more than 100 pages"):
        make_client(lambda request: page([1], NEXT_URL))[0].season(2024, "winter")


@pytest.mark.parametrize("value", [None, " ", "id\u00e9"])
def test_missing_or_unusable_client_id_stops_before_any_request(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MAL_CLIENT_ID", raising=False)
    else:
        monkeypatch.setenv("MAL_CLIENT_ID", value)
    with pytest.raises(MalAccessError, match="MAL_CLIENT_ID"):
        MalClient.from_env()
