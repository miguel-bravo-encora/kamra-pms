.PHONY: up down logs reset status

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