"""Playwright driver for 知乎专栏 (zhuanlan.zhihu.com/write).

设计要点
--------
* 持久化用户目录：登录态（z_c0 cookie）落在 profile 里，扫码一次，之后不再需要。
* 不走 x-zse-96 签名接口（那是网页端内部接口，签名随前端版本变），只驱动真实编辑器。
* 正文注入用「合成 paste 事件」：
    - 文本/表格/代码块：DataTransfer 塞 text/html，Draft.js 会按 HTML 转成富文本块
    - 图片：DataTransfer 塞 PNG File，知乎编辑器自己上传到它的图床
  这条路径不依赖操作系统剪贴板，有头/无头都能用。
* 默认只填不发布（draft），发布是显式动作。

CLI
---
  python zhihu_browser.py status
  python zhihu_browser.py login
  python zhihu_browser.py dump
  python zhihu_browser.py fill   --plan out/xxx/plan.json
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import sys
import time
from pathlib import Path

from playwright.sync_api import BrowserContext, Page, TimeoutError as PWTimeout, sync_playwright

ROOT = Path(__file__).resolve().parent
PROFILE_DIR = ROOT / ".profile"
WRITE_URL = "https://zhuanlan.zhihu.com/write"
SIGNIN_URL = "https://www.zhihu.com/signin?next=%2F"

EDITOR_SELECTORS = [
    ".public-DraftEditor-content[contenteditable='true']",
    ".WriteIndex-content [contenteditable='true']",
    "div[contenteditable='true'][role='textbox']",
    "div[contenteditable='true']",
]
TITLE_SELECTORS = [
    "textarea[placeholder*='标题']",
    "input[placeholder*='标题']",
    ".WriteIndex-titleInput textarea",
    ".WriteIndex-titleInput input",
    "div[contenteditable='true'][data-placeholder*='标题']",
    "h1[contenteditable='true']",
]

# 文章/回答页正文容器的候选，fetch 时用于判断页面加载完成
ARTICLE_READY_SELECTORS = (
    ".Post-RichTextContainer, .RichContent-inner, .RichText, .RichContent, "
    "h1.Post-Title, h1.QuestionHeader-title"
)

# 从已渲染的文章/回答页抽取标题、作者、时间与正文（内容容器按文章→回答顺序回退）
EXTRACT_ARTICLE_JS = """
() => {
  const textOf = (el) => el ? (el.innerText || '').trim() : '';
  const first = (sels) => {
    for (const s of sels) {
      const el = document.querySelector(s);
      if (el) return el;
    }
    return null;
  };
  const meta = (sel) => {
    const el = document.querySelector(sel);
    return el ? (el.getAttribute('content') || '') : '';
  };

  // 回答页：优先定位 URL 里 answer/<id> 对应的那一条回答
  const answerMatch = location.pathname.match(/\\/answer\\/(\\d+)/);
  let content = null;
  if (answerMatch) {
    const item = document.getElementById('Answer' + answerMatch[1])
      || document.querySelector('[data-answer-id="' + answerMatch[1] + '"]');
    if (item) content = item.querySelector('.RichContent-inner, .RichContent') || item;
  }
  if (!content) {
    content = first(['.Post-RichTextContainer', '.RichContent-inner', '.RichText', '.RichContent', 'article']);
  }

  let title = textOf(first(['h1.Post-Title', 'h1.QuestionHeader-title', '.Post-Title', '.QuestionHeader-title']));
  if (!title) title = meta('meta[property="og:title"]') || document.title.replace(/\\s*-\\s*知乎\\s*$/, '').trim();

  const authors = [...document.querySelectorAll(
    '.Post-Author .UserLink-link, .AuthorInfo-name, .AuthorInfo .UserLink-link, .UserLink--name'
  )].map(textOf).filter(Boolean);
  const author = authors[0] || meta('meta[name="author"]');

  const published = meta('meta[property="article:published_time"]')
    || meta('meta[itemprop="datePublished"]')
    || textOf(first(['.ContentItem-time', '.Post-Header .ContentItem-time']));

  let html = '';
  if (content) {
    const clone = content.cloneNode(true);
    clone.querySelectorAll(
      'script,style,noscript,iframe,button,.ContentItem-actions,.RichContent-actions,.Post-SideActions,.RecommendationList'
    ).forEach((el) => el.remove());
    html = clone.innerHTML;
  }
  const text = textOf(content);
  return {
    url: location.href,
    title,
    author,
    published,
    selector: content ? (content.className || content.tagName).toString().slice(0, 80) : '',
    chars: text.length,
    content_text: text,
    content_html: html,
  };
}
"""

STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh']});
Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
"""

FOCUS_END_JS = """
({el}) => {
  el.focus();
  const sel = window.getSelection();
  const range = document.createRange();
  range.selectNodeContents(el);
  range.collapse(false);
  sel.removeAllRanges();
  sel.addRange(range);
  return document.activeElement === el || el.contains(document.activeElement);
}
"""

PASTE_HTML_JS = """
({el, html}) => {
  const plain = html.replace(/<[^>]+>/g, '').replace(/&nbsp;/g, ' ');
  const dt = new DataTransfer();
  dt.setData('text/html', html);
  dt.setData('text/plain', plain);
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  el.dispatchEvent(ev);
  return ev.defaultPrevented;
}
"""

PASTE_IMAGE_JS = """
({el, b64, name, mime}) => {
  const bin = atob(b64);
  const u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  const file = new File([u8], name, {type: mime});
  const dt = new DataTransfer();
  dt.items.add(file);
  const ev = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  el.dispatchEvent(ev);
  return ev.defaultPrevented;
}
"""


class ZhihuBot:
    def __init__(self, profile_dir: Path = PROFILE_DIR, headless: bool = False, slow_mo: int = 0):
        self.profile_dir = Path(profile_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.headless = headless
        self.slow_mo = slow_mo
        self._pw = None
        self.ctx: BrowserContext | None = None
        self.page: Page | None = None

    def _kill_orphans(self) -> None:
        """杀掉仍占着这个 profile 的 Chrome 残留进程。

        强制结束过 Chrome（或者它崩了）之后，user-data-dir 里会留下锁文件，
        Chrome 下次启动会以为自己已经在跑，直接 exit 0 退出 —— 表现为
        「launch_persistent_context: Target page, context or browser has been closed」。
        """
        try:
            import psutil
        except ImportError:
            return
        target = self.profile_dir.resolve().as_posix().lower()
        for proc in psutil.process_iter(["name", "cmdline"]):
            try:
                if (proc.info["name"] or "").lower() != "chrome.exe":
                    continue
                cmd = " ".join(proc.info["cmdline"] or []).replace("\\", "/").lower()
                if target in cmd:
                    proc.kill()
            except Exception:
                continue

    def _clean_locks(self) -> None:
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile", "DevToolsActivePort"):
            try:
                p = self.profile_dir / name
                if p.exists() or p.is_symlink():
                    p.unlink(missing_ok=True)
            except Exception:
                pass

    # ---------- lifecycle ----------
    def is_alive(self) -> bool:
        """浏览器还活着吗（用户手动关掉窗口时就变 false）。"""
        try:
            return bool(self.ctx) and self.ctx.browser is not None and self.ctx.browser.is_connected()
        except Exception:
            return False

    def start(self) -> Page:
        if self.page is not None and self.is_alive():
            return self.page
        if self.page is not None or self.ctx is not None:
            # 上一次的浏览器被关掉了，先清干净再重开
            print("[bot] 浏览器已失效，重新启动", file=sys.stderr)
            self.close()
        self._kill_orphans()
        self._clean_locks()
        self._pw = sync_playwright().start()
        args = [
            "--disable-blink-features=AutomationControlled",
            "--start-maximized",
        ]
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(
                str(self.profile_dir),
                channel="chrome",
                headless=self.headless,
                slow_mo=self.slow_mo,
                viewport=None,
                args=args,
                ignore_default_args=["--enable-automation"],
            )
        except Exception as exc:  # Chrome 起不来时，只有在备用 chromium 真的装了才回退
            bundled = Path(self._pw.chromium.executable_path)
            if bundled.exists():
                print(f"[warn] channel=chrome 启动失败（{exc}），改用内置 chromium", file=sys.stderr)
                self.ctx = self._pw.chromium.launch_persistent_context(
                    str(self.profile_dir), headless=self.headless, slow_mo=self.slow_mo,
                    viewport=None, args=args,
                )
            else:
                raise RuntimeError(
                    "Chrome 启动失败，且没有安装备用 chromium。\n"
                    "最常见原因是 profile 被别的 Chrome 进程占用（强杀过 Chrome 会留下锁）。\n"
                    f"本次已尝试清理残留进程与锁；仍失败请删掉 {self.profile_dir} 后重新 zhihu_login。\n"
                    f"原始错误：{str(exc)[:300]}"
                ) from exc
        self.ctx.add_init_script(STEALTH_JS)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.page.set_default_timeout(20000)
        return self.page

    def close(self) -> None:
        for step in (
            lambda: self.ctx.close() if self.ctx else None,
            lambda: self._pw.stop() if self._pw else None,
        ):
            try:
                step()
            except Exception:
                pass
        self.page = None
        self.ctx = None
        self._pw = None

    # ---------- auth ----------
    def has_login(self) -> bool:
        if not self.is_alive():
            return False
        assert self.ctx
        return any(c.get("name") == "z_c0" and c.get("value") for c in self.ctx.cookies())

    def ensure_login(self, timeout_s: int = 300) -> bool:
        page = self.start()
        if self.has_login():
            return True
        page.goto(SIGNIN_URL, wait_until="domcontentloaded")
        print("[login] 请在弹出的 Chrome 里扫码/验证码登录知乎 …", file=sys.stderr)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            time.sleep(2)
            if self.has_login():
                print("[login] 登录成功，cookie 已保存到 profile", file=sys.stderr)
                time.sleep(1)
                return True
        return False

    # ---------- editor ----------
    def _editor(self):
        assert self.page
        for sel in EDITOR_SELECTORS:
            loc = self.page.locator(sel).first
            try:
                if loc.count() and loc.is_visible():
                    return loc, sel
            except Exception:
                continue
        return None, None

    def open_write(self, ensure: bool = True) -> None:
        page = self.start()
        if ensure and not self.has_login():
            if not self.ensure_login():
                raise RuntimeError("登录超时：没拿到 z_c0 cookie")
        page.goto(WRITE_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(2500)
        # 有时会跳到登录页，等它自己回来
        if "signin" in page.url:
            self.ensure_login()
            page.goto(WRITE_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)

    def _focus_editor(self, end: bool = True):
        """把光标放到正文末尾。

        注意：不能用 loc.click() —— 内容里一旦有图片，点击可能落在 <img> 上，
        Draft.js 会把选区当成图片节点，之后的图片粘贴会被直接忽略（实测就是这里挂的）。
        所以统一用 DOM 选区定位。
        """
        loc, sel = self._editor()
        if loc is None:
            raise RuntimeError("找不到正文编辑器（selector 全落空），先跑 `dump` 看 DOM")
        assert self.page
        self.page.evaluate(FOCUS_END_JS, {"el": loc.element_handle()})
        self.page.wait_for_timeout(150)
        return loc, sel

    def clear_body(self) -> None:
        """清空正文（避免在旧草稿上追加）。"""
        loc, _ = self._focus_editor()
        assert self.page
        self.page.keyboard.press("Control+A")
        self.page.wait_for_timeout(120)
        self.page.keyboard.press("Backspace")
        self.page.wait_for_timeout(400)

    def set_title(self, title: str) -> str:
        assert self.page
        for sel in TITLE_SELECTORS:
            loc = self.page.locator(sel).first
            try:
                if not loc.count() or not loc.is_visible():
                    continue
                tag = loc.evaluate("el => el.tagName.toLowerCase()")
                loc.click()
                if tag in ("input", "textarea"):
                    loc.fill(title)
                else:
                    self.page.keyboard.press("Control+A")
                    self.page.keyboard.type(title, delay=7)
                return sel
            except Exception:
                continue
        raise RuntimeError("找不到标题输入框")

    def content_len(self) -> int:
        loc, _ = self._editor()
        if loc is None:
            return 0
        return int(loc.evaluate("el => el.innerText.length") or 0)

    def img_count(self) -> int:
        loc, _ = self._editor()
        if loc is None:
            return 0
        return int(loc.evaluate("el => el.querySelectorAll('img').length") or 0)

    def paste_html(self, html: str) -> bool:
        loc, sel = self._focus_editor(end=True)
        assert self.page
        before = self.content_len()
        self.page.evaluate(PASTE_HTML_JS, {"el": loc.element_handle(), "html": html})
        self.page.wait_for_timeout(500)
        after = self.content_len()
        if after <= before:
            self.page.wait_for_timeout(800)
            self.page.evaluate(PASTE_HTML_JS, {"el": loc.element_handle(), "html": html})
            self.page.wait_for_timeout(500)
            after = self.content_len()
        return after > before

    def _last_block_empty(self) -> bool:
        loc, _ = self._editor()
        if loc is None:
            return True
        return bool(loc.evaluate("el => { const last = el.lastElementChild; return !last || !(last.innerText||'').trim(); }"))

    def paste_image(self, path: str | Path, wait_upload_s: int = 60) -> bool:
        p = Path(path)
        data = p.read_bytes()
        mime = mimetypes.guess_type(p.name)[0] or "image/png"
        b64 = base64.b64encode(data).decode()
        assert self.page
        for attempt in range(2):
            loc, _ = self._focus_editor(end=True)
            if not self._last_block_empty():
                self.page.keyboard.press("Enter")  # 图片要落在独立段落里
                self.page.wait_for_timeout(250)
            before = self.img_count()
            self.page.evaluate(
                PASTE_IMAGE_JS,
                {"el": loc.element_handle(), "b64": b64, "name": p.name, "mime": mime},
            )
            deadline = time.time() + (wait_upload_s if attempt == 0 else wait_upload_s * 2)
            while time.time() < deadline:
                self.page.wait_for_timeout(1000)
                if self.img_count() > before:
                    self.page.wait_for_timeout(1500)  # 等 src 变成 https
                    return True
        return False

    def fill(self, plan: dict, index: int = 0, clear: bool = True) -> dict:
        self.open_write()
        segs = plan["segments"]
        title_sel = ""
        if index == 0:
            if clear:
                self.clear_body()
            title_sel = self.set_title(plan["title"])
            self.page.wait_for_timeout(300)
        log = []
        for i, seg in enumerate(segs):
            if seg["type"] == "html":
                ok = self.paste_html(seg["html"])
                log.append({"i": i, "type": "html", "ok": ok, "len": self.content_len()})
            else:
                ok = self.paste_image(seg["path"])
                log.append({"i": i, "type": "image", "ok": ok, "file": Path(seg["path"]).name,
                            "imgs": self.img_count()})
            self.page.wait_for_timeout(600)
            print(f"[fill] {i+1}/{len(segs)} {seg['type']} -> {'ok' if ok else 'FAIL'}", file=sys.stderr)
        self.page.wait_for_timeout(2500)  # 等自动保存
        return {
            "url": self.page.url,
            "title_selector": title_sel,
            "segments": len(segs),
            "chars": self.content_len(),
            "images": self.img_count(),
            "log": log,
        }

    # ---------- fetch ----------
    def fetch_article(self, url: str, timeout_ms: int = 30000) -> dict:
        """按 URL 抓取一篇知乎文章/回答（复用已登录的浏览器，用临时标签页，不碰编辑器页）。

        只接受知乎域名。返回 url/title/author/published/chars/content_text/content_html，
        正文没抓到（未登录、验证码、非文章页）时 ok=False 并带 hint。
        """
        from urllib.parse import urlparse

        target = url.strip()
        parts = urlparse(target)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not (host == "zhihu.com" or host.endswith(".zhihu.com")):
            raise ValueError(f"只支持知乎链接，收到：{url}")
        if self.ctx is None:
            self.start()
        assert self.ctx
        page = self.ctx.new_page()
        try:
            page.set_default_timeout(timeout_ms)
            page.goto(target, wait_until="domcontentloaded")
            try:
                page.wait_for_selector(ARTICLE_READY_SELECTORS, timeout=15000)
            except PWTimeout:
                pass  # 没等到就继续抽一次，拿不到正文时由 ok=False 报告
            page.wait_for_timeout(1200)
            data = page.evaluate(EXTRACT_ARTICLE_JS)
            data["ok"] = bool((data.get("content_text") or "").strip())
            if not data["ok"]:
                data["hint"] = (
                    "页面里没找到正文容器：可能未登录、触发了验证码/安全验证，或这不是文章/回答页。"
                    "可以先用 Chrome 确认该链接能正常打开。"
                )
            return data
        finally:
            try:
                page.close()
            except Exception:
                pass

    def dump(self) -> dict:
        """把编辑器页面上的候选控件打印出来，方便 selector 失效时修。"""
        assert self.page
        info = self.page.evaluate(
            """
            () => {
              const pick = (el) => ({
                tag: el.tagName.toLowerCase(),
                cls: (el.className || '').toString().slice(0, 120),
                ph: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '',
                role: el.getAttribute('role') || '',
                text: (el.innerText || '').slice(0, 40),
              });
              return {
                url: location.href,
                editable: [...document.querySelectorAll('[contenteditable="true"]')].map(pick),
                inputs: [...document.querySelectorAll('input,textarea')].map(pick),
                buttons: [...document.querySelectorAll('button')].map(pick).slice(0, 40),
                imgs: document.querySelectorAll('img').length,
              };
            }
            """
        )
        return info


def _load_plan(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "login", "dump", "fill", "open", "shot"])
    ap.add_argument("--plan")
    ap.add_argument("--url", help="shot 用：要截图的页面")
    ap.add_argument("--out", help="shot 用：截图目录")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--slowmo", type=int, default=0)
    ap.add_argument("--index", type=int, default=0, help="只填正文（0 表示同时填标题）")
    ap.add_argument("--timeout", type=int, default=600, help="等待扫码的秒数")
    a = ap.parse_args()

    bot = ZhihuBot(headless=a.headless, slow_mo=a.slowmo)
    try:
        if a.cmd == "status":
            bot.start()
            print(json.dumps({"logged_in": bot.has_login(), "profile": str(bot.profile_dir)}, ensure_ascii=False))
        elif a.cmd == "login":
            bot.start()
            bot.page.bring_to_front()
            print(json.dumps({"logged_in": bot.ensure_login(a.timeout)}, ensure_ascii=False))
        elif a.cmd == "open":
            bot.open_write()
            print(json.dumps({"url": bot.page.url}, ensure_ascii=False))
            input("按回车关闭浏览器…")
        elif a.cmd == "shot":
            out = Path(a.out or (ROOT / "shots"))
            out.mkdir(parents=True, exist_ok=True)
            bot.start()
            if a.url:
                bot.page.goto(a.url, wait_until="domcontentloaded")
                bot.page.wait_for_timeout(3000)
            shots = []
            for i in range(8):
                f = out / f"shot{i:02d}.png"
                bot.page.screenshot(path=str(f))
                shots.append(str(f))
                bot.page.mouse.wheel(0, 850)
                bot.page.wait_for_timeout(500)
            print(json.dumps({"shots": shots, "url": bot.page.url}, ensure_ascii=False, indent=2))
        elif a.cmd == "dump":
            bot.open_write()
            print(json.dumps(bot.dump(), ensure_ascii=False, indent=2))
        elif a.cmd == "fill":
            plan = _load_plan(a.plan)
            print(json.dumps(bot.fill(plan, a.index), ensure_ascii=False, indent=2))
    finally:
        bot.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
