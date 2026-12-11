# Hospitality Lab Sample App

The sample app runs natively on your host and provides a hotel search and booking view, a zero-build API Explorer, and a stubbed Concierge Chat. It calls the vendor facade URLs from `.env`; it does not depend on provider-specific implementation details.

## Run

Start the lab using either provider mode:

```bash
# Live Kamra/Unomi translations with Microcks fallback for unmapped routes
COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock make up

# Standalone Microcks-backed vendor facades
COMPOSE_PROFILES=pms-mock,cdp-mock make up
```

In another terminal, configure and launch the app:

```bash
cp examples/sample-app/.env.example examples/sample-app/.env
make sample-app
```

Open [http://127.0.0.1:3000](http://127.0.0.1:3000). Set `SAMPLE_APP_PORT` in `.env` to change the local port. The chat is intentionally a stub; its response includes a sample tool trace until MCP and LLM orchestration is added in Steps 7–8.

The default **Find a Stay** tab searches live PMS room availability and quotes, and creates real reservations. It requires the live PMS and OPERA facade; mock-only mode does not support booking and displays an error rather than a simulated confirmation. Quotes may change before booking, and the sample does not collect payment. After updating the PMS facade code, rebuild it with `COMPOSE_PROFILES=pms-kamra,pms-mock,cdp-unomi,cdp-mock docker compose up -d --build pms-mock`.

To point a vendor client at a real API, set its `*_BASE_URL` in the local `.env` to that API's base URL and configure any required provider credentials through the appropriate client/environment settings. Keep credentials out of version control.

## API routes

Vendor routes return `{ request, status, headers, body }`, with `x-lab-resolution`, `x-lab-upstream`, and `x-lab-vendor` in `headers`. Connection failures return structured JSON with HTTP 502.

| Method | Route | Action |
| --- | --- | --- |
| `GET` | `/api/stays/availability?hotel_id=PROP-CONTINENTAL&arrival=YYYY-MM-DD&departure=YYYY-MM-DD&adults=2` | Search live room availability |
| `POST` | `/api/stays/bookings` | Create a live reservation with stay, guest, room type, and booking key |
| `GET` | `/api/vendors/opera/reservations?hotel_id=PROP-CONTINENTAL` | List reservations |
| `GET` | `/api/vendors/opera/housekeeping-status?hotel_id=PROP-CONTINENTAL` | Housekeeping fallback demo |
| `POST` | `/api/vendors/opera/check-in` | Check in; JSON body: `hotel_id`, `reservation_id` |
| `POST` | `/api/vendors/opera/charges` | Post a charge; JSON body: `hotel_id`, `reservation_id`, `amount`, `description` |
| `POST` | `/api/vendors/mews/customers` | Get customers |
| `GET` | `/api/vendors/rudderstack/profiles/{user_id}/traits` | Get profile traits and segments |
| `POST` | `/api/vendors/rudderstack/track` | Track event; JSON body: `user_id`, `event_name`, optional `properties` |
| `GET` | `/api/vendors/amperity/segments` | List Amperity segments |
| `GET` | `/api/bridge/events/recent` | Read the Sync Bridge event feed |
| `GET` | `/api/chat/config` | Report chat mode and configured MCP URLs |
| `POST` | `/api/chat` | Return the stub reply and example tool trace |
