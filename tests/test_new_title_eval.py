"""The hidden-title benchmark: no leakage, and scoring rules that match the plan."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.eval import new_titles as nt
from src.eval.metrics import ndcg_at_k, ndcg_at_k_all_relevant

N_TITLES = 120
N_NEW = 40


@pytest.fixture(scope="module")
def metadata() -> pd.DataFrame:
    ids = np.arange(1, N_TITLES + 1)
    is_new = ids > N_TITLES - N_NEW
    df = pd.DataFrame({
        "anime_id": ids,
        "title_primary": [f"Title{i} Alpha{i}" for i in ids],
        "synopsis": "text",
        "genres": [["Action"] for _ in ids],
        "themes": [[] for _ in ids],
        "demographics": [[] for _ in ids],
        "studios": [[] for _ in ids],
        "source_material": "Manga",
        "type": "TV",
        "mal_score": 7.0,
        "members_count": 1000.0,
        "aired_from": np.where(is_new, "2015-04-01T00:00:00+00:00", "2005-04-01T00:00:00+00:00"),
        "mean_rating": 9.9,
        "num_ratings": 5,
    })
    df["title_display"] = df["title_primary"]
    df.loc[df["anime_id"] == 120, "type"] = "Music"
    df.loc[df["anime_id"] == 117, "type"] = "CM"
    df.loc[df["anime_id"] == 116, "type"] = "PV"
    df.at[118, "genres"] = ["Action", "Ecchi"]
    df.loc[df["anime_id"] == 118, "title_display"] = "Title118 Recap"
    return df


@pytest.fixture(scope="module")
def interactions() -> pd.DataFrame:
    rng = np.random.default_rng(0)
    rows = [
        (user, int(title), int(rng.choice([0, 5, 8, 10])))
        for user in range(1, 61)
        for title in rng.choice(np.arange(1, N_TITLES + 1), 50, replace=False)
    ]
    return pd.DataFrame(rows, columns=["user_id", "anime_id", "rating"])


def _setup(interactions, metadata, test="newest", set_name="tuning"):
    split = nt.split_titles(range(1, N_TITLES + 1), metadata, test)
    users = nt.split_users(interactions["user_id"])
    cohort = nt.eligible_users(interactions, split, set_name, users[set_name])
    visible = nt.visible_rows(interactions, split)
    profiles = nt.build_profiles(visible, cohort)
    links = nt.franchise_links(metadata, split.candidates[set_name])
    return split, visible, profiles, nt.build_cases(interactions, split, set_name, profiles, links)


def test_newest_split_hides_every_title_from_the_cutoff_on(metadata):
    split = nt.split_titles(range(1, N_TITLES + 1), metadata, "newest")
    assert split.masked == set(range(81, 121))


def test_random_split_ranks_as_many_titles_as_the_newest_split(metadata):
    newest = nt.split_titles(range(1, N_TITLES + 1), metadata, "newest")
    rand = nt.split_titles(range(1, N_TITLES + 1), metadata, "random")
    assert sum(map(len, rand.candidates.values())) == sum(map(len, newest.candidates.values()))
    assert min(rand.masked) < 81


@pytest.mark.parametrize("test", nt.TESTS)
def test_candidates_exclude_promos_and_what_the_app_never_shows(metadata, test):
    split = nt.split_titles(range(1, N_TITLES + 1), metadata, test)
    ranked = split.candidates["tuning"] | split.candidates["final"]
    assert ranked <= split.masked
    assert not ranked & {116, 117, 118, 119, 120}


@pytest.mark.parametrize("test", nt.TESTS)
def test_tuning_and_final_share_no_title_and_no_user(interactions, metadata, test):
    split = nt.split_titles(range(1, N_TITLES + 1), metadata, test)
    users = nt.split_users(interactions["user_id"])
    assert not split.candidates["tuning"] & split.candidates["final"]
    assert not set(users["tuning"]) & set(users["final"])
    assert set(users["tuning"]) | set(users["final"]) == set(interactions["user_id"])


@pytest.mark.parametrize("test", nt.TESTS)
def test_split_is_deterministic(metadata, test):
    ids = range(1, N_TITLES + 1)
    assert nt.split_titles(ids, metadata, test) == nt.split_titles(ids, metadata, test)


@pytest.mark.parametrize("test", nt.TESTS)
@pytest.mark.parametrize("set_name", nt.SETS)
def test_no_hidden_title_reaches_training_or_profiles(interactions, metadata, test, set_name):
    split, visible, profiles, _ = _setup(interactions, metadata, test, set_name)
    assert profiles
    assert not set(nt.build_model_inputs(visible, metadata).train["anime_id"]) & split.masked
    for profile in profiles.values():
        assert not (set(profile.ratings) | profile.watched_unscored) & split.masked


@pytest.mark.parametrize("test", nt.TESTS)
def test_changing_hidden_ratings_changes_no_model_input(interactions, metadata, test):
    split = nt.split_titles(range(1, N_TITLES + 1), metadata, test)
    hidden = interactions["anime_id"].isin(split.masked)
    altered = interactions.copy()
    altered.loc[hidden, "rating"] = 10 - altered.loc[hidden, "rating"]
    altered = altered.drop(altered.index[hidden][::3])
    everyone = interactions["user_id"].unique()

    before, after = (nt.visible_rows(df, split) for df in (interactions, altered))
    a, b = nt.build_model_inputs(before, metadata), nt.build_model_inputs(after, metadata)
    pd.testing.assert_frame_equal(a.train, b.train)
    pd.testing.assert_frame_equal(a.metadata, b.metadata)
    assert nt.build_profiles(before, everyone) == nt.build_profiles(after, everyone)


def test_features_hold_no_column_derived_from_ratings_or_air_date(interactions, metadata):
    columns = set(nt.build_model_inputs(interactions, metadata).metadata.columns)
    assert columns == set(nt.FEATURE_COLUMNS)
    assert not columns & {"mean_rating", "num_ratings", "popularity", "aired_from"}


def test_scorer_is_handed_only_the_profile_and_unlabelled_candidates(interactions, metadata):
    split, _, _, cases = _setup(interactions, metadata)
    calls = []

    def spy(profile, candidates):
        calls.append((profile, candidates))
        return np.zeros(len(candidates))

    nt.evaluate(spy, cases, len(split.candidates["tuning"]))
    assert calls
    for profile, candidates in calls:
        assert not (set(profile.ratings) | profile.watched_unscored) & split.masked
        assert set(candidates.tolist()) <= split.candidates["tuning"]


def test_zero_rating_is_neither_a_success_nor_a_mistake(interactions, metadata):
    split, _, profiles, cases = _setup(interactions, metadata)
    seen_unscored = 0
    for case in cases:
        rows = interactions[
            (interactions["user_id"] == case.profile.user_id)
            & interactions["anime_id"].isin(split.candidates["tuning"])
        ]
        ranked = set(case.candidates["all"].tolist())
        unscored = set(rows.loc[rows["rating"] == 0, "anime_id"])
        seen_unscored += len(unscored)
        assert not unscored & ranked
        assert set(rows.loc[rows["rating"] == 5, "anime_id"]) <= ranked
        assert case.relevant["all"] == set(rows.loc[rows["rating"] >= nt.HIGH_RATING, "anime_id"])
    assert seen_unscored
    assert all(min(p.ratings.values()) > 0 for p in profiles.values())
    assert any(p.watched_unscored for p in profiles.values())


def test_franchise_buckets_partition_the_candidates():
    split = nt.TitleSplit("newest", frozenset({10, 11}), {"tuning": frozenset({10, 11}), "final": frozenset()})
    profile = nt.Profile(1, {1: 9.0}, frozenset({2}))
    rows = pd.DataFrame({"user_id": [1, 1], "anime_id": [10, 11], "rating": [9, 8]})
    case, = nt.build_cases(rows, split, "tuning", {1: profile}, {10: {2}, 11: {3}})
    assert case.candidates["known_franchise"].tolist() == [10]
    assert case.candidates["new_franchise"].tolist() == [11]
    assert case.relevant == {"all": {10, 11}, "known_franchise": {10}, "new_franchise": {11}}


def test_franchise_links_follow_titles_not_single_common_words():
    titles = {
        1: "Fate/Zero", 2: "Fate/stay night", 3: "Naruto", 4: "The Last: Naruto the Movie",
        5: "One Piece", 6: "One Piece Film: Gold", 7: "One Punch Man", 8: "Eat-Man",
        9: "Teekyuu", 10: "Teekyuu 7",
    }
    titles |= {100 + i: f"One Filler{i} Man" for i in range(600)}
    df = pd.DataFrame({"anime_id": list(titles), "title_primary": list(titles.values())})
    links = nt.franchise_links(df, [2, 4, 6, 7, 10])
    assert links == {2: {1}, 4: {3}, 6: {5}, 7: set(), 10: {9}}


def test_ndcg_penalises_missed_relevant_titles():
    assert ndcg_at_k([1, 8, 9], {1, 2, 3}, 3) == 1.0
    assert ndcg_at_k_all_relevant([1, 8, 9], {1, 2, 3}, 3) == pytest.approx(1 / (1 + 1 / np.log2(3) + 0.5))
    assert ndcg_at_k_all_relevant([1, 2, 3], {1, 2, 3}, 3) == pytest.approx(1.0)
    assert ndcg_at_k_all_relevant([1], set(), 3) == 0.0


@pytest.mark.parametrize("ranked", [[7, 1, 2], [1, 7, 2], [1, 2, 3]])
def test_ndcg_variants_agree_with_one_relevant_title(ranked):
    assert ndcg_at_k_all_relevant(ranked, {7}, 3) == pytest.approx(ndcg_at_k(ranked, {7}, 3))


def test_ties_are_not_broken_by_id_and_missing_scores_rank_last():
    ids = np.arange(1, 101)
    tied = nt.rank(lambda _p, c: np.zeros(len(c)), nt.Profile(1, {}, frozenset()), ids, 10)
    assert tied != list(range(1, 11))
    scored = nt.rank(lambda _p, c: np.where(c == 5, 1.0, np.nan), nt.Profile(1, {}, frozenset()), ids, 1)
    assert scored == [5]


def test_perfect_scorer_beats_chance(interactions, metadata):
    split, visible, _, cases = _setup(interactions, metadata)
    truth = {c.profile.user_id: c.relevant["all"] for c in cases}
    n = len(split.candidates["tuning"])
    best = nt.evaluate(lambda p, c: np.isin(c, list(truth[p.user_id])).astype(float), cases, n)
    chance = nt.evaluate(nt.random_scorer(nt.build_model_inputs(visible, metadata)), cases, n)
    assert best["ndcg@10"].iloc[0] == pytest.approx(1.0)
    assert chance["ndcg@10"].iloc[0] < 0.9
