"""裸 JSON-RPC 冒烟测试：不依赖 MCP 客户端库，直接打 streamable-http 端点。"""

from __future__ import annotations

import json
import sys

import httpx

URL = "http://127.0.0.1:18060/mcp"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def _parse(resp: httpx.Response):
    ct = resp.headers.get("content-type", "")
    if "text/event-stream" in ct:
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise RuntimeError(f"SSE 里没有 data: {resp.text[:400]}")
    return resp.json()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    with httpx.Client(timeout=120.0) as c:
        r = c.post(
            URL,
            headers=HEADERS,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke", "version": "0"},
                },
            },
        )
        print("initialize:", r.status_code, r.headers.get("mcp-session-id"))
        sid = r.headers.get("mcp-session-id")
        print(json.dumps(_parse(r), ensure_ascii=False)[:400])
        h = dict(HEADERS)
        if sid:
            h["Mcp-Session-Id"] = sid

        c.post(URL, headers=h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})

        r = c.post(URL, headers=h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = _parse(r)["result"]["tools"]
        print("\ntools:", [t["name"] for t in tools])

        r = c.post(
            URL,
            headers=h,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "zhihu_status", "arguments": {}}},
        )
        print("\nzhihu_status ->")
        print(json.dumps(_parse(r), ensure_ascii=False, indent=2)[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
