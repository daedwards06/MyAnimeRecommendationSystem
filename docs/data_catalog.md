# Data Catalog

> Last updated: 2026-12-31

## Overview
This catalog documents all data assets used in the anime recommendation system, their schemas, provenance, and transformation lineage.

## Raw Sources
| Asset | Path | Source | Description | Format | Update Frequency |
|-------|------|--------|-------------|--------|------------------|
| Ratings snapshot | data/raw/rating.csv | Kaggle (`CooperUnion/anime-recommendations-database`) | Explicit user ratings | CSV | Static |
| Anime metadata snapshot | data/raw/anime.csv | Same Kaggle dataset | Basic item metadata | CSV | Static |
| MyAnimeList listings | not stored | MyAnimeList (MAL) API v2 | Season and upcoming listings | JSON | Monthly |
| Jikan raw JSON | data/raw/jikan.tar.gz | Jikan, discontinued 2026-10-01 | Original metadata per anime_id | JSON | Never (historical) |

## Processed Artifacts
| Artifact | Path | Derived From | Purpose | Format |
|----------|------|-------------|---------|--------|
| Clean interactions (train/val/test) | data/processed/interactions_*.parquet | ratings.csv | Modeling splits | Parquet |
| Normalized metadata | data/processed/anime_metadata.parquet | MAL API v2; originally Kaggle + Jikan | Unified item features | Parquet |
| Synopsis embeddings | data/processed/synopsis_embeddings.parquet | anime_metadata.parquet | Content similarity | Parquet/NPY |
| Genre/theme multi-hot | data/processed/features/genres_multi_hot.parquet | anime_metadata.parquet | Content features | Parquet |
| TF-IDF matrix (tags/genres) | data/processed/features/tfidf_genres.pkl | anime_metadata.parquet | Vector space sims | Pickle |

## Canonical Schemas

### Interactions
| Field | Type | Description |
|-------|------|-------------|
| user_id | int | Unique user identifier |
| anime_id | int | Unique anime identifier |
| rating | float/int | Explicit rating value |
| timestamp | datetime (optional) | Interaction time for temporal splits |

### Anime Metadata (Unified)
A refresh reads every field from the MAL API unless the notes say otherwise. An empty value from MAL never
replaces a stored one. Titles added before 2026-12-31 originally came from Kaggle and Jikan.

| Field | Type | Notes |
|-------|------|-------|
| anime_id | int | Primary key; the MAL ID |
| title_primary, title_english, title_japanese | string | |
| title_synonyms | list[str] | |
| title_display | string | English title, else the primary one |
| synopsis | string | The stored text is kept when MAL's is less than half as long |
| genres, themes, demographics | list[str] | Sorted into columns by `LABELS` in `src/data/mal_normalize.py`; existing titles keep their stored labels |
| studios | list[str] | |
| producers, streaming | list | Not supplied by MAL: Jikan values for older titles, empty for new ones |
| source_material | string | For example Manga or Original |
| type | string | TV, Movie, OVA and so on |
| episodes | float | Empty when unknown |
| status | string | Finished Airing, Currently Airing or Not yet aired |
| aired_from, aired_to | string (ISO) | A partial date becomes the first day of its month or year |
| mal_score, mal_rank, mal_popularity, members_count | float | Drift between refreshes |
| poster_url | string | Image on MAL's servers |
| poster_thumb_url, image_last_fetched, image_attribution, image_md5 | string | Older titles only |
| retrieved_at | string (ISO UTC) | When the row was fetched |

The current size and the last changes are in [`reports/catalog_refresh.md`](../reports/catalog_refresh.md).
`anime_metadata_202511_full.parquet` and the other dated copies are old snapshots that the app does not read.

### Feature Matrices
| Name | Shape | Key | Description |
|------|-------|-----|-------------|
| genres_multi_hot | (N_items, N_genres) | anime_id | Binary genre indicators |
| tfidf_genres | (N_items, vocab_size) | anime_id | TF-IDF weights for genre/tag tokens |
| synopsis_embeddings | (N_items, emb_dim) | anime_id | Sentence-transformer embeddings |

## Transformation Lineage
1. Raw Kaggle CSVs ingested into `data/raw/`.
2. Until 2026, `scripts/archive/discover_new_ids.py` and `scripts/archive/fetch_jikan.py` added later titles from Jikan, which was discontinued on 2026-10-01.
3. `scripts/refresh_catalog.py` reads season listings from MyAnimeList's API v2 and merges them into `anime_metadata.parquet` (`src/data/mal_client.py`, `mal_normalize.py`, `catalog_merge.py`).
4. `scripts/build_features.py` cleans interactions, builds multi-hot, TF-IDF, popularity/recency signals, cold-start flags, and user features → `data/processed/`. Embeddings generation is skipped gracefully when `sentence-transformers` is not installed.
5. `scripts/build_synopsis_tfidf_artifact.py` and `scripts/build_synopsis_embeddings_artifact.py` produce versioned `.joblib` similarity artifacts in `models/`. `scripts/build_synopsis_neural_embeddings_artifact.py` does the same for the neural embeddings; it runs on Linux only (WSL2 on Windows, with `requirements-wsl-neural.txt`) and encodes only new or changed synopses. Each builder replaces its previous artifact once the new one validates and covers every catalog ID.
6. `scripts/save_artifacts.py` retrains kNN + FunkSVD CF models → `models/`.
   `--split train` instead fits on the train split only → `experiments/artifacts/`,
   which is what offline evaluation scores (the `models/` artifacts have seen the
   validation rows).
7. **A catalog refresh runs steps 3 and 5 only.** Steps 4 and 6 depend on the fixed ratings snapshot and are run by hand.

## Updating the Catalog

[`reports/catalog_refresh.md`](../reports/catalog_refresh.md) has the current catalog size: each refresh
rewrites it. The backfill of 2026-12-31 took the catalog from 13,062 to 15,762 titles (2,814 added, 114 blank
rows removed). The published evaluation was measured on the earlier catalog.

A workflow runs the refresh every month and opens a pull request. The
[runbook](DEPLOYMENT.md#monthly-catalog-refresh) covers reviewing, running by hand, new labels and rolling
back. The command itself:

```bash
# Print what would change; any platform, writes nothing:
python scripts/refresh_catalog.py --dry-run

# Last 8 seasons plus upcoming titles; Linux only (WSL2 or CI):
python scripts/refresh_catalog.py

# Every season from 2017:
python scripts/refresh_catalog.py --from-year 2017
```

`MAL_CLIENT_ID` must be set, and the full run needs `requirements-wsl-neural.txt`. Shortcuts:
`make refresh-dry-run` and `make refresh-all`.

- **Cutoffs.** New titles need 5,000 members, or 1,000 if they have not aired (`--min-members`,
  `--min-members-upcoming`). Music videos, commercials, trailers and Hentai titles are not added. Existing titles are never
  removed for falling below a cutoff.
- **Rows with no title.** Each is looked up by its MAL ID and repaired if MAL still has it; the report lists
  the rest. `--remove-blank ID ...` drops those the owner has approved, and refuses any other ID.
- **All or nothing.** Everything is built in a staging folder. The catalog, the three synopsis
  artifacts, the manifest and the report replace the current files together, and only if every
  validation gate passes.
- **Synopsis artifacts** are rebuilt only when a title or synopsis changed.
- **Report.** `reports/catalog_refresh.md` lists what was added, updated and excluded.

| File | Read by | On refresh |
|------|---------|------------|
| `anime_metadata.parquet`, the three `models/synopsis_*` artifacts, `artifacts_manifest.json` | App (the manifest is a build record) | Refreshed |
| `interactions`, `train`, `val`, `test`, `items`, `item_features_*`, `features/`, `slices/`, `phase4/`, `popularity`, `recommendations_sample`, `user_index`, `item_index`, `user_features`, `feature_stats.json`, `anime_metadata_*` snapshots | Evaluation and training scripts | Left alone |
| MF, kNN and learned reranker models; `data/user_profiles/demo_*` | App | Left alone (frozen) |

## Quality & Validation Checks
| Check | Asset | Method | Threshold/Rule |
|-------|-------|--------|----------------|
| Missingness | interactions | Count nulls | <0.1% critical fields |
| Duplicates | interactions | user_id+anime_id grouping | None allowed |
| Rating range | interactions | Min/max verification | Within expected scale |
| Genre integrity | metadata | Validate genres list type | Non-empty for majority (>70%) |
| Embedding coverage | synopsis_embeddings | Count rows vs items | >=95% items |

## Update Policy Notes
- **Ratings:** Static snapshot for reproducibility.
- **Metadata:** Refreshed monthly by `.github/workflows/catalog-refresh.yml`, as a pull request; git history holds the earlier versions.
- **Features and models:** Not rebuilt by a refresh; they follow the ratings snapshot.

## Open Questions (Fill as project evolves)
- Are there temporal signals strong enough to warrant time-decay in scoring?
- Should we incorporate user watch status beyond ratings?
- Will we add review sentiment as a feature layer?

**Last Updated:** 2026-12-31
