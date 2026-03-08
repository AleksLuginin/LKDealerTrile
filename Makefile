SHELL := /bin/bash

.PHONY: dev dev-backend dev-frontend

dev:
	@bash scripts/dev-auto-restart.sh

dev-backend:
	@cd backend && source .venv/bin/activate && uvicorn app.main:app --reload --port 8003 --env-file .env

dev-frontend:
	@cd frontend && npm run dev
