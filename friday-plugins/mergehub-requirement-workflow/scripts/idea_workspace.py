"""Resolve the repositories bound to a MergeHub idea without switching a user's checkout."""
import os
import re
import subprocess
from pathlib import Path


# Never run a transport/helper supplied by an idea, or print the URL/credentials on errors.
CODEUP = re.compile(r"(?:https://codeup\.aliyun\.com/|(?:ssh://git@codeup\.aliyun\.com(?::22)?/|git@codeup\.aliyun\.com:))"
                    r"([\w.\-]+(?:/[\w.\-]+)+)/?")


def codeup_path(url):
    match = CODEUP.fullmatch(url or "")
    if not match:
        return None
    name = re.sub(r"\.git$", "", match.group(1))
    return name if all(p.strip(".") for p in name.split("/")) else None


def git(directory, *args, optional=False, network=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERGEHUB_", "GIT_"))}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="ssh:https", GIT_LFS_SKIP_SMUDGE="1",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes")
    try:
        result = subprocess.run(["git", "-C", str(directory), "--no-replace-objects", "-c",
                                 "core.hooksPath=" + os.devnull, "-c", "http.followRedirects=false", *args],
                                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=120 if network else 10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("无法运行 Git 或操作超时，请核实本地仓库和云效授权。") from exc
    if result.returncode:
        if optional:
            return ""
        raise ValueError("Git 操作失败，请核对分支、目录和本机云效读权限。没有切换本地分支。")
    return result.stdout.decode("utf-8", "replace").strip()


def repositories(root, depth=2):
    if (root / ".git").exists():
        yield root
        return
    if depth:
        for path in root.iterdir():
            if not path.name.startswith(".") and path.name not in ("node_modules", "target", "dist", "vendor") \
                    and not path.is_symlink() and path.is_dir():
                yield from repositories(path, depth - 1)


def remotes(path):
    if not (path / ".git").exists():
        return
    for line in git(path, "config", "--local", "--get-regexp", r"^remote\..*\.url$", optional=True).splitlines():
        key, _, url = line.partition(" ")
        remote = key[7:-4]
        identity = codeup_path(url)
        if identity and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", remote):
            yield identity, remote


def prepare(root, repos, selections):
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("请传入工作区根目录的绝对路径。")
    root = root.resolve()
    selected = {s["repositoryId"]: s for s in selections}
    if len(selected) != len(selections) or set(selected) != {r["id"] for r in repos}:
        raise ValueError("请一次确认所有启用仓库的基线，不能遗漏或重复选择。")

    for repo in repos:
        choice = selected[repo["id"]]
        branch = choice["branch"]
        if not codeup_path(repo.get("repositoryUrl")):
            raise ValueError(f"仓库 {repo['id']} 缺少有效云效 SSH 或 HTTPS 仓库地址，请在项目管理中核对。")
        ref = "refs/heads/" + branch
        if (branch.startswith("-") or "\x00" in branch or len(branch) > 255 or
                git(root, "check-ref-format", "--normalize", ref, optional=True) != ref):
            raise ValueError("分支名无效，请使用准确的短分支名。")
        if "commitId" in choice and not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", choice["commitId"]):
            raise ValueError("指定基线提交请提供完整提交号。")

    found = {}
    for path in repositories(root):
        for key, remote in remotes(path):
            found.setdefault(key, {}).setdefault(path, remote)
    results = []
    for repo in repos:
        choice = selected[repo["id"]]
        branch = choice["branch"]
        url = repo["repositoryUrl"]
        identity = codeup_path(url)
        matches = found.get(identity, {})
        if "path" in choice:
            path = Path(choice["path"])
            remote = dict(remotes(path.resolve())).get(identity) if path.is_absolute() and path.is_dir() else None
            if not remote:
                raise ValueError(f"本地仓库与项目绑定的远程地址不匹配，请核对仓库 {repo['id']}。")
            matches = {path.resolve(): remote}
        if len(matches) > 1:
            raise ValueError(f"仓库 {repo['id']} 存在多个本地副本，请指定 path 选择其中一个。")
        cloned = not matches
        if cloned:
            path, remote = root / identity.split("/")[-1], "origin"
            if git(root, "rev-parse", "--show-toplevel", optional=True):
                raise ValueError("请指定仓库外的项目父目录，避免在已有仓库内嵌套克隆。")
            if path.exists() or path.is_symlink():
                raise ValueError(f"同名目录已被占用，请选择其他工作区。仓库 {repo['id']} 未克隆。")
            git(root, "clone", "--no-recurse-submodules", "--single-branch", "--branch", branch,
                "--", url, str(path), network=True)
        else:
            path, remote = next(iter(matches.items()))

        # Match one concrete commit; never check out or reset existing files, even if dirty.
        ref = f"refs/remotes/{remote}/{branch}"
        tip = git(path, "rev-parse", "--verify", ref + "^{commit}", optional=True)
        if not tip:
            tip = git(path, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}", optional=True)
        if not tip or choice.get("refresh"):
            # Use the confirmed repository's local transport, e.g. SSH instead of a server-side HTTPS URL.
            fetch_url = git(path, "remote", "get-url", remote)
            if codeup_path(fetch_url) != identity:
                raise ValueError("本地远端与项目基线不一致，请重新核对远程地址。")
            git(path, "fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                fetch_url, "refs/heads/" + branch + ":" + ref, network=True)
            tip = git(path, "rev-parse", "--verify", ref + "^{commit}")
        commit = choice.get("commitId", tip)
        if commit != tip:
            git(path, "merge-base", "--is-ancestor", commit, tip)
        results.append({"repositoryId": repo["id"], "branch": branch, "commitId": commit,
                        "path": str(path), "cloned": cloned})
    return results
