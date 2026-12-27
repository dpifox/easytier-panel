#!/usr/bin/env bash
set -euo pipefail
umask 077
for python in /usr/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
  if [[ -x "$python" ]] && "$python" -I -B -c 'import tomllib,sqlite3,fcntl; from hashlib import scrypt' 2>/dev/null; then
    exec "$python" -I -B "$(dirname "$0")/panel.py" "$@"
  fi
done
echo '需要 Linux 和 Python 3.11+（含 sqlite3 和 hashlib.scrypt）。' >&2
exit 1
