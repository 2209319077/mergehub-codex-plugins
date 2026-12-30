---
name: requirement-workflow
description: Use for MergeHub ideas (创意中心、灵光一现、拉取或复制创意、验证交互原型、配套 PRD 生成和修订), MergeHub QA (自动测试、测试用例、用例审核、测试截图、测试报告、Bug 回归), or when reporting, analyzing, fixing or verifying MergeHub bugs (Bug 清单、缺陷处理、人工审核), or when creating, prechecking, staffing, publishing, editing or closing MergeHub requirements (产品经理、需求中心、创建需求、需求文档预检、分配前后端与测试、发布需求), managing release orders and approvals, operating requirement tasks from Friday (把任务代码合并到测试分支、合到 dev、联调中、提测), uploading plans, syncing development progress, recording commits or artifacts (研发产物、前端对接文档、SQL 变更、Nacos 配置、测试范围、自测报告), or recording Friday work items for MergeHub daily reports.
---

# MergeHub Requirement Workflow

Use this skill to operate MergeHub requirement delivery from Friday and keep structured work records for MergeHub daily reports.

## Connect to MergeHub

Use the local plugin session for all MergeHub tools. Never ask for a satoken, browser cookie, password, or verification code. Never inspect browser storage. Do not call configure_mergehub for browser login.

1. For an ordinary task, call the requested tool without credentials. Use the environment specified by the user if given. When explicitly asked to connect, when no session is available, or after HTTP 401, call `login_mergehub`. The default site is https://merge-hub.rosettalab.top. Pass `apiBaseUrl` and, for separate web and API origins, `webBaseUrl` only for the user's chosen environment.
2. The plugin opens the local browser. Tell the user to verify the site and account, log in with DingTalk or their MergeHub account if needed, and click 确认授权. Only the user can authorize. While pending, call `mergehub_login_status` with `waitSeconds: 20` until connected, cancelled, failed or timed out. Do not launch another browser while pending.
3. After connected, verify the account and continue the original read. For a write, first verify current server state and original authorization, especially if the account changed. Never replay an uncertain write. On cancellation, stop. On timeout, report the status. If `mergehub_login_status` returns `failed`, report its `errorCode` and `message` to distinguish local storage, network or certificate errors, server rejection and invalid responses. Never share the callback URL. HTTP 403 is a permissions issue.
4. Use `mergehub_login_status` to check the connection and `logout_mergehub` when the user asks to disconnect or switch accounts. Only one browser session is active at a time. Browser login lasts up to seven days. On Windows, the plugin uses Windows Credential Manager for the current user on this machine, with one entry per workflow data directory. A successful disconnect deletes that entry. Never fall back to plaintext storage.

## 创意中心

用户从 Friday 拉取、探索、复制或完善创意和配套 PRD 时，先读 [idea-guide.md](idea-guide.md)。创意独立于研发任务和正式需求。先确认版本和各仓库分支，只读业务代码。本机真实浏览器交互验证并检查截图后才能上传原型、让用户体验。每版分别询问 PRD 意愿，未经明确同意不生成。新增和修订 PRD 都必须在提交前逐项核对实测原型。已转需求的版本定版，后续复制指定版本为新创意。

## QA tasks

For QA and regression read [qa-guide.md](qa-guide.md). Submit business scenarios for manual review. Wait for the test owner to approve the latest version on the web. No override. Friday chooses how to test. Archive evidence against the QA task independently of developer artifacts and formal acceptance. For bugs also read the Bug guide.

## Bug workflow takes precedence over generic task instructions

For any MergeHub Bug, read [bug-guide.md](bug-guide.md). Use a specific existing development task, never create a hotfix requirement. Before a human reviews the exact cause and solution in MergeHub and `start_bug_fix` succeeds, do read-only analysis only. Never act as the human reviewer, submit approval through another tool, edit code, or use the generic plan override. Do not automatically record or sync Bug work into daily reports or SP.

## Product manager workflow

For product requirements, read [product-guide.md](product-guide.md) before creating, prechecking, assigning or publishing. Save the draft first. Ask whether to precheck the PRD. If yes, Friday must inspect the current business project and return an evidence-based feasibility and acceptance review. Ask only for missing frontend, backend and testing owners. Explicitly distinguish “not involved” from “undecided”. Preview the final draft, then ask separately whether to publish. Never publish without an affirmative answer to that exact preview. No reply means keep the draft.

## Requirements and release orders

Use the management tools described in [management-guide.md](management-guide.md) for requirements and release orders. Resolve numeric IDs with list/get tools before writes. Backend permissions and lifecycle rules apply.

## When To Record Work

Record a work item when a task produces durable value:

- implemented or changed code
- designed a feature or API
- ran meaningful verification
- changed configuration, schema, deployment, or release behavior
- committed, pushed, deployed, or prepared release notes

Do not record ordinary chat, repeated failed attempts, command noise, or temporary exploration unless it changes the final conclusion.

## Tool Workflow

Use the `mergehub` MCP tools. In Friday they are exposed with the `mergehub_` prefix, for example `mergehub_list_requirement_tasks` and `mergehub_record_work_item`; the bare tool names below are used for brevity:

1. `record_work_item`: append or update one local work item in SQLite.
2. `sync_to_mergehub`: upload pending local items to MergeHub.
3. `get_today_worklog`: inspect the local work record draft.
4. `login_mergehub`, `mergehub_login_status`, `logout_mergehub`: connect, check and revoke the plugin session.
5. `health_check`: inspect local storage and sync configuration.

Requirement-task tools are also available in this plugin:

1. `list_requirement_tasks`: pull tasks assigned to the current MergeHub user.
2. `get_requirement_task`: inspect one task.
3. `get_requirement_document`: fetch the linked requirement description, document URL, members, and tasks before drafting a plan. Prefer passing `taskId`; `requirementId`, `requirementNo`, and `requirementUuid` are also supported.
4. `submit_requirement_plan`: upload Friday's implementation plan.
5. `start_development_run`: start development and receive the required `feature_..._REQ000001` or `hotfix_..._REQ000001` branch.
   This tool first fetches the task and verifies that `latestPlan.planStatus` is `approved`.
   If the plan is missing, submitted, rejected, or superseded, stop and ask the user:
   `MergeHub 方案未通过，是否确认无视未通过的实现方案直接开发？`
   Only after the user explicitly confirms may you call it again with `ignoreUnapprovedPlan: true`.
   In that override path, the tool returns a direct-development context instead of creating a MergeHub development run.
6. `sync_development_progress`: update development-run progress. `runStatus=completed` does not complete the task.
7. `record_development_commit`: upload a commit; pass `requirementNo` to locally verify the commit message carries the requirement number.
8. `record_development_artifact`: upload additional delivery artifacts such as XXL-JOB or feature flags. Use the delivery workflow below for standard files. Inspect existing task artifacts first; when updating an artifact, delete the exact old artifact successfully before uploading its replacement, and skip unchanged content. For every changed artifact, pass the complete deliverable text in `artifactContent`; never replace it with a summary, excerpt, diff, ellipsis, or external URL.
9. `delete_development_artifact`: delete one artifact using its exact `artifactId` and its own `developmentRunId` as `runId`. HTTP 204 with an empty body is success. Requires `requirement:artifact:write` and the current task assignee; admin does not bypass task ownership.
10. `submit_development_self_test`: read [delivery-guide.md](delivery-guide.md), supply the structured delivery and real self-test results. This publishes standard files and verifies them before recording the self-test.
11. `mark_task_integrating`: verify a successful merge and move the assigned development task from 研发中 to 联调中.
12. `mark_development_done`: only for an explicit 提测 request after a passed self-test. This records a handoff and can notify testers. Never call it just because code was merged.

Before drafting or resubmitting an implementation plan, call `get_requirement_document` and use the latest MergeHub requirement description and document URL as input. If the returned `documentUrl` points to an external DingTalk document whose body is not synced into MergeHub, state that only the in-platform description and external URL were available.

## 合入测试分支与任务完成

当用户要求“帮我将这个任务代码合并到测试分支”或“合到 dev”时，先核对本人任务、需求编号、项目、登记的研发分支和目标分支。只在对应关系有歧义时询问。按用户授权实际合并，保留本地已有改动。只在要求推送时推送。

- 目标为 dev、develop、test、testing、qa 或 sit，合并成功后调用 `mark_task_integrating(taskId, repositoryPath, sourceBranch, targetBranch)`。传本地仓库绝对路径及不带远端前缀的分支名。若用户要求推送，必须在推送成功后传入 `remote` 复核远端，不能降级为本地验证。
- 发生冲突、合并或推送失败、只开了合并请求、尚未核实合入、目标为主干或生产分支时，不更新联调状态。分开报告 Git 结果与 MergeHub 状态。若仅状态同步失败，核对任务后重试同步，避免重复合并。
- 自测、提测、测试通过及开发运行结束均不触发任务完成。新建上线单或给草稿新增关联需求时，服务端将新关联需求的全部任务置为已完成。无需逐项操作、补写测试通过或创建额外上线单。移除关联不会重开任务。

## 研发交付（必读）

研发任务交付、整理产物、自测及正式提测前，读取 [delivery-guide.md](delivery-guide.md)。开发结束主动检查需求、代码实际变更和部署步骤，判断前端对接、数据库和 Nacos 影响。无需用户逐项提醒。未执行的检查如实记录。只做合并请求时不自动提测。

- 由 `submit_development_self_test` 统一生成并同步 **测试范围.md、自测报告.md**，按需同时交付 **前端对接文档.md、SQL变更.sql、nacos配置变更.yml**。无需变更的字段显式传 null。不要另起文件名或重复调用单文件上传。禁止对历史运行补传或清理。
- 仅在明确要求提测、当前自测成功且产物完整时，用当前 `developmentRunId` 和重新核对的 `changes` 调用 `mark_development_done`。缺件、校验失败或提交结果不明时先核实和补齐。不可跳过失败检查。

## Additional Artifact Content

For development artifact updates only (QA reports are immutable), **delete the old artifact, then upload the complete new artifact**:

1. Call `get_requirement_task` for the current task and inspect its `artifacts`. Identify the exact old artifact by task, file, type, project, and environment; use its `id` as `artifactId` and its `developmentRunId` as the deletion `runId`. The latest run may differ. Never delete a same-named artifact from another task or guess an ambiguous target.
2. Read and prepare the complete new source content and upload metadata before deleting. Compare with the existing artifact; if nothing changed, do not delete or upload again.
3. If an old artifact exists and has changed, call `delete_development_artifact` with the verified identifiers. Only after confirmed success call `record_development_artifact` with the complete new content and the intended development run for the current task. A new artifact with no old version can be uploaded directly.
4. If deletion fails or its outcome is uncertain, stop the replacement and report the failure. Re-read the task before deciding any retry; do not blindly upload, retry deletion, or delete other same-named artifacts. If deletion succeeds but upload fails, retain the prepared content and re-read the task. Report the replacement as missing only after confirming it was not created; an upload timeout means its outcome is uncertain. Retry only the missing upload after verification, and never delete the old artifact again.

Before calling `record_development_artifact`, read the complete source artifact and upload its full deliverable content in `artifactContent`, preserving executable statements, configuration keys, ordering, and formatting needed to apply or review it.

- Upload the complete SQL script, configuration document, job definition, permission/menu definition, feature-flag configuration, migration note, or other text artifact.
- Write human-readable explanatory artifacts—such as integration guides, API documentation, deployment instructions, test reports, and migration notes—as complete GitHub-Flavored Markdown. Use `artifactType=MARKDOWN` or a descriptive `*_DOC`/`*_GUIDE` type and prefer an `.md` artifact name so MergeHub can render it correctly.
- Keep machine-applied artifacts such as SQL, JSON, YAML, XML, properties, and CSV in their complete native format. Do not wrap or rewrite those files as prose Markdown; MergeHub renders supported native formats separately.
- Do not upload only a summary, selected lines, a diff, a shortened excerpt, or content containing omission markers such as `...`.
- Do not use `artifactName`, `externalUrl`, progress summaries, worklog summaries, or self-test `artifactSummary` as a substitute for `artifactContent`.
- If one delivery contains multiple independently applicable files, record each file as its own artifact with its complete content. If they must be applied together, include every file in full with unambiguous file headings.
- For `hasChange=false`, omit `artifactContent` only when there is genuinely no changed artifact to deliver.
- Keep secrets and sensitive values out of MergeHub. Redact only the sensitive value, mark the exact redaction location, and otherwise retain the complete deliverable structure.


If MergeHub sync fails, keep the local record and mention the sync failure briefly.

## Work Item Shape

Prefer one work item per coherent objective. Use this structure:

- `projectName`: product or repository, for example `MergeHub`
- `role`: `development`, `testing`, `product`, or `ops`
- `summary`: concise outcome, not a vague activity
- `details`: specific changes or analysis points
- `deliverables`: files, APIs, pages, docs, SQL, commits, or deployment artifacts
- `verification`: commands run, checks passed, or manual validation status
- `risks`: unverified areas, production caveats, assumptions, or follow-up questions
- `spReadyContent`: Markdown suitable as SP evaluation input
- `metadata`: repo path, branch, command names, commit hash, or source context when useful

## SP-Ready Markdown

`spReadyContent` should be understandable without the original conversation:

```markdown
### 工作项：<summary>

- 项目：<projectName>
- 角色：<角色中文名>
- 背景：<why this work mattered>
- 工作内容：
  - <concrete action>
- 交付物：
  - <artifact>
- 验证方式：
  - <command or manual validation>
- 风险与待确认：
  - <risk or assumption>
```

## Privacy

Never record raw secrets, tokens, production passwords, private customer data, or full sensitive logs. Summarize them as redacted facts.

See `requirement-task-guide.md` for the requirement-task workflow and examples.
