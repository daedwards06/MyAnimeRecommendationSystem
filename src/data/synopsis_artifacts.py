"""Publishing and coverage checks shared by the three synopsis artifact builders.

The loader refuses to choose between two stems of one family, so a rebuild has to leave exactly
one behind. ``publish_artifact`` checks the new file first, then swaps it for the old one.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib

SYNOPSIS_FAMILIES: tuple[str, ...] = (
    "synopsis_tfidf",
    "synopsis_embeddings",
    "synopsis_neural_embeddings",
)


def missing_catalog_ids(artifact: Any, catalog_ids: Iterable[int]) -> list[int]:
    """Catalog IDs that have no row in the artifact, sorted."""
    return sorted({int(i) for i in catalog_ids} - {int(i) for i in artifact.anime_id_to_row})


def family_paths(models_dir: Path, family: str) -> list[Path]:
    return sorted(models_dir.glob(f"{family}_v*.joblib"))


def publish_artifact(
    artifact: Any,
    *,
    family: str,
    models_dir: Path,
    manifest_path: Path,
    manifest_entry: dict[str, Any],
    catalog_ids: Iterable[int],
    validate: Callable[[Any], Any],
) -> Path:
    """Write ``artifact`` as the only stem of ``family`` and record it in the manifest.

    The saved file is read back, validated, and checked against ``catalog_ids`` before any
    existing file is touched. If the swap itself fails, the previous files are put back.
    """
    manifest_text = manifest_path.read_text(encoding="utf-8") if manifest_path.exists() else None
    manifest = json.loads(manifest_text) if manifest_text is not None else {}

    models_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{family}_{datetime.now(UTC).strftime('v%Y.%m.%d_%H%M%S')}"
    out_path = models_dir / f"{stem}.joblib"
    # Neither suffix ends in .joblib, so the loader never picks up a half-finished swap.
    staged = models_dir / f"{stem}.joblib.new"

    set_aside: list[tuple[Path, Path]] = []
    placed = False
    try:
        joblib.dump(artifact, staged, compress=3)
        saved = validate(joblib.load(staged))
        missing = missing_catalog_ids(saved, catalog_ids)
        if missing:
            raise ValueError(f"{family}: {len(missing)} catalog title(s) have no row, e.g. {missing[:5]}")

        for old in family_paths(models_dir, family):
            aside = old.with_name(old.name + ".old")
            old.replace(aside)
            set_aside.append((old, aside))
        staged.replace(out_path)
        placed = True

        manifest[family] = [{"stem": stem, "path": out_path.as_posix(), **manifest_entry}]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    except BaseException:
        staged.unlink(missing_ok=True)
        if placed:
            out_path.unlink(missing_ok=True)
            if manifest_text is not None:
                manifest_path.write_text(manifest_text, encoding="utf-8")
        for old, aside in set_aside:
            aside.replace(old)
        raise

    for _, aside in set_aside:
        aside.unlink()
    return out_path
