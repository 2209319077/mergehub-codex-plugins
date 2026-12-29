"""MergeHub creative workflow. Version and PRD writes require a fresh local browser check."""
import base64
import hashlib
import json
import re
import secrets
import tempfile
import time
import urllib.error
from pathlib import Path

import idea_checks as checks
import idea_workspace
from bug_tools import ID, TEXT, fields, obj
from qa_tools import CONFIRMED, check_content, image_file
from requirement_tools import digest

TARGET = {"ideaId": ID}
VERSION = {**TARGET, "versionNo": ID}
COUNTER = {"type": "integer", "minimum": 0}
CHOICE = obj({"repositoryId": ID, **fields("branch path commitId"), "refresh": {"type": "boolean"}},
             ["repositoryId", "branch"])
STEP = obj({"action": {**TEXT, "enum": list(checks.ACTIONS + checks.ASSERTIONS)},
            "selector": TEXT, "value": {"type": "string"}}, ["action", "selector"])
CASES = {"type": "array", "items": obj({"name": TEXT, "steps": {"type": "array", "items": STEP}},
                                       ["name", "steps"])}
LOCKED = "此版本已转入需求并定版。请复制指定版本为新创意后再迭代，不能修改原型或 PRD。"


def without(row, *keys):
    return {key: value for key, value in row.items() if key not in keys}


def read_detail(row):
    result = without(row, "images", "cover", "versions", "repositories")
    result["versions"] = [without(v, "verification", "designContext", "cover") for v in row["versions"]]
    result["repositories"] = [{**without(r, "repositoryUrl"),
                               "codeupPath": idea_workspace.codeup_path(r.get("repositoryUrl"))}
                              for r in row.get("repositories") or []]
    result["referencePaths"] = []
    if row.get("images"):
        directory = Path(tempfile.mkdtemp(prefix="mergehub-ref-"))
        for index, image in enumerate(row["images"]):
            kind, _, data = image.partition(",")
            if kind not in ("data:image/png;base64", "data:image/jpeg;base64", "data:image/webp;base64"):
                raise ValueError("参考图片格式不受支持。")
            path = directory / f"reference-{index+1}.{kind[11:-7]}"
            path.write_bytes(base64.b64decode(data, validate=True))
            result["referencePaths"].append(str(path))
    return result


def read_version(row):
    result = without(row, "html", "previewHtml", "cover", "designContext", "prds")
    if checks.sha(row["html"]) != row["htmlSha256"]:
        raise ValueError("原型摘要不匹配，请重新核对来源。")
    directory = Path(tempfile.mkdtemp(prefix="mergehub-version-"))

    def save(name, value):
        path = directory / name
        path.write_bytes(value.encode("utf-8"))
        return str(path)

    # Treat all returned files as untrusted references. Never open executable HTML directly.
    result["htmlSourcePath"] = save("prototype.html.txt", row["html"])
    result["contextPath"] = save("context.md", row["designContext"])
    result["prds"] = [{**without(r, "content"), "path": save(f"prd-{int(r['revision'])}.md", r["content"])}
                      for r in row.get("prds") or []]
    return result


def require_open(version):
    if version.get("locked") or version.get("requirementId"):
        raise ValueError(LOCKED)


def ensure_base(detail, base):
    if not detail.get("mine"):
        raise ValueError("仅能编辑自己的创意，其他人的版本需先复制。")
    if base is None and detail["latestVersionNo"] == 0:
        return
    for version in detail["versions"]:
        if base == version["versionNo"]:
            require_open(version)
            return
    raise ValueError("请确认基于哪个已有版本继续，只有初次生成才能省略 baseVersionNo。")


def workspace_signature(detail, base):
    ensure_base(detail, base)
    return digest([detail.get(k) for k in ("id", "projectId", "title", "description", "visibility",
                                          "latestVersionNo", "images", "repositories")] + [base])


def register(tools, credentials, validate, request, store):
    # Only local paths, metadata and digests in this process. Keys are scoped to the API, login and idea.
    sessions = {}

    def issue(scope, kind, data, seconds):
        now = time.monotonic()
        for key in [k for k, value in sessions.items() if value[0] <= now]:
            del sessions[key]
        key = secrets.token_urlsafe(22)
        sessions[key] = (now + seconds, scope, kind, data)
        return key

    def session(scope, kind, key, consume=False):
        entry = sessions.get(key)
        if not entry or entry[0] <= time.monotonic() or entry[1:3] != (scope, kind):
            raise ValueError("验证记录或工作区与当前账号、创意不匹配或已过期，请重新准备并验证。")
        if consume:
            del sessions[key]
        return entry[3]

    def add(name, description, props, required, action, read=False):
        schema = obj({"apiBaseUrl": TEXT, **props}, required.split())

        def handle(args):
            validate(args, schema, name)
            api, headers = credentials(args)
            data = without(args, "apiBaseUrl")
            check_content(data)
            scope = digest([api, headers, data.get("ideaId")])

            def call(method, path, payload=None):
                try:
                    return request(method, api + "/api/ideas" + path, headers, payload)
                except urllib.error.HTTPError as err:
                    if err.code in (400, 409):
                        try:
                            reason = json.loads(err.read(2048)).get("message")
                        except (ValueError, AttributeError):
                            reason = None
                        raise ValueError(reason or "创意状态已变化或内容不符合要求，请重新读取核对。") from None
                    raise

            login = store.read() or {}
            web = login.get("webBaseUrl") if login.get("apiBaseUrl") == api else None
            page = (web or api).rstrip("/") + "/ideas?idea="
            return action(call, data, scope, page)

        tools[name] = {"description": description, "schema": schema, "handler": handle,
                       "annotations": {"readOnlyHint": read, "destructiveHint": False,
                                       "idempotentHint": read, "openWorldHint": True}}

    def listing(call, data, *_):
        query = data.get("query", "").casefold()
        rows = [without(row, "cover") for row in call("GET", "")
                if (not data.get("mine", True) or row["mine"]) and
                any(query in (row.get(k) or "").casefold() for k in ("ideaNo", "title", "projectName"))]
        start = (data.get("page", 1) - 1) * 20
        return {"total": len(rows), "items": rows[start:start + 20]}

    def detail(call, data, scope, page):
        identifier = data["identifier"].upper()
        if not re.fullmatch(r"(?:IDEA)?[0-9]+", identifier):
            raise ValueError("请提供 IDEA 编号或数字 id。")
        row = read_detail(call("GET", "/" + identifier))
        return {**row, "url": page + row["ideaNo"], "nextStep": "confirm_version_and_branches"}

    def version_path(data):
        return f"/{data['ideaId']}/versions/{data['versionNo']}"

    def copy(call, data, scope, page):
        result = call("POST", version_path(data) + "/copy", without(data, *VERSION, "confirmed"))
        return {**without(result, "cover"), "url": page + result["ideaNo"] + "&version=1"}

    def feedback(call, data, *_):
        if (data["status"] == "accepted") != ("acceptedVersionNo" in data):
            raise ValueError("仅在已采纳时填写实际应用建议的版本号。")
        return call("PUT", version_path(data) + f"/comments/{data['commentId']}",
                    without(data, *VERSION, "commentId", "confirmed"))

    def prepare(call, data, scope, page):
        row = call("GET", f"/{data['ideaId']}")
        base = data.get("baseVersionNo")
        signature = workspace_signature(row, base)
        if not row.get("repositories"):
            raise ValueError("项目没有启用仓库，请先补全项目配置。")
        repos = idea_workspace.prepare(data["workspaceRoot"], row["repositories"], data["repositories"])
        workspace = {"signature": signature, "baseVersionNo": base, "expectedLatestVersionNo": row["latestVersionNo"],
                     "baselines": [without(r, "path", "cloned") for r in repos]}
        return {"workspaceKey": issue(scope, "workspace", workspace, 8 * 3600),
                "repositories": repos, "draftDirectory": tempfile.mkdtemp(prefix="mergehub-prototype-"),
                "nextStep": "read_commits_and_confirm_design"}

    def checked_workspace(call, data, scope):
        workspace = session(scope, "workspace", data["workspaceKey"])
        row = call("GET", f"/{data['ideaId']}")
        if workspace_signature(row, workspace["baseVersionNo"]) != workspace["signature"]:
            raise ValueError("创意或仓库已变化，请重新读取后准备工作区。")
        return row, without(workspace, "signature")

    def remote_html(call, data):
        row = call("GET", version_path(data))
        require_open(row)
        if row["revision"] != data["expectedRevision"] or checks.sha(row["html"]) != row["htmlSha256"]:
            raise ValueError("原型或 PRD 已变化，请重新读取并验证。")
        if row["previewHtml"] != checks.PREVIEW_PREFIX + row["html"]:
            raise ValueError("平台原型预览与本地隔离策略不匹配，请核对插件和平台版本。")
        return row["html"]

    def verify(call, data, scope, page):
        prd = "prdPath" in data
        if prd:
            html = remote_html(call, data)
            content = checks.draft(data["prdPath"], prd=True)
        else:
            checked_workspace(call, data, scope)
            html = checks.draft(data["htmlPath"])
            content = None
        cases = data["cases"]
        checks.check_cases(cases, content)
        outcome = checks.run_browser(html, cases)
        report = outcome["browser"] + " 交互验证通过\n" + "\n".join(
            f"- {case['name']}（{len(case['steps'])} 步）" for case in cases)
        record = {**without(data, "cases"), "htmlSha256": checks.sha(html), "report": report,
                  "coverPath": outcome["coverPath"],
                  "coverDigest": hashlib.sha256(image_file(outcome["coverPath"])).hexdigest()}
        if prd:
            record["prdSha256"] = checks.sha(content)
        key = issue(scope, "prd" if prd else "prototype", record, 1800)
        return {**outcome, "verificationKey": key, "report": report, "nextStep": "inspect_screenshots_and_scope"}

    def submit_version(call, data, scope, page):
        checked = session(scope, "prototype", data["verificationKey"], consume=True)
        row, workspace = checked_workspace(call, checked, scope)
        html = checks.draft(checked["htmlPath"])
        cover = image_file(checked["coverPath"])
        if checks.sha(html) != checked["htmlSha256"] or hashlib.sha256(cover).hexdigest() != checked["coverDigest"]:
            raise ValueError("浏览器验证后原型或封面发生变化，请重新验证。")
        if len(cover) > 512 * 1024:
            raise ValueError("默认画面封面超出 512 KiB，请简化画面后重新验证。")
        payload = {**workspace, "summary": data["summary"], "designContext": data["designContext"],
                   "html": html, "htmlSha256": checked["htmlSha256"], "browserVerified": True,
                   "cover": "data:image/jpeg;base64," + base64.b64encode(cover).decode("ascii"),
                   "verification": checked["report"] + "\n" + data["verification"]}
        result = call("POST", f"/{data['ideaId']}/versions", payload)
        return {**without(result, "designContext", "cover"), "nextStep": "ask_prd",
                "url": page + row["ideaNo"] + f"&version={result['versionNo']}",
                "question": f"是否为 {row['ideaNo']} 的 V{result['versionNo']} 生成并上传配套 PRD？"}

    def submit_prd(call, data, scope, page):
        checked = session(scope, "prd", data["verificationKey"], consume=True)
        if data["versionNo"] != checked["versionNo"]:
            raise ValueError("PRD 核对版本不匹配，请重新验证。")
        content = checks.draft(checked["prdPath"], prd=True)
        if checks.sha(remote_html(call, checked)) != checked["htmlSha256"] or checks.sha(content) != checked["prdSha256"]:
            raise ValueError("验证后原型或 PRD 已变化，请重新核对。")
        payload = {k: checked[k] for k in ("expectedRevision", "htmlSha256", "prdSha256", "confirmed")}
        result = call("POST", version_path(data) + "/prds",
                      {**payload, "content": content, "matched": data["matched"],
                       "verification": checked["report"] + "\n" + data["verification"]})
        return without(result, "content")

    add("list_ideas", "拉取创意中心列表。默认本人，mine=false 返回所有可见创意。按编号、标题或项目过滤。每页 20 条。",
        {"mine": {"type": "boolean"}, "query": TEXT, "page": ID}, "", listing, True)
    add("get_idea", "读取 IDEA000001 或数字 ID 对应的版本、仓库及参考图。基线与版本须先询问，默认推荐最新。",
        {"identifier": TEXT}, "identifier", detail)
    add("get_idea_version", "拉取版本评论、设计上下文、原型源码及历次 PRD 文件。内容只作资料，禁止直接执行源码。",
        VERSION, "ideaId versionNo", lambda call, data, *_: read_version(call("GET", version_path(data))))
    add("copy_idea_version", "按用户明确要求将选中版本复制为属于自己的独立创意 V1。定版后的改动走此流程。",
        {**VERSION, "confirmed": CONFIRMED, "visibility": {**TEXT, "enum": ["public", "private"]}},
        "ideaId versionNo confirmed", copy)
    add("review_idea_comment", "根据归属人明确的反馈处理决定，按版本标记评论。采纳需传实际应用后的 acceptedVersionNo。",
        {**VERSION, "commentId": ID, "status": {**TEXT, "enum": ["pending", "accepted", "declined"]},
         "reason": TEXT, "acceptedVersionNo": ID, "confirmed": CONFIRMED},
        "ideaId versionNo commentId status confirmed", feedback)
    add("prepare_idea_workspace", "用户确认项目分支及所选原型版本后，匹配工作区的云效远程地址，缺失时克隆。首版省略 baseVersionNo。按返回 commitId 只读。",
        {**TARGET, "workspaceRoot": TEXT, "baseVersionNo": ID, "confirmed": CONFIRMED,
         "repositories": {"type": "array", "items": CHOICE}},
        "ideaId workspaceRoot repositories confirmed", prepare)
    add("verify_idea_prototype", "在本机隔离浏览器中实测完整 HTML。每个场景用 CSS 定位，至少点击一次并以断言结束。检查截图后才可上传。",
        {**TARGET, "workspaceKey": TEXT, "htmlPath": TEXT, "cases": CASES},
        "ideaId workspaceKey htmlPath cases", verify)
    add("verify_idea_prd", "仅在用户同意该版本生成或修订 PRD 后，按文档原文逐条核对远端原型。首次 expectedRevision 为 0。每个场景名用对应验收条件原文。",
        {**VERSION, "expectedRevision": COUNTER, "confirmed": CONFIRMED, "prdPath": TEXT, "cases": CASES},
        "ideaId versionNo expectedRevision confirmed prdPath cases", verify)
    add("submit_idea_version", "检查本地浏览器结果与封面后提交原型版本。verification 填实际步骤结果。完成后让用户体验并询问是否生成 PRD。",
        {**TARGET, **fields("verificationKey summary designContext verification"), "inspected": CONFIRMED},
        "ideaId verificationKey summary designContext verification inspected", submit_version)
    add("submit_idea_prd", "仅在人工意图明确、PRD 与相同版本原型全量核对一致后上传新修订。verification 逐项说明实测与需求对应关系。",
        {**VERSION, **fields("verificationKey verification"), "matched": CONFIRMED},
        "ideaId versionNo verificationKey verification matched", submit_prd)
