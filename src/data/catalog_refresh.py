"""Steps of a catalog refresh: which listings to read, the validation gates, and the change report.

Nothing here writes a file; ``scripts/refresh_catalog.py`` runs the steps and swaps the result in.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from src.data.catalog_merge import SKIP_HENTAI, SKIP_MUSIC, ChangeReport, Cutoffs, is_empty
from src.data.mal_client import SEASONS, MalClient, MalNotFoundError

Season = tuple[int, str]

# A show can premiere early and be listed only under the season after this one, and MAL lists
# some titles a year ahead.
SEASONS_AHEAD = 4

# These move on almost every title every month, so they say nothing about a faulty refresh.
DRIFT_COLUMNS = ("mal_score", "mal_rank", "mal_popularity", "members_count")
_NOT_COMPARED = frozenset({*DRIFT_COLUMNS, "retrieved_at"})

# Share of the existing titles found in the listings that may have a stored value replaced.
# Measured 2026-12-30: 10% for 2017 onward and 44% for the last 8 seasons, which hold the airing shows.
MAX_REPLACED_SHARE = 0.7

# Lowest share of new titles with a value. Measured the same day: 0.95 or more for each.
NEW_ROW_FLOORS = {"synopsis": 0.7, "type": 0.7, "genres": 0.7, "poster_url": 0.9}
# In a smaller batch one or two sparse titles would decide the result.
MIN_NEW_ROWS_FOR_FLOORS = 20


@dataclass
class Listings:
    nodes: list[dict[str, Any]] = field(default_factory=list)
    seasons: list[Season] = field(default_factory=list)
    not_listed_yet: list[Season] = field(default_factory=list)


def season_of(day: date) -> Season:
    return day.year, SEASONS[(day.month - 1) // 3]


def _shift(season: Season, by: int) -> Season:
    index = season[0] * 4 + SEASONS.index(season[1]) + by
    return index // 4, SEASONS[index % 4]


def seasons_to_fetch(today: date, *, count: int | None = None, from_year: int | None = None) -> list[Season]:
    """The last ``count`` seasons, or every season from ``from_year``, plus those just ahead."""
    current = season_of(today)
    first = (from_year, SEASONS[0]) if from_year is not None else _shift(current, 1 - (count or 1))
    last = _shift(current, SEASONS_AHEAD)
    seasons = [first]
    while seasons[-1] != last:
        seasons.append(_shift(seasons[-1], 1))
    return seasons


def fetch_listings(client: MalClient, seasons: Iterable[Season], *, today: date) -> Listings:
    """Read the upcoming ranking and each season.

    A 404 is normal for a season that has not started. For any other it means the source changed,
    so it propagates.
    """
    result = Listings(nodes=client.ranking("upcoming"))
    for year, name in seasons:
        try:
            result.nodes += client.season(year, name)
        except MalNotFoundError:
            if date(year, 3 * SEASONS.index(name) + 1, 1) <= today:
                raise
            result.not_listed_yet.append((year, name))
        else:
            result.seasons.append((year, name))
    return result


def _same(a: Any, b: Any) -> bool:
    if is_empty(a) or is_empty(b):
        return is_empty(a) and is_empty(b)
    if isinstance(a, np.ndarray):
        return isinstance(b, np.ndarray) and a.tolist() == b.tolist()
    return bool(a == b)


def replaced_ids(current: pd.DataFrame, merged: pd.DataFrame) -> list[int]:
    """Existing titles where a stored value became a different one. Filling an empty value is not counted."""
    columns = [c for c in current.columns if c not in _NOT_COMPARED]
    new = merged.set_index("anime_id", drop=False).loc[current["anime_id"]]
    changed = np.zeros(len(current), dtype=bool)
    for column in columns:
        pairs = zip(current[column].tolist(), new[column].tolist(), strict=True)
        changed |= np.array([not is_empty(a) and not _same(a, b) for a, b in pairs], dtype=bool)
    return current["anime_id"][changed].astype(int).tolist()


def coverage(rows: pd.DataFrame) -> dict[str, float]:
    return {c: float((~rows[c].map(is_empty)).mean()) for c in NEW_ROW_FLOORS} if len(rows) else {}


def catalog_problems(
    current: pd.DataFrame,
    merged: pd.DataFrame,
    fetched_ids: Iterable[int],
    *,
    max_replaced_share: float = MAX_REPLACED_SHARE,
) -> list[str]:
    """Gates on the merged catalog; an empty list means it may be used.

    Compares the two frames themselves, so a fault in the merge or its report is caught as well.
    """
    problems: list[str] = []
    ids = merged["anime_id"]
    if not ids.is_unique:
        return [f"anime_id is not unique, e.g. {ids[ids.duplicated()].head(5).tolist()}"]
    if len(merged) < len(current):
        problems.append(f"The catalog shrank from {len(current)} to {len(merged)} titles")
    lost = sorted(set(current["anime_id"]) - set(ids))
    if lost:
        return [*problems, f"{len(lost)} existing title(s) are gone, e.g. {lost[:5]}"]
    if tuple(merged.columns) != tuple(current.columns) or not merged.dtypes.equals(current.dtypes):
        return [*problems, "Column names, order or types changed"]

    # Rows that were already blank wait for the repair in Task 3.1; no other row may be.
    blank_before = set(current["anime_id"][current["title_primary"].map(is_empty)])
    blank = sorted(set(ids[merged["title_primary"].map(is_empty)]) - blank_before)
    if blank:
        problems.append(f"{len(blank)} title(s) have no name, e.g. {blank[:5]}")

    matched = set(current["anime_id"]) & {int(i) for i in fetched_ids}
    replaced = replaced_ids(current, merged)
    if len(replaced) > max_replaced_share * len(matched):
        problems.append(
            f"{len(replaced)} of the {len(matched)} existing titles in the listings had a stored value "
            f"replaced; the limit is {max_replaced_share:.0%}"
        )

    new = merged[~ids.isin(current["anime_id"])]
    if len(new) >= MIN_NEW_ROWS_FOR_FLOORS:
        for column, share in coverage(new).items():
            if share < NEW_ROW_FLOORS[column]:
                problems.append(
                    f"Only {share:.0%} of {len(new)} new titles have a {column}; the floor is {NEW_ROW_FLOORS[column]:.0%}"
                )
    return problems


def artifact_problems(artifacts: Mapping[str, Any], catalog_ids: Iterable[int]) -> list[str]:
    """Synopsis families whose IDs are not exactly the catalog's."""
    expected = {int(i) for i in catalog_ids}
    problems = []
    for family, artifact in artifacts.items():
        found = {int(i) for i in artifact.anime_id_to_row}
        if found != expected:
            problems.append(f"{family}: {len(expected - found)} catalog title(s) missing, {len(found - expected)} unknown")
    return problems


def is_unchanged(report: ChangeReport) -> bool:
    return not (report.added or report.repaired or report.updated)


def needs_new_artifacts(report: ChangeReport) -> bool:
    """The synopsis artifacts depend on title IDs and synopses only."""
    return bool(report.added or report.repaired or report.updated.get("synopsis"))


def render_report(
    current: pd.DataFrame,
    merged: pd.DataFrame,
    rows: Sequence[Mapping[str, Any]],
    report: ChangeReport,
    *,
    listings: Listings,
    cutoffs: Cutoffs,
    problems: Sequence[str],
    today: date,
) -> str:
    """The change report, as Markdown."""
    before = current.set_index("anime_id")
    after = merged.set_index("anime_id")
    fetched = {int(row["anime_id"]): row for row in rows}

    def name(anime_id: int) -> str:
        source = after.loc[anime_id] if anime_id in after.index else fetched[anime_id]
        return f"{_plain(source['title_display'] or source['title_primary'])} ({anime_id})"

    changed = {i for ids in report.updated.values() for i in ids}
    shown: dict[int, list[str]] = {}
    for column, ids in report.updated.items():
        if column in DRIFT_COLUMNS:
            continue
        for i in ids:
            shown.setdefault(i, []).append(_change(column, before.at[i, column], after.at[i, column]))
    drift = sorted(changed - shown.keys())

    seasons = [f"{season} {year}" for year, season in listings.seasons]
    lines = [
        f"# Catalog refresh, {today.isoformat()}",
        "",
        f"- Listings: upcoming ranking and {len(seasons)} season(s)"
        + (f", {seasons[0]} to {seasons[-1]}" if seasons else ""),
        *([f"- Not listed by MAL yet: {', '.join(f'{s} {y}' for y, s in listings.not_listed_yet)}"]
          if listings.not_listed_yet else []),
        f"- Cutoffs: {cutoffs.min_members:,} members; {cutoffs.min_members_upcoming:,} for upcoming titles",
        f"- Catalog: {len(current):,} titles before, {len(merged):,} after",
        f"- Added {len(report.added):,}, repaired {len(report.repaired):,}, updated {len(shown):,}",
        f"- Only score, rank, popularity or members changed: {len(drift):,}",
        f"- Synopsis artifacts: {'rebuild needed' if needs_new_artifacts(report) else 'no change needed'}",
        "",
        "## Validation",
        "",
        *([f"- FAILED: {p}" for p in problems] or ["All gates passed."]),
        "",
    ]
    if report.added:
        new = after.loc[report.added]
        shares = ", ".join(f"{column} {share:.0%}" for column, share in coverage(new).items())
        lines += [
            f"## Added ({len(new):,})", "", f"With a value: {shares}.", "",
            "| Title | Type | Status | Starts | Members |", "| --- | --- | --- | --- | ---: |",
        ]
        for i, row in new.sort_values(["members_count", "anime_id"], ascending=[False, True]).iterrows():
            year = str(row["aired_from"])[:4] if not is_empty(row["aired_from"]) else "–"
            lines.append(f"| {name(int(i))} | {row['type'] or '–'} | {row['status']} | {year} | {row['members_count']:,.0f} |")
        lines.append("")
    sections = [
        ("Repaired", [name(i) for i in report.repaired]),
        ("Updated", [f"{name(i)}: {'; '.join(shown[i])}" for i in sorted(shown)]),
        ("Stored synopsis kept, MAL's is much shorter", [
            f"{name(i)}: {len(before.at[i, 'synopsis'])} characters stored, {len(fetched[i]['synopsis'])} at MAL"
            for i in report.synopsis_kept
        ]),
    ]
    for reason in (SKIP_MUSIC, SKIP_HENTAI):
        above = [i for i in report.skipped.get(reason, []) if cutoffs.met_by(fetched[i])]
        sections.append((f"Excluded above the cutoff: {reason}", [name(i) for i in above]))
    for heading, items in sections:
        if items:
            lines += [f"## {heading} ({len(items):,})", "", *(f"- {item}" for item in items), ""]
    if report.skipped:
        lines += ["## Skipped, by reason", "", *(f"- {r}: {len(i):,}" for r, i in sorted(report.skipped.items())), ""]
    return "\n".join(lines)


def _change(column: str, old: Any, new: Any) -> str:
    if column in ("synopsis", "poster_url"):
        return f"{column} {'filled' if is_empty(old) else 'changed'}"
    return f"{column} {_value(old)} → {_value(new)}"


def _value(value: Any) -> str:
    if is_empty(value):
        return "none"
    if isinstance(value, float):
        return f"{value:g}"
    return _plain(str(value).removesuffix("T00:00:00+00:00"))


def _plain(text: str) -> str:
    """Keep a title from breaking the Markdown around it."""
    text = " ".join(str(text).split())
    for char in "\\|*_`[]<>@":
        text = text.replace(char, "\\" + char if char != "@" else "@\u200b")
    return text
