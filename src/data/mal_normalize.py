"""Map MyAnimeList (MAL) API v2 records to the columns of ``anime_metadata.parquet``.

MAL sends genres, themes and demographics as one flat list and spells values its own way
("tv_special"). Fixed tables sort and respell them; anything not in a table raises.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any

CATALOG_COLUMNS = (
    "anime_id", "title_primary", "synopsis", "genres", "themes", "demographics", "studios",
    "producers", "source_material", "episodes", "status", "aired_from", "aired_to", "mal_score",
    "mal_rank", "mal_popularity", "members_count", "retrieved_at", "title_english",
    "title_japanese", "title_synonyms", "title_display", "poster_url", "poster_thumb_url",
    "image_last_fetched", "image_attribution", "image_md5", "streaming", "type",
)

LABELS: dict[str, frozenset[str]] = {
    "genres": frozenset({
        "Action", "Adventure", "Avant Garde", "Award Winning", "Boys Love", "Comedy", "Drama",
        "Ecchi", "Erotica", "Fantasy", "Girls Love", "Gourmet", "Hentai", "Horror", "Mystery",
        "Romance", "Sci-Fi", "Slice of Life", "Sports", "Supernatural", "Suspense",
    }),
    "themes": frozenset({
        "Adult Cast", "Anthropomorphic", "CGDCT", "Childcare", "Combat Sports", "Crossdressing",
        "Delinquents", "Detective", "Educational", "Gag Humor", "Gore", "Harem",
        "High Stakes Game", "Historical", "Idols (Female)", "Idols (Male)", "Isekai", "Iyashikei",
        "Love Polygon", "Love Status Quo", "Magical Sex Shift", "Mahou Shoujo", "Martial Arts",
        "Mecha", "Medical", "Military", "Music", "Mythology", "Organized Crime", "Otaku Culture",
        "Parody", "Performing Arts", "Pets", "Psychological", "Racing", "Reincarnation",
        "Reverse Harem", "Samurai", "School", "Showbiz", "Space", "Strategy Game", "Super Power",
        "Survival", "Team Sports", "Time Travel", "Urban Fantasy", "Vampire", "Video Game",
        "Villainess", "Visual Arts", "Workplace",
    }),
    "demographics": frozenset({"Josei", "Kids", "Seinen", "Shoujo", "Shounen"}),
}
_COLUMN_BY_LABEL = {label: column for column, labels in LABELS.items() for label in labels}

TYPES: dict[str, str | None] = {
    "tv": "TV", "ova": "OVA", "movie": "Movie", "special": "Special", "ona": "ONA",
    "music": "Music", "tv_special": "TV Special", "cm": "CM", "pv": "PV",
    "unknown": None,
}
STATUSES: dict[str, str | None] = {
    "finished_airing": "Finished Airing",
    "currently_airing": "Currently Airing",
    "not_yet_aired": "Not yet aired",
}
SOURCES: dict[str, str | None] = {
    "original": "Original", "manga": "Manga", "4_koma_manga": "4-koma manga",
    "web_manga": "Web manga", "novel": "Novel", "light_novel": "Light novel",
    "web_novel": "Web novel", "visual_novel": "Visual novel", "game": "Game",
    "card_game": "Card game", "book": "Book", "picture_book": "Picture book", "radio": "Radio",
    "music": "Music", "mixed_media": "Mixed media", "other": "Other", "unknown": "Unknown",
}

_DATE = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")


class MalRecordError(ValueError):
    """A MAL record that cannot become a catalog row."""


class UnmappedLabelError(MalRecordError):
    """MAL sent values that are not in the tables. ``unmapped`` maps each to an example title."""

    def __init__(self, unmapped: Mapping[str, str]):
        self.unmapped = dict(unmapped)
        found = "; ".join(f"{value} (example: {title})" for value, title in self.unmapped.items())
        super().__init__(f"Not in the tables of src/data/mal_normalize.py: {found}")


def normalize_date(value: str | None) -> str | None:
    """Return a MAL date in the catalog's format, or None when the date is unknown.

    "2026" and "2026-10" become the first day of that year or month, as in existing rows; one
    format per column keeps ``pd.to_datetime`` working. Only the year is reliable for display.
    """
    if not value:
        return None
    match = _DATE.fullmatch(value)
    if match is None:
        raise MalRecordError(f"Unexpected date {value!r}")
    year, month, day = (int(part or 1) for part in match.groups())
    try:
        return f"{date(year, month, day).isoformat()}T00:00:00+00:00"
    except ValueError:
        raise MalRecordError(f"Unexpected date {value!r}") from None


def normalize_record(node: Mapping[str, Any], *, retrieved_at: datetime) -> dict[str, Any]:
    """Map one MAL record to a catalog row with every column of ``CATALOG_COLUMNS``.

    Fields MAL does not supply (producers, streaming, thumbnail columns) come back empty.
    """
    anime_id = node.get("id")
    title = _text(node.get("title"))
    if not anime_id or title is None:
        raise MalRecordError(f"MAL record {anime_id} has no ID or no title")

    unmapped: dict[str, str] = {}

    def lookup(table: Mapping[str, str | None], field: str, value: str | None) -> str | None:
        if value not in table:
            unmapped[f"{field} {value!r}"] = title
            return None
        return table[value]

    labels: dict[str, list[str]] = {column: [] for column in LABELS}
    for genre in node.get("genres") or []:
        column = lookup(_COLUMN_BY_LABEL, "label", genre["name"])
        if column is not None:
            labels[column].append(genre["name"])
    anime_type = lookup(TYPES, "media_type", node.get("media_type"))
    status = lookup(STATUSES, "status", node.get("status"))
    # MAL omits the source when it is not known.
    source = lookup(SOURCES, "source", node.get("source") or "unknown")
    if unmapped:
        raise UnmappedLabelError(unmapped)

    try:
        aired_from = normalize_date(node.get("start_date"))
        aired_to = normalize_date(node.get("end_date"))
    except MalRecordError as exc:
        raise MalRecordError(f"{exc} in {title} (MAL ID {anime_id})") from None

    names = node.get("alternative_titles") or {}
    english = _text(names.get("en"))
    picture = node.get("main_picture") or {}
    row = dict.fromkeys(CATALOG_COLUMNS)
    row.update(
        labels,
        anime_id=int(anime_id),
        title_primary=title,
        title_english=english,
        title_japanese=_text(names.get("ja")),
        title_synonyms=[name for name in names.get("synonyms") or [] if _text(name)],
        title_display=english or title,
        synopsis=_text(node.get("synopsis")),
        studios=[studio["name"] for studio in node.get("studios") or []],
        producers=[],
        streaming=[],
        source_material=source,
        type=anime_type,
        status=status,
        episodes=node.get("num_episodes") or None,  # MAL sends 0 for an unknown count
        aired_from=aired_from,
        aired_to=aired_to,
        mal_score=node.get("mean"),
        mal_rank=node.get("rank"),
        mal_popularity=node.get("popularity"),
        members_count=node.get("num_list_users"),
        poster_url=_text(picture.get("large")) or _text(picture.get("medium")),
        retrieved_at=retrieved_at.isoformat(),
    )
    return row


def normalize_records(nodes: Iterable[Mapping[str, Any]], *, retrieved_at: datetime) -> list[dict[str, Any]]:
    """Normalize a listing. Unmapped values are collected first, so one run names all of them."""
    rows: list[dict[str, Any]] = []
    unmapped: dict[str, str] = {}
    for node in nodes:
        try:
            rows.append(normalize_record(node, retrieved_at=retrieved_at))
        except UnmappedLabelError as exc:
            unmapped = {**exc.unmapped, **unmapped}
    if unmapped:
        raise UnmappedLabelError(unmapped)
    return rows


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None
