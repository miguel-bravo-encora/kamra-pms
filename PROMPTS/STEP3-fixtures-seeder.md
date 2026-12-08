# STEP 3: Build the Split API-Driven Fixtures Seeders (PMS & CDP)

## Context
Read `AGENTS.md` first to follow the repository conventions, zero-DB-coupling rule, and adapter architecture.

The canonical YAML fixtures are already in place at:
- `fixtures/data/properties.yaml`
- `fixtures/data/guests.yaml`
- `fixtures/data/scenarios.yaml`

We are building the containerized seeder (`fixtures/seeder/`) as **two separate, independently runnable scripts** that both read from `fixtures/data/`:
1. `seed_pms.py` — seeds the active PMS (Kamra) with properties, rooms, rate plans, ancillary items, guests, and `target: pms` scenario actions.
2. `seed_cdp.py` — seeds the active CDP (Apache Unomi) with segment definitions, guest profiles, and `target: cdp` scenario events.

*(The live `sync-bridge` will be built in Step 4 and tested against manual post-seed changes, so these two scripts establish the clean baseline world.)*

---

## Objectives

### 1. Discover Kamra's Exact REST Schema First
Before writing any adapter code:
- Inspect `providers/pms/kamra/repo` (and/or query the live running Kamra instance via Caddy) to identify the exact Frappe DocTypes, required fields, authentication method (API Key/Secret or `/api/method/login` session cookie), and REST endpoints (`/api/resource/<DocType>`) for:
  - Properties / Hotels (and Company/Branch prerequisites if required by Kamra)
  - Room Types and physical Rooms
  - Rate Plans and Ancillary/Folio Items
  - Guests / Customers
  - Bookings / Reservations (including `confirmed`, `checked_in`, `checked_out` transitions and folio charges)
- **Strict Rule (from `AGENTS.md`):** Communicate exclusively via Kamra's HTTP/REST API. Do **not** write directly to MariaDB.

### 2. Implement the Split Seeder Package (`fixtures/seeder/`)
Structure `fixtures/seeder/` using Python + `uv` (`httpx`, `pyyaml`):

```text
fixtures/seeder/
├── Dockerfile
├── pyproject.toml
├── seed_pms.py             # Entrypoint 1: seeds active PMS from YAML fixtures
├── seed_cdp.py             # Entrypoint 2: seeds active CDP from YAML fixtures
├── common.py               # Shared YAML loader, healthcheck waiter, relative date resolver
└── adapters/
    ├── base.py             # Abstract PMSAdapter & CDPAdapter interfaces
    ├── kamra.py            # Translates canonical YAML -> Frappe/Kamra REST API calls
    └── unomi.py            # Registers segments, creates/stitches profiles, posts /cxs/events
```

#### Script 1: `seed_pms.py`
1. Wait for the active PMS health endpoint on `lab-net`.
2. Load `properties.yaml`, `guests.yaml`, and `scenarios.yaml`.
3. Resolve relative offsets (`check_in_offset_days`, `check_out_offset_days`, `offset_hours`) against `datetime.now(timezone.utc)`.
4. Seed properties (`The Grand Budapest Hotel`, `The Continental Hotel`), room types, physical rooms, rate plans, and ancillary items.
5. Seed only guests who appear in at least one `target: pms` step (ensure `GUEST-005` / Michael Scott is **not** created in Kamra so the abandoned-checkout scenario stays CDP-only).
6. Execute all `target: pms` steps from `scenarios.yaml` in order (`create_booking`, `check_in`, `add_folio_charge`, `check_out`).
7. Must be **idempotent**—check existing records by code/email/booking_ref before creating and log `CREATED` vs `SKIPPED (exists)`.

#### Script 2: `seed_cdp.py`
1. Wait for the active CDP health endpoint on `lab-net`.
2. Load `guests.yaml` and `scenarios.yaml`.
3. Resolve relative offsets (`offset_hours`) against `datetime.now(timezone.utc)`.
4. Register all 5 segments in `scenarios.yaml -> cdp_segments` (`luxury-intent`, `in-house-guests`, `abandoned-checkout`, `family-travelers`, `service-recovery`) in Unomi via `POST /cxs/segments`.
5. Replay all `target: cdp` steps from `scenarios.yaml` in order:
   - Post events to Unomi (`/cxs/events` or `/eventcollector`) with resolved timestamps.
   - Apply `traits_update` to the guest's Unomi profile (`POST /cxs/profiles`).
   - When `stitch_identity: true`: attempt a best-effort lookup of the guest's `pms_guest_id` via the active PMS API by `email` (if PMS is reachable) and attach both `external_id` and `pms_guest_id` along with the `anonymous_session_id` onto the Unomi profile. If PMS is unreachable (e.g., running `cdp-unomi` standalone), log a warning and stitch using `external_id` + `email` without failing.
6. Must be **idempotent**—safe to re-run without duplicating profiles or breaking segment definitions.

### 3. Wire into Docker Compose & `Makefile`
- **Root `compose.yml`:**
  - Add a `seeder` service building `./fixtures/seeder`, attached to `lab-net`, with `profiles: ["tools"]`.
  - Mount `./fixtures/data:/app/data:ro`.
  - Pass `PMS_PROVIDER`, `CDP_PROVIDER`, internal URLs (`http://pms-backend:...`, `http://cdp-backend:8181`), and credentials from `.env`.
- **`.env.example` & `.env`:**
  - Add any Kamra API credentials needed (`KAMRA_USER`, `KAMRA_PASSWORD` or `KAMRA_API_KEY`, `KAMRA_API_SECRET`).
- **`Makefile`:**
  - `make seed-pms` -> `docker compose --profile tools run --rm seeder uv run python seed_pms.py`
  - `make seed-cdp` -> `docker compose --profile tools run --rm seeder uv run python seed_cdp.py`
  - `make seed` -> runs `seed-pms` followed by `seed-cdp`

---

## Verification Criteria
Before finishing, verify all of the following:
1. Ensure `COMPOSE_PROFILES=pms-kamra,cdp-unomi make up` is running and healthy.
2. Run `make seed-pms` and confirm it exits `0` with clear `CREATED` logs.
3. Run `make seed-cdp` and confirm it exits `0`, registers all 5 segments, and links Kamra guest IDs into Unomi profiles.
4. Run `make seed` a **second time** to prove both scripts are idempotent (`SKIPPED (exists)` with zero unhandled errors or duplicates).
5. Verify Kamra state via `curl` through Caddy:
   - `The Grand Budapest Hotel` and `The Continental Hotel` exist with their rooms.
   - `BK-1002` (Tony Stark) is actively checked into Room `401` at `The Continental Hotel`.
   - `BK-1003` (Homer Simpson) is confirmed for Room `201` (`DLX-FAMILY`) at `The Grand Budapest Hotel`.
   - `Michael Scott` does **not** exist in Kamra.
6. Verify Unomi state via `curl` through Caddy (and confirm visibility in Unomi UI):
   - All 5 segments (`luxury-intent`, `in-house-guests`, `abandoned-checkout`, `family-travelers`, `service-recovery`) exist in `GET /cdp/cxs/segments`.
   - `GUEST-001` (James Bond) is stitched from `sess_anon_007` with `pms_guest_id`, `lifetime_value: 2620.0`, and belongs to `luxury-intent`.
   - `GUEST-002` (Tony Stark) has `in_house: true`, `lifetime_value: 4350.0`, and belongs to `in-house-guests`.
   - `GUEST-003` (Homer Simpson) has `has_kids: true` and belongs to `family-travelers`.
   - `GUEST-004` (Gregory House) has `service_recovery_flag: true` and belongs to `service-recovery`.
   - `GUEST-005` (Michael Scott) exists in Unomi under `abandoned-checkout` with no PMS booking.
7. Document the discovered Kamra DocType mappings briefly in the final summary (and as comments in `adapters/kamra.py`).