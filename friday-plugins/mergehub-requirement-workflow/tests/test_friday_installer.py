import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mergehub_friday_installer", ROOT / "scripts" / "install_friday.py")
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


class FridayInstallerTests(unittest.TestCase):
    def setUp(self):
        self.manifest = installer.load_manifest()

    def test_manifest_declares_friday_local_mcp_and_skill(self):
        self.assertEqual(self.manifest["name"], "mergehub-requirement-workflow")
        self.assertEqual(self.manifest["mcp"]["serverName"], "mergehub")
        self.assertEqual(self.manifest["mcp"]["protocol"], "legacy")
        self.assertFalse(self.manifest["mcp"]["codemode"])
        self.assertTrue((installer.skill_root(self.manifest) / "requirement-workflow" / "SKILL.md").is_file())

    def test_install_merges_without_touching_unrelated_config(self):
        config = {
            "mcp": {"servers": {"friday_dingtalk": {"type": "remote", "url": "http://example.invalid"}}},
            "skills": ["/existing/skills"],
            "permissions": [{"action": "browser", "resource": "*", "effect": "ask"}],
        }
        updated = installer.apply_install(config, self.manifest)
        self.assertEqual(updated["mcp"]["servers"]["friday_dingtalk"]["url"], "http://example.invalid")
        server = updated["mcp"]["servers"]["mergehub"]
        self.assertEqual(server["type"], "local")
        self.assertEqual(server["protocol"], "legacy")
        self.assertFalse(server["codemode"])
        self.assertEqual(server["cwd"], str(ROOT))
        self.assertEqual(server["command"], ["python3", str(ROOT / "scripts" / "mcp_server.py")])
        self.assertIn(str(ROOT / "skills"), updated["skills"])
        self.assertIn("/existing/skills", updated["skills"])
        self.assertEqual(updated["permissions"], [{"action": "browser", "resource": "*", "effect": "ask"}])

    def test_install_is_idempotent_and_uninstall_keeps_other_servers(self):
        config = {"skills": ["/existing/skills"]}
        updated = installer.apply_install(config, self.manifest)
        again = installer.apply_install(json.loads(json.dumps(updated)), self.manifest)
        self.assertEqual(again["skills"], updated["skills"])
        removed = installer.apply_uninstall(json.loads(json.dumps(again)), self.manifest)
        self.assertNotIn("mergehub", removed["mcp"]["servers"])
        self.assertEqual(removed["skills"], ["/existing/skills"])

    def test_install_refuses_to_overwrite_foreign_server(self):
        config = {"mcp": {"servers": {"mergehub": {"type": "local", "command": ["other"]}}}}
        with self.assertRaisesRegex(ValueError, "同名服务器"):
            installer.apply_install(config, self.manifest)
        forced = installer.apply_install(config, self.manifest, force=True)
        self.assertEqual(forced["mcp"]["servers"]["mergehub"]["command"][0], "python3")

    def test_atomic_write_preserves_other_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "opencode.json"
            original = {"mcp": {"servers": {"keep": {"type": "remote", "url": "http://example.invalid"}}}}
            path.write_text(json.dumps(original), encoding="utf-8")
            updated = installer.apply_install(dict(original), self.manifest)
            installer.atomic_write(path, updated)
            written = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("keep", written["mcp"]["servers"])
            self.assertIn("mergehub", written["mcp"]["servers"])
            self.assertTrue(path.with_name(path.name + ".mergehub.bak").exists())

    def test_verify_server_lists_tools(self):
        ok, detail = installer.verify_server(self.manifest)
        self.assertTrue(ok, detail)
        self.assertIn("MCP 工具", detail)


if __name__ == "__main__":
    unittest.main()
