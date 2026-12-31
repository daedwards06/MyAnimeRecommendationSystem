"""The refresh command on a small project folder with fake MAL listings; no network, no models."""
from __future__ import annotations

import importlib.util
import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import joblib
import numpy as np
import pandas as pd
import pytest

from src.data import catalog_refresh as cr
from src.data.catalog_merge import SKIP_HENTAI, SKIP_MUSIC, ChangeReport, Cutoffs, merge_catalog
from src.data.mal_client import MalApiError, MalNotFoundError
from src.data.mal_normalize import CATALOG_COLUMNS, normalize_record
from src.data.persist import to_parquet
from src.data.synopsis_artifacts import SYNOPSIS_FAMILIES, swap_files

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 30)
AT = datetime(2026, 12, 30, tzinfo=UTC)
FLOATS = ("episodes", "mal_score", "mal_rank", "mal_popularity", "members_count")


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = _load_script("refresh_catalog")


def node(anime_id: int, **fields) -> dict:
    base = {
        "id": anime_id, "title": f"Title {anime_id}", "media_type": "tv", "status": "finished_airing",
        "num_list_users": 9000, "genres": [{"name": "Action"}, {"name": "School"}, {"name": "Seinen"}],
        "synopsis": f"Synopsis {anime_id}.", "studios": [{"name": "Studio"}], "num_episodes": 12,
        "start_date": "2026-01-05", "source": "manga", "mean": 7.5, "rank": 10, "popularity": 20,
        "alternative_titles": {"en": f"English {anime_id}", "ja": "日本語", "synonyms": ["Alias"]},
        "main_picture": {"large": "https://cdn.example/p.jpg"},
    }
    return {**base, **fields}


def row(anime_id: int, **fields) -> dict:
    return normalize_record(node(anime_id, **fields), retrieved_at=AT)


def catalog(*nodes: dict) -> pd.DataFrame:
    empty = pd.DataFrame({
        c: pd.Series(dtype="float64" if c in FLOATS else "int64" if c == "anime_id" else object)
        for c in CATALOG_COLUMNS
    })
    rows = [normalize_record(n, retrieved_at=datetime(2026, 1, 1, tzinfo=UTC)) for n in nodes]
    frame, _ = merge_catalog(empty, rows, Cutoffs(0, 0))
    # MAL supplies neither, and an all-empty column would get another parquet type.
    for column, value in (("producers", "Producer"), ("streaming", {"name": "Site", "url": "https://s.example"})):
        frame[column] = [np.array([value], dtype=object) for _ in range(len(frame))]
    return frame


class FakeClient:
    """Season listings by (year, season) and titles by ID; anything not given answers 404."""

    def __init__(self, seasons: dict, upcoming: list | None = None, titles: list | None = None):
        self.seasons, self.upcoming = seasons, upcoming or []
        self.titles, self.looked_up = {n["id"]: n for n in titles or []}, []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def ranking(self, ranking_type):
        assert ranking_type == "upcoming"
        return list(self.upcoming)

    def season(self, year, season):
        if (year, season) not in self.seasons:
            raise MalNotFoundError(f"HTTP 404 for {season} {year}")
        return list(self.seasons[(year, season)])

    def anime(self, anime_id):
        self.looked_up.append(anime_id)
        if anime_id not in self.titles:
            raise MalNotFoundError(f"HTTP 404 for anime/{anime_id}")
        return self.titles[anime_id]


FALL = (2026, "fall")


def fake_artifact(ids) -> SimpleNamespace:
    return SimpleNamespace(anime_id_to_row={int(i): n for n, i in enumerate(ids)})


class FakeBuilder:
    """Stands in for the three builder scripts; ``drop`` leaves a title out of one family."""

    def __init__(self, *, drop: int | None = None, error: bool = False):
        self.drop, self.error, self.calls = drop, error, 0

    def __call__(self, root: Path, staging: Path) -> None:
        self.calls += 1
        ids = pd.read_parquet(staging / script.CATALOG)["anime_id"]
        manifest = json.loads((staging / script.MANIFEST).read_text(encoding="utf-8"))
        for family in SYNOPSIS_FAMILIES:
            if self.error and family == SYNOPSIS_FAMILIES[-1]:
                raise script.RefreshError("builder failed")
            path = staging / script.MODELS / f"{family}_v2.joblib"
            joblib.dump(fake_artifact(i for i in ids if i != self.drop), path)
            manifest[family] = [{"stem": path.stem, "path": path.as_posix()}]
        (staging / script.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    to_parquet(catalog(node(1), node(2)), root / script.CATALOG)
    (root / script.MODELS).mkdir()
    manifest = {"items": 2}
    for family in SYNOPSIS_FAMILIES:
        joblib.dump(fake_artifact([1, 2]), root / script.MODELS / f"{family}_v1.joblib")
        manifest[family] = [{"stem": f"{family}_v1"}]
    (root / script.MODELS / "mf_sgd_v1.joblib").write_bytes(b"frozen model")
    (root / script.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    for name in ("data/processed/items.parquet", "data/user_profiles/demo_x_profile.json"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"left alone")
    return root


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def run(project, monkeypatch):
    monkeypatch.setattr(script.sys, "platform", "linux")

    def _run(client, *argv, build=None):
        monkeypatch.setattr(script.MalClient, "from_env", classmethod(lambda cls: client))
        with monkeypatch.context() as m:
            m.setattr(script, "datetime", SimpleNamespace(now=lambda tz: AT))
            return script.main(["--seasons", "1", *argv], root=project, build=build or FakeBuilder())

    return _run


# ---------------------------------------------------------------------------
# Which seasons are read, and what a 404 means
# ---------------------------------------------------------------------------


def test_default_span_is_the_last_eight_seasons_and_those_ahead():
    seasons = cr.seasons_to_fetch(TODAY, count=8)
    assert seasons[0] == (2025, "winter")
    assert seasons[7] == (2026, "fall")
    assert seasons[8:] == [(2027, s) for s in ("winter", "spring", "summer", "fall")]
    assert cr.seasons_to_fetch(date(2026, 1, 1), count=2)[:2] == [(2025, "fall"), (2026, "winter")]
    assert cr.seasons_to_fetch(TODAY, from_year=2017)[0] == (2017, "winter")
    assert len(cr.seasons_to_fetch(TODAY, from_year=2017)) == 44


def test_404_for_a_season_that_has_not_started_is_not_an_error():
    listings = cr.fetch_listings(FakeClient({FALL: [node(1)]}), [FALL, (2027, "winter")], today=TODAY)
    assert [n["id"] for n in listings.nodes] == [1]
    assert listings.seasons == [FALL]
    assert listings.not_listed_yet == [(2027, "winter")]


@pytest.mark.parametrize("season", [(2026, "fall"), (2026, "summer"), (2027, "winter")])
def test_404_for_a_current_or_past_season_stops_the_run(season):
    today = date(2027, 1, 1)  # the first day of winter 2027
    with pytest.raises(MalNotFoundError):
        cr.fetch_listings(FakeClient({}), [season], today=today)


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def test_refresh_swaps_everything_in_together(project, run):
    before = files(project)
    builder = FakeBuilder()
    assert run(FakeClient({FALL: [node(1, mean=8.0), node(3)]}), build=builder) == 0

    after = files(project)
    assert builder.calls == 1
    assert pd.read_parquet(project / script.CATALOG)["anime_id"].tolist() == [1, 2, 3]
    models = {f"models/{family}_v2.joblib" for family in SYNOPSIS_FAMILIES}
    assert {n for n in after if n.startswith("models/")} == models | {"models/mf_sgd_v1.joblib"}
    manifest = json.loads(after["data/processed/artifacts_manifest.json"])
    assert manifest["items"] == 2
    assert {manifest[family][0]["path"] for family in SYNOPSIS_FAMILIES} == models
    assert "English 3 (3)" in after["reports/catalog_refresh.md"].decode("utf-8")
    for name in ("models/mf_sgd_v1.joblib", "data/processed/items.parquet", "data/user_profiles/demo_x_profile.json"):
        assert after[name] == before[name]
    assert not list(project.glob(".catalog_refresh_*"))


def test_dry_run_writes_nothing_and_works_on_windows(project, run, monkeypatch, capsys):
    monkeypatch.setattr(script.sys, "platform", "win32")
    before, builder = files(project), FakeBuilder()
    assert run(FakeClient({FALL: [node(3)]}), "--dry-run", build=builder) == 0
    assert files(project) == before
    assert builder.calls == 0
    assert "English 3 (3)" in capsys.readouterr().out


def test_full_refresh_on_windows_stops_before_fetching(project, run, monkeypatch, capsys):
    monkeypatch.setattr(script.sys, "platform", "win32")
    before = files(project)
    assert run(None) == 2  # no client: any request would fail
    assert "Linux" in capsys.readouterr().err
    assert files(project) == before


def test_failed_catalog_gate_leaves_files_unchanged(project, run, capsys):
    before, builder = files(project), FakeBuilder()
    # Both existing titles change status.
    listing = [node(i, status="currently_airing") for i in (1, 2)]
    assert run(FakeClient({FALL: listing}), build=builder) == 1
    assert "the limit is 70%" in capsys.readouterr().out
    assert files(project) == before
    assert builder.calls == 0


@pytest.mark.parametrize("builder", [FakeBuilder(drop=3), FakeBuilder(error=True)])
def test_failed_build_leaves_files_unchanged(project, run, builder):
    before = files(project)
    assert run(FakeClient({FALL: [node(3)]}), build=builder) == 1
    assert builder.calls == 1
    assert files(project) == before


def test_failed_swap_puts_every_file_back(project, run, monkeypatch):
    before = files(project)
    replace = Path.replace

    def fail_on_report(self, target):
        if self.name == "catalog_refresh.md.new":
            raise OSError("disk full")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_on_report)
    with pytest.raises(OSError, match="disk full"):
        run(FakeClient({FALL: [node(3)]}))
    assert files(project) == before


@pytest.mark.parametrize(
    "client",
    [
        FakeClient({}),  # 404 for the current season
        FakeClient({FALL: [node(3, genres=[{"name": "Brand New Label"}])]}),
    ],
)
def test_source_errors_stop_the_run(project, run, client, capsys):
    before = files(project)
    assert run(client) == 1
    assert "Refresh stopped" in capsys.readouterr().err
    assert files(project) == before


def test_errors_from_the_client_are_reported(run, monkeypatch, capsys):
    client = FakeClient({})
    monkeypatch.setattr(client, "ranking", lambda _: (_ for _ in ()).throw(MalApiError("HTTP 500")))
    assert run(client) == 1
    assert "HTTP 500" in capsys.readouterr().err


def test_artifacts_are_kept_when_no_title_or_synopsis_changed(project, run):
    before, builder = files(project), FakeBuilder()
    assert run(FakeClient({FALL: [node(1, mean=9.0, num_episodes=24), node(2)]}), build=builder) == 0
    after = files(project)
    assert builder.calls == 0
    changed = {n for n in after if after[n] != before.get(n)}
    assert changed == {script.CATALOG.as_posix(), script.REPORT.as_posix()}


def test_artifacts_out_of_step_with_the_catalog_are_rebuilt(project, run):
    joblib.dump(fake_artifact([1]), project / script.MODELS / "synopsis_tfidf_v1.joblib")
    builder = FakeBuilder()
    assert run(FakeClient({FALL: [node(1, mean=9.0)]}), build=builder) == 0
    assert builder.calls == 1


def _signal(project, run, client, *argv, build=None):
    """Run with the workflow's options; returns (exit code, signal lines, summary)."""
    output, summary = project.parent / "output", project.parent / "summary.md"
    code = run(client, "--github-output", str(output), "--summary", str(summary), *argv, build=build)
    return code, output.read_text(encoding="utf-8") if output.exists() else "", summary.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("listing", "expected"),
    [
        ([node(1), node(2)], "false"),
        ([node(1, mean=9.0, rank=1, popularity=2, num_list_users=12345), node(2)], "false"),
        ([node(1, num_episodes=24), node(2)], "true"),
        ([node(1, mean=9.0), node(3)], "true"),
    ],
    ids=["nothing", "drift", "episodes", "new title"],
)
def test_signal_asks_for_a_review_unless_only_drift(project, run, listing, expected):
    code, output, _ = _signal(project, run, FakeClient({FALL: listing}))
    assert (code, output) == (0, f"needs_review={expected}\n")


def test_signal_asks_for_a_review_when_drift_comes_with_rebuilt_artifacts(project, run):
    joblib.dump(fake_artifact([1]), project / script.MODELS / "synopsis_tfidf_v1.joblib")
    _, output, _ = _signal(project, run, FakeClient({FALL: [node(1, mean=9.0)]}))
    assert output == "needs_review=true\n"


def test_dry_run_never_asks_for_a_review_but_says_what_a_full_run_would_do(project, run):
    _, output, summary = _signal(project, run, FakeClient({FALL: [node(3)]}), "--dry-run")
    assert output == "needs_review=false\n"
    assert "A full run would need a review" in summary


def test_summary_holds_counts_and_the_replaced_share(project, run):
    client = FakeClient({FALL: [node(1, num_episodes=24), node(2, mean=9.0), node(3)]})
    _, _, summary = _signal(project, run, client)
    for expected in (
        "2 titles before, 3 after", "Added 1, repaired 0, updated 1, removed 0", "members changed: 1",
        "replaced: 1 of 2 (50.0%); the limit is 70%", "all passed",
    ):
        assert expected in summary
    assert "English 3" not in summary


def test_summary_says_why_a_run_failed(project, run):
    label = FakeClient({FALL: [node(3, genres=[{"name": "Brand New Label"}])]})
    code, output, summary = _signal(project, run, label)
    assert (code, output) == (1, "")
    assert "Brand New Label" in summary
    gate = FakeClient({FALL: [node(i, status="currently_airing") for i in (1, 2)]})
    code, output, summary = _signal(project, run, gate)
    assert (code, output) == (1, "needs_review=false\n")
    assert "Gate FAILED: 2 of the 2" in summary


def _blank(project, *ids):
    """Empty every value of these rows, like the ones an old fetcher stored."""
    frame = pd.read_parquet(project / script.CATALOG)
    rows = frame["anime_id"].isin(ids)
    for column in frame.columns.drop(["anime_id", "retrieved_at"]):
        frame.loc[rows, column] = None
    to_parquet(frame, project / script.CATALOG)


def test_blank_rows_are_looked_up_and_repaired_through_the_refresh(project, run):
    listed = [node(i) for i in (3, 4, 5)]
    assert run(FakeClient({FALL: listed})) == 0
    _blank(project, 2, 3, 4)
    builder = FakeBuilder()
    # 3 is in the listing; 2 is only found by ID; MAL no longer has 4.
    client = FakeClient({FALL: [node(3)]}, titles=[node(2, num_list_users=3)])
    assert run(client, build=builder) == 0
    assert client.looked_up == [2, 4]
    assert builder.calls == 1
    catalog_after = pd.read_parquet(project / script.CATALOG).set_index("anime_id")
    assert catalog_after.index.tolist() == [1, 2, 3, 4, 5]
    assert catalog_after.loc[[2, 3], "title_primary"].tolist() == ["Title 2", "Title 3"]
    assert catalog_after.at[4, "title_primary"] is None
    report = (project / script.REPORT).read_text(encoding="utf-8")
    assert "## Repaired (2)" in report
    assert "## Blank rows that MAL no longer has (1)\n\n- MAL ID 4" in report


def test_only_approved_blank_rows_are_removed(project, run, capsys):
    assert run(FakeClient({FALL: [node(i) for i in (3, 4)]})) == 0
    _blank(project, 2, 3, 4)
    before = files(project)
    client = FakeClient({FALL: []}, titles=[node(2)])
    # 1 is a healthy title, 2 can be repaired, 9 is not in the catalog.
    for refused in ("1", "2", "9"):
        assert run(client, "--remove-blank", "3", refused) == 1
        assert f"not removed: [{refused}]" in capsys.readouterr().err
        assert files(project) == before
    builder = FakeBuilder()
    assert run(client, "--remove-blank", "3", build=builder) == 0
    assert pd.read_parquet(project / script.CATALOG)["anime_id"].tolist() == [1, 2, 4]
    assert builder.calls == 1
    report = (project / script.REPORT).read_text(encoding="utf-8")
    assert "- MAL ID 3, removed\n- MAL ID 4\n" in report


def test_a_failed_lookup_stops_the_run(project, run, monkeypatch, capsys):
    _blank(project, 2)
    before, client = files(project), FakeClient({FALL: [node(3)]})
    monkeypatch.setattr(client, "anime", lambda _: (_ for _ in ()).throw(MalApiError("HTTP 500")))
    assert run(client) == 1
    assert "HTTP 500" in capsys.readouterr().err
    assert files(project) == before


def test_nothing_new_writes_nothing(project, run):
    before = files(project)
    assert run(FakeClient({FALL: [node(1), node(2)]})) == 0
    assert files(project) == before


def test_only_the_neural_builder_reuses_live_vectors_and_none_touch_models(tmp_path):
    commands = script.build_commands(tmp_path / "live", tmp_path / "staging")
    assert [Path(c[1]).exists() for c in commands] == [True] * 3
    for command in commands:
        assert command[command.index("--models-dir") + 1] == str(tmp_path / "staging" / "models")
    reuse = [c[c.index("--reuse-from") + 1] for c in commands if "--reuse-from" in c]
    assert reuse == [str(tmp_path / "live" / "models")]


def test_neural_builder_reuses_vectors_from_outside_an_empty_staging_folder(tmp_path, monkeypatch):
    from src.app.synopsis_neural_embeddings import build_artifact_from_embeddings
    from src.data.synopsis_artifacts import family_paths

    builder = _load_script("build_synopsis_neural_embeddings_artifact")
    live, staging = tmp_path / "live", tmp_path / "staging"
    live.mkdir()
    meta = tmp_path / "meta.parquet"
    pd.DataFrame({"anime_id": [1, 2], "synopsis": ["alpha", "beta"]}).to_parquet(meta)
    preprocessing = {
        "whitespace_collapse": True, "strip": True, "truncate": {"max_chars": 512, "suffix": "…"},
        "missing_synopsis": "zero_vector", "text_field": "synopsis",
    }
    stored = build_artifact_from_embeddings(
        anime_ids=np.array([1, 2]), embeddings=np.eye(2, 4, dtype=np.float32), model_name="m",
        model_library_versions={}, text_preprocessing=preprocessing,
        text_hashes=np.array([builder.text_hash(t) for t in ("alpha", "beta")], dtype="S64"),
    )
    joblib.dump(stored, live / "synopsis_neural_embeddings_v1.joblib")
    monkeypatch.setattr(builder, "_is_supported_platform", lambda: True)
    monkeypatch.setattr(builder, "_library_versions", dict)
    # Encoding anything would import torch and fail.
    monkeypatch.setitem(builder.sys.modules, "torch", None)
    monkeypatch.setattr(builder.sys, "argv", [
        "x", "--metadata-path", str(meta), "--models-dir", str(staging), "--model-name", "m",
        "--manifest-path", str(tmp_path / "manifest.json"), "--reuse-from", str(live),
    ])
    builder.main()
    (built,) = family_paths(staging, "synopsis_neural_embeddings")
    np.testing.assert_array_equal(joblib.load(built).embeddings, stored.embeddings)


# ---------------------------------------------------------------------------
# Swap, gates and report
# ---------------------------------------------------------------------------


def test_swap_removes_old_files_and_leaves_no_leftovers(tmp_path):
    for name in ("new", "a", "old"):
        (tmp_path / name).write_text(name)
    swap_files([(tmp_path / "new", tmp_path / "a")], remove=[tmp_path / "old"])
    assert files(tmp_path) == {"a": b"new"}


def _problems(current, merged, ids=(1, 2)):
    return " ".join(cr.catalog_problems(current, merged, ids))


def test_catalog_gates():
    current = catalog(node(1), node(2))
    assert _problems(current, current) == ""
    assert "not unique" in _problems(current, pd.concat([current, current.iloc[:1]], ignore_index=True))
    assert "shrank" in _problems(current, current.iloc[:1])
    assert "are gone" in _problems(current, current.assign(anime_id=[1, 7]))
    assert "types changed" in _problems(current, current.assign(episodes=["12", "12"]))
    assert "no name" in _problems(current, current.assign(title_primary=["Title 1", " "]))


def test_rows_that_were_already_blank_do_not_fail_the_gate():
    current = catalog(node(1), node(2)).assign(title_primary=["Title 1", None])
    assert _problems(current, current) == ""


def test_shrink_gate_accepts_exactly_the_approved_blank_rows():
    current = catalog(node(1), node(2), node(3)).assign(title_primary=["Title 1", None, None])

    def problems(kept, removed):
        return " ".join(cr.catalog_problems(current, current[current["anime_id"].isin(kept)], [], removed=removed))

    assert problems([1, 3], [2]) == ""
    assert "are gone" in problems([1], [2])
    assert "still there" in problems([1, 2, 3], [2])
    assert "not blank: [1]" in problems([2, 3], [1])


def test_replaced_values_gate_ignores_drift_and_filled_values():
    current = catalog(node(1), node(2)).assign(type=[None, None])
    drift = current.assign(mal_score=9.9, mal_rank=1.0, mal_popularity=1.0, members_count=1.0, type=["TV", "TV"])
    assert _problems(current, drift) == ""
    assert "2 of the 2 existing titles" in _problems(current, drift.assign(status="Currently Airing"))


def test_repaired_rows_do_not_loosen_the_replaced_values_gate():
    full = catalog(node(1), node(2), node(3))
    current = full.assign(title_primary=["Title 1", None, None], status=["Finished Airing", None, None])
    merged = full.assign(status="Currently Airing")
    assert "1 of the 1 existing titles" in _problems(current, merged, ids=(1, 2, 3))


def test_coverage_floors_apply_to_new_titles_in_large_enough_batches():
    current = catalog(node(1))
    sparse = [row(i, synopsis="") for i in range(10, 10 + cr.MIN_NEW_ROWS_FOR_FLOORS)]
    assert "0% of 20 new titles have a synopsis" in _problems(current, merge_catalog(current, sparse)[0])
    assert _problems(current, merge_catalog(current, sparse[1:])[0]) == ""


def test_report_names_titles_and_reasons():
    current = catalog(node(1, status="currently_airing"), node(2), node(3, synopsis="x" * 100))
    music, hentai = {"media_type": "music"}, {"genres": [{"name": "Hentai"}]}
    rows = [
        row(1), row(2, mean=8.8), row(3, synopsis="stub"), row(4, title="A | B", alternative_titles={}),
        row(5, **music), row(6, **hentai), row(7, num_list_users=3, **music), row(8, num_list_users=3),
    ]
    merged, changes = merge_catalog(current, rows)
    assert changes.synopsis_kept == [3]
    text = cr.render_report(
        current, merged, rows, changes, listings=cr.Listings(seasons=[FALL]), cutoffs=Cutoffs(),
        problems=["a gate"], today=TODAY,
    )
    for expected in (
        "FAILED: a gate", r"| A \| B (4) | TV |", "English 1 (1): status Currently Airing → Finished Airing",
        "English 3 (3): 100 characters stored, 4 at MAL", f"above the cutoff: {SKIP_MUSIC} (1)",
        f"above the cutoff: {SKIP_HENTAI} (1)", "English 5 (5)", "English 6 (6)",
        f"- {SKIP_MUSIC}: 2", "members changed: 1",
    ):
        assert expected in text
    assert "(7)" not in text
    assert "(8)" not in text


def test_report_counts_new_titles_by_year_and_type_with_synopsis_coverage():
    current = catalog(node(1), node(2))
    long = "x" * cr.SHORT_SYNOPSIS
    rows = [
        row(2, status="not_yet_aired"), row(3, synopsis=long), row(4, media_type="movie"),
        row(5, start_date=None, media_type="unknown", synopsis=long),
    ]
    merged, changes = merge_catalog(current, rows)
    text = cr.render_report(
        current, merged, rows, changes, listings=cr.Listings(), cutoffs=Cutoffs(), problems=[], today=TODAY
    )
    for expected in (
        "Synopsis of 100+ characters: 67%.",
        "| Starts | Total | Movie | TV | Unknown | Synopsis 100+ |",
        "| 2026 | 2 | 1 | 1 | 0 | 50% |", "| Unknown | 1 | 0 | 0 | 1 | 100% |", "| Total | 3 | 1 | 1 | 1 | 67% |",
        "stored status kept (1)\n\n- English 2 (2)",
    ):
        assert expected in text


def test_artifacts_depend_on_titles_and_synopses_only():
    assert not cr.needs_new_artifacts(ChangeReport(updated={"status": [1], "mal_score": [1]}))
    for report in (ChangeReport(added=[1]), ChangeReport(repaired=[1]), ChangeReport(updated={"synopsis": [1]})):
        assert cr.needs_new_artifacts(report)
