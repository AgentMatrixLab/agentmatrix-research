PYTHON ?= python
VALIDATION_CONFIG ?= configs/validation_gates.yaml

# Keep factor validation as the default goal so `make FACTOR=...` still
# validates a factor now that `install` is a regular target.
.DEFAULT_GOAL := validate

.PHONY: install
install:
	$(PYTHON) -m pip install -r requirements-factor-lab.txt -r requirements-dev.txt

.PHONY: validate
validate:
	$(if $(FACTOR),,$(error FACTOR is required: make validate FACTOR=turnover_20d))
	$(PYTHON) -m research_core.factor_lab.cli validate --factor "$(FACTOR)" --config "$(VALIDATION_CONFIG)"

# Same directories as the "Run unit tests [Layer 1: Formula]" CI step
# (.github/workflows/factor-validation.yml), so local runs and CI cover
# identical test paths.
.PHONY: test
test:
	$(PYTHON) -m pytest research_core/factor_lab/ tests/ -q
