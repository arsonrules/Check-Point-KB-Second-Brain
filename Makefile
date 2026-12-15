SHELL := /bin/bash
# .env is read as data (values may hold spaces and inline "# comments"); never `include`/`source` it.
GET = $(shell sed -n -E "s/^$(1)=//p" .env 2>/dev/null | head -1 | sed -E 's/[[:space:]]+\#.*$$//; s/[[:space:]]+$$//')
MCP_TOKEN = $(call GET,MCP_TOKEN)
SK_DATA_DIR = $(call GET,SK_DATA_DIR)
PORT = $(or $(call GET,SK_PORT),8765)

.PHONY: init up down logs status reindex smoke hermes hermes-install test llm-test fetch-venv login doctor sync failures
init:  ## create .env (token, uid, outbox) if missing
	@test -f .env || { cp .env.example .env; \
	  sed -i.bak "s|^MCP_TOKEN=.*|MCP_TOKEN=$$(openssl rand -hex 24)|; s|^SK_UID=.*|SK_UID=$$(id -u)|; s|^SK_GID=.*|SK_GID=$$(id -g)|; s|^OUTBOX_DIR=.*|OUTBOX_DIR=$$HOME/.chkp-sk/outbox|" .env && rm -f .env.bak; \
	  chmod 600 .env; echo "created .env - set SK_DATA_DIR to your SK folder"; }
	@g() { sed -n -E "s/^$$1=//p" .env | head -1 | sed -E 's/[[:space:]]+\#.*$$//; s/[[:space:]]+$$//'; }; \
	  O="$$(g OUTBOX_DIR)"; I="$$(g INDEX_DIR)"; D="$$(g SK_DATA_DIR)"; \
	  case "$$O" in ""|*" "*) echo "ERROR: OUTBOX_DIR must be set and contain no spaces"; exit 1;; esac; \
	  mkdir -p "$$O" "$${I:-./index}" "$${D:-./data}"
up: init
	docker compose up -d --build
down:
	docker compose down
logs:
	docker compose logs -f --tail=100 sk-api
status:
	@curl -s localhost:$(PORT)/health; echo
reindex:
	@curl -s -XPOST -H "Authorization: Bearer $(MCP_TOKEN)" localhost:$(PORT)/reindex; echo
sync:  ## run the Hermes-side sync by hand: make sync ARGS="--dry-run" | ARGS="--limit 200" (sample) | (no ARGS = full)
	bash hermes/scripts/cpsk_weekly.sh $(ARGS)
failures:  ## open download failures grouped by kind
	@curl -s -H "Authorization: Bearer $(MCP_TOKEN)" localhost:$(PORT)/status; echo
smoke:
	python3 tests/smoke.py
test:
	python3 -I tests/test_sync.py
	python3 -I tests/test_summarize.py
	python3 -I tests/test_indexer.py
	python3 -I tests/test_meta.py
	.venv-hermes/bin/python tests/test_fetch_mcp.py
llm-test:  ## needs LLM_* in .env: real summary + ask round trip
	python3 tests/llm_test.py
hermes:  ## print the Hermes MCP snippet with your token
	@sed "s|<MCP_TOKEN>|$(MCP_TOKEN)|; s|<SK_PORT>|$(PORT)|; s|<REPO>|$(CURDIR)|g; s|<SK_DATA_DIR>|$$(cd "$(SK_DATA_DIR)" && pwd)|" hermes/config.snippet.yaml
hermes-install:  ## preview (default) or `make hermes-install ARGS="--apply --deliver discord:<chat_id>"` the Hermes setup
	.venv-hermes/bin/python hermes/install.py $(ARGS)
doctor:  ## check every moving part; prints the fix for each problem
	python3 -I tools/doctor.py $(ARGS)
fetch-venv:  ## python env for the Hermes-side fetch scripts + chkp_sk_fetch MCP (python3.12 recommended)
	$$(command -v python3.12 || echo python3) -m venv .venv-hermes && .venv-hermes/bin/pip install -q -r hermes/requirements.txt
login:  ## open the browser window YOU log in to (for login-walled SKs)
	bash hermes/scripts/sk_login.sh
