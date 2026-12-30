# Simple task runner (works in Git Bash; on Windows PowerShell, prefer the explicit commands shown in README)

.PHONY: setup test smoke app features refresh-all refresh-dry-run lint fmt venv-minimal venv-kernel venv-all phase4-artifacts

# Create .venv and install full project requirements
setup:
	python -m venv .venv
	. .venv/Scripts/activate && python -m pip install --upgrade pip wheel && pip install -r requirements.txt

# Minimal deps for notebooks/EDA only (fast): numpy/pandas/pyarrow/matplotlib/seaborn/ipykernel
venv-minimal:
	python -m venv .venv
	. .venv/Scripts/activate && python -m pip install --upgrade pip wheel && \
		pip install numpy pandas pyarrow matplotlib seaborn ipykernel

# Register Jupyter kernel for this venv
venv-kernel:
	. .venv/Scripts/activate && python -m ipykernel install --user --name mars-venv --display-name "Python 3 (.venv MARS)"

# Convenience: minimal deps + kernel
venv-all: venv-minimal venv-kernel

test:
	. .venv/Scripts/activate && pytest -q

# Run tests with CI configuration (mirrors GitHub Actions)
ci:
	. .venv/Scripts/activate && APP_IMPORT_LIGHT=1 pytest -x -q --tb=short

# Load the real model artifacts and run one seed + one personalized query (needs LFS objects).
# The scheduled workflow overrides PY=python; locally it uses the venv interpreter.
PY ?= .venv/Scripts/python
smoke:
	$(PY) scripts/smoke_artifacts.py

app:
	. .venv/Scripts/activate && streamlit run app/main.py

features:
	. .venv/Scripts/activate && python scripts/build_features.py

# Catalog refresh: fetch → merge → synopsis artifacts → validate → swap in. Needs MAL_CLIENT_ID.
# Linux only; from WSL2: make refresh-all PY=<python with requirements-wsl-neural.txt>
refresh-all:
	$(PY) scripts/refresh_catalog.py

# Print what a refresh would change, without changing anything (any platform)
refresh-dry-run:
	$(PY) scripts/refresh_catalog.py --dry-run

lint:
	ruff check src/ tests/ app/

fmt:
	ruff format src/ tests/ app/

fmt-check:
	ruff format --check src/ tests/ app/

# Regenerate Phase 4 evaluation artifacts (metrics curves, ablation, explanations, diversity/novelty)
# EVAL_COHORT must match the --sample-users of the run_unified_eval.py run that produced the metrics JSON.
EVAL_COHORT ?= 1000

phase4-artifacts:
	. .venv/Scripts/activate && python scripts/aggregate_phase4_metrics.py --cohort $(EVAL_COHORT)
	. .venv/Scripts/activate && python scripts/generate_phase4_ablation.py
	. .venv/Scripts/activate && python scripts/plot_ablation_tradeoff.py
	. .venv/Scripts/activate && python scripts/explain_hybrid_examples.py --k 10 --sample-users 500 --max-users 3
	. .venv/Scripts/activate && python scripts/generate_recommendations_sample.py --k 10 --sample-users 500
	. .venv/Scripts/activate && python scripts/genre_exposure_scan.py --recommendations data/processed/recommendations_sample.parquet --items data/processed/anime_metadata_normalized.parquet --model hybrid
	. .venv/Scripts/activate && python scripts/novelty_bias_plot.py --recommendations data/processed/recommendations_sample.parquet --popularity data/processed/popularity.parquet
	. .venv/Scripts/activate && python scripts/explain_hybrid_examples.py --k 10 --sample-users 500 --max-users 3 --w-mf 0.7 --w-knn 0.2 --w-pop 0.1 --out-suffix alt
	@echo "Phase 4 artifacts regenerated. See reports/ and experiments/metrics."