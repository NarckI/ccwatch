#!/bin/sh
# Links ccwatch into ~/.local/bin so it runs as `ccwatch`.
set -e
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.local/bin"
ln -sf "$here/ccwatch.py" "$HOME/.local/bin/ccwatch"
echo "installed: $HOME/.local/bin/ccwatch"
