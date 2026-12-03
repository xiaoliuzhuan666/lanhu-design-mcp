<!-- mcp-name: io.github.blantian/lanhu-design-mcp -->

# 蓝湖设计 MCP

## 项目简介

蓝湖设计读取与细粒度 UI 资源导出 MCP 服务器。本分支基于 [blantian/lanhu-design-mcp](https://github.com/blantian/lanhu-design-mcp)，默认复用 ego lite（ego-browser）中的蓝湖登录态，托管 Chrome Profile 作为回退。

## 功能

- 读取蓝湖设计项目，列出所有设计图
- 分析设计稿并返回平台调整后的 UI 结构（Android dp / iOS pt / Web px / 微信 rpx）
- 返回完整设计图与 Sketch、Figma、Photoshop 细粒度切图资源及多倍率地址
- 导出包含资产和分析的完整 Agent UI 还原上下文
- 优先复用 ego lite 登录态，无需复制 Cookie、无需重复登录
- 托管 Chrome Profile 回退方案，ego lite 不可用时自动接管

## 系统要求

- Python 3.10 及以上
- ego lite（推荐）：安装后自动复用其蓝湖登录态，`ego-browser` 需在 PATH 或 `~/.local/bin`
- 回退方案仅限 macOS：Google Chrome + Playwright

## 安装

```bash
uv tool install --from git+https://github.com/xiaoliuzhuan666/lanhu-design-mcp.git lanhu-design-mcp
```

本 fork 从 GitHub 安装。团队项目可在 Git 地址后加 `@<commit>` 固定版本。

## 首次登录

推荐路径：先在 ego lite 里登录一次蓝湖，之后不用再做任何事。

```bash
lanhu-design-mcp auth status   # 读取 ego lite 登录态并校验
lanhu-design-mcp auth open     # 在 ego lite 里打开蓝湖，就地补登录
```

`auth status` 输出里的 `authSource.preferred` 会告诉你当前走的是 `ego_lite` 还是 `managed_browser`，`source` 是实际命中的来源。

没有 ego lite 时回退到托管 Chrome Profile：

```bash
lanhu-design-mcp auth login
lanhu-design-mcp auth logout --confirm
```

托管路径会打开独立的本地 Chrome Profile 完成一次交互式登录；后续 MCP 进程自动重用会话，正常设计工具调用不会打开可见浏览器。两条路径都不读取 Cookie 环境变量或 Cookie 文件。

本服务在本机读取当前蓝湖登录态。Ego Lite 路径使用 `ego-browser`，托管路径使用 Playwright。

## MCP 配置

```json
{
  "mcpServers": {
    "lanhu-design-mcp": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--isolated", "--from", "git+https://github.com/xiaoliuzhuan666/lanhu-design-mcp.git", "lanhu-design-mcp"]
    }
  }
}
```

此配置适用于 cc-switch 导入。`uvx` 和 `ego-browser` 需能在本机运行。

## 工具

| 工具 | 说明 |
|---|---|
| `lanhu_health_check` | 返回认证来源与本地配置状态，不访问网络且不暴露凭据 |
| `lanhu_get_designs` | 获取项目的所有设计图列表 |
| `lanhu_analyze_design` | 分析指定设计稿并返回平台调整后的 UI 结构 |
| `lanhu_get_design_assets` | 返回完整设计图与细粒度可下载切图资源 |
| `lanhu_export_ui_context` | 返回包含资产和分析的完整 Agent UI 还原上下文 |
| `lanhu_auth_login` | 在 ego lite 中打开蓝湖复用登录态；无 ego lite 时开托管 Chrome |
| `lanhu_auth_status` | 报告认证来源与状态，不含凭据 |
| `lanhu_auth_logout` | 清除缓存并删除托管 Profile，需要 confirm=true |

## 使用规范

- 调用方应将返回的签名资源 URL 下载到本地项目，不要生成对远程 Lanhu 签名 URL 的长期依赖。
- 不得在日志、异常或 MCP 响应中记录或输出凭据信息。
- 登出必须调用 `lanhu_auth_logout` 并传 `confirm=true`，或 CLI `--confirm`，仅删除托管的标记 Profile。
- 托管 Chrome Profile 仅存在于本地；认证凭据从不通过 MCP 网络传输。

## 常见错误

| 状态 | 说明 | 处理 |
|---|---|---|
| `auth_required` | 凭据无效或过期 | 运行 `lanhu-design-mcp auth open`，或检查 ego lite 是否已登录蓝湖 |
| `unsupported_platform` | 仅有托管 Chrome 回退在 macOS 支持 | 在 macOS 上安装 ego lite，或改用 macOS 设备 |
| `dependency_missing` | Playwright Python 库或 Chrome 不可用 | 检查安装依赖，或使用已登录蓝湖的 Ego Lite |
| `profile_locked` | 托管 Profile 被其他进程占用 | 等待完成后重试 |
| `cancelled` | 登录窗口在认证完成前关闭 | 重新运行 `lanhu-design-mcp auth login` |
| `timed_out` | 登录窗口 5 分钟内未完成认证 | 重新运行 `lanhu-design-mcp auth login` |

## 开发验证

```bash
git clone https://github.com/xiaoliuzhuan666/lanhu-design-mcp
cd lanhu-design-mcp
uv sync --dev
uv run pytest
```

若本机设置了带中括号 IPv6 条目的 `NO_PROXY`（例如 `127.0.0.1,localhost,::1,[::1]`），httpx 会把它解析成非法端口并直接抛 `InvalidURL`，所有验证都会误判为未登录。本项目在发请求前会调用 `netenv.sanitize_proxy_env()` 清掉这类条目，测试也覆盖了这个场景。

## 许可证

MIT
