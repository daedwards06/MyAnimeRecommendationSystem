"""Tests for the MAL API contract probe, on synthetic responses (no network)."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("probe_mal_api", ROOT / "scripts" / "probe_mal_api.py")
assert _spec is not None and _spec.loader is not None
probe_mal_api = importlib.util.module_from_spec(_spec)
sys.modules["probe_mal_api"] = probe_mal_api
_spec.loader.exec_module(probe_mal_api)

CLIENT_ID = "synthetic-client-id"


def make_probe(handler) -> probe_mal_api.MalProbe:
    return probe_mal_api.MalProbe(CLIENT_ID, transport=httpx.MockTransport(handler), delay=0)


def node(anime_id: int, **fields) -> dict:
    return {"id": anime_id, "title": f"Title {anime_id}", **fields}


def page(nodes: list[dict], next_url: str | None = None) -> httpx.Response:
    paging = {"next": next_url} if next_url else {}
    return httpx.Response(200, json={"data": [{"node": n} for n in nodes], "paging": paging})


def test_list_all_follows_paging_and_keeps_the_header():
    next_url = f"{probe_mal_api.BASE_URL}anime/season/2024/winter?offset=2"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-MAL-CLIENT-ID"] == CLIENT_ID
        if "offset" in request.url.params:
            return page([node(3)])
        assert request.url.path == "/v2/anime/season/2024/winter"
        assert request.url.params["limit"] == "500"
        return page([node(1), node(2)], next_url)

    nodes, sizes = make_probe(handler).list_all("anime/season/2024/winter")
    assert [n["id"] for n in nodes] == [1, 2, 3]
    assert sizes == [2, 1]


def test_paging_never_leaves_the_api_host():
    probe = make_probe(lambda request: page([node(1)], "https://example.com/v2/anime"))
    with pytest.raises(probe_mal_api.ProbeError, match="outside the MAL API"):
        probe.list_all("anime/ranking")


def test_client_id_is_absent_from_http_error_text():
    probe = make_probe(lambda request: httpx.Response(403, text=f"bad client {CLIENT_ID}"))
    with pytest.raises(probe_mal_api.ProbeError) as excinfo:
        probe.list_all("anime/ranking")
    assert "HTTP 403" in str(excinfo.value)
    assert CLIENT_ID not in str(excinfo.value)


def test_missing_client_id_stops_before_any_request(monkeypatch, capsys):
    monkeypatch.delenv("MAL_CLIENT_ID", raising=False)
    assert probe_mal_api.main([]) == 2
    assert "MAL_CLIENT_ID is not set" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"start_date": "2024-01-05"}, "YYYY-MM-DD"),
        ({"start_date": "2026-10"}, "YYYY-MM"),
        ({"start_date": "2026"}, "YYYY"),
        ({"start_date": "soon"}, "other"),
        ({"start_date": ""}, "empty"),
        ({"start_date": None}, "null"),
        ({}, "absent"),
    ],
)
def test_date_format(fields, expected):
    assert probe_mal_api.date_format(node(1, **fields), "start_date") == expected


def test_run_reports_each_contract_question(capsys):
    this_season = {"year": 2024, "season": "winter"}
    listing = [
        node(1, synopsis="", nsfw="white", start_season=this_season, genres=[{"id": 1, "name": "Action"}]),
        node(2, nsfw="gray", start_season={"year": 2023, "season": "fall"}, genres=[{"id": 9, "name": "Newlabel"}]),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/ranking"):
            assert request.url.params["ranking_type"] == "upcoming"
            return page([node(7, start_date="2027"), node(8)])
        return page(listing if request.url.params.get("nsfw") == "true" else listing[:1])

    probe_mal_api.run(make_probe(handler), 2024, "winter", {"Action"})
    out = capsys.readouterr().out
    assert "starts this season: 1, starts in another season: 1" in out
    assert "Titles: true 2, false 1, omitted 1" in out
    assert "by nsfw value: gray: 1" in out
    assert "Newlabel (example: Title 2)" in out
    assert "Upcoming titles with no start date: 1" in out
    assert "Rate-limit headers seen: none" in out
    assert CLIENT_ID not in out
