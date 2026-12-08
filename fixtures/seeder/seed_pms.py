from __future__ import annotations

import os
from pathlib import Path

from adapters.kamra import KamraAdapter
from common import LOGGER, load_yaml, resolve_offsets, run_seeder


async def main() -> None:
    LOGGER.info("START loading PMS fixtures")
    data_dir = Path(os.environ.get("FIXTURES_DIR", "/app/data"))
    properties = load_yaml(data_dir / "properties.yaml")
    guest_data = load_yaml(data_dir / "guests.yaml")
    scenarios = resolve_offsets(load_yaml(data_dir / "scenarios.yaml"))
    guests = {guest["external_id"]: guest for guest in guest_data["guests"]}
    pms_guest_ids = {
        scenario["guest_ref"]
        for scenario in scenarios["scenarios"]
        for step in scenario["steps"]
        if step["target"] == "pms"
    }

    adapter = KamraAdapter(
        base_url=os.environ.get("PMS_URL", "http://pms.localhost:8080"),
        site=os.environ.get("KAMRA_SITE", "pms.localhost"),
        username=os.environ.get("KAMRA_USER", "Administrator"),
        password=os.environ["KAMRA_ADMIN_PASSWORD"],
    )
    try:
        LOGGER.info("START waiting for PMS and authenticating")
        await adapter.wait_ready()
        LOGGER.info("START seeding PMS inventory")
        await adapter.seed_inventory(properties)
        LOGGER.info("START seeding PMS guests")
        await adapter.seed_guests([guests[guest_id] for guest_id in sorted(pms_guest_ids)])
        LOGGER.info("START replaying PMS scenarios")
        await adapter.run_scenarios(scenarios["scenarios"], guests)
    finally:
        await adapter.close()


if __name__ == "__main__":
    run_seeder("pms", main)