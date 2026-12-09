# STEP 5: Build Live Mocks (`pms-mock`, `cdp-mock`) Backed by Microcks

## Context
Read `AGENTS.md` first. Steps 1–4 are complete: Kamra (`pms.localhost:8080`), Apache Unomi + UI (`cdp.localhost:8080`), split API seeders (`make seed`), and `sync-bridge` (`bridge.localhost:8080`) are running.

We are now building the **Live Mock Layer** so client applications can integrate directly against real vendor dialects (Oracle OPERA OHIP, Mews, RudderStack, Segment, Amperity) using exact 1:1 production URL paths—with zero lab-specific API abstraction in the client app:
- **Vendor-scoped hostnames:** Caddy routes `*.pms.localhost:8080` -> `pms-mock:8000` and `*.cdp.localhost:8080` -> `cdp-mock:8000`, injecting an `X-Lab-Vendor` header.
- **Live-First Translation:** When a route has a registered translator and the upstream engine (`kamra` / `unomi`) is reachable, the facade reads/writes real state and hydrates the vendor's response shape.
- **Microcks Fallback (Prefix-Hidden):** Any unmapped route—or any request when Kamra/Unomi is offline—is transparently proxied to **Microcks** (`quay.io/microcks/microcks-uber`), with FastAPI auto-discovering Microcks's `/rest/{ServiceName}/{Version}` prefix from `GET /api/services` so callers never see it.
- **Observability Headers:** Every response from `pms-mock` and `cdp-mock` must stamp:
  - `X-Lab-Resolution: live | hybrid | mock-fallback`
  - `X-Lab-Upstream: kamra | unomi | none`
  - `X-Lab-Vendor: <vendor>`

---

## Objectives

### 1. Add the Shared Microcks Hub (`services/mock-hub/compose.yml`)
Create `services/mock-hub/compose.yml` running `quay.io/microcks/microcks-uber:latest`:
- **Profiles:** `profiles: ["pms-mock", "cdp-mock"]` (starts automatically whenever either mock profile is enabled, and runs additively alongside `pms-kamra` and `cdp-unomi`).
- **Networking:** Attach to `lab-net` with network alias `microcks` (port `8080` internal; no direct host port binding).
- **Healthcheck:** Check `http://localhost:8080/api/health` (or `/api/services`) so dependent mock facades can wait for Microcks to finish booting.
- **UI Exposure:** Route `mocks.localhost:8080` -> `microcks:8080` in `gateway/Caddyfile` so all imported OpenAPI/Postman vendor specs can be inspected in the browser.

---

### 2. Build `providers/pms/pms-mock/` (OPERA OHIP + Mews Facade -> Kamra + Microcks)
Implement a single-container, DB-less FastAPI service using Python + `uv` (`fastapi`, `uvicorn`, `httpx`):

```text
providers/pms/pms-mock/
├── compose.yml
├── Dockerfile
├── pyproject.toml
├── specs/
│   ├── opera-ohip.default.openapi.yaml          # Starter OHIP OpenAPI 3.0 spec with concrete response examples
│   └── mews-connector.default.openapi.yaml      # Starter Mews Connector OpenAPI 3.0 spec with concrete examples
└── src/
    ├── main.py                # FastAPI app, startup Microcks sync, /_lab/health, /_lab/reload, dispatch + fallback
    ├── microcks_client.py     # Uploads specs/ to Microcks, queries /api/services, resolves vendor path -> /rest/{name}/{ver}{path}
    ├── upstream_kamra.py      # Reuses Kamra cookie auth (Host: KAMRA_SITE) & REST/RPC calls from Step 3/4
    └── translators/
        └── opera_ohip.py      # Maps Kamra Reservation/Guest/Folio <-> OHIP JSON responses
```

**Required Behavior:**
- **Starter OpenAPI 3.0 Specs (with Concrete Examples):**
  - *Important:* Microcks requires concrete `examples` (or paired Postman v2.1 saved responses) on every operation to return mock payloads. Ensure every operation in both starter specs includes valid named `examples` and a clean `x-lab-vendor` (or `info.title` tag) so `microcks_client.py` can map services to vendors unambiguously.
  - `opera-ohip.default.openapi.yaml`: Include `GET /rsv/v1/hotels/{hotelId}/reservations`, `GET /rsv/v1/hotels/{hotelId}/reservations/{reservationId}`, `POST /rsv/v1/hotels/{hotelId}/reservations`, `POST /fof/v1/hotels/{hotelId}/reservations/{reservationId}/checkIns`, `POST /csh/v1/hotels/{hotelId}/reservations/{reservationId}/charges`, plus at least 2 unmapped routes (e.g., `GET /hsk/v1/hotels/{hotelId}/housekeepingStatus`, `GET /cfg/v1/hotels/{hotelId}/hotelInfo`).
  - `mews-connector.default.openapi.yaml`: Include core Mews POST routes (e.g., `POST /api/connector/v1/customers/getAll`, `POST /api/connector/v1/reservations/getAll`, `POST /api/connector/v1/configuration/get`) to verify multi-vendor Microcks fallback with exact Mews paths.
- **Microcks Auto-Import & Prefix Stripping (`microcks_client.py`):**
  - On startup (and on `POST /_lab/reload`), upload every `*.yaml`, `*.yml`, and `*.json` file in `/app/specs` to `POST http://microcks:8080/api/artifact/upload` (`mainArtifact=true` for OpenAPI/Swagger, `mainArtifact=false` for secondary `*.postman_collection.json` overlays if present), retrying gracefully while Microcks boots.
  - Query `GET http://microcks:8080/api/services` and cache a route table mapping `(vendor, method, path_template)` -> `/rest/{url_encoded_service_name}/{url_encoded_version}`.
  - When falling back to Microcks, strip nothing from the client's URL—prepend the discovered `/rest/{name}/{version}` prefix, forward method/query/body/headers, and return Microcks's response with `X-Lab-Resolution: mock-fallback` and `X-Lab-Upstream: none`.
- **Live-First Translation (`opera` vendor):**
  - When `X-Lab-Vendor: opera` and `PMS_UPSTREAM_URL` (`http://pms.localhost:8080`) is reachable:
    - `GET /rsv/v1/hotels/{hotelId}/reservations` -> queries Kamra `Reservation` + `Guest` records and hydrates the OHIP `reservations.reservationInfo` array with real seeded/live guests (Tony Stark, James Bond, Homer Simpson), rooms, dates, and statuses (`X-Lab-Resolution: hybrid`, `X-Lab-Upstream: kamra`).
    - `GET /rsv/v1/hotels/{hotelId}/reservations/{reservationId}` -> returns single hydrated OHIP reservation (`X-Lab-Resolution: hybrid`).
    - `POST /rsv/v1/hotels/{hotelId}/reservations` -> calls `kamra.api.create_booking` (`X-Lab-Resolution: live`).
    - `POST /fof/v1/hotels/{hotelId}/reservations/{reservationId}/checkIns` -> calls `kamra.api.check_in` (`X-Lab-Resolution: live`).
    - `POST /csh/v1/hotels/{hotelId}/reservations/{reservationId}/charges` -> calls `kamra.api.post_stay_charge` (`X-Lab-Resolution: live`).
  - If Kamra is unreachable (connection error/timeout), gracefully fall back to Microcks for the same route with `X-Lab-Resolution: mock-fallback` and `X-Lab-Upstream: none`.
- **Admin Endpoints (Namespaced to Avoid Vendor Collisions):**
  - `GET /_lab/health` -> returns upstream reachability (`kamra`), Microcks reachability, loaded vendor specs, and discovered route counts.
  - `POST /_lab/reload` -> re-uploads `/app/specs` to Microcks and refreshes the route catalog.
- **`providers/pms/pms-mock/compose.yml`:**
  - `profiles: ["pms-mock"]` (additive with `pms-kamra`).
  - Attach to `lab-net` with alias `pms-mock`.
  - Mount `./specs:/app/specs:ro`.
  - Pass `PMS_UPSTREAM_URL=http://pms.localhost:8080`, `MICROCKS_URL=http://microcks:8080`, `KAMRA_SITE`, `KAMRA_USER`, `KAMRA_ADMIN_PASSWORD`.

---

### 3. Build `providers/cdp/cdp-mock/` (RudderStack + Segment + Amperity Facade -> Unomi + Microcks)
Implement the matching FastAPI facade using Python + `uv`:

```text
providers/cdp/cdp-mock/
├── compose.yml
├── Dockerfile
├── pyproject.toml
├── specs/
│   ├── rudderstack-segment.default.openapi.yaml  # Starter Segment/RudderStack HTTP API OpenAPI 3.0 spec with examples
│   └── amperity.default.openapi.yaml             # Starter Amperity Profile/Real-time OpenAPI 3.0 spec with examples
└── src/
    ├── main.py                # FastAPI app, startup Microcks sync, /_lab/health, /_lab/reload, dispatch + fallback
    ├── microcks_client.py     # Uploads specs/ to Microcks & resolves vendor path -> /rest/{name}/{ver}{path}
    ├── upstream_unomi.py      # Reuses Unomi Basic Auth, Host: UNOMI_SITE, X-Unomi-Peer from Step 3/4
    └── translators/
        └── segment_http.py    # Shared translator for both `rudderstack` and `segment` -> Unomi /cxs/*
```

**Required Behavior:**
- **Starter OpenAPI 3.0 Specs (with Concrete Examples):**
  - `rudderstack-segment.default.openapi.yaml`: Include `POST /v1/identify`, `POST /v1/track`, `GET /v1/profiles/{userId}/traits`, plus unmapped routes (`POST /v1/group`, `GET /v1/sources`).
  - `amperity.default.openapi.yaml`: Include starter Amperity routes (e.g., `GET /api/v0/profiles/{amperityId}`, `GET /api/v0/segments`) with concrete examples to verify multi-vendor CDP fallback.
- **Live-First Translation (`rudderstack` and `segment` vendors):**
  - Both `X-Lab-Vendor: rudderstack` and `X-Lab-Vendor: segment` route through `segment_http.py` when `CDP_UPSTREAM_URL` (`http://cdp.localhost:8080/cdp`) is reachable:
    - `POST /v1/identify` -> upserts the guest profile in Unomi (`POST /cxs/profiles`) with `userId`, `anonymousId`, and `traits` (`X-Lab-Resolution: live`, `X-Lab-Upstream: unomi`).
    - `POST /v1/track` -> pushes the event to Unomi (`POST /cxs/eventcollector`) linked to the resolved profile (`X-Lab-Resolution: live`).
    - `GET /v1/profiles/{userId}/traits` -> searches Unomi (`POST /cxs/profiles/search` by `external_id`, `pms_guest_id`, or `email`) and returns live traits and segments hydrated into the Segment/RudderStack profile shape (`X-Lab-Resolution: hybrid`).
  - Unmapped routes (`POST /v1/group`, `GET /v1/sources`), `amperity` routes, or requests when Unomi is offline degrade cleanly to Microcks with `X-Lab-Resolution: mock-fallback` and `X-Lab-Upstream: none`.
- **`providers/cdp/cdp-mock/compose.yml`:**
  - `profiles: ["cdp-mock"]` (additive with `cdp-unomi`).
  - Attach to `lab-net` with alias `cdp-mock`.
  - Mount `./specs:/app/specs:ro`.
  - Pass `CDP_UPSTREAM_URL=http://cdp.localhost:8080/cdp`, `MICROCKS_URL=http://microcks:8080`, `UNOMI_SITE`, `UNOMI_USER`, `UNOMI_PASSWORD`, `UNOMI_THIRDPARTY_KEY`.

---

### 4. Wire into Root `compose.yml`, `gateway/Caddyfile`, `.gitignore`, `.env.example`, and `AGENTS.md`
- **Root `compose.yml`:**
  - Add `services/mock-hub/compose.yml`, `providers/pms/pms-mock/compose.yml`, and `providers/cdp/cdp-mock/compose.yml` to top-level `include:`.
  - Add `mocks.localhost`, `opera.pms.localhost`, `mews.pms.localhost`, `rudderstack.cdp.localhost`, `segment.cdp.localhost`, and `amperity.cdp.localhost` to `gateway`'s `lab-net` aliases.
- **`gateway/Caddyfile`:**
  - `mocks.localhost:8080` -> `reverse_proxy microcks:8080`
  - `opera.pms.localhost:8080` -> `reverse_proxy pms-mock:8000` with `header_up X-Lab-Vendor opera`
  - `mews.pms.localhost:8080` -> `reverse_proxy pms-mock:8000` with `header_up X-Lab-Vendor mews`
  - `rudderstack.cdp.localhost:8080` -> `reverse_proxy cdp-mock:8000` with `header_up X-Lab-Vendor rudderstack`
  - `segment.cdp.localhost:8080` -> `reverse_proxy cdp-mock:8000` with `header_up X-Lab-Vendor segment`
  - `amperity.cdp.localhost:8080` -> `reverse_proxy cdp-mock:8000` with `header_up X-Lab-Vendor amperity`
- **`.gitignore`:** Allow `*.default.openapi.yaml` and `*.default.postman_collection.json` to be tracked in git while ignoring large user-dropped vendor exports placed into `providers/**/specs/`.
- **`.env.example`:** Document the full live-mock stack profile combination:
  `# Full live-mock stack: COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock`
- **`AGENTS.md`:** Update Rule #5 and the Gateway Routing section to document Microcks (`mocks.localhost:8080`), OpenAPI-first specs with Postman overlays, and the `*.pms.localhost` / `*.cdp.localhost` vendor-hostname convention.

---

## Verification Criteria
Before finishing, verify all of the following:
1. **Additive Full Stack (`live` + `hybrid` + `mock-fallback`):**
   - Run `COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock make up` and confirm all containers start with zero DNS or port conflicts.
   - `curl -s http://mocks.localhost:8080/api/services` returns all 4 imported starter vendor specs (Oracle OHIP, Mews, RudderStack/Segment, Amperity).
   - `curl -s http://opera.pms.localhost:8080/_lab/health` and `curl -s http://rudderstack.cdp.localhost:8080/_lab/health` return `200 OK` with both upstream (`kamra`/`unomi`) and `microcks` reachable.
   - **OPERA Hybrid Read:** `curl -i http://opera.pms.localhost:8080/rsv/v1/hotels/PROP-CONTINENTAL/reservations` returns `200 OK`, `X-Lab-Resolution: hybrid`, `X-Lab-Upstream: kamra`, `X-Lab-Vendor: opera`, and includes real Kamra guest data (**Tony Stark**).
   - **OPERA Unmapped Fallback:** `curl -i http://opera.pms.localhost:8080/hsk/v1/hotels/PROP-CONTINENTAL/housekeepingStatus` returns `200 OK`, `X-Lab-Resolution: mock-fallback` served seamlessly from Microcks (no `/rest/...` prefix exposed).
   - **Mews Exact-Path Fallback:** `curl -i -X POST http://mews.pms.localhost:8080/api/connector/v1/customers/getAll -H "Content-Type: application/json" -d '{}'` returns `200 OK`, `X-Lab-Resolution: mock-fallback`, `X-Lab-Vendor: mews`.
   - **RudderStack Live Write + Hybrid Read:**
     - `POST http://rudderstack.cdp.localhost:8080/v1/track` for `GUEST-001` (James Bond) returns `X-Lab-Resolution: live`, `X-Lab-Upstream: unomi`.
     - `GET http://rudderstack.cdp.localhost:8080/v1/profiles/GUEST-001/traits` returns `X-Lab-Resolution: hybrid` with James Bond's real Unomi traits and `luxury-intent` segment.
   - **Segment & Amperity Fallback:** Verify `GET http://segment.cdp.localhost:8080/v1/sources` and `GET http://amperity.cdp.localhost:8080/api/v0/segments` return `200 OK` with `X-Lab-Resolution: mock-fallback`.
2. **Standalone Mock Mode (Upstreams Offline):**
   - Stop Kamra and Unomi, then run `COMPOSE_PROFILES=pms-mock,cdp-mock make up`.
   - Confirm `GET http://opera.pms.localhost:8080/rsv/v1/hotels/PROP-CONTINENTAL/reservations` and `GET http://rudderstack.cdp.localhost:8080/v1/profiles/GUEST-001/traits` degrade cleanly to `200 OK` with `X-Lab-Resolution: mock-fallback` and `X-Lab-Upstream: none`.
3. Summarize the exact vendor hostnames, Microcks UI URL, header outputs, and how to drop in additional OpenAPI/Postman vendor files.