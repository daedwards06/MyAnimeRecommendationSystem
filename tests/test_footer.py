"""The footer credits the data sources, with or without results."""

from __future__ import annotations

from streamlit.testing.v1 import AppTest


def _footer() -> None:
    import pandas as pd

    from app.display import render_footer

    render_footer([], pd.DataFrame(), browse_mode=False, ui_mode="Seed-based")


def test_footer_credits_the_data_sources():
    at = AppTest.from_function(_footer).run(timeout=30)
    assert not at.exception
    credit = at.caption[-1].value
    assert "https://myanimelist.net" in credit
    assert "Kaggle" in credit
    assert "Not affiliated with MyAnimeList" in credit
