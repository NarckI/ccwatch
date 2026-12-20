import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import ccwatch as watch


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {"HOME": temp.name, "PATH": temp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(watch.SOURCE.update, watch.SOURCE.copy())
        config = patch.object(watch, "load_config", return_value={})
        config.start()
        self.addCleanup(config.stop)

    def write(self, name, payload):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload) + "\n")
        return path

    def log(self, directory, source="claude"):
        record = {"timestamp": datetime.now(timezone.utc).isoformat()}
        if source == "claude":
            record["usage"] = {"input_tokens": 7}
        else:
            record["payload"] = {"type": "token_count",
                                 "info": {"total_token_usage": {"input_tokens": 7}}}
        return self.write(directory + "/log.jsonl", record)

    def launch(self, *args):
        result = subprocess.run([sys.executable, watch.__file__, "--once", *args],
                                capture_output=True, check=True, text=True)
        self.assertEqual(result.stderr, "")
        return result.stdout

    def test_empty_home(self):
        self.assertEqual(self.launch().strip(),
                         "No data found yet for Claude Code, Codex, GitHub Copilot, Antigravity.")
        self.assertEqual(self.launch("--codex").strip(), "No data found yet for Codex.")

    def test_merge_env_defaults_and_xdg(self):
        for key in ("CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
            os.environ[key] = str(self.home / key)
        for root in (".claude", ".config/claude", ".local/share/claude", ".local/state/claude",
                     "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME/claude", "XDG_DATA_HOME/claude",
                     "XDG_STATE_HOME/claude"):
            self.log(root + "/projects")
        self.write(".claude/.credentials.json", {"claudeAiOauth": {"subscriptionType": "pro"}})
        usage = watch.make_usage("claude")
        usage.reload()
        self.assertEqual(len(usage.entries), 8)
        self.assertEqual(watch.subscription(usage), "Pro")
        self.assertIn("tokens 56/", self.launch("--claude"))
        self.assertIn("tokens 7/", self.launch("--claude", "--data", str(self.home / ".claude/projects")))

    def test_codex_sandboxes_and_aliases(self):
        os.environ["CODEX_HOME"] = str(self.home / "other")
        for root in (".codex", "other", ".var/app/example/.codex", ".var/app/example/config/codex",
                     "snap/tool/current/.codex", "Library/Application Support/Codex"):
            self.log(root + "/sessions", "codex")
        alias = self.home / ".config/codex"
        alias.parent.mkdir()
        alias.symlink_to(self.home / ".codex")
        (alias / "sessions/link.jsonl").symlink_to(self.home / "other/sessions/log.jsonl")
        usage = watch.make_usage("codex")
        usage.reload()
        usage.reload()
        self.assertEqual(len(usage.roots), 6)
        self.assertEqual(len(usage.entries), 6)
        self.assertEqual(len(usage.offsets), 6)

    def test_editors_and_late_files(self):
        usage = watch.make_usage("claude")
        for path in (".config/Code/User/globalStorage/anthropic.claude-code/projects",
                     ".config/Code - Insiders/User/workspaceStorage/id/anthropic.claude-code/logs",
                     "Library/Application Support/Cursor/User/globalStorage/anthropic.claude-code",
                     ".var/app/id/config/VSCodium/User/profiles/id/globalStorage/anthropic.claude-code"):
            self.log(path)
        self.log(".config/Code/User/globalStorage/unrelated")
        self.log(".config/Code/User/globalStorage/openai.chatgpt/sessions", "codex")
        usage.next_scan = 0
        usage.reload()
        self.assertEqual(len(usage.entries), 4)
        self.assertIn("tokens 7/", self.launch("--codex"))

    def test_copilot_registries_and_antigravity_plan(self):
        os.environ["COPILOT_HOME"] = str(self.home / "custom")
        for root in ("custom", ".copilot", ".config/Code/User/globalStorage/github.copilot-chat"):
            self.write(root + "/open-sessions-state.json", {"same": {}})
            self.write(root + f"/session-state/same/inuse.{os.getpid()}.lock", {})
        self.write(".copilot/config.json", {"plan": "Pro"})
        usage = watch.make_usage("copilot")
        usage.reload()
        self.assertEqual(len(usage.sessions), 3)
        self.assertEqual(usage.plan, "Pro")
        self.write("snap/agy/current/.gemini/antigravity-cli/config.json", {"tier": "Plus"})
        self.assertEqual(watch.make_usage("antigravity").plan, "Plus")

    def test_newest_capture_and_explicit_override(self):
        now = datetime.now(timezone.utc).timestamp()
        for prefix, percent in (("", 10), ("snap/tool/current/", 30)):
            path = self.write(prefix + ".claude-monitor/statusline/latest.json",
                              {"rate_limits": {"five_hour": {"used_percentage": percent,
                                                             "resets_at": now + 1800}}})
            os.utime(path, (now - 50 + percent,) * 2)
        self.assertIn("5h limit 30%", self.launch("--claude"))
        self.assertIn("No data found", self.launch("--claude", "--data", str(self.home / "empty")))

    def test_empty_and_broken_paths(self):
        (self.home / ".claude/projects").mkdir(parents=True)
        (self.home / ".codex").symlink_to(self.home / ".codex")
        self.assertIn("Claude Code, Codex", self.launch("--both"))

    def test_archives_and_extension_host(self):
        self.log(".codex/archived_sessions", "codex")
        self.log(".config/Code/logs/today/window1/exthost/openai.codex", "codex")
        self.log(".config/Code/logs/today/window1/exthost/unrelated", "codex")
        self.assertIn("tokens 14/", self.launch("--codex"))
