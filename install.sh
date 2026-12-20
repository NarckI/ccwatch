#!/bin/sh
# Links ccwatch into ~/.local/bin so it runs as `ccwatch`.
set -e
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.local/bin"
ln -sf "$here/ccwatch.py" "$HOME/.local/bin/ccwatch"
echo "installed: $HOME/.local/bin/ccwatch"
case ":${PATH:-}:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo 'Warning: ~/.local/bin is not on PATH. Run ~/.local/bin/ccwatch or add it to PATH.' >&2 ;;
esac
