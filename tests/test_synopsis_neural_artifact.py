"""The synopsis neural embeddings artifact must load where torch is not installed.

The deployed app installs requirements.txt only (no torch). An artifact whose pickle
references a torch type is skipped at load time, silently before Task 0.8.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

from src.app.synopsis_neural_embeddings import (
    build_artifact_from_embeddings,
    validate_synopsis_neural_embeddings_artifact,
)
from src.data.synopsis_artifacts import publish_artifact

_spec = importlib.util.spec_from_file_location(
    "build_neural",
    Path(__file__).resolve().parents[1] / "scripts" / "build_synopsis_neural_embeddings_artifact.py",
)
assert _spec is not None and _spec.loader is not None
builder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(builder)


def test_neural_artifact_stores_library_versions_as_plain_str():
    """A str subclass (torch.__version__ is a TorchVersion) must not leak into the pickle."""
    import pickle

    class FakeVersion(str):
        pass

    art = build_artifact_from_embeddings(
        anime_ids=np.array([1, 2]),
        embeddings=np.full((2, 4), 0.5, dtype=np.float32),  # unit-norm rows
        model_name="m",
        model_library_versions={"torch": FakeVersion("2.2.0+cu121")},
        text_preprocessing={},
    )

    assert type(art.model_library_versions["torch"]) is str
    assert b"FakeVersion" not in pickle.dumps(art)


def test_neural_artifact_loads_without_torch(monkeypatch):
    """The deployed app has no torch; the neural artifact must unpickle without it.

    Skips where the artifacts are absent or are LFS pointer files (CI checks out without
    LFS objects, so the files exist but hold a short text pointer).
    """
    import sys

    from src.models.constants import MODELS_DIR

    def _is_lfs_pointer(path) -> bool:
        with path.open("rb") as fh:
            return fh.read(64).startswith(b"version https://git-lfs")

    paths = [
        p
        for p in sorted(MODELS_DIR.glob("synopsis_neural_embeddings*.joblib"))
        if not _is_lfs_pointer(p)
    ]
    if not paths:
        pytest.skip("No neural embeddings artifact present (LFS not pulled)")

    for name in [m for m in sys.modules if m == "torch" or m.startswith("torch.")]:
        monkeypatch.setitem(sys.modules, name, None)
    monkeypatch.setitem(sys.modules, "torch", None)

    for path in paths:
        joblib.load(path)


# ---------------------------------------------------------------------------
# Builder: missing synopses, vector reuse, platform
# ---------------------------------------------------------------------------

MISSING = [None, float("nan"), pd.NA, "", "  \n "]


class FakeEncoder:
    """Deterministic unit vectors; records what it was asked to encode."""

    def __init__(self, dim: int = 4) -> None:
        self.dim = dim
        self.seen: list[str] = []

    def __call__(self, texts: list[str]) -> np.ndarray:
        self.seen += texts
        out = np.array([[len(t) + 1, *map(ord, t[: self.dim - 1].ljust(self.dim - 1))] for t in texts], dtype=np.float32)
        return out / np.linalg.norm(out, axis=1, keepdims=True)


def _embed(synopses, previous=None, model_name="m", max_chars=512, encoder=None):
    encoder = encoder or FakeEncoder()
    pre = {"max_chars": max_chars}
    texts = [builder.prepare_text(s, max_chars=max_chars) for s in synopses]
    embeddings, hashes, n = builder.embed_texts(
        texts, encode=encoder, previous=previous, model_name=model_name, preprocessing=pre
    )
    art = build_artifact_from_embeddings(
        anime_ids=np.arange(1, len(texts) + 1),
        embeddings=embeddings,
        model_name=model_name,
        model_library_versions={},
        text_preprocessing=pre,
        text_hashes=hashes,
    )
    assert n == len(encoder.seen)
    return art, encoder.seen


def test_missing_synopsis_is_a_zero_vector_and_never_encoded():
    art, seen = _embed([*MISSING, "real text"])

    assert seen == ["real text"]
    assert not art.embeddings[: len(MISSING)].any()
    assert np.linalg.norm(art.embeddings[-1]) == pytest.approx(1.0)


def test_only_new_and_changed_synopses_are_encoded():
    first, _ = _embed(["alpha", "beta", None, "delta"])
    synopses = ["alpha", "beta changed", "gamma", None, "epsilon"]

    second, seen = _embed(synopses, previous=first)
    from_scratch, _ = _embed(synopses)

    assert seen == ["beta changed", "gamma", "epsilon"]
    np.testing.assert_array_equal(second.embeddings, from_scratch.embeddings)


def test_unchanged_catalog_never_calls_the_model():
    first, _ = _embed(["alpha", None])
    second, seen = _embed(["alpha", None], previous=first)

    assert seen == []
    np.testing.assert_array_equal(second.embeddings, first.embeddings)


@pytest.mark.parametrize("change", [{"model_name": "other"}, {"max_chars": 100}])
def test_reuse_needs_the_same_model_and_preprocessing(change):
    first, _ = _embed(["alpha"])
    _, seen = _embed(["alpha"], previous=first, **change)
    assert seen == ["alpha"]


def test_artifact_from_before_text_hashes_is_valid_but_not_reused():
    first, _ = _embed(["alpha"])
    del first.__dict__["text_hashes"]  # what unpickling an older artifact gives

    assert validate_synopsis_neural_embeddings_artifact(first).text_hashes is None
    _, seen = _embed(["alpha"], previous=first)
    assert seen == ["alpha"]


def test_reuse_refuses_a_model_with_another_dimension():
    first, _ = _embed(["alpha"])
    with pytest.raises(RuntimeError, match="dimensions"):
        _embed(["alpha", "beta"], previous=first, encoder=FakeEncoder(dim=6))


@pytest.mark.parametrize(("platform", "ok"), [("linux", True), ("win32", False), ("darwin", False)])
def test_builder_runs_on_linux_only(monkeypatch, platform, ok):
    monkeypatch.setattr(builder.sys, "platform", platform)
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert builder._is_supported_platform() is ok


# ---------------------------------------------------------------------------
# TF-IDF and SVD builders: missing synopses
# ---------------------------------------------------------------------------


def _catalog_with_missing() -> pd.DataFrame:
    # Half the synopses contain "nan", so a missing one read as text would match them.
    def word(stem: str, n: int) -> str:
        return stem + chr(ord("a") + n)

    words = [
        " ".join([word("hero", i % 7), word("quest", i % 11), word("city", i % 13), word("robot", i % 17)])
        + (" nan" if i % 2 else "")
        for i in range(400)
    ]
    synopses = MISSING + words
    return pd.DataFrame({"anime_id": range(1, len(synopses) + 1), "synopsis": pd.Series(synopses, dtype=object)})


def test_tfidf_builder_gives_missing_synopsis_an_empty_row():
    from src.app.synopsis_tfidf import build_synopsis_tfidf_artifact

    art = build_synopsis_tfidf_artifact(_catalog_with_missing())
    assert art.tfidf_matrix[: len(MISSING)].nnz == 0
    assert art.tfidf_matrix[len(MISSING)].nnz > 0


def test_svd_builder_gives_missing_synopsis_a_valid_zero_vector():
    """The validator used to reject any zero row among the first 256."""
    from src.app.synopsis_embeddings import (
        build_synopsis_embeddings_artifact,
        validate_synopsis_embeddings_artifact,
    )

    art = validate_synopsis_embeddings_artifact(build_synopsis_embeddings_artifact(_catalog_with_missing()))
    assert not art.embeddings[: len(MISSING)].any()
    assert art.embeddings[len(MISSING)].any()


# ---------------------------------------------------------------------------
# Publishing: one stem per family, replaced only after validation
# ---------------------------------------------------------------------------

FAMILY = "synopsis_neural_embeddings"


@pytest.fixture
def published(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / f"{FAMILY}_v1.joblib").write_bytes(b"old")
    (models / "synopsis_embeddings_v1.joblib").write_bytes(b"other family")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"items": 3, FAMILY: [{"stem": f"{FAMILY}_v1"}]}), encoding="utf-8")
    return models, manifest


def _publish(published, *, catalog_ids=(1, 2), validate=validate_synopsis_neural_embeddings_artifact):
    models, manifest = published
    art, _ = _embed(["alpha", None])
    return publish_artifact(
        art,
        family=FAMILY,
        models_dir=models,
        manifest_path=manifest,
        manifest_entry={"dim": art.dim},
        catalog_ids=catalog_ids,
        validate=validate,
    )


def _state(published):
    models, manifest = published
    return {p.name: p.read_bytes() for p in models.iterdir()}, manifest.read_text(encoding="utf-8")


def test_publish_leaves_one_stem_and_one_manifest_entry(published):
    models, manifest_path = published
    out = _publish(published)

    assert sorted(p.name for p in models.iterdir()) == sorted([out.name, "synopsis_embeddings_v1.joblib"])
    assert joblib.load(out).text_hashes is not None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["items"] == 3
    assert [e["stem"] for e in manifest[FAMILY]] == [out.stem]


def test_failed_validation_keeps_the_old_artifact(published):
    before = _state(published)

    def reject(_):
        raise ValueError("bad artifact")

    with pytest.raises(ValueError, match="bad artifact"):
        _publish(published, validate=reject)
    assert _state(published) == before


def test_missing_catalog_title_keeps_the_old_artifact(published):
    before = _state(published)
    with pytest.raises(ValueError, match=r"1 catalog title\(s\).*99"):
        _publish(published, catalog_ids=[1, 2, 99])
    assert _state(published) == before


def test_failed_swap_restores_the_old_artifact(published, monkeypatch):
    before = _state(published)
    real_dumps = json.dumps

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("src.data.synopsis_artifacts.json.dumps", fail)
    with pytest.raises(OSError, match="disk full"):
        _publish(published)
    monkeypatch.setattr("src.data.synopsis_artifacts.json.dumps", real_dumps)
    assert _state(published) == before
