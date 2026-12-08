"""Unit tests for LongMem installer and uninstaller."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from longmem.installer import (
    check_global_status,
    check_project_status,
    detect_clients,
    init_global,
    init_project,
    uninstall_global,
    uninstall_project,
)


class TestInstaller(unittest.TestCase):
    def setUp(self):
        self.temp_home = tempfile.TemporaryDirectory()
        self.home = Path(self.temp_home.name).resolve()

    def tearDown(self):
        self.temp_home.cleanup()

    def test_global_install_preserves_existing_hooks_and_rules(self):
        # Pre-seed existing configurations
        claude_dir = self.home / ".claude"
        claude_dir.mkdir(parents=True)
        existing_claude_settings = {
            "permissions": {"defaultMode": "auto"},
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {"type": "command", "command": "python3 /some/other/hook.py"}
                        ]
                    }
                ]
            },
        }
        (claude_dir / "settings.json").write_text(json.dumps(existing_claude_settings), encoding="utf-8")
        (claude_dir / "CLAUDE.md").write_text("# Existing user guidelines\n\n- Think carefully\n", encoding="utf-8")

        codex_dir = self.home / ".codex"
        codex_dir.mkdir(parents=True)
        existing_codex_hooks = {
            "hooks": {
                "UserPromptSubmit": [
                    {
                        "hooks": [
                            {"type": "command", "command": "echo existing"}
                        ]
                    }
                ]
            }
        }
        (codex_dir / "hooks.json").write_text(json.dumps(existing_codex_hooks), encoding="utf-8")
        (codex_dir / "AGENTS.md").write_text("# Existing codex rules\n", encoding="utf-8")

        # Run global init
        manifest = init_global(clients=["claude-code", "codex"], home=self.home)
        self.assertEqual(manifest["scope"], "global")
        self.assertIn("claude-code", manifest["clients"])
        self.assertIn("codex", manifest["clients"])

        # Verify global runtime
        runtime_path = self.home / ".longmem" / "runtime.py"
        self.assertTrue(runtime_path.exists())

        # Verify skills
        self.assertTrue((self.home / ".claude" / "skills" / "longmem" / "SKILL.md").exists())
        self.assertTrue((self.home / ".agents" / "skills" / "longmem" / "SKILL.md").exists())

        # Verify claude settings kept the other hook and added longmem
        updated_claude = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(updated_claude["permissions"]["defaultMode"], "auto")
        session_start_groups = updated_claude["hooks"]["SessionStart"]
        self.assertEqual(len(session_start_groups), 2, "existing hook plus longmem hook")
        self.assertEqual(session_start_groups[0]["hooks"][0]["command"], "python3 /some/other/hook.py")
        self.assertIn("longmem/runtime.py", session_start_groups[1]["hooks"][0]["args"][0])

        # Verify CLAUDE.md kept existing rules and appended longmem
        claude_md = (claude_dir / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# Existing user guidelines", claude_md)
        self.assertIn("<!-- longmem:start -->", claude_md)

        # Verify codex AGENTS.md
        agents_md = (codex_dir / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("# Existing codex rules", agents_md)
        self.assertIn("<!-- longmem:start -->", agents_md)

        # Check status
        status = check_global_status(home=self.home)
        self.assertTrue(status["installed"])
        self.assertTrue(status["claude_code"]["installed"])
        self.assertTrue(status["codex"]["installed"])

        # Re-running init should be idempotent
        init_global(clients=["claude-code", "codex"], home=self.home)
        updated_claude_2 = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(updated_claude_2["hooks"]["SessionStart"]), 2, "must not duplicate hooks")

        # Uninstall global
        uninstall_global(home=self.home, purge=False)
        claude_after_un = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(claude_after_un["hooks"]["SessionStart"]), 1, "longmem hook removed, other preserved")
        self.assertEqual(claude_after_un["hooks"]["SessionStart"][0]["hooks"][0]["command"], "python3 /some/other/hook.py")

        claude_md_after = (claude_dir / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("# Existing user guidelines", claude_md_after)
        self.assertNotIn("longmem:start", claude_md_after)

    def test_project_init_and_uninstall(self):
        project = self.home / "my-project"
        project.mkdir()

        init_project(project, clients=["claude-code"])
        status = check_project_status(project)
        self.assertTrue(status["installed"])
        self.assertTrue(status["gitignore_exists"])
        self.assertTrue(status["log_exists"])

        gitignore_content = (project / ".longmem" / ".gitignore").read_text(encoding="utf-8")
        self.assertEqual(gitignore_content, "*\n")

        uninstall_project(project, purge=False)
        # Log should be preserved
        self.assertTrue((project / ".longmem" / "log.jsonl").exists())

        uninstall_project(project, purge=True)
        # With purge, .longmem is removed
        self.assertFalse((project / ".longmem").exists())

    def test_detect_clients_agy(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        with patch("longmem.installer.shutil.which", return_value=None):
            detected = detect_clients(self.home)
        self.assertEqual(detected, ["agy"])

    def test_global_agy_install_preserves_existing_hooks_and_rules(self):
        gemini_dir = self.home / ".gemini"
        config_dir = gemini_dir / "config"
        config_dir.mkdir(parents=True)
        existing_hooks = {
            "herdr": {
                "PreInvocation": [
                    {"type": "command", "command": "bash /tmp/herdr.sh session", "timeout": 10}
                ]
            }
        }
        (config_dir / "hooks.json").write_text(json.dumps(existing_hooks), encoding="utf-8")
        (gemini_dir / "GEMINI.md").write_text("# Existing gemini rules\n", encoding="utf-8")

        manifest = init_global(clients=["agy"], home=self.home)
        self.assertEqual(manifest["clients"], ["agy"])
        self.assertTrue((config_dir / "skills" / "longmem" / "SKILL.md").exists())

        updated_hooks = json.loads((config_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("herdr", updated_hooks)
        self.assertIn("longmem", updated_hooks)
        longmem_entry = updated_hooks["longmem"]
        self.assertNotIn("PreToolUse", longmem_entry)
        for ev in ("SessionStart", "PreInvocation", "Stop"):
            self.assertEqual(len(longmem_entry[ev]), 1)
            self.assertEqual(longmem_entry[ev][0]["type"], "command")
            self.assertIn("--hook agy", longmem_entry[ev][0]["command"])
        self.assertEqual(longmem_entry["PostToolUse"][0]["matcher"], "*")
        self.assertIn("--hook agy", longmem_entry["PostToolUse"][0]["hooks"][0]["command"])

        gemini_md = (gemini_dir / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("# Existing gemini rules", gemini_md)
        self.assertIn("<!-- longmem:start -->", gemini_md)

        status = check_global_status(home=self.home)
        self.assertTrue(status["installed"])
        self.assertTrue(status["skills"]["agy"])
        self.assertTrue(status["agy"]["installed"])
        self.assertTrue(status["agy"]["has_gemini_md"])

        # Re-running init should be idempotent
        init_global(clients=["agy"], home=self.home)
        updated_hooks_2 = json.loads((config_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(set(updated_hooks_2.keys()), {"herdr", "longmem"})

        # Uninstall should preserve non-longmem hooks and rules
        uninstall_global(home=self.home, purge=False)
        hooks_after = json.loads((config_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(list(hooks_after.keys()), ["herdr"])
        gemini_after = (gemini_dir / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("# Existing gemini rules", gemini_after)
        self.assertNotIn("longmem:start", gemini_after)
        self.assertFalse((config_dir / "skills" / "longmem").exists())

    def test_project_agy_init_and_uninstall(self):
        project = self.home / "agy-project"
        agents_dir = project / ".agents"
        agents_dir.mkdir(parents=True)
        existing_hooks = {
            "custom": {
                "Stop": [{"type": "command", "command": "echo done"}]
            }
        }
        (agents_dir / "hooks.json").write_text(json.dumps(existing_hooks), encoding="utf-8")

        manifest = init_project(project, clients=["agy"])
        self.assertEqual(manifest["clients"], ["agy"])

        hooks_data = json.loads((agents_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("custom", hooks_data)
        self.assertIn("longmem", hooks_data)
        self.assertIn("../.longmem/runtime.py", hooks_data["longmem"]["SessionStart"][0]["command"])

        gemini_md = (project / "GEMINI.md").read_text(encoding="utf-8")
        self.assertIn("<!-- longmem:start -->", gemini_md)

        status = check_project_status(project)
        self.assertTrue(status["installed"])
        self.assertTrue(status["agy"]["installed"])
        self.assertTrue(status["agy"]["has_gemini_md"])

        uninstall_project(project, purge=False)
        hooks_after = json.loads((agents_dir / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(list(hooks_after.keys()), ["custom"])
        self.assertFalse((project / "GEMINI.md").exists())
        self.assertTrue((project / ".longmem" / "log.jsonl").exists())

        uninstall_project(project, purge=True)
        self.assertFalse((project / ".longmem").exists())


if __name__ == "__main__":
    unittest.main()
