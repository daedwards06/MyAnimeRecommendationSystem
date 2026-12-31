"""Labels for picking a title by name, when several titles can share one."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

import pandas as pd

from src.app.year_filter import start_year


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def title_names(metadata: pd.DataFrame) -> dict[int, str]:
    """Name of each title by anime_id: the English one if there is one."""
    empty = [None] * len(metadata)
    english = metadata["title_english"] if "title_english" in metadata.columns else empty
    display = metadata["title_display"] if "title_display" in metadata.columns else empty
    names = ((int(i), _text(e) or _text(d)) for i, e, d in zip(metadata["anime_id"], english, display, strict=True))
    return {anime_id: name for anime_id, name in names if name}


def title_labels(metadata: pd.DataFrame) -> dict[int, str]:
    """A unique label for each title by anime_id.

    A name only one title has is its label. Shared names get the type, then also the year, and the
    MAL ID when those do not tell them apart.
    """
    names = title_names(metadata)
    empty = [None] * len(metadata)
    types = metadata["type"] if "type" in metadata.columns else empty
    dates = metadata["aired_from"] if "aired_from" in metadata.columns else empty
    details = {
        int(i): (_text(t), str(start_year(d) or "")) for i, t, d in zip(metadata["anime_id"], types, dates, strict=True)
    }
    ids_by_name: dict[str, list[int]] = defaultdict(list)
    for anime_id, name in names.items():
        ids_by_name[name].append(anime_id)

    labels = dict(names)
    for name, ids in ids_by_name.items():
        if len(ids) == 1:
            continue
        kinds = [details[i][0] for i in ids]
        by_type = all(kinds) and len(set(kinds)) == len(ids)
        parts = {i: [p for p in (details[i][:1] if by_type else details[i]) if p] for i in ids}
        uses = Counter(tuple(p) for p in parts.values())
        for i in ids:
            label = f"{name} ({', '.join(parts[i])})"
            if not parts[i] or uses[tuple(parts[i])] > 1 or label in ids_by_name:
                label = f"{name} ({', '.join([*parts[i], f'MAL {i}'])})"
            labels[i] = label
    return labels


def seed_names(ids: Sequence[int], names: dict[int, str], labels: dict[int, str]) -> list[str]:
    """Names for scoring and headings: plain, because scoring compares title words.

    Two chosen seeds with one name keep their labels, because scoring keys seeds by name.
    """
    uses = Counter(names[i] for i in ids)
    return [names[i] if uses[names[i]] == 1 else labels[i] for i in ids]
