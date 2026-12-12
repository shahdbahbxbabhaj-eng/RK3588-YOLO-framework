PY ?= python
export PYTHONPATH := $(CURDIR)

.PHONY: help test gate lint fmt doctor cli board-list clean license stage sample

help:
	@echo "make test     - unit + simulation tests (no hardware)"
	@echo "make gate     - closed-loop gates only"
	@echo "make lint     - ruff + import smoke"
	@echo "make fmt      - ruff format"
	@echo "make doctor   - environment self-check"
	@echo "make license  - refresh LICENSE-AGPL from gnu.org"
	@echo "make stage    - build dist/releases (ONNX / checkpoint / sample dataset)"
	@echo "make clean    - remove caches and build artefacts"

test:
	$(PY) -m pytest -m "not board" -q

gate:
	$(PY) -m pytest tests/test_sim.py -q

lint:
	$(PY) -m ruff check rkaim tests
	$(PY) -c "import rkaim, rkaim.cli, rkaim.model, rkaim.protocol; print('import ok')"

fmt:
	$(PY) -m ruff format rkaim tests

doctor:
	$(PY) -m rkaim doctor

license:
	$(PY) scripts/fetch_license.py

stage:
	$(PY) scripts/stage_releases.py

clean:
	rm -rf .pytest_cache .ruff_cache build dist *.egg-info
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
