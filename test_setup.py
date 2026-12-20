import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ccwatch as watch


class SetupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ccwatch user's ")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.env = dict(HOME=temp.name, PATH=f"{temp.name}:/usr/bin:/bin",
                        CLAUDE_CONFIG_DIR=str(self.home / "custom claude"),
                        XDG_CONFIG_HOME=str(self.home / "xdg"),
                        CODEX_HOME=str(self.home / "codex"), COPILOT_HOME=str(self.home / "gh"))
        self.settings = self.home / "custom claude/settings.json"
        self.config = self.home / "xdg/ccwatch/config.json"
        self.latest = self.home / ".claude-monitor/statusline/latest.json"
        self.claude = self.home / "claude"
        self.claude.symlink_to("/bin/false")

    def launch(self, *args):
        return subprocess.run([sys.executable, watch.__file__, "--once", "--claude", *args],
                              env=self.env, capture_output=True, check=True)

    def invoke(self, data):
        cmd = json.loads(self.settings.read_bytes())["statusLine"]["command"]
        return subprocess.check_output(cmd, shell=True, env=self.env, input=data, cwd=self.home)

    def test_fresh_install_capture_and_remove(self):
        result = self.launch()
        self.assertIn(b"No data found yet for Claude Code", result.stdout)
        self.assertIn(b"installed", result.stderr)
        self.assertEqual(self.launch().stderr, b"")
        data = b'{"rate_limits":{"five_hour":{"used_percentage":15}},"other":"private"}'
        self.assertTrue(self.invoke(data).strip())
        self.assertEqual(json.loads(self.latest.read_bytes()), {"rate_limits": json.loads(data)["rate_limits"]})
        self.assertEqual(self.latest.stat().st_mode & 0o077, 0)
        self.invoke(b"invalid")
        self.assertTrue(self.latest.exists())
        self.launch("--remove-hook")
        self.launch()
        self.assertEqual(json.loads(self.settings.read_bytes()), {})
        self.assertFalse(json.loads(self.config.read_bytes())["auto_hook"])

    def test_wrapped_command(self):
        self.settings.parent.mkdir()
        doc = {"theme": "dark", "statusLine": {"type": "command", "padding": 3,
               "command": """printf '%s' "it's mine"; cat"""}}
        original = json.dumps(doc).encode()
        self.settings.write_bytes(original)
        self.launch()
        backup, = self.settings.parent.glob("*.bak")
        self.assertEqual(backup.read_bytes(), original)
        changed = json.loads(self.settings.read_bytes())
        self.assertEqual(changed["statusLine"]["padding"], 3)
        self.assertEqual(self.launch().stderr, b"")
        raw = b' {"rate_limits":{"seven_day":{}}}\n\n'
        self.assertEqual(self.invoke(raw), b"it's mine" + raw)
        self.assertTrue(self.latest.exists())
        self.latest.unlink()
        self.latest.mkdir()
        self.assertEqual(self.invoke(raw), b"it's mine" + raw)
        changed["theme"] = "light"
        self.settings.write_text(json.dumps(changed))
        self.launch("--remove-hook")
        self.assertEqual(json.loads(self.settings.read_bytes()), dict(doc, theme="light"))

    def test_existing_capture_or_invalid_settings(self):
        self.settings.parent.mkdir()
        for original in (b'{"statusLine":{"command":"jq > ~/.claude-monitor/statusline/latest.json"}}',
                         b"{bad", b"[]", b'{"statusLine":{"type":"other"}}'):
            self.settings.write_bytes(original)
            self.launch()
            self.assertEqual(self.settings.read_bytes(), original)
        self.assertFalse(list(self.settings.parent.glob("*.bak")))

    def test_opt_out_and_missing_cli(self):
        self.launch("--no-hook")
        self.launch("--data", str(self.home))
        self.launch("--themes")
        self.assertFalse(self.settings.exists())
        self.claude.unlink()
        self.env["PATH"] = str(self.home)
        self.launch()
        self.assertFalse(self.settings.exists())

    def test_repair_stale_interpreter(self):
        self.launch()
        doc = json.loads(self.settings.read_bytes())
        args = shlex.split(doc["statusLine"]["command"])
        args[0] = "/obsolete/python"
        doc["statusLine"]["command"] = shlex.join(args)
        self.settings.write_text(json.dumps(doc))
        self.launch()
        self.assertTrue(self.invoke(b"{}"))

    def test_paths(self):
        output = subprocess.check_output([sys.executable, "-B", "-c",
            'import ccwatch as w; print(*(w.default_data(s) for s in w.SOURCES[:3]), sep="\\n")'],
            env=self.env, cwd=Path(watch.__file__).parent)
        self.assertEqual(output.decode().splitlines(), [str(self.home / d) for d in
                         ("custom claude/projects", "codex/sessions", "gh/session-state")])

    @patch.object(watch, "load_config", return_value={})
    def test_local_metadata(self, config):
        path = self.home / "config.json"
        path.write_text('{"copilot_plan":"Student"}')
        self.assertEqual(watch.CopilotUsage(self.home / "session-state").plan, "Student")
        path.write_text('{"subscription_tier":{"name":"AI Plus"}}')
        self.assertEqual(watch.AntigravityUsage(self.home).plan, "AI Plus")
        path.write_text('{"groups":[]}')
        self.assertEqual(watch.AntigravityUsage(self.home).plan, "")

    def test_installer(self):
        installer = Path(watch.__file__).with_name("install.sh")
        link = self.home / ".local/bin/ccwatch"
        for visible in (False, True):
            if visible:
                self.env["PATH"] += ":" + str(link.parent)
            result = subprocess.run([installer], capture_output=True, check=True, env=self.env)
            self.assertEqual(b"PATH" in result.stderr, not visible)
            self.assertTrue(link.samefile(watch.__file__))


class QuotaTests(unittest.TestCase):
    @patch.object(watch, "load_config", return_value={})
    def test_plans(self, config):
        copilot = watch.CopilotUsage("x")
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = b'header\r\n\r\n{"result":{"copilotPlan":"Pro","quotaSnapshots":{}}}'
            copilot.poll()
        self.assertEqual(copilot.plan, "Pro")
        agy = watch.AntigravityUsage("x")
        with patch.object(subprocess, "Popen") as popen:
            popen.return_value.communicate.return_value = (b'{"command":{"data":{"plan":"Plus"}}}', b"")
            agy.poll()
        self.assertEqual(agy.plan, "Plus")
        config.return_value = {"antigravity_plan": "Override"}
        agy.update_plan({"tier": "Free"})
        self.assertEqual(agy.plan, "Override")

    @patch.object(subprocess, "check_output", return_value=b"1 01:23 /bin/agy usage\n2 1-03:04:05 agy -p test")
    def test_ps(self, ps):
        self.assertEqual(list(watch.AntigravityUsage("x").running_ps()), [2])
