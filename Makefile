.PHONY: up down logs reset status seed-pms seed-cdp seed

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

reset:
	docker compose down -v

status:
	docker compose ps

seed-pms:
	docker compose --profile tools run --build --rm seeder uv run python seed_pms.py

seed-cdp:
	docker compose --profile tools run --build --rm seeder uv run python seed_cdp.py

seed: seed-pms seed-cdp