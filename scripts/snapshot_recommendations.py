"""Snapshot top-20 recommendations for fixed queries, and compare against an earlier snapshot.

Queries: every seed in data/samples/golden_queries_phase4.json, plus each demo profile
(data/user_profiles/demo_*_profile.json). They run through the app's scoring pipeline with the
app's default weights and no filters, via the query functions in smoke_artifacts.py.

Run:
    python scripts/snapshot_recommendations.py --out docs/catalog_refresh/baseline.json
    python scripts/snapshot_recommendations.py --compare docs/catalog_refresh/baseline.json

The file has three parts: "queries" (identical between runs on unchanged data), "catalog" (which
data and artifacts produced them) and "performance" (peak memory and query time, which vary from
run to run).

--compare takes the seed IDs from the earlier snapshot, so a renamed title still compares the same
query, and matches results by anime_id. Changed recommendations are reported, not treated as an
error. A list can hold fewer than 20 titles: the pipeline drops banned genres after cutting to
size, and the snapshot records what the app would show. Exit code is non-zero when a query fails, repeats differ, or snapshots are not comparable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
import statistics
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.pipeline_runner import build_recommender_engine
from scripts.smoke_artifacts import (
    _RssSampler,
    build_common_context,
    run_profile_query,
    run_seed_query,
)
from src.app.artifacts_loader import build_artifacts, missing_expected_families
from src.data.user_profiles import PROFILES_DIR, load_profile

TOP_N = 20
REPEATS = 2
GOLDEN_QUERIES = ROOT_DIR / "data" / "samples" / "golden_queries_phase4.json"


class SnapshotError(RuntimeError):
    """The snapshot could not be produced, or two snapshots cannot be compared."""


def resolve_seeds(golden: dict[str, Any], titles: dict[int, str]) -> list[tuple[str, int]]:
    """(query id, anime_id) per golden query; each seed title must match exactly one title."""
    ids_by_title: dict[str, list[int]] = {}
    for aid, title in titles.items():
        ids_by_title.setdefault(title, []).append(aid)
    seeds = []
    for query in golden["queries"]:
        (seed_title,) = query["seed_titles"]
        matches = ids_by_title.get(seed_title, [])
        if len(matches) != 1:
            raise SnapshotError(f"seed '{seed_title}' matches {len(matches)} catalog titles, expected 1")
        seeds.append((query["id"], matches[0]))
    return seeds


def profile_digest(profile: dict[str, Any]) -> str:
    """Hash of the inputs that drive a personalized query."""
    ratings = sorted((int(k), float(v)) for k, v in profile["ratings"].items())
    watched = sorted(int(x) for x in profile["watched_ids"])
    return hashlib.sha256(json.dumps([ratings, watched]).encode()).hexdigest()[:16]


def repeat_query(run: Callable[[], tuple[list[dict], list[str]]], label: str) -> tuple[list[int], float]:
    """Run a query REPEATS times; return its ranked IDs and the fastest time in milliseconds."""
    rankings, times = [], []
    for _ in range(REPEATS):
        start = time.perf_counter()
        recs, failures = run()
        times.append((time.perf_counter() - start) * 1000)
        if not recs:
            failures = [*failures, "no results"]
        if failures:
            raise SnapshotError(f"{label}: {'; '.join(failures)}")
        rankings.append([int(r["anime_id"]) for r in recs])
    if any(r != rankings[0] for r in rankings):
        raise SnapshotError(f"{label}: repeated runs returned different results")
    return rankings[0], min(times)


def take_snapshot(seed_ids: list[tuple[str, int]] | None = None) -> dict[str, Any]:
    """Run every query on the current data. ``seed_ids`` overrides the golden-file seeds."""
    sampler = _RssSampler().start()
    try:
        bundle = build_artifacts(
            data_dir=ROOT_DIR / "data" / "processed",
            models_dir=ROOT_DIR / "models",
            reports_dir=ROOT_DIR / "reports",
        )
        load_report = bundle["load_report"]
        if missing := missing_expected_families(load_report):
            raise SnapshotError(f"expected model families not loaded: {', '.join(missing)}")
        metadata = bundle["metadata"]
        titles = dict(zip(metadata["anime_id"].astype(int), metadata["title_display"].astype(str), strict=True))
        engine = build_recommender_engine(bundle)
        common = build_common_context(engine, bundle)

        if seed_ids is None:
            seed_ids = resolve_seeds(json.loads(GOLDEN_QUERIES.read_text(encoding="utf-8")), titles)

        def seed_run(seed_id: int) -> tuple[list[dict], list[str]]:
            recs, _, _ = run_seed_query(engine, common, seed_id, titles[seed_id], TOP_N)
            return recs, []

        queries: list[dict[str, Any]] = []
        query_ms: dict[str, float] = {}
        jobs: list[tuple[dict[str, Any], Callable[[], tuple[list[dict], list[str]]]]] = []
        for query_id, seed_id in seed_ids:
            if seed_id not in titles:
                raise SnapshotError(f"seed {seed_id} ({query_id}) is not in the catalog")
            # A seed outside the ratings snapshot has no collaborative signal: content only, like the app.
            seed = {"anime_id": seed_id, "title": titles[seed_id], "has_ratings": engine.is_in_training(seed_id)}
            head = {"id": query_id, "mode": "seed", "seed": seed}
            jobs.append((head, lambda seed_id=seed_id: seed_run(seed_id)))
        for path in sorted(PROFILES_DIR.glob("demo_*_profile.json")):
            username = path.name.removesuffix("_profile.json")
            profile = load_profile(username)
            if profile is None:
                raise SnapshotError(f"profile '{username}' could not be loaded")
            head = {"id": username, "mode": "personalized", "profile_digest": profile_digest(profile)}
            jobs.append((head, lambda profile=profile: run_profile_query(engine, common, profile, TOP_N)))

        # The first query of a process pays one-off warm-up costs, so it is not timed.
        jobs[0][1]()
        for head, run in jobs:
            ranked, query_ms[head["id"]] = repeat_query(run, head["id"])
            recommendations = [{"anime_id": aid, "title": titles.get(aid, f"Anime {aid}")} for aid in ranked]
            queries.append({**head, "recommendations": recommendations})
    finally:
        sampler.stop()

    return {
        "top_n": TOP_N,
        "queries": queries,
        "catalog": {
            "titles": len(metadata),
            "artifacts": {family: entry["stem"] for family, entry in sorted(load_report.items()) if entry["loaded"]},
        },
        "performance": {
            "platform": f"{platform.system()}, Python {platform.python_version()}",
            "peak_rss_mb": round(sampler.peak / 1024**2),
            "query_ms_median": round(statistics.median(query_ms.values())),
            "query_ms_max": round(max(query_ms.values())),
            "query_ms": {k: round(v) for k, v in query_ms.items()},
        },
    }


def compare_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Per query: overlap, whether the order is unchanged, and the titles that entered or left."""
    if before["top_n"] != after["top_n"]:
        raise SnapshotError(f"snapshots differ in size: top {before['top_n']} and top {after['top_n']}")
    after_by_id = {q["id"]: q for q in after["queries"]}
    if set(after_by_id) != {q["id"] for q in before["queries"]}:
        raise SnapshotError("snapshots do not contain the same queries")

    diffs = []
    for old in before["queries"]:
        new = after_by_id[old["id"]]
        if old.get("profile_digest") != new.get("profile_digest"):
            raise SnapshotError(f"{old['id']}: the profile's ratings changed, so results are not comparable")
        if (old.get("seed") or {}).get("anime_id") != (new.get("seed") or {}).get("anime_id"):
            raise SnapshotError(f"{old['id']}: the seed changed, so results are not comparable")
        old_ids = [r["anime_id"] for r in old["recommendations"]]
        new_ids = [r["anime_id"] for r in new["recommendations"]]
        diffs.append(
            {
                "id": old["id"],
                "overlap": len(set(old_ids) & set(new_ids)),
                "identical": old_ids == new_ids,
                "entered": [
                    {**r, "rank": i} for i, r in enumerate(new["recommendations"], 1) if r["anime_id"] not in old_ids
                ],
                "left": [
                    {**r, "rank": i} for i, r in enumerate(old["recommendations"], 1) if r["anime_id"] not in new_ids
                ],
            }
        )
    return diffs


def print_comparison(before: dict[str, Any], after: dict[str, Any], diffs: list[dict[str, Any]]) -> None:
    sizes = {q["id"]: len(q["recommendations"]) for q in before["queries"]}
    for diff in diffs:
        note = " (identical)" if diff["identical"] else "" if diff["entered"] or diff["left"] else " (same titles, new order)"
        print(f"\n{diff['id']}: {diff['overlap']}/{sizes[diff['id']]} kept{note}")
        for sign, key in (("+", "entered"), ("-", "left")):
            for rec in diff[key]:
                print(f"  {sign} #{rec['rank']:<2} {rec['title']}  [{rec['anime_id']}]")

    print(f"\nIdentical queries: {sum(d['identical'] for d in diffs)}/{len(diffs)}")
    print(f"Kept overall: {sum(d['overlap'] for d in diffs)}/{sum(sizes.values())}")
    print(f"Catalog titles: {before['catalog']['titles']} -> {after['catalog']['titles']}")
    old_art, new_art = before["catalog"]["artifacts"], after["catalog"]["artifacts"]
    for family in sorted(set(old_art) | set(new_art)):
        if old_art.get(family) != new_art.get(family):
            print(f"  {family}: {old_art.get(family)} -> {new_art.get(family)}")
    old_perf, new_perf = before["performance"], after["performance"]
    print(f"Peak memory: {old_perf['peak_rss_mb']} -> {new_perf['peak_rss_mb']} MB")
    print(f"Median query time: {old_perf['query_ms_median']} -> {new_perf['query_ms_median']} ms")
    if old_perf["platform"] != new_perf["platform"]:
        print(f"  Different machines: {old_perf['platform']} and {new_perf['platform']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="write the snapshot to this JSON file")
    parser.add_argument("--compare", type=Path, metavar="BASELINE", help="report what changed since this snapshot")
    args = parser.parse_args()
    if not args.out and not args.compare:
        parser.error("give --out, --compare, or both")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    try:
        before = json.loads(args.compare.read_text(encoding="utf-8")) if args.compare else None
        seed_ids = [(q["id"], q["seed"]["anime_id"]) for q in before["queries"] if q["mode"] == "seed"] if before else None
        snapshot = take_snapshot(seed_ids)
        diffs = compare_snapshots(before, snapshot) if before else None
    except (SnapshotError, FileNotFoundError) as exc:
        print(f"SNAPSHOT FAIL: {exc}")
        return 1

    if before and diffs is not None:
        print_comparison(before, snapshot, diffs)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        perf = snapshot["performance"]
        print(
            f"Wrote {len(snapshot['queries'])} queries to {args.out} "
            f"(peak {perf['peak_rss_mb']} MB, median query {perf['query_ms_median']} ms)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
