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
from itertools import pairwise

import numpy as np
import pandas as pd

from src.app.constants import FRANCHISE_STRONG_MATCH_MIN_SEED_LEN
from src.app.franchise_cap import _normalize_phrase
from src.app.quality_filters import BLACKLIST_IDS, build_ranked_candidate_hygiene_exclude_ids
from src.app.scoring_pipeline import _BANNED_DISPLAY_GENRES_LOWER, _parse_genres_to_lower_set, _title_tokens
from src.eval.bootstrap import bootstrap_mean_ci, paired_bootstrap_diff_ci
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
# Lower bounds of the profile-size bands, in scored titles.
PROFILE_BANDS = (1, 5, 10, 20, 50, 100, 200)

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


@dataclass(frozen=True, eq=False)
class ModelInputs:
    """Everything a model may be fit on. Compared by identity, so a scorer built from it can be cached."""

    train: pd.DataFrame
    metadata: pd.DataFrame
    synopsis_vectors: np.ndarray | None = None
    """Aligned to `metadata` rows; zeros where a title has no synopsis."""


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


def build_model_inputs(
    visible: pd.DataFrame,
    metadata: pd.DataFrame,
    synopsis_vectors: np.ndarray | None = None,
) -> ModelInputs:
    if synopsis_vectors is not None and len(synopsis_vectors) != len(metadata):
        raise ValueError(f"{len(synopsis_vectors)} synopsis vectors for {len(metadata)} titles")
    return ModelInputs(
        train=visible,
        metadata=metadata[list(FEATURE_COLUMNS)].reset_index(drop=True),
        synopsis_vectors=synopsis_vectors,
    )


def align_vectors(anime_ids: Iterable[int], vectors: np.ndarray, id_to_row: dict[int, int]) -> np.ndarray:
    """Reorder an artifact's rows to match `anime_ids`; titles it lacks get zeros."""
    ids = [int(a) for a in anime_ids]
    out = np.zeros((len(ids), vectors.shape[1]), dtype=np.float32)
    present = [i for i, a in enumerate(ids) if a in id_to_row]
    out[present] = vectors[[id_to_row[ids[i]] for i in present]]
    return out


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


def _checked_scores(scorer: Scorer, profile: Profile, ids: np.ndarray) -> np.ndarray:
    scores = np.asarray(scorer(profile, ids), dtype=np.float64)
    if scores.shape != ids.shape:
        raise ValueError(f"scorer returned shape {scores.shape} for {ids.shape} candidates")
    return scores


def rank(scorer: Scorer, profile: Profile, candidates: np.ndarray, k: int, seed: int = RANDOM_SEED) -> list[int]:
    """Top k by score. Ties are broken at random: ID order would favour older, better-known titles."""
    ids = np.random.default_rng([seed, profile.user_id]).permutation(candidates)
    scores = _checked_scores(scorer, profile, ids)
    scores = np.where(np.isnan(scores), -np.inf, scores)
    return ids[np.argsort(-scores, kind="stable")[:k]].tolist()


def score_users(scorer: Scorer, cases: list[EvalCase], k: int = 10) -> pd.DataFrame:
    """One row per user and franchise bucket, for users with a highly rated title in that bucket.

    Each user's titles are scored once, together; a bucket ranks its own titles by those scores.
    """
    out = []
    for c in cases:
        everything = np.sort(c.candidates["all"])
        scores = _checked_scores(scorer, c.profile, everything)
        for bucket in BUCKETS:
            relevant = c.relevant[bucket]
            if not relevant:
                continue
            shown = rank(lambda _p, ids, e=everything, s=scores: s[np.searchsorted(e, ids)],
                         c.profile, c.candidates[bucket], k)
            out.append({
                "bucket": bucket,
                "user_id": c.profile.user_id,
                "profile_size": len(c.profile.ratings),
                "titles_ranked": len(c.candidates[bucket]),
                "relevant": len(relevant),
                f"ndcg@{k}": ndcg_at_k_all_relevant(shown, relevant, k),
                f"recall@{k}": recall_at_k(shown, relevant, k),
                "shown": shown,
            })
    return pd.DataFrame(out)


def summarise(per_user: pd.DataFrame, n_candidates: int, k: int = 10) -> pd.DataFrame:
    """One row per franchise bucket, with 95% intervals over users."""
    out = []
    for bucket in BUCKETS:
        group = per_user[per_user["bucket"] == bucket]
        if group.empty:
            continue
        row = {"bucket": bucket, "users": len(group)}
        row["titles_ranked"], row["relevant"] = group["titles_ranked"].mean(), group["relevant"].mean()
        for name in (f"ndcg@{k}", f"recall@{k}"):
            row[name], row[f"{name}_low"], row[f"{name}_high"] = bootstrap_mean_ci(group[name].to_numpy())
        row["share_shown"] = len({a for shown in group["shown"] for a in shown}) / n_candidates
        out.append(row)
    return pd.DataFrame(out)


def evaluate(scorer: Scorer, cases: list[EvalCase], n_candidates: int, k: int = 10) -> pd.DataFrame:
    return summarise(score_users(scorer, cases, k), n_candidates, k)


def paired_difference(a: pd.DataFrame, b: pd.DataFrame, metric: str) -> tuple[float, float, float]:
    """Mean of a - b with its 95% interval, over the same users in the same order."""
    keys = ["bucket", "user_id"]
    if a[keys].to_numpy().tolist() != b[keys].to_numpy().tolist():
        raise ValueError("the two methods were not scored on the same users")
    return paired_bootstrap_diff_ci(a[metric].to_numpy(), b[metric].to_numpy())


def profile_band(sizes: pd.Series) -> pd.Series:
    """Label each profile size with its band, such as "10-19"."""
    labels = [f"{a}-{b - 1}" for a, b in pairwise(PROFILE_BANDS)] + [f"{PROFILE_BANDS[-1]}+"]
    return pd.cut(sizes, [*PROFILE_BANDS, np.inf], right=False, labels=labels)


def sample_by_profile_size(sizes: pd.Series, n_per_band: int, seed: int = RANDOM_SEED) -> list[int]:
    """Up to `n_per_band` users from each band. A plain sample holds too few small profiles to judge them.

    `sizes` maps user ID to the number of scored visible titles.
    """
    bands = profile_band(sizes)
    return sorted(u for band in bands.cat.categories
                  for u in sample_user_ids(sizes.index[bands == band].tolist(), n_per_band, seed))


def sample_cohort(user_ids: list[int], n: int, seed: int = RANDOM_SEED) -> list[int]:
    return sorted(sample_user_ids(user_ids, n, seed))


def random_scorer(inputs: ModelInputs, seed: int = RANDOM_SEED) -> Scorer:
    """Chance level: what the metrics give a method that knows nothing."""

    def score(profile: Profile, candidates: np.ndarray) -> np.ndarray:
        return np.random.default_rng([seed, profile.user_id, 1]).random(len(candidates))

    return score
