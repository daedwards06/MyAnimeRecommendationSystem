"""Simple methods a new-title model has to beat, scored on the hidden-title benchmark.

Member counts and MAL scores are today's values, so they already reflect how the hidden titles were
received. A title that is new today has no such history: these two baselines, and anything that
reads the same fields, look better here than they would in use.

How matching summarises a list was chosen on 1,000 tuning users per test. Averaging over every
liked title was much weaker overall than averaging over the nearest few, and using only the single
nearest found sequels but did worse on new franchises.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
import pandas as pd

from src.app.metadata_features import _coerce_str_set
from src.eval.new_titles import HIGH_RATING, ModelInputs, Profile, Scorer, random_scorer

NEAREST_LIKED = 5


def _unit_rows(x: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(x, axis=1, keepdims=True)
    return np.divide(x, norms, out=np.zeros_like(x), where=norms > 0)


def genre_theme_vectors(metadata: pd.DataFrame) -> np.ndarray:
    """One unit row per title over genres and themes; rare labels weigh more than common ones."""
    labels = [
        {("genre", g) for g in _coerce_str_set(genres)} | {("theme", t) for t in _coerce_str_set(themes)}
        for genres, themes in zip(metadata["genres"], metadata["themes"])
    ]
    column = {label: i for i, label in enumerate(sorted(set().union(*labels)))}
    x = np.zeros((len(labels), len(column)), dtype=np.float32)
    for row, title_labels in enumerate(labels):
        x[row, [column[label] for label in title_labels]] = 1.0
    return _unit_rows(x * np.log(len(x) / np.maximum(x.sum(axis=0), 1.0)).astype(np.float32))


def _rows(inputs: ModelInputs) -> np.ndarray:
    """Metadata row of each title, indexed by anime ID; -1 where the catalog has no such title."""
    ids = inputs.metadata["anime_id"].to_numpy(dtype=np.int64)
    rows = np.full(ids.max() + 1, -1, dtype=np.int64)
    rows[ids] = np.arange(len(ids))
    return rows


def column_scorer(inputs: ModelInputs, column: str) -> Scorer:
    """Rank by one metadata field: the same order for every user. Missing values rank last."""
    row, values = _rows(inputs), inputs.metadata[column].to_numpy(dtype=np.float64)
    return lambda _profile, candidates: values[row[candidates]]


def liked_titles(profile: Profile) -> list[int]:
    """Titles rated highly, or the user's own top-rated ones when nothing reaches the cutoff."""
    cutoff = min(HIGH_RATING, max(profile.ratings.values()))
    return [a for a, r in profile.ratings.items() if r >= cutoff]


def remembered(scorer: Scorer) -> Scorer:
    """Keep each user's scores, so that methods built on the same matching do not repeat it."""
    seen: dict[tuple[int, bytes], tuple[Profile, np.ndarray]] = {}

    def score(profile: Profile, candidates: np.ndarray) -> np.ndarray:
        key = (profile.user_id, candidates.tobytes())
        if key not in seen or seen[key][0] is not profile:
            seen[key] = (profile, scorer(profile, candidates))
        return seen[key][1]

    return score


def matching_scorer(inputs: ModelInputs, vectors: np.ndarray, nearest: int = NEAREST_LIKED) -> Scorer:
    """Mean cosine similarity between a title and the most similar titles the user liked.

    A title with no vector (no synopsis, or no genre and theme) is unknown, not dissimilar: it is
    returned as missing.
    """
    row, known = _rows(inputs), np.linalg.norm(vectors, axis=1) > 0

    def score(profile: Profile, candidates: np.ndarray) -> np.ndarray:
        ids = np.array(liked_titles(profile), dtype=np.int64)
        liked = row[ids[ids < len(row)]]
        liked = liked[(liked >= 0) & known[liked]]
        at = row[candidates]
        if not len(liked):
            return np.full(len(at), np.nan)
        similarity = vectors[at] @ vectors[liked].T
        n = min(nearest, len(liked))
        top = np.partition(similarity, len(liked) - n, axis=1)[:, len(liked) - n:]
        # Titles with the same labels must tie exactly, or rounding noise would order them.
        return np.where(known[at], top.mean(axis=1).round(5), np.nan)

    return score


def _standardise(scores: np.ndarray) -> np.ndarray:
    """Zero mean and unit spread over one user's candidates; a missing score counts as average."""
    present = ~np.isnan(scores)
    if not present.any() or scores[present].std() == 0:
        return np.zeros(len(scores))
    return np.where(present, (scores - scores[present].mean()) / scores[present].std(), 0.0)


def combined_scorer(*scorers: Scorer) -> Scorer:
    """Equal-weight sum of standardised scores."""
    return lambda profile, candidates: sum(
        _standardise(np.asarray(s(profile, candidates), dtype=np.float64)) for s in scorers
    )


def member_count_scorer(inputs: ModelInputs) -> Scorer:
    return column_scorer(inputs, "members_count")


def mal_score_scorer(inputs: ModelInputs) -> Scorer:
    return column_scorer(inputs, "mal_score")


@lru_cache(maxsize=1)
def synopsis_scorer(inputs: ModelInputs) -> Scorer:
    if inputs.synopsis_vectors is None:
        raise ValueError("Synopsis matching needs ModelInputs.synopsis_vectors")
    raw = inputs.synopsis_vectors
    known = np.linalg.norm(raw, axis=1, keepdims=True) > 0
    # Synopses share a common direction; removing it leaves what sets each one apart.
    mean = raw.sum(axis=0) / max(int(known.sum()), 1)
    return remembered(matching_scorer(inputs, _unit_rows(np.where(known, raw - mean, 0.0).astype(np.float32))))


@lru_cache(maxsize=1)
def genres_themes_scorer(inputs: ModelInputs) -> Scorer:
    return remembered(matching_scorer(inputs, genre_theme_vectors(inputs.metadata)))


def matching_mal_score_scorer(inputs: ModelInputs) -> Scorer:
    return combined_scorer(synopsis_scorer(inputs), genres_themes_scorer(inputs), mal_score_scorer(inputs))


def matching_member_count_scorer(inputs: ModelInputs) -> Scorer:
    """Shows what matching adds to popularity: the fair opponent for a model that reads member count."""
    return combined_scorer(synopsis_scorer(inputs), genres_themes_scorer(inputs), member_count_scorer(inputs))


BASELINES = {
    "random": random_scorer,
    "member_count": member_count_scorer,
    "mal_score": mal_score_scorer,
    "synopsis": synopsis_scorer,
    "genres_themes": genres_themes_scorer,
    "matching+mal_score": matching_mal_score_scorer,
    "matching+member_count": matching_member_count_scorer,
}
