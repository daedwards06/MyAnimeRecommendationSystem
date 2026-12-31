# Data Sources & Attribution

This document records all external data and APIs used in the project for transparency, licensing, and reproducibility.

## 0. Fetching the Raw Data
The raw Kaggle CSVs are **not tracked in this repository** (size and redistribution). The app
runs from the committed parquets in `data/processed/`; raw data is only needed to rebuild
features or retrain models. Fetch it with `python scripts/download_data.py` - see
[`data/README.md`](../data/README.md) for credentials, layout, and which files are tracked
versus fetched.

## 1. Core Interaction Dataset
- **Name:** (Kaggle) MyAnimeList Ratings Dataset (2017 snapshot)
- **URL:** https://www.kaggle.com/datasets/CooperUnion/anime-recommendations-database
- **Note:** earlier revisions of this document named `hernan4444/anime-recommendation-database-2020`.
  The files the pipeline actually reads are CooperUnion's (`anime_id` schema; `rating.csv` with
  `-1` sentinels for watched-but-unrated). The 2020 dataset uses `MAL_ID` and
  `rating_complete.csv`, and is not a drop-in replacement.
- **Contents:** User–anime explicit ratings (`user_id`, `anime_id`, `rating`). There are no dates.
- **License / Terms:** Refer to Kaggle dataset page; ensure compliance with uploader licensing.
- **Usage:** Primary collaborative filtering training matrix. Provides historical interaction scale.
- **Limitations:** The snapshot is static. Titles released after it have no ratings.

## 2. Metadata (MyAnimeList API v2)
- **API:** MyAnimeList's (MAL) official [API v2](https://myanimelist.net/apiconfig/references/api/v2),
  the live source since 2026-12-31. It is read with a client ID and no user login.
- **Endpoints used:** season listings, the `upcoming` ranking, and one title by ID for catalog rows
  that have no title.
- **Fields:** titles, synopsis, genres, themes, demographics, studios, source, type, episodes, status,
  airing dates, score, rank, popularity, members, and the poster URL.
- **Not supplied by MAL:** producers and streaming links. Existing titles keep the values they had; new
  titles have none.
- **Usage:** content features, synopsis similarity, popularity display and filters. It is the only
  signal for titles with no ratings.
- **Schedule:** monthly, on the 5th, as a pull request the owner reviews. See the
  [refresh runbook](DEPLOYMENT.md#monthly-catalog-refresh).
- **Etiquette:** one request at a time with a one-second delay, a limited number of retries, and
  `Retry-After` honored. MAL publishes no rate limit.
- **Client ID:** read from the `MAL_CLIENT_ID` environment variable. Never commit it.
- **Limitations:** scores and member counts drift between refreshes. MAL's own labels also change, but
  the genres, themes and demographics of existing titles stay as stored.

### Terms
Use is governed by the [MAL API agreement](https://myanimelist.net/static/apiagreement.html). Points
that affect this project, in our reading and not as legal advice:
- Commercial use needs written authorization. The demo is public and non-commercial.
- Content must be removed within 24 hours if MAL asks. Committed files stay in git history, so full
  removal would mean rewriting that history.
- Altering MAL content needs written authorization. This project sorts labels into columns and derives
  text features from synopses.

The [decision log](decisions.md) (2026-12-30) has the full list and the rejected alternatives.

### Original source: Jikan (discontinued)
The catalog was first built from [Jikan](https://github.com/jikan-me/jikan), an unofficial MyAnimeList
API whose public service was discontinued on 2026-10-01. Nothing fetches from it now. What remains:
- Producers, streaming links and most labels of titles added before 2026-12-31.
- The response cache, committed as `data/raw/jikan.tar.gz`.
- The old fetch scripts, in `scripts/archive/`.

## 3. Derived Artifacts
- **Processed Interaction Splits:** `data/processed/train.parquet`, `val.parquet`, `test.parquet`.
- **Metadata Normalization:** `data/processed/anime_metadata.parquet` (canonical schema).
- **Synopsis artifacts:** `models/synopsis_tfidf_*`, `synopsis_embeddings_*` and `synopsis_neural_embeddings_*` (Git LFS).
- **Feature Matrices:** Genre/theme multi-hot, TF-IDF vectors saved under `data/processed/features/`.

## 4. Attribution & Compliance
The app's footer has a short credit (`DATA_CREDIT` in `app/display.py`). The README carries this one:
> Ratings come from a Kaggle snapshot of MyAnimeList. Titles, synopses, scores and poster links come from the MyAnimeList API, and originally from Jikan. This project is not affiliated with MyAnimeList.

Maintain an `ATTRIBUTION` section if further sources (e.g., seasonal lists, external reviews) are added.

## 5. Update Policy
| Artifact | Update Frequency | Method | Notes |
|----------|------------------|--------|-------|
| Ratings snapshot | Static | Manual replacement | Keep original for reproducibility |
| Catalog metadata | Monthly | `.github/workflows/catalog-refresh.yml` | Pull request; git history holds earlier versions |
| Synopsis artifacts | With the catalog | Same run | Rebuilt only when a title is added or removed, or a synopsis changes |
| Collaborative-filtering models, feature matrices | Not refreshed | By hand | They follow the ratings snapshot |

## 6. Reproducibility Notes
- Store script versions (commit hash) used to create each artifact.
- Pin dependency versions in `requirements.txt`.
- Record random seeds for splits and model training in experiment logs.

## 7. Potential Future Sources (Optional)
- User reviews (if permissible) for sentiment or topic modeling.
- External popularity indices for cross-checking (e.g., AniList, ANN).

---
**Last Updated:** 2026-12-31
