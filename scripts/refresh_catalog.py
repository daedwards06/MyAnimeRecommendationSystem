"""Refresh the anime catalog from MyAnimeList (MAL) and rebuild what depends on it.

Usage (needs MAL_CLIENT_ID in the environment):
  python scripts/refresh_catalog.py --dry-run          # any platform; prints the report, writes nothing
  python scripts/refresh_catalog.py                    # Linux only (WSL2 or CI): the full refresh
  python scripts/refresh_catalog.py --from-year 2017   # every season from 2017

.github/workflows/catalog-refresh.yml runs it monthly, with --summary and --github-output.

Steps: fetch (listings, then each row that has no title), merge, build the three synopsis artifacts, validate, swap in. Everything is built in
a staging folder; the catalog, artifacts, manifest and report then replace the current files
together. A failure at any step leaves the current files as they were.

Files under data/processed/ and models/:
  - Refreshed, because the app reads them: anime_metadata.parquet, the synopsis_tfidf,
    synopsis_embeddings and synopsis_neural_embeddings artifacts, and artifacts_manifest.json.
  - Left alone, because only evaluation and training scripts read them: interactions, train/val/test,
    items, item_features_*, features/, slices/, phase4/, popularity, recommendations_sample, the user
    and item indexes, user_features, feature_stats.json and older anime_metadata_* snapshots.
  - Left alone, because they are trained on the fixed ratings snapshot: the MF, kNN and learned
    reranker models.
The demo profiles in data/user_profiles/ are frozen and never rebuilt.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import joblib
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.data.catalog_merge import Cutoffs, merge_catalog
from src.data.catalog_refresh import (
    MAX_REPLACED_SHARE,
    artifact_problems,
    catalog_problems,
    fetch_listings,
    is_meaningful,
    is_unchanged,
    look_up_blank_rows,
    needs_new_artifacts,
    remove_blank_rows,
    render_report,
    render_summary,
    seasons_to_fetch,
)
from src.data.mal_client import MalApiError, MalClient
from src.data.mal_normalize import MalRecordError, normalize_records
from src.data.persist import to_parquet
from src.data.synopsis_artifacts import SYNOPSIS_FAMILIES, family_paths, swap_files

CATALOG = Path("data/processed/anime_metadata.parquet")
MANIFEST = Path("data/processed/artifacts_manifest.json")
MODELS = Path("models")
REPORT = Path("reports/catalog_refresh.md")

Builder = Callable[[Path, Path], None]


class RefreshError(RuntimeError):
    """A refresh that stopped. The message is safe to print."""


def build_commands(root: Path, staging: Path) -> list[list[str]]:
    """The three artifact builders, reading and writing in ``staging``."""
    common = [
        "--metadata-path", str(staging / CATALOG),
        "--models-dir", str(staging / MODELS),
        "--manifest-path", str(staging / MANIFEST),
    ]
    # The staging folder starts empty, so the stored vectors have to come from the live one.
    extra = {"synopsis_neural_embeddings": ["--reuse-from", str(root / MODELS)]}
    return [
        [sys.executable, str(ROOT / "scripts" / f"build_{family}_artifact.py"), *common, *extra.get(family, [])]
        for family in SYNOPSIS_FAMILIES
    ]


def run_builders(root: Path, staging: Path) -> None:
    for command in build_commands(root, staging):
        print(f"\n== {Path(command[1]).name}", flush=True)
        if subprocess.run(command, cwd=ROOT).returncode != 0:
            raise RefreshError(f"{Path(command[1]).name} failed")


def load_families(models_dir: Path) -> dict[str, Any]:
    artifacts = {}
    for family in SYNOPSIS_FAMILIES:
        paths = family_paths(models_dir, family)
        if len(paths) != 1:
            raise RefreshError(f"Expected one {family} artifact in {models_dir}, found {len(paths)}")
        artifacts[family] = joblib.load(paths[0])
    return artifacts


def apply_refresh(
    root: Path,
    merged: pd.DataFrame,
    report_text: str,
    report_path: Path,
    *,
    rebuild: bool,
    build: Builder = run_builders,
) -> bool:
    """Build in a staging folder, check the result, then swap everything in together.

    Returns whether the synopsis artifacts were rebuilt.
    """
    # Inside the project, so that every swap is a rename on one filesystem.
    with tempfile.TemporaryDirectory(prefix=".catalog_refresh_", dir=root) as folder:
        staging = Path(folder)
        to_parquet(merged, staging / CATALOG)
        old_schema, new_schema = pq.read_schema(root / CATALOG), pq.read_schema(staging / CATALOG)
        if not new_schema.equals(old_schema):
            raise RefreshError("The saved catalog has different column types from the current one")
        ids = pd.read_parquet(staging / CATALOG, columns=["anime_id"])["anime_id"]
        if ids.tolist() != merged["anime_id"].tolist():
            raise RefreshError("The saved catalog does not hold the merged titles")

        placements = [(staging / CATALOG, root / CATALOG)]
        remove: list[Path] = []
        if not rebuild:
            # The artifacts can already be out of step, for example after a catalog edited by hand.
            rebuild = bool(artifact_problems(load_families(root / MODELS), ids))
        if rebuild:
            (staging / MODELS).mkdir()
            (staging / MANIFEST).write_text((root / MANIFEST).read_text(encoding="utf-8"), encoding="utf-8")
            build(root, staging)
            problems = artifact_problems(load_families(staging / MODELS), ids)
            if problems:
                raise RefreshError("; ".join(problems))
            manifest = json.loads((staging / MANIFEST).read_text(encoding="utf-8"))
            for family in SYNOPSIS_FAMILIES:
                (built,) = family_paths(staging / MODELS, family)
                (entry,) = manifest[family]
                entry["path"] = (MODELS / built.name).as_posix()
                placements.append((built, root / MODELS / built.name))
                remove += family_paths(root / MODELS, family)
            (staging / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            placements.append((staging / MANIFEST, root / MANIFEST))

        report_path.parent.mkdir(parents=True, exist_ok=True)
        # Beside its target, which --report can put on another filesystem.
        staged_report = report_path.with_name(report_path.name + ".new")
        try:
            staged_report.write_text(report_text, encoding="utf-8")
            swap_files([*placements, (staged_report, report_path)], remove=remove)
        finally:
            staged_report.unlink(missing_ok=True)
    return rebuild


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def refresh(args: argparse.Namespace, client: MalClient, *, root: Path, today: date, build: Builder) -> int:
    seasons = seasons_to_fetch(today, count=args.seasons, from_year=args.from_year)
    print(f"Fetching the upcoming ranking and {len(seasons)} seasons from MAL", file=sys.stderr)
    current = pd.read_parquet(root / CATALOG)
    listings = fetch_listings(client, seasons, today=today)
    look_up_blank_rows(client, current, listings)
    rows = normalize_records(listings.nodes, retrieved_at=datetime.now(UTC))

    cutoffs = Cutoffs(args.min_members, args.min_members_upcoming)
    merged, changes = merge_catalog(current, rows, cutoffs)
    if args.remove_blank:
        try:
            merged = remove_blank_rows(merged, changes, args.remove_blank, listings.not_found)
        except ValueError as exc:
            raise RefreshError(str(exc)) from None
    problems = catalog_problems(
        current, merged, [row["anime_id"] for row in rows], max_replaced_share=args.max_replaced_share,
        removed=changes.removed,
    )
    text = render_report(
        current, merged, rows, changes, listings=listings, cutoffs=cutoffs, problems=problems, today=today
    )

    def summarize(outcome: str, *, review: bool = False) -> None:
        if args.summary:
            write_text(args.summary, render_summary(
                current, merged, changes, fetched_ids=[row["anime_id"] for row in rows],
                max_replaced_share=args.max_replaced_share, problems=problems, outcome=outcome,
            ))
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as output:
                output.write(f"needs_review={str(review).lower()}\n")

    if args.dry_run or problems:
        print(text)
        if args.dry_run and args.report:
            write_text(args.report, text)
        if problems:
            summarize("Refresh stopped: a validation gate failed. Nothing was changed.")
            print("Refresh stopped: a validation gate failed. Nothing was changed.", file=sys.stderr)
            return 1
        would = "would need a review" if is_meaningful(changes) else "has nothing to review"
        summarize(f"Dry run: nothing was changed. A full run {would}.")
        print("Dry run: nothing was changed.", file=sys.stderr)
        return 0
    if is_unchanged(changes):
        summarize("MAL has nothing new. Nothing was changed.")
        print("MAL has nothing new. Nothing was changed.")
        return 0

    report_path = args.report or root / REPORT
    rebuilt = apply_refresh(root, merged, text, report_path, rebuild=needs_new_artifacts(changes), build=build)
    # Artifacts rebuilt without a title change repair a mismatch that is already live.
    review = is_meaningful(changes) or rebuilt
    summarize(
        f"Catalog refreshed. Synopsis artifacts {'rebuilt' if rebuilt else 'unchanged'}." if review
        else "Only scores, ranks, popularity or members moved. Nothing to review.",
        review=review,
    )
    print(
        f"\nCatalog refreshed: {len(changes.added)} added, {len(merged)} titles in total. "
        f"Synopsis artifacts {'rebuilt' if rebuilt else 'unchanged'}. Report: {report_path}"
    )
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Refresh the anime catalog from MyAnimeList")
    parser.add_argument("--dry-run", action="store_true", help="fetch, merge and print the report; change nothing")
    span = parser.add_mutually_exclusive_group()
    span.add_argument("--seasons", type=int, default=8, metavar="N", help="last N seasons, this one included (default: 8)")
    span.add_argument("--from-year", type=int, metavar="Y", help="every season from winter Y")
    parser.add_argument("--min-members", type=int, default=Cutoffs.min_members, help="to add a title (default: %(default)s)")
    parser.add_argument(
        "--min-members-upcoming", type=int, default=Cutoffs.min_members_upcoming,
        help="to add a title that has not aired (default: %(default)s)",
    )
    parser.add_argument(
        "--max-replaced-share", type=float, default=MAX_REPLACED_SHARE,
        help="gate: share of the listed existing titles that may have a stored value replaced (default: %(default)s)",
    )
    parser.add_argument(
        "--remove-blank", type=int, nargs="+", default=[], metavar="ID",
        help="drop these rows, which have no title and which MAL no longer has; any other ID stops the run",
    )
    parser.add_argument(
        "--report", type=Path, help=f"where to write the report (default: {REPORT.as_posix()}; a dry run only prints it)"
    )
    parser.add_argument("--summary", type=Path, help="also write the counts and gate results, or why the run stopped, here")
    parser.add_argument(
        "--github-output", type=Path, metavar="FILE",
        help="append needs_review=true or false; false when only scores, ranks, popularity or members moved",
    )
    args = parser.parse_args(argv)
    if args.seasons < 1:
        parser.error("--seasons must be at least 1")
    if args.from_year is not None and not 1917 <= args.from_year <= datetime.now(UTC).year:
        parser.error("--from-year must be a year from 1917 to now")
    return args


def main(argv: list[str] | None = None, *, root: Path = ROOT, build: Builder = run_builders) -> int:
    args = parse_args(argv)
    # Titles are often Japanese, which a cp1252 Windows console cannot print.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not args.dry_run and not sys.platform.startswith("linux"):
        print(
            "A full refresh runs on Linux only (WSL2 or CI), because the neural embeddings need torch. "
            "Here, use --dry-run.",
            file=sys.stderr,
        )
        return 2
    try:
        with MalClient.from_env() as client:
            return refresh(args, client, root=root, today=datetime.now(UTC).date(), build=build)
    except (MalApiError, MalRecordError, RefreshError) as exc:
        message = f"Refresh stopped: {exc}. Nothing was changed."
        if args.summary:
            write_text(args.summary, f"**{message}**\n")
        print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
