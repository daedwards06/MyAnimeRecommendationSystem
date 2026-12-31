# Data Catalog

> Last updated: 2026-02-08

## Overview
This catalog documents all data assets used in the anime recommendation system, their schemas, provenance, and transformation lineage.

## Raw Sources
| Asset | Path | Source | Description | Format | Update Frequency |
|-------|------|--------|-------------|--------|------------------|
| Ratings snapshot | data/raw/ratings.csv | Kaggle (Anime Recommendation Database 2020) | Explicit user ratings | CSV | Static |
| Users snapshot | data/raw/users.csv | Kaggle dataset | User info (if provided) | CSV | Static |
| Anime metadata snapshot | data/raw/anime.csv | Kaggle dataset | Basic item metadata | CSV | Static |
| Jikan raw JSON | data/raw/jikan/*.json | Jikan API | Enriched metadata per anime_id | JSON | Monthly (optional) |

## Processed Artifacts
| Artifact | Path | Derived From | Purpose | Format |
|----------|------|-------------|---------|--------|
| Clean interactions (train/val/test) | data/processed/interactions_*.parquet | ratings.csv | Modeling splits | Parquet |
| Normalized metadata | data/processed/anime_metadata.parquet | Kaggle + Jikan | Unified item features | Parquet |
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
| Field | Type | Source(s) | Notes |
|-------|------|----------|-------|
| anime_id | int | Kaggle/Jikan | Primary key |
| title_primary | string | Jikan/Kaggle | Display title |
| synopsis | string | Jikan/Kaggle | Text description |
| genres | list[str] | Jikan/Kaggle | Categorical features |
| themes | list[str] | Jikan | Additional semantic categories |
| demographics | list[str] | Jikan | Audience category |
| studios | list[str] | Jikan | Production studios |
| producers | list[str] | Jikan | Production companies |
| source_material | string | Jikan | (e.g., Manga, Original) |
| episodes | int | Jikan/Kaggle | Episode count |
| status | string | Jikan | Airing/Finished |
| aired_from | datetime | Jikan | Start date |
| aired_to | datetime | Jikan | End date |
| mal_score | float | Jikan | Community score |
| mal_rank | int | Jikan | Ranking position |
| mal_popularity | int | Jikan | Popularity index |
| members_count | int | Jikan | Member count |
| retrieved_at | datetime | Jikan | Metadata fetch timestamp |

#### Current Snapshot Metrics (202511_full)
- File: `data/processed/anime_metadata.parquet` and `data/processed/anime_metadata_202511_full.parquet`
- Rows: 12,297
- Columns: 18
- Dtypes:
	- anime_id: int64
	- title_primary: object
	- synopsis: object
	- genres: object (list[str] serialized)
	- themes: object (list[str] serialized)
	- demographics: object (list[str] serialized)
	- studios: object (list[str] serialized)
	- producers: object (list[str] serialized)
	- source_material: object
	- episodes: float64
	- status: object
	- aired_from: object (ISO string)
	- aired_to: object (ISO string)
	- mal_score: float64
	- mal_rank: float64
	- mal_popularity: float64
	- members_count: float64
	- retrieved_at: object (ISO UTC string)

- Null counts:
	- title_primary: 114
	- synopsis: 400
	- source_material: 114
	- episodes: 142
	- status: 114
	- aired_from: 135
	- aired_to: 6,088
	- mal_score: 1,301
	- mal_rank: 1,925
	- mal_popularity: 114
	- members_count: 114
	- anime_id, genres, themes, demographics, studios, producers, retrieved_at: 0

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

The catalog holds 15,762 titles as of the 2026-12-31 refresh, which added 2,814 and removed 114 blank rows
(13,062 before). The published evaluation was measured on the earlier catalog.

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
- **Metadata:** Refresh monthly with `scripts/refresh_catalog.py`; git history holds the earlier versions.
- **Features and models:** Not rebuilt by a refresh; they follow the ratings snapshot.

## Open Questions (Fill as project evolves)
- Are there temporal signals strong enough to warrant time-decay in scoring?
- Should we incorporate user watch status beyond ratings?
- Will we add review sentiment as a feature layer?

**Last Updated:** 2026-03-14
