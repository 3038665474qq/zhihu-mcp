"""知乎发布 MCP server（MCP 2.x / MCPServer）。

传输：streamable-http，默认 http://127.0.0.1:18060/mcp
为什么不是 stdio：Playwright 需要拉起真正（有头）的 Chrome，Chrome 要创建命名管道做 IPC。
在受限沙箱里跑会直接 EPERM，所以这个 server 必须由你在普通终端里启动（或用 start-server.cmd），
DSH 只作为客户端连过来。

工具：
  zhihu_status   登录态检查
  zhihu_login    打开浏览器扫码登录（登录态存进 .profile）
  zhihu_convert  只做 md -> 知乎富文本转换，出预览文件
  zhihu_draft    转换 + 填进知乎编辑器，停在草稿（推荐，唯一的写入路径）
  zhihu_open     确保浏览器实例可用并打开写作页
  zhihu_restart  关掉重开浏览器（浏览器被手动关闭/卡死时用）
  zhihu_fetch    按 URL 抓取知乎文章/回答的标题、作者、时间与正文

启动即预启动浏览器实例（_prewarm）：服务起来时就把 Chrome 拉起来并验证登录态，
不用等第一个工具调用。浏览器操作全部固定在一条线程（Playwright 同步 API 的线程绑定）。

健壮性：用户随时可能手动关掉那个 Chrome 窗口。所有工具都通过 _run() 调用，
失败时自动丢弃失效的浏览器实例、重开一次再重试，绝不把 TargetClosedError 抛给客户端。
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# Playwright / Chrome 的临时目录必须可写，且别落在系统 TEMP（部分沙箱下会被拒）
TMP = ROOT / ".tmp"
TMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(TMP)
os.environ["TMP"] = str(TMP)
os.environ.setdefault("PYTHONUTF8", "1")
if Path(r"C:\Program Files\nodejs\node.exe").exists():
    os.environ.setdefault("PLAYWRIGHT_NODEJS_PATH", r"C:\Program Files\nodejs\node.exe")
import site  # noqa: E402
_venv_sp = ROOT / ".venv" / "Lib" / "site-packages"
if _venv_sp.is_dir():
    site.addsitedir(str(_venv_sp))
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402

from zhihu_convert import convert as md_convert  # noqa: E402
from zhihu_browser import ZhihuBot  # noqa: E402

HOST = "127.0.0.1"
PORT = int(os.environ.get("ZHIHU_MCP_PORT", "18060"))

srv = MCPServer(
    "zhihu",
    instructions=(
        "把本地 Markdown 发到知乎专栏。默认只填草稿、不自动发布；"
        "首次使用先调 zhihu_login 扫码；浏览器被关掉后调 zhihu_restart。"
    ),
)

_bot: ZhihuBot | None = None
_lock = threading.Lock()
# Playwright 的同步 API 绑定创建它的线程；MCP 的同步工具跑在 anyio 线程池里，
# 每次可能落到不同线程，第二次调用就会报「Sync API inside the asyncio loop」。
# 所以所有浏览器操作只走这一条固定线程。
_BROWSER = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="zhihu-browser")


def _on_browser(fn):
    return _BROWSER.submit(fn).result()


def _get_bot() -> ZhihuBot:
    global _bot
    if _bot is None:
        _bot = ZhihuBot()
    _bot.start()
    return _bot


def _close_bot() -> None:
    global _bot
    try:
        if _bot:
            _bot.close()
    finally:
        _bot = None


def _reset_bot() -> None:
    _on_browser(_close_bot)


def _run(fn, retries: int = 1):
    """执行一次浏览器操作；浏览器/页面失效时丢弃实例、重开再试。"""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return _on_browser(lambda: fn(_get_bot()))
        except Exception as exc:  # noqa: BLE001
            last = exc
            print(f"[run] 第 {attempt + 1} 次失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            _reset_bot()
    raise last  # type: ignore[misc]


def _dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _fail(tool: str, exc: Exception) -> str:
    print(f"[{tool}] {traceback.format_exc()}", file=sys.stderr)
    return _dumps(
        {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "hint": "浏览器可能被关掉了：再试一次会自动重开；仍失败就调 zhihu_restart，或重启 start-server.cmd。",
        }
    )


def _prewarm(retries: int = 3, delay_s: float = 2.0) -> None:
    """服务启动时就把浏览器实例拉起来并验证，而不是等第一个工具调用。

    这样「服务起来了」= 「浏览器实例可用」，不会出现服务在、浏览器半死的情况。
    """
    for attempt in range(1, retries + 1):
        try:
            with _lock:
                info = _run(lambda bot: {"url": bot.page.url, "logged_in": bot.has_login()})
            print(f"[zhihu-mcp] 浏览器实例就绪（第 {attempt} 次尝试）：{info}", file=sys.stderr)
            return
        except Exception:  # noqa: BLE001
            print(f"[zhihu-mcp] 第 {attempt} 次预启动失败：\n{traceback.format_exc()}", file=sys.stderr)
            time.sleep(delay_s)
    print("[zhihu-mcp] 预启动放弃；第一个工具调用时会再试。", file=sys.stderr)


@srv.tool(title="打开写作页")
def zhihu_open() -> str:
    """确保浏览器实例可用，打开知乎写作页并置前（不填任何内容）。"""
    with _lock:
        try:
            def go(bot: ZhihuBot):
                bot.open_write()
                bot.page.bring_to_front()
                return {
                    "ok": True,
                    "url": bot.page.url,
                    "logged_in": bot.has_login(),
                    "profile": str(bot.profile_dir),
                }
            return _dumps(_run(go))
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_open", exc)


@srv.tool(title="检查知乎登录态")
def zhihu_status() -> str:
    """检查 profile 里是否还有有效的知乎登录态（z_c0 cookie）。"""
    with _lock:
        try:
            return _dumps(_run(lambda bot: {
                "ok": True,
                "logged_in": bot.has_login(),
                "profile": str(bot.profile_dir),
            }))
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_status", exc)


@srv.tool(title="知乎扫码登录")
def zhihu_login(timeout_s: int = 600) -> str:
    """打开一个真实 Chrome 窗口，等用户扫码登录知乎；成功后登录态落到 .profile。

    timeout_s: 等待扫码的秒数，默认 600。
    """
    with _lock:
        try:
            def go(bot: ZhihuBot):
                bot.page.bring_to_front()
                return {"ok": True, "logged_in": bot.ensure_login(timeout_s),
                        "profile": str(bot.profile_dir)}
            return _dumps(_run(go))
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_login", exc)


@srv.tool(title="重开浏览器")
def zhihu_restart() -> str:
    """丢弃当前浏览器实例并重新拉起一个（登录态保存在 profile 里，不会丢）。"""
    with _lock:
        try:
            _reset_bot()
            return _dumps(_run(lambda bot: {"ok": True, "logged_in": bot.has_login(),
                                            "profile": str(bot.profile_dir)}))
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_restart", exc)


@srv.tool(title="Markdown 转知乎富文本")
def zhihu_convert(
    md_path: str,
    title: str | None = None,
    out_dir: str | None = None,
) -> str:
    """把 Markdown 转成知乎编辑器能吃的富文本计划，生成预览页，不碰浏览器。

    返回 title / segment 数量 / preview.html 路径 / 警告。
    """
    try:
        plan = md_convert(md_path, out_dir, title)
        return _dumps({
            "ok": True,
            "title": plan.title,
            "segments": len(plan.segments),
            "images": sum(1 for s in plan.segments if s["type"] == "image"),
            "preview": str(Path(plan.out_dir) / "preview.html"),
            "plan": str(Path(plan.out_dir) / "plan.json"),
            "warnings": plan.warnings,
        })
    except Exception as exc:  # noqa: BLE001
        return _fail("zhihu_convert", exc)


@srv.tool(title="填入知乎草稿")
def zhihu_draft(md_path: str, title: str | None = None, out_dir: str | None = None) -> str:
    """转换 Markdown 并填进知乎专栏编辑器，停在草稿状态（不点发布）。

    返回编辑器 URL、正文字数、图片张数，以及每段是否粘贴成功。
    """
    try:
        plan = md_convert(md_path, out_dir, title)
    except Exception as exc:  # noqa: BLE001
        return _fail("zhihu_draft/convert", exc)
    with _lock:
        try:
            result = _run(lambda bot: bot.fill(plan.to_dict()))
            return _dumps({
                "ok": True,
                "title": plan.title,
                "preview": str(Path(plan.out_dir) / "preview.html"),
                "editor": result,
            })
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_draft", exc)


@srv.tool(title="抓取知乎文章")
def zhihu_fetch(url: str, include_html: bool = False) -> str:
    """按 URL 抓取一篇知乎文章/回答：复用已登录的 Chrome，返回标题、作者、发布时间和正文。

    url: 知乎链接，例如 https://zhuanlan.zhihu.com/p/123 或
         https://www.zhihu.com/question/123/answer/456。
    include_html: 为 True 时同时返回正文 HTML（默认只返回纯文本与元信息）。
    """
    with _lock:
        try:
            data = _run(lambda bot: bot.fetch_article(url))
            if not include_html:
                data.pop("content_html", None)
            return _dumps(data)
        except Exception as exc:  # noqa: BLE001
            return _fail("zhihu_fetch", exc)


# 已移除 zhihu_publish：自动发布违反知乎用户协议、有风控/封号风险。
# 现在服务只负责把内容填成草稿，发布动作必须由人在浏览器里手动点击。


def _port_in_use(host: str, port: int) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def main() -> None:
    # 控制台可能是 GBK（双击启动）或 UTF-8（chcp 65001），统一按 UTF-8 输出，免得日志乱码
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    if _port_in_use(HOST, PORT):
        # 已有实例在跑：别再抢端口，也别让 start-server.cmd 的重启循环空转
        print(f"[zhihu-mcp] {HOST}:{PORT} 已被占用（另一个实例在跑），本次启动退出。", file=sys.stderr)
        raise SystemExit(2)
    print(f"[zhihu-mcp] http://{HOST}:{PORT}/mcp  (profile: {ROOT / '.profile'})", file=sys.stderr)
    print("[zhihu-mcp] 正在预启动浏览器实例……", file=sys.stderr)
    threading.Thread(target=_prewarm, name="zhihu-prewarm", daemon=True).start()
    srv.run("streamable-http", host=HOST, port=PORT)


if __name__ == "__main__":
    main()
