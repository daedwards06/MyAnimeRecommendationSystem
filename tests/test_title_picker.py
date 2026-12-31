"""Every title can be picked by name, also when titles share one."""

from __future__ import annotations

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.app.constants import METADATA_PARQUET
from src.app.title_picker import seed_names, title_labels, title_names


def catalog(*rows: tuple) -> pd.DataFrame:
    frame = pd.DataFrame(rows, columns=["anime_id", "title_english", "type", "aired_from"])
    return frame.assign(title_display=[f"Display {i}" for i in frame["anime_id"]])


DRIFTERS = catalog((1, "Drifters", "TV", "2016-10-07"), (2, "Drifters", "OVA", "2017-12-23"), (3, "Alone", "TV", None))


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([("X", "TV", "2001"), ("X", "OVA", "2001")], ["X (TV)", "X (OVA)"]),
        ([("X", "TV", "2001"), ("X", "TV", "2005")], ["X (TV, 2001)", "X (TV, 2005)"]),
        ([("X", "TV", "2001"), ("X", None, "2005")], ["X (TV, 2001)", "X (2005)"]),
        ([("X", "TV", "2001"), ("X", "TV", "2001")], ["X (TV, 2001, MAL 1)", "X (TV, 2001, MAL 2)"]),
        ([("X", "TV", None), ("X", None, None)], ["X (TV)", "X (MAL 2)"]),
        # Another title is really called "X (TV)".
        ([("X", "TV", None), ("X", "OVA", None), ("X (TV)", "TV", None)], ["X (TV, MAL 1)", "X (OVA)", "X (TV)"]),
        ([("X", "TV", None), (" ", "TV", None)], ["X", "Display 2"]),
    ],
)
def test_labels(rows, expected):
    labels = title_labels(catalog(*[(i, *row) for i, row in enumerate(rows, 1)]))
    assert list(labels.values()) == expected


def test_labels_are_unique_in_the_real_catalog():
    columns = ["anime_id", "title_english", "title_display", "type", "aired_from"]
    metadata = pd.read_parquet(f"data/processed/{METADATA_PARQUET}", columns=columns)
    names, labels = title_names(metadata), title_labels(metadata)
    assert len(set(labels.values())) == len(labels) == len(names)
    shared = pd.Series(names).duplicated(keep=False)
    assert all(labels[i] == names[i] for i in shared.index[~shared])


def test_scoring_gets_plain_names_unless_two_seeds_share_one():
    names, labels = title_names(DRIFTERS), title_labels(DRIFTERS)
    assert seed_names([1, 3], names, labels) == ["Drifters", "Alone"]
    assert seed_names([1, 2], names, labels) == ["Drifters (TV)", "Drifters (OVA)"]


def _picker_page():
    """The picker as the app runs it; other seed controls are stood in for by buttons."""
    import pandas as pd
    import streamlit as st

    import app.sidebar as sidebar

    names = ["A", "B", "C", "D", "E", "Drifters", "Drifters", "Steins;Gate"]
    metadata = pd.DataFrame({
        "anime_id": range(1, 9), "title_english": names, "title_display": names,
        "type": ["TV"] * 5 + ["TV", "OVA", "TV"], "aired_from": "2016-10-07",
    })
    st.session_state.setdefault("selected_seed_ids", [])
    if st.toggle("browse", key="browse"):
        st.session_state["ui_mode"] = "Browse"
    else:
        st.session_state["ui_mode"] = "Seed-based"
    result = sidebar.SidebarResult()
    sidebar._render_search_seeds_section(metadata, result)
    sidebar._render_seed_indicator(result)
    st.session_state["seen"] = (result.selected_seed_ids, result.selected_seed_titles)
    # Like a result card: the ID is right, the name is the card's own.
    if st.button("card", key="card"):
        st.session_state["selected_seed_ids"].append(7)
        st.session_state["selected_seed_titles"].append("Card title")
        st.rerun()


@pytest.fixture
def page():
    return AppTest.from_function(_picker_page, default_timeout=30).run()


def pick(page, *labels):
    page.multiselect[0].set_value(list(labels)).run()
    assert not page.exception
    return page.session_state["seen"][0]


def test_every_pick_in_a_row_counts(page):
    assert [pick(page, name) for name in "ABCD"] == [[1], [2], [3], [4]]


def test_adding_and_removing_up_to_the_limit(page):
    for count in (1, 2, 3, 4, 5, 4, 3, 0):
        assert pick(page, *"ABCDE"[:count]) == list(range(1, count + 1))


def test_picker_follows_seeds_set_elsewhere_and_still_takes_the_next_pick(page):
    pick(page, "A")
    page.button(key="card").click().run()
    assert page.multiselect[0].value == ["A", "Drifters (OVA)"]
    assert page.session_state["seen"] == ([1, 7], ["A", "Drifters"])
    assert pick(page, "Drifters (TV)", "Drifters (OVA)") == [6, 7]
    assert page.session_state["seen"][1] == ["Drifters (TV)", "Drifters (OVA)"]
    page.button(key="clear_seed").click().run()
    assert page.multiselect[0].value == page.session_state["seen"][0] == []
    page.button(key="sample_Steins;Gate").click().run()
    assert page.multiselect[0].value == ["Steins;Gate"]
    assert pick(page, "B") == [2]


def test_seeds_survive_a_visit_to_browse(page):
    pick(page, "A", "B")
    page.toggle(key="browse").set_value(True).run()
    assert not page.multiselect
    page.toggle(key="browse").set_value(False).run()
    assert page.multiselect[0].value == ["A", "B"]
    assert pick(page, "C") == [3]
