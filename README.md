# MergeHub Codex Plugins

MergeHub Codex plugin marketplace for team use.

Repository:

```text
https://github.com/2209319077/mergehub-codex-plugins
```

## Included Plugins

- `mergehub-requirement-workflow` (0.9.1): Explore ideas, verify interactive prototypes, and maintain paired PRDs. Manage requirements and release orders, including publication, members, approvals, linked requirements, code checks and Markdown export. Pull tasks and docs, upload plans, record development runs, submit self-tests, verify integration merges, complete tasks on release linking, and keep daily work records.

## Friday 插件

`friday-plugins/mergehub-requirement-workflow` 是从上述 Codex 插件复制改造的 Friday 版本，当前同步至 0.9.1。沿用 `SKILL.md`、全部 92 个 MCP 工具和本地 Python MCP 服务器，新增 Friday 配置文件与安装脚本。创意中心、需求、上线单、QA、Bug、研发交付、联调和每日工作记录在 Friday 中同样可用，面向用户的提示词已改为 Friday，后端 `/api/codex/...` 协议保持不变。安装、配置示例与创意中心说明见 [Friday 插件说明](friday-plugins/mergehub-requirement-workflow/README.md)。

See the [management guide](plugins/mergehub-requirement-workflow/skills/requirement-workflow/management-guide.md) for the management and lookup tools. Updates merge provided fields into current server values; arrays replace in full. Existing backend permissions and lifecycle checks apply.

Run verification with `python3 -m unittest discover -s plugins/mergehub-requirement-workflow/tests -v`.

Friday 版本在 `friday-plugins/mergehub-requirement-workflow` 目录运行 `python3 -m unittest discover -s tests -v`。加 `MERGEHUB_TEST_BROWSER=1` 可包含真实浏览器交互自测。

See the [Bug workflow](plugins/mergehub-requirement-workflow/skills/requirement-workflow/bug-guide.md) for reporting, human approval, Git auto-fill, task delivery, and QA verification. Requires MergeHub and StarOps with the Bug module installed.

## Windows 浏览器授权 0.9.1

在 Windows 上使用原生 Python 运行 0.9.0 插件时，插件无法保存浏览器授权会话。0.9.1 使用 Windows 凭据管理器，凭据仅供本机当前用户使用，按插件数据目录（`MERGEHUB_REQUIREMENT_WORKFLOW_DIR`）隔离。两个客户端共用同一数据目录时也共用会话。断开成功后删除对应凭据。保存失败时不会改用明文文件。

**Windows 复查步骤**

1. 升级插件并重启 Codex 或 Friday，说「请连接 MergeHub」，在同一台电脑的浏览器中核对账号并点击「确认授权」。
2. 说「查看 MergeHub 连接状态」，确认状态为 `connected`。重启客户端后再次查询，确认账号不变且仍为 `connected`。
3. 说「断开 MergeHub」，成功后再次查询，确认状态为 `disconnected`。

若授权失败，查看 `mergehub_login_status` 返回的 `errorCode` 和 `message`，区分本地存储失败、网络或证书问题、服务端拒绝和响应异常。反馈时只提供这两个字段，不要发送回调链接或令牌。

## 创意中心 0.9.0

升级 MergeHub、StarOps 并执行创意中心迁移，给使用者分配 `idea:use`。在「灵光一现」里选择项目，输入想法。然后在 Codex 中说「拉取我的创意，基于 IDEA000012 的 V2 一起完善」。插件按已确认的分支匹配或克隆云效仓库，使用本机 Git 授权。Codex 在隔离浏览器中点击、断言并检查截图后上传版本。每版单独询问 PRD，提交每次修订前重新验证对应原型。已转需求的版本只能复制为新创意后迭代。详见[创意流程和参数示例](plugins/mergehub-requirement-workflow/skills/requirement-workflow/idea-guide.md)。

交互自测需要 Node.js 20+、Playwright 和 Chrome 或 Chromium。插件优先复用已有 Codex 本地运行环境，也支持系统 Node.js 及本地安装。缺少 Playwright 时可在业务仓库外执行以下命令。已有系统 Chrome 可省略 Chromium 下载。

```bash
npm install --prefix "$HOME/.mergehub/idea-browser" playwright
"$HOME/.mergehub/idea-browser/node_modules/.bin/playwright" install chromium
```

在插件仓库根目录运行 `MERGEHUB_TEST_BROWSER=1 python3 -m unittest discover -s plugins/mergehub-requirement-workflow/tests -v` 可包含真实浏览器自测。单纯查询创意、复制和已有研发工作流不依赖浏览器自测环境。插件仅在本机私有临时目录保存拉取的参考图、文档、原型源码及自测截图，使用结束后可按返回路径清理。

## 研发交付 0.8.0

在研发任务中说“完成本次自测并整理交付产物”。插件按统一模板生成 `测试范围.md` 和 `自测报告.md`，按需交付 `前端对接文档.md`、`SQL变更.sql`、`nacos配置变更.yml`。明确说“提测”时插件重新核对当前运行的文件和自测结论。

本次更新仅涉及插件。直接调用 MCP 的客户端需要更新 `submit_development_self_test` 的 `delivery`、`developmentRunId`、`environment` 和 `mark_development_done` 的 `developmentRunId`、`changes`。详见[研发交付规范和示例](plugins/mergehub-requirement-workflow/skills/requirement-workflow/delivery-guide.md)。历史记录不迁移。

## 产品经理创建需求

在 Codex 打开业务项目后说“帮我创建需求，订单列表支持按门店批量导出，后端由李明负责”。插件先保存草稿，再询问是否需要文档预检。选择需要时，Codex 结合当前项目的实现和测试核对可行性。之后只追问缺少的角色，最后展示发布预览。选择保留草稿不会生成任务或通知成员。

详见[产品经理流程](plugins/mergehub-requirement-workflow/skills/requirement-workflow/product-guide.md)。0.5.0 调整了 `publish_requirement` 的调用方式。旧客户端必须先调用 `prepare_requirement_publication`，取得用户对预览的明确同意后再传入 confirmationKey 和 confirmed=true。预览在当前插件进程内有效 15 分钟，发布前重新核对草稿和成员。后端没有原子版本校验，仍需避免在发布瞬间并发编辑。

## Access Guide

### 1. Add The Marketplace

Run this once in a local terminal:

```bash
codex plugin marketplace add 2209319077/mergehub-codex-plugins
```

If you already have the marketplace, refresh it by its configured name and update the plugin. Restart Codex afterwards.

```bash
codex plugin marketplace upgrade mergehub
codex plugin add mergehub-requirement-workflow@mergehub
```

### 2. Install The Plugin

Open the Codex plugin marketplace and install:

```text
MergeHub Requirement Workflow
```

The underlying plugin name is:

```text
mergehub-requirement-workflow
```

### 3. Connect in your browser

After updating the MergeHub backend and web UI, ask Codex:

```text
请连接 MergeHub，拉取我的任务。
```

The plugin opens https://merge-hub.rosettalab.top by default. Confirm your account in the local browser. Sign in with DingTalk or your account if prompted. Never paste a password or token into chat. The plugin must run on the same computer as the browser.

For a different site, specify the HTTPS origin in the prompt. For split deployments, supply both `apiBaseUrl` and `webBaseUrl`. Local development uses http://127.0.0.1:8080 and http://127.0.0.1:5174 respectively.

### 4. Check or revoke access

Ask “查看 MergeHub 连接状态” or “断开 MergeHub”. The plugin session has the user's current permissions and lasts up to seven days. Web logout is independent. Disconnect before changing accounts. Windows stores the session in Windows Credential Manager. macOS stores the session in Keychain. Other POSIX hosts use a private browser-session.json file with mode 0600 in the workflow directory. Existing environment credentials and legacy worklog configuration are separate and are not removed by disconnect.

The browser sends a one-use code to a random port on 127.0.0.1. The plugin exchanges it using the original PKCE verifier. Browser consent times out after five minutes. The code expires after 60 seconds. The current backend uses in-process Sa-Token storage, so both requests must reach the same instance. A multi-instance deployment needs shared session storage and atomic single-use code consumption.

### 5. Common Issues

If the plugin is not visible in Codex:

- Make sure the marketplace was added with `codex plugin marketplace add 2209319077/mergehub-codex-plugins`.
- Run `codex plugin marketplace upgrade mergehub` after repository updates, then update the plugin as shown above.
- Restart Codex if the marketplace list does not refresh.

If task listing fails:

- Confirm MergeHub backend is reachable from the local machine.
- Confirm `MERGEHUB_API_BASE_URL` has no trailing path such as `/api`.
- On 401, reconnect with `login_mergehub`. On 403, check the account's permissions.
- Confirm both the website and the backend have been upgraded. Allow the browser to return to 127.0.0.1.

## Repository Layout

```text
.agents/plugins/marketplace.json
plugins/mergehub-requirement-workflow/
friday-plugins/mergehub-requirement-workflow/
```

Codex reads `.agents/plugins/marketplace.json`, then resolves the plugin from `./plugins/mergehub-requirement-workflow`.

Friday reads `friday-plugin.json` and the skill under `friday-plugins/mergehub-requirement-workflow/skills/requirement-workflow/`; `scripts/install_friday.py` registers the local MCP server and skill path in the Friday profile.

## 研发联调和上线单关联 0.7.0

例如「把这个任务的代码合并到 dev 分支」或「合到 test 并推送到 origin」。插件核验 Git 后，将当前负责人的研发任务从研发中更新为联调中。明确要求推送时以远端分支为准。合并冲突、仅创建合并请求、目标分支不包含源提交时不更新。需要配套支持联调接口的 MergeHub 服务。

创建上线单或在草稿中新增关联需求后，新关联需求下的所有任务统一完成。真实测试结果和上线前的阻塞 Bug 检查保留。解除关联不会撤销完成状态。

## 测试人员使用 0.6.0

“请测试 REQ000064，环境为预发，使用门店管理员账号。生成用例给我审核，确认后完成测试，附截图和 Markdown 报告，发现 Bug 时向我确认。”

先更新 MergeHub 后端与 StarOps 并执行配套数据库迁移。测试任务负责人在我的任务中手动审核。Codex 自主选择测试方法。报告及脱敏图片按批次保留，回归可说“帮我回归待验证的 Bug”。详见[测试流程](plugins/mergehub-requirement-workflow/skills/requirement-workflow/qa-guide.md)。
