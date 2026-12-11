# STEP 7: Build FastMCP Servers (`mcp-pms`, `mcp-cdp`) & Model-Agnostic Chat Wiring

## Context
Read `AGENTS.md` first. Steps 1–6 are complete:
- **PMS Vendor Facades:** `http://opera.pms.localhost:8080` (OPERA OHIP live-translated to Kamra + Microcks fallback), `http://mews.pms.localhost:8080`.
- **CDP Vendor Facades:** `http://rudderstack.cdp.localhost:8080`, `http://segment.cdp.localhost:8080` (live-translated to Unomi + Microcks fallback), `http://amperity.cdp.localhost:8080`.
- **Sync Bridge:** `http://bridge.localhost:8080`.
- **External Sample App:** `examples/sample-app/` (host-run FastAPI + two-tab HTML/JS UI on port `3000`, currently with a stubbed `POST /api/chat` and `GET /api/chat/config`).

This final step builds:
1. **Two containerized FastMCP servers** (`services/mcp-pms/` and `services/mcp-cdp/`) exposing hospitality PMS and CDP tools over **Streamable HTTP**.
2. **A model-agnostic LLM + MCP client loop** inside `examples/sample-app/` that replaces the Step 6 chat stub and works out of the box with **Gemini, Ollama, LM Studio, or any OpenAI-compatible endpoint** via `.env`.

**Strict Boundary Rule:** The MCP servers must consume the vendor facade hostnames (`OPERA_BASE_URL`, `RUDDERSTACK_BASE_URL`) over HTTP—never import lab internals or talk directly to Kamra/Unomi databases.

---

## Part A: Build the FastMCP Servers (`services/mcp-pms/` & `services/mcp-cdp/`)

Use Python + `uv`, `fastmcp`, and `httpx` with Streamable HTTP transport on internal port `8000` (MCP endpoint at `/mcp`, plus a lightweight `/health` custom route for healthchecks).

### 1. `services/mcp-pms/` (OPERA OHIP Tools)
```text
services/mcp-pms/
├── compose.yml
├── Dockerfile
├── pyproject.toml
└── src/
    └── server.py           # FastMCP server wrapping OPERA OHIP endpoints
```

**Tools to expose (with concise, unambiguous docstrings and typed parameters so small local models like Ollama/Qwen/Llama call them accurately):**
- `list_reservations(hotel_id: str)` -> `GET {OPERA_BASE_URL}/rsv/v1/hotels/{hotel_id}/reservations` *(e.g. `PROP-CONTINENTAL`, `PROP-BUDAPEST`)*
- `get_reservation(hotel_id: str, reservation_id: str)` -> `GET {OPERA_BASE_URL}/rsv/v1/hotels/{hotel_id}/reservations/{reservation_id}`
- `create_reservation(hotel_id: str, guest_name: str, check_in: str, check_out: str, room_type: str)` -> `POST {OPERA_BASE_URL}/rsv/v1/hotels/{hotel_id}/reservations`
- `check_in_guest(hotel_id: str, reservation_id: str)` -> `POST {OPERA_BASE_URL}/fof/v1/hotels/{hotel_id}/reservations/{reservation_id}/checkIns`
- `post_folio_charge(hotel_id: str, reservation_id: str, amount: float, description: str)` -> `POST {OPERA_BASE_URL}/csh/v1/hotels/{hotel_id}/reservations/{reservation_id}/charges`
- `get_housekeeping_status(hotel_id: str)` -> `GET {OPERA_BASE_URL}/hsk/v1/hotels/{hotel_id}/housekeepingStatus` *(demonstrates Microcks fallback)*

Each tool returns a compact structured dict:
```json
{
  "status": 200,
  "data": { ... },
  "lab_meta": {
    "x-lab-resolution": "live | hybrid | mock-fallback",
    "x-lab-upstream": "kamra | none",
    "x-lab-vendor": "opera"
  }
}
```

### 2. `services/mcp-cdp/` (RudderStack / Segment Tools)
```text
services/mcp-cdp/
├── compose.yml
├── Dockerfile
├── pyproject.toml
└── src/
    └── server.py           # FastMCP server wrapping RudderStack/Segment endpoints
```

**Tools to expose:**
- `get_guest_profile(user_id: str)` -> `GET {RUDDERSTACK_BASE_URL}/v1/profiles/{user_id}/traits` *(e.g. `GUEST-001`..`GUEST-005`)*
- `identify_guest(user_id: str, traits: dict, anonymous_id: str | None = None)` -> `POST {RUDDERSTACK_BASE_URL}/v1/identify`
- `track_guest_event(user_id: str, event: str, properties: dict)` -> `POST {RUDDERSTACK_BASE_URL}/v1/track`
- `list_cdp_sources()` -> `GET {RUDDERSTACK_BASE_URL}/v1/sources` *(demonstrates Microcks fallback)*

Return the same `{ "status", "data", "lab_meta" }` envelope.

### 3. Wire MCP Servers into Compose, Caddy & Docs
- **`services/mcp-pms/compose.yml` & `services/mcp-cdp/compose.yml`:**
  - `profiles: ["mcp"]` (additive—runs cleanly alongside `pms-kamra,pms-mock,cdp-unomi,cdp-mock`).
  - Attach to `lab-net` with aliases `mcp-pms` and `mcp-cdp`.
  - Pass `OPERA_BASE_URL=http://opera.pms.localhost:8080` to `mcp-pms` and `RUDDERSTACK_BASE_URL=http://rudderstack.cdp.localhost:8080` to `mcp-cdp`.
- **Root `compose.yml`:**
  - Add both MCP compose files to top-level `include:`.
  - Add `mcp-pms.localhost` and `mcp-cdp.localhost` to `gateway`'s `lab-net` aliases.
- **`gateway/Caddyfile`:**
  - Route `mcp-pms.localhost:8080` -> `mcp-pms:8000` (configure `flush_interval -1` so Streamable HTTP / SSE never buffers).
  - Route `mcp-cdp.localhost:8080` -> `mcp-cdp:8000` (with `flush_interval -1`).
- **`.env.example` & `AGENTS.md`:**
  - Document the full stack profile: `COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock,mcp`
  - Document `mcp-pms.localhost:8080/mcp` and `mcp-cdp.localhost:8080/mcp` in `AGENTS.md`.

---

## Part B: Wire Model-Agnostic LLM + MCP Client Loop in `examples/sample-app/`

Replace the Step 6 chat stub in `examples/sample-app/` with a minimal, dependency-light orchestration module (`agent.py`) using `fastmcp` (client) + `openai` (pointing at any OpenAI-compatible `/chat/completions` base URL).

### 1. Add `examples/sample-app/agent.py`
- **Dynamic MCP Tool Discovery:**
  - Connect to every configured MCP server (`MCP_PMS_URL`, `MCP_CDP_URL`) via `fastmcp.Client` (skipping gracefully if one is offline and reporting connected servers in `/api/chat/config`).
  - Fetch `list_tools()` from each connected server, namespace each tool cleanly (e.g., `pms__list_reservations`, `cdp__get_guest_profile`), and convert their JSON Schemas into OpenAI function-calling `tools` definitions.
- **Model-Agnostic Tool Loop:**
  - Read `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, and `LLM_MAX_TOOL_ROUNDS` (default `5`) from `.env`.
  - Use a concise hospitality concierge system prompt that tells the model:
    - Available properties (`PROP-BUDAPEST` = The Grand Budapest Hotel, `PROP-CONTINENTAL` = The Continental Hotel) and guest ID format (`GUEST-001`..`GUEST-005`).
    - Always check a guest's CDP profile (`cdp__get_guest_profile`) before recommending promotions, and respect `suppress_promos: true` / `service_recovery_flag: true`.
    - Only state facts returned by tools; never invent reservation IDs or folio totals.
  - Execute the standard tool-calling loop (up to `LLM_MAX_TOOL_ROUNDS`):
    1. Call `chat.completions.create(model=LLM_MODEL, messages=..., tools=...)`.
    2. If the model returns `tool_calls`, invoke each matching MCP server via `call_tool()`, extract `lab_meta.x-lab-resolution` for the UI trace, append the `tool` role message, and continue the loop.
    3. Return `{ "reply": final_text, "tool_calls": [ { "tool", "arguments", "resolution", "upstream", "result" }, ... ] }`.
- **Fallback When Unconfigured:** If `LLM_MODEL` or `LLM_BASE_URL` is not set (or `LLM_PROVIDER=stub`), keep returning the clean stub response so the UI never crashes.

### 2. Update `examples/sample-app/app.py`, `.env.example`, and `README.md`
- **`GET /api/chat/config`:** Return `{ "mode": "live" | "stub", "model": LLM_MODEL, "llm_base_url": LLM_BASE_URL, "mcp_servers": { "pms": { "url", "connected", "tools": [...] }, "cdp": { ... } } }` so the Concierge Chat header shows the active model and connected MCP tool count.
- **`examples/sample-app/.env.example`:** Include copy-paste presets for switching providers with zero code changes:
  ```env
  # --- Model-Agnostic LLM Config (OpenAI-compatible /chat/completions) ---
  # Option 1: Ollama (local)
  LLM_BASE_URL=http://localhost:11434/v1
  LLM_API_KEY=ollama
  LLM_MODEL=qwen2.5:7b

  # Option 2: Google Gemini (OpenAI-compatible endpoint)
  # LLM_BASE_URL=[https://generativelanguage.googleapis.com/v1beta/openai/](https://generativelanguage.googleapis.com/v1beta/openai/)
  # LLM_API_KEY=your-gemini-api-key
  # LLM_MODEL=gemini-2.5-flash

  # Option 3: LM Studio (local)
  # LLM_BASE_URL=http://localhost:1234/v1
  # LLM_API_KEY=lm-studio
  # LLM_MODEL=local-model

  # Option 4: OpenAI
  # LLM_BASE_URL=[https://api.openai.com/v1](https://api.openai.com/v1)
  # LLM_API_KEY=sk-...
  # LLM_MODEL=gpt-4o-mini

  LLM_MAX_TOOL_ROUNDS=5
  ```
- **`examples/sample-app/README.md`:** Document how to switch between Ollama, Gemini, LM Studio, and OpenAI, plus how to point external MCP hosts (Gemini CLI, VS Code, Claude Desktop) directly at `http://mcp-pms.localhost:8080/mcp` and `http://mcp-cdp.localhost:8080/mcp`.

---

## Verification Criteria
Before finishing, verify all of the following:
1. Run `COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock,mcp make up` and confirm `mcp-pms` and `mcp-cdp` start cleanly with zero DNS/port conflicts.
2. **Direct FastMCP Verification (through Caddy):**
   - Connect with a quick Python `fastmcp.Client` script to `http://mcp-pms.localhost:8080/mcp`:
     - Confirm all 6 tools are listed.
     - Call `list_reservations(hotel_id="PROP-CONTINENTAL")` -> returns Tony Stark's live Kamra reservation with `x-lab-resolution: hybrid`.
     - Call `get_housekeeping_status(hotel_id="PROP-CONTINENTAL")` -> returns `x-lab-resolution: mock-fallback`.
   - Connect to `http://mcp-cdp.localhost:8080/mcp`:
     - Confirm all 4 tools are listed.
     - Call `get_guest_profile(user_id="GUEST-004")` -> returns Gregory House's Unomi profile (`service_recovery_flag: true`, `suppress_promos: true`) with `x-lab-resolution: hybrid`.
3. **Sample App Config & Chat Verification:**
   - Start `make sample-app` and verify `GET http://127.0.0.1:3000/api/chat/config` lists both `pms` (6 tools) and `cdp` (4 tools) as `connected: true`.
   - If a local Ollama model or Gemini API key is available in the environment, test `POST http://127.0.0.1:3000/api/chat` with *"Check Gregory House's profile — should we send him a promo?"* and confirm the tool trace executes `cdp__get_guest_profile` and advises against sending a promo. (If no LLM key/local model is active during automated verification, run a mock OpenAI-compatible HTTP test or verify clean graceful degradation.)
4. Summarize the MCP endpoints, registered tools, and exact `.env` snippet to swap between Ollama and Gemini.