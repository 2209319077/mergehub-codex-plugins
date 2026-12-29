"""Test the actual sandboxed prototype offline and retain evidence bound to its bytes."""
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from qa_tools import check_content

PREVIEW_PREFIX = ('<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
                  'script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data: blob:; font-src data:; '
                  'media-src data: blob:; form-action \'none\'; base-uri \'none\'; object-src \'none\'">')
ACTIONS = ("click", "hover", "fill", "select", "press")
ASSERTIONS = ("visible", "hidden", "text", "value")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def draft(name, prd=False):
    path = Path(name)
    suffixes = (".md", ".markdown") if prd else (".html", ".htm")
    limit = 800000 if prd else 2097152
    if not path.is_absolute() or path.suffix.lower() not in suffixes or path.is_symlink() or not path.is_file():
        raise ValueError("请提供独立生成的本地 Markdown 或 HTML 文件绝对路径，禁止符号链接。")
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("原型最多 2 MiB，PRD 最多 20 万字。")
    text = raw.decode("utf-8")
    if not prd and ("<body" not in text.lower() or
                    not any(tag in text.lower() for tag in ("<!doctype html", "<html"))):
        raise ValueError("请生成含 body 的完整单页 HTML。")
    if not text.strip() or (prd and len(text) > 200000):
        raise ValueError("请检查内容是否为空或超出文档限制。")
    check_content(text)
    return text


def check_cases(cases, prd=None):
    if not 1 <= len(cases) <= 20:
        raise ValueError("请提供 1 至 20 个关键交互场景。")
    for case in cases:
        if len(case["name"]) > 250 or len(case["steps"]) > 60:
            raise ValueError("每个场景名称最多 250 字，步骤最多 60 项。")
        if prd is not None and case["name"] not in prd:
            raise ValueError("核对 PRD 时，请用文档中对应的验收条件原文作为每个场景名。")
        clicked = False
        for step in case["steps"]:
            action = step["action"]
            if action in ("text", "value", "fill", "select", "press") and "value" not in step:
                raise ValueError(f"{action} 步骤缺少 value。")
            if action in ("text", "press", "select") and not step["value"].strip():
                raise ValueError(f"{action} 需要具体目标值。")
            if action == "click":
                clicked = True
        if not clicked or case["steps"][-1]["action"] not in ASSERTIONS:
            raise ValueError("每个场景至少包含一次真实点击，且最后一步须断言预期结果。")


def run_browser(html, cases):
    root = Path(__file__).resolve().parent
    bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node"
    node = bundled / "bin/node"
    if not node.is_file():
        node = shutil.which("node")
    if not node:
        raise ValueError("缺少 Node.js，请安装 Node.js、Playwright 及 Chromium 后重试。")
    environment = {key: value for key, value in os.environ.items() if key in
                   ("HOME", "PATH", "LANG", "TMPDIR", "SYSTEMROOT", "LOCALAPPDATA", "PLAYWRIGHT_BROWSERS_PATH")}
    environment["NODE_PATH"] = os.pathsep.join(filter(None, [
        os.environ.get("NODE_PATH"), str(Path.home() / ".mergehub/idea-browser/node_modules"),
        str(bundled / "node_modules")]))
    directory = Path(tempfile.mkdtemp(prefix="mergehub-check-"))
    payload = {"html": PREVIEW_PREFIX + html, "cases": cases, "directory": str(directory)}
    try:
        result = subprocess.run([str(node), str(root / "idea_browser.cjs")], cwd=str(root),
                                env=environment, input=json.dumps(payload).encode(), capture_output=True, timeout=90)
        verdict = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise ValueError("本地浏览器未完成验证，请检查 Node.js、Playwright、浏览器与交互场景。") from exc
    if not verdict.get("ok") or result.returncode:
        raise ValueError("本地交互自测失败，修复后重新验证。" + verdict.get("message", ""))
    return {"browser": verdict["browser"], "coverPath": str(directory / "cover.jpg"),
            "screenshots": [str(directory / f"case-{i+1}.jpg") for i in range(len(cases))]}
