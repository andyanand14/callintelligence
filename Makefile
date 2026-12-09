PY := $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python; fi)
UNIT_SUITES := $(wildcard tests/unit tests/security)
ALL_SUITES := $(wildcard tests/unit tests/security tests/integration)

PYABS := $(if $(filter /% python,$(PY)),$(PY),$(CURDIR)/$(PY))

.DEFAULT_GOAL := help
.PHONY: help install test test-integration test-all lint format run clean smoke eval check-models docker-build docker-run deploy-space public-check lock mutation clean-clone

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

install: ## Install the hashed lock, then the package with dev extras and pre-commit hooks
	$(PY) -m pip install --require-hashes -r requirements.lock
	$(PY) -m pip install --prefer-binary -e ".[dev]"
	@if [ -f .pre-commit-config.yaml ] && [ -e .git ]; then \
		git config --local core.hooksPath .git/hooks; \
		GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0= $(PY) -m pre_commit install; \
	else echo "not a git checkout (for example a downloaded ZIP), skipping pre-commit install"; fi

test: ## Unit and security tests
	$(PY) -m pytest $(UNIT_SUITES)

test-integration: ## Integration tests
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
	APP_VERSION=$$([ -e .git ] && scripts/version.sh 2>/dev/null || sed -n 's/^version = "\(.*\)"/v\1/p' pyproject.toml) \
	GIT_SHA=$$([ -e .git ] && scripts/version.sh --sha 2>/dev/null || echo unknown) $(PY) app.py

clean: ## Remove caches and build artefacts
	rm -rf BUILD_INFO .pytest_cache .ruff_cache .mypy_cache .coverage htmlcov build dist *.egg-info src/*.egg-info mutants
	find . -name __pycache__ -type d -not -path "./.venv/*" -prune -exec rm -rf {} +

M ?= M0
smoke: ## Live smoke checks (manual); URL=<url> M=M<n> (M6 = 7 journeys + isolation, M7 = public build); CAP=1 cap check; ANON=1 signed out
	$(PY) scripts/smoke.py --milestone $(M) $(if $(URL),--url $(URL)) $(if $(CAP),--cap-check) $(if $(ANON),--anonymous)

eval: ## Eval harness (manual, spends your API quota)
	$(PY) scripts/eval.py

check-models: ## One tiny call per provider with a key (manual, uses your key)
	$(PY) scripts/eval.py --check-models

docker-build: ## Build the image
	printf 'APP_VERSION=%s\nGIT_SHA=%s\n' "$$([ -e .git ] && scripts/version.sh 2>/dev/null || sed -n 's/^version = "\(.*\)"/v\1/p' pyproject.toml)" \
		"$$([ -e .git ] && scripts/version.sh --sha 2>/dev/null || echo unknown)" > BUILD_INFO
	docker build -t callintelligence:local .

docker-run: ## Run the image on :7860 (call records persist in the callintelligence-data volume)
	docker run --rm -p 7860:7860 -v callintelligence-data:/app/data $$( [ -f .env ] && echo --env-file .env ) callintelligence:local

deploy-space: ## Deploy to the HF Space (window rules apply); TAG=<tag> to roll back
	TAG="$(TAG)" scripts/deploy_space.sh

lock: ## Regenerate requirements.lock with hashes (needs network; no upgrades)
	$(PY) -m piptools compile --generate-hashes --no-emit-index-url --output-file=requirements.lock --pip-args='--prefer-binary' --strip-extras pyproject.toml

public-check: ## Scan for secrets, personal details, course text
	$(PY) scripts/public_check.py

# mutmut 3.7 rejects a package named `src` and reads pytest's removed Item._nodeid, so the run
# happens in a temp copy: `src` becomes `callint`, the config is repointed, a _nodeid shim is added.
# The repo is untouched. (Inline here: SPEC §21.3 lists no extra script for it.)
mutation: ## Mutation tests on src/security + qa_scoring.py in a scratch copy (slow, manual)
	@set -e; W=$$(mktemp -d); trap 'rm -rf "$$W"' EXIT; \
	PYA="$(PYABS)"; \
	cp -R src "$$W/callint"; cp -R tests "$$W/tests"; cp -R data "$$W/data"; cp -R scripts "$$W/scripts"; \
	cp pyproject.toml "$$W/"; mkdir -p "$$W/pt"; \
	find "$$W/callint" "$$W/tests" -name __pycache__ -prune -exec rm -rf {} +; \
	find "$$W/callint" "$$W/tests" -name '*.py' -exec perl -pi -e 's/\bsrc\./callint./g; s/\bfrom src import/from callint import/g; s/"src"/"callint"/g' {} +; \
	perl -pi -e 's|source_paths = \[.*\]|source_paths = ["callint/security/", "callint/agents/qa_scoring.py"]|; s|also_copy = \[.*\]|also_copy = ["callint/", "data/samples/", "scripts/"]|; s|^omit = .*||; s|^source = \["src"\]|source = ["callint"]|' "$$W/pyproject.toml"; \
	printf '\n\nimport os as _os\n\nimport pytest as _pt\n\n\n@_pt.hookimpl(tryfirst=True)\ndef pytest_configure(config):\n    from _pytest.nodes import Item\n\n    if not hasattr(Item, "_nodeid"):\n        Item._nodeid = property(lambda self: self.nodeid)\n    if config.option.basetemp is None:\n        config.option.basetemp = _os.path.join("%s", str(_os.getpid()))\n' "$$W/pt" >> "$$W/tests/conftest.py"; \
	cd "$$W" && PYTEST_ADDOPTS="-p no:cacheprovider" "$$PYA" -m mutmut run; "$$PYA" -m mutmut results | tee "$$W/results.txt" | tail -40; \
	echo "survived: $$(grep -c 'survived' "$$W/results.txt" || true)"

# REQ-DEP-02 / DEP-11: what a grader does. Clones the committed HEAD (not the working tree) into a
# temp dir, installs from the lock, runs every suite and builds the image. Needs network (pip, docker).
# Interpreter for the clean clone's venv: the project needs Python 3.11-3.12 (pyproject).
BOOT_PY ?= python3.11

clean-clone: ## Fresh clone of HEAD in a temp dir: make install, test-all, docker build (needs network; manual)
	@set -e; W=$$(mktemp -d); trap 'rm -rf "$$W"' EXIT; \
	git clone --no-local --quiet "$(CURDIR)" "$$W/clone"; \
	cd "$$W/clone" && $(BOOT_PY) -m venv .venv && $(MAKE) install && $(MAKE) test-all && docker build .
