PY := $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python; fi)
UNIT_SUITES := $(wildcard tests/unit tests/security)
ALL_SUITES := $(wildcard tests/unit tests/security tests/integration)

.DEFAULT_GOAL := help
.PHONY: help install test test-integration test-all lint format run clean smoke eval check-models docker-build docker-run deploy-space public-check lock

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

install: ## Install the hashed lock, then the package with dev extras and pre-commit hooks
	$(PY) -m pip install --require-hashes -r requirements.lock
	$(PY) -m pip install --prefer-binary -e ".[dev]"
	@if [ -f .pre-commit-config.yaml ]; then \
		git config --local core.hooksPath .git/hooks; \
		GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0= $(PY) -m pre_commit install; \
	else echo "no .pre-commit-config.yaml yet, skipping pre-commit install"; fi

test: ## Unit and security tests
	$(PY) -m pytest $(UNIT_SUITES)

test-integration: ## Integration tests (if the suite exists)
	@if [ -d tests/integration ]; then $(PY) -m pytest tests/integration; else echo "no integration suite yet"; fi

test-all: ## All suites with coverage (fails under 90%)
	$(PY) -m pytest $(ALL_SUITES) --cov=src --cov-branch --cov-report=term-missing --cov-fail-under=90

lint: ## Ruff check and format check
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format: ## Auto-format and fix
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

run: ## Run the app on http://localhost:7860
	@rm -f BUILD_INFO  # a stale file from docker-build would win over the env vars below
	APP_VERSION=$$(scripts/version.sh) GIT_SHA=$$(scripts/version.sh --sha) $(PY) app.py

clean: ## Remove caches and build artefacts
	rm -rf BUILD_INFO .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov build dist *.egg-info src/*.egg-info mutants
	find . -name __pycache__ -type d -not -path "./.venv/*" -prune -exec rm -rf {} +

M ?= M0
smoke: ## Live smoke checks (manual); URL=<url> M=M<n>
	$(PY) scripts/smoke.py --milestone $(M) $(if $(URL),--url $(URL))

eval: ## Eval harness (manual)
	@echo "not yet, arrives at M4"

check-models: ## One tiny call per provider (manual)
	@echo "not yet, arrives at M4"

docker-build: ## Build the image
	printf 'APP_VERSION=%s\nGIT_SHA=%s\n' "$$(scripts/version.sh)" "$$(scripts/version.sh --sha)" > BUILD_INFO
	docker build -t callintelligence:local .

docker-run: ## Run the image on :7860
	docker run --rm -p 7860:7860 $$( [ -f .env ] && echo --env-file .env ) callintelligence:local

deploy-space: ## Deploy to the HF Space (window rules apply); TAG=<tag> to roll back
	TAG="$(TAG)" scripts/deploy_space.sh

lock: ## Regenerate requirements.lock with hashes (needs network; no upgrades)
	$(PY) -m piptools compile --generate-hashes --no-emit-index-url --output-file=requirements.lock --pip-args='--prefer-binary' --strip-extras pyproject.toml

public-check: ## Scan for secrets, personal details, course text
	$(PY) scripts/public_check.py
