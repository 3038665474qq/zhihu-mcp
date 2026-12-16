# 把 zhihu MCP 服务写入当前用户的 Codex 配置（~/.codex/config.toml）。
# 幂等：已经存在 [mcp_servers.zhihu] 时不会重复写入。
# 使用前请先启动 zhihu-mcp 服务（start-server.cmd / server.py）。

$ErrorActionPreference = 'Stop'
$config = Join-Path $env:USERPROFILE '.codex\config.toml'
$dir = Split-Path $config
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }

$existing = if (Test-Path $config) { Get-Content -LiteralPath $config -Raw } else { '' }

if ($existing -match '(?m)^\[mcp_servers\.zhihu\]') {
    Write-Host "[zhihu-mcp] $config 里已经有 [mcp_servers.zhihu]，无需修改。"
    exit 0
}

if (Test-Path $config) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    Copy-Item -LiteralPath $config -Destination "$config.bak-$stamp"
    Write-Host "[zhihu-mcp] 已备份到 $config.bak-$stamp"
}

$block = @'

[mcp_servers.zhihu]
url = "http://127.0.0.1:18060/mcp"
startup_timeout_sec = 30
tool_timeout_sec = 120
'@

Add-Content -LiteralPath $config -Value $block -Encoding UTF8
Write-Host "[zhihu-mcp] 已写入 $config。重启 Codex 后用 `codex mcp list` 确认。"
