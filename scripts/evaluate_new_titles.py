"""Hidden-title benchmark for recommending titles nobody has rated yet.

    python scripts/evaluate_new_titles.py --list-split     # describe the split; scores nothing
    python scripts/evaluate_new_titles.py                  # tuning set, 2,000 users per test

The final set is scored once, in Task 1.3 of docs/plans/MARS_NEW_TITLE_PERSONALIZATION_PLAN.md.
Until then use the tuning set.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_IMPORT_LIGHT", "1")

import numpy as np
import pandas as pd

from src.eval import new_titles as nt
from src.models.constants import DATA_PROCESSED_DIR

DEFAULT_USERS = 2000
MODELS = {"random": nt.random_scorer}


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def list_split(interactions: pd.DataFrame, metadata: pd.DataFrame, tests: list[str], users: dict) -> None:
    rated = interactions["anime_id"].unique()
    scored = interactions.loc[interactions["rating"] > 0, "rating"]
    print(f"Interactions: {len(interactions):,} | rated titles: {len(rated):,} | users: "
          f"{sum(map(len, users.values())):,}")
    print(f"Rated highly = {nt.HIGH_RATING}+ : {_pct((scored >= nt.HIGH_RATING).mean())} of scored ratings. "
          f"Rating 0 (watched, not scored): {_pct((interactions['rating'] == 0).mean())} of rows, never a dislike.")
    dated = metadata[metadata["anime_id"].isin(rated)]
    no_date = len(rated) - int(pd.to_datetime(dated["aired_from"], errors="coerce", utc=True).notna().sum())
    print(f"Rated titles without a known start date (cannot be placed in time, stay visible): {no_date}")
    for test in tests:
        split = nt.split_titles(rated, metadata, test)
        visible = nt.visible_rows(interactions, split)
        n_ranked = sum(map(len, split.candidates.values()))
        print(f"\n[{test}] hidden titles: {len(split.masked):,} | ranked: {n_ranked:,} | hidden but not ranked: "
              f"{len(split.masked) - n_ranked:,}")
        print(f"  training rows left: {len(visible):,} ({_pct(len(visible) / len(interactions))})")
        types = metadata.loc[metadata["anime_id"].isin(set().union(*split.candidates.values())), "type"]
        print(f"  ranked types: {types.value_counts().to_dict()}")
        for name in nt.SETS:
            cohort = nt.eligible_users(interactions, split, name, users[name])
            rows = interactions[interactions["anime_id"].isin(split.candidates[name])]
            print(f"  {name:6} titles: {len(split.candidates[name]):4} | users in set: {len(users[name]):,} | "
                  f"with a highly rated hidden title: {len(cohort):,} | ratings per title, median: "
                  f"{int(rows.groupby('anime_id').size().median())}")


def run(interactions: pd.DataFrame, metadata: pd.DataFrame, test: str, set_name: str, users: np.ndarray,
        n_users: int, models: list[str], k: int) -> None:
    split = nt.split_titles(interactions["anime_id"].unique(), metadata, test)
    visible = nt.visible_rows(interactions, split)
    eligible = nt.eligible_users(interactions, split, set_name, users)
    cohort = nt.sample_cohort(eligible, n_users)
    profiles = nt.build_profiles(visible, cohort)
    pool = split.candidates[set_name]
    cases = nt.build_cases(interactions, split, set_name, profiles, nt.franchise_links(metadata, pool))
    inputs = nt.build_model_inputs(visible, metadata)
    print(f"\n[{test}] {set_name} set: {len(cases):,} of {len(eligible):,} eligible users, {len(pool)} titles")
    for name in models:
        table = nt.evaluate(MODELS[name](inputs), cases, len(pool), k)
        table.insert(0, "model", name)
        print(table.to_string(index=False, float_format=lambda x: f"{x:.4f}"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list-split", action="store_true", help="Describe the split and exit; scores nothing")
    parser.add_argument("--test", choices=[*nt.TESTS, "both"], default="both")
    parser.add_argument("--set", choices=nt.SETS, default="tuning", help="final is scored once, in Task 1.3")
    parser.add_argument("--models", nargs="+", choices=list(MODELS), default=["random"])
    parser.add_argument("--users", type=int, default=DEFAULT_USERS, help="Users sampled per test")
    parser.add_argument("--k", type=int, default=10)
    args = parser.parse_args()

    interactions = pd.read_parquet(DATA_PROCESSED_DIR / "interactions.parquet")
    metadata = pd.read_parquet(DATA_PROCESSED_DIR / "anime_metadata.parquet")
    users = nt.split_users(interactions["user_id"].unique())
    tests = list(nt.TESTS) if args.test == "both" else [args.test]
    if args.list_split:
        list_split(interactions, metadata, tests, users)
        return
    for test in tests:
        run(interactions, metadata, test, args.set, users[args.set], args.users, args.models, args.k)


if __name__ == "__main__":
    main()
