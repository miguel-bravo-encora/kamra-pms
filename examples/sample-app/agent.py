from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastmcp import Client
from openai import APIError, AsyncOpenAI

load_dotenv(Path(__file__).with_name(".env"))

SYSTEM_PROMPT = """You are the hospitality concierge for The Grand Budapest Hotel (PROP-BUDAPEST)
and The Continental Hotel (PROP-CONTINENTAL). Guest identifiers are provided by the guest,
the PMS, or the CDP.

Always call cdp__get_guest_profile before recommending promotions or other marketing actions.
If suppress_promos is true or service_recovery_flag is true, do not recommend a promotion.
Only state facts returned by tools. Never invent reservation IDs, guest names, folio totals,
availability, or other facts. If a tool is unavailable or its result does not contain a fact,
say so clearly.
"""


def _server_urls() -> dict[str, str]:
    return {
        "pms": os.getenv("MCP_PMS_URL", "http://mcp-pms.localhost:8080/mcp"),
        "cdp": os.getenv("MCP_CDP_URL", "http://mcp-cdp.localhost:8080/mcp"),
    }


def _tool_schema(tool: Any) -> dict[str, Any]:
    name = getattr(tool, "name", None) or tool.get("name")
    description = getattr(tool, "description", None) or tool.get("description", "")
    input_schema = (
        getattr(tool, "inputSchema", None)
        or getattr(tool, "input_schema", None)
        or (tool.get("inputSchema") if isinstance(tool, dict) else None)
        or {"type": "object", "properties": {}}
    )
    return {
        "name": name,
        "description": description,
        "parameters": input_schema,
    }


def _extract_tool_result(result: Any) -> Any:
    for attribute in ("structured_content", "data"):
        value = getattr(result, attribute, None)
        if value is not None:
            return value
    content = getattr(result, "content", None)
    if content:
        texts = []
        for item in content:
            text = getattr(item, "text", None)
            if text is not None:
                texts.append(text)
        if texts:
            parsed = []
            for text in texts:
                try:
                    parsed.append(json.loads(text))
                except (TypeError, json.JSONDecodeError):
                    parsed.append(text)
            return parsed[0] if len(parsed) == 1 else parsed
    if isinstance(result, dict):
        return result
    return str(result)


async def discover_mcp_tools() -> dict[str, Any]:
    llm_base_url = os.getenv("LLM_BASE_URL", "").strip()
    llm_model = os.getenv("LLM_MODEL", "").strip()
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    mode = "live" if llm_base_url and llm_model and provider != "stub" else "stub"

    server_status: dict[str, Any] = {}
    for namespace, url in _server_urls().items():
        try:
            async with Client(url) as client:
                tools = await client.list_tools()
            tool_names = [getattr(tool, "name", None) or tool.get("name") for tool in tools]
            server_status[namespace] = {
                "url": url,
                "connected": True,
                "tools": [name for name in tool_names if name],
            }
        except Exception:
            server_status[namespace] = {"url": url, "connected": False, "tools": []}

    return {
        "mode": mode,
        "model": llm_model,
        "llm_base_url": llm_base_url,
        "mcp_servers": server_status,
    }


async def _discover_for_chat() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    openai_tools: list[dict[str, Any]] = []
    tool_routes: dict[str, Any] = {}

    for namespace, url in _server_urls().items():
        try:
            client = Client(url)
            await client.__aenter__()
            tools = await client.list_tools()
            for tool in tools:
                schema = _tool_schema(tool)
                bare_name = schema["name"]
                namespaced_name = f"{namespace}__{bare_name}"
                openai_tools.append({
                    "type": "function",
                    "function": {
                        "name": namespaced_name,
                        "description": schema["description"],
                        "parameters": schema["parameters"],
                    },
                })
                tool_routes[namespaced_name] = (namespace, bare_name, client)
        except Exception:
            continue

    return openai_tools, tool_routes


def _stub_response() -> dict[str, Any]:
    return {
        "reply": (
            "[Stub mode] The chat is not configured. Set LLM_BASE_URL and LLM_MODEL "
            "(and an API key if required), or set LLM_PROVIDER=stub to keep this fallback."
        ),
        "tool_calls": [],
    }


async def chat_with_tools(messages: list[dict[str, str]]) -> dict[str, Any]:
    base_url = os.getenv("LLM_BASE_URL", "").strip()
    model = os.getenv("LLM_MODEL", "").strip()
    api_key = os.getenv("LLM_API_KEY", "").strip() or "not-required"
    if os.getenv("LLM_PROVIDER", "").strip().lower() == "stub" or not base_url or not model:
        return _stub_response()

    openai_tools, tool_routes = await _discover_for_chat()
    if not openai_tools:
        return {
            "reply": "Both MCP servers are offline. Start the lab MCP services and try again.",
            "tool_calls": [],
        }

    client = AsyncOpenAI(base_url=base_url, api_key=api_key)
    conversation = [{"role": "system", "content": SYSTEM_PROMPT}, *messages]
    trace: list[dict[str, Any]] = []

    try:
        max_rounds = max(1, int(os.getenv("LLM_MAX_TOOL_ROUNDS", "5")))
    except ValueError:
        max_rounds = 5

    open_clients: list[Any] = []
    for route in tool_routes.values():
        mcp_client = route[2]
        if mcp_client not in open_clients:
            open_clients.append(mcp_client)

    try:
        for _ in range(max_rounds):
            try:
                response = await client.chat.completions.create(
                    model=model,
                    messages=conversation,
                    tools=openai_tools,
                )
            except APIError as error:
                return {
                    "reply": f"LLM request failed: {error.message}",
                    "tool_calls": trace,
                }
            choice = response.choices[0]
            assistant_message = choice.message
            tool_calls = getattr(assistant_message, "tool_calls", None)
            if not tool_calls:
                return {"reply": assistant_message.content or "", "tool_calls": trace}

            reconstructed_tool_calls = []
            for call in tool_calls:
                if hasattr(call, "model_dump"):
                    tool_call_dict = call.model_dump(
                        exclude_none=True,
                        mode="json",
                    )
                else:
                    tool_call_dict = {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }

                reconstructed_tool_calls.append(tool_call_dict)

            conversation.append({
                "role": "assistant",
                "content": assistant_message.content,
                "tool_calls": reconstructed_tool_calls,
            })

            for call in tool_calls:
                namespaced_name = call.function.name
                route = tool_routes.get(namespaced_name)
                if not route:
                    result = {"error": f"Unknown MCP tool: {namespaced_name}"}
                    resolution = "unknown"
                    upstream = "none"
                else:
                    _namespace, bare_name, mcp_client = route
                    try:
                        arguments = json.loads(call.function.arguments or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    try:
                        mcp_result = await mcp_client.call_tool(bare_name, arguments)
                        result = _extract_tool_result(mcp_result)
                    except Exception as error:
                        result = {"error": str(error)}
                        mcp_result = None
                    lab_meta = result.get("lab_meta", {}) if isinstance(result, dict) else {}
                    resolution = lab_meta.get("x-lab-resolution", "unknown")
                    upstream = lab_meta.get("x-lab-upstream", "none")

                trace.append({
                    "tool": namespaced_name,
                    "arguments": json.loads(call.function.arguments or "{}")
                    if isinstance(call.function.arguments, str)
                    else call.function.arguments,
                    "resolution": resolution,
                    "upstream": upstream,
                    "result": result,
                })
                conversation.append({
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, default=str),
                })

        final_text = (
            "The tool-call limit was reached before the concierge could produce "
            "a final answer."
        )
        return {"reply": final_text, "tool_calls": trace}
    finally:
        for mcp_client in open_clients:
            await mcp_client.__aexit__(None, None, None)
