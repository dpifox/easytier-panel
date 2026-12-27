#!/usr/bin/env bash
set -euo pipefail
for python in /usr/bin/python3 /usr/local/bin/python3; do
  if [[ -x "$python" ]] && "$python" -I -c 'import tomllib' 2>/dev/null; then
    exec "$python" -I -B "$(dirname "$0")/node.py" uninstall "$@"
  fi
done
echo '需要系统 Python 3.11+' >&2
exit 1
