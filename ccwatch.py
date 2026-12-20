#!/usr/bin/env python3
"""ccwatch: a quiet terminal monitor for Claude Code, Codex, GitHub Copilot CLI and Antigravity CLI usage.

Reads the Claude Code logs in ~/.claude/projects (or the Codex session logs in
~/.codex/sessions with --codex), groups usage into 5-hour
session windows (same rules as claude-monitor) and shows the time left until
the window resets as a big digital clock. No emojis, no icons.
"""

import argparse
import curses
import json
import math
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

SESSION = timedelta(hours=5)
HISTORY = timedelta(days=8)          # how far back to read (for the P90 limits)
RELOAD_EVERY = 10                     # seconds between log re-reads
LIVE_EVERY = 60                       # seconds between live Codex rate-limit polls

# $ per million tokens: (input, output, cache read). First matching prefix wins,
# so list specific models before the family fallbacks. Cache writes cost
# 1.25x input (5-minute cache) or 2x input (1-hour cache).
# Source: Anthropic model price table (cached 2026-11-03).
PRICES = [
    ("claude-fable-5-2", (8.0, 40.0, 0.20)),
    ("claude-mythos-5-2", (8.0, 40.0, 0.20)),
    ("claude-fable-5", (10.0, 50.0, 1.0)),
    ("claude-opus-5-5", (4.0, 20.0, 0.20)),
    ("claude-opus-5", (5.0, 25.0, 0.5)),
    ("claude-opus-4-8", (5.0, 25.0, 0.5)),
    ("claude-opus-4-7", (5.0, 25.0, 0.5)),
    ("claude-opus-4-6", (5.0, 25.0, 0.5)),
    ("claude-opus-4-5", (5.0, 25.0, 0.5)),
    ("claude-opus-4", (15.0, 75.0, 1.5)),       # 4.0 / 4.1
    ("claude-3-opus", (15.0, 75.0, 1.5)),
    ("claude-sonnet-5-5", (2.0, 10.0, 0.10)),
    ("claude-sonnet-5", (2.0, 10.0, 0.2)),
    ("claude-haiku-5-5", (0.10, 0.50, 0.01)),
    ("claude-haiku-4-5", (1.0, 5.0, 0.1)),
    ("claude-3-5-haiku", (0.8, 4.0, 0.08)),
    ("claude-3-haiku", (0.25, 1.25, 0.03)),
    # family fallbacks for anything newer or unlisted
    ("fable", (8.0, 40.0, 0.20)),
    ("opus", (4.0, 20.0, 0.20)),
    ("sonnet", (3.0, 15.0, 0.3)),
    ("haiku", (0.10, 0.50, 0.01)),
]

# Fixed plan limits per 5-hour window: tokens (input+output), cost, messages.
PLANS = {
    "pro":   (19_000, 18.0, 250),
    "max5":  (88_000, 35.0, 1_000),
    "max20": (220_000, 140.0, 2_000),
}
COMMON_TOKEN_LIMITS = (19_000, 88_000, 220_000, 880_000)
HIT_THRESHOLD = 0.95
CUSTOM_FALLBACK = (19_000, 100.0, 250)

OFFICIAL_FILE = Path.home() / ".claude-monitor" / "statusline" / "latest.json"
OFFICIAL_TTL = 600                     # older than this: still used, but shown with its age

CONFIG_ROOT = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config").expanduser()
CONFIG_FILE = CONFIG_ROOT / "ccwatch" / "config.json"
LEGACY_CONFIG = Path.home() / ".config" / "ccwatch" / "config.json"

SOURCES = ("claude", "codex", "copilot", "antigravity")
GROUPS = {"both": ("claude", "codex"), "all": SOURCES}
MODES = SOURCES + ("all", "both")
# Window presets per panel (cols, rows); panels sit side by side, so the
# width scales with the number shown. Small: ring, % and time left. Medium:
# adds header, timeline and 5h/7d rows. Large: big clock, models and burn rate.
WINDOW_SIZES = ((33, 9), (37, 16), (49, 30))
KEYS_LONG = "q quit  r reload  t 12/24h  c colours  f focus  s source  b gauge  p layout  +/- size  a auto"
KEYS_SHORT = "q r t c f s b p +- a"
# Which tool is being watched; for codex, the Usage object that holds the
# latest official rate limits seen in its session logs.
SOURCE = {"name": "claude", "usage": None}


def cli_path(name):
    return shutil.which(name) or shutil.which(name, path=str(Path.home() / ".local/bin"))


# Each location is a tool home. Only descend into tool-specific log trees.
TOOL_DIRS = {
    "claude": ("claude", "Claude", "claude-code", "Claude Code"),
    "codex": ("codex", "Codex", "OpenAI/Codex"),
    "copilot": ("copilot", "github-copilot", "GitHub Copilot"),
    "antigravity": ("gemini/antigravity-cli", "antigravity-cli", "antigravity", "Antigravity"),
}
LOG_DIR = {"claude": "projects", "codex": "sessions", "copilot": "session-state", "antigravity": ""}
EXTENSIONS = {
    "claude": ("anthropic.claude-code",),
    "codex": ("openai.chatgpt", "openai.codex"),
    "copilot": ("github.copilot", "github.copilot-chat", "GitHub.copilot", "GitHub.copilot-chat"),
    "antigravity": ("google.antigravity",),
}


def default_data(source):
    variable = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME",
                "copilot": "COPILOT_HOME", "antigravity": "ANTIGRAVITY_HOME"}[source]
    directory = Path(os.getenv(variable) or Path.home() / ("." + TOOL_DIRS[source][0]))
    return str(directory.expanduser() / LOG_DIR[source])


def matches(directory, pattern):
    try:
        yield from directory.glob(pattern)
    except OSError:
        return


def is_directory(path):
    try:
        return path.is_dir()
    except OSError:
        return False


def storage_bases(home):
    for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        if os.getenv(key):
            yield Path(os.environ[key]).expanduser()
    for base in (home, *matches(home, ".var/app/*"), *matches(home, "snap/*/current"),
                 *matches(home, "snap/*/common")):
        yield base
        for suffix in (".config", ".local/share", ".local/state", "Library/Application Support"):
            yield base / suffix
        if base.parent == home / ".var/app":
            for suffix in ("config", "data", "state", "data/state"):
                yield base / suffix


def editor_locations(base, source):
    for editor in ("Code", "Code - Insiders", "Cursor", "VSCodium"):
        app = base / editor
        if not is_directory(app):
            continue
        user = app / "User"
        for storage in (user / "globalStorage", *matches(user, "profiles/*/globalStorage"),
                        *matches(user, "workspaceStorage/*"), *matches(app, "logs/*/window*/exthost")):
            for identifier in EXTENSIONS[source]:
                extension = storage / identifier
                if is_directory(extension):
                    yield extension


def tool_locations(source):
    home = Path.home()
    default = Path(default_data(source))
    yield default.parent if LOG_DIR[source] else default
    for base in dict.fromkeys(storage_bases(home)):
        if not is_directory(base):
            continue
        yield base / ("." + TOOL_DIRS[source][0])
        if source == "antigravity":
            yield base / ".antigravity"
            yield base / ".gemini/antigravity"
        if base != home:
            for name in TOOL_DIRS[source]:
                yield base / name
        for extension in editor_locations(base, source):
            yield extension
            yield extension / ("." + TOOL_DIRS[source][0])
            yield extension / TOOL_DIRS[source][0]


def candidates(source):
    for directory in dict.fromkeys(tool_locations(source)):
        if not is_directory(directory):
            continue
        yield directory / LOG_DIR[source]
        if source == "codex":
            yield directory / "archived_sessions"
        if directory.name in EXTENSIONS[source] and source in ("claude", "codex"):
            # Some extensions store JSONL directly or under logs/.
            yield directory


def discover_data(source):
    # Keep the original spelling for sibling credentials and session registries.
    roots = {}
    for path in candidates(source):
        try:
            if (path.is_dir()
                    or source == "copilot" and (path.parent / "config.json").is_file()
                    or source == "claude" and (path.parent / ".credentials.json").is_file()):
                roots.setdefault(path.resolve(), path)
        except (OSError, RuntimeError):
            continue
    return tuple(roots.values())


class DataLocations:
    def __init__(self, root):
        self.automatic = root is None
        self.root = Path(root).expanduser() if root is not None else Path(default_data(self.provider))
        self.roots = ()
        self.next_scan = 0
        self.refresh_roots()

    def refresh_roots(self):
        if not self.automatic:
            self.roots = (self.root,)
        elif time.monotonic() >= self.next_scan:
            self.roots = discover_data(self.provider)
            self.next_scan = time.monotonic() + 15


# Colour themes: accent (header, timeline), clock, ok, warn, bad.
# Each colour is (256-colour number, 8-colour fallback); None = terminal default.
C = curses
THEMES = {
    "default": ((51, C.COLOR_CYAN), (None, None), (77, C.COLOR_GREEN), (220, C.COLOR_YELLOW), (203, C.COLOR_RED)),
    "mono":    ((None, None), (None, None), (None, None), (250, C.COLOR_WHITE), (None, None)),
    "amber":   ((214, C.COLOR_YELLOW), (214, C.COLOR_YELLOW), (178, C.COLOR_YELLOW), (208, C.COLOR_YELLOW), (196, C.COLOR_RED)),
    "green":   ((40, C.COLOR_GREEN), (46, C.COLOR_GREEN), (34, C.COLOR_GREEN), (148, C.COLOR_YELLOW), (160, C.COLOR_RED)),
    "ocean":   ((39, C.COLOR_BLUE), (117, C.COLOR_CYAN), (43, C.COLOR_CYAN), (221, C.COLOR_YELLOW), (204, C.COLOR_RED)),
    "nord":    ((110, C.COLOR_BLUE), (153, C.COLOR_WHITE), (108, C.COLOR_GREEN), (222, C.COLOR_YELLOW), (174, C.COLOR_RED)),
    "dracula": ((141, C.COLOR_MAGENTA), (212, C.COLOR_MAGENTA), (84, C.COLOR_GREEN), (228, C.COLOR_YELLOW), (203, C.COLOR_RED)),
    "sunset":  ((209, C.COLOR_RED), (223, C.COLOR_YELLOW), (180, C.COLOR_YELLOW), (215, C.COLOR_YELLOW), (167, C.COLOR_RED)),
}


def load_config():
    try:
        path = CONFIG_FILE if CONFIG_FILE.exists() else LEGACY_CONFIG
        cfg = json.loads(path.read_text())
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    try:
        atomic_write(CONFIG_FILE.resolve(), (json.dumps(cfg, indent=2) + "\n").encode())
    except OSError:
        pass


def atomic_write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def statusline_hook(previous):
    raw = sys.stdin.buffer.read()
    try:
        limits = json.loads(raw).get("rate_limits")
        if isinstance(limits, dict) and limits:
            atomic_write(OFFICIAL_FILE, json.dumps({"rate_limits": limits}).encode())
    except (ValueError, AttributeError, OSError):
        pass  # A failed capture must never suppress the user's status line.
    if previous:
        shell = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"
        return subprocess.run(previous["command"], shell=True, executable=shell, input=raw).returncode
    print("Claude Code")
    return 0


def manage_hook(remove=False):
    """Keep the original statusLine in the quoted command, scoped to these settings."""
    settings = (Path(default_data("claude")).parent / "settings.json").resolve()
    helper = OFFICIAL_FILE.with_name("ccwatch.py")
    before = settings.read_bytes() if settings.exists() else None
    doc = json.loads(before) if before is not None else {}
    if not isinstance(doc, dict):
        raise ValueError("expected a JSON object")
    old = doc.get("statusLine")
    command = old.get("command") if isinstance(old, dict) else None
    if old is not None and (not isinstance(command, str) or not command.strip()
                            or old.get("type", "command") != "command"):
        return False

    # Only unwrap commands matching our complete generated form.
    previous = old
    owned = False
    if command and "--statusline-hook" in command:
        parts = shlex.split(command)
        if (len(parts) != 5 or parts[1] != "-I" or parts[3] != "--statusline-hook"
                or Path(parts[2]).name != helper.name or shlex.join(parts) != command):
            return False
        previous = json.loads(parts[4])
        owned = True
    if remove:
        if not owned:
            return False
        if previous is None:
            doc.pop("statusLine")
        else:
            doc["statusLine"] = previous
    else:
        if not owned and command and "claude-monitor/statusline" in command:
            return False
        # A private standalone copy survives moving or deleting the checkout.
        source = Path(__file__).read_bytes()
        if not helper.exists() or helper.read_bytes() != source:
            atomic_write(helper, source)
        wrapped = shlex.join([sys.executable, "-I", str(helper), "--statusline-hook",
                              json.dumps(previous, separators=(",", ":"))])
        if command == wrapped:
            return False
        doc["statusLine"] = {**(old or {}), "type": "command", "command": wrapped}

    if before is not None:
        with tempfile.NamedTemporaryFile(dir=settings.parent, prefix="settings.json.ccwatch-",
                                         suffix=".bak", delete=False) as backup:
            backup.write(before)
    if (settings.read_bytes() if settings.exists() else None) != before:
        raise OSError("settings changed during update")
    atomic_write(settings, (json.dumps(doc, indent=2) + "\n").encode())
    return True


# Big digits, 5 rows each.
FONT = {
    "0": ["█████", "█   █", "█   █", "█   █", "█████"],
    "1": ["   █ ", "  ██ ", "   █ ", "   █ ", "  ███"],
    "2": ["█████", "    █", "█████", "█    ", "█████"],
    "3": ["█████", "    █", " ████", "    █", "█████"],
    "4": ["█   █", "█   █", "█████", "    █", "    █"],
    "5": ["█████", "█    ", "█████", "    █", "█████"],
    "6": ["█████", "█    ", "█████", "█   █", "█████"],
    "7": ["█████", "    █", "   █ ", "  █  ", "  █  "],
    "8": ["█████", "█   █", "█████", "█   █", "█████"],
    "d": ["    █", "    █", "█████", "█   █", "█████"],
    "9": ["█████", "█   █", "█████", "    █", "█████"],
    ":": ["   ", " █ ", "   ", " █ ", "   "],
    " ": ["  ", "  ", "  ", "  ", "  "],
}


# ---------------------------------------------------------------- data

def model_family(model):
    m = (model or "").lower()
    for fam in ("fable", "opus", "sonnet", "haiku"):
        if fam in m:
            return fam
    return m or "other"          # e.g. Codex models: show the model name


def price_for(model):
    m = (model or "").lower()
    for key, p in PRICES:
        if m.startswith(key) or (key in ("fable", "opus", "sonnet", "haiku") and key in m):
            return p
    return None      # not a Claude model: don't guess


def entry_cost(e):
    p = price_for(e["model"])
    if not p:
        return 0.0
    inp, out, read = p
    write = e["cw1h"] * inp * 2 + (e["cw"] - e["cw1h"]) * inp * 1.25
    return (e["in"] * inp + e["out"] * out + write + e["cr"] * read) / 1e6


def parse_ts(s):
    try:
        stamp = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return None


class Usage(DataLocations):
    """Incrementally reads the JSONL logs and keeps deduplicated entries."""

    provider = "claude"

    def __init__(self, root):
        super().__init__(root)
        self.capture = None
        self.offsets = {}        # file -> bytes already read
        self.entries = []
        self.seen = set()

    def found(self):
        return bool(self.offsets or self.entries or getattr(self, "rl", None)
                    or (self.provider == "claude" and self.automatic and self.capture))

    def latest_capture(self):
        # Hook installation still targets only the current CLI configuration.
        latest, modified = None, -1
        for base in storage_bases(Path.home()):
            for folder in (".claude-monitor", "claude-monitor"):
                path = base / folder / "statusline/latest.json"
                try:
                    stamp = path.stat().st_mtime_ns
                    if stamp > modified and path.is_file():
                        latest, modified = path, stamp
                except OSError:
                    continue
        return latest

    def log_files(self):
        seen = set()
        for root in self.roots:
            for path in matches(root, "**/*.jsonl"):
                try:
                    path = path.resolve()
                    if path not in seen and path.is_file():
                        seen.add(path)
                        yield path
                except (OSError, RuntimeError):
                    continue

    def reload(self):
        self.refresh_roots()
        if self.automatic and self.provider == "claude":
            self.capture = self.latest_capture()
        cutoff = datetime.now(timezone.utc) - HISTORY
        for f in self.log_files():
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_mtime < cutoff.timestamp():
                continue
            start = self.offsets.get(f, 0)
            if st.st_size < start:     # file was rewritten
                start = 0
            if st.st_size == start:
                continue
            try:
                with open(f, "rb") as fh:
                    fh.seek(start)
                    data = fh.read()
            except OSError:
                continue
            end = data.rfind(b"\n")
            if end < 0:
                continue
            self.offsets[f] = start + end + 1
            for line in data[:end].splitlines():
                try:
                    self._add(line, cutoff, f)
                except (TypeError, AttributeError, ValueError, OverflowError):
                    # Extension storage may contain unrelated JSONL formats.
                    continue
        self.entries = [e for e in self.entries if e["ts"] >= cutoff]
        self.entries.sort(key=lambda e: e["ts"])

    def _add(self, line, cutoff, f=None):
        if b'"usage"' not in line:
            return
        try:
            d = json.loads(line)
            if not isinstance(d, dict):
                return
        except ValueError:
            return
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        u = msg.get("usage") or d.get("usage")
        if not isinstance(u, dict):
            return
        ts = parse_ts(d.get("timestamp"))
        if not ts or ts < cutoff:
            return
        mid, rid = msg.get("id") or d.get("message_id"), d.get("requestId") or d.get("request_id")
        if mid and rid:
            key = f"{mid}:{rid}"
            if key in self.seen:
                return
            self.seen.add(key)
        e = {
            "ts": ts,
            "model": msg.get("model") or d.get("model") or "",
            "in": u.get("input_tokens", 0) or 0,
            "out": u.get("output_tokens", 0) or 0,
            "cw": u.get("cache_creation_input_tokens", 0) or 0,
            "cr": u.get("cache_read_input_tokens", 0) or 0,
        }
        cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        e["cw1h"] = min(e["cw"], cc.get("ephemeral_1h_input_tokens", 0) or 0)
        if e["model"] == "<synthetic>" or not (e["in"] or e["out"] or e["cw"] or e["cr"]):
            return
        e["cost"] = entry_cost(e)
        self.entries.append(e)


def copilot_quota(on_plan=None):
    """Read the CLI's account allowance without opening a chat."""
    msg = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "account.getQuota", "params": {}})
    try:
        result = subprocess.run([cli_path("copilot") or "copilot", "--headless", "--stdio"],
                                input=f"Content-Length: {len(msg)}\r\n\r\n{msg}".encode(),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
        payload = json.loads(result.stdout.split(b"\r\n\r\n", 1)[1])
        if on_plan and isinstance(payload["result"], dict):
            on_plan(payload["result"], payload["result"].get("account"))
        quotas = payload["result"]["quotaSnapshots"]
        for key, label in (("ai_credits", "AI credits"), ("premium_interactions", "premium")):
            q = quotas.get(key)
            if not q or q.get("isUnlimitedEntitlement") or not q.get("hasQuota", True):
                continue
            pct = q.get("remainingPercentage")
            if isinstance(pct, (float, int)) and 0 <= pct <= 100:
                return pct, label
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError, KeyError, TypeError, AttributeError):
        pass
    return None


class CopilotSession:
    """Incremental totals for one open CLI conversation."""

    def __init__(self):
        self.offset = self.tokens = self.nano = self.calls = 0
        self.complete = True
        self.seen = set()

    def read(self, path):
        try:
            with path.open("rb") as stream:
                if path.stat().st_size < self.offset:
                    self.__init__()
                stream.seek(self.offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    if b"session.usage_" not in line:
                        continue
                    try:
                        self.add(json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
                        continue
        except OSError:
            pass

    def add(self, event):
        data = event["data"]
        if event["type"] == "session.usage_checkpoint":
            # Cumulative checkpoints include subagent charges.
            total = data.get("totalNanoAiu")
            if isinstance(total, (int, float)) and total >= 0:
                self.nano = int(total)
                status = (data.get("accountingSnapshot") or {}).get("aiCreditsStatus")
                self.complete = status in (None, "complete")
            return
        if event["type"] != "session.usage_record":
            return
        u = data["usage"]
        key = event.get("id") or u.get("apiCallId")
        if key and key in self.seen:
            return
        inp = int(u.get("inputTokens") or 0) - int(u.get("cacheReadTokens") or 0)
        tokens = max(0, inp) + int(u.get("outputTokens") or 0)
        nano = (u.get("copilotUsage") or {}).get("totalNanoAiu")
        if key:
            self.seen.add(key)
        self.calls += 1
        self.tokens += tokens
        if isinstance(nano, (int, float)) and nano >= 0:
            self.nano += int(nano)
        else:
            self.complete = False


def reset_clock(seconds, focus):
    left = max(0, math.ceil(seconds))
    if focus:
        left = (left + 59) // 60 * 60
    days, rest = divmod(left, 86400)
    prefix = f"{days}d " if days else ""
    clock = f"{prefix}{rest // 3600:02d}:{rest % 3600 // 60:02d}"
    return clock if focus else clock + f":{rest % 60:02d}"


class QuotaUsage(DataLocations):
    def found(self):
        return bool(self.plan or any(is_directory(path) for path in self.roots))

    def __init__(self, root):
        self.plan = plan_label(self.provider)
        super().__init__(root)

    def refresh_roots(self):
        super().refresh_roots()
        for path in self.roots:
            if self.plan:
                break
            directory = path.parent if self.provider == "copilot" else path
            try:
                self.update_plan(json.loads((directory / "config.json").read_bytes()))
            except (ValueError, OSError):
                pass

    def update_plan(self, *sources):
        override = plan_label(self.provider)
        if override:
            self.plan = override
            return
        for data in sources:
            if not isinstance(data, dict):
                continue
            for key in ("copilotPlan", "copilot_plan", "plan", "planName", "plan_name",
                        "planType", "plan_type", "subscriptionPlan", "subscription_plan",
                        "subscriptionTier", "subscription_tier", "tier"):
                value = data.get(key)
                if isinstance(value, dict):
                    value = value.get("displayName") or value.get("name")
                if isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 32:
                    self.plan = value.strip()
                    return


class CopilotUsage(QuotaUsage):
    provider = "copilot"

    def __init__(self, root, live=None):
        super().__init__(root)
        self.sessions = {}
        self.live = live
        self.quota = None
        self.next_poll = 0

    def open_sessions(self):
        for root in self.roots:
            yield from self.registered_sessions(root)

    def registered_sessions(self, root):
        try:
            sessions = json.loads((root.parent / "open-sessions-state.json").read_text())
        except (OSError, ValueError):
            return
        if not isinstance(sessions, dict):
            return
        for name in sessions:
            if not name or Path(name).name != name or name == "..":
                continue
            path = root / name
            for lock in matches(path, "inuse.*.lock"):
                try:
                    pid = int(lock.name.split(".")[1])
                    if pid <= 0:
                        continue
                    os.kill(pid, 0)
                    resolved = path.resolve()
                except (OSError, ValueError, OverflowError, RuntimeError):
                    continue
                yield resolved
                break

    def poll(self):
        self.quota = copilot_quota(self.update_plan)

    def reload(self):
        self.refresh_roots()
        opened = list(self.open_sessions())
        self.sessions = {path: self.sessions.get(path) or CopilotSession() for path in opened}
        for path, session in self.sessions.items():
            session.read(path / "events.jsonl")
        if opened and self.live and time.monotonic() >= self.next_poll:
            self.next_poll = time.monotonic() + LIVE_EVERY
            if self.live == "once":
                self.poll()
            else:
                threading.Thread(target=self.poll, daemon=True).start()

    def lines(self, now, focus=False):
        utc = now.astimezone(timezone.utc)
        first = utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        reset = (first + timedelta(days=31)).replace(day=1)
        label = "COPILOT  UNTIL MONTHLY RESET"
        clock = reset_clock((reset - utc).total_seconds(), focus)
        sessions = self.sessions.values()
        tokens = sum(s.tokens for s in sessions)
        calls = sum(s.calls for s in sessions)
        credits = "AI credits unavailable"
        if all(s.complete for s in sessions):
            credits = f"~{sum(s.nano for s in sessions) / 1e9:,.4f} AI credits used"
        details = [f"{tokens:,} tokens  {calls} {'call' if calls == 1 else 'calls'}", credits]
        return label, clock, details


AGY_EVERY = 120                        # s between `agy usage` calls (~8 s, ~0.7 s CPU each)
# agy subcommands that are not a working session
AGY_TOOLS = {"usage", "server", "login", "logout", "mcp", "models", "help", "update",
             "changelog", "conversations", "plugin", "plugins", "install", "agent",
             "agents", "mic-serve", "remote-control"}


def agy_window(bucket):
    """'5h', 'weekly' or the raw name of an Antigravity quota window."""
    window = str(bucket.get("window") or bucket.get("id") or "").lower()
    if "week" in window or window in ("7d", "7-day"):
        return "weekly"
    if "5" in window or "hour" in window:
        return "5h"
    return window or "quota"


def agy_quota(payload):
    """Buckets from `agy usage --json`: [{group, window, left %, reset ts}]."""
    out = []
    data = ((payload.get("command") or {}).get("data") or {}) if isinstance(payload, dict) else {}
    for group in data.get("groups") or ():
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "").removesuffix(" Models").strip() or "Antigravity"
        for b in group.get("buckets") or ():
            if not isinstance(b, dict):
                continue
            frac = b.get("remaining_fraction")
            reset = parse_ts(b.get("reset_time")) if isinstance(b.get("reset_time"), str) else None
            if isinstance(frac, bool) or not isinstance(frac, (int, float)) or not 0 <= frac <= 1.01:
                continue
            out.append({"group": name, "window": agy_window(b), "left": min(100.0, frac * 100),
                        "reset": reset.timestamp() if reset and reset.tzinfo else None})
    return out


class AntigravityUsage(QuotaUsage):
    """Google Antigravity CLI (`agy`). Its conversations are protobuf, so
    there are no local token counts; active = an agy session process is
    running, numbers = `agy usage --json` (weekly on Free/Plus, 5-hour and
    weekly buckets on Pro/Ultra)."""

    provider = "antigravity"

    def __init__(self, root, live=None, proc="/proc"):
        super().__init__(root)
        self.live = live
        self.proc = Path(proc)
        self.sessions = {}
        self.buckets = []
        self.polling = set()
        self.next_poll = 0

    def running_ps(self):
        """Systems without Linux procfs, including macOS."""
        found = {}
        try:
            rows = subprocess.check_output(["ps", "-U", str(os.getuid()), "-ww",
                                            "-o", "pid=,etime=,args="],
                                           stderr=subprocess.DEVNULL, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return found
        for row in rows.decode(errors="replace").splitlines():
            try:
                pid, elapsed, command = row.split(None, 2)
                argv = shlex.split(command)
                if (int(pid) in self.polling or not argv or Path(argv[0]).name != "agy"
                        or len(argv) > 1 and argv[1] in AGY_TOOLS):
                    continue
                days, _, clock = elapsed.rpartition("-")
                seconds = int(days or 0) * 86400
                seconds += sum(int(v) * 60 ** i for i, v in enumerate(reversed(clock.split(":"))))
                found[int(pid)] = datetime.now(timezone.utc) - timedelta(seconds=seconds)
            except (ValueError, OverflowError):
                continue
        return found

    def running(self):
        """{pid: start datetime} of agy session processes."""
        found = {}
        try:
            if self.proc == Path("/proc") and not (self.proc / "stat").exists():
                return self.running_ps()
            entries = list(self.proc.iterdir())
        except OSError:
            return self.running_ps()
        tick = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        boot = None
        for entry in entries:
            if not entry.name.isdigit() or int(entry.name) in self.polling:
                continue
            try:
                argv = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if not argv or Path(argv[0].decode(errors="replace")).name != "agy":
                continue
            if len(argv) > 1 and argv[1].decode(errors="replace") in AGY_TOOLS:
                continue
            started = None
            try:
                stat = (entry / "stat").read_text()
                ticks = int(stat.rsplit(")", 1)[1].split()[19])
                if boot is None:
                    boot = next(float(l.split()[1]) for l in (self.proc / "stat").read_text().splitlines()
                                if l.startswith("btime "))
                started = datetime.fromtimestamp(boot + ticks / tick, timezone.utc)
            except (OSError, ValueError, IndexError, StopIteration):
                pass
            found[int(entry.name)] = started
        return found

    def poll(self):
        try:
            p = subprocess.Popen([cli_path("agy") or "agy", "usage", "--json"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return
        self.polling.add(p.pid)
        try:
            out, _ = p.communicate(timeout=30)
            payload = json.loads(out)
            self.update_plan((payload.get("command") or {}).get("data"), payload.get("response"), payload)
            buckets = agy_quota(payload)
            if buckets:
                self.buckets = buckets
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
        except (ValueError, TypeError, AttributeError):
            pass
        finally:
            self.polling.discard(p.pid)

    def reload(self):
        self.refresh_roots()
        self.sessions = self.running()
        self.started = min((dt for dt in self.sessions.values() if dt), default=None)
        now = time.time()
        self.buckets = [b for b in self.buckets if not b["reset"] or b["reset"] > now]
        if self.sessions and self.live and time.monotonic() >= self.next_poll:
            self.next_poll = time.monotonic() + AGY_EVERY
            if self.live == "once":
                self.poll()
            else:
                threading.Thread(target=self.poll, daemon=True).start()

    def binding(self):
        """The bucket that runs out first: least left, then soonest reset."""
        if not self.buckets:
            return None
        return min(self.buckets, key=lambda b: (b["left"], b["reset"] or math.inf))

    @property
    def quota(self):
        b = self.binding()
        if not b:
            return None
        window = "5-hour" if b["window"] == "5h" else b["window"]
        return b["left"], (f"{window} {b['group']} left", f"{window} left", "left")

    def lines(self, now, focus=False):
        count = len(self.sessions)
        # A full bucket whose reset sits a whole window away has not started
        # (rolling window): no countdown for it yet.
        span = {"5h": 5 * 3600, "weekly": 7 * 86400}
        started = [x for x in self.buckets if x["reset"] and not (
            x["left"] >= 99.95 and x["reset"] >= now.timestamp() + span.get(x["window"], 0) - 120)]
        b = min(started, key=lambda x: (x["left"], x["reset"]), default=None)
        if b:
            clock = reset_clock(b["reset"] - now.timestamp(), focus)
            label = "ANTIGRAVITY  UNTIL " + ("5H" if b["window"] == "5h" else b["window"].upper()) + " RESET"
        elif self.started:
            left = max(0, int((now - self.started).total_seconds()))
            label = "ANTIGRAVITY  ELAPSED" if count == 1 else f"ANTIGRAVITY  {count} OPEN · OLDEST"
            clock = f"{left // 3600}:{left % 3600 // 60:02d}"
            if not focus:
                clock += f":{left % 60:02d}"
        else:
            return "ANTIGRAVITY", "OPEN", [f"{count} {'session' if count == 1 else 'sessions'} open"]
        details = [f"{x['group']} {x['window']} {x['left']:.0f}% left" for x in self.buckets]
        details.append(f"{count} {'session' if count == 1 else 'sessions'} open")
        return label, clock, details


class CodexUsage(Usage):
    """Reads the Codex rollout logs (~/.codex/sessions/YYYY/MM/DD/*.jsonl).

    Each model reply writes an event_msg of type token_count with the
    session's running total_token_usage and, when signed in with ChatGPT, the
    official rate_limits (primary = 5h window, secondary = weekly)."""

    provider = "codex"

    def __init__(self, root, live=None):
        super().__init__(root)
        self.state = {}          # file -> {"model", "total"}
        self.rl = None           # latest rate_limits snapshot
        self.rl_ts = None        # its timestamp (datetime)
        # The logs only get a new rate_limits snapshot when a local session
        # gets a reply, so usage from elsewhere (threads that keep no log,
        # other devices, cloud tasks) would only show up after the next local
        # message. live = "bg" polls `codex app-server` in a thread every
        # LIVE_EVERY s, "once" asks once per reload, None never asks.
        self.live_mode = live if cli_path("codex") else None
        self.live = None         # (rl, ts) from the last successful poll
        self._lock = threading.Lock()
        self._thread = None

    def fetch_live(self, timeout=15):
        """Ask `codex app-server` (stdio JSON-RPC) for account/rateLimits/read,
        the call Codex's own UI polls. Returns rate_limits in the rollout-log
        shape, or None."""
        try:
            p = subprocess.Popen([cli_path("codex") or "codex", "app-server"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 text=True, start_new_session=True)
        except OSError:
            return None
        killer = threading.Timer(timeout, p.kill)
        killer.start()
        res = None
        try:
            for o in ({"id": 1, "method": "initialize",
                       "params": {"clientInfo": {"name": "ccwatch", "version": "1"}}},
                      {"method": "initialized"},
                      {"id": 2, "method": "account/rateLimits/read", "params": None}):
                p.stdin.write(json.dumps(o) + "\n")
            p.stdin.flush()
            for line in p.stdout:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("id") == 2:
                    res = d.get("result")
                    break
        except (OSError, ValueError):
            res = None
        finally:
            killer.cancel()
            p.kill()
            p.wait()
        if not isinstance(res, dict):
            return None
        rl = (res.get("rateLimitsByLimitId") or {}).get("codex") or res.get("rateLimits")
        if not isinstance(rl, dict):
            return None
        out = {"limit_id": rl.get("limitId"), "plan_type": rl.get("planType")}
        now = time.time()
        for key in ("primary", "secondary"):
            w = rl.get(key)
            if isinstance(w, dict):
                # A window that has not started yet reads 0% with a reset of
                # "now + window"; leave it out so no fake countdown shows.
                mins, reset = w.get("windowDurationMins"), w.get("resetsAt")
                if not w.get("usedPercent") and isinstance(mins, (int, float)) and \
                        isinstance(reset, (int, float)) and reset >= now + mins * 60 - 120:
                    continue
                out[key] = {"used_percent": w.get("usedPercent"),
                            "window_minutes": w.get("windowDurationMins"),
                            "resets_at": w.get("resetsAt")}
        return out

    def _poll(self):
        while True:
            rl = self.fetch_live()
            if rl:
                with self._lock:
                    self.live = (rl, datetime.now(timezone.utc))
            time.sleep(LIVE_EVERY)

    def reload(self):
        super().reload()
        if self.live_mode == "once":
            rl = self.fetch_live()
            if rl:
                self.live = (rl, datetime.now(timezone.utc))
        elif self.live_mode == "bg" and self._thread is None:
            self._thread = threading.Thread(target=self._poll, daemon=True)
            self._thread.start()
        with self._lock:
            live = self.live
        if live and (self.rl_ts is None or live[1] > self.rl_ts):
            self.rl, self.rl_ts = live

    def _add(self, line, cutoff, f=None):
        if b'"turn_context"' not in line and b'"token_count"' not in line:
            return
        try:
            d = json.loads(line)
            if not isinstance(d, dict):
                return
        except ValueError:
            return
        p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
        st = self.state.setdefault(f, {"model": "", "total": None})
        if d.get("type") == "turn_context":
            st["model"] = p.get("model") or st["model"]
            return
        if p.get("type") != "token_count":
            return
        ts = parse_ts(d.get("timestamp"))
        if not ts:
            return
        rl = p.get("rate_limits")
        if isinstance(rl, dict) and rl.get("limit_id") in (None, "codex") and \
                (self.rl_ts is None or ts >= self.rl_ts):
            self.rl, self.rl_ts = rl, ts
        info = p.get("info") if isinstance(p.get("info"), dict) else {}
        total, last = info.get("total_token_usage"), info.get("last_token_usage")
        if not isinstance(total, dict):
            return
        # The same total can be reported more than once (e.g. a rate limit
        # update): only count a reply when the running total goes up.
        prev = st["total"]
        st["total"] = total
        key = lambda u: (u.get("input_tokens", 0) or 0) + (u.get("output_tokens", 0) or 0)
        if prev is not None and key(total) == key(prev):
            return
        if prev is not None and key(total) > key(prev):
            u = {k: (total.get(k, 0) or 0) - (prev.get(k, 0) or 0)
                 for k in ("input_tokens", "cached_input_tokens", "output_tokens")}
        else:                     # first event of the file, or the total was reset
            u = last if isinstance(last, dict) else total
        if ts < cutoff:
            return
        cached = u.get("cached_input_tokens", 0) or 0
        e = {"ts": ts, "model": st["model"],
             "in": max(0, (u.get("input_tokens", 0) or 0) - cached),   # OpenAI input includes cached
             "out": u.get("output_tokens", 0) or 0,
             "cw": 0, "cw1h": 0, "cr": cached, "cost": 0.0}
        if e["in"] or e["out"] or e["cr"]:
            self.entries.append(e)

    def official(self):
        """rate_limits in the statusline-file shape read_official() expects."""
        if not self.rl:
            return None
        out = {}
        for i, key in enumerate(("primary", "secondary")):
            w = self.rl.get(key)
            if not isinstance(w, dict):
                continue
            mins = w.get("window_minutes")
            name = ("five_hour" if mins <= 360 else "seven_day") if isinstance(mins, (int, float)) else \
                ("five_hour", "seven_day")[i]
            reset = w.get("resets_at")
            if not isinstance(reset, (int, float)) and isinstance(w.get("resets_in_seconds"), (int, float)):
                reset = self.rl_ts.timestamp() + w["resets_in_seconds"]
            out.setdefault(name, {"used_percentage": w.get("used_percent"), "resets_at": reset})
        return {"rate_limits": out}


def plan_label(source):
    value = load_config().get(source + "_plan")
    if isinstance(value, str) and value.isprintable() and len(value) <= 32:
        return value.strip()
    return ""


def subscription(usage):
    if isinstance(usage, (CopilotUsage, AntigravityUsage)):
        return usage.plan or "Unknown"
    if isinstance(usage, CodexUsage):
        name = (usage.rl or {}).get("plan_type")
    else:
        name = None
        for directory in dict.fromkeys([usage.root.parent, *(r.parent for r in usage.roots)]):
            try:
                account = json.loads((directory / ".credentials.json").read_text())
                oauth = account.get("claudeAiOauth")
                name = oauth.get("subscriptionType")
                if name == "max":
                    tier = oauth.get("rateLimitTier")
                    if tier in ("default_claude_max_5x", "default_claude_max_20x"):
                        return "Max " + tier.split("_")[-1]
                if name:
                    break
            except (OSError, ValueError, AttributeError):
                continue
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        return "Unknown"
    return name.strip().replace("_", " ").title()


def make_usage(source, data=None, live=None):
    # Live Codex polling only for the real logs, not a --data test folder.
    live = live if data is None else None
    if source == "copilot":
        u = CopilotUsage(data, live)
    elif source == "antigravity":
        u = AntigravityUsage(data, live)
    else:
        u = CodexUsage(data, live) if source == "codex" else Usage(data)
    SOURCE["name"], SOURCE["usage"] = source, u
    return u


def build_blocks(entries):
    blocks = []
    cur = None
    for e in entries:
        if cur is None or e["ts"] >= cur["end"] or e["ts"] - cur["last"] >= SESSION:
            start = e["ts"]   # exact first-message time (Anthropic does not round to the hour)
            cur = {"start": start, "end": start + SESSION, "last": e["ts"],
                   "tokens": 0, "cost": 0.0, "msgs": 0, "models": {}}
            blocks.append(cur)
        cur["last"] = e["ts"]
        cur["tokens"] += e["in"] + e["out"]
        cur["cost"] += e["cost"]
        cur["msgs"] += 1
        fam = model_family(e["model"])
        cur["models"][fam] = cur["models"].get(fam, 0) + e["in"] + e["out"]
    return blocks


def apply_official(blocks, entries, now):
    """If the official 5h reset time is known, make the last block match the
    real window (reset - 5h .. reset) instead of the guessed one."""
    off = read_official(now)
    reset = off and off.get("5h", (None, None))[1]
    if not isinstance(reset, (int, float)):
        return blocks, off
    end = datetime.fromtimestamp(reset, timezone.utc)
    start = end - SESSION
    if end <= now:
        return blocks, off
    cur = {"start": start, "end": end, "last": start, "tokens": 0, "cost": 0.0,
           "msgs": 0, "models": {}}
    for e in entries:
        if start <= e["ts"] < end:
            cur["last"] = e["ts"]
            cur["tokens"] += e["in"] + e["out"]
            cur["cost"] += e["cost"]
            cur["msgs"] += 1
            fam = model_family(e["model"])
            cur["models"][fam] = cur["models"].get(fam, 0) + e["in"] + e["out"]
    past = [b for b in blocks if b["end"] <= now]
    return past + [cur], off


def percentile(vals, p):
    vals = sorted(vals)
    if not vals:
        return 0
    k = (len(vals) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return vals[lo] + (vals[hi] - vals[lo]) * (k - lo)


def limits_for(plan, blocks, now):
    if SOURCE["name"] != "claude":
        # Claude plan sizes mean nothing here: P90 of past windows, if any
        done = [b["tokens"] for b in blocks if b["end"] <= now and b["tokens"] > 0]
        tl = max(int(percentile(done, 90)), CUSTOM_FALLBACK[0]) if done else CUSTOM_FALLBACK[0]
        msgs = [b["msgs"] for b in blocks if b["end"] <= now and b["msgs"] > 0]
        return (tl, 0.0, int(percentile(msgs, 90)) if msgs else CUSTOM_FALLBACK[2])
    if plan in PLANS:
        return PLANS[plan]
    done = [b for b in blocks if b["end"] <= now and b["tokens"] > 0]
    hits = [b for b in done if any(b["tokens"] >= l * HIT_THRESHOLD for l in COMMON_TOKEN_LIMITS)]
    if not hits:
        return CUSTOM_FALLBACK
    return (max(int(percentile([b["tokens"] for b in hits], 90)), CUSTOM_FALLBACK[0]),
            percentile([b["cost"] for b in hits], 90),
            int(percentile([b["msgs"] for b in hits], 90)))


def read_official(now):
    """Official 5h / 7d percentages from the last statusline capture (Claude)
    or the last rate_limits in the session logs (Codex), however old (usage
    only goes up until the reset). A window drops out once its reset time has
    passed; then the local estimate takes over again."""
    if SOURCE["name"] in ("copilot", "antigravity"):
        return None
    if SOURCE["name"] == "codex":
        d = SOURCE["usage"].official() if SOURCE["usage"] else None
        if not d:
            return None
    else:
        try:
            capture = SOURCE["usage"].capture if SOURCE["usage"] else OFFICIAL_FILE
            if capture is None:
                return None
            d = json.loads(capture.read_text())
            if not isinstance(d, dict):
                return None
        except (OSError, ValueError):
            return None
    rl = d.get("rate_limits", d)
    out = {}
    for key, name in (("five_hour", "5h"), ("seven_day", "7d")):
        w = rl.get(key) if isinstance(rl, dict) else None
        if not isinstance(w, dict):
            continue
        pct, reset = w.get("used_percentage"), w.get("resets_at")
        if not isinstance(pct, (int, float)) or not 0 <= pct <= 101:
            continue
        if isinstance(reset, (int, float)) and now.timestamp() >= reset:
            continue
        out[name] = (min(float(pct), 100.0), reset)
    return out or None


def weekly_left(official, now):
    reset = official.get("7d", (None, None))[1]
    if not isinstance(reset, (int, float)) or not math.isfinite(reset):
        return ""
    minutes = math.ceil((reset - now.timestamp()) / 60)
    if minutes <= 0:
        return ""
    hours, mins = divmod(minutes, 60)
    days, hrs = divmod(hours, 24)
    if days:
        return f"{days}d{hrs:02d}h"
    return f"{hours}h{mins:02d}m" if hours else f"{mins}m"


def official_age():
    """Seconds since the statusline capture was written, or None."""
    if SOURCE["name"] == "codex":
        u = SOURCE["usage"]
        return max(0.0, time.time() - u.rl_ts.timestamp()) if u and u.rl_ts else None
    try:
        capture = SOURCE["usage"].capture if SOURCE["usage"] else OFFICIAL_FILE
        return max(0.0, time.time() - capture.stat().st_mtime) if capture else None
    except OSError:
        return None


def official_note():
    """'' when the capture is fresh, else how old it is, e.g. '25m ago'."""
    age = official_age()
    if age is None or age <= OFFICIAL_TTL:
        return ""
    m = int(age // 60)
    if m < 60:
        return f"{m}m ago"
    if m < 48 * 60:
        return f"{m // 60}h {m % 60:02d}m ago"
    return f"{m // 1440}d ago"


# ---------------------------------------------------------------- view

class View:
    gauge_style = "circle"
    layout = "auto"
    layouts = ("auto", "portrait", "landscape")

    def __init__(self, args):
        self.cache = {}
        self.args = args
        self.tz = args.tzinfo
        self.h24 = args.h24
        self.panel_mode = False           # drawing one half of the "both" view
        self.set_mode(args.source, args.data)
        self.focus = args.focus
        cfg = load_config()
        if cfg.get("layout") in self.layouts:
            self.layout = cfg["layout"]
        if cfg.get("gauge") == "bar":
            self.gauge_style = "bar"
        self.auto_size = cfg.get("auto_size", True)
        self.size_level = None            # preset name the window follows (auto size)
        self.size_sig = None              # (tools shown, layout) the size was picked for
        self.expected = None              # (rows, cols) last requested from the terminal

    def switch_display(self, key):
        if key in (ord("b"), ord("B")):
            self.gauge_style = "bar" if self.gauge_style == "circle" else "circle"
        else:
            self.layout = self.layouts[(self.layouts.index(self.layout) + 1) % len(self.layouts)]
        cfg = load_config()
        cfg.update(gauge=self.gauge_style, layout=self.layout)
        save_config(cfg)
        self.notice = (f"{self.gauge_style} · {self.layout}", time.time() + 2)
        self.scr.clear()

    def setup_screen(self, scr):
        self.scr = self.main = scr
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        scr.nodelay(True)
        scr.timeout(250)
        try:
            curses.use_default_colors()
            self.bg = -1
        except curses.error:
            self.bg = curses.COLOR_BLACK
        self.ACCENT, self.CLOCK, self.OK, self.WARN, self.BAD = (
            curses.color_pair(i) if curses.has_colors() else 0 for i in range(1, 6))
        self.DIM = curses.A_DIM
        self.BOLD = curses.A_BOLD
        self.notice = ("", 0)
        self.set_theme(self.args.theme)
        self.adopt_size()

    def set_theme(self, name):
        if name not in THEMES:
            name = "default"
        self.theme = name
        if not curses.has_colors():
            return
        rich = curses.COLORS >= 256
        for i, (c256, c8) in enumerate(THEMES[name], 1):
            c = c256 if rich else c8
            curses.init_pair(i, -1 if c is None and self.bg == -1 else
                             (curses.COLOR_WHITE if c is None else c), self.bg)

    def next_theme(self):
        names = list(THEMES)
        self.set_theme(names[(names.index(self.theme) + 1) % len(names)])
        cfg = load_config()
        cfg["theme"] = self.theme
        save_config(cfg)
        self.notice = (f"theme: {self.theme}", time.time() + 2)

    # ---- sources: one panel per watched tool
    def set_mode(self, mode, data=None):
        """Watch a single tool or a group. --data only applies to a single source."""
        self.mode = mode
        names = GROUPS.get(mode, (mode,))
        self.panels = []
        for n in names:
            root = data if data and len(names) == 1 else None
            key = (n, root)
            if key not in self.cache:
                self.cache[key] = {"source": n, "snap": None, "last_load": 0,
                                   "usage": make_usage(n, root, "bg")}
            self.panels.append(self.cache[key])
        self.use(self.panels[0])

    def use(self, panel):
        """Make `panel` the one refresh_data/draw work on."""
        self.cur = panel
        SOURCE["name"], SOURCE["usage"] = panel["source"], panel["usage"]

    source = property(lambda self: self.cur["source"])
    usage = property(lambda self: self.cur["usage"])
    snap = property(lambda self: self.cur["snap"], lambda self, v: self.cur.__setitem__("snap", v))
    last_load = property(lambda self: self.cur["last_load"],
                         lambda self, v: self.cur.__setitem__("last_load", v))

    def refresh_all(self, force=False):
        for p in self.panels:
            self.use(p)
            self.refresh_data(force)

    def next_source(self):
        for _ in MODES:
            self.set_mode(MODES[(MODES.index(self.mode) + 1) % len(MODES)])
            self.refresh_all(force=True)
            if self.visible():
                break
        self.notice = (f"watching {self.mode}", time.time() + 2)
        self.scr.clear()

    def window_sizes(self):
        """Terminal sizes in ascending order, starting at key 0 in portrait."""
        n = max(1, len(self.visible()))
        if self.layout == "portrait":
            # Keep the two smallest windows fixed even as tools come and go.
            slots = max(2, n)
            return [(33, 15), (33, 28)] + [
                (cols, slots * (rows + 1) - 1) for cols, rows in WINDOW_SIZES[1:]
            ]
        return [(n * cols + n - 1, rows) for cols, rows in WINDOW_SIZES]

    def preset_names(self):
        return ("mini", "small", "medium", "large") if self.layout == "portrait" \
            else ("small", "medium", "large")

    def size_signature(self):
        return (max(1, len(self.visible())), self.layout)

    def request_size(self, cols, rows):
        self.expected = (rows, cols)
        if self.main.getmaxyx() == (rows, cols):
            return False
        try:
            os.write(sys.stdout.fileno(), f"\x1b[8;{rows};{cols}t".encode())
        except OSError:
            pass
        return True

    def resize_window(self, step=0, preset=None):
        """Ask the terminal to resize itself (xterm CSI 8 t; GNOME Terminal,
        xterm, Konsole). Maximized or tiled windows ignore it."""
        sizes = self.window_sizes()
        if preset is None:
            h, w = self.main.getmaxyx()
            # Compare by rows first: "-" is mainly a shorter window.
            if step > 0:
                preset = next((i for i, (c, r) in enumerate(sizes) if (r, c) > (h, w)), None)
            else:
                preset = next((i for i in reversed(range(len(sizes)))
                               if sizes[i][::-1] < (h, w)), None)
            if preset is None:
                self.notice = ("largest size" if step > 0 else "smallest size", time.time() + 2)
                return
        cols, rows = sizes[preset]
        self.request_size(cols, rows)
        self.size_level = self.preset_names()[preset]
        self.size_sig = self.size_signature()
        self.notice = (f"size: {self.size_level} {cols}x{rows}", time.time() + 2)

    def adopt_size(self):
        """At start, follow a preset only if the window is already at one."""
        h, w = self.main.getmaxyx()
        for name, (cols, rows) in zip(self.preset_names(), self.window_sizes()):
            if (rows, cols) == (h, w):
                self.size_level, self.expected = name, (rows, cols)
        self.size_sig = self.size_signature()

    def auto_fit(self):
        """Keep the chosen preset as tools come and go or the layout changes."""
        sig = self.size_signature()
        if sig == self.size_sig:
            return
        self.size_sig = sig
        if not (self.auto_size and self.size_level):
            return
        names = self.preset_names()
        level = self.size_level if self.size_level in names else "small"
        cols, rows = self.window_sizes()[names.index(level)]
        if self.request_size(cols, rows):
            self.notice = (f"auto size: {level} {cols}x{rows}", time.time() + 2)

    def resized(self):
        """A resize we did not ask for means the user sized the window by hand."""
        if self.expected and self.main.getmaxyx() != self.expected:
            self.size_level = self.expected = None

    def toggle_auto_size(self):
        self.auto_size = not self.auto_size
        cfg = load_config()
        cfg["auto_size"] = self.auto_size
        save_config(cfg)
        self.notice = (f"auto size {'on' if self.auto_size else 'off'}", time.time() + 2)
        if self.auto_size:
            self.size_sig = None
            self.auto_fit()

    # ---- helpers
    def put(self, y, x, text, attr=0):
        h, w = self.scr.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        text = text[: max(0, w - x)]
        try:
            self.scr.addstr(y, x, text, attr)
        except curses.error:
            pass

    def clock(self, dt, seconds=True):
        dt = dt.astimezone(self.tz)
        if self.h24:
            return dt.strftime("%H:%M:%S" if seconds else "%H:%M")
        s = dt.strftime("%I:%M:%S %p" if seconds else "%I:%M %p")
        return s.lstrip("0")

    def level(self, pct):
        return self.OK if pct < 50 else self.WARN if pct < 80 else self.BAD

    def timer_bar(self, y, x, width, frac):
        if width < 1:
            return
        frac = max(0.0, min(1.0, frac))
        filled = round(frac * width)
        self.put(y, x, "━" * filled, self.ACCENT | self.BOLD)
        self.put(y, x + filled, "─" * (width - filled), self.DIM)
        self.put(y, x + min(width - 1, int(frac * width)), "┃", self.CLOCK | self.BOLD)

    def gauge(self, y, x, frac, attr, size=1):
        if self.gauge_style == "circle":
            self.circle(y, x, frac, attr, size=size)
            return
        width = 2 * size if size > 1 else 1
        self.usage_bar(y + size // 2, x, width, frac, attr)

    def usage_bar(self, y, x, width, frac, attr):
        filled, part = divmod(round(max(0, min(1, frac)) * width * 8), 8)
        for i in range(width):
            block = "█" if i < filled else "░"
            if i == filled and part:
                block = " ▏▎▍▌▋▊▉"[part]
            self.put(y, x + i, block, self.DIM if block == "░" else attr)

    def circle(self, y, x, frac, attr, size=1):
        """Draw clockwise from noon in a ring sized in terminal rows."""
        frac = max(0.0, min(1.0, frac))
        if size == 1:
            self.put(y, x, "○◔◑◕●"[round(frac * 4)], attr | self.BOLD)
            return
        # Each Braille cell holds two columns of four dots.
        # Distances are measured to dot centres, so the band is a whole number
        # of dots thick everywhere and the track is a one-dot line in its middle.
        bits = ((1, 8), (2, 16), (4, 32), (64, 128))
        outer = size * 2
        band = max(2, round(outer * 0.36))
        track = outer - 0.5 - (band - 1) // 2
        for row in range(size):
            for col in range(2 * size):
                mask = 0
                active = False
                for dy, pair in enumerate(bits):
                    for dx, bit in enumerate(pair):
                        u = 2 * col + dx + 0.5 - outer
                        v = 4 * row + dy + 0.5 - outer
                        radius = math.hypot(u, v)
                        angle = (math.atan2(u, -v) / math.tau) % 1
                        if outer - band <= radius <= outer and angle < frac:
                            mask |= bit
                            active = True
                        elif abs(radius - track) <= 0.55:
                            mask |= bit
                if mask:
                    self.put(y + row, x + col, chr(0x2800 + mask),
                             attr | self.BOLD if active else self.DIM)

    def compact_gauge(self, h, w, pct, colour, label, clock, top=0):
        """Reserve the gauge first, then fit the percentage and context."""
        if self.gauge_style == "bar" and h >= 2 and w >= 6:
            lines = [(f"{pct:.1f}%", colour | self.BOLD), (None, colour)]
            if h >= 3 and len(label) <= w:
                lines.insert(0, (label, self.ACCENT))
            if h > len(lines) and len(clock) <= w:
                lines.append((clock, self.CLOCK | self.BOLD))
            for i, (line, attr) in enumerate(lines):
                y = top + (h - len(lines)) // 2 + i
                if line is None:
                    size = min(16, w // 2)
                    self.usage_bar(y, w // 2 - size, 2 * size, pct / 100, attr)
                else:
                    self.put(y, (w - len(line)) // 2, line, attr)
            return
        size = min(h, w // 2, 11)
        if size < 2:
            size = 1
        diameter = 2 * size if size > 1 else 1
        side = w - diameter - 1
        values = (f"{pct:.1f}%", f"{pct:.0f}%")
        inside = size >= 6 and side < len(values[0])
        space = size if inside else side
        value = next((v for v in values if len(v) <= space), "")
        lines = []
        if value and not inside:
            if h >= 2 and len(label) <= side:
                lines.append((label, self.ACCENT))
            lines.append((value, colour | self.BOLD))
            if h >= 3 and len(clock) <= side:
                lines.append((clock, self.CLOCK | self.BOLD))
        width = max((len(t) for t, _ in lines), default=0)
        inline = h == 1 and width + len(label) + 1 <= side
        if inline:
            width += len(label) + 1
        x = (w - diameter - (width + 1 if width else 0)) // 2
        self.gauge(top + (h - size) // 2, x, pct / 100, colour, size=size)
        if inside and value:
            self.put(top + h // 2, (w - len(value)) // 2, value, colour | self.BOLD)
        for i, (t, attr) in enumerate(lines):
            self.put(top + (h - len(lines)) // 2 + i, x + diameter + 1, t, attr)
        if inline:
            self.put(top, x + diameter + len(value) + 2, label, self.ACCENT)

    def focus_limits(self, y, w, size, limits, weekly):
        """Center the two official gauges, each with its own value and label."""
        stacked = self.layout == "portrait" and size >= 4
        if stacked:
            size = (size - 2) // 2
        spacing = w if stacked else min(w // 2, max(10, size * 2 + 4))
        stride = size + 2
        if self.gauge_style == "bar":
            y += (size - 1) // 2
            size = 1
        for i, name in enumerate(("5h", "7d")):
            pct = limits[name]
            colour = self.level(pct)
            center = w // 2 if stacked else (w - spacing) // 2 + i * spacing
            if stacked and i:
                y += stride
            if self.gauge_style == "bar":
                half = min(16, (spacing - 1) // 2)
                self.usage_bar(y, center - half, 2 * half, pct / 100, colour)
            else:
                self.circle(y, center - (size if size > 1 else 0), pct / 100, colour, size=size)
            value = f"{pct:.1f}%"
            label = f"{name} limit" if spacing >= 9 else name
            if name == "7d" and weekly:
                short = weekly[:-3] if len(weekly) > 3 else weekly
                label = next(t for t in (f"7d in {weekly}", f"7d ↓{weekly}", f"7d ↓{short}", name)
                             if len(t) <= spacing)
            self.put(y + size, center - len(value) // 2, value, colour | self.BOLD)
            self.put(y + size + 1, center - len(label) // 2, label, self.DIM)

    def focus_heading(self, y, w):
        source = self.source.upper()
        plan = self.cur.get("plan")
        options = []
        if plan and plan != "Unknown":
            options.extend((f"{source} · {plan}", f"{source} {plan}"))
        options.append(source)
        label = next((t for t in options if len(t) <= w), "")
        if label:
            self.put(y, (w - len(label)) // 2, label, self.ACCENT | self.BOLD)

    def compact_limits(self, h, w, limits, text, colour, weekly):
        if h < 3:
            for i, name in enumerate(("5h", "7d")):
                pct = limits[name]
                x = i * (w // 2)
                self.gauge(0, x, pct / 100, self.level(pct))
                self.put(0, x + 1, name, self.DIM)
                if h == 2:
                    self.put(1, x, f"{pct:.1f}%", self.level(pct) | self.BOLD)
                elif w >= 16:
                    self.put(0, x + 4, f"{pct:.0f}%", self.level(pct) | self.BOLD)
            return
        heading = int(h >= 4)
        clock_rows = int(h >= 5) + int(h >= 7)
        available = h - heading - clock_rows - 2
        if self.layout == "portrait" and available >= 4:
            size = min(20, 2 * (w // 2) + 2, available)
        else:
            size = min(9, (w - 2) // 4, available)
        y = (h - heading - clock_rows - size - 2) // 2
        if heading:
            self.focus_heading(y, w)
            y += 1
        if clock_rows:
            self.put(y, (w - len(text)) // 2, text, colour | self.BOLD)
        if clock_rows == 2:
            self.put(y + 1, (w - 11) // 2, "UNTIL RESET", self.DIM)
        self.focus_limits(y + clock_rows, w, size, limits, weekly)

    # ---- big clock
    @staticmethod
    def glyph_px(text):
        """Width of text in font pixels (glyphs plus one-pixel gaps)."""
        return sum(len(FONT.get(ch, FONT[" "])[0]) for ch in text) + len(text) - 1

    def pick_font(self, text, max_h, max_w):
        """Biggest font that fits: (rows per pixel, cols per pixel, half-block)."""
        px = self.glyph_px(text)
        best = None
        for r in range(1, 9):
            for c in range(r, 2 * r + 1):        # keep pixels roughly square
                h, w = 5 * r, px * c
                if h <= max_h and w <= max_w:
                    cand = (h, w, (r, c, False))
                    if best is None or cand[:2] > best[:2]:
                        best = cand
        if best:
            return best
        for c in (2, 1):                          # 3-row half-block font
            if 3 <= max_h and px * c <= max_w:
                return (3, px * c, (1, c, True))
        if max_h >= 1:
            return (1, len(text), None)           # plain text
        return (0, 0, None)                       # doesn't fit at all

    def big(self, y, x, text, font, attr):
        if font is None:
            self.put(y, x, text, attr)
            return
        r, c, half = font
        rows = []
        for row in range(5):
            line = (" " * c).join("".join(ch * c for ch in FONT.get(t, FONT[" "])[row]) for t in text)
            rows.append(line)
        if half:
            top_bottom = [(rows[0], rows[1]), (rows[2], rows[3]), (rows[4], " " * len(rows[4]))]
            for i, (t, b) in enumerate(top_bottom):
                line = "".join("█" if p != " " and q != " " else "▀" if p != " " else
                               "▄" if q != " " else " " for p, q in zip(t, b))
                self.put(y + i, x, line, attr)
            return
        for i, line in enumerate(rows):
            for k in range(r):
                self.put(y + i * r + k, x, line, attr)

    # ---- data
    def refresh_data(self, force=False):
        if not force and time.time() - self.last_load < RELOAD_EVERY:
            return
        self.usage.reload()
        self.last_load = time.time()
        if self.source in ("copilot", "antigravity"):
            return
        self.cur["plan"] = subscription(self.usage)
        now = datetime.now(timezone.utc)
        blocks = build_blocks(self.usage.entries)
        limits = limits_for(self.args.plan, blocks, now)
        blocks, _ = apply_official(blocks, self.usage.entries, now)
        active = blocks[-1] if blocks and blocks[-1]["end"] > now else None
        hour_ago = now - timedelta(hours=1)
        recent = [e for e in self.usage.entries if e["ts"] >= hour_ago]
        burn = sum(e["in"] + e["out"] for e in recent) / 60
        cost_rate = sum(e["cost"] for e in recent) / 60
        self.snap = {
            "cost_rate": cost_rate,
            "active": active,
            "limits": limits,
            "burn": burn,
        }

    def draw_copilot(self, h, w, now):
        """Copilot and Antigravity: a clock, one quota gauge, detail lines."""
        agy = isinstance(self.usage, AntigravityUsage)
        name = "Antigravity" if agy else "Copilot"
        label, clock, details = self.usage.lines(now, self.focus)
        if self.usage.plan:
            tool = name.upper()
            name += " " + self.usage.plan
            heading = label.replace(tool, name, 1)
            label = heading if len(heading) <= w else name
        footer = h >= 6 and not self.panel_mode
        height = h - int(footer)
        quota = self.usage.quota
        if self.cur.get("had_quota", bool(quota)) != bool(quota) and hasattr(self, "main"):
            self.main.clear()               # layout jumps when the quota arrives
        self.cur["had_quota"] = bool(quota)
        if self.focus and quota:
            details = []
        quota_h = min(9, height // 2) if quota else 0
        details = details[:max(0, height - quota_h - (2 if height >= 5 else 1))]
        if quota and (h <= 9 or w < 32):
            remaining, _ = quota
            self.compact_gauge(h, w, remaining, self.level(100 - remaining),
                               name if self.usage.plan else f"{name} left", clock)
            if not self.panel_mode:
                self.scr.refresh()
            return
        if height < 5:
            title = f"{label}  {clock}"
            if len(title) > w:
                title = f"{name} {clock}" if len(name) + len(clock) < w else clock
            self.put(0, max(0, (w - len(title)) // 2), title, self.ACCENT)
            row, cw = 1, min(60, w - 2)
        else:
            rest = 1 + len(details) + quota_h
            ch, cw, font = self.pick_font(clock, height - rest, w - 2)
            y = (height - ch - rest) // 2
            self.put(y, max(0, (w - len(label)) // 2), label, self.ACCENT)
            self.big(y + 1, max(0, (w - cw) // 2), clock, font, self.CLOCK)
            row = y + ch + 1
        if quota and quota_h:
            remaining, kind = quota
            colour = self.level(100 - remaining)
            pct = f"{remaining:.1f}%"
            offset = quota_h * 2 + 2
            captions = kind if isinstance(kind, tuple) else (f"monthly {kind} left", "monthly left", "left")
            caption = next((t for t in captions if offset + len(pct) + len(t) + 3 <= w), "")
            width = offset + len(pct) + (3 + len(caption) if caption else 0)
            x = max(0, (w - width) // 2)
            if offset:
                self.gauge(row, x, remaining / 100, colour, size=quota_h)
            mid = row + quota_h // 2
            self.put(mid, x + offset, pct, colour | self.BOLD)
            self.put(mid, x + offset + len(pct) + 3, caption, self.DIM)
            row += quota_h
        for line in details:
            self.put(row, max(0, (w - len(line)) // 2), line, self.BOLD)
            row += 1
        if footer:
            self.put(h - 1, 1, "q quit  r reload  c colours  f focus  s source  b gauge  p layout", self.DIM)
        if not self.panel_mode:
            self.scr.refresh()

    # ---- drawing
    def draw(self):
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        now = datetime.now(timezone.utc)
        if self.source in ("copilot", "antigravity"):
            return self.draw_copilot(h, w, now)
        s = self.snap
        a = s["active"]
        W = min(w - 4, 76)
        x0 = max(2, (w - W) // 2)

        if a:
            left = max(0, int((a["end"] - now).total_seconds()))
            hh, rem = divmod(left, 3600)
            if self.focus:
                # no seconds: round up so it reads 0:00 only at the reset
                hh, mm = divmod((left + 59) // 60, 60)
                text = f"{hh}:{mm:02d}"
            else:
                text = f"{hh}:{rem // 60:02d}:{rem % 60:02d}"
            caption = "UNTIL RESET"
            colour = self.BAD if left < 900 else self.WARN if left < 3600 else self.CLOCK
        else:
            text = self.clock(now, seconds=not self.focus).split(" ")[0]
            caption = "NO ACTIVE SESSION"
            colour = self.DIM

        official = (read_official(now) or {}) if a else {}
        weekly = weekly_left(official, now)
        rows = self.usage_rows(official) if a else []
        # Sections below the clock, least important last, with their heights
        # (spaced, compact).
        sections = [("header", 2, 2)]
        if a:
            sections.append(("timeline", 2, 2))
        if rows:
            row_size = min(5, max(3, (h - 14) // len(rows)), max(3, (W - 19) // 2))
            sections.append(("usage", row_size * len(rows), 3 * len(rows)))
        if a:
            sections.append(("extras", 5, 3))

        # Pick the layout: keep the clock at least 5 rows tall by first
        # tightening the spacing, then dropping sections from the bottom.
        footer = 1 if h >= 6 and not self.panel_mode else 0
        clock_w = w - 4
        plans = []
        limits = {name.split()[0]: pct for name, pct, _, _ in rows
                  if name in ("5h limit", "7d limit")}
        paired = self.focus and len(limits) == 2 and w >= 14
        if paired:
            focus_size = min(9, (w - 4) // 4, max(3, h // 3))
            compact_size = 3
            if self.layout == "portrait":
                focus_size = 2 * min(9, max(2, (h - 14) // 2)) + 2
                compact_size = 6
            sections = [("limits", focus_size + 2, compact_size + 2)]
        elif self.focus:
            focus_size = min(9, max(3, h // 3))
            sections = [("tokens", focus_size, focus_size)] if a else []
        if sections:
            for n in range(len(sections), 0, -1):
                for compact in (False, True):
                    keep = sections[:n]
                    gap = 0 if compact else 1
                    rest = sum(c if compact else sp for _, sp, c in keep) + gap * len(keep) + 2 + footer + int(self.focus)
                    plans.append((keep, compact, rest))
        plans.append(([], True, 1 + footer))
        tried = [(keep, self.pick_font(text, h - rest, clock_w), compact, rest)
                 for keep, compact, rest in plans]
        chosen = tried[-1]                      # clock only
        # aim for a 5-row clock, or as tall as the window's width allows
        target = min(5, self.pick_font(text, h, clock_w)[0])
        for i, (keep, font, compact, rest) in enumerate(tried[:-1]):
            if font[0] >= target:
                chosen = tried[i]
                # spaced layout with a smallish clock: use compact spacing
                # if that makes the clock bigger
                if not compact and font[0] < 10 and tried[i + 1][2] and tried[i + 1][1][0] > font[0]:
                    chosen = tried[i + 1]
                break
        keep, font, compact, rest = chosen
        gap = 0 if compact else 1
        if compact and keep and h - rest - font[0] >= len(keep):
            gap, rest = 1, rest + len(keep)     # room for breathing space
        names = [n for n, _, _ in keep]

        # A clock-only layout would hide progress during a resize.
        if paired and (h <= 9 or w < 32 or "limits" not in names):
            self.compact_limits(h, w, limits, text, colour, weekly)
            if not self.panel_mode:
                scr.refresh()
            return
        if a and not paired and (h <= 9 or w < 32 or not {"usage", "tokens"}.intersection(names)):
            name, used, limit, _ = next(r for r in rows if r[0] in ("5h limit", "tokens"))
            pct = 100 * used / limit if limit else 0
            heading = self.focus and h >= 4 and w >= len(self.source)
            if heading:
                self.focus_heading(0, w)
            self.compact_gauge(h - int(heading), w, pct, self.level(pct),
                               name if heading else f"{self.source} {name}", text,
                               top=int(heading))
            if not self.panel_mode:
                scr.refresh()
            return

        # centre everything vertically
        total = rest + font[0] - footer
        y = max(0, (h - footer - total) // 2)

        if "header" in names:
            self.put(y, x0, f"{self.source.upper()} USAGE", self.BOLD | self.ACCENT)
            # drop the least useful parts of the right side until it fits
            parts = [f"Plan: {self.cur['plan']}", self.args.tzname, self.clock(now)]
            while parts and len("   ".join(parts)) > W - 15:
                parts.pop()
            right = "   ".join(parts)
            self.put(y, x0 + W - len(right), right, self.DIM)
            self.put(y + 1, x0, "─" * W, self.DIM)
            y += 2 + gap

        if self.focus and a:
            self.focus_heading(y, w)
            y += 1
        elif "header" not in names:
            label = self.source.upper() + " " + self.cur["plan"]
            if len(label) + 3 + len(caption) <= w:
                caption = label + "   " + caption
            elif self.panel_mode:
                caption = label if len(label) <= w else self.source.upper()
        cx = max(0, (w - font[1]) // 2)
        self.big(y, cx, text, font[2], colour | self.BOLD)
        y += font[0] + (1 if font[2] else 0)
        self.put(y, max(0, (w - len(caption)) // 2), caption, self.DIM)
        y += 1 + gap

        if "timeline" in names:
            ls, le = self.clock(a["start"], False), self.clock(a["end"], False)
            frac = (now - a["start"]) / SESSION
            self.put(y, x0, ls, self.DIM)
            self.timer_bar(y, x0 + len(ls) + 1, W - len(ls) - len(le) - 2, frac)
            self.put(y, x0 + W - len(le), le, self.DIM)
            info = f"started {ls}   resets {le}"
            if len(info) <= W:
                self.put(y + 1, x0 + (W - len(info)) // 2, info, self.DIM)
            y += 2 + gap

        lab = 10
        step = 1 if compact else 2
        if "limits" in names:
            self.focus_limits(y, w, compact_size if compact else focus_size, limits, weekly)
        if "tokens" in names:
            tl = s["limits"][0]
            pct = 100 * a["tokens"] / tl if tl else 0
            off = read_official(now)
            if off and "5h" in off:
                pct = off["5h"][0]
            offset = 2 * focus_size + 2
            pct_s = f"{pct:.1f}%"
            # the percentage always shows; the numbers shorten, then go
            detail = ""
            note = official_note()
            opts = ((f"of 5h limit" + (f", {note}" if note else ""), "of 5h limit", "5h") if off and "5h" in off else
                    (f"{a['tokens']:,} / {tl:,} tokens", f"{a['tokens']:,} / {tl:,}"))
            for d in opts:
                if offset + len(pct_s) + 3 + len(d) <= w - 2:
                    detail = d
                    break
            line_w = len(pct_s) + (3 + len(detail) if detail else 0)
            tx = max(0, (w - line_w - offset) // 2)
            self.gauge(y, tx, pct / 100, self.level(pct), size=focus_size)
            self.put(y + focus_size // 2, tx + offset, pct_s, self.level(pct) | self.BOLD)
            if detail:
                self.put(y + focus_size // 2, tx + offset + len(pct_s) + 3, detail, self.DIM)
            y += focus_size + gap

        if "usage" in names:
            size = 3 if compact else row_size
            offset = size * 2 + 2
            show_detail = W >= lab + offset + 9 + max(len(r[3]) for r in rows)
            for name, used, limit, detail in rows:
                pct = 100 * used / limit if limit else 0
                mid = y + size // 2
                self.put(mid, x0, name, self.BOLD)
                self.gauge(y, x0 + lab, pct / 100, self.level(pct), size=size)
                self.put(mid, x0 + lab + offset, f"{pct:5.1f}%", self.level(pct) | self.BOLD)
                if show_detail:
                    self.put(mid, x0 + W - len(detail), detail, self.DIM)
                if name == "7d limit" and weekly:
                    self.put(mid + 1, x0, "reset in", self.DIM)
                    self.put(mid + 1, x0 + lab + offset, weekly, self.DIM)
                y += size
            y += gap

        if "extras" in names:
            tl, cl, _ = s["limits"]
            total_t = sum(a["models"].values()) or 1
            parts = sorted(a["models"].items(), key=lambda kv: -kv[1])
            self.put(y, x0, "models", self.BOLD)
            mx = x0 + lab
            for fam, n in parts:
                t = f"{fam} {100 * n / total_t:.0f}%"
                self.put(y, mx, t)
                mx += len(t) + 3
            y += step
            cost_rate = s["cost_rate"]
            self.put(y, x0, "burn", self.BOLD)
            burn = f"{s['burn']:,.0f} tokens/min"
            if lab + len(burn) + 4 + 11 <= W and self.source == "claude":
                burn += f"    ${cost_rate:.3f}/min"
            self.put(y, x0 + lab, burn)
            y += step
            mins = []
            off = read_official(now)
            if off and "5h" in off:
                # average pace of the real 5h % so far in this window
                pct = off["5h"][0]
                elapsed = (now - a["start"]).total_seconds() / 60
                if pct > 0 and elapsed > 1:
                    mins.append(max(0.0, 100 - pct) / (pct / elapsed))
            elif s["burn"] > 0:
                mins.append(max(0, tl - a["tokens"]) / s["burn"])
            if cost_rate > 0 and cl and not (off and "5h" in off):
                mins.append(max(0, cl - a["cost"]) / cost_rate)
            self.put(y, x0, "runs out", self.BOLD)
            if mins:
                out = now + timedelta(minutes=min(mins))
                if out >= a["end"]:
                    self.put(y, x0 + lab, "not before the reset", self.OK)
                else:
                    self.put(y, x0 + lab, f"around {self.clock(out, False)}", self.BAD | self.BOLD)
            else:
                self.put(y, x0 + lab, "-", self.DIM)

        if footer:
            keys = KEYS_LONG
            if len(keys) > W:
                keys = KEYS_SHORT
            self.put(h - 1, x0, keys, self.DIM)
            if time.time() < self.notice[1]:
                self.put(h - 1, x0 + len(keys) + 3, self.notice[0], self.ACCENT | self.BOLD)
            elif "header" in names:
                off = read_official(now)
                note = official_note()
                src = ((f"limits: official, {note}" if note else "limits: official") if off and "5h" in off else
                       "limits: plan" if self.args.plan in PLANS and self.source == "claude" else "limits: your P90")
                if x0 + len(keys) + 3 + len(src) <= x0 + W:
                    self.put(h - 1, x0 + W - len(src), src, self.DIM)
        if not self.panel_mode:
            scr.refresh()

    def draw_panels(self, panels):
        main = self.main
        main.erase()
        h, w = main.getmaxyx()
        count = len(panels)
        footer = int(h >= 6)
        ph = h - footer
        horizontal = w >= 33 * count - 1 and w >= 1.6 * count * ph
        if self.layout != "auto":
            horizontal = self.layout == "landscape" and w >= count
        if ph < count and w >= count:
            horizontal = True
        span = w if horizontal else ph
        gap = int(span >= 3 * count - 1)
        usable = span - gap * (count - 1)
        regions = []
        for i in range(count):
            start = usable * i // count + gap * i
            size = usable * (i + 1) // count - usable * i // count
            if horizontal:
                regions.append((0, start, ph, size))
                if i and gap:
                    for y in range(ph):
                        self.put(y, start - 1, "│", self.DIM)
            else:
                regions.append((start, 0, size, w))
                if i and gap:
                    self.put(start - 1, 0, "─" * w, self.DIM)
        self.panel_mode = True
        try:
            for p, (y, x, rh, rw) in zip(panels, regions):
                if not rh or not rw:
                    continue
                self.use(p)
                try:
                    self.scr = main.derwin(rh, rw, y, x)
                except curses.error:
                    continue
                self.draw()
        finally:
            self.scr, self.panel_mode = main, False
        if footer:
            keys = KEYS_LONG
            x0 = 2 if w > 40 else 0
            if len(keys) > w - x0 - 1:
                keys = KEYS_SHORT
            self.put(h - 1, x0, keys, self.DIM)
            if time.time() < self.notice[1]:
                self.put(h - 1, x0 + len(keys) + 3, self.notice[0], self.ACCENT | self.BOLD)
        main.refresh()

    def usage_rows(self, official):
        a = self.snap["active"]
        tl, cl, ml = self.snap["limits"]
        detail = official_note() or "official"
        off_rows = [(f"{name} limit", pct, 100, detail) for name, (pct, _) in official.items()]
        if "5h" in official:
            # real numbers known: hide the local estimates
            return off_rows
        rows = [("cost", a["cost"], cl, f"${a['cost']:.2f} / ${cl:.2f}")] if self.source == "claude" else []
        rows += [("tokens", a["tokens"], tl, f"{a['tokens']:,} / {tl:,}"),
                ("messages", a["msgs"], ml, f"{a['msgs']} / {ml}")]
        return rows + off_rows

    def visible(self):
        now = datetime.now(timezone.utc)
        def active(panel):
            if panel["source"] in ("copilot", "antigravity"):
                return bool(panel["usage"].sessions)
            window = panel["snap"]["active"]
            return window and window["end"] > now

        return [p for p in self.panels if active(p)]

    def run(self):
        self.refresh_all(force=True)
        curses.wrapper(self.display)

    def draw_idle(self):
        self.scr.erase()
        h, w = self.scr.getmaxyx()
        title = "Waiting for a session"
        hint = f"Watching {self.mode}  ·  q quit"
        missing = [p["source"] for p in self.panels if not p["usage"].found()]
        lines = [title, hint]
        if missing:
            lines.extend(textwrap.wrap(missing_message(missing), max(1, w - 1)))
        top = max(0, (h - len(lines)) // 2)
        for i, line in enumerate(lines):
            self.put(top + i, max(0, (w - len(line)) // 2), line,
                     self.DIM if i else self.ACCENT | self.BOLD)
        self.scr.refresh()

    def display(self, scr):
        self.setup_screen(scr)
        while True:
            self.refresh_all()
            visible = self.visible()
            if not visible:
                self.draw_idle()
            elif len(visible) > 1:
                self.draw_panels(visible)
            else:
                self.use(visible[0])
                self.draw()
            self.auto_fit()
            k = self.scr.getch()
            if k in (ord("q"), ord("Q"), 27):
                return
            if k == curses.KEY_RESIZE:
                self.resized()
                self.scr.clear()
            if k in (ord("r"), ord("R")):
                self.refresh_all(force=True)
            elif k in (ord("t"), ord("T")):
                self.h24 = not self.h24
            elif k in (ord("f"), ord("F")):
                self.focus = not self.focus
                self.scr.clear()            # full repaint on layout change
            elif k in (ord("b"), ord("B"), ord("p"), ord("P")):
                self.switch_display(k)
            elif k in (ord("c"), ord("C")):
                self.next_theme()
            elif k in (ord("a"), ord("A")):
                self.toggle_auto_size()
            elif k in (ord("s"), ord("S")):
                self.next_source()
            elif k in (ord("+"), ord("=")):
                self.resize_window(1)
            elif k in (ord("-"), ord("_")):
                self.resize_window(-1)
            elif ord("0") <= k <= ord("3"):
                first = ord("0") if self.layout == "portrait" else ord("1")
                if k >= first:
                    self.resize_window(preset=k - first)


def missing_message(names):
    labels = {"claude": "Claude Code", "codex": "Codex", "copilot": "GitHub Copilot",
              "antigravity": "Antigravity"}
    return "No data found yet for " + ", ".join(labels[n] for n in names) + "."


def once_line(source, args, data=None):
    """The --once summary for one tool."""
    u = make_usage(source, data, "once")
    u.reload()
    prefix = f"Plan: {subscription(u)}  "
    if source == "copilot":
        if not u.sessions:
            return None
        label, clock, details = u.lines(datetime.now(timezone.utc))
        if u.quota:
            pct, kind = u.quota
            details.append(f"{pct:.1f}% monthly {kind} left")
        return (prefix if u.plan else "") + "  ".join([label.removeprefix("COPILOT  ").lower(), clock, *details])
    if source == "antigravity":
        if not u.sessions:
            return None
        label, clock, details = u.lines(datetime.now(timezone.utc))
        return (prefix if u.plan else "") + "  ".join([label.removeprefix("ANTIGRAVITY").strip().lower() or "open", clock, *details])
    now = datetime.now(timezone.utc)
    blocks = build_blocks(u.entries)
    tl, cl, ml = limits_for(args.plan, blocks, now)
    blocks, off = apply_official(blocks, u.entries, now)
    a = blocks[-1] if blocks and blocks[-1]["end"] > now else None
    if not a:
        return None
    left = int((a["end"] - now).total_seconds())
    weekly = weekly_left(off or {}, now)
    suffix = f"  7d reset in {weekly}" if weekly else ""
    if off and "5h" in off:
        note = official_note()
        return prefix + (f"reset in {left // 3600}:{left % 3600 // 60:02d}  "
                + "  ".join(f"{n} limit {p:.0f}%" for n, (p, _) in off.items())
                + (f"  ({note})" if note else "") + suffix)
    return prefix + (f"reset in {left // 3600}:{left % 3600 // 60:02d}  "
            + (f"cost ${a['cost']:.2f}/${cl:.2f} ({100 * a['cost'] / cl:.0f}%)  " if source == "claude" else "")
            + f"tokens {a['tokens']:,}/{tl:,}  messages {a['msgs']}/{ml}"
            + "".join(f"  {n} limit {p:.0f}%" for n, (p, _) in (off or {}).items()) + suffix)


def main():
    ap = argparse.ArgumentParser(description="Quiet terminal monitor for Claude Code, Codex, GitHub Copilot CLI and Antigravity CLI usage.")
    ap.add_argument("--source", choices=MODES, default="all",
                    help="which tool to watch (default: all)")
    ap.add_argument("--copilot", dest="source", action="store_const", const="copilot", help="watch GitHub Copilot CLI")
    ap.add_argument("--antigravity", "--agy", dest="source", action="store_const", const="antigravity",
                    help="watch Google Antigravity CLI (agy)")
    ap.add_argument("--all", dest="source", action="store_const", const="all", help="watch every tool")
    ap.add_argument("--codex", dest="source", action="store_const", const="codex", help="same as --source codex")
    ap.add_argument("--claude", dest="source", action="store_const", const="claude", help="same as --source claude")
    ap.add_argument("--both", dest="source", action="store_const", const="both",
                    help="watch Claude Code and Codex at the same time (same as --source both)")
    ap.add_argument("--plan", default="custom", choices=["custom", *PLANS],
                    help="limits to compare against (default: custom = P90 of your past sessions)")
    ap.add_argument("--tz", default=None, help="IANA timezone, e.g. Asia/Manila (default: system)")
    ap.add_argument("--24h", dest="h24", action="store_true", help="24-hour clock")
    ap.add_argument("--theme", choices=list(THEMES), default=None,
                    help="colour theme (default: last one picked with the c key)")
    ap.add_argument("--focus", action="store_true", help="start in focus mode with timer and usage limits (f key toggles)")
    ap.add_argument("--themes", action="store_true", help="list colour themes and exit")
    ap.add_argument("--data", default=None,
                    help="logs folder for a single tool")
    ap.add_argument("--once", action="store_true", help="print a one-line summary and exit")
    ap.add_argument("--no-hook", action="store_true", help="skip automatic Claude status line installation")
    ap.add_argument("--remove-hook", action="store_true", help="restore the previous Claude status line and disable installation")
    ap.add_argument("--statusline-hook", nargs="?", const="null", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.statusline_hook is not None:
        return statusline_hook(json.loads(args.statusline_hook))

    if args.themes:
        print("  ".join(THEMES))
        return
    cfg = load_config()
    try:
        if args.remove_hook:
            manage_hook(remove=True)
            cfg["auto_hook"] = False
            atomic_write(CONFIG_FILE.resolve(), (json.dumps(cfg, indent=2) + "\n").encode())
            return
        if (not args.no_hook and not args.data and cfg.get("auto_hook", True)
                and cli_path("claude")
                and manage_hook()):
            print("ccwatch installed the Claude status line hook (undo with --remove-hook).", file=sys.stderr)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"ccwatch could not update Claude hook settings: {exc}", file=sys.stderr)
        if args.remove_hook:
            return 1

    if args.theme:
        cfg = load_config()
        cfg["theme"] = args.theme
        save_config(cfg)
    else:
        args.theme = load_config().get("theme", "default")
    if args.tz:
        from zoneinfo import ZoneInfo
        args.tzinfo = ZoneInfo(args.tz)
        args.tzname = args.tz
    else:
        args.tzinfo = datetime.now().astimezone().tzinfo
        args.tzname = datetime.now().astimezone().tzname()

    interactive = sys.stdin.isatty() and sys.stdout.isatty() and os.getenv("TERM") not in (None, "", "dumb")
    if interactive and not args.once:
        try:
            curses.setupterm()
        except curses.error:
            interactive = False
    if args.once or not interactive:
        names = GROUPS.get(args.source, (args.source,))
        missing = []
        printed = False
        for n in names:
            line = once_line(n, args, args.data if len(names) == 1 else None)
            if line is None:
                if not SOURCE["usage"].found():
                    missing.append(n)
                continue
            printed = True
            print(f"{n:<12}{line}" if len(names) > 1 else line)
        if not printed and missing:
            print(missing_message(missing))
        return

    os.environ.setdefault("ESCDELAY", "25")
    try:
        View(args).run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
