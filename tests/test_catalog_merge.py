"""Tests for the catalog merge rules, on synthetic rows."""
from __future__ import annotations

import copy
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from src.data.catalog_merge import (
    SKIP_HENTAI,
    SKIP_MEMBERS,
    SKIP_MEMBERS_UPCOMING,
    SKIP_MUSIC,
    SKIP_PROMO,
    ChangeReport,
    Cutoffs,
    merge_catalog,
)
from src.data.mal_normalize import CATALOG_COLUMNS, normalize_record
from src.data.persist import to_parquet

STORED_AT = "2025-11-26T00:00:00+00:00"
FLOATS = ("episodes", "mal_score", "mal_rank", "mal_popularity", "members_count")
LISTS = ("genres", "themes", "demographics", "studios", "producers", "title_synonyms", "streaming")


def stored(anime_id: int, **fields) -> dict:
    row = {
        "anime_id": anime_id, "title_primary": f"Title {anime_id}", "synopsis": "Old text.",
        "genres": ["Action"], "themes": ["School"], "demographics": ["Shounen"],
        "studios": ["Studio A"], "producers": ["Producer A"], "source_material": "Manga",
        "episodes": 12, "status": "Currently Airing", "aired_from": "2024-01-05T00:00:00+00:00",
        "aired_to": None, "mal_score": 7.0, "mal_rank": 100, "mal_popularity": 200,
        "members_count": 9000, "retrieved_at": STORED_AT, "title_english": "English",
        "title_japanese": "日本語", "title_synonyms": ["Alias"], "title_display": "English",
        "poster_url": "https://cdn.example/old.jpg", "poster_thumb_url": "images/1_thumb.webp",
        "image_last_fetched": STORED_AT, "image_attribution": "MyAnimeList", "image_md5": "abc",
        "streaming": [{"name": "Site", "url": "https://stream.example"}], "type": "TV",
    }
    return {**row, **fields}


def blank(anime_id: int) -> dict:
    row = dict.fromkeys(CATALOG_COLUMNS)
    return {**row, "anime_id": anime_id, "retrieved_at": STORED_AT, **{c: [] for c in LISTS}}


def catalog(*rows: dict) -> pd.DataFrame:
    """A catalog typed like the one read from parquet."""
    frame = pd.DataFrame({
        c: pd.Series([r[c] for r in rows], dtype="float64" if c in FLOATS else "int64" if c == "anime_id" else object)
        for c in CATALOG_COLUMNS
    })
    for column in LISTS:
        frame[column] = frame[column].map(lambda v: None if v is None else np.array(v, dtype=object))
    return frame


def fetched(anime_id: int, *genres: str, day: int = 30, **fields) -> dict:
    node = {
        "id": anime_id, "title": f"Title {anime_id}", "media_type": "tv", "status": "finished_airing",
        "num_list_users": 9000, "genres": [{"name": g} for g in genres], **fields,
    }
    return normalize_record(node, retrieved_at=datetime(2026, 12, day, tzinfo=UTC))


def test_existing_title_updates_changing_fields():
    row = fetched(
        1, num_episodes=24, start_date="2024-01-06", end_date="2024-06-28", mean=8.1, rank=50,
        popularity=90, num_list_users=12000, synopsis="New text.",
    )
    merged, report = merge_catalog(catalog(stored(1)), [row])
    expected = {
        "status": "Finished Airing", "episodes": 24, "aired_from": "2024-01-06T00:00:00+00:00",
        "aired_to": "2024-06-28T00:00:00+00:00", "mal_score": 8.1, "mal_rank": 50,
        "mal_popularity": 90, "members_count": 12000, "synopsis": "New text.",
    }
    assert merged.loc[0, list(expected)].to_dict() == expected
    assert merged.loc[0, "retrieved_at"] == row["retrieved_at"]
    assert report == ChangeReport(updated={column: [1] for column in expected})


def test_empty_fetched_values_change_nothing():
    current = catalog(stored(1, status="Finished Airing", aired_to="2024-03-29T00:00:00+00:00"))
    # A just-listed title has 0 for these three.
    row = fetched(1, num_list_users=0, rank=0, popularity=0, synopsis=" ", media_type="unknown")
    merged, report = merge_catalog(current, [row])
    pd.testing.assert_frame_equal(merged, current)
    assert report == ChangeReport()


FILLS = {
    "media_type": "movie", "source": "novel", "alternative_titles": {"en": "New English"},
    "main_picture": {"large": "https://cdn.example/new.jpg"},
}
FILLED = {
    "type": "Movie", "source_material": "Novel", "title_english": "New English",
    "poster_url": "https://cdn.example/new.jpg",
}


def test_fill_columns_are_filled_only_when_empty():
    current = catalog(stored(1), stored(2, **dict.fromkeys(FILLED)), stored(3, source_material="Unknown"))
    merged, report = merge_catalog(current, [fetched(i, **FILLS) for i in (1, 2, 3)])
    pd.testing.assert_series_equal(merged.loc[0, list(FILLED)], current.loc[0, list(FILLED)])
    assert merged.loc[1, list(FILLED)].to_dict() == FILLED
    assert merged.loc[2, "source_material"] == "Novel"
    assert report.updated["type"] == [2]
    assert report.updated["source_material"] == [2, 3]


def test_unknown_never_replaces_a_known_value():
    row = fetched(1, source="unknown", media_type="unknown")
    merged, _ = merge_catalog(catalog(stored(1)), [row])
    assert merged.loc[0, ["source_material", "type"]].tolist() == ["Manga", "TV"]


def test_labels_titles_and_unsupplied_columns_stay_as_stored():
    current = catalog(stored(1), stored(2, genres=[], themes=[], demographics=[], streaming=None))
    rows = [
        fetched(i, "Drama", "Space", "Seinen", title="Renamed", studios=[{"name": "Studio B"}], mean=9.0)
        for i in (1, 2)
    ]
    merged, _ = merge_catalog(current, rows)
    kept = [
        "genres", "themes", "demographics", "studios", "producers", "streaming", "title_primary",
        "title_display", "title_japanese", "title_synonyms", "poster_thumb_url",
        "image_last_fetched", "image_attribution", "image_md5",
    ]
    pd.testing.assert_frame_equal(merged[kept], current[kept])
    assert merged["mal_score"].tolist() == [9.0, 9.0]


def test_a_row_without_a_title_is_repaired_in_full():
    # Below the cutoff on purpose: the row is already in the catalog.
    row = fetched(2, "Drama", "Space", num_list_users=3, studios=[{"name": "Studio B"}])
    merged, report = merge_catalog(catalog(stored(1), blank(2)), [row])
    repaired = merged.loc[1]
    assert repaired["title_primary"] == repaired["title_display"] == "Title 2"
    assert [list(repaired[c]) for c in ("genres", "themes", "studios")] == [["Drama"], ["Space"], ["Studio B"]]
    assert repaired["source_material"] == "Unknown"
    assert repaired["retrieved_at"] == row["retrieved_at"]
    assert report == ChangeReport(repaired=[2])


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (fetched(5, num_list_users=5000), None),
        (fetched(5, num_list_users=4999), SKIP_MEMBERS),
        (fetched(5, num_list_users=None), SKIP_MEMBERS),
        (fetched(5, num_list_users=4999, status="currently_airing"), SKIP_MEMBERS),
        (fetched(5, num_list_users=1000, status="not_yet_aired"), None),
        (fetched(5, num_list_users=999, status="not_yet_aired"), SKIP_MEMBERS_UPCOMING),
        (fetched(5, media_type="music"), SKIP_MUSIC),
        (fetched(5, media_type="cm"), SKIP_PROMO),
        (fetched(5, media_type="pv", status="not_yet_aired"), SKIP_PROMO),
        (fetched(5, "Hentai"), SKIP_HENTAI),
        (fetched(5, "Hentai", status="not_yet_aired"), SKIP_HENTAI),
        (fetched(5, "Erotica", "Music"), None),
    ],
)
def test_new_titles_pass_the_cutoffs_and_exclusions(row, reason):
    merged, report = merge_catalog(catalog(stored(1)), [row])
    assert merged["anime_id"].tolist() == ([1] if reason else [1, 5])
    assert report == (ChangeReport(skipped={reason: [5]}) if reason else ChangeReport(added=[5]))


def test_cutoffs_are_configurable():
    rows = [fetched(5, num_list_users=100), fetched(6, num_list_users=10, status="not_yet_aired")]
    _, report = merge_catalog(catalog(stored(1)), rows, Cutoffs(min_members=100, min_members_upcoming=10))
    assert report.added == [5, 6]


def test_existing_titles_are_never_removed():
    current = catalog(stored(1), stored(2, type="Music"), stored(3, genres=["Hentai"]), stored(4, type="CM"))
    rows = [fetched(1, num_list_users=3), fetched(2, media_type="music"), fetched(3, "Hentai"), fetched(4, media_type="cm")]
    merged, report = merge_catalog(current, rows)
    assert merged["anime_id"].tolist() == [1, 2, 3, 4]
    assert merged.loc[0, "members_count"] == 3
    assert report.skipped == {}


def test_order_is_stable_and_ids_are_unique():
    current = catalog(stored(9), stored(1))
    # A show that runs over several seasons is listed in each of them.
    rows = [fetched(8), fetched(1), fetched(5, mean=6.0), fetched(5, mean=6.5)]
    merged, _ = merge_catalog(current, rows)
    assert merged["anime_id"].tolist() == [9, 1, 5, 8]
    assert merged.loc[2, "mal_score"] == 6.5
    pd.testing.assert_frame_equal(merged, merge_catalog(current, [rows[0], rows[1], rows[3]])[0])


def test_columns_and_types_survive_a_parquet_round_trip(tmp_path):
    current = catalog(stored(1), blank(2))
    merged, _ = merge_catalog(current, [fetched(2, "Drama"), fetched(3), fetched(4, "Action", "Comedy")])
    assert merged.dtypes.to_dict() == current.dtypes.to_dict()
    to_parquet(current, tmp_path / "old.parquet")
    to_parquet(merged, tmp_path / "new.parquet")
    old, new = (pq.read_schema(tmp_path / f"{name}.parquet") for name in ("old", "new"))
    assert new.equals(old)
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "new.parquet"), merged)


def test_merging_the_same_data_twice_changes_nothing():
    current = catalog(stored(1), blank(2), stored(3, source_material="Unknown", type=None))
    fields = {"num_episodes": 24, "mean": 8.1, "synopsis": "New text.", **FILLS}
    merged, _ = merge_catalog(current, [fetched(i, "Drama", **fields) for i in (1, 2, 3, 4)])
    # Fetched again a day later: only retrieved_at differs.
    again, report = merge_catalog(merged, [fetched(i, "Drama", day=31, **fields) for i in (1, 2, 3, 4)])
    pd.testing.assert_frame_equal(again, merged)
    assert report == ChangeReport()


def test_inputs_are_not_modified():
    current, rows = catalog(stored(1), blank(2)), [fetched(i, "Drama", mean=9.0) for i in (1, 2, 3)]
    before, rows_before = current.copy(deep=True), copy.deepcopy(rows)
    merge_catalog(current, rows)
    pd.testing.assert_frame_equal(current, before)
    assert rows == rows_before


def test_unusable_input_is_rejected():
    good = catalog(stored(1))
    with pytest.raises(ValueError, match="duplicate"):
        merge_catalog(catalog(stored(1), stored(1)), [])
    with pytest.raises(ValueError, match="expected columns"):
        merge_catalog(good.drop(columns="type"), [])
    with pytest.raises(ValueError, match="no title"):
        merge_catalog(good, [blank(1)])


@pytest.mark.parametrize(("length", "kept"), [(49, True), (50, False), (200, False)])
def test_a_much_shorter_synopsis_does_not_replace_the_stored_one(length, kept):
    merged, report = merge_catalog(catalog(stored(1, synopsis="a" * 100)), [fetched(1, synopsis="b" * length, mean=9.0)])
    assert merged.loc[0, "synopsis"] == ("a" * 100 if kept else "b" * length)
    assert merged.loc[0, "mal_score"] == 9.0
    assert report.synopsis_kept == ([1] if kept else [])
    assert ("synopsis" in report.updated) is not kept


@pytest.mark.parametrize(
    ("before", "now", "kept"),
    [
        ("Finished Airing", "not_yet_aired", True),
        ("Finished Airing", "currently_airing", False),
        ("Currently Airing", "not_yet_aired", False),
    ],
)
def test_a_finished_title_never_goes_back_to_not_yet_aired(before, now, kept):
    merged, report = merge_catalog(catalog(stored(1, status=before)), [fetched(1, status=now, mean=9.0)])
    assert (merged.loc[0, "status"] == before) is kept
    assert merged.loc[0, "mal_score"] == 9.0
    assert report.status_kept == ([1] if kept else [])
    assert ("status" in report.updated) is not kept
