.DEFAULT_GOAL := help
CONTAINER ?= docker
# podman drops HEALTHCHECK unless it writes the docker image format.
IMAGE_FLAGS ?= $(if $(findstring podman,$(CONTAINER)),--format docker)
VERSION := $(shell sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
DIST ?= dist
BUILD ?= build
PYZ = $(DIST)/intellinetpdu-$(VERSION).pyz
BUNDLE = intellinetpdu-$(VERSION)-linux-systemd
.PHONY: help install test lint format check build zipapp systemd-tarball image verify-units tool-install release-prep clean

help:  ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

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

zipapp:  ## Build a single-file executable, dist/intellinetpdu-<version>.pyz
	rm -rf $(BUILD)/zipapp
	mkdir -p $(BUILD)/zipapp $(DIST)
	uv export --quiet --frozen --no-dev --no-emit-project -o $(BUILD)/requirements.txt
	uv pip install --quiet --target $(BUILD)/zipapp -r $(BUILD)/requirements.txt
	uv pip install --quiet --target $(BUILD)/zipapp --no-deps --reinstall-package intellinetpdu .
	cp src/intellinetpdu/__main__.py $(BUILD)/zipapp/__main__.py
	# Compiled modules cannot be loaded from a zip and would tie the file to one platform.
	find $(BUILD)/zipapp -name '*.so' -delete
	rm -rf $(BUILD)/zipapp/bin $(BUILD)/zipapp/.lock
	uv run python -m zipapp $(BUILD)/zipapp -o $(PYZ) -p '/usr/bin/env python3' -c

systemd-tarball: zipapp  ## Build the Linux systemd bundle in dist/
	rm -rf $(BUILD)/$(BUNDLE)
	mkdir -p $(BUILD)/$(BUNDLE)
	cp $(PYZ) LICENSE contrib/systemd/* $(BUILD)/$(BUNDLE)/
	# macOS tar would otherwise add a ._ file beside every file.
	COPYFILE_DISABLE=1 tar -C $(BUILD) --owner=0 --group=0 --numeric-owner -czf $(DIST)/$(BUNDLE).tar.gz $(BUNDLE)

image:  ## Build the container image (CONTAINER=podman works too)
	$(CONTAINER) build $(IMAGE_FLAGS) -t intellinetpdu:local .

verify-units:  ## Check the systemd units
	uv run pytest tests/test_systemd.py

tool-install:  ## Install the intellinetpdu command with uv tool
	uv tool install --force --reinstall .

release-prep:  ## Check, then bump the version: make release-prep BUMP=patch|minor|major
	@case "$(BUMP)" in patch|minor|major) ;; \
	  *) echo "usage: make release-prep BUMP=patch|minor|major" >&2; exit 1 ;; esac
	@test -z "$$(git status --porcelain --untracked-files=no)" || \
	  { echo "commit or stash your changes first" >&2; exit 1; }
	$(MAKE) check
	uv version --bump $(BUMP)
	@v=$$(uv version --short) && printf '%s\n' \
	  "" "Version is now $$v. Next:" \
	  "  git commit -am 'Release $$v'    # then get it merged into main" \
	  "  git tag v$$v                    # on the merged commit" \
	  "  git push origin v$$v            # publishes the release and the image"

clean:  ## Remove build output and caches
	rm -rf build dist .pytest_cache .ruff_cache
	find src tests -name __pycache__ -type d -exec rm -rf {} +
