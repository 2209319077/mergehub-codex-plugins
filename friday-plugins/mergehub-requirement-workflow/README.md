# MergeHub Requirement Workflow（Friday 插件）

从 Codex 插件 `mergehub-requirement-workflow` 0.9.0 复制改造而来，保留原有 MCP 工具、技能说明、业务逻辑和测试，适配 Friday 的扩展方式。当前同步至 0.9.1，支持 Windows 浏览器授权。

## 与 Codex 插件的差异

- Friday 没有 Codex 的 `.codex-plugin/plugin.json` / marketplace 机制；Friday 通过 **Agent Skill（`SKILL.md`）+ 本地 stdio MCP 服务器** 加载扩展。
- 新增 `friday-plugin.json`：声明插件元数据、技能目录和本地 MCP 启动配置。
- 新增 `scripts/install_friday.py`：把本插件注册到当前 Friday profile 的 `native/config/opencode.json`，只修改 `skills` 和 `mcp.servers.mergehub`，保留其他配置。
- MCP 服务器名从 `mergehub_requirement_workflow` 改为 `mergehub`，Friday 中工具名会带前缀，例如 `mergehub_list_requirement_tasks`、`mergehub_record_work_item`；`SKILL.md` 已补充说明。
- 本地 MCP 配置为 `codemode: false`、`protocol: legacy`，让工具直接出现在 Friday 会话中，兼容现有 MCP 2024-11-05 握手。
- 提示词和浏览器授权页中的 Codex 文案已改为 Friday；后端接口路径 `/api/codex/...`、字段 `codexSessionId` 等协议保持不变。
- 本地数据目录默认仍为 `~/.mergehub/requirement-workflow`，可与原 Codex 插件共用已有连接和记录。
- 创意中心的提示词、技能指南和工具说明中的 Codex 文案已改为 Friday；`idea_checks.py` 优先复用本机已有的 Codex 运行时 Node.js（自带 Playwright），找不到时回退到系统 `node`，两种方式都从 `~/.mergehub/idea-browser/node_modules` 加载本地安装的 Playwright。

## Windows 浏览器授权（0.9.1）

在 Windows 上使用原生 Python 运行 0.9.0 插件时，插件无法保存浏览器授权会话。0.9.1 使用 Windows 凭据管理器，凭据仅供本机当前用户使用，按插件数据目录（`MERGEHUB_REQUIREMENT_WORKFLOW_DIR`）隔离。两个客户端共用同一数据目录时也共用会话。断开成功后删除对应凭据。保存失败时不会改用明文文件。

**Windows 复查步骤**

1. 升级插件并重启 Friday，说「请连接 MergeHub」，在同一台电脑的浏览器中核对账号并点击「确认授权」。
2. 说「查看 MergeHub 连接状态」，确认状态为 `connected`。重启 Friday 后再次查询，确认账号不变且仍为 `connected`。
3. 说「断开 MergeHub」，成功后再次查询，确认状态为 `disconnected`。

若授权失败，查看 `mergehub_login_status` 返回的 `errorCode` 和 `message`，区分本地存储失败、网络或证书问题、服务端拒绝和响应异常。反馈时只提供这两个字段，不要发送回调链接或令牌。

## 创意中心（0.9.0）

在 MergeHub 网页的「研发管理 → 创意中心 → 灵光一现」记录想法后，在 Friday 中说「拉取我的创意，基于 IDEA000012 的 V2 一起完善」。插件按已确认的分支匹配或克隆云效仓库，Friday 在隔离浏览器中点击、断言并检查截图后上传版本；每版单独询问是否生成配套 PRD，提交每次修订前重新验证对应原型。已转需求的版本定版，只能复制为新创意后迭代。详见[创意流程和参数示例](skills/requirement-workflow/idea-guide.md)。

交互自测需要 Node.js 20+、Playwright 和 Chrome 或 Chromium。Friday 版本优先使用本机已有的运行时（例如已安装的 Codex 运行时），也支持系统 Node.js 及本地安装。缺少 Playwright 时可在业务仓库外执行以下命令；已有系统 Chrome 可省略 Chromium 下载：

```bash
npm install --prefix "$HOME/.mergehub/idea-browser" playwright
"$HOME/.mergehub/idea-browser/node_modules/.bin/playwright" install chromium
```

单纯查询创意、复制创意和已有研发工作流不依赖浏览器自测环境。插件仅在本机私有临时目录保存拉取的参考图、文档、原型源码及自测截图，使用结束后可按返回路径清理。

## 安装到本机 Friday

先预览（不写入配置）：

```bash
cd friday-plugins/mergehub-requirement-workflow
python3 scripts/install_friday.py --dry-run
```

安装：

```bash
python3 scripts/install_friday.py
```

脚本会自动找到 `~/.friday-server/profiles/*/*/native/config/opencode.json`。如果有多个 profile，请用 `--config` 或环境变量 `FRIDAY_PROFILE_DIR` 指定。安装前脚本会启动一次 MCP 自检并列出可用工具数量；原配置首次修改前会备份为 `opencode.json.mergehub.bak`。

卸载：

```bash
python3 scripts/install_friday.py --uninstall
```

Friday 会自动重载配置；如果当前会话还没出现工具，新建会话或重启 Friday。

## 配置示例

安装脚本会写入类似配置（路径按本机实际位置展开）：

```jsonc
{
  "mcp": {
    "servers": {
      "mergehub": {
        "type": "local",
        "command": ["python3", "/path/to/friday-plugins/mergehub-requirement-workflow/scripts/mcp_server.py"],
        "cwd": "/path/to/friday-plugins/mergehub-requirement-workflow",
        "codemode": false,
        "protocol": "legacy"
      }
    }
  },
  "skills": [
    "...原有路径...",
    "/path/to/friday-plugins/mergehub-requirement-workflow/skills"
  ]
}
```

服务器会继承启动 Friday 时的环境变量，原有 `MERGEHUB_REQUIREMENT_WORKFLOW_DIR`、`MERGEHUB_API_BASE_URL`、`MERGEHUB_TOKEN_NAME`、`MERGEHUB_TOKEN_VALUE` 仍可用；安装时只会把已存在的非敏感变量（例如目录和 API 地址）写入 MCP 的 `environment`，不会把 token 等秘密写入配置文件。

## 使用

安装后在 Friday 中说：

```text
请连接 MergeHub，拉取我的任务。
```

或直接使用原来的 QA、Bug、需求、上线单、研发交付和联调指令。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

测试覆盖 Friday 安装脚本与创意中心。运行 `MERGEHUB_TEST_BROWSER=1 python3 -m unittest discover -s tests -v` 可额外包含真实浏览器交互自测。MCP 自检可列出 92 个工具。
