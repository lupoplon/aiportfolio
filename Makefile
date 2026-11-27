.DEFAULT_GOAL := run
VENV ?= .venv
PYTHON ?= $(VENV)/bin/python
# Commands for this application; no second Makefile is required.
.PHONY: test-fast test-presentation test-all eval-live eval-providers eval-agent-openrouter run data clean

test-fast:
	$(PYTHON) -m pytest tests/eda_specs/test_mvp_spec_sanity.py -q

test-presentation:
	$(PYTHON) -m pytest tests/eda_specs/test_mvp_presentation.py -q

test-all:
	$(PYTHON) -m pytest tests -q

eval-live:
	@echo "Live LLM evals are separate; see evals/README.md"

# Real requests consume API quota; generated data and isolated databases only.
eval-providers:
	PORTFOLIO_PROVIDER_LIVE=1 EDA_MVP_ENABLED=1 $(PYTHON) -m pytest tests/test_live_provider_routes.py -v --tb=short

eval-agent-openrouter:
	PORTFOLIO_AGENT_OPENROUTER=1 $(PYTHON) -m pytest tests/test_agent_dialogue_scenarios.py -k openrouter -qs

# Start the existing application using the prepared environment.
run:
	$(PYTHON) -m portfolio

# Generate uploadable examples only; never writes to the application database.
data:
	$(PYTHON) -m portfolio.synthetic

# Remove local application state and generated artifacts.
clean:
	rm -rf -- runtime output
