"""Tests for the MAL record normalizer, on synthetic records."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from src.data.mal_normalize import (
    CATALOG_COLUMNS,
    LABELS,
    SOURCES,
    STATUSES,
    TYPES,
    MalRecordError,
    UnmappedLabelError,
    normalize_date,
    normalize_record,
    normalize_records,
)

CATALOG = Path(__file__).resolve().parents[1] / "data" / "processed" / "anime_metadata.parquet"
NOW = datetime(2026, 12, 30, tzinfo=UTC)


def node(**fields) -> dict:
    return {"id": 1, "title": "Sora no Test", "media_type": "tv", "status": "finished_airing", **fields}


def labels(*names: str) -> list[dict]:
    return [{"id": i, "name": name} for i, name in enumerate(names)]


def normalize(**fields) -> dict:
    return normalize_record(node(**fields), retrieved_at=NOW)


def test_full_record():
    row = normalize(
        alternative_titles={"en": "Sky Test", "ja": "空のテスト", "synonyms": ["SnT", ""]},
        main_picture={"medium": "https://cdn.example/1.jpg", "large": "https://cdn.example/1l.jpg"},
        start_date="2024-01-05", end_date="2024-03-29", synopsis=" A test. ", mean=7.5, rank=10,
        popularity=20, num_list_users=3000, num_episodes=12, source="light_novel",
        genres=labels("Action", "School", "Shounen", "Fantasy"), studios=labels("Studio A"),
    )
    assert tuple(row) == CATALOG_COLUMNS
    assert row == {
        "anime_id": 1, "title_primary": "Sora no Test", "synopsis": "A test.",
        "genres": ["Action", "Fantasy"], "themes": ["School"], "demographics": ["Shounen"],
        "studios": ["Studio A"], "producers": [], "source_material": "Light novel", "episodes": 12,
        "status": "Finished Airing", "aired_from": "2024-01-05T00:00:00+00:00",
        "aired_to": "2024-03-29T00:00:00+00:00", "mal_score": 7.5, "mal_rank": 10,
        "mal_popularity": 20, "members_count": 3000, "retrieved_at": "2026-12-30T00:00:00+00:00",
        "title_english": "Sky Test", "title_japanese": "空のテスト", "title_synonyms": ["SnT"],
        "title_display": "Sky Test", "poster_url": "https://cdn.example/1l.jpg",
        "poster_thumb_url": None, "image_last_fetched": None, "image_attribution": None,
        "image_md5": None, "streaming": [], "type": "TV",
    }


def test_minimal_record_has_empty_fields_not_placeholders():
    row = normalize(num_episodes=0, alternative_titles={"en": "", "ja": "", "synonyms": []})
    assert row["title_display"] == "Sora no Test"
    assert row["source_material"] == "Unknown"
    for column in ("title_english", "title_japanese", "episodes", "mal_score", "mal_rank", "aired_from", "poster_url"):
        assert row[column] is None, column
    assert row["genres"] == row["themes"] == row["demographics"] == row["studios"] == []


@pytest.mark.parametrize("fields", [{}, {"synopsis": None}, {"synopsis": ""}, {"synopsis": " \n"}])
def test_missing_synopsis_is_none(fields):
    assert normalize(**fields)["synopsis"] is None


def test_poster_falls_back_to_the_medium_picture():
    assert normalize(main_picture={"medium": "https://cdn.example/1.jpg"})["poster_url"] == "https://cdn.example/1.jpg"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-10-04", "2026-10-04T00:00:00+00:00"),
        ("2026-10", "2026-10-01T00:00:00+00:00"),
        ("2026", "2026-01-01T00:00:00+00:00"),
        ("", None),
        (None, None),
    ],
)
def test_dates(value, expected):
    assert normalize_date(value) == expected


def test_partial_dates_keep_their_year_for_every_consumer():
    dates = pd.Series([normalize_date(v) for v in ("2009-04-05", "2026-10", "2026")])
    assert dates.str[:4].tolist() == ["2009", "2026", "2026"]  # cards and the year filter
    assert pd.to_datetime(dates, errors="coerce", utc=True).dt.year.tolist() == [2009, 2026, 2026]


@pytest.mark.parametrize("value", ["soon", "2026-13", "2026-02-30", "2026-1"])
def test_an_unexpected_date_names_the_title(value):
    with pytest.raises(MalRecordError, match="Sora no Test"):
        normalize(start_date=value)


@pytest.mark.parametrize(
    ("fields", "value"),
    [
        ({"genres": labels("Action", "Cooking Duel")}, "Cooking Duel"),
        ({"media_type": "hologram"}, "hologram"),
        ({"status": "cancelled"}, "cancelled"),
        ({"source": "podcast"}, "podcast"),
    ],
)
def test_an_unknown_value_raises_with_an_example_title(fields, value):
    with pytest.raises(UnmappedLabelError) as excinfo:
        normalize(**fields)
    assert value in str(excinfo.value)
    assert "Sora no Test" in str(excinfo.value)


def test_a_listing_reports_every_unknown_value_once():
    nodes = [
        node(title="First", genres=labels("Cooking Duel")),
        node(title="Second", genres=labels("Cooking Duel"), source="podcast"),
    ]
    with pytest.raises(UnmappedLabelError) as excinfo:
        normalize_records(nodes, retrieved_at=NOW)
    assert excinfo.value.unmapped == {"label 'Cooking Duel'": "First", "source 'podcast'": "Second"}


@pytest.mark.parametrize("record", [{}, {"id": 1}, {"id": 1, "title": " "}, {"title": "No ID"}])
def test_a_blank_record_never_becomes_a_row(record):
    with pytest.raises(MalRecordError, match="no ID or no title"):
        normalize_records([record], retrieved_at=NOW)


def test_label_groups_have_the_expected_sizes_and_no_overlap():
    assert {column: len(names) for column, names in LABELS.items()} == {"genres": 21, "themes": 52, "demographics": 5}
    assert len(frozenset().union(*LABELS.values())) == 78


def test_tables_match_the_committed_catalog():
    catalog = pd.read_parquet(CATALOG)
    assert tuple(catalog.columns) == CATALOG_COLUMNS
    for column, names in LABELS.items():
        assert set(catalog[column].explode().dropna()) <= names, column
    for column, table in (("type", TYPES), ("status", STATUSES), ("source_material", SOURCES)):
        assert set(catalog[column].dropna()) == {v for v in table.values() if v is not None}, column
