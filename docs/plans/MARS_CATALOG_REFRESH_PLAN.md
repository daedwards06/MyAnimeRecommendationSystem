# MARS Catalog Refresh Plan — MAL API Source, Backfill, and a Monthly Pull Request

> Generated: 2026-12-30 | Scope: replace the dead Jikan source, add the missing 2017+ titles, and
> keep the catalog current automatically
> Executor: Claude via Claude Code (protocol in `CLAUDE.md`) | 5 phases, 15 tasks + a deferred list
> Owner: data scientist; steps only the owner can do are marked **Owner**

---

## Why this plan exists

The catalog effectively stops in 2016. The refresh command that should fix that
(`scripts/refresh_catalog.py`) depends on Jikan, whose public API was discontinued on
2026-10-01, and it had defects that kept it from working well even before then.

### Measured gap (2026-12-30)

Counted against `data/processed/anime_metadata.parquet` from a complete listing of MyAnimeList
(MAL) titles that started airing in 2017 or later. Music videos and Rx-rated titles are excluded.

| MAL members | Missing titles | Synopsis of 100+ characters | Not yet aired |
| ----------- | -------------: | --------------------------: | ------------: |
| Any         | 8,296 | 59% | 314 |
| 1,000+      | 4,164 | 75% | 218 |
| 5,000+      | 2,586 | 82% | 131 |
| 10,000+     | 2,010 | 84% |  92 |

Missing titles with 5,000+ members, by start year: 2017: 261, 2018: 384, 2019: 249, 2020: 199,
2021: 244, 2022: 220, 2023: 229, 2024: 196, 2025: 199, 2026: 276, 2027: 125, 2028: 4.

### Findings

| Finding | Evidence |
| ------- | -------- |
| G1 The metadata source is gone | Shutdown notice in the `Ervie/jikan.net` README; `api.jikan.moe` times out |
| G2 Discovery reads only page 1 (25 titles) of each season; winter 2024 has 192 | `discover_season`, `discover_seasons_now`, `discover_seasons_upcoming` in `scripts/discover_new_ids.py`; `fetch_season` in `scripts/fetch_jikan.py` |
| G3 Existing titles never update: discovery excludes known IDs and the fetcher prefers its JSON cache. Of 950 existing 2017+ titles compared, 64 have a different status now | `--exclude-processed` in `scripts/refresh_catalog.py`; the `raw_path.exists()` branch in `fetch_jikan.py` |
| G4 A 404 is stored as an empty row. 114 catalog rows have no title; 74 of those have ratings | `fetch_json` returns `{"data": {}}`, which is normalized and appended |
| G5 A refresh leaves two stems for each synopsis family. Neither has a preferred stem, so the loader treats the choice as ambiguous and does not load the family | `_OPTIONAL_FAMILIES` and `_alias_optional_family` in `src/app/artifacts_loader.py` |
| G6 Neural embeddings are not part of the refresh, and the builder refuses to run outside WSL, which includes a GitHub runner. 25 catalog titles have no neural vector | `_is_wsl` in `scripts/build_synopsis_neural_embeddings_artifact.py` |
| G7 The neural builder calls `astype(str)` before `fillna("")`, so a missing synopsis is embedded as the word "None" instead of the intended zero vector. This happens under the pinned pandas 2.2.2; the served artifact was built with pandas 3 and never had it | Same script, "Text policy" block |
| G8 The refresh retrains collaborative filtering on an unchanged ratings snapshot, and needs `data/raw/rating.csv` (git-ignored, 111 MB), so it cannot run in CI | Steps 3 and 6 of `refresh_catalog.py`; `scripts/build_features.py` |
| G9 The year filter stops at 2025. Moving its lower end hides every title from 2026 on, and the slider cannot bring them back. 36 catalog titles are affected now; the table above adds about 405 | `year_range` in `app/sidebar.py`; `apply_post_filters` in `src/app/scoring_pipeline.py` |
| G10 The demo profiles are tested against a rebuild from current member counts, so a refresh can fail the suite | `test_build_is_deterministic_and_matches_committed` in `tests/test_demo_profiles.py` |

### Decisions taken up front

- **Source: MAL's official API v2.** Its season endpoint returns up to 500 titles a call.
  Rejected: Tenrai (same format as Jikan, but its terms ban use of its data to develop ML models
  from 2027-01-01) and AniList (its terms prohibit mass collection).
- **Cutoffs, both configurable:** 5,000 members; 1,000 for titles that have not aired. On the
  counts above that is about 2,670 new titles (2,586 plus 87 more upcoming ones). A trial merge in
  Task 1.2 gave 2,860: the table counts by start year, so it misses 179 upcoming titles with no
  start date, and the listings also hold 7 titles that started in 2011–2016.
- **Exclusions for new titles:** music videos, Rx-rated titles and, since Task 3.1, commercials and
  trailers. Existing rows are not removed, except the 114 blank ones.
- **Models stay frozen.** SVD, item-kNN, the learned reranker, the blend weights, and every
  published evaluation number are out of scope. New titles have no ratings, so they are
  recommended from content only.
- **Monthly, not weekly.** Each release adds roughly 44 MB of LFS objects plus an 8 MB parquet to
  git history. Seasons change quarterly, so monthly is current enough. It can also run on demand.
- **Nothing reaches the live app unreviewed.** Automation opens a pull request; the owner merges.

---

## Principles for this plan

1. **No silent blanks.** A failed, empty, or partial response never overwrites or appends a row.
2. **Merge, never replace.** MAL supplies no producers or streaming links. A refresh keeps the
   stored values for any field the source does not supply, or supplies empty.
3. **Unknown labels stop the run.** Labels map to columns through a fixed table; no guessing.
4. **All or nothing.** Outputs are built in a staging folder, validated, then swapped in.
5. **Existing recommendations are watched.** Every data change reports what moved in fixed seed
   queries before it is accepted.
6. **Secrets stay secret.** The client ID comes from the `MAL_CLIENT_ID` environment variable and
   never appears in code, logs, fixtures, or error messages.
7. **Tests never use the network.** They run on small synthetic fixtures.
8. **Green gate every task.** Full test suite green and `ruff check src/ tests/ app/` at 0.

---

# Phase 0 — Access and Baseline

## Task 0.1: MAL API Access and Contract Check

**Why:** Everything depends on this source, and a few of its behaviors are assumptions until a
real response is seen.

**Preflight Files:**

- `scripts/fetch_jikan.py` (`normalize_record` defines the current row shape)
- `docs/DATA_SOURCES.md` (source, etiquette, and licensing sections)
- `.gitignore` (confirm `.env` is ignored)

**Validation Commands:**

```
python scripts/probe_mal_api.py --season 2024 winter
# Expect: title count, fields present, distinct labels, any unmapped label; no client ID printed
```

**Checklist:**

- [x] **Owner:** read the [MAL API agreement](https://myanimelist.net/static/apiagreement.html).
      Points to weigh: non-commercial use, the clause against altering MAL content (this plan
      sorts genre labels into columns), and deletion of data on termination
- [x] **Owner:** register an app at <https://myanimelist.net/apiconfig> and set `MAL_CLIENT_ID`
      locally
- [x] `scripts/probe_mal_api.py`: read-only; reports count, paging, and field coverage for a season
- [x] Confirm and record: `nsfw` parameter behavior, whether a season lists continuing shows,
      partial date formats, how a missing synopsis is returned, any published rate limit
- [x] Confirm whether upcoming titles with no start date appear in
      `/anime/ranking?ranking_type=upcoming`
- [x] `docs/decisions.md`: dated entry for the source choice and the rejected alternatives
- [x] Tests + ruff green

---

## Task 0.2: Recommendation Baseline

**Why:** Adding about 20% more titles changes results for existing queries. Without a before-state,
nobody can tell an improvement from a regression.

**Preflight Files:**

- `scripts/smoke_artifacts.py` (runs the real pipeline without Streamlit)
- `scripts/compare_golden_top20.py`, `scripts/evaluate_phase4_golden.py` (reuse, do not fork)
- `docs/DEPLOYMENT.md` § Performance and memory

**Validation Commands:**

```
python scripts/smoke_artifacts.py --profile-memory
python scripts/snapshot_recommendations.py --out docs/catalog_refresh/baseline.json
```

**Checklist:**

- [x] `scripts/snapshot_recommendations.py`: top 20 for at least 10 fixed seeds and each demo
      profile, plus a `--compare` mode reporting overlap and which titles entered or left
- [x] Two runs on unchanged data give identical output
- [x] Record peak memory and query time in the same file
- [x] Tests + ruff green

---

# Phase 1 — Ingestion

## Task 1.1: MAL Client and Normalizer

**Why:** Replaces the Jikan fetcher (G1), reads every page (G2), and handles errors without
writing blanks (G4).

**Preflight Files:**

- `scripts/fetch_jikan.py`, `scripts/discover_new_ids.py` (behavior being replaced)
- `src/data/cleaning.py` (how list columns are consumed)
- `src/app/metadata_features.py`, `src/app/scoring_pipeline.py` (genre, theme, demographic use)

**Validation Commands:**

```
python -m pytest -q tests/test_mal_client.py tests/test_mal_normalize.py
```

**Checklist:**

- [x] `src/data/mal_client.py`: season and ranking listings, follows paging to the end, sequential
      requests with a delay, honors `Retry-After`, bounded retries, clear error on 401/403
- [x] `src/data/mal_normalize.py`: maps a MAL record to the current parquet columns, including
      `type`, `status`, and `source_material` in the catalog's existing spellings ("TV", "Finished
      Airing", "Light novel")
- [x] Label table: the 21 genres, 52 themes, and 5 demographics now in the catalog (no overlap
      between groups). An unmapped label raises an error that names it and an example title
- [x] Partial dates ("2026", "2026-10") parse without inventing a precise date in the UI
- [x] `poster_url` filled from the MAL picture, so new cards have a poster without a local thumbnail
- [x] Tests: paging, retry, 404, unknown label, partial date, missing synopsis, and client ID
      absent from error text
- [x] Tests + ruff green

---

## Task 1.2: Merge Rules

**Why:** Existing titles must be updated (G3) without losing the fields MAL does not provide.

**Preflight Files:**

- `src/app/constants.py` (`MIN_METADATA_COLUMNS`)
- `src/app/components/cards.py` (streaming display and poster fallback)
- `src/data/persist.py`

**Validation Commands:**

```
python -m pytest -q tests/test_catalog_merge.py
```

**Checklist:**

- [x] `src/data/catalog_merge.py`: a pure function from (current catalog, fetched rows, cutoffs) to
      (new catalog, change report)
- [x] Existing titles: update status, episodes, dates, score, rank, popularity, members, and
      synopsis; keep the stored value when the fetched one is empty
- [x] Existing titles: fill `type`, `source_material`, `title_english`, and `poster_url` when the
      stored value is empty (855 rows have no `type`, including Frieren). "Unknown" never replaces
      a known value
- [x] Existing titles: `genres`, `themes`, and `demographics` stay as stored. MAL's labels have
      changed since, and updating them would change current recommendations (see Phase 5). Rows with
      no title are the exception: Task 3.1 repairs them in full
- [x] `producers`, `streaming`, and image columns are never blanked
- [x] New titles: apply the cutoffs and exclusions. A title already in the catalog is never removed
      for falling below a cutoff
- [x] Rx exclusion for new titles uses the Hentai label: rows carry no rating, and MAL often omits it
      for upcoming titles. The two counts matched in both listings checked in Task 0.1
- [x] Column names, types, and row order are stable; `anime_id` is unique
- [x] Change report: added, updated by field, skipped by reason
- [x] Tests cover each rule, plus: merging the same data twice changes nothing
- [x] Tests + ruff green

---

# Phase 2 — Artifacts

## Task 2.1: Synopsis Artifacts That Can Be Refreshed

**Why:** Fixes the ambiguous stems (G5), the WSL restriction (G6), and the "None" embeddings (G7).

**Preflight Files:**

- `src/app/artifacts_loader.py` (`_select_model_stem`, `_OPTIONAL_FAMILIES`)
- `scripts/build_synopsis_tfidf_artifact.py`, `scripts/build_synopsis_embeddings_artifact.py`,
  `scripts/build_synopsis_neural_embeddings_artifact.py`
- `src/app/synopsis_tfidf.py`, `src/app/synopsis_embeddings.py`,
  `src/app/synopsis_neural_embeddings.py`
- `requirements-wsl-neural.txt`

**Validation Commands:**

```
python -m pytest -q tests/test_artifacts_loader.py tests/test_synopsis_neural_artifact.py
python scripts/smoke_artifacts.py
```

**Checklist:**

- [x] Neural builder runs on any Linux machine; Windows stays blocked
- [x] A missing synopsis produces a zero vector; a test covers `None`, `NaN`, and an empty string
- [x] Check the TF-IDF and SVD builders and the loader's `synopsis_snippet` for the same "None"
      problem, and fix any that have it. Only the snippet had it. The SVD validator had a related
      fault, now fixed: it rejected any zero vector among the first 256 rows
- [x] Neural builder reuses stored vectors for unchanged text and encodes only new or changed
      synopses. Reuse requires the same model and preprocessing; record a text hash per title
- [x] One stem per family after a rebuild: the new artifact replaces the old one only after it
      validates
- [x] Every catalog ID is present in all three synopsis artifacts, enforced by a check. The
      neural artifact was rebuilt to add the 25 missing titles; the 13,037 existing vectors match the
      old ones apart from float rounding
- [x] Tests + ruff green

---

## Task 2.2: One Refresh Command

**Why:** `refresh_catalog.py` rebuilds things that cannot change and needs a file CI does not
have (G8).

**Preflight Files:**

- `scripts/refresh_catalog.py`, `scripts/build_features.py`, `Makefile`
- `src/models/data_loader.py`, `src/features/cold_start.py` (consumers of `items.parquet`)
- `docs/data_catalog.md` § Updating the Catalog
- `scripts/build_demo_profiles.py`, `tests/test_demo_profiles.py` (G10)
- `src/data/synopsis_artifacts.py`, `scripts/build_synopsis_neural_embeddings_artifact.py`,
  `requirements-wsl-neural.txt`

**Validation Commands:**

```
python scripts/refresh_catalog.py --dry-run --seasons 2
git status --short        # Expect: no change under data/ or models/
```

**Checklist:**

- [x] Steps: fetch → merge → content artifacts → validate → swap in. No collaborative filtering
      retraining and no dependency on `data/raw/rating.csv`
- [x] A full refresh runs on Linux (WSL2 or CI), because the neural builder refuses Windows. On Windows
      it stops before fetching and says why; `--dry-run` builds no artifacts and works on both
- [x] `requirements-wsl-neural.txt` covers the whole refresh: add `httpx` and `scikit-learn==1.5.2`.
      Unpinned, WSL installed 1.10.0, and the TF-IDF artifact holds a pickled scikit-learn object. Check
      that artifacts built there load in the Windows environment. They do: a full default run in WSL, on a
      scratch copy, passed the smoke check on Windows
- [x] Vector reuse survives staging: the neural builder looks for stored vectors in the folder it writes
      to, so an empty staging folder would encode everything. A test covers it
- [x] The catalog and all three artifacts swap in together. `publish_artifact` swaps one family at a
      time, which is not enough on its own
- [x] Synopsis artifacts are rebuilt only when a title ID or synopsis changed. The builders write a new
      timestamped file even when nothing did, which would add LFS storage every month
- [x] Options: `--dry-run`, `--seasons N`, `--from-year Y`, `--min-members`,
      `--min-members-upcoming`. The default covers the last 8 seasons plus upcoming titles
- [x] A 404 (`MalNotFoundError`) means "nothing listed yet" only for a season that has not started;
      for a current or past season it stops the run. A test covers both
- [x] Each run also reads the 4 seasons ahead. Two titles above the cutoff that premiered early (65323,
      62978) were listed only under winter 2027, not under fall 2026 or the upcoming ranking
- [x] List which derived files the app or evaluation scripts read; refresh the ones the app needs
      and leave evaluation inputs untouched
- [x] Synopsis guard in `src/data/catalog_merge.py`, with a test: keep the stored synopsis when MAL's
      is less than half its length, and list those titles in the report. In the Task 1.2 trial this
      was one title (57066, DanMachi season 5: 730 characters against a 73-character stub)
- [x] Validation gates, any failure leaves current files untouched: unique IDs, no blank titles,
      row count never falls, no more than a set share of existing rows changed, field coverage of
      new rows at or above a floor, artifact IDs match the catalog. The 114 rows that are already blank
      are allowed until Task 3.1 repairs them; any other blank title fails
- [x] The changed-rows gate ignores score, rank, popularity, and members: in the Task 1.2 trial all
      1,051 matched titles had a new member count
- [x] The gate counts replaced values, not filled ones, as a share of the existing titles in the listings;
      the limit is 70%. As a share of the whole catalog it could never fire: the 2017 backfill matches
      only 8% of it. Measured: 10% for 2017 onward, 44% for the last 8 seasons (mostly airing shows)
- [x] Writes a Markdown change report with titles, not only IDs. Music and Hentai exclusions are named
      when they are above the cutoff; other skips are counts by reason (the trial skipped 8,302)
- [x] Demo profiles are frozen: a refresh never rebuilds them, and the builder is tested on a small
      fixture instead of the live catalog (G10). The Task 0.2 comparison needs their ratings unchanged
- [x] Jikan scripts move to `scripts/archive/`; `make refresh-*` targets and docs updated
- [x] Tests: a failed gate leaves files unchanged; a dry run writes nothing
- [x] Tests + ruff green

---

## Task 2.3: Year Filter Follows the Catalog

**Why:** The filter is fixed at 1960–2025, so it would hide many of the titles the backfill adds
(G9).

**Preflight Files:**

- `app/sidebar.py`, `app/state.py`, `app/display.py`, `app/pipeline_runner.py` (hardcoded limits)
- `src/app/scoring_pipeline.py` (`ScoringContext.year_range`, `apply_post_filters`, and the Browse
  filter)

**Validation Commands:**

```
python -m pytest -q tests/test_scoring_pipeline.py tests/test_sidebar_modes.py tests/test_app_helpers.py tests/test_year_filter.py
```

**Checklist:**

- [x] The upper limit comes from the latest start year in the catalog, defined in one place
      (`src/app/year_filter.py`); no hardcoded 2025 is left in the year filter. It is 2026 today
- [x] Full range means no filtering; "filters active" checks and the reset use the same limits
- [x] With only the lower end moved, titles from 2026 on still appear
- [x] Titles with no start date: shown at full range, hidden once the range is narrowed, the same
      in all three modes
- [x] Results at the default range are unchanged: `snapshot_recommendations.py --compare` against a
      snapshot taken just before this task reports every query identical
- [x] Tests + ruff green

---

## Task 2.4: Weak Matches Among New Titles

**Why:** Task 2.1 gave 25 titles their first neural vectors, and one of them (61942, *My Hero
Academia: Vigilantes* Season 2) went to #5 for Cowboy Bebop. The backfill adds about 2,860 titles that
also have no ratings, so the cause should be known, and a limit agreed, before it runs.

**Preflight Files:**

- `src/app/scoring_pipeline.py`, `src/app/stage2_overrides.py` (bonuses for titles with no ratings)
- `src/app/synopsis_neural_embeddings.py` (`SYNOPSIS_NEURAL_COLD_START_COEF` and thresholds)
- `docs/catalog_refresh/baseline.json`

**Validation Commands:**

```
python scripts/snapshot_recommendations.py --compare docs/catalog_refresh/baseline.json
# Expect: only the three entries from Task 2.1 and the titles they replaced; this task changes no results
```

**Checklist:**

- [x] Score of 61942 for the Cowboy Bebop seed broken down by component, beside the titles ranked
      around it; the component that lifts it is named. It is the neural similarity (81% of the score),
      and it comes from a one-line synopsis of 59 characters
- [x] The same breakdown for 54863 (Cowboy Bebop) and 56009 (One Piece), to tell a pattern from a
      single case. It is a single case: those two have full synopses and matching genres
- [x] Findings recorded in `docs/decisions.md`. No weight, threshold, or ranking code changes here
- [x] **Owner:** set the limit for Task 3.2 in advance. Decided 2026-12-31: stop for owner review if any
      top 20 has more than 10 new titles, or if a new title with a synopsis under 100 characters reaches
      a top 10
- [x] **Owner:** if the cause is the ranking itself, decide whether to fix it first. Decided 2026-12-31:
      no fix now. If the Task 3.2 scratch run shows that one-line synopses or the 300-neighbor cutoff
      matter, the fix gets its own task before the real refresh
- [x] Tests + ruff green

---

## Task 2.5: Filters That Apply at Once

**Why:** Added after Task 2.3, on the owner's decision. In the ranked modes a changed filter did not
reach the results until something else refreshed the page, and moving only the upper end of the year
filter hid the 143 pre-1960 titles that Browse shows, with no way to bring them back. Done before 2.4.

**Preflight Files:**

- `app/sidebar.py` (`_render_filters_display_fragment`), `app/display.py`, `src/app/year_filter.py`

**Validation Commands:**

```
python -m pytest -q tests/test_year_filter.py tests/test_ui_states.py tests/test_sidebar_modes.py
```

**Checklist:**

- [x] Genre, type, year, Top N, and sort each rerun the whole app once when changed, in every mode; an
      unchanged panel causes no rerun. Browse did this only for genre, type, and year
- [x] 1960 on the slider means "1960 and earlier"; labels read "up to 2015". Undated titles stay hidden
      once the range is narrowed
- [x] Checked in the real app: year, Top N, sort, and reset reach the results in Similar to a title. One
      change takes 4 to 5 seconds locally, the same as any full rerun
- [x] Default results unchanged: every query identical to the snapshot taken before Task 2.3
- [x] Tests + ruff green

---

## Task 2.6: Titles That Share a Name

**Why:** Added after Task 3.1, on the owner's decision. The title picker kept one title per name, the last
in the catalog. That hides 95 titles today, and the backfill would make it 115: *Drifters* would mean the
new OVA, not the TV show. Done before 3.2.

**Preflight Files:**

- `app/sidebar.py` (`_render_search_seeds_section`), `app/display.py`, `app/state.py`
- `src/app/components/cards.py` (seed buttons), `src/app/scoring_pipeline.py` (`_title_tokens`)

**Validation Commands:**

```
python -m pytest -q tests/test_title_picker.py tests/test_sidebar_modes.py
python scripts/snapshot_recommendations.py --compare docs/catalog_refresh/baseline.json
```

**Checklist:**

- [x] Titles that share a name are labelled by type, then year, then MAL ID; other names are unchanged. Every
      title has its own label, in today's catalog and in the Task 3.1 trial merge
- [x] Scoring and headings still get the plain name, because scoring compares title words. Two chosen seeds
      with one name keep their labels
- [x] The picker follows the seed IDs, so a seed added from a card is never matched to another title
- [x] The sample seeds still match one title each, after the backfill too; a test covers today's catalog
- [x] Default results unchanged: only the three entries from Task 2.1 differ from the baseline
- [x] Tests + ruff green

---

## Task 2.7: Title Picker Ignores Every Second Change

**Why:** Found while checking Task 2.6, and older than it: the committed sidebar does the same. Picking A,
B, C, D in turn in "Pick 1–5 titles you like" gives A, A, C, C. The box has no `key`, so Streamlit identifies
it by its settings, `default` included. Each pick changes `default`, the next run treats the box as a new
one, and the change made to the old one is lost. Does not block 3.2.

**Preflight Files:**

- `app/sidebar.py` (`_render_search_seeds_section`, `_render_sample_seeds`, `_render_seed_indicator`)
- `app/state.py` (session keys, `setup_first_run`), `src/app/title_picker.py`
- `src/app/components/cards.py`, `app/display.py` (other places that set or clear the seeds)

**Validation Commands:**

```
python -m pytest -q tests/test_title_picker.py tests/test_sidebar_modes.py tests/test_ui_states.py
```

**Checklist:**

- [x] A test with Streamlit's `AppTest` picks four titles in a row and gets each one. It fails before the fix
- [x] The picker keeps its identity between runs, and still follows seeds set elsewhere: first visit, sample
      buttons, "+ Seed" on both card layouts, and Clear Seeds
- [x] The genre buttons on both card layouts open Browse on that genre and clear the seeds. They showed an
      error instead, since before this task: they set `ui_mode` after its switch was on the page, which
      Streamlit refuses. The change now happens in the button's callback. Covered by a test
- [x] Adding, removing and replacing titles, up to the limit of 5, each work the first time
- [x] Seeds survive switching to Browse and back, or behave as they do today
- [x] Checked in the real app, in a browser; default results unchanged
- [x] Tests + ruff green

---

# Phase 3 — Backfill

## Task 3.1: Dry Run and Owner Review

**Why:** This is the largest single change to the catalog, so it is reviewed as a list first.

**Preflight Files:**

- The change report from Task 2.2
- `src/app/quality_filters.py` (which new titles the app would hide anyway)
- `src/data/catalog_merge.py`, `src/data/catalog_refresh.py`, `scripts/refresh_catalog.py`

**Validation Commands:**

```
python scripts/refresh_catalog.py --dry-run --from-year 2017
```

**Checklist:**

- [x] Count is compared with the 2,860 from the Task 1.2 trial; a difference over 10% is explained
      before going on. The dry run of 2026-12-31 adds 2,861
- [x] Report lists the 50 largest additions, counts by year and type, and synopsis coverage. It lists every
      addition, largest first; 79% have a synopsis of 100+ characters
- [x] `src/data/mal_client.py` gains a lookup of one title by ID, with tests. The listings cannot
      reach the blank rows. Here a 404 means MAL no longer has the title
- [x] The 114 blank rows (G4) are looked up. Those MAL still has are repaired; the rest are listed. MAL has
      none of them: all 114 return 404, while known titles, Rx ones included, are found the same way
- [x] The refresh command does that lookup, so repaired rows go through the same merge, gates and swap.
      Tests cover it
- [x] If the owner removes rows that cannot be repaired, the "row count never falls" gate accepts exactly
      those listed IDs and no others. Once no blank row is left, `catalog_problems` stops allowing them.
      Built as `--remove-blank ID ...`, which removes nothing unless given IDs and refuses any ID that is not a blank row MAL has dropped
- [x] A finished title never goes back to "Not yet aired": the stored status is kept and the title is
      listed in the report, with a test. Seen in Task 2.2: 10639, Deva Zan, stored as finished with a 2010
      start date
- [x] **Owner:** the 7 titles that started in 2011–2016. Decided 2026-12-31: keep them, except the 3 that are
      commercials or trailers (34454, 35300, 42166)
- [x] **Owner:** commercials and trailers. Decided 2026-12-31: new titles of type CM or PV are excluded. The
      first dry run would have added 47, and ranked results do not filter them. Existing ones stay
- [x] **Owner:** cutoffs. Decided 2026-12-31: 5,000 and 1,000 members confirmed
- [x] **Owner:** blank rows. Decided 2026-12-31: remove all 114, listed in
      `docs/catalog_refresh/removed_blank_ids.txt`. 74 of them hold 6,931 of 7.8 million ratings; hiding all
      114 from the app left all 14 baseline queries identical; until then they can be picked as seeds, named
      "Anime 2265" and so on
- [x] Dry run repeated with these decisions: 2,814 added, 114 removed, 15,762 titles after, all gates pass
- [x] Tests + ruff green

---

## Task 3.2: Run the Backfill

**Why:** Puts the missing titles in front of users, with evidence that existing results held up.

**Preflight Files:**

- `docs/catalog_refresh/baseline.json` (Task 0.2)
- `src/app/constants.py` (quality factor, `FORCE_NEURAL_TOPK` and cold-start thresholds)
- `docs/decisions.md` § Why titles with no ratings enter existing results
- `tests/test_published_numbers.py`

**Validation Commands:** the first runs in WSL2, the others on Windows.

```
python scripts/refresh_catalog.py --from-year 2017 --remove-blank $(cat docs/catalog_refresh/removed_blank_ids.txt)
python scripts/smoke_artifacts.py --profile-memory
python scripts/snapshot_recommendations.py --compare docs/catalog_refresh/baseline.json
```

**Checklist:**

- [x] `MAL_CLIENT_ID` reaches WSL. Setting it there is optional: `WSLENV=MAL_CLIENT_ID/u` passes the
      Windows value to a single run, as in the Task 2.2 trial
- [x] Every full run, scratch runs included, passes `docs/catalog_refresh/removed_blank_ids.txt` to
      `--remove-blank`, until the rows are gone. The first scratch step then covers the removal too
- [x] Snapshot compared in two steps, so each change in results has a known cause: first with only the
      updates to existing titles, then with the new titles added. The first step alone fills `type`
      on about 740 rows and changes about 86 synopses, and both feed the scoring. Three
      entries already differ from the baseline because of Task 2.1: 61942 and 54863 entered
      `cowboy_bebop`, and 56009 entered `one_piece`.
      Scratch run, 2026-12-31: the first step changed which titles show in 9 of the 12 seed queries, mostly through filled
      types. 61942 left `cowboy_bebop` because MAL now has a full synopsis for it. After the second step,
      192 of the 226 seed results are kept; both demo profiles are identical
- [x] Each title that leaves a top 20 is sorted by cause: outscored, or past the 300-neighbor cutoff
      (`FORCE_NEURAL_TOPK`) and so never scored. Task 2.4 found 56894 left `one_piece` that way, and
      estimated 15 of the 226 results shown today are at risk.
      Of the 34 that left, 16 were never scored, 17 were outscored, and 1 is excluded now that its type is
      known (55255, Music). The 16 include Code Geass R2 (#5 for Cowboy Bebop) and Planetes (#3 for
      Steins;Gate)
- [x] New titles in a top 20 with a synopsis under 100 characters are listed with their similarity. In
      Task 2.4 such a synopsis put 61942 at #5 for Cowboy Bebop. The Task 3.1 dry run has 598 such titles
      among the 2,861 (21%); 489 of them are not excluded by type, title or banned genre. The scratch run has none
- [x] Both steps run on a scratch copy before the real refresh. For the first, set `--min-members` and
      `--min-members-upcoming` to 999999999, so no title is added; for the second, use the agreed cutoffs
- [x] Limit from Task 2.4, checked on the scratch copy: stop for owner review if any top 20 has more than
      10 new titles, or if a new title with a synopsis under 100 characters reaches a top 10. Passed: at most 5 new titles (`haikyuu`), and no short synopsis
- [x] **Owner:** from the scratch run, decide whether one-line synopses or the 300-neighbor cutoff need a
      ranking fix. If so, it gets its own task, done before the real refresh.
      Measured on the scratch copy: a cutoff of 362, the same share of the larger catalog, keeps 196 of the
      226 results against 192 at 300, with 20 new titles in both cases; 450 keeps 189. At 362, 12 of the 16
      return, but others leave, such as Gurren Lagann. Decided 2026-12-31: no ranking fix
- [x] Comparison reviewed: titles entering each top 20 make sense for the seed. If results look
      wrong, stop and report rather than adjusting ranking weights
- [x] Lists of 17–19 titles are expected (16 for `jujutsu_kaisen` since the refresh): banned genres are removed after the list is cut to size
- [x] One Piece, Demon Slayer, and Jujutsu Kaisen reviewed separately: they have no ratings data, so
      they show how new titles behave as seeds. They gain 1, 1 and 0 new titles
- [x] At least 5 new popular titles work as seeds and give sensible results. Good: 37450, 34572, 35849, 34933,
      35839. Weak: 37430 (Slime) and 36456 (My Hero Academia Season 3), whose matches come from the synopsis
- [x] New titles reach results in all three modes, including titles with no score yet. Seed mode and
      Browse: yes, unscored titles included. Personalized: only when blended with a seed; at 100% strength
      the list holds rated titles only. Browse sorted by Popularity showed none in its first 200 for Action,
      because titles with no ratings all count as average there, whatever their member count.
      Owner, 2026-12-31: accepted for now; see `MARS_NEW_TITLE_PERSONALIZATION_PLAN.md`
- [x] Peak memory and query time compared with the baseline and with Streamlit Cloud's limit. Same machine, before and after: peak 550 and
      565 MB of 1 GB; median query 1,030 and 1,218 ms.
      The real refresh of 2026-12-31 gave the same titles and results as the scratch run, peak 569 MB
- [x] Published evaluation numbers unchanged; docs say they were measured on the earlier catalog
- [x] Catalog size updated in `README.md`, `docs/MODEL_CARD.md`, and `docs/data_catalog.md`
- [x] **Owner:** approve the commit and push, which redeploys the app
- [x] After deploy: `python scripts/check_live_app.py` passes
- [x] Tests + ruff green

---

# Phase 4 — Automation

## Task 4.1: Monthly Refresh Workflow

**Why:** This is the goal: the catalog stays current without anyone remembering to run a script.

**Preflight Files:**

- `.github/workflows/ci.yml`, `smoke.yml` (LFS caching), `keep-awake.yml` (schedule pattern)
- `docs/DEPLOYMENT.md` § Artifact smoke check (LFS bandwidth cost)
- `requirements-wsl-neural.txt`, `requirements-dev.txt`
- `scripts/refresh_catalog.py`

**Validation Commands:**

```
# From the Actions tab: run "Catalog refresh" with dry_run = true, then false
```

**Checklist:**

- [x] `.github/workflows/catalog-refresh.yml`: monthly schedule plus manual run with a `dry_run`
      input; one run at a time; minimum permissions. It runs on the 5th; a manual run is a dry run unless
      `dry_run` is unticked
- [x] **Owner:** add the `MAL_CLIENT_ID` repository secret, and allow GitHub Actions to create pull
      requests (Settings → Actions → General)
- [x] CPU-only torch, with the embedding model and LFS objects cached. Set `OMP_NUM_THREADS` to the
      runner's core count: the builder defaults to one thread, and a full encode took 9 minutes on six.
      In the first full run the LFS objects came from the cache `smoke.yml` had saved, so this workflow's own
      LFS save step has not run yet; the embedding model was saved. GitHub drops a cache unused for 7 days,
      so a monthly run usually downloads again
- [x] Tests, lint, and the smoke check run inside this workflow: a pull request opened with the
      default token does not trigger the CI workflow. They need `requirements-dev.txt`, installed without
      moving the versions pinned in `requirements-wsl-neural.txt`. One `pip install` of both files keeps every pin.
      Checked in WSL on Python 3.11 (2026-12-31) with a real refresh of a scratch copy: all six model
      families load, and smoke check, tests and ruff 0.17.8 pass.
      Since June 2026 CI does start for such a pull request once the owner approves it, as pull request 1
      showed. The checks stay here, so that a failed refresh opens no pull request
- [x] Opens or updates a single pull request. Never pushes to main. Its description holds the counts, the
      gate results and a link to `reports/catalog_refresh.md`, not the full report: GitHub allows 65,536
      characters, and a report with 574 new titles had 52,234.
      Written, and the step was run twice against a local remote with a stand-in for `gh`: one branch, one
      pull request, main unchanged, model files stored as LFS pointers. The first full run on GitHub opened
      pull request 1; updating an open one has only been simulated
- [x] No pull request when nothing meaningful changed; score and member drift alone does not count.
      `refresh_catalog.py` gives the workflow a signal for this, with a test: today it rewrites the
      catalog and exits 0 for drift alone. Added `--github-output`, which writes `needs_review`. It is also
      true when mismatched artifacts had to be rebuilt
- [x] A failure is visible: the run goes red, and an unknown label is named in the summary. `--summary`
      writes the reason, with a test
- [x] Check current GitHub LFS storage and bandwidth limits against one release a month. GitHub Free and
      Pro include 10 GiB of each per month for the whole account; storage counts every version, and Actions
      downloads count as bandwidth. This repository stores 0.37 GB, and a release adds about 44 MB. A
      release downloads up to about 0.8 GB: this workflow, the smoke check after the merge and the redeploy
- [x] **Owner:** first runs on GitHub, once the workflow is on main and the settings above are made: a dry
      run, then a full one. Check that the pull request opens, that its model files are LFS pointers, and
      that the caches are saved. Both passed on 2026-12-31, the full one in 2 min 11 s. It added one title
      (66036); the 12 seed queries and both demo profiles return the same titles in the same order
- [ ] The 70% limit on replaced values is checked on the first monthly run, and the share recorded (moved from
      Task 3.2). It was set with 178 existing titles matched; a default run now matches 1,077. It needs a
      fetch made some weeks after the backfill: on the same day's data the share is 0.
      Each run's summary and pull request now state the share (0 of 1,077 on 2026-12-31)
- [x] Tests + ruff green

---

## Task 4.2: Documentation

**Why:** The docs still describe Jikan as the live source.

**Preflight Files:**

- `docs/DATA_SOURCES.md`, `docs/data_catalog.md`, `data/README.md`, `docs/MODEL_CARD.md`,
  `docs/WRITEUP.md`, `docs/DEPLOYMENT.md`, `.github/workflows/catalog-refresh.yml`

**Validation Commands:**

```
grep -rni "jikan" README.md docs data/README.md    # Every hit is historical or intentional
```

**Checklist:**

- [x] Source, terms, attribution, and refresh schedule updated; Jikan described as the original,
      discontinued source
- [x] `docs/DEPLOYMENT.md` names artifact families, not timestamped filenames, which every refresh would
      make outdated. It also says to expect 5 LFS files, and there are 6
- [x] The catalog size in `docs/MODEL_CARD.md` and `docs/data_catalog.md` is dated or replaced by a pointer to
      `reports/catalog_refresh.md`: a refresh pull request does not edit docs, and one run on the day of the
      backfill already added a title (Task 4.1)
- [x] `docs/DEPLOYMENT.md` covers the refresh workflow: the secret, the setting, LFS use, and the 60-day
      disable of scheduled workflows, which applies to this one too
- [x] Runbook: review and merge a refresh, run one by hand, add a new label, roll one back
      In `docs/DEPLOYMENT.md` § Monthly Catalog Refresh. The rollback was tried on a scratch clone: reverting the
      merge of pull request 1 restored `data/`, `models/` and `reports/` exactly
- [x] Model card: titles added after the ratings snapshot are recommended from content only
- [x] `docs/decisions.md`: closing entry with the measured before and after
- [x] Tests + ruff green

---

# Phase 5 — Optional and Deferred

- **Streaming links for new titles.** MAL does not supply them. Only 15% of current titles have any.
- **Lower the cutoff to 1,000 members.** About 1,600 more titles, with fewer usable synopses.
- **Refresh pre-2017 titles.** The same season endpoint covers them; useful for current scores.
- **Refresh labels on existing titles.** Stored genres and themes drift from MAL's (Frieren is now
  also "Award Winning"). Updating them changes current results, so compare against a snapshot.
- **Fill short lists.** 9 of the 12 baseline seed queries return 17–19 titles, not 20. Removing banned
  genres before the cut would fix it, but it changes current results, so keep it out of the backfill.
- **New titles in Personalized.** Moved to its own plan: `MARS_NEW_TITLE_PERSONALIZATION_PLAN.md`.
- **Newer ratings data.** The only way new titles gain collaborative-filtering signal. It would mean
  retraining and republishing the evaluation, so it needs its own plan.

---

## Execution Order

```
Phase 0  0.1 access + contract → 0.2 baseline
Phase 1  1.1 client + normalizer → 1.2 merge rules
Phase 2  2.1 synopsis artifacts → 2.2 refresh command → 2.3 year filter → 2.5 filters apply at once
         → 2.4 weak matches; 2.6 titles that share a name comes after 3.1
         → 2.7 title picker ignores every second change (any time; does not block 3.2)
Phase 3  3.1 dry run (owner reviews) → 3.2 backfill
Phase 4  4.1 workflow → 4.2 docs
Phase 5  as decided
```

0.1 blocks 1.1. 0.2 and 2.1 do not need the client ID and can start while it is pending; 0.2 must
finish before 2.1 changes any served artifact. 2.4 comes before 3.1 because it could change the cutoff.

## Cut Line

| Tier | Tasks | Ships as |
| ---- | ----- | -------- |
| **Must** | 0.1, 0.2, 1.1, 1.2, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 3.1, 3.2 | A current catalog and a refresh command that works |
| **Strong** | 2.7, 4.1, 4.2 | Every pick in the title picker counts; refreshes arrive as a monthly pull request; docs match reality |
| **Nice to have** | Phase 5 | Wider coverage and richer fields |

## Success Criteria

1. Every non-music, non-Rx title from 2017 onward above the cutoff is in the catalog, or is listed
   in the report with the reason it was skipped.
2. No existing title lost a producer, streaming link, or poster.
3. Every catalog title is present in all three synopsis artifacts, and each family loads.
4. A refresh that fails at any step leaves the served files exactly as they were.
5. A monthly run opens a reviewed, tested pull request with no manual steps before the merge.
6. Published evaluation numbers, trained models, and blend weights are unchanged.
7. Full test suite green and `ruff check src/ tests/ app/` at 0 after every task.
