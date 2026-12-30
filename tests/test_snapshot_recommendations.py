"""Tests for the recommendation snapshot comparison, on synthetic snapshots (no model artifacts)."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "snapshot_recommendations", ROOT / "scripts" / "snapshot_recommendations.py"
)
assert _spec is not None and _spec.loader is not None
snap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snap)


def recs(*ids: int) -> list[dict]:
    return [{"anime_id": i, "title": f"Title {i}"} for i in ids]


@pytest.fixture
def before() -> dict:
    return {
        "top_n": 3,
        "queries": [
            {"id": "a", "mode": "seed", "seed": {"anime_id": 9, "title": "Nine"}, "recommendations": recs(1, 2, 3)},
            {"id": "demo", "mode": "personalized", "profile_digest": "x", "recommendations": recs(4, 5, 6)},
        ],
        "catalog": {"titles": 10, "artifacts": {"mf": "mf_v1"}},
        "performance": {"platform": "Test", "peak_rss_mb": 100, "query_ms_median": 10},
    }


def test_unchanged_snapshot_is_identical(before):
    diffs = snap.compare_snapshots(before, copy.deepcopy(before))
    assert all(d["identical"] and d["overlap"] == 3 and not d["entered"] and not d["left"] for d in diffs)


def test_reports_overlap_and_what_entered_or_left(before, capsys):
    after = copy.deepcopy(before)
    after["queries"][0]["recommendations"] = recs(7, 1, 2)
    diffs = snap.compare_snapshots(before, after)
    assert diffs[0]["overlap"] == 2 and not diffs[0]["identical"]
    assert diffs[0]["entered"] == [{"anime_id": 7, "title": "Title 7", "rank": 1}]
    assert diffs[0]["left"] == [{"anime_id": 3, "title": "Title 3", "rank": 3}]
    snap.print_comparison(before, after, diffs)
    out = capsys.readouterr().out
    assert "a: 2/3 kept" in out and "+ #1  Title 7  [7]" in out and "- #3  Title 3  [3]" in out


def test_reorder_is_not_identical_and_rename_is(before):
    after = copy.deepcopy(before)
    after["queries"][0]["recommendations"] = recs(2, 1, 3)
    after["queries"][1]["recommendations"][0]["title"] = "Renamed"
    reordered, renamed = snap.compare_snapshots(before, after)
    assert reordered["overlap"] == 3 and not reordered["identical"]
    assert renamed["identical"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda s: s.update(top_n=5), "differ in size"),
        (lambda s: s["queries"].pop(), "same queries"),
        (lambda s: s["queries"][1].update(profile_digest="y"), "ratings changed"),
        (lambda s: s["queries"][0]["seed"].update(anime_id=8), "seed changed"),
    ],
)
def test_refuses_snapshots_that_are_not_comparable(before, change, message):
    after = copy.deepcopy(before)
    change(after)
    with pytest.raises(snap.SnapshotError, match=message):
        snap.compare_snapshots(before, after)


def test_seed_titles_must_match_exactly_one_title():
    golden = {"queries": [{"id": "q", "seed_titles": ["Naruto"]}]}
    assert snap.resolve_seeds(golden, {20: "Naruto", 21: "One Piece"}) == [("q", 20)]
    for titles in ({21: "One Piece"}, {20: "Naruto", 22: "Naruto"}):
        with pytest.raises(snap.SnapshotError, match="expected 1"):
            snap.resolve_seeds(golden, titles)


def test_repeat_query_rejects_failures_and_unstable_results():
    ranked, _ = snap.repeat_query(lambda: (recs(1, 2), []), "q")
    assert ranked == [1, 2]
    with pytest.raises(snap.SnapshotError, match="q: too few"):
        snap.repeat_query(lambda: (recs(1), ["too few"]), "q")
    with pytest.raises(snap.SnapshotError, match="no results"):
        snap.repeat_query(lambda: ([], []), "q")
    orders = iter([recs(1, 2), recs(2, 1), recs(1, 2)])
    with pytest.raises(snap.SnapshotError, match="different results"):
        snap.repeat_query(lambda: (next(orders), []), "q")


def test_profile_digest_ignores_order_but_not_ratings():
    base = {"ratings": {1: 8, 2: 9}, "watched_ids": [1, 2]}
    assert snap.profile_digest(base) == snap.profile_digest({"ratings": {2: 9, 1: 8}, "watched_ids": [2, 1]})
    assert snap.profile_digest(base) != snap.profile_digest({"ratings": {1: 7, 2: 9}, "watched_ids": [1, 2]})
