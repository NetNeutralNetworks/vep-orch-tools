# The VEP fleet console. "make" lists what there is.
#
# Production runs from /opt/ncubed/servers/vep-console/app, a link to this folder
# that "make configure" creates, with env/ and volumes/ next to it.
SHELL := /bin/bash
.DEFAULT_GOAL := help
export VEP_CONSOLE_HOME ?= /opt/ncubed/servers/vep-console
APP := $(VEP_CONSOLE_HOME)/app
PROD := cd $(APP) && docker compose
DEV := docker compose -f compose.dev.yml
TEST := $(DEV) run --rm --no-deps -e VEP_CONSOLE_DATABASE_URI=sqlite:// -e REDIS_PASSWORD=
GUARD_UNIT := /etc/systemd/system/vep-console-wg-guard.service

.PHONY: help configure deploy up status logs firewall stop configured dev dev-down test

help: ## This list
	@awk -F':.*## ' '/^[a-z-]+:.*## /{printf "  make %-10s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ----- production (on the orchestration server) -----
configure: ## Link this folder to $(APP), create env/ and volumes/, ask for the settings
	@deploy/deploy.sh --configure-only

deploy: ## configure, close wg0 to the web ports, then build and start
	@deploy/deploy.sh

up: configured ## Build and start from the app dir (also after a git pull)
	$(PROD) up -d --build --remove-orphans
	@$(PROD) ps -a

status: configured ## The containers, and whether wg0 is closed to the web ports
	@$(PROD) ps -a
	@ports="$$(sed -n 's/^Environment="\{0,1\}WEB_PORTS=\([0-9 ]*\)"\{0,1\}$$/\1/p' $(GUARD_UNIT) 2>/dev/null)"; \
	  if sudo env WEB_PORTS="$${ports:-80 443}" deploy/wg-guard.sh check; \
	  then echo "wg0: web ports closed"; else echo "wg0: NOT closed, run: make deploy"; fi

logs: configured ## Follow the logs
	$(PROD) logs -f --tail=100

firewall: ## Re-apply the rules that close the web ports on wg0
	@if [ -f $(GUARD_UNIT) ]; then sudo systemctl restart vep-console-wg-guard && echo "rules applied"; \
	  else echo "Not installed yet: make deploy installs it"; exit 1; fi

stop: configured ## Stop the production console (data is kept)
	$(PROD) stop

configured:
	@test -e $(APP)/compose.yml && test -e $(VEP_CONSOLE_HOME)/env/.env \
	  || { echo "Not configured yet: run make configure"; exit 1; }

# ----- development -----
dev: ## Local stack with stand-in VEPs on http://localhost:5050
	$(DEV) up --build

dev-down: ## Remove the local stack and its data
	$(DEV) down -v

test: ## Tests (both sign-in set-ups) and lint
	$(TEST) vep-console sh -c "python -m pytest -q -p no:cacheprovider && ruff check --no-cache ."
	$(TEST) -e VEP_CONSOLE_TEST_OIDC=1 vep-console python -m pytest -q -p no:cacheprovider
