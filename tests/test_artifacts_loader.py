"""Tests for src/app/artifacts_loader.py.

Tests cover:
- Missing metadata file raises ArtifactContractError
- Missing MF model raises ArtifactContractError
- MF model with missing attributes raises with details
- Valid artifacts return expected bundle structure
- Model selection logic (single, multiple, env var override)
- Mean-user vector computation
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import joblib
import numpy as np
import pandas as pd
import pytest
from conftest import MockMFModel

from src.app.artifacts_loader import (
    ArtifactContractError,
    build_artifacts,
)

# ---------------------------------------------------------------------------
# Mock Model Classes
# ---------------------------------------------------------------------------


class IncompleteMFModel:
    """Mock MF model missing required attributes."""

    def __init__(self):
        self.P = np.random.randn(5, 8).astype(np.float32)
        # Missing: Q, item_to_index, index_to_item


class InvalidMFModel:
    """Mock MF model with invalid attribute types."""

    def __init__(self):
        self.Q = None  # Should be array, but is None
        self.item_to_index = []  # Should be dict, but is list
        self.index_to_item = []  # Should be dict, but is list


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_metadata_df() -> pd.DataFrame:
    """Small realistic metadata DataFrame for testing."""
    return pd.DataFrame(
        [
            {
                "anime_id": 1,
                "title_display": "Test Anime 1",
                "title_english": "Test Anime 1 EN",
                "title_primary": "Test Anime 1",
                "title": "Test Anime 1",
                "title_japanese": "テストアニメ1",
                "genres": "Action|Adventure",
                "themes": "Military",
                "demographics": "Shounen",
                "synopsis": "A test synopsis for anime 1.",
                "synopsis_snippet": "A test synopsis...",
                "poster_thumb_url": "http://example.com/1.jpg",
                "streaming": "Crunchyroll",
                "mal_score": 8.5,
                "episodes": 24,
                "status": "Finished Airing",
                "aired_from": "2010-01-01",
                "studios": "Studio A",
                "source_material": "Manga",
                "type": "TV",
            },
            {
                "anime_id": 2,
                "title_display": "Test Anime 2",
                "title_english": "Test Anime 2 EN",
                "title_primary": "Test Anime 2",
                "title": "Test Anime 2",
                "title_japanese": "テストアニメ2",
                "genres": "Drama|Romance",
                "themes": "School",
                "demographics": "Shoujo",
                "synopsis": "A test synopsis for anime 2.",
                "synopsis_snippet": "A test synopsis...",
                "poster_thumb_url": "http://example.com/2.jpg",
                "streaming": "Netflix",
                "mal_score": 7.8,
                "episodes": 12,
                "status": "Finished Airing",
                "aired_from": "2015-04-01",
                "studios": "Studio B",
                "source_material": "Original",
                "type": "TV",
            },
            {
                "anime_id": 3,
                "title_display": "Test Movie",
                "title_english": "Test Movie EN",
                "title_primary": "Test Movie",
                "title": "Test Movie",
                "title_japanese": "テスト映画",
                "genres": "Action|Sci-Fi",
                "themes": "Mecha",
                "demographics": "Seinen",
                "synopsis": "A test synopsis for a movie.",
                "synopsis_snippet": "A test synopsis...",
                "poster_thumb_url": "http://example.com/3.jpg",
                "streaming": "Hulu",
                "mal_score": 8.2,
                "episodes": 1,
                "status": "Finished Airing",
                "aired_from": "2018-07-20",
                "studios": "Studio C",
                "source_material": "Light Novel",
                "type": "Movie",
            },
        ]
    )


@pytest.fixture
def temp_artifacts_dir(tmp_path: Path, mock_metadata_df: pd.DataFrame):
    """Create a temporary directory structure with test artifacts."""
    # Create directory structure
    data_dir = tmp_path / "data" / "processed"
    models_dir = tmp_path / "models"
    reports_dir = tmp_path / "reports"

    data_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    # Save metadata parquet
    metadata_path = data_dir / "anime_metadata.parquet"
    mock_metadata_df.to_parquet(metadata_path)

    # Create a valid MF model
    mf_model = MockMFModel(n_users=5, n_items=10, n_factors=8)
    joblib.dump(mf_model, models_dir / "mf_sgd_v1.0.joblib")

    return {
        "root": tmp_path,
        "data_dir": data_dir,
        "models_dir": models_dir,
        "reports_dir": reports_dir,
        "metadata_path": metadata_path,
    }


# ---------------------------------------------------------------------------
# Tests: Error Cases
# ---------------------------------------------------------------------------


def test_missing_metadata_raises(tmp_path: Path):
    """Test that missing metadata file raises ArtifactContractError."""
    # Create directory structure but no metadata file
    data_dir = tmp_path / "data" / "processed"
    models_dir = tmp_path / "models"
    reports_dir = tmp_path / "reports"

    data_dir.mkdir(parents=True, exist_ok=True)
    models_dir.mkdir(parents=True, exist_ok=True)
    reports_dir.mkdir(parents=True, exist_ok=True)

    # Create a valid MF model
    mf_model = MockMFModel()
    joblib.dump(mf_model, models_dir / "mf_sgd_v1.0.joblib")

    # Attempt to build artifacts without metadata
    with pytest.raises(FileNotFoundError) as exc:
        build_artifacts(
            data_dir=data_dir,
            models_dir=models_dir,
            reports_dir=reports_dir,
        )

    assert "anime_metadata.parquet" in str(exc.value)


def test_missing_mf_model_raises(temp_artifacts_dir: dict[str, Any]):
    """Test that missing MF model raises ArtifactContractError."""
    # Remove all models
    models_dir = temp_artifacts_dir["models_dir"]
    for f in models_dir.glob("*.joblib"):
        f.unlink()

    with pytest.raises(RuntimeError) as exc:
        build_artifacts(
            data_dir=temp_artifacts_dir["data_dir"],
            models_dir=models_dir,
            reports_dir=temp_artifacts_dir["reports_dir"],
        )

    assert "No .joblib models found" in str(exc.value)


def test_mf_missing_required_attributes(temp_artifacts_dir: dict[str, Any]):
    """Test that MF model missing required attributes raises with details."""
    # Replace valid MF model with incomplete one
    models_dir = temp_artifacts_dir["models_dir"]
    for f in models_dir.glob("*.joblib"):
        f.unlink()

    incomplete_model = IncompleteMFModel()
    joblib.dump(incomplete_model, models_dir / "mf_sgd_incomplete.joblib")

    with pytest.raises(ArtifactContractError) as exc:
        build_artifacts(
            data_dir=temp_artifacts_dir["data_dir"],
            models_dir=models_dir,
            reports_dir=temp_artifacts_dir["reports_dir"],
        )

    error_message = str(exc.value)
    assert "missing required attributes" in error_message.lower()
    # Check that details are populated
    assert exc.value.details
    assert any("Q" in detail for detail in exc.value.details)


def test_mf_model_with_invalid_attributes(temp_artifacts_dir: dict[str, Any]):
    """Test that MF model with invalid attribute types raises with details."""
    models_dir = temp_artifacts_dir["models_dir"]
    for f in models_dir.glob("*.joblib"):
        f.unlink()

    # Create a model with wrong types
    invalid_model = InvalidMFModel()
    joblib.dump(invalid_model, models_dir / "mf_sgd_invalid.joblib")

    with pytest.raises(ArtifactContractError) as exc:
        build_artifacts(
            data_dir=temp_artifacts_dir["data_dir"],
            models_dir=models_dir,
            reports_dir=temp_artifacts_dir["reports_dir"],
        )

    error_message = str(exc.value)
    assert "failed basic contract validation" in error_message.lower()


def test_multiple_mf_models_without_env_var_raises(temp_artifacts_dir: dict[str, Any]):
    """Test that multiple MF models without APP_MF_MODEL_STEM raises ArtifactContractError."""
    models_dir = temp_artifacts_dir["models_dir"]

    # Add a second MF model
    mf_model_2 = MockMFModel()
    joblib.dump(mf_model_2, models_dir / "mf_sgd_v2.0.joblib")

    # Ensure APP_MF_MODEL_STEM is not set
    with patch.dict("os.environ", {}, clear=False):
        # Remove the env var if it exists
        import os

        if "APP_MF_MODEL_STEM" in os.environ:
            del os.environ["APP_MF_MODEL_STEM"]

        with pytest.raises(ArtifactContractError) as exc:
            build_artifacts(
                data_dir=temp_artifacts_dir["data_dir"],
                models_dir=models_dir,
                reports_dir=temp_artifacts_dir["reports_dir"],
            )

        error_message = str(exc.value)
        assert "multiple" in error_message.lower() or "ambiguous" in error_message.lower()
        # Check that details mention how to resolve the ambiguity
        assert exc.value.details
        details_text = " ".join(exc.value.details)
        assert "APP_MF_MODEL_STEM" in details_text


def test_metadata_missing_anime_id_raises(temp_artifacts_dir: dict[str, Any]):
    """Test that metadata without anime_id column raises ArtifactContractError."""
    # Create metadata without anime_id
    bad_metadata = pd.DataFrame(
        [
            {
                "title_display": "Test Anime",
                "genres": "Action",
            }
        ]
    )
    metadata_path = temp_artifacts_dir["metadata_path"]
    bad_metadata.to_parquet(metadata_path)

    with pytest.raises(ArtifactContractError) as exc:
        build_artifacts(
            data_dir=temp_artifacts_dir["data_dir"],
            models_dir=temp_artifacts_dir["models_dir"],
            reports_dir=temp_artifacts_dir["reports_dir"],
        )

    error_message = str(exc.value)
    assert "anime_id" in error_message.lower()


# ---------------------------------------------------------------------------
# Tests: Success Cases
# ---------------------------------------------------------------------------


def test_valid_minimal_bundle(temp_artifacts_dir: dict[str, Any]):
    """Test that valid artifacts return expected bundle structure."""
    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=temp_artifacts_dir["models_dir"],
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    # Check bundle structure
    assert isinstance(bundle, dict)
    assert "metadata" in bundle
    assert "models" in bundle
    assert "explanations" in bundle
    assert "diversity" in bundle

    # Check metadata
    metadata = bundle["metadata"]
    assert isinstance(metadata, pd.DataFrame)
    assert len(metadata) == 3  # Our fixture has 3 anime
    assert "anime_id" in metadata.columns
    assert "title_display" in metadata.columns
    assert "genres" in metadata.columns

    # Check models
    models = bundle["models"]
    assert "mf" in models
    assert "_mf_stem" in models
    assert hasattr(models["mf"], "Q")
    assert hasattr(models["mf"], "item_to_index")
    assert hasattr(models["mf"], "index_to_item")

    # Check mean-user vectors are computed
    assert "mf_mean_user_vector" in models
    assert "mf_mean_user_scores" in models
    assert models["mf_mean_user_vector"] is not None
    assert models["mf_mean_user_scores"] is not None


def test_mean_user_vector_computation(temp_artifacts_dir: dict[str, Any]):
    """Test that mean-user vector is correctly computed from MF model."""
    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=temp_artifacts_dir["models_dir"],
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    mf_model = bundle["models"]["mf"]
    mean_user_vector = bundle["models"]["mf_mean_user_vector"]
    mean_user_scores = bundle["models"]["mf_mean_user_scores"]

    # Verify mean_user_vector shape
    assert mean_user_vector.shape == (mf_model.n_factors,)

    # Verify mean_user_vector is actually the mean of P
    expected_mean = np.mean(mf_model.P, axis=0)
    np.testing.assert_allclose(mean_user_vector, expected_mean, rtol=1e-5)

    # Verify mean_user_scores shape
    n_items = len(mf_model.item_to_index)
    assert mean_user_scores.shape == (n_items,)

    # Verify mean_user_scores computation
    expected_scores = float(mf_model.global_mean) + (mean_user_vector @ mf_model.Q.T)
    np.testing.assert_allclose(mean_user_scores, expected_scores, rtol=1e-5)


def test_single_mf_model_selected_automatically(temp_artifacts_dir: dict[str, Any]):
    """Test that when only one MF model exists, it's selected automatically."""
    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=temp_artifacts_dir["models_dir"],
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    assert bundle["models"]["_mf_stem"] == "mf_sgd_v1.0"


def test_env_var_overrides_mf_selection(temp_artifacts_dir: dict[str, Any]):
    """Test that APP_MF_MODEL_STEM environment variable overrides model selection."""
    models_dir = temp_artifacts_dir["models_dir"]

    # Add a second MF model
    mf_model_2 = MockMFModel()
    joblib.dump(mf_model_2, models_dir / "mf_sgd_v2.0.joblib")

    # Set environment variable to select specific model
    with patch.dict("os.environ", {"APP_MF_MODEL_STEM": "mf_sgd_v2.0"}):
        bundle = build_artifacts(
            data_dir=temp_artifacts_dir["data_dir"],
            models_dir=models_dir,
            reports_dir=temp_artifacts_dir["reports_dir"],
        )

        assert bundle["models"]["_mf_stem"] == "mf_sgd_v2.0"


def test_optional_knn_model_loaded_when_present(temp_artifacts_dir: dict[str, Any]):
    """Test that kNN model is loaded when present but doesn't block startup if missing."""
    models_dir = temp_artifacts_dir["models_dir"]

    # Add a kNN model (simple mock object)
    knn_model = {"model": "mock_knn"}
    joblib.dump(knn_model, models_dir / "item_knn_sklearn_v1.0.joblib")

    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=models_dir,
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    assert "knn" in bundle["models"]
    assert "_knn_stem" in bundle["models"]


def test_missing_optional_artifacts_dont_block_startup(temp_artifacts_dir: dict[str, Any]):
    """Test that missing optional artifacts (kNN, TF-IDF, embeddings) don't prevent loading."""
    # Only MF model exists (created by fixture)
    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=temp_artifacts_dir["models_dir"],
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    # Core bundle should still be valid
    assert "metadata" in bundle
    assert "models" in bundle
    assert "mf" in bundle["models"]

    # Optional models may or may not be present
    # The key is that build_artifacts didn't raise


def test_artifact_contract_error_has_details():
    """Test that ArtifactContractError stores details list correctly."""
    details = ["Detail 1", "Detail 2", "Detail 3"]
    error = ArtifactContractError("Test error message", details=details)

    assert str(error) == "Test error message"
    assert error.details == details


def test_artifact_contract_error_without_details():
    """Test that ArtifactContractError works without details."""
    error = ArtifactContractError("Test error message")

    assert str(error) == "Test error message"
    assert error.details == []


def test_metadata_pruning_creates_required_columns(temp_artifacts_dir: dict[str, Any]):
    """Test that metadata pruning ensures all required columns exist."""
    bundle = build_artifacts(
        data_dir=temp_artifacts_dir["data_dir"],
        models_dir=temp_artifacts_dir["models_dir"],
        reports_dir=temp_artifacts_dir["reports_dir"],
    )

    metadata = bundle["metadata"]

    # Check that key columns exist (from MIN_METADATA_COLUMNS constant)
    required_columns = [
        "anime_id",
        "title_display",
        "genres",
        "synopsis_snippet",
        "type",
        "mal_score",
        "episodes",
    ]

    for col in required_columns:
        assert col in metadata.columns, f"Missing required column: {col}"


def test_determinism_is_set():
    """Test that set_determinism is called during artifact loading."""
    # This is an indirect test - we verify that random operations are deterministic
    # after calling build_artifacts by checking that numpy random state is consistent
    import numpy as np

    # Note: We can't easily test this without creating real artifacts,
    # but we can at least verify the function doesn't error
    from src.app.artifacts_loader import set_determinism

    set_determinism(seed=12345)
    val1 = np.random.randint(0, 1000)

    set_determinism(seed=12345)
    val2 = np.random.randint(0, 1000)

    assert val1 == val2, "Determinism not working as expected"


def test_stem_constants_resolve_to_real_artifacts():
    """The declared stems must name files that exist when models/ is populated.

    Skips where the artifacts are absent (CI, fresh clone without LFS pull).
    """
    from src.app.constants import DEFAULT_KNN_MODEL_STEM, DEFAULT_MF_MODEL_STEM
    from src.models.constants import KNN_MODEL_STEM, MF_MODEL_STEM, MODELS_DIR

    assert DEFAULT_MF_MODEL_STEM == MF_MODEL_STEM
    assert DEFAULT_KNN_MODEL_STEM == KNN_MODEL_STEM

    if not any(MODELS_DIR.glob("*.joblib")):
        pytest.skip("No model artifacts present (LFS not pulled)")

    for stem in (MF_MODEL_STEM, KNN_MODEL_STEM):
        assert (MODELS_DIR / f"{stem}.joblib").exists(), f"Missing artifact for stem: {stem}"


def test_one_artifact_per_model_family():
    """One stem per family, so selection resolves without APP_*_STEM env vars."""
    from src.models.constants import MODELS_DIR

    artifacts = sorted(p.stem for p in MODELS_DIR.glob("*.joblib"))
    if not artifacts:
        pytest.skip("No model artifacts present (LFS not pulled)")

    families = (
        "mf_sgd",
        "item_knn_sklearn",
        "synopsis_tfidf",
        "synopsis_embeddings",
        "synopsis_neural_embeddings",
    )
    for family in families:
        matches = [a for a in artifacts if a.startswith(family)]
        assert len(matches) <= 1, f"Multiple {family} artifacts: {matches}"


# ---------------------------------------------------------------------------
# Tests: Load report + expected-family notice
# ---------------------------------------------------------------------------


def _build(dirs: dict[str, Any]) -> dict[str, Any]:
    return build_artifacts(
        data_dir=dirs["data_dir"],
        models_dir=dirs["models_dir"],
        reports_dir=dirs["reports_dir"],
    )


def test_load_report_marks_absent_family_missing(temp_artifacts_dir: dict[str, Any], caplog):
    """With only MF on disk, every optional family is reported missing with a reason and a warning."""
    with caplog.at_level("WARNING", logger="src.app.artifacts_loader"):
        bundle = _build(temp_artifacts_dir)

    report = bundle["load_report"]
    assert report["mf"]["loaded"] is True
    assert report["mf"]["stem"] == "mf_sgd_v1.0"
    for family in ("knn", "synopsis_tfidf", "synopsis_embeddings", "synopsis_neural_embeddings"):
        assert report[family]["loaded"] is False
        assert report[family]["stem"] is None
        assert report[family]["reason"]
    assert "Synopsis TF-IDF not loaded" in caplog.text


def test_load_report_marks_present_family_loaded(temp_artifacts_dir: dict[str, Any]):
    joblib.dump({"vectorizer": "mock"}, temp_artifacts_dir["models_dir"] / "synopsis_tfidf_v1.joblib")

    report = _build(temp_artifacts_dir)["load_report"]

    assert report["synopsis_tfidf"]["loaded"] is True
    assert report["synopsis_tfidf"]["stem"] == "synopsis_tfidf_v1"
    assert report["synopsis_tfidf"]["size_mb"] is not None
    assert report["synopsis_tfidf"]["reason"] is None


def test_load_report_names_ambiguous_family(temp_artifacts_dir: dict[str, Any]):
    models_dir = temp_artifacts_dir["models_dir"]
    joblib.dump({"a": 1}, models_dir / "synopsis_tfidf_v1.joblib")
    joblib.dump({"b": 2}, models_dir / "synopsis_tfidf_v2.joblib")

    bundle = _build(temp_artifacts_dir)

    entry = bundle["load_report"]["synopsis_tfidf"]
    assert entry["loaded"] is False
    assert "ambiguous" in entry["reason"]
    assert "APP_SYNOPSIS_TFIDF_STEM" in entry["reason"]
    assert "synopsis_tfidf" not in bundle["models"]


def test_missing_expected_families():
    from src.app.artifacts_loader import missing_expected_families

    report = {
        "mf": {"loaded": True},
        "knn": {"loaded": False, "reason": "gone"},
    }
    assert missing_expected_families(report, expected=("mf", "knn", "synopsis_tfidf")) == [
        "knn",
        "synopsis_tfidf",
    ]
    assert missing_expected_families(report, expected=("mf",)) == []


def test_expected_family_notice_fires(temp_artifacts_dir: dict[str, Any]):
    from app import display

    report = _build(temp_artifacts_dir)["load_report"]

    notice = display.artifact_notice(report)
    assert notice is not None
    assert "Synopsis TF-IDF" in notice
    assert "MF," not in notice
    with patch.object(display.st, "warning") as warn:
        display.render_artifact_notice(report)
    warn.assert_called_once_with(notice)


def test_expected_family_notice_silent_when_all_loaded():
    from app import display
    from src.app.constants import EXPECTED_MODEL_FAMILIES

    report = {f: {"loaded": True} for f in EXPECTED_MODEL_FAMILIES}
    assert display.artifact_notice(report) is None
    assert display.artifact_notice(None) is None
    with patch.object(display.st, "warning") as warn:
        display.render_artifact_notice(report)
    warn.assert_not_called()


@pytest.mark.parametrize("missing", [None, float("nan"), pd.NA, ""])
def test_missing_synopsis_gives_an_empty_snippet(missing):
    """astype(str) used to turn a missing synopsis into the word "None"."""
    from src.app.artifacts_loader import _prune_metadata

    df = pd.DataFrame({"anime_id": [1, 2], "synopsis": pd.Series([missing, "x" * 300], dtype=object)})

    snippets = _prune_metadata(df)["synopsis_snippet"].tolist()

    assert snippets == ["", "x" * 240 + "…"]


def test_real_synopsis_artifacts_cover_the_catalog():
    """Every catalog ID has a row in all three synopsis artifacts (skips without LFS objects)."""
    from src.data.synopsis_artifacts import SYNOPSIS_FAMILIES, family_paths, missing_catalog_ids
    from src.models.constants import MODELS_DIR

    catalog = MODELS_DIR.parent / "data" / "processed" / "anime_metadata.parquet"
    paths = [p for family in SYNOPSIS_FAMILIES for p in family_paths(MODELS_DIR, family)]
    if not paths or not catalog.exists():
        pytest.skip("No synopsis artifacts present")
    if any(p.read_bytes()[:40].startswith(b"version https://git-lfs") for p in paths):
        pytest.skip("Synopsis artifacts are LFS pointers")

    assert len(paths) == len(SYNOPSIS_FAMILIES)
    ids = pd.read_parquet(catalog, columns=["anime_id"])["anime_id"]
    for path in paths:
        assert missing_catalog_ids(joblib.load(path), ids) == [], path.name
