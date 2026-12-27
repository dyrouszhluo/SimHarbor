PYTHON ?= python3
RUFF ?= uvx ruff@0.17.8
SCRIPTS := harbor scripts/sandbox scripts/package-sandbox scripts/cloud scripts/smoke-cloud scripts/motion-spec scripts/motion-live scripts/compare-agents scripts/compare-cache scripts/contracts scripts/check-touchrig scripts/smoke-ios \
           scripts/cutleaf scripts/lab scripts/smoke-android-touchrig scripts/smoke-harmony-watch scripts/smoke-workspace scripts/android-offline examples/Cutleaf/tools/seed-ios \
           examples/Cutleaf/tools/replay-task examples/Cutleaf/tools/debug-ios \
           examples/Cutleaf/tools/extra-android examples/Cutleaf/tools/record-edit \
           examples/Cutleaf/tools/roundtrip-ios scripts/mobile-test scripts/smoke-notifications scripts/storekit-test \
           scripts/stress-watch scripts/system-motion scripts/motion-demo

.PHONY: test contracts lint format smoke

test:
	$(PYTHON) scripts/motion-spec --check
	$(PYTHON) scripts/check-touchrig
	$(PYTHON) -m unittest discover -q
	$(PYTHON) scripts/contracts --check
	@set -e; for file in scripts/setup-bazelisk scripts/isolated scripts/android-setup scripts/android-smoke scripts/setup-media; do sh -n "$$file"; done
	@if command -v node >/dev/null; then \
	  set -e; node --check examples/Cutleaf/tools/coast.cjs; for file in simharbor/web/*.js; do node --input-type=module --check < "$$file"; done; \
	  if node -e 'process.exit(Number(process.versions.node.split(".")[0]) < 18 ? 1 : 0)'; then node --test tests/node-client.mjs tests/motion-timing.mjs; fi; \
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
