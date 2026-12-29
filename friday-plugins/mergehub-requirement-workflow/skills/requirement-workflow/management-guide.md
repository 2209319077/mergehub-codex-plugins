# 需求与上线单操作

管理工具默认使用插件已授权的账号。首次连接或收到 401 时调用 `login_mergehub`，等用户在本机浏览器确认，再通过 `mergehub_login_status` 核对账号。不要索取登录凭据。

## 需求

创建、预检、分配和发布请先读 [产品经理流程](product-guide.md)。预检无需开启评审会。

- `list_requirements`、`get_requirement(requirementId)` 查询需求和编号、状态、成员及任务。
- `create_requirement(data)` 创建功能需求草稿，缺陷请走 [Bug 清单](bug-guide.md)。至少填写 `title`。其他字段为 `requirementType`、`description`、`documentUrl`、`priority`、`expectedReleaseAt`、`members`。
- `update_requirement(requirementId, data)` 编辑草稿或评审中的需求，先读取现有值，再合并指定字段。已发布需求调整人员用 `update_requirement_members`。
- `update_requirement_members(requirementId, data.members)` 替换完整成员列表。成员使用 `userId`、`roleType`、可选 `roleName`，角色例如 `backend_dev`、`frontend_dev`、`testing`。先查询 `find_requirement_people` 解析真实用户 ID，保留仍需参与的成员。后端可能创建任务并通知成员。
- `prepare_requirement_precheck` 读取待分析的最新正文，Friday 根据当前业务项目完成预检。
- `find_requirement_people` 查询启用账号，`add_requirement_members` 追加草稿成员并保留已有人员。
- `prepare_requirement_publication` 核对人员并生成发布预览。预览后取得用户明确授权才调用 `publish_requirement` 生成任务并通知成员。`close_requirement` 关闭需求。只在用户要求相应动作时调用。
- `list_requirement_tasks_for_requirement(requirementId)` 查询该需求下全部任务。既有 `list_requirement_tasks` 仍查询当前用户的任务。

## 上线单

- `list_release_orders`、`get_release_order(releaseOrderId)` 查询上线单。用详情读取最新 revision 和 requirementIds。
- `create_release_order(data)` 创建草稿，填写 `title` 和 `projectId` 或 `projectIds`。仅有测试填写权限时，省略 `releaseBranch`、`branchPipelines` 和配置等研发字段。创建时直接传入经核对的 requirementIds，可以关联已发布的进行中需求和已完成需求。建单会同步分支，并将关联需求下全部任务标记为完成，保留测试记录和阻塞 Bug 检查。
- `update_release_order(releaseOrderId, data)` 先读取已有值再合并修改。支持后端 ReleaseOrderRequest 全部字段，包括负责人、环境、版本、时间、发布内容、配置快照和回滚原因。
- `list_projects`、`list_project_repositories(projectId)`、`list_users`、`list_project_configs` 用于查找项目、仓库分支、负责人、配置 ID。不要猜测 ID。
- 多仓库分支使用完整 `branchPipelines` 数组，每项可包含 `projectRepositoryId`、`projectName`、`repositoryName`、`branchName`、`pipelineUrl`。修改流水线 URL 或多分支上线单时使用该数组。
- `list_release_order_requirements` 查询关联需求，`set_release_order_requirements(releaseOrderId, data.requirementIds, data.revision)` 替换完整关联列表，空数组清空关联。先读取详情，保留未要求移除的关联。修改关联时必须携带核对过的 revision。仅新增关联会触发任务完成，移除关联不会重开任务。遇到版本冲突，重新核对差异后再提交。
- `run_release_order_code_check` 执行并保存代码检查，`get_release_order_code_check` 获取最近检查结果。
- `submit_release_order_review` 发起钉钉审批，`mark_release_order_released` 标记已上线并可能应用配置。`admin_update_release_order_status(data.status, data.rollbackReason)` 是管理员专用状态调整，可能应用或恢复配置。只按用户明确要求调用，遵守后端权限与状态转换校验。
- `delete_release_order` 删除指定上线单，先读取并核对目标。`export_release_order_markdown` 返回完整 Markdown 内容。

## 更新与异常处理

编辑工具中的 `data` 是待修改字段。省略字段保留当前值，`null` 清空可空文本，数组整体替换。日期使用 `YYYY-MM-DDTHH:mm:ss`，与服务端业务时区一致。需求与上线单没有原子 PATCH 或版本号校验，读取后更新期间并发编辑可能覆盖其他人的修改，协作时应核对最终内容。

权限由后端执行，插件不会绕过权限和审批。遇到 401 更新凭证，403 核对权限，400 根据后端业务限制修正参数。创建、发布、审批、上线等请求超时后先查询实际状态，再决定是否重试，避免重复创建或重复通知。

示例（同时传入当前连接凭证）

```json
{"requirementId": 42, "data": {"description": "更新后的完整需求说明"}}
```

```json
{"data": {"title": "12 月版本发布", "projectIds": [2], "environmentType": "prod", "branchPipelines": [{"projectRepositoryId": 6, "branchName": "release/20261207", "pipelineUrl": "https://example.com/pipeline/123"}]}}
```
