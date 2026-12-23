.DEFAULT_GOAL := help
.PHONY: help install test lint format check build zipapp tool-install clean

help:  ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-13s %s\n", $$1, $$2}'

install:  ## Create the virtualenv and install dependencies
	uv sync

test:  ## Run the tests (fake PDU only)
	uv run pytest

lint:  ## Check code with ruff
	uv run ruff check

format:  ## Format code and apply safe lint fixes
	uv run ruff check --fix
	uv run ruff format

check:  ## Lint, verify formatting and test, without changing files
	uv run ruff check
	uv run ruff format --check
	uv run pytest

build:  ## Build the wheel and source distribution
	uv build

zipapp:  ## Build a single-file executable at dist/intellinetpdu.pyz
	rm -rf build/zipapp
	mkdir -p build/zipapp dist
	uv export --quiet --frozen --no-dev --no-emit-project -o build/requirements.txt
	uv pip install --quiet --target build/zipapp -r build/requirements.txt
	uv pip install --quiet --target build/zipapp --no-deps --reinstall-package intellinetpdu .
	cp src/intellinetpdu/__main__.py build/zipapp/__main__.py
	# Compiled modules cannot be loaded from a zip and would tie the file to one platform.
	find build/zipapp -name '*.so' -delete
	rm -rf build/zipapp/bin build/zipapp/.lock
	uv run python -m zipapp build/zipapp -o dist/intellinetpdu.pyz -p '/usr/bin/env python3' -c

tool-install:  ## Install the intellinetpdu command with uv tool
	uv tool install --force --reinstall .

clean:  ## Remove build output and caches
	rm -rf build dist .pytest_cache .ruff_cache
	find src tests -name __pycache__ -type d -exec rm -rf {} +
