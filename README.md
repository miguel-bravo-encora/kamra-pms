# Hospitality Lab

## Run locally

The lab runs with Docker Compose. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (including the Compose plugin), Git, and `make`.

Clone the repository and initialize the Kamra submodule:

```bash
git clone git@github.coforge:EncoraSparkProgram/hospitality-lab.git
cd hospitality-lab
git submodule update --init --recursive
```

Create your local environment file and set unique passwords:

```bash
cp .env.example .env
```

Edit `.env` and replace `KAMRA_ADMIN_PASSWORD` and `KAMRA_DB_PASSWORD` with values for your local instance. `.env` is ignored by Git and should not be committed.

Start the stack:

```bash
make up
```

The first startup builds Kamra and initializes its site, and Unomi waits for Elasticsearch, so it can take a few minutes. Follow startup with `make logs` and check service state with `make status`.

Open the site at [http://pms.localhost:8080/kamra](http://pms.localhost:8080/kamra) and sign in as `Administrator` using the `KAMRA_ADMIN_PASSWORD` value from `.env`. The API ping endpoint is available at `http://pms.localhost:8080/api/method/ping`.

Frappe selects the site from the HTTP `Host` header and uses root-relative paths for its assets and APIs. The gateway therefore serves Kamra at the `pms.localhost` host without stripping a `/pms` path prefix. If you change `LAB_PORT` in `.env`, use that port instead of `8080`.

The Unomi dashboard is at [http://cdp.localhost:8080/ui/unomi/](http://cdp.localhost:8080/ui/unomi/). Its API is available at [http://cdp.localhost:8080/cdp/cxs/segments](http://cdp.localhost:8080/cdp/cxs/segments), for example:

```bash
curl -u karaf:karaf http://cdp.localhost:8080/cdp/cxs/segments
```

The local Unomi image defaults to `karaf` / `karaf`. Enter different existing Unomi Basic Auth credentials in the dashboard if needed. `UNOMI_USER` and `UNOMI_PASSWORD` configure the readiness check; changing them does not create or change an account in Unomi. These endpoints use unencrypted HTTP and default credentials, so use them only on a trusted local network.

### Microcks mock hub

The shared Microcks hub UI is available at [http://mocks.localhost:8080](http://mocks.localhost:8080) whenever either mock profile is enabled. To see the complete starter catalog alongside live Kamra and Unomi, start the full profile combination:

```bash
COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock make up
```

In the Microcks UI, browse **APIs & Services** to inspect the imported OPERA OHIP, Mews Connector, RudderStack/Segment, and Amperity examples. The catalog is also available at [http://mocks.localhost:8080/api/services](http://mocks.localhost:8080/api/services). Facades proxy vendor API requests to Microcks when no live translator applies or the corresponding upstream is unavailable; the caller-facing vendor URLs do not include Microcks' `/rest/{service}/{version}` prefix.

To add examples, put reviewed `*.default.openapi.yaml` specs (tagged with `x-lab-vendor`) or optional `*.default.postman_collection.json` overlays in the provider's `specs/` directory. They are imported at facade startup; after editing or adding files to a running stack, call `POST /_lab/reload` on that provider's vendor hostname.

Seed the configured PMS and CDP baselines independently, or run both in order:

```bash
make seed-pms
make seed-cdp
make seed
```

Both seeders use provider HTTP APIs, never provider databases, and can be re-run safely.
Each run appends progress and errors to `logs/seeder/seed_pms.log` or
`logs/seeder/seed_cdp.log` as well as printing them to the terminal. Logs can
contain fixture identifiers and provider error details; keep them private.
For local runs outside Docker, `SEEDER_LOG_DIR` overrides `logs/seeder`.

To run Unomi without Kamra, use `COMPOSE_PROFILES=cdp-unomi make up`. To run both, use `COMPOSE_PROFILES=pms-kamra,cdp-unomi make up`. If Elasticsearch 9.0.3 is already in Podman's image store but unavailable to Docker, import it without downloading it again:

```bash
podman save docker.elastic.co/elasticsearch/elasticsearch:9.0.3 | docker load
```

Stop the services while retaining their data:

```bash
make down
```

To remove the services and their named volumes, including the database and site data, run:

```bash
make reset
```

This permanently deletes the local lab data.

## About the project

Hospitality Lab is a local environment for demos, integration testing, and AI-agent workflows across a hospitality technology stack. It brings together a Property Management System (PMS), a Customer Data Platform (CDP), a reverse-proxy gateway, an event synchronization bridge, and Model Context Protocol (MCP) servers using Docker Compose.

The PMS is the operational source of truth for rooms, rates, availability, bookings, and guest check-ins. The CDP receives behavioral events and supports profiles and segmentation. Provider profiles are intended to make PMS and CDP implementations replaceable without changing the stable, vendor-neutral interfaces exposed by the lab's core services.

The root Compose stack includes Kamra, Unomi, the Caddy gateway, and optional vendor-scoped facades backed by the shared Microcks hub. Kamra runs with MariaDB and Valkey; Unomi runs with Elasticsearch. Provider APIs, the Microcks UI, and the facades are exposed through the gateway, while internal services do not bind host ports directly.

## Repository layout

- `compose.yml` and `Makefile` — local Compose entry point and common lifecycle commands.
- `gateway/` — Caddy routing for externally accessible services.
- `providers/pms/` and `providers/cdp/` — provider-specific Compose definitions and configuration.
- `services/sync-bridge/` — adapters for normalizing PMS events and delivering them to a CDP.
- `services/mcp/` — vendor-neutral PMS and CDP MCP tools backed by provider adapters.
- `fixtures/data/` — canonical YAML for properties, guests, and guest-lifecycle scenarios.
- `fixtures/seeder/` — API-driven fixture seeding; provider databases are not written directly.

## Design principles

- **Local-first:** Run the stack with Docker Compose and the Makefile; no Kubernetes or cloud services are required.
- **Provider-agnostic core:** Vendor-specific behavior belongs in provider adapters, while gateway, synchronization, fixtures, and MCP contracts remain stable across providers.
- **API-only integration and seeding:** Services communicate with providers through HTTP/REST APIs rather than accessing provider databases directly.
- **Replaceable providers:** PMS and CDP implementations use matching Compose profiles so supported combinations can be selected independently.
- **Live-first mocks:** Vendor-scoped PMS and CDP facades translate supported requests to Kamra or Unomi and use Microcks examples for unmapped routes or unavailable upstreams.

## Useful commands

| Command | Description |
| --- | --- |
| `make up` | Start the configured Compose stack in the background. |
| `make down` | Stop and remove containers, retaining named volumes. |
| `make logs` | Follow Compose service logs. |
| `make status` | Show Compose service status. |
| `make seed-pms` | Seed the active PMS through its HTTP API. |
| `make seed-cdp` | Seed the active CDP through its HTTP API. |
| `make seed` | Seed the PMS, then the CDP. |
| `make reset` | Stop services and delete named volumes and local service data. |