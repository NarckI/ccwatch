# ccwatch

A quiet terminal monitor for Claude Code and Codex usage. It reads the local
Claude Code logs (`~/.claude/projects`) or Codex session logs (`~/.codex/sessions`), groups usage into 5-hour windows and shows the time
left until the window resets as a big digital clock. No emojis or icons.

```
ccwatch                 # watch Claude Code and Codex together
ccwatch --claude --plan max5     # compare against fixed plan limits (pro, max5, max20)
ccwatch --24h           # 24-hour clock
ccwatch --once          # one-line summary, for scripts
ccwatch --focus         # clock only (f key toggles)
ccwatch --theme amber   # colour theme (see --themes for the list)
ccwatch --codex         # watch Codex only
ccwatch --both          # Claude Code and Codex at the same time
```

Keys: `q` quit, `r` reload now, `t` switch 12/24-hour, `c` next colour theme, `f` focus mode (big clock without seconds, plus a token line), `s` switch between Claude Code, Codex and both.
The clock grows with the window; in a small window the info rows are hidden before the clock shrinks.
For Codex signed in with ChatGPT, the real 5-hour and weekly limits come straight from its session logs.
Only tools with an active local usage window or an ongoing official five-hour countdown appear. If none are active, ccwatch exits silently. This also applies to `--once`.

With both active, the two sit side by side in a wide terminal and one above the other otherwise; `--once` prints a line for each.
Each launch defaults to both tools. The last theme is saved in `~/.config/ccwatch/config.json`.

Python 3.9+, standard library only. `./install.sh` links it to `~/.local/bin/ccwatch`.

Plans come from Claude Code’s local subscription metadata and the latest Codex rate limits. Missing plans display as Unknown. `--plan` only sets Claude comparison limits.
