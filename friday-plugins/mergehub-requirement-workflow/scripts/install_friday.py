#!/usr/bin/env python3
"""Register or remove the MergeHub Friday plugin in Friday's native opencode config.

Friday loads Agent Skills from the paths listed under `skills` and local MCP
servers from `mcp.servers` in the active profile's native/config/opencode.json.
This installer updates only those two entries and preserves unrelated settings.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = PLUGIN_ROOT / "friday-plugin.json"


def load_manifest():
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    if not isinstance(manifest.get("name"), str) or not manifest["name"].strip():
        raise ValueError("friday-plugin.json is missing name")
    mcp = manifest.get("mcp")
    if not isinstance(mcp, dict) or not mcp.get("serverName") or not isinstance(mcp.get("command"), list) or not mcp["command"]:
        raise ValueError("friday-plugin.json is missing mcp.serverName or mcp.command")
    return manifest


def discover_config(explicit=None):
    if explicit:
        return Path(explicit).expanduser()
    env_config = os.environ.get("FRIDAY_PROFILE_CONFIG")
    if env_config:
        return Path(env_config).expanduser()
    env_profile = os.environ.get("FRIDAY_PROFILE_DIR")
    if env_profile:
        return Path(env_profile).expanduser() / "native" / "config" / "opencode.json"
    matches = sorted((Path.home() / ".friday-server" / "profiles").glob("*/*/native/config/opencode.json"))
    if not matches:
        raise FileNotFoundError(
            "未找到 Friday 配置文件。请先启动 Friday，或使用 --config 指定 native/config/opencode.json。"
        )
    if len(matches) > 1:
        listed = "\n".join(str(path) for path in matches)
        raise RuntimeError(
            "找到多个 Friday 配置，请使用 --config 指定目标，或设置 FRIDAY_PROFILE_DIR：\n" + listed
        )
    return matches[0]


def read_config(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Friday 配置不是 JSON 对象：{path}")
    return data


def build_server_entry(manifest):
    mcp = manifest["mcp"]
    root = str(PLUGIN_ROOT)
    entry = {
        "type": "local",
        "command": [str(arg).replace("${PLUGIN_ROOT}", root) for arg in mcp["command"]],
        "cwd": str(mcp.get("cwd") or "${PLUGIN_ROOT}").replace("${PLUGIN_ROOT}", root),
        "codemode": bool(mcp.get("codemode", False)),
        "protocol": str(mcp.get("protocol", "legacy")),
    }
    # Host environment variables already reach the local server. Forward only
    # non-secret explicitly configured values; never persist tokens in config.
    sensitive = ("TOKEN", "SECRET", "PASSWORD", "COOKIE", "KEY")
    env_names = [
        name for name in mcp.get("env", [])
        if isinstance(name, str) and name and not any(word in name.upper() for word in sensitive)
    ]
    env = {name: os.environ[name] for name in env_names if name in os.environ and os.environ[name]}
    if env:
        entry["environment"] = env
    return entry


def skill_root(manifest):
    return (PLUGIN_ROOT / str(manifest.get("skills") or "skills")).resolve()


def is_our_server(entry):
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    if not isinstance(command, list):
        return False
    root = str(PLUGIN_ROOT)
    return any(isinstance(part, str) and part.startswith(root) for part in command)


def apply_install(config, manifest, force=False):
    server_name = manifest["mcp"]["serverName"]
    mcp = config.setdefault("mcp", {})
    if not isinstance(mcp, dict):
        raise ValueError("mcp 字段不是对象，无法安全修改")
    servers = mcp.setdefault("servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp.servers 字段不是对象，无法安全修改")
    existing = servers.get(server_name)
    if existing is not None and not is_our_server(existing) and not force:
        raise ValueError(
            f"mcp.servers 中已存在同名服务器 {server_name!r} 且不是本插件。请先用 --force 或手动处理。"
        )
    servers[server_name] = build_server_entry(manifest)
    skills = config.setdefault("skills", [])
    if not isinstance(skills, list):
        raise ValueError("skills 字段不是数组，无法安全修改")
    path = str(skill_root(manifest))
    if path not in skills:
        skills.append(path)
    return config


def apply_uninstall(config, manifest, force=False):
    server_name = manifest["mcp"]["serverName"]
    servers = config.get("mcp", {}).get("servers") if isinstance(config.get("mcp"), dict) else None
    if isinstance(servers, dict) and server_name in servers:
        if force or is_our_server(servers[server_name]):
            del servers[server_name]
    skills = config.get("skills")
    if isinstance(skills, list):
        path = str(skill_root(manifest))
        removed = [item for item in skills if item == path or (isinstance(item, str) and item.startswith(str(PLUGIN_ROOT)) and "skills" in Path(item).parts)]
        if removed:
            config["skills"] = [item for item in skills if item not in removed]
    return config


def atomic_write(path, config):
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".mergehub.bak")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    text = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".opencode-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        if path.exists():
            os.chmod(tmp_name, path.stat().st_mode & 0o777)
        else:
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def verify_server(manifest):
    mcp = manifest["mcp"]
    root = str(PLUGIN_ROOT)
    command = [str(arg).replace("${PLUGIN_ROOT}", root) for arg in mcp["command"]]
    cwd = str(mcp.get("cwd") or "${PLUGIN_ROOT}").replace("${PLUGIN_ROOT}", root)
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    payload = "\n".join(json.dumps(message) for message in messages) + "\n"
    try:
        with tempfile.TemporaryDirectory(prefix="mergehub-friday-check-") as scratch:
            env = os.environ.copy()
            env["MERGEHUB_REQUIREMENT_WORKFLOW_DIR"] = scratch
            result = subprocess.run(
                command, cwd=cwd, input=payload, encoding="utf-8", capture_output=True, timeout=15, env=env
            )
    except Exception as exception:
        return False, f"启动失败：{exception}"
    if result.returncode != 0:
        return False, f"退出码 {result.returncode}：{result.stderr.strip()}"
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    try:
        responses = [json.loads(line) for line in lines]
    except Exception:
        return False, "MCP 返回内容不是合法 JSON-RPC。"
    tools = None
    for response in responses:
        if response.get("id") == 2 and isinstance(response.get("result"), dict):
            tools = response["result"].get("tools")
    if not isinstance(tools, list) or not tools:
        return False, "MCP 服务器未返回工具列表。"
    return True, f"{len(tools)} 个 MCP 工具可用。"


def main():
    parser = argparse.ArgumentParser(description="安装/卸载 MergeHub Friday 插件到当前 Friday 配置。")
    parser.add_argument("--config", help="Friday 的 native/config/opencode.json 路径。")
    parser.add_argument("--dry-run", action="store_true", help="只显示将要写入的内容，不修改配置。")
    parser.add_argument("--uninstall", action="store_true", help="从 Friday 配置中移除本插件。")
    parser.add_argument("--force", action="store_true", help="遇到同名服务器或强制清理时覆盖。")
    parser.add_argument("--skip-verify", action="store_true", help="跳过 MCP 工具列表自检。")
    args = parser.parse_args()

    manifest = load_manifest()
    config_path = discover_config(args.config)
    config = read_config(config_path)
    if args.uninstall:
        updated = apply_uninstall(config, manifest, force=args.force)
        action = "卸载"
    else:
        if not args.skip_verify:
            ok, detail = verify_server(manifest)
            print(f"MCP 自检：{'通过' if ok else '失败'}，{detail}")
            if not ok:
                return 1
        try:
            updated = apply_install(config, manifest, force=args.force)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        action = "安装"
    if args.dry_run:
        print(f"目标配置：{config_path}")
        print(json.dumps(updated, ensure_ascii=False, indent=2))
        return 0
    atomic_write(config_path, updated)
    print(f"已{action} MergeHub Friday 插件：{config_path}")
    print(f"技能目录：{skill_root(manifest)}")
    print(f"MCP 服务器：{manifest['mcp']['serverName']}")
    if not args.uninstall:
        print("Friday 会自动重载配置；如当前会话未出现工具，请新建会话或重启 Friday。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
