from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from microcks_client import MicrocksClient
from translators.segment_http import SegmentHttpTranslator
from upstream_unomi import UnomiClient

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
LOGGER = logging.getLogger("cdp-mock")
PROXY_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host", "content-length",
    "accept-encoding", "x-lab-vendor", "x-lab-resolution", "x-lab-upstream",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.microcks = MicrocksClient(os.getenv("MICROCKS_URL", "http://microcks:8080"))
    app.state.unomi = UnomiClient(
        os.getenv("CDP_UPSTREAM_URL", "http://cdp.localhost:8080/cdp"),
        os.getenv("UNOMI_SITE", "cdp.localhost"),
        os.getenv("UNOMI_USER", "karaf"),
        os.getenv("UNOMI_PASSWORD", "karaf"),
        os.getenv("UNOMI_THIRDPARTY_KEY", ""),
    )
    try:
        await app.state.microcks.reload(retry=True)
    except httpx.HTTPError:
        LOGGER.warning("Microcks is not ready; catalog import will retry via /_lab/reload", exc_info=True)
    yield
    await app.state.unomi.close()
    await app.state.microcks.close()


app = FastAPI(title="Hospitality Lab CDP Mock", lifespan=lifespan)


@app.middleware("http")
async def lab_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Lab-Resolution", "mock-fallback")
    response.headers.setdefault("X-Lab-Upstream", "none")
    response.headers.setdefault(
        "X-Lab-Vendor", request.headers.get("X-Lab-Vendor", "unknown").lower()
    )
    return response


@app.get("/_lab/health")
async def health(request: Request) -> dict[str, Any]:
    unomi, microcks = await _reachability(request)
    catalog: MicrocksClient = request.app.state.microcks
    return {
        "status": "ok",
        "upstreams": {"unomi": unomi, "microcks": microcks},
        "loaded_specs": catalog.loaded_specs,
        "route_counts": {
            vendor: len(routes) for vendor, routes in catalog.routes.items()
        },
    }


@app.post("/_lab/reload")
async def reload_catalog(request: Request) -> dict[str, Any]:
    catalog: MicrocksClient = request.app.state.microcks
    try:
        await catalog.reload()
    except httpx.HTTPError as error:
        raise HTTPException(
            status_code=503, detail=f"Microcks catalog reload failed: {error}"
        ) from error
    return {
        "loaded_specs": catalog.loaded_specs,
        "services": catalog.services,
        "route_counts": {vendor: len(routes) for vendor, routes in catalog.routes.items()},
    }


@app.api_route(
    "/{path:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
)
async def dispatch(request: Request, path: str) -> Response:
    vendor = request.headers.get("X-Lab-Vendor", "").lower()
    method = request.method.upper()
    request_path = request.url.path
    raw_body = await request.body()
    payload: dict[str, Any] = {}
    if raw_body and method in {"POST", "PUT", "PATCH"}:
        try:
            decoded = json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise HTTPException(status_code=400, detail="Expected a JSON request body") from error
        if not isinstance(decoded, dict):
            raise HTTPException(status_code=400, detail="Expected a JSON object request body")
        payload = decoded

    if vendor in {"rudderstack", "segment"}:
        upstream: UnomiClient = request.app.state.unomi
        translator = SegmentHttpTranslator(upstream)
        if await upstream.reachable():
            try:
                translated = await translator.translate(method, request_path, payload)
            except httpx.TransportError:
                translated = None
            except httpx.HTTPStatusError as error:
                return _error_response(
                    502, f"Unomi rejected the translated request: {error.response.text}",
                    vendor, "unomi", "live",
                )
            except RuntimeError as error:
                return _error_response(502, str(error), vendor, "unomi", "live")
            except (LookupError, ValueError, KeyError) as error:
                return _error_response(422, str(error), vendor, "unomi", "live")
            if translated:
                body, resolution = translated
                return JSONResponse(
                    body,
                    headers=_lab_headers(vendor, "unomi", resolution),
                )

    return await _microcks_fallback(request, vendor, request_path, raw_body)


async def _microcks_fallback(
    request: Request, vendor: str, path: str, body: bytes
) -> Response:
    catalog: MicrocksClient = request.app.state.microcks
    target = catalog.resolve(vendor, request.method, path)
    if not target:
        return _error_response(
            503, f"No Microcks service is registered for vendor '{vendor}'",
            vendor, "none", "mock-fallback",
        )
    headers = {
        key: value for key, value in request.headers.items()
        if key.lower() not in PROXY_HOP_HEADERS
    }
    try:
        upstream_response = await catalog.client.request(
            request.method,
            target,
            params=request.url.query,
            content=body,
            headers=headers,
        )
    except httpx.HTTPError as error:
        return _error_response(
            502, f"Microcks request failed: {error}", vendor, "none", "mock-fallback"
        )
    response_headers = {
        key: value for key, value in upstream_response.headers.items()
        if key.lower() not in PROXY_HOP_HEADERS
    }
    response_headers.update(_lab_headers(vendor, "none", "mock-fallback"))
    return Response(
        content=upstream_response.content,
        status_code=upstream_response.status_code,
        headers=response_headers,
        media_type=upstream_response.headers.get("content-type"),
    )


async def _reachability(request: Request) -> tuple[bool, bool]:
    unomi: UnomiClient = request.app.state.unomi
    catalog: MicrocksClient = request.app.state.microcks
    return await unomi.reachable(), await catalog.reachable()


def _lab_headers(vendor: str, upstream: str, resolution: str) -> dict[str, str]:
    return {
        "X-Lab-Resolution": resolution,
        "X-Lab-Upstream": upstream,
        "X-Lab-Vendor": vendor or "unknown",
    }


def _error_response(
    status_code: int,
    detail: str,
    vendor: str,
    upstream: str,
    resolution: str,
) -> JSONResponse:
    return JSONResponse(
        {"detail": detail},
        status_code=status_code,
        headers=_lab_headers(vendor, upstream, resolution),
    )
