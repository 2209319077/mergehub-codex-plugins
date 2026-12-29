"""Product intake. Friday conducts the interview and reads project evidence locally."""
import hashlib
import json
import secrets
import time

ROLES = {"frontend_dev": "前端", "backend_dev": "后端", "testing": "测试"}
EDITABLE = ("draft", "reviewing")
ID = {"type": "integer", "minimum": 1}
TEXT = {"type": "string", "minLength": 1}
ROLE = {**TEXT, "enum": list(ROLES)}
CONTENT_FIELDS = ("title", "requirementType", "description", "documentUrl", "priority", "expectedReleaseAt")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def content(draft):
    return {key: draft.get(key) for key in CONTENT_FIELDS}


def role_type(member):
    role = member["roleType"].strip().lower()
    if role in ("qa", "test") or role.endswith(("_qa", "_test")):
        return "testing"
    return role


def draft_key(draft):
    # Ignore response-only audit timestamps: SQL can round them after a create or edit.
    members = [(m["userId"], m["roleType"], m.get("roleName")) for m in draft.get("members") or []]
    return digest([draft["id"], draft.get("requirementUuid"), draft["status"],
                   content(draft), draft.get("needReviewMeeting"), members])


def workflow(draft):
    assigned = {role_type(m) for m in draft.get("members") or []}
    return {
        "draftKey": draft_key(draft),
        "missingRoles": [role for role in ROLES if role not in assigned],
    }


def with_workflow(draft, created=False):
    if not isinstance(draft, dict) or draft.get("status") not in EDITABLE:
        return draft
    step = workflow(draft)
    if created:
        step.update(nextStep="ask_precheck", question="需要我结合当前项目做一次需求文档预检吗？")
    return {**draft, "workflow": step}


def precheck_context(draft):
    data = content(draft)
    gaps = []
    if not (data["description"] or "").strip():
        gaps.append("站内没有需求正文，请核实可访问的文档或用户提供的原文。")
    if data["documentUrl"]:
        gaps.append("链接不代表已读正文。仅通过有权限的渠道读取，无法访问时说明预检范围。")
    if not data["expectedReleaseAt"]:
        gaps.append("未指定预期上线时间，涉及排期时需核对依赖。")
    return {
        "requirementId": draft["id"], "requirementNo": draft.get("requirementNo"),
        "contentKey": digest(data), "data": data, "inputNotes": gaps,
        "nextStep": "analyze_current_project",
        "instructions": (
            "由 Friday 只读核对当前工作区的产品文档、相关代码、接口、权限与测试。"
            "对照已有能力、依赖、边界和验收标准给出合理性结论、项目证据、阻塞项及修改建议。"
            "项目或正文不可用时列出缺口，不能把此工具返回当作预检通过。不要自动改稿或发布。"
        ),
        "workflow": workflow(draft),
    }


def person(user):
    return {key: user.get(key) for key in ("id", "username", "displayName", "dingtalkTitle")}


def find_people(args, users):
    query = args.get("query", "").strip().casefold()
    matches = []
    for user in users.values():
        labels = [str(user.get(key) or "").casefold() for key in ("id", "username", "displayName")]
        if not query or any(query in label for label in labels):
            matches.append({**person(user), "exact": query in labels if query else False})
    matches.sort(key=lambda u: not u["exact"])
    start = (args.get("page", 1) - 1) * 20
    return {"total": len(matches), "candidates": matches[start:start + 20],
            "hasMore": len(matches) > start + 20}


def checked_members(members, people):
    seen, result = set(), []
    for member in members:
        uid, role = member["userId"], role_type(member)
        if uid not in people:
            raise ValueError(f"用户 {uid} 不存在或已停用，请重新确认人员。")
        if (uid, role) in seen:
            raise ValueError(f"用户 {uid} 的 {role} 角色重复，请核对。")
        seen.add((uid, role))
        result.append({**person(people[uid]), "roleType": role,
                       "roleName": ROLES.get(role) or member.get("roleName") or role})
    return result


def register(tools, credentials, validate, request, auth_fields, editable_payload, fields):
    # Only keep the latest preview per draft. No document, identity or token is persisted.
    previews = {}

    def add(name, description, properties, required, action, read_only=True):
        schema = {"type": "object", "properties": {**auth_fields, **properties},
                  "required": required, "additionalProperties": False}

        def handle(args):
            validate(args, schema, name)
            api, headers = credentials(args)

            def call(method, path, payload=None):
                return request(method, api + path, headers, payload)

            def users():
                return {u["id"]: u for u in call("GET", "/api/users/options") if u.get("enabled") is True}

            if action is find_people:
                return find_people(args, users())

            path = f"/api/requirements/{args['requirementId']}"
            draft = call("GET", path)
            if draft.get("id") != args["requirementId"] or draft.get("status") not in EDITABLE:
                raise ValueError("仅可操作指定的草稿或评审中需求，请重新查看状态。")
            if "draftKey" in args and args["draftKey"] != draft_key(draft):
                raise ValueError("草稿已变化，请重新读取并核对差异。")
            return action(args, draft, users, call, path, digest([api, headers, path]))

        tools[name] = {"description": description, "schema": schema, "handler": handle,
                       "annotations": {"readOnlyHint": read_only, "destructiveHint": False,
                                       "idempotentHint": read_only and action is not prepare,
                                       "openWorldHint": True}}

    def assign(args, draft, users, call, path, scope):
        if not args["members"]:
            raise ValueError("请提供用户明确指定的新增人员。")
        payload = editable_payload(draft, fields)
        members = payload.get("members") or []
        for member in args["members"]:
            role = member["roleType"]
            members.append({**member, "roleName": ROLES[role] + ("研发" if role.endswith("_dev") else "")})
        checked_members(members, users())
        previews.pop(scope, None)
        payload["members"] = members
        return with_workflow(call("PUT", path, payload))

    def prepare(args, draft, users, call, path, scope):
        previews.pop(scope, None)
        if args["precheck"] == "reviewed" and args.get("reviewedContentKey") != digest(content(draft)):
            raise ValueError("预检内容与当前需求不一致，请按最新正文重新预检。")
        missing = workflow(draft)["missingRoles"]
        skipped = set(args.get("notInvolved", []))
        if skipped.difference(missing):
            raise ValueError("已分配人员的角色不能直接标记为不涉及，请核对草稿。")
        unanswered = [role for role in missing if role not in skipped]
        if unanswered:
            labels = "、".join(ROLES[role] for role in unanswered)
            return {"nextStep": "ask_members", "missingRoles": unanswered,
                    "question": f"请指定{labels}负责人，某个角色不参与时请说明。"}
        if not draft.get("members"):
            return {"nextStep": "keep_draft", "reason": "至少一名参与人才能发布，可先保留草稿。"}
        people = checked_members(draft["members"], users())
        key = secrets.token_urlsafe(18)
        now = time.monotonic()
        for previous in [k for k, item in previews.items() if item[0] <= now]:
            del previews[previous]
        previews[scope] = (now + 900, key, digest([draft_key(draft), people]))
        return {"nextStep": "ask_publish", "confirmationKey": key, "requirementId": draft["id"],
                "requirementNo": draft.get("requirementNo"), **content(draft), "members": people,
                "notInvolved": sorted(skipped), "precheck": args["precheck"],
                "question": "现在发布这条需求吗？发布后会生成任务并通知参与人，也可以先保留草稿。"}

    def publish(args, draft, users, call, path, scope):
        preview = previews.get(scope)
        if not preview or preview[0] <= time.monotonic() or preview[1] != args["confirmationKey"]:
            raise ValueError("请重新预览并取得本次发布确认。")
        # A stale answer cannot consume a newer preview. Consume a match before any write.
        del previews[scope]
        if preview[2] != digest([draft_key(draft), checked_members(draft.get("members") or [], users())]):
            raise ValueError("草稿或人员已变化，原确认已失效，请重新预览并询问是否发布。")
        return call("POST", path + "/publish")

    target = {"requirementId": ID}
    versioned = {**target, "draftKey": TEXT}
    add("find_requirement_people", "按姓名、账号或 ID 查找启用的人员，每页 20 人。重名或模糊匹配时请用户确认，不能自动指派。",
        {"query": TEXT, "page": ID}, [], find_people)
    add("prepare_requirement_precheck", "用户选择需要预检后读取最新正文。Friday 必须继续依据当前项目只读分析，遵循 product-guide.md。",
        target, list(target), lambda args, draft, *_: precheck_context(draft))
    add("add_requirement_members", "把产品经理明确指定的前端、后端、测试追加到当前草稿。保留原有成员及正文，不发布。",
        {**versioned, "members": {"type": "array", "minItems": 1, "items": {
            "type": "object", "properties": {"userId": ID, "roleType": ROLE},
            "required": ["userId", "roleType"], "additionalProperties": False}}},
        [*versioned, "members"], assign, False)
    add("prepare_requirement_publication", "预览当前草稿。skipped 仅限用户选择不预检。notInvolved 只填用户明确表示不涉及的角色。返回后必须询问是否发布。",
        {**versioned, "precheck": {**TEXT, "enum": ["reviewed", "skipped"]},
         "reviewedContentKey": TEXT, "notInvolved": {"type": "array", "items": ROLE}},
        [*versioned, "precheck"], prepare)
    add("publish_requirement", "仅在用户对最新预览明确回答发布后调用。生成任务并通知成员，不能重试未知结果。",
        {**target, "confirmationKey": TEXT, "confirmed": {"type": "boolean", "enum": [True]}},
        [*target, "confirmationKey", "confirmed"], publish, False)
