"""The release-year filter follows the catalog and behaves the same in every mode."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

import app.pipeline_runner as runner
from app.sidebar import SidebarResult
from src.app.scoring_pipeline import ScoringContext, apply_post_filters, run_browse_pipeline
from src.app.year_filter import (
    catalog_year_limits,
    in_year_range,
    narrowed_year_range,
    start_year,
    year_range_label,
)

LIMITS = (1960, 2027)
# IDs: 1 = before the slider starts, 2 = mid-range, 3 and 4 = after the old 2025 limit, 5 to 7 = no date.
STARTS = {
    1: "1931-01-01T00:00:00+00:00", 2: "2011-04-06T00:00:00+00:00", 3: "2026-10", 4: "2027",
    5: None, 6: float("nan"), 7: "",
}
CATALOG = pd.DataFrame(
    {
        "anime_id": list(STARTS),
        "genres": ["Action"] * len(STARTS),
        "type": ["TV"] * len(STARTS),
        "mal_score": [8.0] * len(STARTS),
        "aired_from": pd.Series(list(STARTS.values()), dtype=object),
    }
)


@pytest.mark.parametrize("value, year", [
    ("2026", 2026), ("2026-10", 2026), ("2011-04-06T00:00:00+00:00", 2011),
    ("", None), ("soon", None), (None, None), (float("nan"), None),
])
def test_start_year(value, year):
    assert start_year(value) == year


def test_upper_limit_is_the_latest_start_year():
    assert catalog_year_limits(CATALOG) == LIMITS


@pytest.mark.parametrize("metadata", [pd.DataFrame({"anime_id": [1]}), pd.DataFrame({"aired_from": [None]})])
def test_upper_limit_without_any_dates_is_the_current_year(metadata):
    assert catalog_year_limits(metadata) == (1960, date.today().year)


def test_only_the_full_range_means_no_filter():
    assert narrowed_year_range(LIMITS, LIMITS) is None
    assert narrowed_year_range((2000, 2027), LIMITS) == (2000, 2027)
    assert narrowed_year_range((1960, 2026), LIMITS) == (1960, 2026)
    assert all(in_year_range(value, None) for value in STARTS.values())


def test_label_says_when_the_lower_end_is_open():
    assert year_range_label((1960, 2015)) == "up to 2015"
    assert year_range_label((1961, 2015)) == "1961–2015"


def _ranked(year_range):
    recs = [{"anime_id": aid, "score": 1.0} for aid in STARTS]
    return apply_post_filters(recs, ScoringContext(metadata=CATALOG, bundle={}, year_range=year_range))


def _browse(year_range):
    ctx = ScoringContext(
        metadata=CATALOG, bundle={}, browse_mode=True, genre_filter=["Action"], year_range=year_range
    )
    return run_browse_pipeline(ctx).ranked_items


# Similar to a title and For me both end in apply_post_filters; Browse has its own loop.
@pytest.mark.parametrize("run", [_ranked, _browse])
@pytest.mark.parametrize("year_range, expected", [
    (None, set(STARTS)),
    ((2010, 2027), {2, 3, 4}),
    ((1960, 2026), {1, 2, 3}),
    ((1961, 2026), {2, 3}),
])
def test_filter_is_the_same_in_every_mode(run, year_range, expected):
    assert {rec["anime_id"] for rec in run(year_range)} == expected


@pytest.mark.parametrize("ui_mode, seeds", [("Seed-based", [1]), ("Personalized", [])])
def test_both_ranked_modes_pass_the_range_and_widen_the_request(monkeypatch, ui_mode, seeds):
    monkeypatch.setattr(runner, "st", SimpleNamespace(session_state={}))
    monkeypatch.setattr(runner, "_check_personalization_gate", lambda: None)
    monkeypatch.setattr(runner, "build_ranked_candidate_hygiene_exclude_ids", lambda _m: set())
    requested = []

    def fake_execute(_engine, sidebar, _bundle, _metadata, n_requested, _exclude):
        requested.append((sidebar.year_range, n_requested))
        return [], False

    monkeypatch.setattr(runner, "_execute_pipeline", fake_execute)
    monkeypatch.setattr(runner, "loading_state", lambda _text: nullcontext())
    engine = SimpleNamespace(recommender=object(), components=SimpleNamespace(num_items=1000))
    for year_range in (None, (2010, 2027)):
        sidebar = SidebarResult(ui_mode=ui_mode, selected_seed_ids=seeds, top_n=10, year_range=year_range)
        runner.run_recommendations(engine, sidebar, {}, CATALOG)
    assert requested == [(None, 10), ((2010, 2027), 100)]


def _filter_panel():
    import pandas as pd
    import streamlit as st

    from app.sidebar import SidebarResult, _render_filters_display_section
    from app.state import init_session_state

    init_session_state()
    metadata = pd.DataFrame(
        {"genres": ["Action", "Drama"], "type": ["TV", "TV"], "aired_from": ["2011-04-06", "2027"]}
    )
    result = SidebarResult()
    _render_filters_display_section(metadata, result)
    st.session_state["seen_range"] = result.year_range


@pytest.mark.parametrize("browse_mode", [False, True])
def test_slider_and_reset_use_the_catalog_limits(browse_mode):
    at = AppTest.from_function(_filter_panel, default_timeout=30)
    at.session_state["browse_mode"] = browse_mode
    at.session_state["sort_by"] = "MAL Score" if browse_mode else "Match score"
    at.run()

    def years():
        return next(s for s in at.slider if s.label == "Release Year Range")

    assert not at.exception
    assert (years().min, years().max, tuple(years().value)) == (*LIMITS, LIMITS)
    assert at.session_state["seen_range"] is None and not at.button

    years().set_value((2010, 2027)).run()
    assert at.session_state["seen_range"] == (2010, 2027)
    assert tuple(years().value) == (2010, 2027)

    next(b for b in at.button if b.label == "Reset Filters").click().run()
    # AppTest keeps elements drawn before st.rerun(), so look at the page after one more run.
    at.run()
    assert not at.exception
    assert at.session_state["seen_range"] is None and not at.button
    assert tuple(years().value) == LIMITS


@pytest.mark.parametrize("browse_mode", [False, True])
@pytest.mark.parametrize("kind, label, value", [
    ("multiselect", "Filter by Genre", ["Drama"]),
    ("multiselect", "Filter by Type", ["TV"]),
    ("slider", "Release Year Range", (2010, 2027)),
    ("slider", "Top N", 15),
    ("selectbox", "Sort by", "Popularity"),
])
def test_every_filter_change_reruns_the_whole_app(monkeypatch, browse_mode, kind, label, value):
    import app.sidebar as sidebar

    scopes = []
    real_rerun = sidebar.st.rerun
    monkeypatch.setattr(sidebar.st, "rerun", lambda *, scope="app": (scopes.append(scope), real_rerun(scope=scope)))
    at = AppTest.from_function(_filter_panel, default_timeout=30)
    at.session_state["browse_mode"] = browse_mode
    at.run()
    assert scopes == []

    next(w for w in getattr(at, kind) if w.label == label).set_value(value).run()
    assert not at.exception
    assert scopes == ["app"]
    widget = next(w for w in getattr(at, kind) if w.label == label)
    assert widget.value == value

    at.run()
    assert scopes == ["app"]
