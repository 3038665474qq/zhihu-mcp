# 知乎发布

连接到本机的 `zhihu-mcp` 服务（`http://127.0.0.1:18060/mcp`），把 Markdown 文章填进知乎专栏编辑器。

## 工具

| 工具 | 作用 |
| --- | --- |
| `zhihu_status` | 检查登录态（profile 里的 `z_c0`） |
| `zhihu_login` | 打开真实 Chrome 扫码登录，登录态落盘 |
| `zhihu_convert` | 只做 Markdown → 知乎富文本转换，生成 `preview.html` |
| `zhihu_draft` | 转换后填进编辑器，停在草稿（推荐） |
| `zhihu_restart` | 关掉重开浏览器（窗口被手动关闭时用） |
| `zhihu_fetch` | 按 URL 抓取知乎文章/回答的标题、作者、发布时间与正文（可选返回 HTML） |

服务不提供自动发布：填好草稿后请在浏览器里自己点「发布」。

## 前置条件

服务必须由普通终端启动：Playwright 要拉起有头 Chrome，而 Chrome 需要命名管道做 IPC，
在受限沙箱里会 `EPERM`。双击 `start-server.cmd` 即可，服务不启动时这些工具不可用。
