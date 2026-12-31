"""Every title can be picked by name, also when titles share one."""

from __future__ import annotations

import pandas as pd
import pytest

import app.sidebar as sidebar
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


@pytest.mark.parametrize(("seed", "label"), [(1, "Drifters (TV)"), (2, "Drifters (OVA)")])
def test_a_seed_added_from_a_card_keeps_its_id(monkeypatch, seed, label):
    shown = {}

    class FakeSidebar:
        def multiselect(self, _, *, options, default, **kwargs):
            shown.update(options=options, default=default)
            return default

    # A card stores its ID and its own display title, which is not a picker label.
    state = {"selected_seed_ids": [seed], "selected_seed_titles": ["Display"], "ui_mode": "Seed-based"}
    monkeypatch.setattr(sidebar.st, "session_state", state)
    monkeypatch.setattr(sidebar.st, "sidebar", FakeSidebar())
    monkeypatch.setattr(sidebar, "_render_sample_seeds", lambda result: None)
    result = sidebar.SidebarResult()
    sidebar._render_search_seeds_section(DRIFTERS, result)
    assert shown == {"options": ["Alone", "Drifters (OVA)", "Drifters (TV)"], "default": [label]}
    assert result.selected_seed_ids == state["selected_seed_ids"] == [seed]
    assert result.selected_seed_titles == ["Drifters"]
