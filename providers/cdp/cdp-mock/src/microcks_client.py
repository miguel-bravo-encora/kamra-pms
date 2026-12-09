from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


class MicrocksClient:
    def __init__(self, base_url: str, specs_dir: str = "/app/specs") -> None:
        self.specs_dir = Path(specs_dir)
        self.client = httpx.AsyncClient(base_url=f"{base_url.rstrip('/')}/", timeout=30)
        self.routes: dict[str, list[dict[str, Any]]] = {}
        self.prefixes: dict[str, str] = {}
        self.loaded_specs: list[str] = []
        self.services: list[dict[str, Any]] = []

    async def close(self) -> None:
        await self.client.aclose()

    async def reload(self, *, retry: bool = False) -> None:
        attempts = 12 if retry else 1
        last_error: httpx.HTTPError | None = None
        for attempt in range(attempts):
            try:
                await self._import_specs()
                await self._load_catalog()
                return
            except httpx.HTTPError as error:
                last_error = error
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(2 + attempt, 10))
        if last_error:
            raise last_error

    async def reachable(self) -> bool:
        try:
            response = await self.client.get("api/services")
            response.raise_for_status()
            return True
        except httpx.HTTPError:
            return False

    def resolve(self, vendor: str, method: str, path: str) -> str | None:
        for route in self.routes.get(vendor, []):
            if route["method"] == method.upper() and route["regex"].fullmatch(path):
                return f"{route['prefix']}{path}"
        return self.prefixes.get(vendor)

    async def _import_specs(self) -> None:
        files = sorted(
            path for path in self.specs_dir.iterdir()
            if path.is_file() and path.suffix.lower() in {".yaml", ".yml", ".json"}
        ) if self.specs_dir.exists() else []
        for path in files:
            is_postman = "postman_collection" in path.name.lower()
            content_type = "application/json" if path.suffix.lower() == ".json" else "application/yaml"
            response = await self.client.post(
                "api/artifact/upload",
                params={"mainArtifact": str(not is_postman).lower()},
                files={"file": (path.name, path.read_bytes(), content_type)},
            )
            response.raise_for_status()
        self.loaded_specs = [path.name for path in files]

    async def _load_catalog(self) -> None:
        response = await self.client.get("api/services")
        response.raise_for_status()
        body = response.json()
        self.services = body if isinstance(body, list) else body.get("services", [])
        self.routes.clear()
        self.prefixes.clear()
        paths = sorted(self.specs_dir.iterdir()) if self.specs_dir.exists() else []
        for file_path in paths:
            if not file_path.is_file() or file_path.suffix.lower() not in {".yaml", ".yml", ".json"}:
                continue
            if "postman_collection" in file_path.name.lower():
                continue
            document = self._read_spec(file_path)
            info = document.get("info") or {}
            vendors = document.get("x-lab-vendors") or [
                document.get("x-lab-vendor") or info.get("x-lab-vendor") or ""
            ]
            vendors = [str(vendor).lower() for vendor in vendors if vendor]
            if not vendors:
                continue
            vendor = vendors[0]
            name = str(info.get("title") or vendor)
            version = str(info.get("version") or "1.0")
            service = next(
                (item for item in self.services
                 if str(item.get("name") or item.get("serviceName") or "") == name
                 and str(item.get("version") or "") == version),
                {},
            )
            service_name = str(service.get("name") or service.get("serviceName") or name)
            service_version = str(service.get("version") or version)
            prefix = f"rest/{quote(service_name, safe='')}/{quote(service_version, safe='')}"
            for vendor_alias in vendors:
                self.prefixes[vendor_alias] = prefix
            for operation_path, methods in (document.get("paths") or {}).items():
                for method, operation in methods.items():
                    if method.lower() in HTTP_METHODS and isinstance(operation, dict):
                        for vendor_alias in vendors:
                            self.routes.setdefault(vendor_alias, []).append(
                                {
                                    "method": method.upper(),
                                    "regex": self._path_regex(str(operation_path)),
                                    "prefix": prefix,
                                }
                            )

    @staticmethod
    def _read_spec(path: Path) -> dict[str, Any]:
        if path.suffix.lower() == ".json":
            return json.loads(path.read_text())
        document = yaml.safe_load(path.read_text())
        return document if isinstance(document, dict) else {}

    @staticmethod
    def _path_regex(path: str) -> re.Pattern[str]:
        pattern = re.sub(r"\{[^}/]+\}", r"[^/]+", path)
        return re.compile(f"{pattern}/?")
