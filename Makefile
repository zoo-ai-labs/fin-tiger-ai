PYTHON ?= python3
ARGS ?=
.PHONY: help check install-backend install-frontend backend frontend dev etl test test-backend test-frontend build-frontend eval repeat
help:
	@$(PYTHON) scripts/dev.py --help
check install-backend install-frontend backend frontend dev etl test test-backend test-frontend build-frontend eval repeat:
	@$(PYTHON) scripts/dev.py $@ $(ARGS)
