"""Read-only Git evidence for the development-to-integration transition."""
import os
import re
import subprocess
from pathlib import Path

TARGETS = ("dev", "develop", "test", "testing", "qa", "sit")


def verify_merge(directory, source, target, remote=None):
    path = Path(directory)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("请提供本地 Git 仓库的绝对路径。")
    match = re.fullmatch(r"(?:feature|hotfix)_[a-z0-9_]+_(REQ[0-9]{6})", source)
    if not match or target not in TARGETS:
        raise ValueError("请核对任务研发分支和测试目标分支。")

    def git(*args):
        try:
            result = subprocess.run(
                ["git", "-C", str(path), "--no-replace-objects", *args],
                capture_output=True, text=True, timeout=20, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("无法核验 Git 合并结果，任务状态未更新。") from exc
        if result.returncode:
            raise ValueError("无法确认目标分支已包含研发提交，请检查分支、合并结果和本地提交历史。")
        return result.stdout.strip()

    git_dir = Path(git("rev-parse", "--absolute-git-dir"))
    if any((git_dir / name).exists() for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-apply", "rebase-merge")) \
            or git("ls-files", "--unmerged"):
        raise ValueError("仓库仍有未结束的合并、冲突或变基。")
    source_sha = git("rev-parse", "--verify", f"refs/heads/{source}^{{commit}}")
    if not git("log", "-1", "--no-merges", "--format=%H", "--extended-regexp",
               "--grep=(^|[^[:alnum:]_])" + match[1] + "([^[:alnum:]_]|$)", source_sha):
        raise ValueError("研发分支缺少带有对应需求编号的提交。")
    ref = f"refs/heads/{target}"
    if remote is None:
        target_sha = git("rev-parse", "--verify", ref + "^{commit}")
    else:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", remote) or remote not in git("remote").splitlines():
            raise ValueError("请指定仓库中已配置的 Git 远端名。")
        head = git("ls-remote", "--exit-code", "--heads", remote, ref).split()
        if len(head) != 2 or head[1] != ref or not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", head[0]):
            raise ValueError("无法核对远端目标分支的提交。")
        target_sha = head[0]
    git("merge-base", "--is-ancestor", source_sha, target_sha)
    return {"sourceBranch": source, "targetBranch": target, "sourceCommit": source_sha, "targetCommit": target_sha}
