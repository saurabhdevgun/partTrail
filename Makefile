.PHONY: setup db models migrate api web test test-backend test-frontend e2e lint

setup:            ## Install backend and frontend dependencies
	cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
	cd frontend && npm install

db:               ## Start local Postgres (needs Docker)
	docker compose up -d db

models:           ## Download the question filter's local model (about 90 MB, once)
	cd backend && .venv/bin/python -m app.cli download-model --to ../.models/minilm

migrate:          ## Update the platform database, the template and every company database
	cd backend && .venv/bin/python -m app.cli migrate

api:              ## Run the API on http://localhost:8000
	cd backend && .venv/bin/uvicorn app.main:create_app --factory --reload --no-access-log

web:              ## Run the web app on http://localhost:5173
	cd frontend && npm run dev

lint:
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
	cd frontend && npm run typecheck

test: test-backend test-frontend

test-backend:
	cd backend && .venv/bin/pytest --cov

test-frontend:
	cd frontend && npm test && npm run test:scripts

e2e:
	cd frontend && npm run build && npx playwright install chromium && npm run e2e
