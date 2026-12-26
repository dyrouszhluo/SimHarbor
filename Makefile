PYTHON ?= python3
RUFF ?= uvx ruff@0.17.8
SCRIPTS := harbor scripts/compare-agents scripts/compare-cache scripts/contracts scripts/smoke-ios

.PHONY: test contracts lint format smoke

test:
	$(PYTHON) -m unittest discover -q
	$(PYTHON) scripts/contracts --check
	@set -e; for file in scripts/setup-bazelisk scripts/isolated; do sh -n "$$file"; done
	@if command -v node >/dev/null; then \
	  set -e; for file in simharbor/web/*.js; do node --input-type=module --check < "$$file"; done; \
	  if node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 18 ? 1 : 0)'; then node --test tests/node-client.mjs; fi; \
	fi

contracts:
	$(PYTHON) scripts/contracts

lint:
	$(RUFF) check . $(SCRIPTS)
	$(RUFF) format --check . $(SCRIPTS)

format:
	$(RUFF) check --fix . $(SCRIPTS)
	$(RUFF) format . $(SCRIPTS)

smoke:
	$(PYTHON) scripts/smoke-ios
