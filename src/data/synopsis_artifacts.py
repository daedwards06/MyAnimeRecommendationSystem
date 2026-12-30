"""Publishing and coverage checks shared by the three synopsis artifact builders.

The loader refuses to choose between two stems of one family, so a rebuild has to leave exactly
one behind. ``publish_artifact`` checks the new file first, then swaps it for the old one.
``swap_files`` does the swap, for one family or for a whole catalog refresh.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Sequence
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


def swap_files(placements: Sequence[tuple[Path, Path]], *, remove: Iterable[Path] = ()) -> None:
    """Move each (staged, target) file into place and delete ``remove``, or change nothing.

    Any failure puts every previous file back. Staged files must be on the targets' filesystem.
    """
    set_aside: list[tuple[Path, Path]] = []
    placed: list[Path] = []
    try:
        for old in dict.fromkeys([*remove, *(target for _, target in placements)]):
            if old.exists():
                # Does not end in .joblib, so the loader never picks up a half-finished swap.
                aside = old.with_name(old.name + ".old")
                old.replace(aside)
                set_aside.append((old, aside))
        for staged, target in placements:
            target.parent.mkdir(parents=True, exist_ok=True)
            staged.replace(target)
            placed.append(target)
    except BaseException:
        for target in placed:
            target.unlink(missing_ok=True)
        for old, aside in set_aside:
            aside.replace(old)
        raise
    for _, aside in set_aside:
        aside.unlink(missing_ok=True)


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
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    models_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    stem = f"{family}_{datetime.now(UTC).strftime('v%Y.%m.%d_%H%M%S')}"
    out_path = models_dir / f"{stem}.joblib"
    staged = models_dir / f"{stem}.joblib.new"
    staged_manifest = manifest_path.with_name(manifest_path.name + ".new")

    try:
        joblib.dump(artifact, staged, compress=3)
        saved = validate(joblib.load(staged))
        missing = missing_catalog_ids(saved, catalog_ids)
        if missing:
            raise ValueError(f"{family}: {len(missing)} catalog title(s) have no row, e.g. {missing[:5]}")

        manifest[family] = [{"stem": stem, "path": out_path.as_posix(), **manifest_entry}]
        staged_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        swap_files(
            [(staged, out_path), (staged_manifest, manifest_path)],
            remove=family_paths(models_dir, family),
        )
    finally:
        staged.unlink(missing_ok=True)
        staged_manifest.unlink(missing_ok=True)
    return out_path
