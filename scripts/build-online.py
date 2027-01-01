"""Regenerate both standalone launchers from one source file."""
from pathlib import Path

root = Path(__file__).resolve().parents[1]
source = (root/"scripts/release_manager.py").read_text()
header = r'''#!/usr/bin/env bash
# 使用 scripts/build-online.py 生成。可单独下载执行。
set -euo pipefail
umask 077
for python in /usr/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
  if [[ -x "$python" ]] && "$python" -I -B -c 'import tomllib,sqlite3,fcntl; from hashlib import scrypt' 2>/dev/null; then
    break
  fi
  python=""
done
if [[ -z "$python" ]]; then
  echo '需要 Linux、Bash 和 Python 3.11+（含 sqlite3、tomllib、hashlib.scrypt）。' >&2
  exit 1
fi
script_source="${BASH_SOURCE[0]:-}"
run_online() {
  # When Bash itself reads the script from a pipe, keep prompts on the terminal.
  if [[ -z "$script_source" && ! -t 0 ]]; then
    # /dev/tty can exist even when there is no controlling terminal (SSH/CI).
    # Never consume the script stream as answers or a password.
    if { : </dev/tty; } 2>/dev/null; then
      exec </dev/tty
    else
      exec </dev/null
    fi
  fi
  exec "$python" -I -B /dev/fd/3 @ACTION@ "$@" 3<<'ETCC_RELEASE_PY'
'''
for action in ("install","upgrade"):
    path = root/(action+"-online.sh")
    path.write_text(header.replace("@ACTION@",action)+source+'ETCC_RELEASE_PY\n}\nrun_online "$@"\n')
    path.chmod(0o755)
