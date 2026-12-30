"""Build a deterministic synopsis TF-IDF similarity artifact (Phase 4 experiment).

Reads:
  - data/processed/anime_metadata.parquet

Writes:
  - models/synopsis_tfidf_<version>.joblib
    (replaces the previous one once the new file validates)
  - the synopsis_tfidf entry of data/processed/artifacts_manifest.json

Usage (PowerShell):
  python scripts/build_synopsis_tfidf_artifact.py

Optional:
  --metadata-path data/processed/anime_metadata.parquet
  --out-stem synopsis_tfidf
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd

from src.app.synopsis_tfidf import build_synopsis_tfidf_artifact, validate_synopsis_tfidf_artifact
from src.data.synopsis_artifacts import publish_artifact


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Build synopsis TF-IDF artifact")
    ap.add_argument("--metadata-path", type=Path, default=Path("data/processed/anime_metadata.parquet"))
    ap.add_argument("--models-dir", type=Path, default=Path("models"))
    ap.add_argument("--manifest-path", type=Path, default=Path("data/processed/artifacts_manifest.json"))
    ap.add_argument("--out-stem", type=str, default="synopsis_tfidf")
    return ap.parse_args()


def main() -> None:
    args = parse_args()

    meta_path: Path = args.metadata_path
    if not meta_path.exists():
        raise FileNotFoundError(f"Metadata parquet not found: {meta_path}")

    print(f"[load] {meta_path}")
    meta = pd.read_parquet(meta_path)
    print(f"[info] metadata shape: {meta.shape}")

    print("[build] synopsis TF-IDF")
    artifact = build_synopsis_tfidf_artifact(meta)
    artifact = validate_synopsis_tfidf_artifact(artifact)

    entry = {
        "created_utc": artifact.created_utc,
        "schema": artifact.schema,
        "vocab_size": int(artifact.vocab_size),
        "vectorizer_params": artifact.vectorizer_params,
        "text_field": artifact.text_field,
    }
    out_path = publish_artifact(
        artifact,
        family=args.out_stem,
        models_dir=args.models_dir,
        manifest_path=args.manifest_path,
        manifest_entry=entry,
        catalog_ids=meta["anime_id"],
        validate=validate_synopsis_tfidf_artifact,
    )
    print(f"[save] {out_path} (vocab={artifact.vocab_size}, items={len(artifact.anime_ids)})")
    print(f"[manifest] updated: {args.manifest_path}")


if __name__ == "__main__":
    main()
