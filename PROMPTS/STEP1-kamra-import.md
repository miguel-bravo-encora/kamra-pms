# STEP 1: Migrate Kamra PMS into Hospitality Lab

## Context
Read `AGENTS.md` first to understand the repository conventions, Docker Compose profile architecture, and gateway rules.

We are **moving** an existing, working Kamra PMS instance into `hospitality-lab` so there is only **one** local copy and one running stack:
- **Current Local Path:** `/Users/miguelbravo/Projects/kamra-pms`
- **GitHub Remote:** `https://github.com/miguel-bravo-encora/kamra-pms`
- **Target Path in Lab:** `providers/pms/kamra/repo`

---

## Objectives

### 1. Stop the Old Instance & Inspect Local State
- Check if any containers from `/Users/miguelbravo/Projects/kamra-pms` are currently running and stop them (`docker compose down`, keeping volumes intact for now in case we need to inspect them).
- Inspect `/Users/miguelbravo/Projects/kamra-pms` for:
  - Uncommitted changes or local branches (`git status`).
  - Existing `.env`, `docker-compose.yml`, or local override files so we preserve the working configuration.

### 2. Move the Directory & Register as a Git Submodule
- Initialize git in `hospitality-lab` if not already initialized.
- Move the existing repo directly into the lab (do **not** clone a second copy):
  ```bash
  mv /Users/miguelbravo/Projects/kamra-pms providers/pms/kamra/repo
  ```
- Register the moved directory as a git submodule so Git absorbs its `.git` directory into `.git/modules/` while preserving local files and state:
  ```bash
  git submodule add [https://github.com/miguel-bravo-encora/kamra-pms](https://github.com/miguel-bravo-encora/kamra-pms) providers/pms/kamra/repo
  ```
- Verify `/Users/miguelbravo/Projects/kamra-pms` no longer exists and `git submodule status` tracks `providers/pms/kamra/repo`.

### 3. Configure `providers/pms/kamra/compose.yml`
- Using the working configuration inside `providers/pms/kamra/repo` as the reference, create a clean, self-contained `providers/pms/kamra/compose.yml` that builds/runs Kamra from `./repo`.
- **Profile:** Tag every service in this file with:
  ```yaml
  profiles: ["pms-kamra"]
  ```
- **Networking:** Attach the services to the shared lab network (`lab-net`). Give the main Kamra HTTP service a predictable network alias (`pms-backend`) so the gateway, `sync-bridge`, and `pms-mcp` can reach it uniformly.
- **Host Ports:** Avoid binding unnecessary host ports directly on Kamra, MariaDB, or Redis—expose Kamra through the Caddy gateway instead (only keep a debug port if strictly required by Frappe's site/host header routing, and document why).
- **Volumes:** Use named Docker volumes prefixed with `kamra_` so `make reset` can cleanly wipe state.

### 4. Bootstrap the Lab Core (`compose.yml`, `gateway/Caddyfile`, `.env.example`, `Makefile`)
- **Root `compose.yml`:**
  - Define the shared `lab-net` bridge network.
  - Use top-level `include:` to load `providers/pms/kamra/compose.yml`.
  - Add the `gateway` service (`caddy:2-alpine`) mounting `./gateway/Caddyfile` and exposing port `8080` (configurable via `LAB_PORT` in `.env`).
- **`gateway/Caddyfile`:**
  - Route traffic to `pms-backend` on `lab-net`.
  - Note: Frappe/ERPNext often expects specific `Host` headers or root-path `/` routing for assets and APIs. If `/pms/*` path-stripping breaks Frappe's UI/assets, configure Caddy with a clean local port or subdomain (e.g., `:8081` or `pms.localhost:8080`) and document it clearly.
- **`.env.example` & `.env`:**
  - Add `COMPOSE_PROFILES=pms-kamra`, `PMS_PROVIDER=kamra`, `LAB_PORT=8080`, and any required Kamra/Frappe environment variables migrated from the old `.env` (using safe defaults in `.env.example`).
- **`Makefile`:**
  - Implement clean targets:
    - `make up` — `docker compose up -d`
    - `make down` — `docker compose down`
    - `make logs` — `docker compose logs -f`
    - `make reset` — `docker compose down -v`
    - `make status` — `docker compose ps`

---

## Verification Criteria
Before finishing, verify the following:
1. `/Users/miguelbravo/Projects/kamra-pms` has been moved and no duplicate Kamra containers are running.
2. `git submodule status` shows `providers/pms/kamra/repo` cleanly tracked.
3. `docker compose --profile pms-kamra config` validates with zero errors.
4. `COMPOSE_PROFILES=pms-kamra make up` brings up Kamra, its dependencies, and Caddy cleanly.
5. Sending a `curl` request through Caddy reaches Kamra's API/health endpoint (e.g., `/api/method/ping` returning `pong`).
6. Summarize the exact URLs, credentials (if any), and any Frappe-specific routing quirks encountered.