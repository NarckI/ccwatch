# ccwatch

A quiet terminal monitor for Claude Code usage. It reads the local Claude Code
logs (`~/.claude/projects`), groups usage into 5-hour windows and shows the time
left until the window resets as a big digital clock. No emojis or icons.

```
ccwatch                 # live view (custom limits = P90 of your past windows)
ccwatch --plan max5     # compare against fixed plan limits (pro, max5, max20)
ccwatch --24h           # 24-hour clock
ccwatch --once          # one-line summary, for scripts
ccwatch --focus         # clock only (f key toggles)
ccwatch --theme amber   # colour theme (see --themes for the list)
```

Keys: `q` quit, `r` reload now, `t` switch 12/24-hour, `c` next colour theme, `f` focus mode (big clock without seconds, plus a token line).
The clock grows with the window; in a small window the info rows are hidden before the clock shrinks.
The last theme you pick is saved in `~/.config/ccwatch/config.json`.

Python 3.9+, standard library only. `./install.sh` links it to `~/.local/bin/ccwatch`.
