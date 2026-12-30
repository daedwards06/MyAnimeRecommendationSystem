"""Smoke check against the real model artifacts (not the CI light-import stubs).

Loads the real bundle, prints which model families loaded, then runs one seed-based query
and one personalized query through the scoring-pipeline functions (no Streamlit runtime),
with the per-request item-kNN vectors the app builds.

Run:
    python scripts/smoke_artifacts.py        (or: make smoke)
    python scripts/smoke_artifacts.py --profile-memory

--profile-memory samples the process RSS (psutil) every 20 ms and prints it after each stage
plus the peak, i.e. what the app process needs to load the bundle and serve its first queries.

Exit code is non-zero when an expected family (EXPECTED_MODEL_FAMILIES) did not load, when
a synopsis artifact lacks a catalog title, or when either query returns fewer than TOP_N results.
"""

from __future__ import annotations

import argparse
import logging
import sys
import threading
from pathlib import Path

import numpy as np

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.pipeline_runner import RecommenderEngine, build_recommender_engine
from src.app.artifacts_loader import (
    FAMILY_LABELS,
    build_artifacts,
    missing_expected_families,
)
from src.app.constants import BALANCED_WEIGHTS, EXPECTED_MODEL_FAMILIES
from src.app.quality_filters import build_ranked_candidate_hygiene_exclude_ids
from src.app.scoring_pipeline import (
    ScoringContext,
    apply_post_filters,
    finalize_explanation_shares,
    run_personalized_pipeline,
    run_seed_based_pipeline,
)
from src.data.synopsis_artifacts import SYNOPSIS_FAMILIES, missing_catalog_ids
from src.data.user_profiles import load_profile
from src.models.user_embedding import generate_user_embedding

TOP_N = 10
SEED_ANIME_ID = 9253  # Steins;Gate
PROFILE_USERNAME = "example"  # data/user_profiles/example_profile.json


def _print_top(title: str, recs: list[dict], titles: dict[int, str]) -> None:
    print(f"\n{title} ({len(recs)} results)")
    for i, rec in enumerate(recs, 1):
        aid = int(rec["anime_id"])
        print(f"  {i:2d}. {titles.get(aid, f'Anime {aid}')}  [{aid}]")


class _RssSampler:
    """Background RSS sampler; RSS is what counts against a container memory limit."""

    def __init__(self, interval_s: float = 0.02) -> None:
        import psutil

        self._proc = psutil.Process()
        self._interval_s = interval_s
        self._stop = threading.Event()
        self.peak = self._proc.memory_info().rss
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.stages: list[tuple[str, int]] = []

    def _run(self) -> None:
        while not self._stop.wait(self._interval_s):
            self.peak = max(self.peak, self._proc.memory_info().rss)

    def start(self) -> _RssSampler:
        self.mark("start (imports done)")
        self._thread.start()
        return self

    def mark(self, stage: str) -> None:
        rss = self._proc.memory_info().rss
        self.peak = max(self.peak, rss)
        self.stages.append((stage, rss))

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def report(self) -> None:
        self.stop()
        mb = 1024 * 1024
        print("\nMemory (process RSS)")
        for stage, rss in self.stages:
            print(f"  {stage:<32} {rss / mb:7.0f} MB")
        print(f"  {'peak':<32} {self.peak / mb:7.0f} MB")


def _finish(recs: list[dict], ctx: ScoringContext) -> list[dict]:
    recs = finalize_explanation_shares(recs)
    recs = apply_post_filters(recs, ctx)
    return recs[: ctx.top_n]


def build_common_context(engine: RecommenderEngine, bundle: dict) -> dict:
    """ScoringContext fields shared by every query, with the app's default weights and no filters."""
    models = bundle["models"]
    return {
        "metadata": bundle["metadata"],
        "bundle": bundle,
        "weights": dict(BALANCED_WEIGHTS),
        "pop_pct_fn": engine.pop_pct_for_anime_id,
        "is_in_training_fn": engine.is_in_training,
        "mf_model": models.get("mf"),
        "mf_stem": models.get("_mf_stem"),
        "ranked_hygiene_exclude_ids": build_ranked_candidate_hygiene_exclude_ids(bundle["metadata"]),
    }


def run_seed_query(
    engine: RecommenderEngine, common: dict, seed_id: int, seed_title: str, top_n: int
) -> tuple[list[dict], str, bool]:
    """Seed-based query: same request size as the app with no profile and no filters.

    Returns (recommendations, active scoring path, whether the seed has an item-kNN vector).
    """
    # Per-request kNN vectors, built the way app/pipeline_runner.py builds them.
    seed_knn = engine.knn_scores({seed_id: 1.0}, center=False)
    recommender, components = engine.for_request(seed_knn)
    ctx = ScoringContext(
        **common,
        recommender=recommender,
        components=components,
        seed_ids=[seed_id],
        seed_titles=[seed_title],
        top_n=top_n,
        n_requested=top_n,
    )
    result = run_seed_based_pipeline(ctx)
    recs = _finish(result.ranked_items, ctx)
    return recs, result.active_scoring_path, seed_knn is not None


def run_profile_query(
    engine: RecommenderEngine, common: dict, profile: dict, top_n: int
) -> tuple[list[dict], list[str]]:
    """Personalized query: full strength, no seeds (app requests 10x when a profile is active).

    Returns (recommendations, failures).
    """
    failures: list[str] = []
    embedding = generate_user_embedding(
        ratings_dict=profile.get("ratings", {}),
        mf_model=common["mf_model"],
        method="weighted_average",
        normalize=True,
    )
    if float(np.linalg.norm(embedding)) <= 1e-8:
        failures.append("profile ratings do not overlap the MF training set (zero embedding)")
    profile_knn = engine.knn_scores(profile.get("ratings", {}), center=True)
    if profile_knn is None:
        failures.append("profile ratings do not overlap the kNN index (no item-kNN vector)")
    recommender, components = engine.for_request(profile_knn)
    ctx = ScoringContext(
        **common,
        recommender=recommender,
        components=components,
        personal_knn_scores=profile_knn,
        user_embedding=embedding,
        user_embedding_meta={"mf_stem": common["mf_stem"]},
        personalization_enabled=True,
        personalization_strength=1.0,
        active_profile=profile,
        watched_ids={int(x) for x in profile.get("watched_ids", [])},
        top_n=top_n,
        n_requested=top_n * 10,
    )
    result = run_personalized_pipeline(ctx)
    if result.personalization_blocked_reason:
        failures.append(f"personalized query blocked: {result.personalization_blocked_reason}")
    recs = _finish(result.ranked_items, ctx)
    return recs, failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile-memory", action="store_true", help="report process RSS per stage and peak")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    sampler = _RssSampler().start() if args.profile_memory else None
    try:
        return _run(sampler)
    finally:
        if sampler is not None:
            sampler.report()


def _run(sampler: _RssSampler | None) -> int:
    failures: list[str] = []

    bundle = build_artifacts(
        data_dir=ROOT_DIR / "data" / "processed",
        models_dir=ROOT_DIR / "models",
        reports_dir=ROOT_DIR / "reports",
    )
    load_report = bundle["load_report"]
    if sampler:
        sampler.mark("bundle loaded")

    print("Model families")
    for family in sorted(set(load_report) | set(EXPECTED_MODEL_FAMILIES)):
        entry = load_report.get(family) or {}
        label = FAMILY_LABELS.get(family, family)
        if entry.get("loaded"):
            print(f"  {label:<28} loaded   {entry['stem']}  ({entry['size_mb']} MB)")
        else:
            print(f"  {label:<28} MISSING  {entry.get('reason') or 'not in the load report'}")
    for family in missing_expected_families(load_report):
        failures.append(f"expected model family not loaded: {FAMILY_LABELS.get(family, family)}")

    metadata = bundle["metadata"]
    for family in SYNOPSIS_FAMILIES:
        if family in bundle["models"]:
            missing = missing_catalog_ids(bundle["models"][family], metadata["anime_id"])
            print(f"  {FAMILY_LABELS[family]:<28} covers {len(metadata) - len(missing)} of {len(metadata)} titles")
            if missing:
                failures.append(f"{FAMILY_LABELS[family]}: {len(missing)} catalog title(s) missing, e.g. {missing[:5]}")
    titles = dict(zip(metadata["anime_id"].astype(int), metadata["title_display"].astype(str), strict=False))
    engine = build_recommender_engine(bundle)
    if engine.recommender is None or engine.components is None:
        failures.append("recommender engine did not build")
        return _report(failures)
    if sampler:
        sampler.mark("engine built")

    if engine.knn_model is None:
        failures.append("kNN model has no item_user_matrix; item-kNN cannot be served")
    common = build_common_context(engine, bundle)

    seed_title = titles.get(SEED_ANIME_ID, str(SEED_ANIME_ID))
    seed_recs, scoring_path, seed_has_knn = run_seed_query(engine, common, SEED_ANIME_ID, seed_title, TOP_N)
    if not seed_has_knn:
        failures.append("seed has no item-kNN vector")
    _print_top(f"Seed-based: {seed_title} ({scoring_path})", seed_recs, titles)
    if sampler:
        sampler.mark("seed query done")
    if len(seed_recs) < TOP_N:
        failures.append(f"seed query returned {len(seed_recs)} < {TOP_N} results")

    # load_profile converts the JSON's string keys to the int anime_ids the MF index uses.
    profile = load_profile(PROFILE_USERNAME)
    if profile is None:
        failures.append(f"profile '{PROFILE_USERNAME}' not found")
        return _report(failures)
    pers_recs, pers_failures = run_profile_query(engine, common, profile, TOP_N)
    failures += pers_failures
    _print_top(f"Personalized: {profile.get('username')} ({PROFILE_USERNAME}_profile.json)", pers_recs, titles)
    if sampler:
        sampler.mark("personalized query done")
    if len(pers_recs) < TOP_N:
        failures.append(f"personalized query returned {len(pers_recs)} < {TOP_N} results")

    return _report(failures)


def _report(failures: list[str]) -> int:
    if failures:
        print("\nSMOKE FAIL")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nSMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
