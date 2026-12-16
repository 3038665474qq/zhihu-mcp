"""Markdown -> Zhihu (知乎) rich-text segments.

知乎编辑器是 Draft.js：不吃 Markdown 源码，但吃 HTML（剪贴板 text/html）。
所以转换分两步：
  1) md -> HTML（表格、代码块、引用、列表、行内代码、链接都保留）
  2) 把 HTML 按「图片位置」切成若干段：text 段走 HTML 粘贴，image 段走图片粘贴
     （图片必须当文件粘贴，知乎才会自己上传到它的图床；本地路径的 <img src> 粘进去会丢图）

产物：
  out/<slug>/plan.json     发布计划（title + 有序 segment 列表）
  out/<slug>/preview.html  自包含预览（图片内联 base64），用来肉眼验收排版
  out/<slug>/title.txt     标题
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import markdown

IMG_PARA_RE = re.compile(
    r"<p>\s*<img(?P<attrs>[^>]*?)\bsrc=\"(?P<src>[^\"]+)\"(?P<rest>[^>]*)>\s*</p>",
    re.IGNORECASE,
)
IMG_ANY_RE = re.compile(r"<img(?P<attrs>[^>]*?)\bsrc=\"(?P<src>[^\"]+)\"(?P<rest>[^>]*)>", re.IGNORECASE)
H1_RE = re.compile(r"^\s*#\s+(.+?)\s*$", re.MULTILINE)

TITLE_MAX = 100  # 知乎标题上限约 100 字


@dataclass
class Plan:
    source: str
    title: str
    segments: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    out_dir: str = ""

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "title": self.title,
            "segments": self.segments,
            "warnings": self.warnings,
            "out_dir": self.out_dir,
        }


def _slug(text: str) -> str:
    keep = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", text).strip("_")
    return (keep or "article")[:60]


def _preprocess(md_text: str) -> str:
    # 任务清单 -> 看得懂的符号（知乎不认 - [ ]）
    md_text = re.sub(r"^(\s*)[-*]\s+\[ \]\s+", r"\1- ☐ ", md_text, flags=re.MULTILINE)
    md_text = re.sub(r"^(\s*)[-*]\s+\[[xX]\]\s+", r"\1- ☑ ", md_text, flags=re.MULTILINE)
    return md_text


def _extract_title(md_text: str) -> tuple[str, str]:
    m = H1_RE.search(md_text)
    if not m:
        return "", md_text
    title = m.group(1).strip()
    body = md_text[: m.start()] + md_text[m.end() :]
    return title, body


def md_to_html(md_text: str) -> str:
    return markdown.markdown(
        _preprocess(md_text),
        extensions=["extra", "sane_lists", "admonition"],
        extension_configs={"extra": {}},
        output_format="html5",
    )


def _segments_from_html(html: str, md_dir: Path, warnings: list[str]) -> list[dict]:
    """把 HTML 按图片切段。图片段带本地绝对路径。"""
    segments: list[dict] = []
    counter = {"n": 0}

    def img_repl(m: re.Match) -> str:
        src = m.group("src")
        if src.startswith(("http://", "https://", "data:")):
            # 外链图：知乎服务器抓得到就用，抓不到会丢图 -> 记为警告
            warnings.append(f"外链图片未本地化，可能丢图：{src}")
            return m.group(0)
        p = Path(src)
        if not p.is_absolute():
            p = (md_dir / src).resolve()
        if not p.exists():
            warnings.append(f"图片不存在，已跳过：{src}")
            return ""
        n = counter["n"]
        counter["n"] += 1
        return f"<!--ZHIHU_IMG_{n}-->{p}<!--/ZHIHU_IMG_{n}-->"

    html = IMG_PARA_RE.sub(img_repl, html)
    html = IMG_ANY_RE.sub(img_repl, html)

    parts = re.split(r"<!--ZHIHU_IMG_(\d+)-->(.*?)<!--/ZHIHU_IMG_\1-->", html, flags=re.DOTALL)
    # 偶数位是文本，之后每 3 个一组 (n, path, text)
    if parts:
        text = parts[0].strip()
        if text:
            segments.append({"type": "html", "html": text})
    for i in range(1, len(parts), 3):
        path = parts[i + 1].strip()
        segments.append({"type": "image", "path": path})
        tail = parts[i + 2].strip() if i + 2 < len(parts) else ""
        if tail:
            segments.append({"type": "html", "html": tail})
    return segments


def _inline_images(html: str) -> str:
    def repl(m: re.Match) -> str:
        src = m.group(2)
        p = Path(src)
        if not p.is_absolute() or not p.exists():
            return m.group(0)
        mime = mimetypes.guess_type(p.name)[0] or "image/png"
        b64 = base64.b64encode(p.read_bytes()).decode()
        return m.group(0).replace(f'src="{src}"', f'src="data:{mime};base64,{b64}"')

    return IMG_ANY_RE.sub(repl, html)


PREVIEW_CSS = """
body{max-width:720px;margin:40px auto;padding:0 20px;font:16px/1.75 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;color:#121212}
h1{font-size:30px;line-height:1.4;margin-bottom:24px}
h2{font-size:22px;margin-top:40px;border-left:4px solid #0066ff;padding-left:12px}
h3{font-size:18px;margin-top:28px}
img{max-width:100%;border-radius:4px}
pre{background:#f6f8fa;padding:14px 16px;border-radius:6px;overflow:auto;font-size:13.5px;line-height:1.6}
code{font-family:"JetBrains Mono",Consolas,monospace;font-size:.92em}
p>code,li>code{background:#f2f3f5;padding:1px 5px;border-radius:3px}
blockquote{border-left:3px solid #d3d3d3;color:#646464;margin:16px 0;padding:2px 16px;background:#fafafa}
table{border-collapse:collapse;width:100%;font-size:14px;margin:16px 0}
th,td{border:1px solid #dcdfe6;padding:8px 12px;text-align:left}
th{background:#f7f8fa}
hr{border:0;border-top:1px solid #e5e5e5;margin:32px 0}
a{color:#0066ff}
"""


def convert(md_path: str | Path, out_dir: str | Path | None = None, title_override: str | None = None) -> Plan:
    md_path = Path(md_path).resolve()
    if not md_path.exists():
        raise FileNotFoundError(md_path)
    raw = md_path.read_text(encoding="utf-8")
    md_title, body = _extract_title(raw)
    title = (title_override or md_title or md_path.stem).strip()
    warnings: list[str] = []
    if len(title) > TITLE_MAX:
        warnings.append(f"标题 {len(title)} 字，超过知乎约 {TITLE_MAX} 字上限，已截断")
        title = title[:TITLE_MAX]

    html = md_to_html(body)
    segments = _segments_from_html(html, md_path.parent, warnings)

    out = Path(out_dir) if out_dir else md_path.parent / "out" / _slug(md_path.stem)
    out.mkdir(parents=True, exist_ok=True)
    plan = Plan(source=str(md_path), title=title, segments=segments, warnings=warnings, out_dir=str(out))

    (out / "plan.json").write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "title.txt").write_text(title, encoding="utf-8")

    preview_body = ""
    for seg in segments:
        if seg["type"] == "html":
            preview_body += seg["html"] + "\n"
        else:
            p = Path(seg["path"])
            mime = mimetypes.guess_type(p.name)[0] or "image/png"
            b64 = base64.b64encode(p.read_bytes()).decode()
            preview_body += f'<p><img src="data:{mime};base64,{b64}" alt="{p.name}"></p>\n'
    (out / "preview.html").write_text(
        f"<!doctype html><meta charset='utf-8'><title>{title}</title>"
        f"<style>{PREVIEW_CSS}</style><h1>{title}</h1>\n{preview_body}",
        encoding="utf-8",
    )
    return plan


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
    if len(sys.argv) < 2:
        print("usage: python zhihu_convert.py <article.md> [--title T] [--out DIR]")
        return 2
    md = sys.argv[1]
    title = None
    out = None
    argv = sys.argv[2:]
    for i, a in enumerate(argv):
        if a == "--title" and i + 1 < len(argv):
            title = argv[i + 1]
        if a == "--out" and i + 1 < len(argv):
            out = argv[i + 1]
    plan = convert(md, out, title)
    print(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
