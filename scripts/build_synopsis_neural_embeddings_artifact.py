"""Linux-only: build the neural synopsis embeddings artifact.

Reads:
  - data/processed/anime_metadata.parquet

Writes:
  - models/synopsis_neural_embeddings_<version>.joblib
    (replaces the previous one once the new file validates)
  - the synopsis_neural_embeddings entry of data/processed/artifacts_manifest.json

Runs on any Linux machine (WSL2, a CI runner) with requirements-wsl-neural.txt installed.
Windows is blocked so that its environment stays torch-free, like the deployed app's.

Vectors are reused from the artifact in --reuse-from (default: --models-dir) when a title's preprocessed text is unchanged and
the model and preprocessing match; only the rest is encoded. --full encodes everything.

Determinism:
  - Stable iteration order by anime_id (mergesort)
  - Fixed model id (default: sentence-transformers/all-MiniLM-L6-v2)
  - Fixed preprocessing/truncation
  - CPU inference only

Usage:
  python scripts/build_synopsis_neural_embeddings_artifact.py

Options:
  --metadata-path data/processed/anime_metadata.parquet
  --models-dir models
  --manifest-path data/processed/artifacts_manifest.json
  --out-stem synopsis_neural_embeddings
  --model-name sentence-transformers/all-MiniLM-L6-v2
  --batch-size 64
  --max-chars 512
  --reuse-from models
  --full
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from src.app.synopsis_neural_embeddings import (
    SynopsisNeuralEmbeddingsArtifact,
    build_artifact_from_embeddings,
    validate_synopsis_neural_embeddings_artifact,
)
from src.data.synopsis_artifacts import family_paths, publish_artifact


def _is_supported_platform() -> bool:
    return sys.platform.startswith("linux")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Build synopsis neural embeddings artifact (Linux-only)")
    ap.add_argument("--metadata-path", type=Path, default=Path("data/processed/anime_metadata.parquet"))
    ap.add_argument("--models-dir", type=Path, default=Path("models"))
    ap.add_argument("--manifest-path", type=Path, default=Path("data/processed/artifacts_manifest.json"))
    ap.add_argument("--out-stem", type=str, default="synopsis_neural_embeddings")
    ap.add_argument("--model-name", type=str, default="sentence-transformers/all-MiniLM-L6-v2")
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--max-chars", type=int, default=512)
    ap.add_argument("--reuse-from", type=Path, default=None, help="folder of the stored vectors (default: --models-dir)")
    ap.add_argument("--full", action="store_true", help="encode every synopsis, reusing nothing")
    return ap.parse_args()


def prepare_text(value: Any, *, max_chars: int, suffix: str = "…") -> str:
    """The text that gets encoded; "" for a missing synopsis (None, NaN, or blank)."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:max_chars] + suffix if len(text) > max_chars else text


def text_hash(text: str) -> bytes:
    return sha256(text.encode("utf-8")).hexdigest().encode("ascii") if text else b""


def embed_texts(
    texts: list[str],
    *,
    encode: Callable[[list[str]], np.ndarray],
    previous: SynopsisNeuralEmbeddingsArtifact | None,
    model_name: str,
    preprocessing: dict[str, Any],
) -> tuple[np.ndarray, np.ndarray, int]:
    """Return (embeddings, text hashes, number of texts encoded). Empty texts get zero vectors."""
    hashes = np.array([text_hash(t) for t in texts], dtype="S64")

    stored: dict[bytes, np.ndarray] = {}
    if (
        previous is not None
        and previous.text_hashes is not None
        and previous.model_name == model_name
        and previous.text_preprocessing == preprocessing
    ):
        stored = dict(zip(previous.text_hashes.tolist(), previous.embeddings, strict=True))

    to_encode = [i for i, t in enumerate(texts) if t and hashes[i] not in stored]
    if to_encode:
        encoded = np.asarray(encode([texts[i] for i in to_encode]), dtype=np.float32)
        dim = int(encoded.shape[1])
        if stored and previous is not None and dim != previous.dim:
            raise RuntimeError(f"Model gives {dim} dimensions but the stored vectors have {previous.dim}")
    elif stored and previous is not None:
        dim = previous.dim
    else:
        raise ValueError("No non-empty synopses to embed")

    embeddings = np.zeros((len(texts), dim), dtype=np.float32)
    for i, t in enumerate(texts):
        if t and hashes[i] in stored:
            embeddings[i] = stored[hashes[i]]
    if to_encode:
        embeddings[to_encode] = encoded
    return embeddings, hashes, len(to_encode)


def _load_previous(models_dir: Path, family: str) -> SynopsisNeuralEmbeddingsArtifact | None:
    import joblib

    paths = family_paths(models_dir, family)
    return validate_synopsis_neural_embeddings_artifact(joblib.load(paths[-1])) if paths else None


def _library_versions() -> dict[str, str]:
    from importlib.metadata import version

    return {n: version(n) for n in ("numpy", "pandas", "sentence-transformers", "transformers", "torch")}


def main() -> None:
    if not _is_supported_platform():
        raise RuntimeError("This builder runs on Linux only (on Windows, use WSL2), so Windows stays torch-free.")

    # Keep tokenizers/threads deterministic-ish.
    os.environ.setdefault("PYTHONHASHSEED", "0")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ.setdefault("OMP_NUM_THREADS", "1")

    args = parse_args()

    meta_path: Path = args.metadata_path
    if not meta_path.exists():
        raise FileNotFoundError(f"Metadata parquet not found: {meta_path}")

    print(f"[load] {meta_path}")
    meta = pd.read_parquet(meta_path, columns=["anime_id", "synopsis"]).sort_values("anime_id", kind="mergesort")
    print(f"[info] titles: {len(meta)}")

    max_chars = int(args.max_chars)
    texts = [prepare_text(s, max_chars=max_chars) for s in meta["synopsis"]]
    preprocessing = {
        "whitespace_collapse": True,
        "strip": True,
        "truncate": {"max_chars": max_chars, "suffix": "…"},
        "missing_synopsis": "zero_vector",
        "text_field": "synopsis",
    }
    model_name = str(args.model_name)

    def encode(batch: list[str]) -> np.ndarray:
        import torch  # type: ignore
        from sentence_transformers import SentenceTransformer  # type: ignore

        torch.manual_seed(0)
        torch.use_deterministic_algorithms(True)
        print(f"[model] loading: {model_name} (cpu)")
        return SentenceTransformer(model_name, device="cpu").encode(
            batch,
            batch_size=int(args.batch_size),
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=True,
        )

    embeddings, hashes, n_encoded = embed_texts(
        texts,
        encode=encode,
        previous=None if args.full else _load_previous(args.reuse_from or args.models_dir, args.out_stem),
        model_name=model_name,
        preprocessing=preprocessing,
    )
    n_text = sum(1 for t in texts if t)
    print(f"[encode] encoded {n_encoded}, reused {n_text - n_encoded}, missing synopsis {len(texts) - n_text}")

    artifact = build_artifact_from_embeddings(
        anime_ids=meta["anime_id"].to_numpy(dtype=np.int64, copy=True),
        embeddings=embeddings,
        model_name=model_name,
        model_library_versions=_library_versions(),
        text_preprocessing=preprocessing,
        text_hashes=hashes,
    )

    entry = {
        "created_utc": artifact.created_utc,
        "schema": artifact.schema,
        "model_name": artifact.model_name,
        "model_library_versions": artifact.model_library_versions,
        "text_field": artifact.text_field,
        "text_preprocessing": artifact.text_preprocessing,
        "dim": int(artifact.dim),
        "normalized": bool(artifact.normalized),
        "config_hash": artifact.config_hash,
        "anime_ids_hash": artifact.anime_ids_hash,
        "build_timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    out_path = publish_artifact(
        artifact,
        family=args.out_stem,
        models_dir=args.models_dir,
        manifest_path=args.manifest_path,
        manifest_entry=entry,
        catalog_ids=meta["anime_id"],
        validate=validate_synopsis_neural_embeddings_artifact,
    )
    print(f"[save] {out_path} (dim={artifact.dim}, items={len(artifact.anime_ids)})")
    print(f"[manifest] updated: {args.manifest_path}")


if __name__ == "__main__":
    main()
