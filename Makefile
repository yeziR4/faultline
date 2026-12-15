# Faultline: every number in the README comes from these targets.
#
#   make setup hydradb-up data      once
#   make eval                       facts -> graph -> vectors -> retrieval -> answers -> scores, on the test split (hours from scratch)
#   make score                      recompute every table from the committed per-question results (seconds, no services)
#   make demo                       the local app on http://localhost:8000
#
PY ?= .venv/bin/python
ifeq ($(OS),Windows_NT)
PY := .venv/Scripts/python.exe
endif
SPLIT ?= test

.PHONY: setup hydradb-up hydradb-down data facts graph vectors retrieve answers score eval tune site demo test

setup:
	python -m venv .venv
	$(PY) -m pip install -r requirements.txt

hydradb-up:
	mkdir -p .hydradb
	test -f .hydradb/auth-token || printf '%s\n' 'local-development-token-32-bytes' > .hydradb/auth-token
	docker volume create faultline-hydradb
	docker run -d --name hydradb -u 0 -p 127.0.0.1:7687:7687 -p 127.0.0.1:9090:9090 \
	  -v faultline-hydradb:/data -v "$(CURDIR)/.hydradb/auth-token:/run/secrets/auth-token:ro" \
	  -e CLOUD_PROVIDER=local -e LOCAL_PATH=/data -e GRAPH_NAMESPACE=default -e GRAPH_ID=default \
	  -e GRAPH_CELL_ID=cell-0 -e GRAPH_CELLS=cell-0 -e GRAPH_NODE_ID=node-0 \
	  -e GRAPH_ADVERTISED_BOLT_ADDR=127.0.0.1:7687 -e GRAPH_BOLT_NODE_ADDRESSES=node-0=127.0.0.1:7687 \
	  -e GRAPH_AUTH_TOKEN_FILE=/run/secrets/auth-token -e GRAPH_ALLOW_PLAINTEXT=true \
	  -e GRAPH_USAGE_REPORT_ENABLED=false ghcr.io/hydra-db/hydradb:0.5.0
	until curl -fsS http://127.0.0.1:9090/readyz >/dev/null; do sleep 2; done; echo HydraDB ready

hydradb-down:
	docker rm -f hydradb

data:  ## SWE-bench Lite (dev, test), the tuning split, and clones of the 18 projects
	$(PY) fetch_data.py
	./clone_all.sh
	./clone_dev.sh

facts:  ## SelfGraph parses and resolves every benchmark commit (the slow step: about 3 hours on a laptop)
	$(PY) -m faultline.build_facts --split test

graph:  ## one versioned graph per project, written to HydraDB
	$(PY) -m faultline.load_graph --split test

vectors:  ## the baseline's embeddings
	$(PY) -m faultline.vector --split $(SPLIT)

retrieve:
	$(PY) -m faultline.evaluate graph --split $(SPLIT) --refresh
	$(PY) -m faultline.evaluate graph_stale --split $(SPLIT) --refresh
	$(PY) -m faultline.evaluate vector --split $(SPLIT)
	$(PY) -m faultline.evaluate faultline --split $(SPLIT)

answers:  ## replays cached model replies; set FAULTLINE_LLM_* to ask a model for the ones not cached
	$(PY) -m faultline.answers_run --split $(SPLIT) $(if $(FAULTLINE_LLM_API_KEY)$(GROQ_API_KEY),,--cache-only)

score:
	$(PY) -m faultline.evaluate score --split $(SPLIT)
	$(PY) -m faultline.answers_run --split $(SPLIT) --score
	$(PY) -m faultline.report --split $(SPLIT)

eval: facts graph vectors retrieve answers score

tune:  ## how config.json was chosen: the graph retriever's weights, on the tuning split only (never the test split)
	$(PY) -m faultline.build_facts --split tune
	$(PY) -m faultline.load_graph --split tune
	$(PY) -m faultline.evaluate graph --split tune --refresh
	$(PY) tune.py search 250

site:
	$(PY) -m faultline.site_build --split $(SPLIT)

demo:
	$(PY) -m faultline.app

test:
	$(PY) -m pytest -q tests
