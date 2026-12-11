# STEP 6: Build the External Sample App (API Explorer + Chat UI Shell)

## Context
Read `AGENTS.md` first. Steps 1–5 are complete:
- **PMS Vendor Facades:** `http://opera.pms.localhost:8080` (OPERA OHIP live-translated to Kamra + Microcks fallback), `http://mews.pms.localhost:8080` (Mews Microcks fallback).
- **CDP Vendor Facades:** `http://rudderstack.cdp.localhost:8080` & `http://segment.cdp.localhost:8080` (live-translated to Unomi + Microcks fallback), `http://amperity.cdp.localhost:8080` (Amperity Microcks fallback).
- **Sync Bridge:** `http://bridge.localhost:8080` (`/health`, `/events/recent`).
- **Seeded Personas:** Tony Stark (`GUEST-002`, `BK-1002`, `PROP-CONTINENTAL`), James Bond (`GUEST-001`, `BK-1001`, `PROP-BUDAPEST`), Homer Simpson (`GUEST-003`, `BK-1003`, `PROP-BUDAPEST`), Gregory House (`GUEST-004`), Michael Scott (`GUEST-005`).

We are building a single, minimal **external** app in `examples/sample-app/` (running natively on the host outside Docker) with two views in one zero-build UI:
1. **API Explorer Tab:** Direct buttons to call each vendor endpoint and inspect the raw JSON + `X-Lab-Resolution` headers.
2. **Concierge Chat Tab (Stubbed Shell):** A clean chat interface with a Tool Trace panel backed by a stubbed `POST /api/chat` endpoint—ready for MCP servers and LLM orchestration to be wired in Steps 7–8.

**Core Design Rule:** The sample app must **not** import anything from the lab or know that Kamra, Unomi, or Microcks exist. It configures all vendor and MCP URLs strictly from `.env`.

---

## Objectives

### 1. Structure `examples/sample-app/` (Python + `uv`, FastAPI, `httpx`, Vanilla HTML/JS)
Keep it lightweight—no frontend build step, no framework bloat, no database:

```text
examples/sample-app/
├── .env.example
├── pyproject.toml
├── README.md
├── app.py                  # Minimal FastAPI server (port 3000): index.html, /api/vendors/*, and stubbed /api/chat
├── static/
│   └── index.html          # Single-file dark-mode UI with two tabs: API Explorer & Concierge Chat
└── clients/
    ├── opera.py            # Plain OPERA OHIP HTTP client (reads OPERA_BASE_URL)
    ├── mews.py             # Plain Mews Connector HTTP client (reads MEWS_BASE_URL)
    ├── rudderstack.py      # Plain RudderStack/Segment HTTP client (reads RUDDERSTACK_BASE_URL)
    └── amperity.py         # Plain Amperity HTTP client (reads AMPERITY_BASE_URL)
```

### 2. Vendor Clients (`clients/*.py`)
Each client should be short, idiomatic `httpx` code returning a uniform envelope `{ "request": { "method", "url" }, "status": int, "headers": { "x-lab-resolution", "x-lab-upstream", "x-lab-vendor" }, "body": ... }` so the UI can show both the exact vendor call and how the lab resolved it:
- **`clients/opera.py`:**
  - `list_reservations(hotel_id)` -> `GET {OPERA_BASE_URL}/rsv/v1/hotels/{hotel_id}/reservations`
  - `check_in(hotel_id, reservation_id)` -> `POST {OPERA_BASE_URL}/fof/v1/hotels/{hotel_id}/reservations/{reservation_id}/checkIns`
  - `post_charge(hotel_id, reservation_id, amount, description)` -> `POST {OPERA_BASE_URL}/csh/v1/hotels/{hotel_id}/reservations/{reservation_id}/charges`
  - `housekeeping_status(hotel_id)` -> `GET {OPERA_BASE_URL}/hsk/v1/hotels/{hotel_id}/housekeepingStatus` *(unmapped Microcks fallback demo)*
- **`clients/mews.py`:**
  - `get_customers()` -> `POST {MEWS_BASE_URL}/api/connector/v1/customers/getAll`
- **`clients/rudderstack.py`:**
  - `get_profile_traits(user_id)` -> `GET {RUDDERSTACK_BASE_URL}/v1/profiles/{user_id}/traits`
  - `track_event(user_id, event_name, properties)` -> `POST {RUDDERSTACK_BASE_URL}/v1/track`
- **`clients/amperity.py`:**
  - `list_segments()` -> `GET {AMPERITY_BASE_URL}/api/v0/segments`

### 3. Dual-Tab Single-Page UI (`static/index.html`)
Serve a clean, dark-mode, zero-dependency HTML/JS app at `http://localhost:3000` with a top navigation bar switching between two views:

#### Tab 1: API Explorer
1. **PMS — Oracle OPERA OHIP (`opera.pms.localhost:8080`):**
   - Inputs for `hotelId` (default `PROP-CONTINENTAL`) and `reservationId` (default `BK-1002`).
   - Buttons: **List Reservations** (`hybrid`), **Housekeeping Status** (`mock-fallback`), **Post $45 Mendl's Charge** (`live`), **Check In Reservation** (`live`).
2. **CDP — RudderStack / Segment (`rudderstack.cdp.localhost:8080`):**
   - Input for `userId` (default `GUEST-001` — James Bond, with quick-pick chips for `GUEST-001` through `GUEST-005`).
   - Buttons: **Get Profile Traits & Segments** (`hybrid`), **Track `spa_offer_clicked` Event** (`live`).
3. **Other Vendors (Static Microcks Fallback):**
   - Buttons: **Mews: Get Customers** (`mews.pms.localhost:8080`), **Amperity: List Segments** (`amperity.cdp.localhost:8080`).
4. **Live Response Inspector + Sync Bridge Feed:**
   - Displays the last HTTP call (`METHOD URL`), HTTP status badge, color-coded `X-Lab-Resolution` pill (`live` = green, `hybrid` = blue, `mock-fallback` = amber), `X-Lab-Upstream`, and pretty-printed JSON.
   - Includes a **Refresh Sync Bridge** button calling `GET {BRIDGE_BASE_URL}/events/recent` so you can watch OPERA writes flow into Unomi.

#### Tab 2: Concierge Chat (Stubbed UI Shell)
1. **Chat Thread:**
   - User/assistant message bubbles, auto-scroll, `Enter` to send (`Shift+Enter` for newline), and a **Reset Conversation** button.
   - Header status pill reading `GET /api/chat/config` (displays `Mode: Stub` until Step 8 wires the LLM + MCPs).
   - **Quick-Prompt Chips** for upcoming agent demos:
     - *"List current reservations at The Continental"*
     - *"Check Gregory House's profile — should we send him a promo?"*
     - *"Check in Homer Simpson at The Grand Budapest Hotel"*
     - *"Post a $45 Mendl's charge to Tony Stark's folio"*
2. **Tool Trace Side Panel:**
   - Right-hand (or collapsible) panel rendering the `tool_calls` array returned by `/api/chat`: tool name, arguments, `X-Lab-Resolution` badge, and collapsible JSON output.

### 4. Stubbed Chat Endpoints in `app.py` (No LLM or MCP Wiring Yet)
- `GET /api/chat/config` -> returns `{ "mode": "stub", "mcp_pms_url": ..., "mcp_cdp_url": ... }`.
- `POST /api/chat` -> accepts `{ "messages": [{ "role": "user"|"assistant", "content": "..." }] }` and returns a deterministic placeholder response:
  ```json
  {
    "reply": "[Stub mode] Received your message. Wire MCP servers and an LLM in Steps 7–8 to execute live hospitality tools.",
    "tool_calls": [
      {
        "tool": "example.list_reservations",
        "arguments": { "hotel_id": "PROP-CONTINENTAL" },
        "resolution": "stub",
        "result": { "note": "Placeholder trace entry — real MCP tool outputs will appear here." }
      }
    ]
  }
  ```
- Mark the handler with a clear `# STEP 8: Replace stub with LLM + MCP client orchestration` comment so wiring the real agent later only touches the backend.

### 5. Configuration & `Makefile` Target
- **`examples/sample-app/.env.example`:**
  ```env
  OPERA_BASE_URL=[http://opera.pms.localhost:8080](http://opera.pms.localhost:8080)
  MEWS_BASE_URL=[http://mews.pms.localhost:8080](http://mews.pms.localhost:8080)
  RUDDERSTACK_BASE_URL=[http://rudderstack.cdp.localhost:8080](http://rudderstack.cdp.localhost:8080)
  AMPERITY_BASE_URL=[http://amperity.cdp.localhost:8080](http://amperity.cdp.localhost:8080)
  BRIDGE_BASE_URL=[http://bridge.localhost:8080](http://bridge.localhost:8080)
  MCP_PMS_URL=[http://mcp-pms.localhost:8080/mcp](http://mcp-pms.localhost:8080/mcp)
  MCP_CDP_URL=[http://mcp-cdp.localhost:8080/mcp](http://mcp-cdp.localhost:8080/mcp)
  SAMPLE_APP_PORT=3000
  ```
- **Root `Makefile`:** Add `make sample-app` -> `cd examples/sample-app && uv run uvicorn app:app --host 127.0.0.1 --port 3000 --reload`.
- **`examples/sample-app/README.md`:** Document how to run it against both the full live-mock stack (`COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock`) and standalone mock mode (`COMPOSE_PROFILES=pms-mock,cdp-mock`), and explain how swapping `.env` points the same vendor clients at real production APIs.

---

## Verification Criteria
Before finishing, verify all of the following:
1. With `COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock make up` running, start `examples/sample-app` on `http://127.0.0.1:3000`.
2. Confirm `GET http://127.0.0.1:3000/` returns `200 OK` (HTML loads cleanly with both API Explorer and Concierge Chat tabs).
3. Test the vendor proxy actions via `curl` against `http://127.0.0.1:3000/api/*` and confirm:
   - OPERA List Reservations returns `x-lab-resolution: hybrid` with real Kamra data.
   - OPERA Housekeeping Status returns `x-lab-resolution: mock-fallback`.
   - RudderStack Get Profile Traits (`GUEST-001`) returns `x-lab-resolution: hybrid` with James Bond's Unomi profile.
   - RudderStack Track Event returns `x-lab-resolution: live`.
   - Mews Get Customers and Amperity List Segments return `x-lab-resolution: mock-fallback`.
4. Test the stubbed chat endpoints:
   - `GET http://127.0.0.1:3000/api/chat/config` returns `200 OK` with `mode: "stub"`.
   - `POST http://127.0.0.1:3000/api/chat` returns `200 OK` with a valid `reply` and `tool_calls` array.
5. Verify graceful error handling if an upstream lab service is stopped (structured JSON error instead of an unhandled 500 traceback).
6. Summarize the `make sample-app` command, URL, and available API routes.