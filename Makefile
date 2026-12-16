.PHONY: up down migrate revision seed golden eval test shell ui

ui:
	cd ui && npm install --no-fund --no-audit && npm run build

up:
	mkdir -p raw_store
	docker compose up -d --build

down:
	docker compose down

migrate:
	docker compose exec api alembic upgrade head

revision:
	docker compose exec api alembic revision --autogenerate -m "$(m)"

seed:
	docker compose exec api python -m scripts.seed

golden:
	docker compose exec api python -m scripts.load_golden_cases

eval:
	docker compose exec api python -m evals.run extract --model reference --prompt-version 0 --replay golden

test:
	docker compose exec api pytest -q

shell:
	docker compose exec api python
