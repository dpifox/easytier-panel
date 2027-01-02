#!/usr/bin/env python3
import datetime as dt
import fcntl
from contextlib import closing
import os
import shutil
import sqlite3
import sys
from pathlib import Path

os.umask(0o077)
root = Path(__file__).resolve().parent
# An installed copy must never pick up a calling shell's backup settings.
if (root.parent/".etcc").is_file() or os.environ.get("ET_NATIVE")=="1":
    base=root.parent if (root.parent/".etcc").is_file() else Path.cwd()
    if not (base/".etcc").is_file():
        raise SystemExit("找不到面板安装标记")
    data=base/"data"
    source=data/"data.db"
    backup_dir=data/"backups"
    for path in (data,source,backup_dir,data/"tmp",data/"data.db-wal",data/"data.db-shm",data/"data.db-journal"):
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink>1):
            raise SystemExit(f"备份路径存在异常链接 {path}")
    os.environ["SQLITE_TMPDIR"]=str(data/"tmp")
else:
    source=Path(os.environ.get("DATABASE_PATH",root.parent/"data/data.db"))
    backup_dir=Path(os.environ.get("BACKUP_DIR",source.parent/"backups"))
sys.path.insert(0, str((root if (root/"app").is_dir() else root.parent)/"app"))
import policy
if not source.exists():
    print(f"Database not found: {source}", file=sys.stderr); sys.exit(1)
policy.secure_backups(backup_dir)
source_size = source.stat().st_size + (Path(str(source)+"-wal").stat().st_size if Path(str(source)+"-wal").exists() else 0)
free = shutil.disk_usage(backup_dir).free
if free < source_size + 32*1024*1024:
    print(f"Not enough free space for backup: need about {source_size+32*1024*1024} bytes, have {free}", file=sys.stderr); sys.exit(2)
stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
target = backup_dir / f"data-{stamp}.db"
staging = target.with_suffix(".partial")
# Exclusive creation prevents following a pre-existing symlink or reusing stale data.
staging_fd=os.open(staging, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
try:
    fcntl.flock(staging_fd,fcntl.LOCK_EX)
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True, timeout=10)) as src:
        cfg = policy.settings(src) if src.execute("SELECT 1 FROM sqlite_master WHERE name='schema_meta'").fetchone() else policy.DEFAULT
        with closing(sqlite3.connect(staging, timeout=10)) as dst:
            src.backup(dst, pages=512, sleep=0.05)
            check = dst.execute("PRAGMA quick_check").fetchone()[0]
    if check != "ok":
        raise RuntimeError(f"Backup integrity check failed: {check}")
    policy.private_file(staging)
    staging.replace(target)
finally:
    os.close(staging_fd)
    staging.unlink(missing_ok=True)
if cfg["auto"]:
    policy.prune_backups(backup_dir, cfg)
print(f"Backup completed: {target} ({target.stat().st_size} bytes)")
