# ccwatch

A quiet terminal monitor for Claude Code, Codex, GitHub Copilot CLI and Google Antigravity CLI usage. It reads the local
Claude Code logs (`~/.claude/projects`) or Codex session logs (`~/.codex/sessions`), groups usage into 5-hour windows and shows the time
left until the window resets as a big digital clock. No emojis or icons.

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

Keys: `q` quit, `r` reload now, `t` switch 12/24-hour, `c` next colour theme, `f` focus mode (AI tool and detected plan above the timer, with 5h and 7d gauges when both are available and a weekly countdown when the reset time is known), `s` cycle through active tools and groups, `-` / `+` shrink or grow the terminal window to the next preset (`1` small, `2` medium, `3` large; sized for the number of tools shown; works in GNOME Terminal, xterm and Konsole, not when the window is maximized or tiled).
The window follows the chosen size automatically: when a tool starts or goes idle, or you change the layout with `p`, ccwatch resizes the terminal to the same preset for the new panel count (for example medium for one tool becomes medium for two). Resizing the window by hand stops this until you pick a size again; `a` turns auto size off or on (saved).
In portrait, `0` selects mini (33×15) and `1` selects small (33×28) regardless of the number of tools. Press `-` from small to reach mini.

The clock grows with the window; in a small window the info rows are hidden before the clock shrinks.
For Codex signed in with ChatGPT, the real 5-hour and weekly limits come straight from its session logs.
Copilot appears only while the CLI session registry and a live process lock indicate an open session. The timer counts down to the first day of the next month at 00:00 UTC (08:00 in Manila). Tokens excluding cache reads, calls and estimated AI credits cover the full history of the open conversations, including resumed work. Credit estimates use reported nano-AI units divided by one billion. The CLI's account.getQuota supplies the remaining monthly percentage when available, refreshed every minute. Custom data folders skip account queries. IDE chats are outside this integration.
Antigravity appears while an interactive or print-mode `agy` process is running (its own subcommands such as `agy usage` or `agy server` do not count). Its conversations are stored as protobuf, so there are no token counts; instead ccwatch runs `agy usage --json` every two minutes and shows the bucket that runs out first (weekly on Free and AI Plus, 5-hour and weekly on AI Pro and Ultra). The clock counts down to that bucket's reset; a bucket that is still full with its reset a whole window away has not started yet, so the clock counts up from opening instead.

Only tools with an open Copilot CLI or Antigravity session, an active local usage window or an ongoing official five-hour countdown appear. If none are active, ccwatch stays open and automatically shows sessions as they appear. Press `q` to quit. With `--once`, it still exits silently when idle.

In automatic layout with multiple active tools, panels sit side by side in a wide terminal and one above the other otherwise; `--once` prints a line for each.
To show plan names in timer headings and `--once`, add `"copilot_plan": "Student"` and `"antigravity_plan": "Plus"` to `~/.config/ccwatch/config.json`. These optional labels are manual. Update them when you change plans and restart ccwatch. Quotas still come from each CLI.

Each launch defaults to all three tools. The last theme is saved in `~/.config/ccwatch/config.json`.

Python 3.9+, standard library only. `./install.sh` links it to `~/.local/bin/ccwatch`.

Plans come from Claude Code’s local subscription metadata and the latest Codex rate limits. Missing plans display as Unknown. `--plan` only sets Claude comparison limits.
