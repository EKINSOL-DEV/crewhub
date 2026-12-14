# crewhub-loops: dev and gate without Docker; compose is for the stack.
SHELL := /bin/bash
API_DIR := services/api
WEB_DIR := apps/web
UV ?= uv
# every folder an agent works in lies under CHL_AGENT_HOME and the server has no built-in home (CL-446): a dev run uses your own home unless you set it
export CHL_AGENT_HOME ?= $(HOME)
COMPOSE_DEV := docker compose -f compose.yaml -f compose.dev.yaml

DEV_TARGETS := dev dev-api dev-web setup-code
.PHONY: help install $(DEV_TARGETS) dev-owner check up down logs

help:
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install: ## Install api (uv) and web (npm) dependencies
	cd $(API_DIR) && $(UV) sync --extra dev
	cd $(WEB_DIR) && npm ci --ignore-scripts

# Scope these defaults to native development. The API runs from services/api.
$(DEV_TARGETS): export CHL_STATE_DIR ?= $(CURDIR)/.dev/state
$(DEV_TARGETS): export CHL_UPLOADS_DIR ?= $(CURDIR)/.dev/uploads
$(DEV_TARGETS): export CHL_SOCKET_PATH ?= $(CURDIR)/.dev/s/api
$(DEV_TARGETS): export CHL_CONFIG_DIR ?= $(CURDIR)/config/generic
$(DEV_TARGETS): export CHL_API_PORT ?= $(if $(CHL_PORT),$(CHL_PORT),8000)
$(DEV_TARGETS): export CHL_WEB_PORT ?= 5173
$(DEV_TARGETS): export CHL_PUBLIC_URL ?= http://127.0.0.1:$(CHL_WEB_PORT)
$(DEV_TARGETS): export CHL_ALLOWED_ORIGINS ?= http://127.0.0.1:$(CHL_WEB_PORT)
# macOS refuses the image worker's OS memory limit. Use its existing RSS watchdog
# so images can be uploaded safely, as in the desktop and service launchers.
$(DEV_TARGETS): export CHL_DECODE_WATCHDOG ?= $(if $(filter Darwin,$(shell uname -s)),1,0)

$(DEV_TARGETS): dev-owner
dev-owner:
	@test -n "$$CHL_OWNER_USER_ID" || { echo 'Set CHL_OWNER_USER_ID to the first admin account ID.' >&2; exit 1; }

setup-code: ## Print a one-time code for the first admin account
	@cd $(API_DIR) && $(UV) run crewhub-setup-token

dev: ## Start api (127.0.0.1:8000) and web (127.0.0.1:5173) together
	@$(MAKE) -j2 dev-web dev-api

dev-api: ## Start the API
	cd $(API_DIR) && CHL_HOST=127.0.0.1 CHL_PORT="$$CHL_API_PORT" $(UV) run python -m crewhub_loops.serve

dev-web: ## Start the Vite dev server (proxies /api to CHL_API_PORT, default 8000)
	cd $(WEB_DIR) && npm run dev -- --strictPort

check: ## The merge gate (scripts/check.sh, all steps of the auto scope)
	./scripts/check.sh

up: ## Build and start the compose stack (web on 127.0.0.1:8091)
	mkdir -p run
	$(COMPOSE_DEV) up -d --build

down: ## Stop the compose stack
	$(COMPOSE_DEV) down

logs: ## Follow the compose logs
	$(COMPOSE_DEV) logs -f
