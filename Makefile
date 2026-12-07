# Development shortcuts. Production use is `docker compose up -d` (see README).
DEV_DB_URL ?= postgresql+psycopg://carney:carney@localhost:5433/carney
export CARNEY_DATABASE__URL ?= $(DEV_DB_URL)

.PHONY: help install dev-db dev-db-stop migrate api worker web test lint format check gen-api build-ui docker

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

install: ## Install Python and web dependencies
	uv sync
	cd web && npm ci

dev-db: ## Start the development PostgreSQL on localhost:5433
	docker compose -f docker-compose.dev.yml up -d --wait

dev-db-stop: ## Stop the development PostgreSQL
	docker compose -f docker-compose.dev.yml down

migrate: ## Apply database migrations to the dev database
	uv run carney db upgrade

api: ## Run the API server with auto-reload (port 8000)
	uv run carney serve --reload

worker: ## Run the background worker
	uv run carney worker

web: ## Run the UI dev server (port 5173, proxies /api to port 8000)
	cd web && npm run dev

test: ## Run the Python test suite with coverage
	uv run pytest --cov --cov-report=term

lint: ## Lint Python and web code
	uv run ruff check src tests
	uv run ruff format --check src tests
	cd web && npm run lint && npm run check

format: ## Format Python and web code
	uv run ruff format src tests
	uv run ruff check --fix src tests
	cd web && npm run format

gen-api: ## Regenerate the UI's TypeScript API types from the backend
	cd web && npm run gen:api

build-ui: ## Build the static UI into web/build (served by `carney serve`)
	cd web && npm run build

docker: ## Build the Docker image
	docker compose build
