#!/usr/bin/env python3
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import browser_login
import bug_tools
import idea_tools
import integration
import development_delivery as delivery
import requirement_tools
import qa_tools

DEFAULT_PLUGIN_NAME = "mergehub-requirement-workflow"
DEFAULT_PLUGIN_VERSION = "0.9.1"


def load_plugin_manifest():
    plugin_root = Path(__file__).resolve().parents[1]
    for manifest_path in (
        plugin_root / "friday-plugin.json",
        plugin_root / ".codex-plugin" / "plugin.json",
    ):
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


PLUGIN_MANIFEST = load_plugin_manifest()
PLUGIN_NAME = str(PLUGIN_MANIFEST.get("name") or DEFAULT_PLUGIN_NAME).strip() or DEFAULT_PLUGIN_NAME
PLUGIN_VERSION = str(PLUGIN_MANIFEST.get("version") or DEFAULT_PLUGIN_VERSION).strip() or DEFAULT_PLUGIN_VERSION
DATA_DIR = Path(
    os.environ.get("MERGEHUB_REQUIREMENT_WORKFLOW_DIR")
    or "~/.mergehub/requirement-workflow"
).expanduser()
DB_PATH = DATA_DIR / "worklog.sqlite3"
CONFIG_PATH = DATA_DIR / "config.json"
REQUIREMENT_NO_PATTERN = re.compile(r"\bREQ\d{6}\b")
REQUIREMENT_NO_EXACT_PATTERN = re.compile(r"^REQ\d{6}$")
FUNCTION_SLUG_PATTERN = re.compile(r"^[a-z0-9_]+$")
PLAN_STATUS_APPROVED = "approved"


def ensure_storage():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS work_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                local_id TEXT NOT NULL UNIQUE,
                date TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'codex',
                idempotency_key TEXT NOT NULL UNIQUE,
                project_id INTEGER NULL,
                project_name TEXT NULL,
                role TEXT NOT NULL DEFAULT 'development',
                role_label TEXT NOT NULL DEFAULT '研发',
                summary TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '[]',
                deliverables_json TEXT NOT NULL DEFAULT '[]',
                verification_json TEXT NOT NULL DEFAULT '[]',
                risks_json TEXT NOT NULL DEFAULT '[]',
                sp_ready_content TEXT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                synced INTEGER NOT NULL DEFAULT 0,
                remote_item_id INTEGER NULL,
                last_sync_error TEXT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute("""
            CREATE TABLE IF NOT EXISTS development_runs (
                origin TEXT NOT NULL, run_id INTEGER NOT NULL, task_id INTEGER NOT NULL,
                project_id INTEGER, PRIMARY KEY (origin, run_id)
            )
        """)
        connection.commit()


def now_iso():
    return dt.datetime.now().replace(microsecond=0).isoformat()


def today():
    return dt.date.today().isoformat()


def normalize_date(value):
    if not value:
        return today()
    return dt.date.fromisoformat(str(value)).isoformat()


def normalize_text(value, default=None, max_length=None):
    if value is None:
        return default
    normalized = str(value).strip()
    if not normalized:
        return default
    if max_length and len(normalized) > max_length:
        return normalized[:max_length]
    return normalized


def normalize_list(values, max_items=30, max_length=500):
    if values is None:
        return []
    if isinstance(values, str):
        values = values.splitlines()
    normalized = []
    for value in values:
        item = normalize_text(value, max_length=max_length)
        if item:
            normalized.append(item)
        if len(normalized) >= max_items:
            break
    return normalized


def normalize_role(value):
    text = normalize_text(value, "development", 40).lower()
    if text in {"dev", "development", "研发"}:
        return "development", "研发"
    if text in {"test", "testing", "测试"}:
        return "testing", "测试"
    if text in {"product", "pm", "产品"}:
        return "product", "产品"
    if text in {"ops", "operation", "operations", "运维"}:
        return "ops", "运维"
    return text, text


def is_requirement_no(value):
    return bool(REQUIREMENT_NO_EXACT_PATTERN.match(str(value or "")))


def extract_requirement_nos(text):
    return set(REQUIREMENT_NO_PATTERN.findall(str(text or "")))


def validate_function_slug(value):
    normalized = normalize_text(value, max_length=120)
    if not normalized or not FUNCTION_SLUG_PATTERN.match(normalized):
        raise ValueError("functionSlug must contain only lowercase letters, digits, and underscores.")
    return normalized


def build_development_branch(branch_type, function_slug, requirement_no):
    normalized_type = normalize_text(branch_type, max_length=20)
    normalized_type = normalized_type.lower() if normalized_type else ""
    if normalized_type not in {"feature", "hotfix"}:
        raise ValueError("branchType must be feature or hotfix.")
    if not is_requirement_no(requirement_no):
        raise ValueError("requirementNo must match REQ000001.")
    return f"{normalized_type}_{validate_function_slug(function_slug)}_{requirement_no}"


def validate_commit_message(message, requirement_no):
    if not is_requirement_no(requirement_no):
        raise ValueError("requirementNo must match REQ000001.")
    if requirement_no not in extract_requirement_nos(message):
        raise ValueError(f"Commit message must contain {requirement_no}.")
    return True


def json_dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def json_loads(value, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except Exception:
        return fallback


def make_idempotency_key(payload):
    seed = json_dumps({
        "date": payload["date"],
        "projectName": payload.get("project_name"),
        "role": payload["role"],
        "summary": payload["summary"],
        "details": payload["details"],
        "deliverables": payload["deliverables"],
        "verification": payload["verification"],
        "risks": payload["risks"],
    })
    return "codex-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def row_to_item(row):
    return {
        "localId": row["local_id"],
        "date": row["date"],
        "source": row["source"],
        "idempotencyKey": row["idempotency_key"],
        "projectId": row["project_id"],
        "projectName": row["project_name"],
        "role": row["role"],
        "roleLabel": row["role_label"],
        "summary": row["summary"],
        "details": json_loads(row["details_json"], []),
        "deliverables": json_loads(row["deliverables_json"], []),
        "verification": json_loads(row["verification_json"], []),
        "risks": json_loads(row["risks_json"], []),
        "spReadyContent": row["sp_ready_content"],
        "metadata": json_loads(row["metadata_json"], {}),
        "synced": bool(row["synced"]),
        "remoteItemId": row["remote_item_id"],
        "lastSyncError": row["last_sync_error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def connect():
    ensure_storage()
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def read_config():
    config = {}
    if CONFIG_PATH.exists():
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            config = {}
    return {
        "apiBaseUrl": os.environ.get("MERGEHUB_API_BASE_URL") or config.get("apiBaseUrl"),
        "tokenName": os.environ.get("MERGEHUB_TOKEN_NAME") or config.get("tokenName") or "satoken",
        "tokenValue": os.environ.get("MERGEHUB_TOKEN_VALUE") or config.get("tokenValue"),
    }


BROWSER_STORE = browser_login.SessionStore(DATA_DIR)
active_login = None


def session_read_failure(exc):
    return {"status": "failed", "errorCode": "session_read_failed",
            "message": browser_login.storage_failure(exc, BROWSER_STORE, "读取")}


def tool_login_mergehub(arguments):
    global active_login
    try:
        session = BROWSER_STORE.read() or {}
    except (OSError, ValueError, RuntimeError) as exc:
        return session_read_failure(exc)
    api = (arguments.get("apiBaseUrl") or session.get("apiBaseUrl")
           or os.environ.get("MERGEHUB_API_BASE_URL") or "https://merge-hub.rosettalab.top")
    api = browser_login.origin(api)
    web = (arguments.get("webBaseUrl") or (session.get("webBaseUrl") if session.get("apiBaseUrl") == api else api))
    if active_login and not active_login.done.is_set():
        if (active_login.api, active_login.web) != (api, browser_login.origin(web)):
            raise ValueError("另一环境正在等待授权，请先取消该请求。")
        return active_login.result
    login = browser_login.BrowserLogin(BROWSER_STORE, api, web)
    result = login.start()
    active_login = login
    return result


def tool_mergehub_login_status(arguments):
    global active_login
    if active_login:
        if not active_login.done.wait(min(max(int(arguments.get("waitSeconds", 0)), 0), 20)):
            return active_login.result
        result = active_login.result
        active_login = None
        return result
    try:
        return browser_login.info(BROWSER_STORE.read())
    except (OSError, ValueError, RuntimeError) as exc:
        return session_read_failure(exc)


def tool_logout_mergehub(arguments):
    global active_login
    if active_login and not active_login.done.is_set():
        raise ValueError("请先在浏览器取消正在进行的授权。")
    active_login = None
    damaged = False
    try:
        session = BROWSER_STORE.read()
    except browser_login.InvalidSession:
        # Explicit logout can clean up damaged data, but cannot revoke an unreadable token.
        session, damaged = None, True
    except (OSError, ValueError, RuntimeError) as exc:
        return session_read_failure(exc)
    if session:
        api = browser_login.origin(session["apiBaseUrl"])
        try:
            request_json("POST", api + "/api/auth/logout", {session["tokenName"]: session["tokenValue"]})
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                raise
    if session or damaged:
        try:
            BROWSER_STORE.clear()
        except (OSError, ValueError, RuntimeError) as exc:
            note = "本机会话已损坏。" if damaged else "服务端会话已失效。"
            return {"status": "failed", "errorCode": "session_clear_failed",
                    "message": note + browser_login.storage_failure(exc, BROWSER_STORE, "删除")}
    if damaged:
        return {"status": "disconnected", "message": "已清除损坏的本机会话，无法确认服务端会话是否已撤销。"}
    return {"status": "disconnected"}


def require_runtime_credentials(arguments, allow_legacy_sync=False):
    # Never mix a stored credential with an origin or header chosen by a tool call.
    target = arguments.get("apiBaseUrl") or arguments.get("api_base_url") or arguments.get("baseUrl")
    api = (target or os.environ.get("MERGEHUB_API_BASE_URL") or "").rstrip("/")
    explicit = arguments.get("tokenValue") or arguments.get("token_value")
    if explicit:
        if not api:
            raise ValueError("apiBaseUrl is required with tokenValue.")
        name = arguments.get("tokenName") or arguments.get("token_name") or os.environ.get("MERGEHUB_TOKEN_NAME")
        return api, {name or "satoken": explicit}

    if active_login and not active_login.done.is_set():
        raise ValueError("等待授权确认，请调用 mergehub_login_status。")
    session = BROWSER_STORE.read()
    if session:
        bound = browser_login.origin(session["apiBaseUrl"])
        if target and browser_login.origin(target) != bound:
            raise ValueError("当前连接与目标环境不符，请调用 login_mergehub 连接目标环境。")
        if browser_login.info(session)["status"] != "connected":
            raise ValueError("连接已过期，请调用 login_mergehub 重新授权。")
        return bound, {session["tokenName"]: session["tokenValue"]}

    # Preserve preconfigured automation, but bind it to its own URL.
    env_url = os.environ.get("MERGEHUB_API_BASE_URL", "").rstrip("/")
    if env_url and api == env_url and os.environ.get("MERGEHUB_TOKEN_VALUE"):
        return api, {os.environ.get("MERGEHUB_TOKEN_NAME") or "satoken": os.environ["MERGEHUB_TOKEN_VALUE"]}
    if allow_legacy_sync and CONFIG_PATH.exists():
        saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        base = (saved.get("apiBaseUrl") or "").rstrip("/")
        if base and (not api or api == base) and saved.get("tokenValue"):
            return base, {saved.get("tokenName") or "satoken": saved["tokenValue"]}
    raise ValueError("未连接 MergeHub，请调用 login_mergehub 进行浏览器授权，无需提供 tokenValue。")


def tool_configure_mergehub(arguments):
    api_base_url = normalize_text(arguments.get("apiBaseUrl") or arguments.get("api_base_url"), max_length=500)
    token_name = normalize_text(arguments.get("tokenName") or arguments.get("token_name"), "satoken", 80)
    token_value = normalize_text(arguments.get("tokenValue") or arguments.get("token_value"), max_length=500)
    if not api_base_url:
        raise ValueError("apiBaseUrl is required.")
    if not token_value:
        raise ValueError("tokenValue is required.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json_dumps({"apiBaseUrl": api_base_url.rstrip("/"), "tokenName": token_name, "tokenValue": token_value}),
        encoding="utf-8",
    )
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass
    return {"configured": True, "apiBaseUrl": api_base_url.rstrip("/"), "tokenName": token_name, "configPath": str(CONFIG_PATH)}


def tool_record_work_item(arguments):
    role, role_label = normalize_role(arguments.get("role"))
    role_label = normalize_text(arguments.get("roleLabel") or arguments.get("role_label"), role_label, 40)
    payload = {
        "date": normalize_date(arguments.get("date")),
        "source": normalize_text(arguments.get("source"), "codex", 40),
        "project_id": arguments.get("projectId") or arguments.get("project_id"),
        "project_name": normalize_text(arguments.get("projectName") or arguments.get("project_name"), max_length=120),
        "role": role,
        "role_label": role_label,
        "summary": normalize_text(arguments.get("summary"), max_length=300),
        "details": normalize_list(arguments.get("details")),
        "deliverables": normalize_list(arguments.get("deliverables")),
        "verification": normalize_list(arguments.get("verification")),
        "risks": normalize_list(arguments.get("risks")),
        "sp_ready_content": normalize_text(arguments.get("spReadyContent") or arguments.get("sp_ready_content"), max_length=12000),
        "metadata": arguments.get("metadata") if isinstance(arguments.get("metadata"), dict) else {},
    }
    if not payload["summary"]:
        raise ValueError("summary is required.")
    idempotency_key = normalize_text(
        arguments.get("idempotencyKey") or arguments.get("idempotency_key"),
        max_length=180,
    ) or make_idempotency_key(payload)
    local_id = "local-" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:32]
    timestamp = now_iso()
    with connect() as connection:
        existing = connection.execute(
            "SELECT * FROM work_items WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        values = (
            payload["date"],
            payload["source"],
            payload["project_id"],
            payload["project_name"],
            payload["role"],
            payload["role_label"],
            payload["summary"],
            json_dumps(payload["details"]),
            json_dumps(payload["deliverables"]),
            json_dumps(payload["verification"]),
            json_dumps(payload["risks"]),
            payload["sp_ready_content"],
            json_dumps(payload["metadata"]),
            timestamp,
        )
        if existing:
            connection.execute(
                """
                UPDATE work_items
                SET date = ?, source = ?, project_id = ?, project_name = ?, role = ?, role_label = ?,
                    summary = ?, details_json = ?, deliverables_json = ?, verification_json = ?,
                    risks_json = ?, sp_ready_content = ?, metadata_json = ?, updated_at = ?,
                    synced = 0, last_sync_error = NULL
                WHERE idempotency_key = ?
                """,
                (*values, idempotency_key),
            )
        else:
            connection.execute(
                """
                INSERT INTO work_items (
                    local_id, date, source, idempotency_key, project_id, project_name, role, role_label,
                    summary, details_json, deliverables_json, verification_json, risks_json,
                    sp_ready_content, metadata_json, synced, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    local_id,
                    payload["date"],
                    payload["source"],
                    idempotency_key,
                    payload["project_id"],
                    payload["project_name"],
                    payload["role"],
                    payload["role_label"],
                    payload["summary"],
                    json_dumps(payload["details"]),
                    json_dumps(payload["deliverables"]),
                    json_dumps(payload["verification"]),
                    json_dumps(payload["risks"]),
                    payload["sp_ready_content"],
                    json_dumps(payload["metadata"]),
                    timestamp,
                    timestamp,
                ),
            )
        connection.commit()
        row = connection.execute("SELECT * FROM work_items WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
    return {"recorded": True, "item": row_to_item(row), "dbPath": str(DB_PATH)}


def markdown_for_items(items, date_value):
    lines = [f"# Friday 工作记录 - {date_value}", ""]
    for item in items:
        lines.append(f"## {item['summary']}")
        if item.get("projectName"):
            lines.append(f"- 项目：{item['projectName']}")
        lines.append(f"- 角色：{item.get('roleLabel') or item.get('role') or '研发'}")
        for title, key in [("工作内容", "details"), ("交付物", "deliverables"), ("验证方式", "verification"), ("风险与待确认", "risks")]:
            values = item.get(key) or []
            if values:
                lines.append(f"- {title}：")
                lines.extend([f"  - {value}" for value in values])
        if item.get("spReadyContent"):
            lines.append("")
            lines.append(item["spReadyContent"])
        lines.append("")
    return "\n".join(lines).strip()


def tool_get_today_worklog(arguments):
    date_value = normalize_date(arguments.get("date"))
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM work_items WHERE date = ? ORDER BY id ASC",
            (date_value,),
        ).fetchall()
    items = [row_to_item(row) for row in rows]
    return {"date": date_value, "items": items, "markdown": markdown_for_items(items, date_value)}


def post_json(url, headers, payload):
    return request_json("POST", url, headers, payload)


def request_json(method, url, headers, payload=None):
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_headers = dict(headers)
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    with browser_login.open_request(request, timeout=20) as response:
        text = response.read().decode("utf-8")
        return json.loads(text) if text else None


def is_truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "确认", "是"}
    return bool(value)


def get_argument_bool(arguments, *names):
    for name in names:
        if name in arguments:
            return is_truthy(arguments.get(name))
    return False


def latest_plan(task):
    if not isinstance(task, dict):
        return None
    plan = task.get("latestPlan") or task.get("latest_plan")
    return plan if isinstance(plan, dict) else None


def requirement_no_from_task(task):
    if not isinstance(task, dict):
        return None
    return normalize_text(task.get("requirementNo") or task.get("requirement_no"), max_length=20)


def plan_status(plan):
    if not isinstance(plan, dict):
        return None
    status = normalize_text(plan.get("planStatus") or plan.get("plan_status"), max_length=80)
    return status.lower() if status else None


def plan_identifier(plan):
    if not isinstance(plan, dict):
        return None
    plan_id = plan.get("id")
    plan_version = plan.get("planVersion") or plan.get("plan_version")
    if plan_id and plan_version:
        return f"id={plan_id}, version={plan_version}"
    if plan_id:
        return f"id={plan_id}"
    if plan_version:
        return f"version={plan_version}"
    return None


def build_unapproved_plan_message(task, plan):
    requirement_no = requirement_no_from_task(task) or "-"
    task_status = normalize_text(task.get("taskStatus") or task.get("task_status"), max_length=80) if isinstance(task, dict) else None
    current_plan_status = plan_status(plan) or "none"
    identifier = plan_identifier(plan)
    plan_text = f"{current_plan_status} ({identifier})" if identifier else current_plan_status
    return (
        f"MergeHub 方案未通过，不能静默开始开发。"
        f"需求 {requirement_no} 当前任务状态为 {task_status or '-'}，最新方案状态为 {plan_text}。"
        "请先询问用户：是否确认无视未通过的实现方案直接开发？"
        "只有得到用户明确确认后，才能再次调用 start_development_run 并传入 ignoreUnapprovedPlan=true。"
    )


def direct_development_context(task, branch_type, function_slug, requirement_no, plan):
    development_branch = build_development_branch(branch_type, function_slug, requirement_no)
    return {
        "mergeHubDevelopmentRunCreated": False,
        "directDevelopmentAllowed": True,
        "ignoredUnapprovedPlan": True,
        "requiresUserConfirmation": False,
        "requirementNo": requirement_no,
        "taskId": task.get("id") if isinstance(task, dict) else None,
        "taskStatus": task.get("taskStatus") if isinstance(task, dict) else None,
        "latestPlanStatus": plan_status(plan) or "none",
        "developmentBranch": development_branch,
        "message": (
            "用户已确认无视未通过的实现方案直接开发。"
            "MergeHub 未创建 development run；后续进度、commit、产物无法绑定 runId，建议方案通过后再补建开发运行并同步。"
        ),
    }


def tool_list_requirement_tasks(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    return request_json("GET", f"{api_base_url}/api/codex/tasks/my", headers)


def tool_get_requirement_task(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    task_id = arguments.get("taskId") or arguments.get("task_id")
    if task_id is None:
        raise ValueError("taskId is required.")
    return request_json("GET", f"{api_base_url}/api/codex/tasks/{task_id}", headers)


def tool_get_requirement_document(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    task_id = arguments.get("taskId") or arguments.get("task_id")
    requirement_identifier = normalize_text(
        arguments.get("requirementId")
        or arguments.get("requirement_id")
        or arguments.get("requirementNo")
        or arguments.get("requirement_no")
        or arguments.get("requirementUuid")
        or arguments.get("requirement_uuid"),
        max_length=120,
    )
    source_task = None
    if task_id is not None:
        source_task = request_json("GET", f"{api_base_url}/api/codex/tasks/{task_id}", headers)
        if not requirement_identifier and isinstance(source_task, dict):
            requirement_identifier = normalize_text(
                source_task.get("requirementId")
                or source_task.get("requirement_id")
                or source_task.get("requirementNo")
                or source_task.get("requirement_no"),
                max_length=120,
            )
    if not requirement_identifier:
        raise ValueError("taskId, requirementId, requirementNo, or requirementUuid is required.")
    encoded_identifier = urllib.parse.quote(str(requirement_identifier), safe="")
    requirement_document = request_json(
        "GET",
        f"{api_base_url}/api/codex/requirements/{encoded_identifier}/document",
        headers,
    )
    return {
        "sourceTask": source_task,
        "requirementDocument": requirement_document,
        "documentContentSource": "mergehub",
        "externalDocumentNotice": (
            "MergeHub currently returns the in-platform requirement description and documentUrl. "
            "If documentUrl points to an external DingTalk document, Friday can only read its body after that content is synced into MergeHub or otherwise made accessible."
        ),
    }


def tool_submit_requirement_plan(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    task_id = arguments.get("taskId") or arguments.get("task_id")
    plan_content = normalize_text(arguments.get("planContent") or arguments.get("plan_content"), max_length=20000)
    if task_id is None:
        raise ValueError("taskId is required.")
    if not plan_content:
        raise ValueError("planContent is required.")
    payload = {
        "planContent": plan_content,
        "riskSummary": normalize_text(arguments.get("riskSummary") or arguments.get("risk_summary"), max_length=4000),
    }
    return request_json("POST", f"{api_base_url}/api/codex/tasks/{task_id}/plans", headers, payload)


def remember_run(api, run):
    # The task detail endpoint only exposes runs that already have artifacts.
    if isinstance(run, dict) and run.get("id") and run.get("taskId"):
        with connect() as db:
            db.execute("INSERT OR REPLACE INTO development_runs (origin, run_id, task_id, project_id) VALUES (?, ?, ?, ?)",
                       (api, run["id"], run["taskId"], run.get("projectId")))
    return run


def check_delivery_run(api, task, args):
    run_id = args["developmentRunId"]
    with connect() as db:
        binding = db.execute("SELECT task_id, project_id FROM development_runs WHERE origin=? AND run_id=?",
                             (api, run_id)).fetchone()
    if binding:
        if binding["task_id"] != args["taskId"] or (binding["project_id"] and args.get("projectId")
                                                    and binding["project_id"] != args["projectId"]):
            raise ValueError("开发运行与任务或项目不符，请核对 developmentRunId")
    elif not any(item.get("developmentRunId") == run_id for item in task.get("artifacts") or []):
        raise ValueError("当前任务没有该运行的产物，且本机没有对应的启动或进度记录。请核对开发运行归属。")


def tool_start_development_run(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    task_id = arguments.get("taskId") or arguments.get("task_id")
    requirement_no = normalize_text(arguments.get("requirementNo") or arguments.get("requirement_no"), max_length=20)
    branch_type = normalize_text(arguments.get("branchType") or arguments.get("branch_type"), max_length=20)
    function_slug = validate_function_slug(arguments.get("functionSlug") or arguments.get("function_slug"))
    if task_id is None:
        raise ValueError("taskId is required.")
    task = request_json("GET", f"{api_base_url}/api/codex/tasks/{task_id}", headers)
    if task.get("taskStatus") == "completed":
        raise ValueError("任务已随上线单完成，不能再次启动研发。")
    requirement_no = requirement_no or requirement_no_from_task(task)
    if not requirement_no:
        raise ValueError("requirementNo is required when MergeHub task response does not include requirementNo.")
    build_development_branch(branch_type, function_slug, requirement_no)
    plan = latest_plan(task)
    if plan_status(plan) != PLAN_STATUS_APPROVED:
        if get_argument_bool(arguments, "ignoreUnapprovedPlan", "ignore_unapproved_plan", "approvalOverrideConfirmed", "approval_override_confirmed"):
            return direct_development_context(task, branch_type, function_slug, requirement_no, plan)
        raise ValueError(build_unapproved_plan_message(task, plan))
    payload = {
        "projectId": arguments.get("projectId") or arguments.get("project_id"),
        "repositoryId": arguments.get("repositoryId") or arguments.get("repository_id"),
        "baseBranch": normalize_text(arguments.get("baseBranch") or arguments.get("base_branch"), max_length=200),
        "branchType": branch_type,
        "functionSlug": function_slug,
        "codexSessionId": normalize_text(arguments.get("codexSessionId") or arguments.get("codex_session_id"), max_length=200),
    }
    run = request_json("POST", f"{api_base_url}/api/codex/tasks/{task_id}/development-runs", headers, payload)
    return remember_run(api_base_url, run)


def tool_sync_development_progress(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    run_id = arguments.get("runId") or arguments.get("run_id")
    if run_id is None:
        raise ValueError("runId is required.")
    payload = {
        "runStatus": normalize_text(arguments.get("runStatus") or arguments.get("run_status"), max_length=80),
        "progressSummary": normalize_text(arguments.get("progressSummary") or arguments.get("progress_summary"), max_length=4000),
    }
    run = request_json("PATCH", f"{api_base_url}/api/codex/development-runs/{run_id}", headers, payload)
    return remember_run(api_base_url, run)


def tool_record_development_commit(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    run_id = arguments.get("runId") or arguments.get("run_id")
    requirement_no = normalize_text(arguments.get("requirementNo") or arguments.get("requirement_no"), max_length=20)
    commit_message = normalize_text(arguments.get("commitMessage") or arguments.get("commit_message"), max_length=4000)
    if run_id is None:
        raise ValueError("runId is required.")
    if requirement_no:
        validate_commit_message(commit_message, requirement_no)
    payload = {
        "commitId": normalize_text(arguments.get("commitId") or arguments.get("commit_id"), max_length=200),
        "commitMessage": commit_message,
        "commitUrl": normalize_text(arguments.get("commitUrl") or arguments.get("commit_url"), max_length=1000),
        "authorName": normalize_text(arguments.get("authorName") or arguments.get("author_name"), max_length=120),
        "committedAt": normalize_text(arguments.get("committedAt") or arguments.get("committed_at"), max_length=80),
    }
    return request_json("POST", f"{api_base_url}/api/codex/development-runs/{run_id}/commits", headers, payload)


def tool_record_development_artifact(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    run_id = arguments.get("runId") or arguments.get("run_id")
    if run_id is None:
        raise ValueError("runId is required.")
    has_change = arguments.get("hasChange") if "hasChange" in arguments else arguments.get("has_change")
    raw_artifact_content = arguments.get("artifactContent")
    if raw_artifact_content is None:
        raw_artifact_content = arguments.get("artifact_content")
    artifact_content = None if raw_artifact_content is None else str(raw_artifact_content)
    if has_change is not False and (artifact_content is None or not artifact_content.strip()):
        raise ValueError(
            "artifactContent is required for changed artifacts and must contain the complete artifact content, not a summary."
        )
    payload = {
        "artifactType": normalize_text(arguments.get("artifactType") or arguments.get("artifact_type"), max_length=80),
        "artifactName": normalize_text(arguments.get("artifactName") or arguments.get("artifact_name"), max_length=200),
        "hasChange": has_change,
        "artifactContent": artifact_content,
        "externalUrl": normalize_text(arguments.get("externalUrl") or arguments.get("external_url"), max_length=1000),
        "projectId": arguments.get("projectId") or arguments.get("project_id"),
        "environment": normalize_text(arguments.get("environment"), max_length=80),
    }
    if payload["artifactName"] in delivery.TYPES:
        raise ValueError("标准研发产物请通过 submit_development_self_test 统一生成和更新")
    return request_json("POST", f"{api_base_url}/api/codex/development-runs/{run_id}/artifacts", headers, payload)


def tool_delete_development_artifact(arguments):
    api_base_url, headers = require_runtime_credentials(arguments)
    run_id = arguments.get("runId", arguments.get("run_id"))
    artifact_id = arguments.get("artifactId", arguments.get("artifact_id"))
    for name, value in (("runId", run_id), ("artifactId", artifact_id)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer.")
    return request_json("DELETE", f"{api_base_url}/api/codex/development-runs/{run_id}/artifacts/{artifact_id}", headers)


def tool_submit_development_self_test(arguments):
    validate_management_value(arguments, TOOLS["submit_development_self_test"]["schema"], "submit_development_self_test")
    api, headers = require_runtime_credentials(arguments)
    task_url = f"{api}/api/codex/tasks/{arguments['taskId']}"
    artifacts_url = f"{api}/api/codex/development-runs/{arguments['developmentRunId']}/artifacts"
    task = request_json("GET", task_url, headers)
    check_delivery_run(api, task, arguments)
    files = delivery.sync(
        task, arguments,
        read_task=lambda: request_json("GET", task_url, headers),
        delete=lambda run, item: request_json("DELETE", f"{api}/api/codex/development-runs/{run}/artifacts/{item}", headers),
        upload=lambda payload: request_json("POST", artifacts_url, headers, payload),
    )
    payload = {
        "developmentRunId": arguments["developmentRunId"],
        "result": arguments["result"],
        "environment": normalize_text(arguments["environment"], max_length=80),
        "scopeSummary": normalize_text(arguments.get("scopeSummary") or arguments["delivery"]["preparation"], max_length=4000),
        "testPoints": normalize_text(arguments.get("testPoints") or files[delivery.REPORT], max_length=8000),
        "evidenceUrl": normalize_text(arguments.get("evidenceUrl"), max_length=1000),
        "commitSummary": normalize_text(arguments.get("commitSummary") or arguments["delivery"]["version"], max_length=4000),
        "artifactSummary": normalize_text(arguments.get("artifactSummary") or "、".join(files), max_length=4000),
    }
    return request_json("POST", f"{task_url}/self-tests", headers, payload)


def tool_mark_task_integrating(arguments):
    validate_management_value(arguments, TOOLS["mark_task_integrating"]["schema"], "mark_task_integrating")
    evidence = integration.verify_merge(arguments["repositoryPath"], arguments["sourceBranch"],
                                        arguments["targetBranch"], arguments.get("remote"))
    api_base_url, headers = require_runtime_credentials(arguments)
    task_id = arguments["taskId"]
    return request_json("POST", f"{api_base_url}/api/codex/tasks/{task_id}/integration", headers, evidence)


def tool_mark_development_done(arguments):
    validate_management_value(arguments, TOOLS["mark_development_done"]["schema"], "mark_development_done")
    api, headers = require_runtime_credentials(arguments)
    task_url = f"{api}/api/codex/tasks/{arguments['taskId']}"
    delivery.verify(request_json("GET", task_url, headers), arguments)
    return request_json("POST", f"{task_url}/dev-done", headers)


def tool_sync_to_mergehub(arguments):
    api_base_url, headers = require_runtime_credentials(arguments, allow_legacy_sync=True)
    date_value = normalize_date(arguments.get("date")) if arguments.get("date") else None
    include_synced = bool(arguments.get("includeSynced") or arguments.get("include_synced"))
    query = "SELECT * FROM work_items"
    params = []
    clauses = []
    if date_value:
        clauses.append("date = ?")
        params.append(date_value)
    if not include_synced:
        clauses.append("synced = 0")
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY id ASC"

    synced = []
    failed = []
    with connect() as connection:
        rows = connection.execute(query, params).fetchall()
        for row in rows:
            item = row_to_item(row)
            payload = {
                "date": item["date"],
                "source": item["source"],
                "idempotencyKey": item["idempotencyKey"],
                "projectId": item["projectId"],
                "projectName": item["projectName"],
                "role": item["role"],
                "roleLabel": item["roleLabel"],
                "summary": item["summary"],
                "details": item["details"],
                "deliverables": item["deliverables"],
                "verification": item["verification"],
                "risks": item["risks"],
                "spReadyContent": item["spReadyContent"],
                "metadata": item["metadata"],
            }
            try:
                response = post_json(f"{api_base_url.rstrip('/')}/api/daily-report-items/ingest", headers, payload)
                remote_id = response.get("id") if isinstance(response, dict) else None
                connection.execute(
                    "UPDATE work_items SET synced = 1, remote_item_id = ?, last_sync_error = NULL, updated_at = ? WHERE local_id = ?",
                    (remote_id, now_iso(), item["localId"]),
                )
                synced.append({"localId": item["localId"], "remoteItemId": remote_id, "summary": item["summary"]})
            except Exception as exception:
                error = str(exception)
                connection.execute(
                    "UPDATE work_items SET last_sync_error = ?, updated_at = ? WHERE local_id = ?",
                    (error[:1000], now_iso(), item["localId"]),
                )
                failed.append({"localId": item["localId"], "summary": item["summary"], "error": error})
        connection.commit()
    return {"syncedCount": len(synced), "failedCount": len(failed), "synced": synced, "failed": failed, "dbPath": str(DB_PATH)}


def tool_health_check(arguments):
    ensure_storage()
    session = BROWSER_STORE.read()
    config = session or read_config()
    with connect() as connection:
        total = connection.execute("SELECT COUNT(*) FROM work_items").fetchone()[0]
        pending = connection.execute("SELECT COUNT(*) FROM work_items WHERE synced = 0").fetchone()[0]
    return {
        "ok": True,
        "dbPath": str(DB_PATH),
        "configPath": str(CONFIG_PATH),
        "browserLogin": browser_login.info(session),
        "configured": (browser_login.info(session)["status"] == "connected" if session else
                       bool(config.get("apiBaseUrl") and config.get("tokenValue"))),
        "apiBaseUrl": config.get("apiBaseUrl"),
        "tokenName": config.get("tokenName"),
        "totalItems": total,
        "pendingItems": pending,
    }


TOOLS = {
    "login_mergehub": {
        "description": "Open the local browser for explicit MergeHub consent. Call mergehub_login_status afterwards. Never request a password or token.",
        "handler": tool_login_mergehub,
        "schema": {"type": "object", "additionalProperties": False, "properties": {
            "apiBaseUrl": {"type": "string", "description": "User-selected API origin. Defaults to the current site or https://merge-hub.rosettalab.top."},
            "webBaseUrl": {"type": "string", "description": "Only for separate web and API origins."},
        }},
    },
    "mergehub_login_status": {
        "description": "Read local connection status and account without exposing credentials. Wait up to 20 seconds for browser consent. On failure, report errorCode and message.",
        "handler": tool_mergehub_login_status,
        "schema": {"type": "object", "additionalProperties": False, "properties": {
            "waitSeconds": {"type": "integer", "minimum": 0, "maximum": 20},
        }},
    },
    "logout_mergehub": {
        "description": "Revoke and remove the current plugin browser session when the user asks to disconnect.",
        "handler": tool_logout_mergehub,
        "schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    "configure_mergehub": {
        "description": "Configure the MergeHub API base URL and Sa-Token header for daily-report sync.",
        "handler": tool_configure_mergehub,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string", "description": "MergeHub base URL, for example http://127.0.0.1:8080"},
                "tokenName": {"type": "string", "description": "Authentication header name, usually satoken"},
                "tokenValue": {"type": "string", "description": "Current MergeHub token value"},
            },
            "required": ["apiBaseUrl", "tokenValue"],
        },
    },
    "record_work_item": {
        "description": "Record a meaningful Friday work item into the local MergeHub workflow cache.",
        "handler": tool_record_work_item,
        "schema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD. Defaults to today."},
                "idempotencyKey": {"type": "string", "description": "Stable key for updating the same work item."},
                "projectId": {"type": "integer"},
                "projectName": {"type": "string"},
                "role": {"type": "string", "enum": ["development", "testing", "product", "ops"]},
                "summary": {"type": "string"},
                "details": {"type": "array", "items": {"type": "string"}},
                "deliverables": {"type": "array", "items": {"type": "string"}},
                "verification": {"type": "array", "items": {"type": "string"}},
                "risks": {"type": "array", "items": {"type": "string"}},
                "spReadyContent": {"type": "string"},
                "metadata": {"type": "object"},
            },
            "required": ["summary"],
        },
    },
    "get_today_worklog": {
        "description": "Return local Friday work records and Markdown for a date.",
        "handler": tool_get_today_worklog,
        "schema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD. Defaults to today."}
            },
        },
    },
    "sync_to_mergehub": {
        "description": "Sync pending local Friday work records to MergeHub personal daily reports.",
        "handler": tool_sync_to_mergehub,
        "schema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Only sync this YYYY-MM-DD date."},
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "includeSynced": {"type": "boolean", "description": "Resend already synced items."},
            },
        },
    },
    "list_requirement_tasks": {
        "description": "List requirement tasks assigned to the current MergeHub user through the Friday-facing API. Uses browser authorization via login_mergehub.",
        "handler": tool_list_requirement_tasks,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
            },
        },
    },
    "get_requirement_task": {
        "description": "Get one MergeHub requirement task by task id.",
        "handler": tool_get_requirement_task,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer"},
            },
            "required": ["taskId"],
        },
    },
    "get_requirement_document": {
        "description": "Get MergeHub requirement description, documentUrl, members, and linked tasks for planning. Pass taskId, requirementId, requirementNo, or requirementUuid at runtime.",
        "handler": tool_get_requirement_document,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer", "description": "Requirement task id; preferred when working from an assigned Friday task."},
                "requirementId": {"type": "integer"},
                "requirementNo": {"type": "string", "description": "Requirement number such as REQ000003."},
                "requirementUuid": {"type": "string"},
            },
        },
    },
    "submit_requirement_plan": {
        "description": "Upload a Friday implementation plan for a MergeHub requirement task.",
        "handler": tool_submit_requirement_plan,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer"},
                "planContent": {"type": "string"},
                "riskSummary": {"type": "string"},
            },
            "required": ["taskId", "planContent"],
        },
    },
    "start_development_run": {
        "description": "Start a Friday development run only after the MergeHub task's latest implementation plan is approved. If the plan is not approved, ask the user before using ignoreUnapprovedPlan for direct local development without creating a MergeHub run.",
        "handler": tool_start_development_run,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer"},
                "requirementNo": {"type": "string", "description": "Optional local validation target, for example REQ000001."},
                "projectId": {"type": "integer"},
                "repositoryId": {"type": "integer"},
                "baseBranch": {"type": "string"},
                "branchType": {"type": "string", "enum": ["feature", "hotfix"]},
                "functionSlug": {"type": "string"},
                "codexSessionId": {"type": "string"},
                "ignoreUnapprovedPlan": {
                    "type": "boolean",
                    "description": "Set to true only after the user explicitly confirms ignoring an unapproved MergeHub implementation plan. The tool then returns direct-development context and does not create a MergeHub development run.",
                },
                "approvalOverrideConfirmed": {
                    "type": "boolean",
                    "description": "Alias of ignoreUnapprovedPlan for explicit user-confirmed override.",
                },
            },
            "required": ["taskId", "branchType", "functionSlug"],
        },
    },
    "sync_development_progress": {
        "description": "Sync Friday development-run progress back to MergeHub. Setting runStatus to completed only completes the run. Task completion is automatic on new release order links.",
        "handler": tool_sync_development_progress,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "runId": {"type": "integer"},
                "runStatus": {"type": "string"},
                "progressSummary": {"type": "string"},
            },
            "required": ["runId"],
        },
    },
    "record_development_commit": {
        "description": "Record one development commit for a MergeHub Friday run. If requirementNo is passed, the commit message is validated locally first.",
        "handler": tool_record_development_commit,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "runId": {"type": "integer"},
                "requirementNo": {"type": "string"},
                "commitId": {"type": "string"},
                "commitMessage": {"type": "string"},
                "commitUrl": {"type": "string"},
                "authorName": {"type": "string"},
                "committedAt": {"type": "string"},
            },
            "required": ["runId", "commitId", "commitMessage"],
        },
    },
    "record_development_artifact": {
        "description": "Use submit_development_self_test for the five standard files. Record a complete additional development artifact for a MergeHub Friday run. First get_requirement_task to inspect existing artifacts. When updating one, prepare the complete new content, identify the exact old artifact id and its developmentRunId in this task, then delete_development_artifact and record the replacement only after deletion succeeds. Stop on deletion failure or uncertain outcome; do not blindly upload or delete same-named artifacts from other tasks. Skip unchanged artifacts. For every changed artifact, artifactContent must contain the full deliverable text, never only a summary, excerpt, diff, ellipsis, or external URL. Human-readable guides, API docs, deployment instructions, test reports, and migration notes must use complete GitHub-Flavored Markdown with MARKDOWN or a *_DOC/*_GUIDE artifact type; SQL, JSON, YAML, XML, properties, and CSV must remain in their complete native format.",
        "handler": tool_record_development_artifact,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "runId": {"type": "integer"},
                "artifactType": {"type": "string", "description": "Artifact format or semantic type. Use MARKDOWN or a descriptive *_DOC/*_GUIDE type for human-readable Markdown documents; use SQL, JSON, YAML, XML, and other native types for machine-applied content."},
                "artifactName": {"type": "string", "description": "Artifact filename or descriptive name. Prefer an .md filename for Markdown documents and the real native extension for machine-applied files."},
                "hasChange": {"type": "boolean"},
                "artifactContent": {"type": "string", "description": "Complete artifact text with all statements, keys, ordering, and required formatting. Required when hasChange is not false; summaries, excerpts, diffs, omission markers, and external URLs are not substitutes."},
                "externalUrl": {"type": "string"},
                "projectId": {"type": "integer"},
                "environment": {"type": "string"},
            },
            "required": ["runId", "artifactType", "artifactName"],
        },
    },
    "delete_development_artifact": {
        "description": "Delete one existing artifact from its exact MergeHub Friday development run. First get_requirement_task and verify the artifact id, developmentRunId, and task ownership; never assume the latest run owns it or select only by name across tasks. For an update, prepare the complete new content before deleting, then record_development_artifact only after deletion succeeds. HTTP 204 with no body is success. On failure or uncertain outcome, stop and inspect the task before retrying; do not blindly upload, repeat deletion, or delete other same-named artifacts. Skip unchanged artifacts. Requires requirement:artifact:write and the current task assignee; admin does not bypass task ownership.",
        "handler": tool_delete_development_artifact,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string", "default": "satoken"},
                "tokenValue": {"type": "string"},
                "runId": {"type": "integer", "minimum": 1, "description": "The old artifact's developmentRunId returned by get_requirement_task; may differ from the latest development run."},
                "artifactId": {"type": "integer", "minimum": 1, "description": "The exact artifact id verified in the current task's artifacts."},
            },
            "required": ["runId", "artifactId"],
        },
    },
    "submit_development_self_test": {
        "description": "研发交付必用。先读 delivery-guide.md，按实际需求及代码判断三类变更。自动生成测试范围.md、自测报告.md，按需同步前端对接文档.md、SQL变更.sql、nacos配置变更.yml。回读校验后登记真实自测结果，不自动提测。",
        "handler": tool_submit_development_self_test,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer", "minimum": 1},
                "developmentRunId": {"type": "integer", "minimum": 1},
                "projectId": {"type": "integer", "minimum": 1},
                "delivery": delivery.DELIVERY,
                "result": {"type": "string", "enum": list(delivery.RESULTS)},
                "environment": delivery.text("实际自测环境，仅用于自测报告和自测记录"),
                "scopeSummary": {"type": "string"},
                "testPoints": {"type": "string"},
                "evidenceUrl": {"type": "string"},
                "commitSummary": {"type": "string"},
                "artifactSummary": {"type": "string"},
            },
            "additionalProperties": False, "required": ["taskId", "developmentRunId", "result", "environment", "delivery"],
        },
    },
    "mark_task_integrating": {
        "description": "合并成功后核验 Git 提交并将自己的研发任务改为联调中。仅核验，不执行合并。要求推送时传 remote 核验远端。",
        "handler": tool_mark_task_integrating,
        "schema": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer", "minimum": 1},
                "repositoryPath": {"type": "string", "minLength": 1, "description": "本地仓库绝对路径"},
                "sourceBranch": {"type": "string", "minLength": 1, "description": "当前任务登记的研发分支名"},
                "targetBranch": {"type": "string", "enum": list(integration.TARGETS)},
                "remote": {"type": "string", "minLength": 1, "description": "如 origin，仅在需确认远端已合入时提供"},
            },
            "required": ["taskId", "repositoryPath", "sourceBranch", "targetBranch"],
        },
    },
    "mark_development_done": {
        "description": "仅在明确要求提测且研发自测通过后使用。重新核对当前运行、前端、SQL 和 Nacos 影响，回读校验标准产物。此操作是提测，不是任务完成。合入测试分支用 mark_task_integrating。",
        "handler": tool_mark_development_done,
        "schema": {
            "type": "object",
            "properties": {
                "apiBaseUrl": {"type": "string"},
                "tokenName": {"type": "string"},
                "tokenValue": {"type": "string"},
                "taskId": {"type": "integer", "minimum": 1},
                "developmentRunId": {"type": "integer", "minimum": 1},
                "changes": delivery.CHANGES,
            },
            "additionalProperties": False, "required": ["taskId", "developmentRunId", "changes"],
        },
    },
    "health_check": {
        "description": "Check local MergeHub workflow storage and sync configuration.",
        "handler": tool_health_check,
        "schema": {"type": "object", "properties": {}},
    },
}


# Schemas mirror the backend RequirementRequest and ReleaseOrderRequest DTOs.
ID_SCHEMA = {"type": "integer", "minimum": 1}
TEXT_SCHEMA = {"type": ["string", "null"]}
IDS_SCHEMA = {"type": "array", "items": ID_SCHEMA}
MEMBER_SCHEMA = {
    "type": "object",
    "properties": {"userId": ID_SCHEMA, "roleType": {"type": "string", "minLength": 1}, "roleName": TEXT_SCHEMA},
    "required": ["userId", "roleType"], "additionalProperties": False,
}
MEMBERS_SCHEMA = {"type": "array", "items": MEMBER_SCHEMA}
REQUIREMENT_FIELDS = {
    **{key: TEXT_SCHEMA for key in ("requirementType", "description", "documentUrl", "priority", "expectedReleaseAt")},
    "title": {"type": "string", "minLength": 1},
    "needReviewMeeting": {"type": "boolean"}, "members": MEMBERS_SCHEMA,
}
PIPELINE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "projectRepositoryId": ID_SCHEMA,
        **{key: TEXT_SCHEMA for key in ("projectName", "repositoryName", "branchName", "pipelineUrl")},
    }, "required": ["branchName"],
}
RELEASE_FIELDS = {
    **{key: TEXT_SCHEMA for key in (
        "releaseBranch", "pipelineUrl", "baseBranch", "status", "environmentType", "releaseVersion",
        "configSnapshot", "notes", "plannedAt", "initiator", "background", "releaseContent",
        "configOriginalSnapshot", "rollbackReason",
    )},
    "title": {"type": "string", "minLength": 1},
    "projectId": ID_SCHEMA, "initiatorUserId": {"type": ["integer", "null"], "minimum": 1},
    **{key: IDS_SCHEMA for key in ("projectIds", "testerOwnerIds", "frontendOwnerIds", "backendOwnerIds", "opsOwnerIds", "configIds", "requirementIds")},
    "hasPreRelease": {"type": "boolean"},
    "branchPipelines": {"type": "array", "items": PIPELINE_SCHEMA},
}
CREDENTIAL_FIELDS = {
    "apiBaseUrl": {"type": "string", "description": "MergeHub origin without /api."},
    "tokenName": {"type": "string", "description": "Authentication header, defaults to satoken."},
    "tokenValue": {"type": "string", "description": "Current user's token."},
}


def validate_management_value(value, schema, path):
    """Validate tool inputs even when the MCP caller does not enforce schemas."""
    types = schema.get("type", [])
    types = [types] if isinstance(types, str) else types
    checks = {"null": value is None, "string": isinstance(value, str),
              "integer": type(value) is int, "boolean": type(value) is bool,
              "array": isinstance(value, list), "object": isinstance(value, dict)}
    if not any(checks.get(kind, False) for kind in types):
        raise ValueError(f"{path} must have type {types}.")
    if value is None:
        return
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{path} has an unsupported value.")
    if type(value) is int and value > schema.get("maximum", value):
        raise ValueError(f"{path} exceeds maximum.")
    if type(value) is int and value < schema.get("minimum", value):
        raise ValueError(f"{path} must be positive.")
    if isinstance(value, str) and len(value.strip()) < schema.get("minLength", 0):
        raise ValueError(f"{path} must not be blank.")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"{path}.{key} is required.")
        for key, item in value.items():
            if key not in properties:
                raise ValueError(f"Unknown field {path}.{key}.")
            validate_management_value(item, properties[key], f"{path}.{key}")
    if isinstance(value, list):
        for item in value:
            validate_management_value(item, schema["items"], path + "[]")


def editable_payload(value, fields):
    """Exclude response-only fields, including nested database IDs and audit fields."""
    result = {key: value[key] for key in fields if key in value}
    for key, schema in fields.items():
        item_schema = schema.get("items", {})
        if key in result and isinstance(result[key], list) and item_schema.get("type") == "object":
            result[key] = [editable_payload(item, item_schema["properties"]) for item in result[key]]
    return result


def find_release_order(api_base_url, headers, release_order_id):
    order = request_json("GET", f"{api_base_url}/api/release-orders/{release_order_id}", headers)
    if not isinstance(order, dict) or order.get("id") != release_order_id:
        raise ValueError(f"Release order {release_order_id} does not exist or is not visible.")
    return order


def register_management_tool(name, description, method, path, *, id_key=None,
                             fields=None, required=(), merge_existing=False, read_only=False,
                             text_response=False, destructive=False):
    properties = dict(CREDENTIAL_FIELDS)
    if id_key:
        properties[id_key] = ID_SCHEMA
    if fields is not None:
        properties["data"] = {"type": "object", "properties": fields,
                              "required": list(required), "additionalProperties": False}
    schema = {"type": "object", "properties": properties, "additionalProperties": False,
              "required": ([id_key] if id_key else []) + (["data"] if fields is not None else [])}

    def handler(arguments):
        validate_management_value(arguments, schema, name)
        api_base_url, headers = require_runtime_credentials(arguments)
        target = path.format(id=arguments[id_key]) if id_key else path
        payload = arguments.get("data")
        if name == "get_release_order":
            return find_release_order(api_base_url, headers, arguments[id_key])
        if merge_existing:
            if not payload:
                raise ValueError("data must contain at least one field to update.")
            existing = (find_release_order(api_base_url, headers, arguments[id_key])
                        if id_key == "releaseOrderId" else request_json("GET", api_base_url + target, headers))
            payload = {**editable_payload(existing, fields), **payload}
            # Alternative project/branch representations must not retain stale values.
            if id_key == "releaseOrderId":
                if "requirementIds" not in arguments["data"]:
                    payload.pop("requirementIds", None)
                elif "revision" not in arguments["data"]:
                    raise ValueError("关联需求前请先读取上线单，传入对应的 revision。")
                if "projectId" in arguments["data"] and "projectIds" not in arguments["data"]:
                    payload["projectIds"] = [payload["projectId"]]
                if "releaseBranch" in arguments["data"] and "branchPipelines" not in arguments["data"]:
                    pipelines = payload.get("branchPipelines") or []
                    if len(pipelines) > 1:
                        raise ValueError("For multi-branch releases, pass the complete branchPipelines array.")
                    payload["branchPipelines"] = [{**item, "branchName": payload["releaseBranch"]} for item in pipelines]
                if "pipelineUrl" in arguments["data"] and "branchPipelines" not in arguments["data"]:
                    raise ValueError("To edit pipeline URLs, pass the complete branchPipelines array.")
        if name == "create_release_order":
            if not payload.get("projectIds") and not payload.get("projectId"):
                raise ValueError("data.projectId or non-empty data.projectIds is required.")
        if text_response:
            request = urllib.request.Request(api_base_url + target, headers=headers, method="GET")
            with browser_login.open_request(request, timeout=20) as response:
                return {"releaseOrderId": arguments[id_key], "markdown": response.read().decode("utf-8")}
        result = request_json(method, api_base_url + target, headers, payload)
        if name in {"create_requirement", "get_requirement", "update_requirement"}:
            return requirement_tools.with_workflow(result, created=name == "create_requirement")
        return {"success": True} if result is None and method == "DELETE" else result

    TOOLS[name] = {"description": description, "handler": handler, "schema": schema,
                   "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive,
                                   "idempotentHint": read_only, "openWorldHint": True}}


register_management_tool("list_requirements", "List requirements and their IDs, numbers, status and members. Requires requirement:list.", "GET", "/api/requirements", read_only=True)
register_management_tool("get_requirement", "Read a requirement by numeric ID, including members and tasks. Requires requirement:list.", "GET", "/api/requirements/{id}", id_key="requirementId", read_only=True)
register_management_tool("create_requirement", "Create only the draft. Ask whether to precheck against the current project, collect missing assignees, then ask separately before publishing. Follow product-guide.md. Dates use YYYY-MM-DDTHH:mm:ss. Members use userId and roleType such as backend_dev, frontend_dev or testing. Requires requirement:create.", "POST", "/api/requirements", fields=REQUIREMENT_FIELDS, required=("title",))
register_management_tool("update_requirement", "Edit a draft/reviewing requirement. Reads current values and merges supplied data. Arrays replace in full, null clears nullable fields. Requires requirement:list and requirement:update.", "PUT", "/api/requirements/{id}", id_key="requirementId", fields=REQUIREMENT_FIELDS, merge_existing=True)
register_management_tool("update_requirement_members", "Replace the entire member list for a published requirement only. For drafts use add_requirement_members or update_requirement. Read members first and preserve those still needed. May create tasks and send notifications. Requires requirement:update.", "PUT", "/api/requirements/{id}/members", id_key="requirementId", fields={"members": MEMBERS_SCHEMA}, required=("members",), destructive=True)
register_management_tool("close_requirement", "Close a requirement and its task workflow when requested. Requires requirement:update.", "POST", "/api/requirements/{id}/close", id_key="requirementId", destructive=True)
register_management_tool("list_requirement_tasks_for_requirement", "List all tasks under a requirement. Requires requirement:task:list.", "GET", "/api/requirements/{id}/tasks", id_key="requirementId", read_only=True)
register_management_tool("list_release_orders", "List release orders with full details. Requires release:list.", "GET", "/api/release-orders", read_only=True)
register_management_tool("get_release_order", "Read the full release order by ID including revision and linked requirementIds. Requires release:list.", "GET", "/api/release-orders", id_key="releaseOrderId", read_only=True)
register_management_tool("create_release_order", "Create a release order. Supply title and projectId/projectIds. Omit development fields such as releaseBranch and branchPipelines for QA-only creators. Dates use YYYY-MM-DDTHH:mm:ss. Creation triggers branch sync. All tasks under requirementIds will be completed. Requires release:create and section fill permissions.", "POST", "/api/release-orders", fields=RELEASE_FIELDS, required=("title",))
register_management_tool("update_release_order", "Read and merge supplied release fields. Arrays replace in full. When changing requirementIds supply the reviewed revision. Newly linked requirements have all tasks completed. Use complete branchPipelines to edit pipeline URLs. Backend enforces lifecycle and section fill permissions. Requires release:list and release:update.", "PUT", "/api/release-orders/{id}", id_key="releaseOrderId", fields={**RELEASE_FIELDS, "revision": {"type": "integer", "minimum": 0}}, merge_existing=True)
register_management_tool("delete_release_order", "Delete the exact release order requested by the user. Read it first. Requires release:delete; backend enforces deletable states.", "DELETE", "/api/release-orders/{id}", id_key="releaseOrderId", destructive=True)
register_management_tool("submit_release_order_review", "Submit release order for DingTalk approval when requested. Creates an external approval. Requires release:submit.", "POST", "/api/release-orders/{id}/submit-review", id_key="releaseOrderId")
register_management_tool("mark_release_order_released", "Mark an approved release order released when requested. May apply configuration snapshots. Requires release:update.", "POST", "/api/release-orders/{id}/mark-released", id_key="releaseOrderId", destructive=True)
register_management_tool("admin_update_release_order_status", "Administrator-only release status change, including rollback. May apply or restore configurations. Use only for a user-requested status change with the target status verified.", "POST", "/api/release-orders/{id}/admin-status", id_key="releaseOrderId", fields={"status": {"type": "string", "minLength": 1}, "rollbackReason": TEXT_SCHEMA}, required=("status",), destructive=True)
register_management_tool("list_release_order_requirements", "List requirements linked to a release order. Requires release:list.", "GET", "/api/release-orders/{id}/requirements", id_key="releaseOrderId", read_only=True)
register_management_tool("set_release_order_requirements", "Replace linked requirement IDs at the reviewed draft revision. New links complete all tasks. An empty array clears links without reopening tasks. Requires release:update and release:test:fill.", "PUT", "/api/release-orders/{id}/requirements", id_key="releaseOrderId", fields={"requirementIds": IDS_SCHEMA, "revision": {"type": "integer", "minimum": 0}}, required=("requirementIds", "revision"), destructive=True)
register_management_tool("run_release_order_code_check", "Run and store code checks for a release order and its linked requirements. Requires release:code-check.", "POST", "/api/release-orders/{id}/code-check", id_key="releaseOrderId")
register_management_tool("get_release_order_code_check", "Read the latest release code-check result. Requires release:list.", "GET", "/api/release-orders/{id}/code-checks/latest", id_key="releaseOrderId", read_only=True)
register_management_tool("export_release_order_markdown", "Return the full release-order Markdown export. Requires release:list.", "GET", "/api/release-orders/{id}/markdown-export", id_key="releaseOrderId", read_only=True, text_response=True)
register_management_tool("list_projects", "List projects to resolve project IDs for release orders. Requires project:list.", "GET", "/api/projects", read_only=True)
register_management_tool("list_project_repositories", "List repositories and branches for a project. Requires project:list.", "GET", "/api/projects/{id}/repositories", id_key="projectId", read_only=True)
register_management_tool("list_users", "List users to resolve member and release owner IDs. Requires the backend user-list permission.", "GET", "/api/users", read_only=True)
register_management_tool("list_project_configs", "List configurations to resolve configIds for a release order. Requires config:list.", "GET", "/api/project-configs", read_only=True)


requirement_tools.register(TOOLS, require_runtime_credentials, validate_management_value, request_json,
                           CREDENTIAL_FIELDS, editable_payload, REQUIREMENT_FIELDS)
qa_tools.register(TOOLS, require_runtime_credentials, validate_management_value, request_json, BROWSER_STORE)
bug_tools.register(TOOLS, require_runtime_credentials, validate_management_value, request_json, BROWSER_STORE)
idea_tools.register(TOOLS, require_runtime_credentials, validate_management_value, request_json, BROWSER_STORE)


def rpc_result(message_id, result):
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def rpc_error(message_id, code, message):
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def content_response(value):
    return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, indent=2)}]}


def handle_request(message):
    method = message.get("method")
    message_id = message.get("id")
    params = message.get("params") or {}
    if method == "initialize":
        return rpc_result(message_id, {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": PLUGIN_NAME, "version": PLUGIN_VERSION},
        })
    if method == "tools/list":
        return rpc_result(message_id, {
            "tools": [
                {
                    "name": name,
                    "description": spec["description"],
                    "inputSchema": spec["schema"],
                    **({"annotations": spec["annotations"]} if "annotations" in spec else {}),
                }
                for name, spec in TOOLS.items()
            ]
        })
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if name not in TOOLS:
            return rpc_error(message_id, -32602, f"Unknown tool: {name}")
        try:
            result = TOOLS[name]["handler"](arguments)
            return rpc_result(message_id, content_response(result))
        except Exception as exception:
            if isinstance(exception, urllib.error.HTTPError) and exception.code == 401:
                return rpc_error(message_id, -32000, "HTTP 401 登录失效，请调用 login_mergehub 重新授权。")
            return rpc_error(message_id, -32000, str(exception))
    if message_id is None:
        return None
    return rpc_error(message_id, -32601, f"Unsupported method: {method}")


def main():
    # MCP uses UTF-8 even when the Windows pipe defaults to a local code page.
    if sys.platform == "win32":
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    ensure_storage()
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
            response = handle_request(message)
        except Exception as exception:
            response = rpc_error(None, -32700, str(exception))
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
