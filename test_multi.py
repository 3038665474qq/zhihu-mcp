"""连续多次调用，验证 Playwright 线程绑定问题是否消除。

MCP 每次工具调用可能落在 anyio 线程池的不同线程；Playwright sync API 只能在同一线程用。
所以「连续 N 次调用都成功」才是真通过，单次成功说明不了问题。

用法：
    python test_multi.py                 # 只连续检查 5 次登录态
    python test_multi.py some_article.md # 再额外测一次 zhihu_convert
"""

from __future__ import annotations

import json
import sys

import httpx

URL = "http://127.0.0.1:18060/mcp"
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def parse(resp: httpx.Response):
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise RuntimeError("no data in SSE")
    return resp.json()


class Client:
    def __init__(self):
        self.c = httpx.Client(timeout=600.0)
        r = self.c.post(URL, headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "multi", "version": "0"}}})
        self.h = dict(HEADERS)
        sid = r.headers.get("mcp-session-id")
        if sid:
            self.h["Mcp-Session-Id"] = sid
        self.c.post(URL, headers=self.h, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.n = 0

    def call(self, name: str, args: dict | None = None) -> dict:
        self.n += 1
        r = self.c.post(URL, headers=self.h, json={
            "jsonrpc": "2.0", "id": self.n, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}})
        body = parse(r)
        text = body["result"]["content"][0]["text"]
        return json.loads(text)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    cli = Client()
    ok = 0
    for i in range(5):
        out = cli.call("zhihu_status")
        print(f"status #{i + 1}: ok={out.get('ok')} logged_in={out.get('logged_in')} err={out.get('error', '')[:80]}")
        ok += bool(out.get("ok"))
    total = 5
    if len(sys.argv) > 1:
        total += 1
        out = cli.call("zhihu_convert", {"md_path": sys.argv[1]})
        print(f"convert: ok={out.get('ok')} segments={out.get('segments')} images={out.get('images')}")
        ok += bool(out.get("ok"))
    print(f"\n{ok}/{total} 次成功")
    return 0 if ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
