# STEP 4: Repo Cleanup & Live PMS-to-CDP Sync Bridge (`services/sync-bridge`)

## Context
Read `AGENTS.md` first. Steps 1–3 are complete and verified:
- **Gateway routing (hostname-based):** `pms.localhost:8080` -> `pms-backend:8080` (Kamra), `cdp.localhost:8080/cdp/*` -> `cdp-backend:8181` (Unomi), `cdp.localhost:8080/ui/unomi/*` -> `unomi-ui:80`.
- **Kamra contract (`fixtures/seeder/adapters/kamra.py`):** `Host: KAMRA_SITE`, session-cookie auth via `POST /api/method/login` (`usr`/`pwd`), DocTypes `Property`, `Room Type`, `Room`, `Rate Plan`, `Transaction Code`, `Guest`, `Reservation`, `Folio`, and RPC methods `kamra.api.create_booking`, `kamra.migrate.run_import`, `kamra.api.check_in`, `kamra.api.post_stay_charge`, `kamra.api.add_folio_payment`, `kamra.api.check_out`.
- **Unomi contract (`fixtures/seeder/adapters/unomi.py`):** `Host: UNOMI_SITE`, Basic Auth (`UNOMI_USER`/`UNOMI_PASSWORD`), profile/segment APIs (`/cxs/profiles`, `/cxs/segments`, `/cxs/events/search`), and event ingestion via `POST /cxs/eventcollector?timestamp=<epoch-ms>` with `X-Unomi-Peer` (`UNOMI_THIRDPARTY_KEY`) and `context-profile-id` cookie.

This step has two parts: **Part A (Cleanup)** for `.env.example` and `AGENTS.md`, and **Part B (Sync Bridge)** to implement live Kamra -> Unomi event syncing.

---

## Part A: Pre-Bridge Cleanup

### 1. Fix `.env.example`
- Move the inline comment off the `UNOMI_PASSWORD=karaf` line onto its own `#` comment line above it so Compose never parses the comment as part of the password.
- Add `SYNC_POLL_INTERVAL_SECONDS=5`.

### 2. Update `AGENTS.md` for Live Mocks & Hostname Routing
- Update Rule #5 in `AGENTS.md` so `pms-mock` and `cdp-mock` are defined as **Live Mocks (translating facades with Postman fallback)**:
  - When `PMS_UPSTREAM_URL` / `CDP_UPSTREAM_URL` is reachable and a route has a translator, read/write real state from Kamra or Unomi and hydrate the target vendor's Postman response template.
  - Unmapped routes (or offline upstreams) fall back cleanly to static Postman collection responses.
  - Every response stamps `X-Lab-Resolution: live | hybrid | mock-fallback`.
  - Mock profiles (`pms-mock`, `cdp-mock`) are **additive** (can run alongside `pms-kamra` and `cdp-unomi` without DNS alias conflicts).
- Document the hostname-based Caddy routing convention (`pms.localhost:8080`, `cdp.localhost:8080`, `bridge.localhost:8080`).

---

## Part B: Build `services/sync-bridge`

### 1. Implement the Service (`services/sync-bridge/`)
Use Python + `uv`, FastAPI, `uvicorn`, `httpx`, and Pydantic:

```text
services/sync-bridge/
├── Dockerfile
├── pyproject.toml
└── src/
    ├── main.py             # FastAPI app, background poller lifespan, webhook route, health & recent-events
    ├── models.py           # CanonicalEvent Pydantic schema
    ├── sources/
    │   ├── base.py         # Abstract PMSSource interface (poll_changes, parse_webhook)
    │   ├── kamra.py        # Kamra REST API poller + webhook normalizer
    │   └── pms_mock.py     # Safe stub (logs warning, does not crash-loop)
    └── sinks/
        ├── base.py         # Abstract CDPSink interface (publish_event)
        ├── unomi.py        # Unomi REST client (profile lookup/stitching, traits, /cxs/eventcollector)
        └── cdp_mock.py     # Safe stub (logs warning, does not crash-loop)
```

### 2. Kamra Source (`src/sources/kamra.py`)
- Reuse the exact auth (`POST /api/method/login` cookie + `Host: KAMRA_SITE`) and DocType fields (`Reservation`, `Folio`, `Guest`) from `fixtures/seeder/adapters/kamra.py`.
- **Background Poller (Primary):** Every `SYNC_POLL_INTERVAL_SECONDS` (default `5`), poll `GET /api/resource/Reservation` and `GET /api/resource/Folio` filtered by `modified > watermark`.
- **Webhook Support (`POST /webhooks/kamra`):** Also accept Frappe Webhook JSON payloads and pass them through the same normalizer.
- **No Replay of Seeded Data on Startup:** Initialize the watermark to `now()` on boot and maintain an in-memory dedup set of `(doctype, doc_name, status_or_event, modified)` so already-seeded records are **not** re-synced when `sync-bridge` starts.
- **Canonical Events to Emit:**
  - Confirmed `Reservation` -> `booking_confirmed`
  - `Reservation` transitioned to Checked In -> `guest_checked_in` (traits: `in_house: true`, `active_property`, `active_room`)
  - New `Folio` stay charge -> `folio_charge_added` (updates `lifetime_value` / `ancillary_affinity`)
  - `Reservation` transitioned to Checked Out -> `guest_checked_out` (traits: `in_house: false`, clears `active_room`)

### 3. Unomi Sink (`src/sinks/unomi.py`)
- Reuse the exact auth (`Host: UNOMI_SITE`, Basic Auth, `X-Unomi-Peer: UNOMI_THIRDPARTY_KEY`) and event schema from `fixtures/seeder/adapters/unomi.py`.
- **Profile Resolution:** Search Unomi (`POST /cxs/profiles/search`) by `pms_guest_id`, falling back to `email`. Update the profile's traits via `POST /cxs/profiles` (or create a new profile if the guest was created manually in Kamra).
- **Event Ingestion:** Push the canonical event to `POST /cxs/eventcollector?timestamp=<epoch-ms>` with the `context-profile-id` cookie so it appears immediately in Unomi UI's **Events** tab and triggers segment re-evaluation (`in-house-guests`, etc.).

### 4. Observability Endpoints (`src/main.py`, port `8000`)
- `GET /health` — returns `pms_provider`, `cdp_provider`, `last_poll_at`, and upstream reachability.
- `GET /events/recent` — returns an in-memory ring buffer of the last 50 synced events (source doc, canonical event type, target Unomi profile ID, status, timestamp).
- `POST /webhooks/{provider}` — accepts push webhooks from the active PMS.

### 5. Wire into Root `compose.yml` & `gateway/Caddyfile`
- **Root `compose.yml`:**
  - Add `sync-bridge` as a **core service** (no `profiles:` attribute so it always runs).
  - Attach to `lab-net`.
  - Pass `PMS_PROVIDER`, `CDP_PROVIDER`, `PMS_URL=http://pms.localhost:8080`, `CDP_URL=http://cdp.localhost:8080/cdp`, `KAMRA_SITE`, `KAMRA_USER`, `KAMRA_ADMIN_PASSWORD`, `UNOMI_SITE`, `UNOMI_USER`, `UNOMI_PASSWORD`, `UNOMI_THIRDPARTY_KEY`, and `SYNC_POLL_INTERVAL_SECONDS`.
  - Add `bridge.localhost` to `gateway`'s `lab-net` aliases (alongside `pms.localhost` and `cdp.localhost`).
- **`gateway/Caddyfile`:**
  - Add a `bridge.localhost:8080` block reverse-proxying all paths to `sync-bridge:8000`.

---

## Verification Criteria
Before finishing, verify all of the following:
1. `COMPOSE_PROFILES=pms-kamra,cdp-unomi make up` starts `sync-bridge` alongside Kamra, Unomi, Unomi UI, and Caddy.
2. `curl -s http://bridge.localhost:8080/health` returns `200 OK` with `pms_provider: "kamra"` and `cdp_provider: "unomi"`.
3. `curl -s http://bridge.localhost:8080/events/recent` is initially empty (no duplicate replay of Step 3 seed data).
4. **Live Manual Check-In Test:**
   - Confirm **Homer Simpson** (`GUEST-003` / `BK-1003`) currently has `in_house: false` in Unomi.
   - Trigger a manual check-in in Kamra via `POST http://pms.localhost:8080/api/method/kamra.api.check_in` for `BK-1003`.
   - Wait up to 10 seconds and confirm:
     1. `GET http://bridge.localhost:8080/events/recent` lists the `guest_checked_in` event for Homer Simpson as `synced`.
     2. Unomi's profile for Homer Simpson now has `in_house: true` and `active_room: "201"`.
     3. Unomi's `in-house-guests` segment count increased to include Homer Simpson.
5. Summarize the cleanup fixes, exact `bridge.localhost:8080` endpoints, and the before/after verification output.