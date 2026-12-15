# Common tasks. `make install` once, then `make test` / `make eval` / `make demo` / `make web`.
VENV ?= .venv
PY   ?= $(VENV)/bin/python
CLI  := $(VENV)/bin/inbox-assistant

.PHONY: help install lint format typecheck test eval demo web samples clean

help:  ## Show targets
	@grep -E '^[a-z0-9-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install:  ## Create .venv and install the package with dev + web extras
	python3 -m venv $(VENV)
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -e ".[dev,web]"

lint:  ## Ruff lint and format check
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format:  ## Apply ruff formatting and safe fixes
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

typecheck:  ## mypy (strict)
	$(PY) -m mypy

test:  ## Unit + integration tests (offline, no API key)
	$(PY) -m pytest

eval:  ## Labelled eval set with the MOCK model; exit code is the CI gate
	$(CLI) eval --mock

demo:  ## Triage, digest and drafts for the sample inbox (MOCK, offline)
	$(CLI) triage samples/inbox --mock
	$(CLI) digest samples/inbox --mock --out out/digest.md
	$(CLI) draft samples/inbox --mock --out out/drafts

web:  ## Local web demo on http://127.0.0.1:8000 (MOCK)
	$(CLI) web --mock

samples:  ## Regenerate the synthetic sample inbox and eval extras
	$(PY) samples/generate_samples.py

clean:  ## Remove generated output and caches
	rm -rf reports out drafts digest.md digest.json .pytest_cache .mypy_cache .ruff_cache
	find . -name __pycache__ -type d -prune -not -path "./$(VENV)/*" -exec rm -rf {} +
