# STEP 2: Integrate Apache Unomi CDP & Unomi UI

## Context
Read `AGENTS.md` first to follow the repository conventions, Docker Compose profile architecture, and gateway rules.

We are adding the first real CDP provider to `hospitality-lab`: **Apache Unomi** (backed by Elasticsearch), plus a lightweight **Unomi UI** to inspect profiles, segments, events, and rules during demos.

---

## Objectives

### 1. Create `providers/cdp/unomi/compose.yml`
Adapt the following baseline configuration into `providers/cdp/unomi/compose.yml`:

```yaml
services:
  unomi-elasticsearch:
    image: docker.elastic.co/elasticsearch/elasticsearch:9.0.3
    environment:
      - discovery.type=single-node
      - cluster.name=contextElasticSearch
      - xpack.security.enabled=false
      - ES_JAVA_OPTS=-Xms512m -Xmx512m
    healthcheck:
      test: ["CMD-SHELL", "curl -fsS http://localhost:9200/_cluster/health?wait_for_status=yellow\\&timeout=5s || exit 1"]
      interval: 10s
      timeout: 5s
      retries: 12
      start_period: 30s

  unomi:
    image: apache/unomi:3.0.2-SNAPSHOT
    environment:
      - UNOMI_ELASTICSEARCH_ADDRESSES=unomi-elasticsearch:9200
      - UNOMI_THIRDPARTY_PROVIDER1_IPADDRESSES=0.0.0.0/0,::1,127.0.0.1
    depends_on:
      unomi-elasticsearch:
        condition: service_healthy
```

Apply the lab's architectural rules to this file:
- **Profile:** Tag every service (`unomi-elasticsearch`, `unomi`, and `unomi-ui`) with:
  ```yaml
  profiles: ["cdp-unomi"]
  ```
- **Networking:** Attach all services to the shared `lab-net` network. Give the `unomi` service the network alias `cdp-backend` so `gateway`, `sync-bridge`, and `cdp-mcp` can reach it uniformly at `http://cdp-backend:8181`.
- **Volumes:** Persist Elasticsearch data using a named volume prefixed with `unomi_` (e.g., `unomi_es_data:/usr/share/elasticsearch/data`) so `make reset` wipes it cleanly.
- **Host Ports:** Do **not** bind `9200`, `8181`, `9443`, or `8102` directly to the host unless strictly needed for debugging—expose Unomi and its UI through the Caddy gateway instead.
- **Healthcheck:** Add a healthcheck to the `unomi` service (e.g., hitting `http://localhost:8181/cxs/cluster` with Basic Auth `karaf:karaf` or checking port `8181`) so downstream services/seeder can wait for Unomi to be ready.

### 2. Build a Lightweight Unomi UI (`providers/cdp/unomi/ui/`)
Because Apache Unomi ships headless and third-party dashboards often break on Unomi 3.x, build a clean, lightweight, single-page dashboard in `providers/cdp/unomi/ui/`:
- **Stack:** Keep it minimal (e.g., static HTML/JS/CSS or Vite + React served via `nginx:alpine`). Add a `Dockerfile` inside `providers/cdp/unomi/ui/` and wire it as the `unomi-ui` service in `providers/cdp/unomi/compose.yml`.
- **API Proxy / Auth:** Route all API requests from the UI through the Caddy gateway (e.g., `/cdp/cxs/...`) so there are zero CORS issues. Support configurable Basic Auth (`karaf:karaf` default for local lab use).
- **Core Views Required for Demos:**
  1. **Profiles:** Search and list profiles (`POST /cxs/profiles/search`), click a profile to inspect its JSON properties, traits (e.g., `lifetime_value`, `in_house`), and assigned segments.
  2. **Segments:** List all segments (`GET /cxs/segments`) and show their conditions/member counts.
  3. **Events:** View recent events (`POST /cxs/events/search`) sorted by timestamp descending, with a quick manual refresh button.
  4. **Rules:** List active Unomi rules (`GET /cxs/rules`).

### 3. Wire into the Lab Core
- **Root `compose.yml`:** Add `providers/cdp/unomi/compose.yml` to the top-level `include:` list.
- **`gateway/Caddyfile`:**
  - Route `/cdp/*` (stripping `/cdp` prefix) to `cdp-backend:8181` (or use `cdp.localhost:8080` if cleaner alongside Kamra's routing—match the pattern established in Step 1).
  - Route `/ui/unomi/*` (or `unomi-ui.localhost:8080`) to `unomi-ui:80`.
- **`.env.example` & `.env`:**
  - Update `COMPOSE_PROFILES=pms-kamra,cdp-unomi` (so both run together by default, while still allowing `COMPOSE_PROFILES=cdp-unomi make up` standalone).
  - Add `CDP_PROVIDER=unomi`, `UNOMI_USER=karaf`, and `UNOMI_PASSWORD=karaf`.

---

## Verification Criteria
Before finishing, verify the following:
1. `docker compose --profile cdp-unomi config` validates with zero errors.
2. `COMPOSE_PROFILES=cdp-unomi make up` starts Elasticsearch, Unomi, Unomi UI, and Caddy cleanly.
3. A `curl` request through Caddy reaches Unomi's REST API:
   ```bash
   curl -u karaf:karaf http://localhost:8080/cdp/cxs/segments
   ```
   (Adjust URL if using subdomain routing from Step 1) and returns a valid JSON response.
4. Opening the Unomi UI URL in a browser loads the dashboard and successfully displays Profiles, Segments, Events, and Rules from Unomi without CORS errors.
5. `COMPOSE_PROFILES=pms-kamra,cdp-unomi make up` runs both Kamra and Unomi simultaneously without port or network conflicts.
6. Summarize the exact URLs and credentials for Unomi API and Unomi UI.