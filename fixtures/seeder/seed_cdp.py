from __future__ import annotations

import os
from pathlib import Path

from adapters.unomi import UnomiAdapter
from common import LOGGER, load_yaml, resolve_offsets, run_seeder


async def main() -> None:
    LOGGER.info("START loading CDP fixtures")
    data_dir = Path(os.environ.get("FIXTURES_DIR", "/app/data"))
    guest_data = load_yaml(data_dir / "guests.yaml")
    scenarios = resolve_offsets(load_yaml(data_dir / "scenarios.yaml"))
    guests = {guest["external_id"]: guest for guest in guest_data["guests"]}

    adapter = UnomiAdapter(
        base_url=os.environ.get("CDP_URL", "http://cdp.localhost:8080/cdp"),
        site=os.environ.get("UNOMI_SITE", "cdp.localhost"),
        username=os.environ.get("UNOMI_USER", "karaf"),
        password=os.environ.get("UNOMI_PASSWORD", "karaf"),
        pms_url=os.environ.get("PMS_URL", "http://pms.localhost:8080"),
        pms_site=os.environ.get("KAMRA_SITE", "pms.localhost"),
        pms_username=os.environ.get("KAMRA_USER", "Administrator"),
        pms_password=os.environ.get("KAMRA_ADMIN_PASSWORD", ""),
        thirdparty_key=os.environ.get(
            "UNOMI_THIRDPARTY_KEY", "670c26d1cc413346c3b2fd9ce65dab41"
        ),
    )
    try:
        LOGGER.info("START waiting for CDP")
        await adapter.wait_ready()
        LOGGER.info("START registering CDP segments")
        await adapter.register_segments(scenarios["cdp_segments"])
        LOGGER.info("START replaying CDP scenarios")
        await adapter.run_scenarios(scenarios["scenarios"], guests)
    finally:
        await adapter.close()


if __name__ == "__main__":
    run_seeder("cdp", main)