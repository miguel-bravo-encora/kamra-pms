# AGENTS.md — Hospitality Lab

## Project Overview
`hospitality-lab` is a local, single-command Docker Compose lab that simulates a modern hospitality tech stack: a **Property Management System (PMS)** paired with a **Customer Data Platform (CDP)**, unified behind a reverse proxy, an event synchronization bridge, and **Model Context Protocol (MCP)** servers.

The lab is designed for demos, integration testing, and AI agent workflows. Both the PMS and CDP layers are **hot-swappable** via Docker Compose profiles.

---

## Core Architectural Principles

1. **Docker Compose Only:** Do not introduce Kubernetes, Helm, or external cloud dependencies. Everything must run locally via `docker compose` and `Makefile`.
2. **PMS is the Operational Source of Truth:** Rooms, rates, availability, bookings, and check-ins live in the active PMS. The CDP is strictly a behavioral and segmentation sink.
3. **API-Driven Sync & Seeding (Zero DB Coupling):**
   - Never write directly to MariaDB, Elasticsearch, or any provider's internal database.
   - `fixtures/seeder` and `services/sync-bridge` must communicate exclusively through each provider's HTTP/REST APIs.
4. **Provider-Agnostic Core:** `gateway`, `sync-bridge`, `pms-mcp`, `cdp-mcp`, and `fixtures/data` must remain decoupled from specific vendors. All vendor-specific logic belongs inside `providers/` or the respective `providers/` / `sources/` / `sinks/` adapter modules.
5. **Stateless-to-Disk Mocks:** `pms-mock` and `cdp-mock` must remain single-container, DB-less HTTP servers that hold state in memory (resetting cleanly on container restart) while serving route shapes based on Postman collections in `collections/`.

---

## Repository Structure

```text
hospitality-lab/
├── Makefile                  # Entrypoint: make up, make down, make seed, make reset
├── .env.example              # PMS_PROVIDER, CDP_PROVIDER, COMPOSE_PROFILES
├── compose.yml               # Core services + `include:` for all provider compose files
├── gateway/
│   └── Caddyfile             # Routes /pms/*, /cdp/*, /mcp/pms, /mcp/cdp, /ui/unomi
├── providers/
│   ├── pms/
│   │   ├── kamra/            # Profile: pms-kamra (Kamra + MariaDB + Redis)
│   │   └── pms-mock/         # Profile: pms-mock (DB-less in-memory Postman mock)
│   └── cdp/
│       ├── unomi/            # Profile: cdp-unomi (Unomi + Elasticsearch + Unomi UI)
│       └── cdp-mock/         # Profile: cdp-mock (DB-less in-memory Postman mock)
├── services/
│   ├── sync-bridge/          # Normalizes PMS events -> pushes to active CDP
│   └── mcp/
│       ├── pms-mcp/          # Stable hospitality MCP tools
│       └── cdp-mcp/          # Stable CDP MCP tools
└── fixtures/
    ├── data/                 # Canonical YAML: properties.yaml, guests.yaml, scenarios.yaml
    └── seeder/               # One-shot container that seeds the active stack via API
```

---

## Profile & Provider Conventions

- **Naming:** Every provider folder under `providers/pms/<name>` or `providers/cdp/<name>` must contain its own `compose.yml` defining a matching profile:
  - `pms-kamra`, `pms-mock`
  - `cdp-unomi`, `cdp-mock`
- **Matrix Support:** Any PMS profile must work with any CDP profile:
  ```bash
  COMPOSE_PROFILES=pms-kamra,cdp-unomi make up
  COMPOSE_PROFILES=pms-mock,cdp-unomi make up
  COMPOSE_PROFILES=pms-kamra,cdp-mock make up
  COMPOSE_PROFILES=pms-mock,cdp-mock make up
  ```
- **Adding a New Provider:**
  1. Create `providers/<pms|cdp>/<name>/compose.yml` with `profiles: [<type>-<name>]`.
  2. Add its `include:` entry to the root `compose.yml`.
  3. Implement the matching adapter in `services/sync-bridge/src/<sources|sinks>/` and `services/mcp/<pms|cdp>-mcp/src/providers/`.

---

## Data & Event Contracts

### Fixtures (`fixtures/data/*.yaml`)
- All fixture files use **YAML** (not JSON).
- Keep fixtures region-neutral and provider-agnostic (do not rely on Kamra's default India-specific seed data).
- `scenarios.yaml` models end-to-end guest lifecycle arcs:
  - `search_availability` -> `view_room_type` -> `abandon_checkout`
  - `booking_confirmed` (triggers anonymous-to-known identity stitching in CDP)
  - `guest_checked_in` -> `folio_charge_added` -> `guest_checked_out`
  - `feedback_submitted` (triggers Service Recovery segment on low NPS)

### MCP Tool Stability
- `pms-mcp` exposes stable, vendor-neutral tools (e.g., `search_rooms`, `get_availability`, `create_booking`, `check_in_guest`, `check_out_guest`).
- `cdp-mcp` exposes stable, vendor-neutral tools (e.g., `get_profile`, `list_segments`, `track_event`, `merge_identity`).
- Changing `PMS_PROVIDER` or `CDP_PROVIDER` must never change the MCP tool names or input/output schemas.

---

## Coding & Operational Guidelines

- **Python Services (`sync-bridge`, `mcp/*`, `seeder`):** Prefer `uv` for dependency management, FastAPI/FastMCP for HTTP and MCP servers, and `httpx` for async API calls.
- **Gateway Routing:** Expose all external endpoints through `gateway/Caddyfile` rather than binding unnecessary host ports on internal provider containers.
- **Git Hygiene:**
  - Keep `.gitkeep` in empty structural directories.
  - Do not commit large raw Postman exports placed in `providers/**/collections/` (ignored via `.gitignore`).
  - Never commit `.env` with local secrets; update `.env.example` whenever new environment variables are introduced.