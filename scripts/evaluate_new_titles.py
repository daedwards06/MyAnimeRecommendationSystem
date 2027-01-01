"""Hidden-title benchmark for recommending titles nobody has rated yet.

    python scripts/evaluate_new_titles.py --list-split     # describe the split; scores nothing
    python scripts/evaluate_new_titles.py                  # chance only, tuning set, 2,000 users per test
    python scripts/evaluate_new_titles.py --models baselines

The final set is scored once, in Task 1.3 of docs/plans/MARS_NEW_TITLE_PERSONALIZATION_PLAN.md.
Until then use the tuning set.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("APP_IMPORT_LIGHT", "1")
# The matrices are small and the work already runs in several processes; more threads slow it down.
for _name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_name, "1")

import joblib
import numpy as np
import pandas as pd

from src.eval import new_titles as nt
from src.eval.new_title_baselines import BASELINES
from src.models.constants import DATA_PROCESSED_DIR, MODELS_DIR

DEFAULT_USERS = 2000
DEFAULT_USERS_PER_BAND = 300
MODELS = dict(BASELINES)
GROUPS = {"baselines": list(BASELINES), "all": list(MODELS)}
REFERENCES = ("random", "member_count", "mal_score")
PROFILE_SIZE_PAIRS = (("synopsis", "random"), ("genres_themes", "random"), ("matching+member_count", "member_count"))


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


def load_synopsis_vectors(metadata: pd.DataFrame) -> np.ndarray:
    paths = sorted(MODELS_DIR.glob("synopsis_neural_embeddings_*.joblib"))
    if len(paths) != 1:
        raise SystemExit(f"Expected one synopsis_neural_embeddings artifact in {MODELS_DIR}, found {len(paths)}")
    artifact = joblib.load(paths[0])
    return nt.align_vectors(metadata["anime_id"], artifact.embeddings, artifact.anime_id_to_row)


def _show(table: pd.DataFrame) -> str:
    return table.to_string(index=False, float_format=lambda x: f"{x:.4f}")


def differences(scored: dict[str, pd.DataFrame], k: int) -> pd.DataFrame:
    """Each method minus each reference, paired by user inside one franchise group."""
    metric, out = f"ndcg@{k}", []
    for bucket in nt.BUCKETS:
        for name in scored:
            row = {"bucket": bucket, "model": name}
            for ref in REFERENCES:
                if ref not in scored or name in (ref, "random"):
                    continue
                a, b = (scored[m][scored[m]["bucket"] == bucket] for m in (name, ref))
                if a.empty:
                    continue
                diff, low, high = nt.paired_difference(a, b, metric)
                row[f"minus {ref}"] = f"{diff:+.4f} [{low:+.4f}, {high:+.4f}]"
            if len(row) > 2:
                out.append(row)
    return pd.DataFrame(out).fillna("")


def by_profile_size(scored: dict[str, pd.DataFrame], bucket: str, k: int) -> pd.DataFrame:
    """Mean NDCG per band of profile size, and what the user's list adds, paired by user."""
    metric, columns = f"ndcg@{k}", {}
    for name, per_user in scored.items():
        rows = per_user[per_user["bucket"] == bucket]
        groups = rows.groupby(nt.profile_band(rows["profile_size"]), observed=True)
        columns.setdefault("users", groups.size())
        columns[name] = groups[metric].mean()
    table = pd.DataFrame(columns)
    for name, ref in PROFILE_SIZE_PAIRS:
        if name not in scored or ref not in scored:
            continue
        a, b = (scored[m][scored[m]["bucket"] == bucket] for m in (name, ref))
        band = nt.profile_band(a["profile_size"]).to_numpy()
        bounds = [nt.paired_difference(a[band == x], b[band == x], metric) for x in table.index]
        table[f"{name} - {ref}"] = [f"{d:+.3f} [{low:+.3f}, {high:+.3f}]" for d, low, high in bounds]
    return table.rename_axis("scored titles").reset_index()


def run(test: str, set_name: str, n_users: int, n_per_band: int, models: list[str], k: int) -> str:
    interactions, metadata = load_data()
    users = nt.split_users(interactions["user_id"].unique())[set_name]
    split = nt.split_titles(interactions["anime_id"].unique(), metadata, test)
    visible = nt.visible_rows(interactions, split)
    eligible = nt.eligible_users(interactions, split, set_name, users)
    pool = split.candidates[set_name]
    links = nt.franchise_links(metadata, pool)
    inputs = nt.build_model_inputs(visible, metadata, load_synopsis_vectors(metadata))
    scorers = {name: MODELS[name](inputs) for name in models}

    def score(cohort: list[int]) -> dict[str, pd.DataFrame]:
        cases = nt.build_cases(interactions, split, set_name, nt.build_profiles(visible, cohort), links)
        return {name: nt.score_users(scorer, cases, k) for name, scorer in scorers.items()}

    cohort = nt.sample_cohort(eligible, n_users)
    scored = score(cohort)
    tables = []
    for name, per_user in scored.items():
        table = nt.summarise(per_user, len(pool), k)
        table.insert(0, "model", name)
        tables.append(table)
    results = pd.concat(tables)
    order = results["bucket"].map(nt.BUCKETS.index)
    out = [f"\n[{test}] {set_name} set: {len(cohort):,} of {len(eligible):,} eligible users, {len(pool)} titles",
           _show(results.iloc[np.argsort(order, kind="stable")])]
    table = differences(scored, k)
    if not table.empty:
        out += [f"\n[{test}] ndcg@{k} differences, paired by user, 95% intervals", _show(table)]
    if n_per_band and len(models) > 1:
        rows = visible[(visible["rating"] > 0) & visible["user_id"].isin(eligible)]
        banded = score(nt.sample_by_profile_size(rows.groupby("user_id").size(), n_per_band))
        for bucket in ("all", "new_franchise"):
            out += [f"\n[{test}] ndcg@{k} by scored titles in the profile, {bucket}, up to {n_per_band} users "
                    "per band", _show(by_profile_size(banded, bucket, k))]
    return "\n".join(out)


def load_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    return (pd.read_parquet(DATA_PROCESSED_DIR / "interactions.parquet"),
            pd.read_parquet(DATA_PROCESSED_DIR / "anime_metadata.parquet"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list-split", action="store_true", help="Describe the split and exit; scores nothing")
    parser.add_argument("--test", choices=[*nt.TESTS, "both"], default="both")
    parser.add_argument("--set", choices=nt.SETS, default="tuning", help="final is scored once, in Task 1.3")
    parser.add_argument("--models", nargs="+", choices=[*GROUPS, *MODELS], default=["random"])
    parser.add_argument("--users", type=int, default=DEFAULT_USERS, help="Users sampled per test")
    parser.add_argument("--users-per-band", type=int, default=DEFAULT_USERS_PER_BAND,
                        help="Users sampled per profile-size band when comparing methods; 0 skips that table")
    parser.add_argument("--k", type=int, default=10)
    args = parser.parse_args()

    tests = list(nt.TESTS) if args.test == "both" else [args.test]
    if args.list_split:
        interactions, metadata = load_data()
        list_split(interactions, metadata, tests, nt.split_users(interactions["user_id"].unique()))
        return
    models = list(dict.fromkeys(m for name in args.models for m in GROUPS.get(name, [name])))
    start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=len(tests)) as pool:
        jobs = [pool.submit(run, t, args.set, args.users, args.users_per_band, models, args.k) for t in tests]
        for job in jobs:
            print(job.result())
    if {"member_count", "mal_score"} & set("+".join(models).split("+")):
        print("\nMember counts and MAL scores are today's values, so they already reflect how the hidden titles were "
              "received.\nMethods that use them look better here than they would for a title that is new today.")
    print(f"\nCompare methods inside one test and franchise group only. {time.perf_counter() - start:.0f} s")


if __name__ == "__main__":
    main()
