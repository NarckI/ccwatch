# ccwatch

A quiet terminal monitor for Claude Code, Codex, GitHub Copilot CLI and Google Antigravity CLI usage. It reads the local
Claude Code logs (`~/.claude/projects`) or Codex session logs (`~/.codex/sessions`), groups usage into 5-hour windows and shows the time
left until the window resets as a big digital clock. No emojis or icons.

## No setup needed

Run `./ccwatch.py` with Python 3.9+ on a Unix-like system with curses. Use your usual signed-in CLIs. No packages, jq or config edits are required. Optional `./install.sh` creates `~/.local/bin/ccwatch` as a link to this checkout and warns if that directory is outside PATH.

When ccwatch finds Claude Code, it backs up existing `settings.json` beside the original and installs a Python status line on first launch. It keeps any existing command's input and output intact and leaves existing `claude-monitor/statusline` captures alone. A private copy of the script in `~/.claude-monitor/statusline/` works even if you move the checkout. Only the reported `rate_limits` go into `latest.json`. Official 5-hour and weekly gauges appear when Claude Code next sends those limits. Until then ccwatch uses local estimates.

- `--no-hook` skips installation for this run. Custom `--data` runs also skip it.
- `--remove-hook` restores the previous status line and turns off automatic installation. Set `"auto_hook": true` to re-enable it or `false` to opt out before first launch.

## Automatic data discovery

ccwatch merges compatible records from every location it finds. It checks again while running, so you can start ccwatch before your first session. Symlinks to the same directory or log count once.

- It starts with Claude Code projects in `~/.claude/projects`, Codex sessions and archives in `~/.codex`, Copilot CLI sessions in `~/.copilot/session-state`, and Antigravity CLI metadata in `~/.gemini/antigravity-cli`.
- It also checks `~/.config`, `~/.local/share`, `~/.local/state`, macOS `~/Library/Application Support`, Flatpak homes under `~/.var/app/*` and Snap homes under `~/snap/*/{current,common}`.
- Existing `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `COPILOT_HOME`, `ANTIGRAVITY_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` values add locations. Claude hook installation uses only `CLAUDE_CONFIG_DIR` or its default `~/.claude`.
- In VS Code, VS Code Insiders, Cursor and VSCodium, ccwatch checks known extensions' global, profile and workspace storage and extension host logs. Only compatible usage records count. Copilot still needs an open CLI session, and Antigravity still uses the running CLI for activity and quota.

To inspect one folder in isolation, use a single tool flag with `--data`, for example `ccwatch --codex --data ~/sample/sessions --once`. This skips discovery, hook installation and live account queries.

## Screenshots

![Claude focus view with a reset countdown and five-hour and weekly usage gauges](screenshots/focus.png)

The usage figures and plan are sample data.

## Usage

```
ccwatch                 # watch every tool
ccwatch --claude --plan max5     # compare against fixed plan limits (pro, max5, max20)
ccwatch --24h           # 24-hour clock
ccwatch --once          # one-line summary, for scripts
ccwatch --focus         # timer and usage limits (f key toggles)
ccwatch --theme amber   # colour theme (see --themes for the list)
ccwatch --codex         # watch Codex only
ccwatch --copilot       # watch GitHub Copilot CLI only
ccwatch --antigravity   # watch Antigravity CLI (agy) only; --agy for short
ccwatch --both          # Claude Code and Codex at the same time
```

Press `b` to switch usage and quota gauges between circles and bars. The session timeline keeps its moving marker.
Press `p` to cycle through automatic layout, portrait and landscape. Portrait stacks tool panels and, when space permits, the two focus limits. Landscape puts panels side by side. Both settings are saved with the theme.

Keys: `q` quit, `r` reload now, `t` switch 12/24-hour, `c` next colour theme, `f` focus mode (AI tool and detected plan above the timer, with 5h and 7d gauges when both are available and a weekly countdown when the reset time is known), `s` cycle through active tools and groups, `-` / `+` shrink or grow the terminal window to the next preset (`1` small, `2` medium, `3` large; sized for the number of tools shown; requires a terminal that allows window resizing).
The window follows the chosen size automatically: when a tool starts or goes idle, or you change the layout with `p`, ccwatch resizes the terminal to the same preset for the new panel count (for example medium for one tool becomes medium for two). Resizing the window by hand stops this until you pick a size again; `a` turns auto size off or on (saved).
In portrait, `0` selects mini (33×15) and `1` selects small (33×28) regardless of the number of tools. Press `-` from small to reach mini.

The clock grows with the window; in a small window the info rows are hidden before the clock shrinks.
For Codex signed in with ChatGPT, the real 5-hour and weekly limits come straight from its session logs.
Copilot appears only while the CLI session registry and a live process lock indicate an open session. The timer counts down to the first day of the next month at 00:00 UTC. Tokens excluding cache reads, calls and estimated AI credits cover the full history of the open conversations, including resumed work. Credit estimates use reported nano-AI units divided by one billion. The CLI's account.getQuota supplies the remaining monthly percentage when available, refreshed every minute. Custom data folders skip account queries. IDE chats are outside this integration.
Antigravity appears while an interactive or print-mode `agy` process is running (its own subcommands such as `agy usage` or `agy server` do not count). Its conversations are stored as protobuf, so there are no token counts; instead ccwatch runs `agy usage --json` every two minutes and shows the bucket that runs out first (weekly on Free and AI Plus, 5-hour and weekly on AI Pro and Ultra). The clock counts down to that bucket's reset; a bucket that is still full with its reset a whole window away has not started yet, so the clock counts up from opening instead.

Only tools with an open Copilot CLI or Antigravity session, an active local usage window or an ongoing official five-hour countdown appear. If none are active, ccwatch stays open and automatically shows sessions as they appear. Press `q` to quit. When nothing is active, the waiting screen and `--once` name tools with missing data. A missing tool is normal and `--once` exits successfully. Redirected or unsupported terminals also use this mode.

In automatic layout with multiple active tools, panels sit side by side in a wide terminal and one above the other otherwise; `--once` prints a line for each.

## Optional preferences

Each launch defaults to all four tools. Preferences live in `$XDG_CONFIG_HOME/ccwatch/config.json` (default `~/.config/ccwatch/config.json`). Existing preferences at the default location still load if the XDG file is absent.

Claude and Codex plans come from local subscription metadata and rate limits. Missing plans display as Unknown. `--plan` only sets Claude comparison limits. Copilot and Antigravity show a label when their local config or quota response contains a plan name. Otherwise the label is omitted. Optional `"copilot_plan": "Student"` and `"antigravity_plan": "Plus"` preferences override detection without changing quotas.
