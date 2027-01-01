# MARS New-Title Personalization Plan — Recommending Titles Nobody Has Rated Yet

> Generated: 2026-12-31 | Scope: let titles with no ratings reach personalized recommendations, if an
> offline test shows that they can be matched to a user's taste
> Executor: Claude via Claude Code (protocol in `CLAUDE.md`) | 4 phases, 9 tasks
> Owner: data scientist; steps only the owner can do are marked **Owner**

---

## Why this plan exists

The catalog refresh added 2,814 titles, mostly from 2017 on. Personalized at full strength ranks only
titles in the ratings snapshot, which stops in 2016, so none of them can appear there. Reaching users'
recommendations is part of why they were added.

### Measured on 2026-12-31

| Fact | Value |
| ---- | ----- |
| Catalog titles with ratings / without | 11,126 / 4,636 (4,232 of those have aired) |
| Rated titles that started in 2014–2016 / 2017 or later | 1,572 / 4 |
| Users / ratings in the train split | 73,515 / 5,470,724 |
| Titles with 50+ train ratings | 5,114 |
| Titles without ratings that have genres / themes / studios / synopsis | 95% / 71% / 87% / 98% |

### Simple matching was tried first and is not good enough

A quick check on one real user's list (134 ratings) matched titles without ratings to the user's highest
rated titles. Each of the user's 81 franchises was hidden in turn and ranked among 11,567 unlisted titles:

| Method | Median position | In the top 5% |
| ------ | --------------: | ------------: |
| Popularity (member count) | top 1.7% | 84% |
| Synopsis + genres + MAL score | top 5.5% | 43% |
| MAL score | top 6.3% | 47% |
| Genres + themes | top 10.4% | 26% |
| Synopsis | top 33.3% | 7% |

- A 2026 title that the user liked ranked 108th of 302 by the combined method, 31st by MAL score.
- Entries from one long franchise took three of the top four places.
- This is one user with no rating below 7, and popularity is favored because people mostly list popular
  shows. It is a warning, not proof. Phase 0 measures the same thing on many users.

### Approach to test

The trained models describe each rated title by who likes it. A small model learns to predict that
description from a title's metadata and synopsis, and is then applied to titles with no ratings.

---

## Principles for this plan

1. **Test before product.** No app change until Phase 1 passes a mark the owner set before seeing results.
2. **"Do not ship" is a valid result.** It is written up like any other.
3. **No leakage.** A hidden title's ratings are used only to score the test: never in training, in the
   user's profile, or in a feature.
4. **Served models and published numbers stay as they are.** New results go in their own table.
5. **Private data stays private.** The owner's MAL export is read locally. It is never committed, and
   neither are its titles, ratings or username.
6. **Honest labels.** The app says why a new title is shown and never presents its score as a probability.
7. **Green gate every task.** Full test suite green and `ruff check src/ tests/ app/` at 0.

---

# Phase 0 — Offline Test

## Task 0.1: Hidden-Title Benchmark

**Why:** The current evaluation cannot score titles without ratings. Hiding titles that do have them can.

**Preflight Files:**

- `src/eval/splits.py`, `src/eval/metrics.py`, `src/eval/bootstrap.py`
- `scripts/evaluate_cold_start.py`, `src/features/cold_start.py` (reuse, do not fork)
- `src/app/franchise_cap.py`
- `docs/decisions.md` (evaluation entries of 2026-09-16 and 2026-10-18), `reports/mf_diagnostic.md`

**Validation Commands:**

```
python scripts/evaluate_new_titles.py --list-split
python -m pytest -q tests/test_new_title_eval.py
```

**Checklist:**

- [x] The main test hides the newest rated titles (2014–2016), because real new titles are newer than the
      ratings. A second test hides random titles, to show how much the time gap matters
- [x] Hidden titles are split into a tuning set and a final set, with different users in each. The final set
      is scored once, in Task 1.3
- [x] Results are reported separately for hidden titles whose franchise the user already rated and for the
      rest: recommending a sequel is easier than recommending something new
- [x] A rating of 0 means "watched, not scored" and never counts as a dislike. State what counts as "rated
      highly", and why
- [x] Candidates are hidden titles only, and exclude types and genres that the app never shows
- [x] Metrics: NDCG@10 and recall@10 with bootstrap intervals over users, plus share of titles ever shown
- [x] Tests prove that hidden ratings cannot reach training, profiles or features
- [x] A default run takes about a minute on a stated sample of users
- [x] Tests + ruff green

**What was built (2026-12-31):** `src/eval/new_titles.py`, `scripts/evaluate_new_titles.py`,
`tests/test_new_title_eval.py`.

- Main test: 1,576 titles that started in 2014 or later are hidden (4 of them after 2016); 1,008 are
  ranked, the other 568 are titles the app never shows, or promos. Each set has 504 titles.
- **Owner decision (2026-12-31):** commercials and promo videos (CM, PV) are not ranked. The app does not
  block them, but the catalog refresh never adds them, so no real new title is one.
- "Rated highly" is 8 or more: "Very Good" on MAL's scale, above the average scored rating (7.8), and the
  cutoff `reports/mf_diagnostic.md` uses. It covers 61% of scored ratings.
- A hidden title the user watched without scoring is left out of that user's list.
- The default run scores chance only, on 2,000 tuning users per test, in about 30 seconds.
- NDCG uses a new function, `ndcg_at_k_all_relevant`. The existing `ndcg_at_k` gives 1.0 for a single hit at
  rank 1 however many titles were missed. The published table is unaffected: it has one held-out title per user.
- Franchises are inferred from titles, because the catalog has no relations data. The rule leans toward
  linking too much, which keeps the "new franchise" group clean, but it misses renamed series
  (*Kizumonogatari* and *Bakemonogatari*) and one-letter titles (*K*).

---

## Task 0.2: Baselines and Pass Mark

**Why:** A new model is only worth shipping if it beats the simple options.

**Preflight Files:**

- `scripts/evaluate_new_titles.py`, `src/eval/new_titles.py` (Task 0.1)
- `src/app/synopsis_neural_embeddings.py`, `src/app/metadata_features.py`

**Validation Commands:**

```
python scripts/evaluate_new_titles.py --models baselines
```

**Checklist:**

- [x] Baselines: random, member count, MAL score, and simple matching (synopsis, genres + themes, and both
      with MAL score)
- [x] Known bias stated: member counts and MAL scores are today's values, so they already reflect how hidden
      titles were received. This helps those two baselines, and any model that uses the same fields
- [x] Results by number of ratings in the user's profile, so the smallest useful profile is known
- [x] Compare each method with chance inside its own test and franchise group, never raw scores across them.
      Seen in Task 0.1: chance NDCG@10 is 0.020 on the main test, 0.016 on the random test and 0.275 for
      known franchises on the main test, where only about 32 titles are ranked per user
- [x] **Owner:** set the pass mark before any new model is run (below)
- [x] Tests + ruff green

**Pass mark (owner decision, 2027-01-01, before any new model was run).** On the main test's final set, NDCG@10
must beat both of these, with the 95% interval of each paired difference above zero:

1. All titles: synopsis + genres + themes + member count (`matching+member_count`; 0.290 on the tuning set).
2. New franchises: member count alone (`member_count`; 0.296 on the tuning set).

The first suggestion was member count and MAL score overall, and only the same direction for new franchises. It
was too easy: simple matching with member count already passes its overall part. A model that is only good at
finding sequels fails this mark.

**What was measured (2026-12-31):** `src/eval/new_title_baselines.py`; tuning set, 2,000 users per test, 76
seconds. NDCG@10; compare only within a column.

| Method | Newest: all | Newest: new franchises | Random: all | Random: new franchises |
| ------ | ----------: | ---------------------: | ----------: | ---------------------: |
| Random | 0.018 | 0.016 | 0.015 | 0.016 |
| MAL score | 0.091 | 0.105 | 0.195 | 0.241 |
| Genres + themes | 0.100 | 0.069 | 0.115 | 0.050 |
| Synopsis | 0.122 | 0.059 | 0.184 | 0.077 |
| Synopsis + genres + themes + MAL score | 0.204 | 0.136 | 0.282 | 0.145 |
| Member count | 0.262 | 0.296 | 0.267 | 0.275 |
| Synopsis + genres + themes + member count | 0.290 | 0.295 | 0.344 | 0.304 |

- Member count is by far the strongest single method. No matching method without it comes close on the main test.
- The last row was added to the planned baselines. It beats member count on the main test (+0.028 [+0.022,
  +0.035]) but not for new franchises (-0.002 [-0.009, +0.005]): there, simple matching mostly finds sequels.
- Matching uses the 5 most similar titles rated highly. Averaging over every highly rated title was mostly
  weaker; this was chosen on 1,000 tuning users per test.
- **Smallest useful profile:** none found. Matching beats chance in every band, including 1-4 scored titles, and
  adds most to member count for small profiles (+0.104 at 1-4 titles, nothing clear from 100 up). In new
  franchises it adds little at any size, and lowers the result slightly from 100 titles up.
- The member count bias matters less in use than in this test: only 318 of the 4,224 aired titles without
  ratings started in the last 12 months. The rest have had time to collect members.
- Chance differs slightly from Task 0.1 (0.018, 0.015 and 0.269) because each user is now scored once for all
  franchise groups.

---

# Phase 1 — Model

## Task 1.1: Learn Taste From Metadata

**Why:** This is the main idea: predict a title's place in the ratings model without any ratings.

**Preflight Files:**

- `src/models/mf_sgd.py` (item factors `Q`, `item_to_index`), `src/models/als_implicit.py`
- `src/models/user_embedding.py`, `src/eval/eval_artifacts.py`, `src/models/constants.py`
- `docs/decisions.md` § Implicit ALS is a candidate to replace FunkSVD

**Validation Commands:**

```
python scripts/train_new_title_model.py --split benchmark
python scripts/evaluate_new_titles.py --models all --set tuning
```

**Checklist:**

- [ ] Rating models used here are fit without the hidden titles; the ones in `models/` have seen them
- [ ] Cache those fits in their own folder. `load_eval_models` and `load_eval_als` would otherwise overwrite
      the train-split models behind the published table (seen in Task 0.1)
- [ ] State how 0 ratings are treated in each fit. FunkSVD reads them as the worst possible score, against
      the rule in Task 0.1, but dropping them made it worse (`reports/mf_diagnostic.md`)
- [ ] Features: genres, themes, demographics, studios, source, type and the neural synopsis vector. Missing
      values are handled explicitly; no year feature, because every new title lies outside its range
- [ ] Start with ridge regression. Try something larger only if ridge beats simple matching
- [ ] Predict both FunkSVD and implicit ALS item factors: ALS was the more accurate model offline
- [ ] Titles with few ratings count for less in training, because their factors are noisy
- [ ] Report with and without MAL score and member count, to show what personalization itself adds
- [ ] Compare a version that reads member count with "matching+member_count", not only with member count: simple
      matching already beats member count on the main test (seen in Task 0.2)
- [ ] Repeat the profile-size table for the model. Task 0.2 found no smallest useful profile for simple matching,
      and Task 2.2 needs that number for the model that ships
- [ ] Round scores before ranking, so that titles with identical features tie exactly. In Task 0.2, rounding noise
      ordered them and changed results with the number of CPU threads
- [ ] All choices are made on the tuning set only
- [ ] Tests + ruff green

---

## Task 1.2: Private Check on a Real List

**Why:** The benchmark stops at 2016. A real, current list shows whether results hold for today's titles.

**Preflight Files:**

- `src/data/user_profiles.py` and the profile import code
- `.gitignore` (confirm that personal profiles and exports are ignored)

**Validation Commands:**

```
python scripts/evaluate_new_titles.py --profile <local export>    # Prints only; writes nothing
```

**Checklist:**

- [ ] **Owner:** supply a current MAL export and name a few recent titles that were liked or disliked
- [ ] Hide one franchise at a time (`franchise_links` in `src/eval/new_titles.py`), and count each franchise once
- [ ] The owner reviews a top 20 of titles without ratings and marks which look right
- [ ] Used as a check only: nothing is tuned on it, and it cannot pass or fail the model alone
- [ ] Nothing personal is written to the repo
- [ ] Tests + ruff green

---

## Task 1.3: Ship or Stop

**Why:** One decision, made against a mark that was fixed in advance.

**Preflight Files:**

- Results from Tasks 0.2, 1.1 and 1.2

**Validation Commands:**

```
python scripts/evaluate_new_titles.py --models all --set final
```

**Checklist:**

- [ ] The final set is scored once, with the settings chosen on the tuning set
- [ ] Both parts of the pass mark in Task 0.2 are checked; meeting only one is not a pass
- [ ] Fallback (owner decision, 2027-01-01): if only the first part (all titles) is met, "New for you" still stops,
      and the **Owner** may consider a separate row of unrated titles from franchises the user already watched,
      labelled as such. It would get its own plan entry, and a plain "same franchise, not on the list" rule is
      tested before any model
- [ ] `reports/new_title_evaluation.md`: every method, including those that failed
- [ ] `docs/decisions.md`: dated entry with the result against the pass mark
- [ ] **Owner:** ship or stop. If it does not pass, Phases 2 and 3 are not started
- [ ] Tests + ruff green

---

# Phase 2 — "New for You" Row

## Task 2.1: Artifact and Refresh

**Why:** New titles arrive every month, so their predictions have to be made as part of the refresh.

**Preflight Files:**

- `scripts/refresh_catalog.py`, `src/data/catalog_refresh.py`, `src/data/synopsis_artifacts.py`
- `src/app/artifacts_loader.py`, `src/app/constants.py` (`EXPECTED_MODEL_FAMILIES`)

**Validation Commands:**

```
python scripts/smoke_artifacts.py --profile-memory
```

**Checklist:**

- [ ] The model is trained once on the fixed ratings; a refresh only applies it to the catalog
- [ ] Its artifact is staged, checked against the catalog's IDs and swapped in with the others
- [ ] If it is missing, the row says why it is not shown; the main list is unaffected
- [ ] Peak memory stays under 1 GB (569 MB on 2026-12-31); LFS growth per release recorded
- [ ] Tests + ruff green

---

## Task 2.2: The Row

**Why:** A separate row reaches users without changing the main list or its published evaluation.

**Preflight Files:**

- `app/main.py`, `app/display.py`, `app/pipeline_runner.py`, `app/state.py`
- `src/app/components/cards.py`, `src/app/explanations.py`, `src/app/score_semantics.py`
- `docs/plans/MARS_UI_REDESIGN_PLAN.md` § Design principles for this plan

**Validation Commands:**

```
python scripts/snapshot_recommendations.py --compare <snapshot taken just before this task>
streamlit run app/main.py
```

**Checklist:**

- [ ] Shown only in Personalized, and only for profiles at or above the smallest useful size from Task 1.1
- [ ] Holds titles without ratings that have aired, are not on the user's list, and pass the app's filters
- [ ] At most one title per franchise
- [ ] Each card gives a plain reason drawn from what the model used; no probability and no /10 score
- [ ] The main list is identical in every snapshot query
- [ ] Checked in a real browser, on desktop and phone widths
- [ ] **Owner:** decide whether titles that have not aired get a place. Suggested: not at first
- [ ] **Owner:** approve the commit and push; then `python scripts/check_live_app.py` passes
- [ ] Tests + ruff green

---

# Phase 3 — Main List and Documentation

## Task 3.1: New Titles in the Main List

**Why:** The row may be enough. This decides whether new titles should also mix with rated ones.

**Preflight Files:**

- `src/app/scoring_pipeline.py` (`run_personalized_pipeline`), `src/models/learned_reranker.py`
- `reports/new_title_evaluation.md`

**Validation Commands:**

```
python scripts/snapshot_recommendations.py --compare <snapshot taken just before this task>
```

**Checklist:**

- [ ] **Owner:** decide from the row in use: leave it as a row, or reserve a few places in the main list
- [ ] If places are reserved: measure what the main list loses on the existing evaluation before shipping
- [ ] The two kinds of score are never compared directly unless a calibration has been tested
- [ ] Tests + ruff green

---

## Task 3.2: Documentation

**Why:** Readers should see how titles without ratings are recommended, and how well it works.

**Preflight Files:**

- `README.md`, `docs/MODEL_CARD.md`, `docs/WRITEUP.md`, `docs/data_catalog.md`

**Validation Commands:**

```
python -m pytest -q tests/test_published_numbers.py
```

**Checklist:**

- [ ] Model card: how it works, the benchmark, and its limits (ratings end in 2016)
- [ ] New numbers are kept apart from the existing evaluation table, and a test holds the docs to them
- [ ] Tests + ruff green

---

## Execution Order

```
Phase 0  0.1 benchmark → 0.2 baselines (owner sets the pass mark)
Phase 1  1.1 model → 1.2 private check → 1.3 ship or stop
Phase 2  2.1 artifact → 2.2 row          only if 1.3 passes
Phase 3  3.1 main list → 3.2 docs        only if 1.3 passes
```

Independent of the catalog refresh plan. If its Task 4.1 (monthly workflow) is done first, Task 2.1 also
updates that workflow.

## Success Criteria

1. The benchmark says, with intervals, whether titles without ratings can be matched to a user's taste
   better than popularity and MAL score can.
2. If it passes: users with a large enough profile see titles without ratings, each with an honest reason.
3. If it does not: the result is recorded and the app is unchanged.
4. Served models, blend weights and published evaluation numbers are unchanged, unless the owner decides
   otherwise in Task 3.1.
5. No personal data is in the repo.
