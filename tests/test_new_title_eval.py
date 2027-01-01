"""The hidden-title benchmark: no leakage, and scoring rules that match the plan."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.eval import new_title_baselines as ntb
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


def _inputs(**columns) -> nt.ModelInputs:
    n = len(columns["anime_id"])
    base = dict.fromkeys(nt.FEATURE_COLUMNS, None)
    base |= {"genres": [[]] * n, "themes": [[]] * n, "mal_score": 7.0, "members_count": 1.0}
    vectors = columns.pop("vectors", None)
    metadata = pd.DataFrame(base | columns, index=range(n))
    return nt.build_model_inputs(pd.DataFrame(), metadata, vectors)


def test_every_baseline_scores_the_benchmark(interactions, metadata):
    split, visible, _, cases = _setup(interactions, metadata)
    vectors = np.random.default_rng(1).normal(size=(len(metadata), 8)).astype(np.float32)
    inputs = nt.build_model_inputs(visible, metadata, vectors)
    for name, build in ntb.BASELINES.items():
        table = nt.evaluate(build(inputs), cases, len(split.candidates["tuning"]))
        assert table["ndcg@10"].between(0, 1).all(), name


def test_popularity_and_score_ignore_the_user_and_rank_missing_values_last():
    inputs = _inputs(anime_id=[1, 2, 3], members_count=[10.0, 30.0, 20.0], mal_score=[8.0, np.nan, 9.0])
    ids = np.array([1, 2, 3])
    for profile in (nt.Profile(1, {9: 10.0}, frozenset()), nt.Profile(2, {8: 1.0}, frozenset())):
        assert nt.rank(ntb.member_count_scorer(inputs), profile, ids, 3) == [2, 3, 1]
        assert nt.rank(ntb.mal_score_scorer(inputs), profile, ids, 3) == [3, 1, 2]


def test_genre_matching_follows_liked_titles_and_not_low_or_missing_ratings():
    inputs = _inputs(
        anime_id=[1, 2, 3, 11, 12, 13, 14],
        genres=[["Sports"], ["Horror"], ["Mecha"], ["Sports"], ["Horror"], ["Mecha"], []],
    )
    profile = nt.Profile(1, {1: 9.0, 2: 3.0}, frozenset({3}))
    scores = ntb.genres_themes_scorer(inputs)(profile, np.array([11, 12, 13, 14]))
    assert scores[0] == pytest.approx(1.0)
    assert scores[1] == scores[2] == 0
    assert np.isnan(scores[3])


def test_liked_titles_fall_back_to_the_users_own_best():
    assert ntb.liked_titles(nt.Profile(1, {1: 10.0, 2: 8.0, 3: 7.0}, frozenset())) == [1, 2]
    assert ntb.liked_titles(nt.Profile(1, {1: 6.0, 2: 4.0}, frozenset())) == [1]


def test_matching_averages_only_the_nearest_liked_titles():
    vectors = np.array([[1, 0], [1, 0], [0, 1], [0, 1], [0, 1], [1, 0]], dtype=np.float32)
    inputs = _inputs(anime_id=[1, 2, 3, 4, 5, 10])
    profile = nt.Profile(1, dict.fromkeys([1, 2, 3, 4, 5], 9.0), frozenset())
    assert ntb.matching_scorer(inputs, vectors, nearest=2)(profile, np.array([10])) == pytest.approx([1.0])
    assert ntb.matching_scorer(inputs, vectors, nearest=5)(profile, np.array([10])) == pytest.approx([0.4])


def test_a_missing_score_counts_as_average_in_a_combination():
    a, b = np.array([1.0, np.nan, 3.0]), np.array([5.0, 5.0, 5.0])
    combined = ntb.combined_scorer(lambda _p, _c: a, lambda _p, _c: b)
    assert combined(nt.Profile(1, {1: 9.0}, frozenset()), np.arange(3)) == pytest.approx([-1.0, 0.0, 1.0])


def test_align_vectors_follows_the_catalog_and_leaves_gaps_at_zero():
    out = nt.align_vectors([3, 7, 1], np.array([[1.0, 1.0], [3.0, 3.0]]), {1: 0, 3: 1})
    assert out.tolist() == [[3, 3], [0, 0], [1, 1]]
    with pytest.raises(ValueError):
        _inputs(anime_id=[1, 2], vectors=np.zeros((3, 2)))


def test_paired_difference_refuses_different_users():
    a = pd.DataFrame({"bucket": "all", "user_id": [1, 2], "ndcg@10": [0.5, 0.7]})
    assert nt.paired_difference(a, a.assign(**{"ndcg@10": [0.4, 0.6]}), "ndcg@10") == pytest.approx((0.1, 0.1, 0.1))
    with pytest.raises(ValueError):
        nt.paired_difference(a, a.assign(user_id=[2, 1]), "ndcg@10")


def test_profile_size_bands_and_sampling():
    sizes = pd.Series([1, 4, 5, 19, 20, 199, 200, 5000], index=range(8))
    assert nt.profile_band(sizes).tolist() == ["1-4", "1-4", "5-9", "10-19", "20-49", "100-199", "200+", "200+"]
    assert len(nt.sample_by_profile_size(sizes, 1)) == 6


def test_remembered_scores_are_reused_only_for_the_same_profile_and_titles():
    calls = []
    scorer = ntb.remembered(lambda p, c: calls.append(p) or np.full(len(c), p.ratings[1]))
    first, second = nt.Profile(1, {1: 9.0}, frozenset()), nt.Profile(1, {1: 4.0}, frozenset())
    ids = np.array([5, 6])
    assert scorer(first, ids).tolist() == scorer(first, ids).tolist() == [9.0, 9.0]
    assert len(calls) == 1
    assert scorer(first, ids[:1]).tolist() == [9.0]
    assert scorer(second, ids).tolist() == [4.0, 4.0]
