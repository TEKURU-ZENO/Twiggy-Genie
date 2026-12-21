"""Lightweight Streamable HTTP MCP client shared by Genie and evals/http_traps.py.

Speaks raw JSON-RPC 2.0 to `{base_url}/mcp/` with Bearer auth, `Accept: application/json,
text/event-stream`, JSON or SSE response decoding, and `structuredContent` -> text fallback.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx


@dataclass
class MCPCallResult:
    ok: bool
    payload: Dict[str, Any]
    status_code: int = 200
    is_error: bool = False
    raw: Optional[Dict[str, Any]] = None


def _decode_rpc_body(resp: httpx.Response) -> Dict[str, Any]:
    ct = (resp.headers.get("content-type") or "").lower()
    text = resp.text.strip()
    if not text:
        return {}
    if "text/event-stream" in ct or text.startswith("event:") or text.startswith("data:"):
        last_json: Dict[str, Any] = {}
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        last_json = parsed
                except json.JSONDecodeError:
                    continue
        return last_json
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"result": parsed}
    except json.JSONDecodeError:
        return {"raw_text": text}


def _extract_tool_payload(result_obj: Dict[str, Any]) -> Dict[str, Any]:
    sc = result_obj.get("structuredContent") or result_obj.get("structured_content")
    if isinstance(sc, dict):
        return sc
    content = result_obj.get("content") or []
    if isinstance(content, list) and content:
        first = content[0]
        if isinstance(first, dict) and isinstance(first.get("text"), str):
            try:
                parsed = json.loads(first["text"])
                return parsed if isinstance(parsed, dict) else {"result": parsed}
            except json.JSONDecodeError:
                return {"text": first["text"]}
    return result_obj


class MCPHttpClient:
    """Stateless Streamable HTTP client for `/mcp/`."""

    def __init__(
        self,
        base_url: str,
        token: Optional[str] = None,
        *,
        timeout: float = 15.0,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.mcp_url = f"{self.base_url}/mcp/"
        self.token = token
        self.timeout = timeout
        self._external_client = client
        self._rpc_id = 0

    def _headers(self, token_override: Optional[str] = None) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        tok = self.token if token_override is None else token_override
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        return headers

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    async def _post(
        self,
        body: Dict[str, Any],
        *,
        token_override: Optional[str] = None,
    ) -> httpx.Response:
        if self._external_client is not None:
            return await self._external_client.post(
                self.mcp_url,
                json=body,
                headers=self._headers(token_override),
                timeout=self.timeout,
            )
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await client.post(
                self.mcp_url,
                json=body,
                headers=self._headers(token_override),
            )

    async def initialize(self, *, token_override: Optional[str] = None) -> httpx.Response:
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "twiggy-genie-client", "version": "0.1.0"},
            },
        }
        resp = await self._post(req, token_override=token_override)
        if resp.status_code == 200:
            notif = {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            }
            await self._post(notif, token_override=token_override)
        return resp

    async def list_tools(self, *, token_override: Optional[str] = None) -> tuple[int, List[str], Dict[str, Any]]:
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/list",
            "params": {},
        }
        resp = await self._post(req, token_override=token_override)
        body = _decode_rpc_body(resp)
        tools = body.get("result", {}).get("tools", []) if isinstance(body.get("result"), dict) else []
        names = [t.get("name", "") for t in tools if isinstance(t, dict)]
        return resp.status_code, names, body

    async def call_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        token_override: Optional[str] = None,
    ) -> MCPCallResult:
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {
                "name": name,
                "arguments": arguments or {},
            },
        }
        resp = await self._post(req, token_override=token_override)
        if resp.status_code >= 400:
            try:
                err_body = resp.json()
            except Exception:
                err_body = {"message": resp.text}
            return MCPCallResult(ok=False, payload=err_body, status_code=resp.status_code, is_error=True, raw=err_body)

        decoded = _decode_rpc_body(resp)
        if "error" in decoded:
            err_obj = decoded["error"]
            return MCPCallResult(
                ok=False,
                payload=err_obj if isinstance(err_obj, dict) else {"message": str(err_obj)},
                status_code=resp.status_code,
                is_error=True,
                raw=decoded,
            )

        res_obj = decoded.get("result", {}) if isinstance(decoded.get("result"), dict) else {}
        is_err = bool(res_obj.get("isError") or res_obj.get("is_error"))
        payload = _extract_tool_payload(res_obj)
        return MCPCallResult(
            ok=not is_err,
            payload=payload,
            status_code=resp.status_code,
            is_error=is_err,
            raw=decoded,
        )
