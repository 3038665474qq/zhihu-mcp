# zhihu-mcp

一个本地运行的**知乎 MCP 服务**：用 Playwright 驱动真实登录的 Chrome，既能把本地 Markdown 填进知乎专栏编辑器（只填草稿，不自动发布），也能按 URL 抓取知乎文章/回答的标题、作者、发布时间与正文。

> 仅供个人学习与研究使用，请遵守知乎用户协议。服务**不提供自动发布**，发布动作请自己在浏览器里完成。

## 功能

- **Markdown → 知乎草稿**：把本地 `.md` 转成知乎编辑器能接受的富文本，按图片位置切段后填入专栏编辑器，停在草稿状态。
- **抓取文章 / 回答**：`zhihu_fetch` 按 URL 抓取知乎专栏文章或回答，返回标题、作者、发布时间和正文，可选返回正文 HTML。
- **真实 Chrome + 持久化登录**：使用系统 Chrome 和本地 `.profile` 目录，扫码登录一次后长期有效。
- **稳健性**：所有浏览器操作固定在同一条线程执行（规避 Playwright sync API 的线程亲和问题）；浏览器被关掉后自动重开并重试；启动时预启动浏览器并校验登录态。

## MCP 工具

| 工具 | 说明 |
| --- | --- |
| `zhihu_status` | 检查登录态（`.profile` 里的 `z_c0` cookie）是否有效 |
| `zhihu_login` | 打开真实 Chrome 扫码登录，登录态保存到 `.profile` |
| `zhihu_open` | 打开知乎写作页并置前（不填内容） |
| `zhihu_convert` | 只做 Markdown → 知乎富文本转换，产出 `out/<篇名>/preview.html` 和 `plan.json` |
| `zhihu_draft` | 转换后填进专栏编辑器，停在草稿状态（推荐） |
| `zhihu_restart` | 丢弃并重开浏览器（窗口被手动关掉或卡死时用） |
| `zhihu_fetch` | 按 URL 抓取知乎文章/回答的标题、作者、时间与正文 |

### `zhihu_fetch` 参数与返回

```json
{
  "url": "https://zhuanlan.zhihu.com/p/89527549",
  "include_html": false
}
```

- `url`：知乎链接。支持 `https://zhuanlan.zhihu.com/p/...` 专栏文章，以及 `https://www.zhihu.com/question/.../answer/...` 回答；只接受知乎域名。
- `include_html`：为 `true` 时额外返回正文 `content_html`，默认只返回纯文本与元信息。

成功时返回 JSON，主要字段：

| 字段 | 说明 |
| --- | --- |
| `ok` | 是否抓到正文；`false` 时附带 `hint` |
| `url` | 页面最终 URL |
| `title` / `author` / `published` | 标题、作者、发布时间 |
| `chars` | 正文纯文本字符数 |
| `content_text` / `content_html` | 正文纯文本 / HTML（HTML 需开启 `include_html`） |

抓取复用已登录的 Chrome，用临时标签页打开页面，不干扰编辑器页。能抓自己发布的文章，也能抓其他人**公开可见**的文章/回答；付费内容、关注可见、私密或已删除内容抓不到完整正文。

## 目录结构

```
.
├── server.py            # MCP 服务（streamable-http，默认 127.0.0.1:18060/mcp）
├── zhihu_browser.py     # Playwright 浏览器驱动：登录、写作、抓取
├── zhihu_convert.py     # Markdown → 知乎富文本转换
├── start-server.cmd     # Windows 一键启动（自带退出重启）
├── test_client.py       # 裸 JSON-RPC 冒烟测试
├── test_multi.py        # 连续多次调用测试（验证 Playwright 线程绑定）
├── requirements.txt
├── bundle/              # DSH 可用的 MCP 客户端 bundle
├── codex/               # OpenAI Codex 配置示例与安装脚本
├── AGENTS.md            # 给 Codex 等编码代理的项目说明
└── .profile/            # 运行后生成：Chrome profile 与登录态（已 .gitignore）
```

## 环境要求

- Python 3.12（3.10+ 一般也可以）
- Google Chrome（默认 `channel="chrome"`；没有 Chrome 时需 `playwright install chromium` 使用内置 Chromium 回退）
- Windows（`start-server.cmd` 为 Windows 批处理；`server.py` 本身跨平台）
- 依赖：`mcp` 2.x、`playwright`、`markdown`、`httpx`（测试用）

## 安装

```powershell
git clone https://github.com/3038665474qq/zhihu-mcp.git
cd ZhihuMcp
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 启动

```powershell
# 方式一：双击 start-server.cmd（或在该目录执行）
.\start-server.cmd

# 方式二：直接跑 Python
.\.venv\Scripts\python.exe server.py
```

服务地址：`http://127.0.0.1:18060/mcp`，可用环境变量 `ZHIHU_MCP_PORT` 改端口。

启动后服务会自动拉起 Chrome 并检查登录态，日志出现 `浏览器实例就绪 ... logged_in: True` 即表示可用。窗口要保持开着；`start-server.cmd` 会在进程意外退出后 3 秒自动重启。

> 请在普通终端里启动，不要在受限沙箱/受限 shell 中启动：Playwright 拉起的 Chrome 需要命名管道做 IPC，受限环境下会 `EPERM`。

## 首次登录

首次使用先调用 `zhihu_login`，或直接运行：

```powershell
.\.venv\Scripts\python.exe zhihu_browser.py login
```

弹出的 Chrome 窗口里扫码登录即可。登录态保存在 `.profile/`，之后无需重复扫码。**`.profile/` 包含 cookie，绝对不要提交到仓库**（`.gitignore` 已屏蔽）。

## 接入 MCP 客户端

任意 MCP 客户端（streamable-http）都可以连：

```json
{
  "mcpServers": {
    "zhihu": {
      "url": "http://127.0.0.1:18060/mcp"
    }
  }
}
```

### 在 DeepSeek Harness（DSH）中使用

`bundle/` 是现成的 DSH bundle。把 `bundle` 目录作为本地包挂进 profile，例如在 profile 的 `package.json` 中：

```json
{
  "dependencies": {
    "@local/zhihu-mcp": "link:C:/path/to/ZhihuMcp/bundle"
  },
  "dsh": {
    "profile": {
      "bundles": [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-web-app",
        "@local/zhihu-mcp"
      ]
    }
  }
}
```

bundle 内的 `cordis.patch.yml` 已配置好 `streamable-http` 连接、120 秒工具超时和最多 50 次重连重试（避免 DSH 比服务先启动时过早放弃）。

### 在 OpenAI Codex 中使用

Codex 支持通过 `url` 连接 Streamable HTTP MCP 服务。先启动 `start-server.cmd`（或 `server.py`），再把下面这段合并进 `~/.codex/config.toml`：

```toml
[mcp_servers.zhihu]
url = "http://127.0.0.1:18060/mcp"
startup_timeout_sec = 30
tool_timeout_sec = 120
```

Windows 上也可以直接运行 `codex\install.ps1`（幂等，已存在 `[mcp_servers.zhihu]` 时不会重复写入）。配置后重启 Codex，用 `codex mcp list` 可以看到 `zhihu`。如果你的 Codex 版本要求先开启 RMCP 客户端，在配置里加上：

```toml
[features]
rmcp_client = true
```

Codex 的 MCP 工具会以 `zhihu` 命名空间暴露（如 `zhihu.zhihu_status`、`zhihu.zhihu_fetch`）。`.profile` 中的登录态与 DSH 共用，Codex 不需要单独登录。

## 测试

服务启动后：

```powershell
# 冒烟：初始化 + tools/list + zhihu_status
.\.venv\Scripts\python.exe test_client.py

# 连续 5 次 zhihu_status；可选再传一个本地 md 测一次 zhihu_convert
.\.venv\Scripts\python.exe test_multi.py
.\.venv\Scripts\python.exe test_multi.py .\example.md
```

## 已知限制

- **不自动发布**：只填草稿，发布请在浏览器里手动点击。
- 代码块的语言标记不会带过去，知乎里显示为普通代码块。
- LaTeX 公式尚未做转换。
- `zhihu_fetch` 依赖知乎页面 DOM；知乎改版后可能需要调整抽取选择器。
- 只能在登录账号有权限查看的页面上抓到完整正文；触发验证码/安全验证时可能返回 `ok: false`。
- 一次 `zhihu_fetch` 抓一个 URL；批量抓取请多次调用。
