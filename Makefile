.DEFAULT_GOAL := run
VENV ?= .venv
PYTHON ?= $(VENV)/bin/python
BOOTSTRAP_PYTHON ?= python3
# Commands for this application; no second Makefile is required.
.PHONY: test-fast test-presentation test-all eval-live eval-providers run install data

# Install once, and again only when the dependency declaration changes.
$(VENV)/bin/python:
	$(BOOTSTRAP_PYTHON) -m venv "$(VENV)"

$(VENV)/.eda-installed: pyproject.toml $(VENV)/bin/python
	"$(VENV)/bin/python" -m pip install --disable-pip-version-check --no-cache-dir -e '.[dev]'
	touch "$@"

install: $(VENV)/.eda-installed

test-fast: install
	$(PYTHON) -m pytest tests/eda_specs/test_mvp_spec_sanity.py -q

test-presentation: install
	$(PYTHON) -m pytest tests/eda_specs/test_mvp_presentation.py -q

test-all: install
	$(PYTHON) -m pytest tests -q

eval-live:
	@echo "Live LLM evals are separate; see evals/README.md"

# Real requests consume API quota; generated data and isolated databases only.
eval-providers: install
	PORTFOLIO_PROVIDER_LIVE=1 EDA_MVP_ENABLED=1 $(PYTHON) -m pytest tests/test_live_provider_routes.py -v --tb=short

# Start the existing application after automatic environment setup.
run: install
	$(PYTHON) -m portfolio

# Generate uploadable examples only; never writes to the application database.
data: install
	$(PYTHON) -m portfolio.synthetic
