"""Release-year filter: the slider's limits and the matching rule, shared by every mode.

A year range of ``None`` means the full range, so nothing is filtered and titles with no start date
are shown too. Any narrower range keeps only titles with a known start year inside it. The lowest
slider position means "``YEAR_FILTER_MIN`` and earlier", because the slider cannot go lower.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

YEAR_FILTER_MIN = 1960

YearRange = tuple[int, int]


def start_year(aired_from: Any) -> int | None:
    """Year of a stored start date (``"2026"``, ``"2026-10"`` or a full ISO string)."""
    if isinstance(aired_from, str) and aired_from[:4].isdigit():
        return int(aired_from[:4])
    return None


def catalog_year_limits(metadata: pd.DataFrame) -> YearRange:
    """(lowest, highest) year on the slider; the highest is the latest start year in the catalog."""
    dates = metadata["aired_from"] if "aired_from" in metadata.columns else []
    years = [year for value in dates if (year := start_year(value)) is not None]
    return YEAR_FILTER_MIN, max(years, default=date.today().year)


def narrowed_year_range(selected: YearRange, limits: YearRange) -> YearRange | None:
    """The selected range, or ``None`` when it spans the full limits."""
    low, high = int(selected[0]), int(selected[1])
    return None if low <= limits[0] and high >= limits[1] else (low, high)


def in_year_range(aired_from: Any, year_range: YearRange | None) -> bool:
    if year_range is None:
        return True
    year = start_year(aired_from)
    if year is None or year > year_range[1]:
        return False
    return year >= year_range[0] or year_range[0] <= YEAR_FILTER_MIN


def year_range_label(year_range: YearRange) -> str:
    low, high = year_range
    return f"up to {high}" if low <= YEAR_FILTER_MIN else f"{low}–{high}"
