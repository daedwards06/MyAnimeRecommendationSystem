"""Hidden-title benchmark: can a title with no ratings be matched to a user's taste?

Titles that do have ratings are hidden from every model input and then ranked for users who
rated them. The main test hides the newest titles (`newest`), because real new titles are newer
than the ratings; a second test hides random titles (`random`).

Leakage rule: a model only ever receives `ModelInputs` and `Profile`, and both are built from
rows whose title is not hidden. Hidden rows reach `build_cases`, which only scores.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.app.constants import FRANCHISE_STRONG_MATCH_MIN_SEED_LEN
from src.app.franchise_cap import _normalize_phrase
from src.app.quality_filters import BLACKLIST_IDS, build_ranked_candidate_hygiene_exclude_ids
from src.app.scoring_pipeline import _BANNED_DISPLAY_GENRES_LOWER, _parse_genres_to_lower_set, _title_tokens
from src.eval.bootstrap import bootstrap_mean_ci
from src.eval.metrics import ndcg_at_k_all_relevant, recall_at_k
from src.eval.splits import sample_user_ids
from src.models.constants import RANDOM_SEED

NEWEST_FROM_YEAR = 2014
# 8 is "Very Good" on MAL's scale and the cutoff reports/mf_diagnostic.md already calls "liked".
# The average scored rating is 7.8, so 7 would count a below-average rating as a success.
HIGH_RATING = 8
# Commercials and promo videos. The app does not block them, but the catalog refresh never adds
# them (src/data/catalog_merge.py), so no real new title is one.
PROMO_TYPES = ("CM", "PV")
TESTS = ("newest", "random")
SETS = ("tuning", "final")
BUCKETS = ("all", "known_franchise", "new_franchise")

# The only metadata a model may read. Columns derived from the ratings table (num_ratings,
# mean_rating, popularity) would leak hidden ratings; the air date is left out because every
# real new title lies outside the range a model could learn from.
FEATURE_COLUMNS = (
    "anime_id", "title_primary", "synopsis", "genres", "themes", "demographics", "studios",
    "source_material", "type", "mal_score", "members_count",
)

# How rare a run of leading title words must be, as summed log(N / titles containing the word),
# before two titles that share it count as one franchise. 5.5 is about 45 titles of 11,000.
FRANCHISE_KEY_MIN_IDF = 5.5


@dataclass(frozen=True)
class TitleSplit:
    test: str
    masked: frozenset[int]
    """Every title removed from training and profiles, including ones that are never ranked."""
    candidates: dict[str, frozenset[int]]
    """Set name -> hidden titles ranked for that set's users."""


@dataclass(frozen=True)
class ModelInputs:
    """Everything a model may be fit on."""

    train: pd.DataFrame
    metadata: pd.DataFrame


@dataclass(frozen=True)
class Profile:
    """What a model may know about the user it is ranking for."""

    user_id: int
    ratings: dict[int, float]
    """Scored titles only (1-10)."""
    watched_unscored: frozenset[int]
    """Titles stored with rating 0: watched, not scored. Not a dislike."""


@dataclass(frozen=True)
class EvalCase:
    profile: Profile
    candidates: dict[str, np.ndarray] = field(repr=False)
    """Bucket -> titles to rank."""
    relevant: dict[str, set[int]] = field(repr=False)


Scorer = Callable[[Profile, np.ndarray], np.ndarray]


def eligible_title_ids(metadata: pd.DataFrame) -> set[int]:
    """Titles the app can show in a ranked list, by its own rules, minus promo types."""
    excluded = build_ranked_candidate_hygiene_exclude_ids(metadata) | set(BLACKLIST_IDS)
    banned = metadata["genres"].map(lambda g: bool(_parse_genres_to_lower_set(g) & _BANNED_DISPLAY_GENRES_LOWER))
    promo = metadata["type"].isin(PROMO_TYPES)
    return set(metadata.loc[~banned & ~promo, "anime_id"].astype(int)) - excluded


def split_titles(
    rated_ids: Iterable[int],
    metadata: pd.DataFrame,
    test: str,
    seed: int = RANDOM_SEED,
) -> TitleSplit:
    """Choose the hidden titles and halve the rankable ones into a tuning and a final set."""
    rated = metadata[metadata["anime_id"].isin(set(rated_ids))]
    eligible = eligible_title_ids(rated)
    year = pd.to_datetime(rated["aired_from"], errors="coerce", utc=True).dt.year
    newest = set(rated.loc[year >= NEWEST_FROM_YEAR, "anime_id"].astype(int))
    rng = np.random.default_rng(seed)
    if test == "newest":
        masked = newest
        ranked = np.array(sorted(newest & eligible), dtype=np.int64)
    elif test == "random":
        ranked = rng.choice(np.array(sorted(eligible), dtype=np.int64), len(newest & eligible), replace=False)
        masked = set(ranked.tolist())
    else:
        raise ValueError(f"Unknown test: {test}. Use one of {TESTS}.")
    ranked = rng.permutation(ranked)
    half = len(ranked) // 2
    return TitleSplit(
        test=test,
        masked=frozenset(masked),
        candidates={"tuning": frozenset(ranked[:half].tolist()), "final": frozenset(ranked[half:].tolist())},
    )


def split_users(user_ids: Iterable[int], seed: int = RANDOM_SEED) -> dict[str, np.ndarray]:
    """Halve all users, so no user is ever scored in both sets."""
    users = np.random.default_rng(seed).permutation(np.unique(np.asarray(user_ids)))
    half = len(users) // 2
    return {"tuning": np.sort(users[:half]), "final": np.sort(users[half:])}


def visible_rows(interactions: pd.DataFrame, split: TitleSplit) -> pd.DataFrame:
    """Interactions with every hidden title removed: the only rows a model may see."""
    return interactions[~interactions["anime_id"].isin(split.masked)]


def build_model_inputs(visible: pd.DataFrame, metadata: pd.DataFrame) -> ModelInputs:
    return ModelInputs(train=visible, metadata=metadata[list(FEATURE_COLUMNS)].reset_index(drop=True))


def build_profiles(visible: pd.DataFrame, user_ids: Iterable[int]) -> dict[int, Profile]:
    rows = visible[visible["user_id"].isin(set(user_ids))]
    profiles = {}
    for uid, group in rows.groupby("user_id"):
        ids, ratings = group["anime_id"].tolist(), group["rating"].tolist()
        profiles[int(uid)] = Profile(
            user_id=int(uid),
            ratings={int(i): float(r) for i, r in zip(ids, ratings) if r > 0},
            watched_unscored=frozenset(int(i) for i, r in zip(ids, ratings) if r <= 0),
        )
    return profiles


def franchise_links(metadata: pd.DataFrame, hidden_ids: Iterable[int]) -> dict[int, set[int]]:
    """Hidden title -> other titles that look like the same franchise, from titles alone.

    The catalog has no relations data. The app's own rule compares a title with one seed; against
    a whole watch list its word overlap links almost everything (*One Punch Man* to *Eat-Man*).
    Two titles are linked here when they open with the same distinctive words, or when one full
    title appears as a phrase inside the other (the app's strong match).
    """
    titles = dict(zip(metadata["anime_id"].astype(int), metadata["title_primary"].fillna("").astype(str)))
    norms = {i: _normalize_phrase(t) for i, t in titles.items()}
    words = {i: [w for w in n.split() if w in keep] for i, n in norms.items() for keep in [_title_tokens(n)]}
    df = Counter(w for ws in words.values() for w in set(ws))

    by_key: dict[tuple[str, ...], set[int]] = defaultdict(set)
    keys: dict[int, tuple[str, ...]] = {}
    for i, ws in words.items():
        total = 0.0
        for n, w in enumerate(ws, start=1):
            total += np.log(len(titles) / df[w])
            if total >= FRANCHISE_KEY_MIN_IDF:
                keys[i] = tuple(ws[:n])
                by_key[keys[i]].add(i)
                break

    by_norm: dict[str, set[int]] = defaultdict(set)
    for i, n in norms.items():
        if len(n) >= FRANCHISE_STRONG_MATCH_MIN_SEED_LEN:
            by_norm[n].add(i)

    hidden = [int(i) for i in hidden_ids if int(i) in titles]
    hidden_set = set(hidden)
    links = {i: set(by_key.get(keys.get(i, ()), set())) for i in hidden}
    for i, n in norms.items():
        parts = n.split()
        for a in range(len(parts)):
            for b in range(a + 1, len(parts) + 1):
                for j in by_norm.get(" ".join(parts[a:b]), ()):
                    if i in hidden_set:
                        links[i].add(j)
                    if j in hidden_set:
                        links[j].add(i)
    return {i: linked - {i} for i, linked in links.items()}


def eligible_users(
    interactions: pd.DataFrame,
    split: TitleSplit,
    set_name: str,
    users: np.ndarray,
) -> list[int]:
    """Users of one set with a scored visible title and a highly rated title among its candidates."""
    rows = interactions[interactions["rating"] > 0]
    is_masked = rows["anime_id"].isin(split.masked)
    relevant = rows["anime_id"].isin(split.candidates[set_name]) & (rows["rating"] >= HIGH_RATING)
    both = np.intersect1d(rows.loc[~is_masked, "user_id"].unique(), rows.loc[relevant, "user_id"].unique())
    return np.intersect1d(both, users).tolist()


def build_cases(
    interactions: pd.DataFrame,
    split: TitleSplit,
    set_name: str,
    profiles: dict[int, Profile],
    links: dict[int, set[int]],
) -> list[EvalCase]:
    """Attach the hidden ratings to each profile, for scoring only.

    A hidden title the user watched without scoring is dropped from that user's list: ranking it
    is neither a success nor a mistake. Each franchise bucket ranks only its own titles.
    """
    pool = np.array(sorted(split.candidates[set_name]), dtype=np.int64)
    rows = interactions[interactions["user_id"].isin(set(profiles)) & interactions["anime_id"].isin(pool)]
    truth: dict[int, dict[int, float]] = defaultdict(dict)
    for uid, aid, rating in zip(rows["user_id"].tolist(), rows["anime_id"].tolist(), rows["rating"].tolist()):
        truth[uid][aid] = rating

    cases = []
    for uid, profile in profiles.items():
        rated = truth.get(uid, {})
        unscored = [a for a, r in rated.items() if r <= 0]
        ids = pool[~np.isin(pool, unscored)]
        history = set(profile.ratings) | profile.watched_unscored
        known = np.array([not links.get(a, set()).isdisjoint(history) for a in ids.tolist()], dtype=bool)
        liked = {a for a, r in rated.items() if r >= HIGH_RATING}
        candidates = {"all": ids, "known_franchise": ids[known], "new_franchise": ids[~known]}
        cases.append(EvalCase(
            profile=profile,
            candidates=candidates,
            relevant={b: liked & set(c.tolist()) for b, c in candidates.items()},
        ))
    return cases


def rank(scorer: Scorer, profile: Profile, candidates: np.ndarray, k: int, seed: int = RANDOM_SEED) -> list[int]:
    """Top k by score. Ties are broken at random: ID order would favour older, better-known titles."""
    ids = np.random.default_rng([seed, profile.user_id]).permutation(candidates)
    scores = np.asarray(scorer(profile, ids), dtype=np.float64)
    if scores.shape != ids.shape:
        raise ValueError(f"scorer returned shape {scores.shape} for {ids.shape} candidates")
    scores = np.where(np.isnan(scores), -np.inf, scores)
    return ids[np.argsort(-scores, kind="stable")[:k]].tolist()


def evaluate(scorer: Scorer, cases: list[EvalCase], n_candidates: int, k: int = 10) -> pd.DataFrame:
    """One row per franchise bucket, over the users with a highly rated title in that bucket."""
    out = []
    for bucket in BUCKETS:
        scored = [c for c in cases if c.relevant[bucket]]
        if not scored:
            continue
        lists = [rank(scorer, c.profile, c.candidates[bucket], k) for c in scored]
        ndcg = [ndcg_at_k_all_relevant(r, c.relevant[bucket], k) for r, c in zip(lists, scored)]
        recall = [recall_at_k(r, c.relevant[bucket], k) for r, c in zip(lists, scored)]
        row = {"bucket": bucket, "users": len(scored)}
        row["titles_ranked"] = float(np.mean([len(c.candidates[bucket]) for c in scored]))
        row["relevant"] = float(np.mean([len(c.relevant[bucket]) for c in scored]))
        for name, values in ((f"ndcg@{k}", ndcg), (f"recall@{k}", recall)):
            row[name], row[f"{name}_low"], row[f"{name}_high"] = bootstrap_mean_ci(values)
        row["share_shown"] = len({a for r in lists for a in r}) / n_candidates
        out.append(row)
    return pd.DataFrame(out)


def sample_cohort(user_ids: list[int], n: int, seed: int = RANDOM_SEED) -> list[int]:
    return sorted(sample_user_ids(user_ids, n, seed))


def random_scorer(inputs: ModelInputs, seed: int = RANDOM_SEED) -> Scorer:
    """Chance level: what the metrics give a method that knows nothing."""

    def score(profile: Profile, candidates: np.ndarray) -> np.ndarray:
        return np.random.default_rng([seed, profile.user_id, 1]).random(len(candidates))

    return score
