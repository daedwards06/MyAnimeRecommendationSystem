"""Merge normalized MyAnimeList (MAL) rows into the anime catalog.

``merge_catalog`` is pure: it reads no files and leaves its inputs unchanged. MAL does not supply
every catalog column, so rows are merged field by field and an empty value never replaces a stored one.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from src.data.mal_normalize import CATALOG_COLUMNS

UPDATE_COLUMNS = (
    "status", "episodes", "aired_from", "aired_to", "mal_score", "mal_rank", "mal_popularity",
    "members_count", "synopsis",
)
FILL_COLUMNS = ("type", "source_material", "title_english", "poster_url")
LIST_COLUMNS = frozenset({
    "genres", "themes", "demographics", "studios", "producers", "title_synonyms", "streaming",
})
UNKNOWN = "Unknown"
FINISHED, UPCOMING = "Finished Airing", "Not yet aired"
# A synopsis shorter than this share of the stored one is taken for a stub.
MIN_SYNOPSIS_SHARE = 0.5

SKIP_MUSIC = "music video"
SKIP_PROMO = "commercial or trailer"
SKIP_HENTAI = "Hentai label"
SKIP_MEMBERS = "below the member cutoff"
SKIP_MEMBERS_UPCOMING = "below the member cutoff for upcoming titles"


@dataclass(frozen=True)
class Cutoffs:
    """Fewest MAL members a title needs to be added. Titles already in the catalog are exempt."""

    min_members: int = 5000
    min_members_upcoming: int = 1000

    def met_by(self, row: Mapping[str, Any]) -> bool:
        upcoming = row["status"] == UPCOMING
        return (row["members_count"] or 0) >= (self.min_members_upcoming if upcoming else self.min_members)


@dataclass
class ChangeReport:
    """What a merge did, as sorted MAL IDs."""

    added: list[int] = field(default_factory=list)
    repaired: list[int] = field(default_factory=list)  # rows that had no title
    removed: list[int] = field(default_factory=list)  # blank rows dropped on the owner's decision
    updated: dict[str, list[int]] = field(default_factory=dict)  # by column, without repaired rows
    skipped: dict[str, list[int]] = field(default_factory=dict)  # by reason
    synopsis_kept: list[int] = field(default_factory=list)  # MAL's was much shorter
    status_kept: list[int] = field(default_factory=list)  # finished here, not yet aired at MAL


def merge_catalog(
    current: pd.DataFrame, fetched: Iterable[Mapping[str, Any]], cutoffs: Cutoffs | None = None
) -> tuple[pd.DataFrame, ChangeReport]:
    """Return the new catalog and a report of what changed.

    ``fetched`` holds rows from ``normalize_records``. A title listed in several seasons may repeat;
    the last row wins. Existing rows keep their order and new ones follow, sorted by ID.
    """
    cutoffs = cutoffs or Cutoffs()
    if tuple(current.columns) != CATALOG_COLUMNS:
        raise ValueError("The catalog does not have the expected columns")
    if not current["anime_id"].is_unique:
        raise ValueError("The catalog has duplicate anime_id values")
    incoming: dict[int, Mapping[str, Any]] = {}
    for row in fetched:
        if set(row) != set(CATALOG_COLUMNS) or is_empty(row["title_primary"]):
            raise ValueError(f"Fetched row {row.get('anime_id')} has no title or unexpected columns")
        incoming[int(row["anime_id"])] = row

    values = {column: current[column].tolist() for column in CATALOG_COLUMNS}
    position = {anime_id: i for i, anime_id in enumerate(values["anime_id"])}
    report = ChangeReport()

    for anime_id, row in sorted(incoming.items()):
        i = position.get(anime_id)
        if i is None:
            reason = _skip_reason(row, cutoffs)
            if reason:
                report.skipped.setdefault(reason, []).append(anime_id)
                continue
            for column in CATALOG_COLUMNS:
                values[column].append(_cell(column, row[column]))
            report.added.append(anime_id)
            continue

        repair = is_empty(values["title_primary"][i])
        changed = [c for c in CATALOG_COLUMNS if _takes_fetched(c, values[c][i], row[c], repair=repair)]
        if not repair and "synopsis" in changed and _is_stub(values["synopsis"][i], row["synopsis"]):
            changed.remove("synopsis")
            report.synopsis_kept.append(anime_id)
        if "status" in changed and values["status"][i] == FINISHED and row["status"] == UPCOMING:
            changed.remove("status")
            report.status_kept.append(anime_id)
        for column in changed:
            values[column][i] = _cell(column, row[column])
        if changed:
            # Left alone otherwise, so a refresh that finds nothing new leaves the catalog identical.
            values["retrieved_at"][i] = row["retrieved_at"]
        if repair:
            report.repaired.append(anime_id)
        else:
            for column in changed:
                report.updated.setdefault(column, []).append(anime_id)

    merged = pd.DataFrame({c: pd.Series(values[c], dtype=current[c].dtype) for c in CATALOG_COLUMNS})
    return merged, report


def _takes_fetched(column: str, stored: Any, fetched: Any, *, repair: bool) -> bool:
    if is_empty(fetched):
        return False
    if repair:
        return column not in ("anime_id", "retrieved_at")
    if column in UPDATE_COLUMNS:
        return stored != fetched
    if column in FILL_COLUMNS:
        return is_empty(stored) or (stored == UNKNOWN and fetched != UNKNOWN)
    return False


def _is_stub(stored: Any, fetched: str) -> bool:
    return not is_empty(stored) and len(fetched.strip()) < MIN_SYNOPSIS_SHARE * len(stored.strip())


def _skip_reason(row: Mapping[str, Any], cutoffs: Cutoffs) -> str | None:
    if row["type"] == "Music":
        return SKIP_MUSIC
    if row["type"] in ("CM", "PV"):
        return SKIP_PROMO
    # Rows carry no rating, and MAL often omits it for upcoming titles; the label matches Rx.
    if "Hentai" in row["genres"]:
        return SKIP_HENTAI
    if cutoffs.met_by(row):
        return None
    return SKIP_MEMBERS_UPCOMING if row["status"] == UPCOMING else SKIP_MEMBERS


def is_empty(value: Any) -> bool:
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, np.ndarray)):
        return len(value) == 0
    # MAL sends 0 for the rank, popularity and members of a title it has only just listed.
    return bool(pd.isna(value)) or value == 0


def _cell(column: str, value: Any) -> Any:
    """Match what reading the parquet gives: lists as object arrays."""
    if column not in LIST_COLUMNS:
        return value
    items = list(value) if value is not None else []
    array = np.empty(len(items), dtype=object)
    array[:] = items
    return array
