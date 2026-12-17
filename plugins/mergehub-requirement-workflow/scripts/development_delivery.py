"""Render, reconcile and verify the current development run's standard deliverables."""

import re

FRONTEND = "前端对接文档.md"
SQL = "SQL变更.sql"
NACOS = "nacos配置变更.yml"
SCOPE = "测试范围.md"
REPORT = "自测报告.md"
TYPES = {FRONTEND: "MARKDOWN", SQL: "SQL", NACOS: "NACOS_YAML", SCOPE: "MARKDOWN", REPORT: "MARKDOWN"}
OPTIONAL = {"frontend": FRONTEND, "sql": SQL, "nacos": NACOS}
RESULTS = {"passed": "通过", "failed": "失败", "blocked": "阻塞"}
OUTCOMES = ["通过", "失败", "阻塞", "未执行"]


def text(description):
    return {"type": "string", "minLength": 1, "description": description}


def fields(properties):
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": list(properties)}


CASE = fields({
    "priority": text("如 P0、P1"),
    "steps": text("场景及操作步骤，写给测试人员"),
    "expected": text("可核对的预期结果"),
    "method": text("实际验证方式，未执行时说明计划方式"),
    "actual": text("真实结果及脱敏证据，未执行或阻塞时填写原因"),
    "outcome": {"type": "string", "enum": OUTCOMES},
})
DELIVERY = fields({
    "preparation": text("功能变化、测试入口、前置条件、账号与数据准备"),
    "cases": {"type": "array", "minItems": 1, "items": CASE},
    "regression": text("历史回归、范围边界、权限及数据隔离风险"),
    "version": text("分支、提交或实际构建版本、执行时间"),
    "followUp": text("遗留问题、未验证风险、复测安排及提测建议"),
    "frontend": {"type": ["string", "null"], "minLength": 1,
                 "description": "需要前端对接时按 delivery-guide.md 提供完整 Markdown，否则显式传 null"},
    "sql": {"type": ["string", "null"], "minLength": 1,
            "description": "有数据库变更时提供完整原生 SQL，含检查、验证及注释的回滚方案，否则显式传 null"},
    "nacos": {"type": ["string", "null"], "minLength": 1,
              "description": "有 Nacos 变更时提供增量 YAML，注明服务、增删改、生效与回滚，否则显式传 null"},
})
CHANGES = fields({key: {"type": "boolean", "description": f"本次变更是否需要{name}"} for key, name in OPTIONAL.items()})
HEADINGS = {
    FRONTEND: ("页面变化与兼容性", "接口与字段", "请求与响应示例", "异常与联调"),
    SCOPE: ("变化与准备", "必测场景", "回归范围与边界"),
    REPORT: ("结论与版本", "实测结果与证据", "遗留问题与复测", "交付清单"),
}


def validate_file(name, content):
    if not isinstance(content, str) or not content.strip():
        raise ValueError(f"{name} 缺少完整正文")
    if name in HEADINGS:
        parts = re.split(r"(?m)^##[ \t]+([^\n]+)\n", content)
        sections = {k.strip(): v.strip() for k, v in zip(parts[1::2], parts[2::2])}
        for heading in HEADINGS[name]:
            if not sections.get(heading):
                raise ValueError(f"{name} 缺少非空章节 ## {heading}")
        return
    if re.search(r"(?m)^\s*(```|~~~)", content):
        raise ValueError(f"{name} 请提交原生文件，去掉 Markdown 围栏")
    if name == SQL:
        # Keep multi-database batches ordered, with rollback instructions inert.
        stages = ("前置检查", "正向变更", "验证", "回滚")
        sections = re.split(r"(?m)^[ \t]*--[ \t]*(?:\d+[.、 ]*)?(前置检查|正向变更|验证|回滚)([^\n]*)", content)
        labels = sections[1::3]
        if not labels or len(labels) % 4 or labels != list(stages) * (len(labels) // 4):
            raise ValueError(f"{SQL} 请按 -- 前置检查、-- 正向变更、-- 验证、-- 回滚 分段")
        for label, note, block in zip(labels, sections[2::3], sections[3::3]):
            executable = [line for line in block.splitlines() if line.strip() and not line.lstrip().startswith("--")]
            if label == "回滚" and executable:
                raise ValueError(f"{SQL} 回滚语句必须逐行用 -- 注释")
            if label == "回滚" and not (note + block).strip(" -：:\r\t\n"):
                raise ValueError(f"{SQL} 需写明回滚方案或备份恢复步骤")
            if label != "回滚" and not executable:
                raise ValueError(f"{SQL} 缺少{label}语句")
    if name == NACOS:
        parts = [part for part in re.split(r"(?m)^---[ \t]*\r?$", content) if part.strip()]
        if not parts:
            raise ValueError(f"{NACOS} 缺少增量配置")
        for part in parts:
            if re.search(r"(?im)^[ \t]*#(?:[^\n]*[|｜])?[ \t]*(?:环境|environment|命名空间|分组|namespace|group|data[ _-]?id)\s*[:：]", part):
                raise ValueError(f"{NACOS} 请去掉配置定位信息，仅注明服务和变更说明")
            if not re.search(r"(?m)^#.*服务", part) or not all(re.search(r"(?m)^#.*" + k, part) for k in ("生效", "回滚")):
                raise ValueError(f"{NACOS} 每段需用 # 注明所属服务、生效和回滚方式")
            if not re.search(r"(?m)^[^\s#][^\n]*:", part) and not re.search(r"(?m)^#\s*删除[：:]\s*\S", part):
                raise ValueError(f"{NACOS} 缺少增量配置键或删除说明")


def row(*cells):
    def escape(cell):
        return cell.strip().replace("|", r"\|").replace("\r", "").replace("\n", "<br>")
    return "| " + " | ".join(map(escape, cells)) + " |"


def render(task, args):
    delivery = args["delivery"]
    cases = delivery["cases"]
    result = args["result"]
    if not cases:
        raise ValueError("测试范围至少需要一项场景")
    outcomes = [case["outcome"] for case in cases]
    if result == "passed" and any(value != "通过" for value in outcomes):
        raise ValueError("自测有失败、阻塞或未执行项，不能填报通过")
    files = {name: delivery[key].strip() for key, name in OPTIONAL.items() if delivery[key] is not None}
    title = f'{task["requirementNo"]} · 研发任务 #{task["id"]} · {task.get("taskTitle") or ""}'.strip(" ·")
    scope_rows, report_rows = [], []
    for index, case in enumerate(cases, 1):
        code = f"T{index:02d}"
        scope_rows.append(row(code, case["priority"], case["steps"], case["expected"]))
        report_rows.append(row(code, case["method"], case["expected"], case["actual"], case["outcome"]))
    files[SCOPE] = "\n".join([
        "# 测试范围", "", title, "", "## 变化与准备", "", delivery["preparation"], "",
        "## 必测场景", "", "| 编号 | 优先级 | 场景和操作 | 预期结果 |", "| --- | --- | --- | --- |",
        *scope_rows, "", "## 回归范围与边界", "", delivery["regression"],
    ]).strip()
    counts = "，".join(f"{status} {outcomes.count(status)} 项" for status in OUTCOMES)
    files[REPORT] = "\n".join([
        "# 自测报告", "", title, "", "## 结论与版本", "", f"自测结论：{RESULTS[result]}", "",
        f"共 {len(cases)} 项，{counts}。", "", f'自测环境：{args["environment"]}', "",
        delivery["version"], "", "## 实测结果与证据", "",
        "| 编号 | 验证方式 | 预期 | 实际与证据 | 结果 |", "| --- | --- | --- | --- | --- |",
        *report_rows, "", "## 遗留问题与复测", "", delivery["followUp"], "",
        "## 交付清单", "", *[f"- {name}" for name in files],
    ])
    return files


def current_files(task, args):
    if not isinstance(task, dict) or task.get("id") != args["taskId"] or not isinstance(task.get("artifacts"), list):
        raise ValueError("无法核对当前任务的完整产物，请重新读取任务")
    if task.get("taskStatus") == "completed":
        raise ValueError("已完成任务不再修改研发产物或提测")
    records = {}
    for item in task["artifacts"]:
        if item.get("developmentRunId") != args["developmentRunId"]:
            continue
        name = item.get("artifactName")
        if name not in TYPES:
            kind = (item.get("artifactType") or "").upper()
            if item.get("hasChange") and (kind in ("SQL", "NACOS", "NACOS_YAML", "FRONTEND_GUIDE")
                                          or (name or "").lower().endswith(".sql")):
                raise ValueError(f"当前运行已有非标准产物 {name}，请核对并合并到对应标准文件")
            continue
        if name in records:
            raise ValueError(f"当前运行存在多份 {name}，请核对具体产物 ID")
        records[name] = item
    return records


def verify(task, args, expected=None):
    records = current_files(task, args)
    required = set(expected) if expected is not None else {SCOPE, REPORT} | {
        name for key, name in OPTIONAL.items() if args["changes"][key]
    }
    missing = required - records.keys()
    if missing:
        raise ValueError("缺少本次研发产物：" + "、".join(sorted(missing)))
    if records.keys() - required:
        raise ValueError("变更声明与当前运行产物不一致，请核对：" + "、".join(sorted(records.keys() - required)))
    for name, item in records.items():
        content = item.get("artifactContent")
        if item.get("hasChange") is not True or item.get("artifactType") != TYPES[name]:
            raise ValueError(f"{name} 类型或变更标记不正确")
        validate_file(name, content)
        if expected is not None and content.strip() != expected[name]:
            raise ValueError(f"{name} 回读与预期不一致，请核对后再继续")
    if expected is None:
        report = records[REPORT]["artifactContent"]
        if not re.search(r"(?m)^自测结论：通过$", report) or re.search(r"(?m)\| (失败|阻塞|未执行) \|$", report):
            raise ValueError("本次自测报告未通过，不能提测")
        scope_ids = re.findall(r"(?m)^\| (T\d+) \|", records[SCOPE]["artifactContent"])
        passed_ids = re.findall(r"(?m)^\| (T\d+) \| .*\| 通过 \|$", report)
        if not scope_ids or scope_ids != passed_ids:
            raise ValueError("测试范围与已通过的自测场景编号不一致")
        listed = set(report.split("\n## 交付清单\n")[-1].strip().splitlines())
        if listed != {f"- {name}" for name in required - {REPORT}}:
            raise ValueError("自测报告交付清单不一致，请重新核对变更并自测")


def sync(task, args, read_task, delete, upload):
    """Prepare and check the whole batch before replacing any current-run file."""
    records = current_files(task, args)
    files = render(task, args)
    extra = records.keys() - files.keys()
    if extra:
        raise ValueError("声明不涉及但当前运行已有产物，请核对：" + "、".join(sorted(extra)))
    pending = []
    for name, content in files.items():
        validate_file(name, content)
        old = records.get(name)
        if old:
            if (old.get("artifactType") != TYPES[name] or old.get("environment") or old.get("externalUrl")
                    or old.get("projectId") != args.get("projectId")
                    or type(old.get("id")) is not int or old["id"] < 1):
                raise ValueError(f"{name} 的项目、类型或来源不匹配，无法安全替换")
            if old.get("hasChange") is True and (old.get("artifactContent") or "").strip() == content:
                continue
            if old.get("confirmedAt") or old.get("confirmedByUserId"):
                raise ValueError(f"{name} 已确认，不能自动删除或替换")
        pending.append((name, old))

    for name, old in pending:
        if old:
            if current_files(read_task(), args).get(name) != old:
                raise ValueError(f"{name} 已被修改，请重新核对")
            delete(old["developmentRunId"], old["id"])
        upload({"artifactName": name, "artifactType": TYPES[name], "artifactContent": files[name],
                "hasChange": True, "projectId": args.get("projectId")})
    verify(read_task(), args, files)
    return files
