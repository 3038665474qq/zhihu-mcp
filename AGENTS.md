# zhihu-mcp — Agent 说明

本仓库是一个本地运行的知乎 MCP 服务：用 Playwright 驱动真实登录的 Chrome，把 Markdown 填进知乎专栏草稿，并按 URL 抓取知乎文章/回答。

## 使用前提

- 服务地址：`http://127.0.0.1:18060/mcp`（streamable-http）。
- 启动方式：`start-server.cmd` 或 `.venv\Scripts\python.exe server.py`，需要保持进程运行。
- Codex 配置见 `codex/config.toml.example`，或运行 `codex/install.ps1`。
- 首次使用先调 `zhihu_login` 扫码；登录态保存在 `.profile/`，与 DSH 等客户端共用。

## 工具约定

- `zhihu_status`：先确认登录态。
- `zhihu_convert`：只把本地 Markdown 转成知乎富文本预览，不碰浏览器。
- `zhihu_draft`：转换并填入专栏草稿，**不发布**。
- `zhihu_fetch`：按 URL 抓取文章/回答，返回 `title` / `author` / `published` / `content_text` 等 JSON 字段；`include_html=true` 时额外返回 `content_html`。
- 只接受知乎域名；仅能抓取当前登录账号有权查看的内容。
- 项目**不提供自动发布**：发布动作必须由人在浏览器里手动完成，不要尝试补回 `zhihu_publish`。

## 开发约定

- 所有浏览器操作必须通过 `server.py` 的 `_lock` 和 `_run()` 走单线程执行器，因为 Playwright 同步 API 绑定创建它的线程。
- `.profile/`、`.tmp/`、`.venv/` 不得提交（含 cookie 或本地环境）。
- 修改 `server.py` 后需要重启服务才会生效。
- 测试：服务启动后运行 `.venv\Scripts\python.exe test_client.py` 和 `.venv\Scripts\python.exe test_multi.py`。
