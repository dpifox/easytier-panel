"""Durable traffic meters and panel retention settings."""
import datetime as dt
import json
import os
import re
import stat
import tempfile
import shutil
from pathlib import Path
import threading
import time

MIB = 1024 ** 2
CLEAN_LOCK = threading.Lock()
LABELS = set("brand welcome access security home nodes networks topology traffic communication settings users packages storage labels account bind config lans links quota activity monitor overview online incoming outgoing total install createNetwork createNode details events".split())
# default, minimum, maximum
DIAG_TABLES = dict(diag_nodes='node',diag_links='path',diag_focus='focus',diag_relay='relay',diag_events='event')
BOUNDS = {
    "node_days": (30,0,365), "node_rows": (150000,100,2000000),
    "path_days": (7,0,90), "path_rows": (50000,100,1000000),
    "focus_days": (7,0,90), "focus_rows": (60000,100,1000000),
    "relay_days": (7,0,90), "relay_rows": (50000,100,1000000),
    "event_days": (30,1,365), "event_rows": (50000,100,1000000),
    "database_mb": (int(os.getenv("DATABASE_MAX_SIZE_MB", "512")), 64, 8192),
    "cleanup_percent": (85, 50, 95),
    "traffic_days": (7, 1, 3650), "traffic_rows": (1000000, 100, 10000000),
    "audit_days": (180, 1, 3650), "audit_rows": (100000, 100, 1000000),
    "command_days": (30, 1, 3650), "command_rows": (50000, 100, 1000000),
    "revisions": (20, 1, 200),
    "map_days": (7,1,365), "map_rows": (20000,100,500000),
    "quality_hours": (24, 1, 24), "peer_days": (0, 0, 3650),
    "panel_log_mb": (10, 1, 256), "agent_log_mb": (0,0,4096),
    "upload_mb": (int(os.getenv("AGENT_PACKAGES_MAX_TOTAL_MB", "1024")), 100, 8192),
    "package_keep": (int(os.getenv("AGENT_PACKAGE_RETAIN_PER_TARGET", "2")), 1, 20),
    "managed_mb": (512, 100, 8192), "log_mb":(0,0,4096),
    "backup_mb": (0, 0, 131072), "backup_keep": (3, 1, 365),
    "interval_minutes": (5, 1, 1440)
}
DEFAULT = {key: max(low, min(high, val)) for key, (val, low, high) in BOUNDS.items()}
DEFAULT["auto"] = True


def read(con, key):
    row = con.execute("SELECT value FROM schema_meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else {}


def settings(con):
    return {**DEFAULT, **read(con, "storage")}


def write(con, key, value):
    con.execute("INSERT OR REPLACE INTO schema_meta(key,value) VALUES(?,?)", (key, json.dumps(value)))


def validate(data, kind):
    if kind == "labels":
        if any(k not in LABELS or not isinstance(v, str) or len(v) > 40 for k, v in data.items()):
            raise ValueError("名称最多 40 个字符，请检查字段")
        return {k: v.strip() for k, v in data.items() if v.strip()}
    if data.keys() - DEFAULT.keys() or type(data.get("auto", True)) is not bool:
        raise ValueError("清理设置格式错误")
    for key, val in data.items():
        if key != "auto":
            _, low, high = BOUNDS[key]
            if type(val) is not int or not low <= val <= high:
                raise ValueError(f"{key} 允许范围 {low}–{high}")
    return data


def migrate(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS meters(
        instance_id TEXT PRIMARY KEY REFERENCES node_instances(id) ON DELETE CASCADE,
        sampled_at TEXT NOT NULL, rx_bytes INTEGER NOT NULL, tx_bytes INTEGER NOT NULL,
        rx INTEGER NOT NULL, tx INTEGER NOT NULL, month TEXT NOT NULL,
        month_rx INTEGER NOT NULL, month_tx INTEGER NOT NULL, counters TEXT
    );
    CREATE TABLE IF NOT EXISTS quotas(
        machine_id TEXT NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
        network_id TEXT NOT NULL DEFAULT '', limit_bytes INTEGER NOT NULL,
        cycle TEXT NOT NULL, action TEXT NOT NULL, baseline INTEGER NOT NULL DEFAULT 0,
        reset_month TEXT NOT NULL DEFAULT '', PRIMARY KEY(machine_id, network_id)
    );
    CREATE INDEX IF NOT EXISTS idx_machine_network ON node_instances(machine_id,network_id);
    """)
    if not read(con, "meter_import"):
        con.execute("""INSERT OR IGNORE INTO meters
            SELECT s.instance_id,s.sampled_at,s.rx_bytes,s.tx_bytes,t.rx,t.tx,strftime('%Y-%m','now'),
                t.mrx,t.mtx,NULL FROM traffic_samples s JOIN (
                SELECT MAX(id) latest,SUM(rx_delta_bytes) rx,SUM(tx_delta_bytes) tx,
                SUM(CASE WHEN substr(sampled_at,1,7)=strftime('%Y-%m','now') THEN rx_delta_bytes ELSE 0 END) mrx,
                SUM(CASE WHEN substr(sampled_at,1,7)=strftime('%Y-%m','now') THEN tx_delta_bytes ELSE 0 END) mtx
                FROM traffic_samples GROUP BY instance_id) t ON s.id=t.latest""")
        write(con, "meter_import", True)


def delta(new, old):
    return new - old if new >= old else new


def record(con, iid, now, rx, tx, counters):
    prev = con.execute("SELECT * FROM meters WHERE instance_id=?", (iid,)).fetchone()
    elapsed = 0
    dr, ds = rx, tx
    if not isinstance(counters, dict) or len(counters) > 5000 or any(
            len(k) > 180 or not isinstance(v, list) or len(v) != 2 or
            any(type(n) is not int or not 0 <= n < 2**62 for n in v) for k,v in counters.items()):
        counters = None
    if prev:
        elapsed = max(0.1, (dt.datetime.fromisoformat(now)-dt.datetime.fromisoformat(prev["sampled_at"])).total_seconds())
        dr, ds = delta(rx, prev["rx_bytes"]), delta(tx, prev["tx_bytes"])
        if counters is not None and prev["counters"] is not None:
            old = json.loads(prev["counters"])
            dr, ds = (sum(delta(v[i], old.get(k, (0,0))[i]) for k,v in counters.items()) for i in (0,1))
    month = now[:7]
    monthly = prev and prev["month"] == month
    con.execute("INSERT OR REPLACE INTO meters VALUES(?,?,?,?,?,?,?,?,?,?)",
                (iid,now,rx,tx,dr+(prev["rx"] if prev else 0),ds+(prev["tx"] if prev else 0),
                 month,dr+(prev["month_rx"] if monthly else 0),ds+(prev["month_tx"] if monthly else 0),
                 json.dumps(counters) if counters is not None else None))
    con.execute("""INSERT INTO traffic_samples(instance_id,sampled_at,rx_bytes,tx_bytes,rx_rate_bps,
                tx_rate_bps,rx_delta_bytes,tx_delta_bytes,elapsed_secs) VALUES(?,?,?,?,?,?,?,?,?)""",
                (iid,now,rx,tx,dr*8/elapsed if elapsed else 0,ds*8/elapsed if elapsed else 0,dr,ds,elapsed))


def summary(con, team, machine=None):
    month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    args = (team, machine, machine)
    policies = {(q["machine_id"], q["network_id"]):dict(q) for q in con.execute(
        """SELECT q.* FROM quotas q JOIN machines m ON m.id=q.machine_id
           WHERE m.team_id=? AND (? IS NULL OR m.id=?)""", args)}
    groups = {}
    for row in con.execute("""SELECT m.id mid, i.network_id nid, i.id iid, b.rx,b.tx,b.month,b.month_rx,b.month_tx
            FROM machines m LEFT JOIN node_instances i ON i.machine_id=m.id LEFT JOIN meters b ON b.instance_id=i.id
            WHERE m.team_id=? AND (? IS NULL OR m.id=?)""", args):
        for nid in (["", row["nid"]] if row["nid"] else [""]):
            g = groups.setdefault((row["mid"], nid),dict(machine_id=row["mid"],network_id=nid,
                rx=0,tx=0,month_rx=0,month_tx=0,instances=[],limit_bytes=0,cycle="monthly",action="warn"))
            if row["iid"]:
                g["instances"].append(row["iid"])
                for k in ("rx","tx"):
                    g[k] += row[k] or 0
                    if row["month"] == month:
                        g["month_"+k] += row["month_"+k]
    for key,g in groups.items():
        g.update(policies.get(key, {}))
        g["total"] = g["rx"] + g["tx"]
        g["monthly"] = g["month_rx"] + g["month_tx"]
        base = g.get("baseline", 0) if g["cycle"] == "total" or g.get("reset_month") == month else 0
        g["used"] = max(0, g[g["cycle"]] - base)
        g["exceeded"] = 0 < g["limit_bytes"] <= g["used"]
    return list(groups.values())


def blocked(groups):
    over = [g for g in groups if g["exceeded"] and g["action"] == "pause"]
    return {"all": any(not g["network_id"] for g in over),
            "instances": sorted(i for g in over if g["network_id"] for i in g["instances"])}


def db_used(con):
    return (con.execute("PRAGMA page_count").fetchone()[0] -
            con.execute("PRAGMA freelist_count").fetchone()[0]) * con.execute("PRAGMA page_size").fetchone()[0]


def private_file(path, *, dir_fd=None):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        return
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise ValueError(f"文件类型、链接数或所有者异常 {path}")
        if stat.S_IMODE(info.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


def private_files(database):
    for suffix in ("", "-wal", "-shm", "-journal"):
        private_file(database.with_name(database.name + suffix))


BACKUP_FILE = re.compile(r"data-\d{8}-\d{6}(-\d{6})?\.(db|partial)(-wal|-shm|-journal)?")


def secure_backups(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & stat.S_ISVTX or folder.resolve() in (
                Path.home(), folder.resolve().parent):
            raise ValueError(f"请指定当前用户独占的备份目录 {folder}")
        if stat.S_IMODE(info.st_mode) != 0o700:
            # Never change a shared directory passed via BACKUP_DIR.
            if any(not BACKUP_FILE.fullmatch(name)
                   for name in os.listdir(fd)):
                raise ValueError(f"备份目录含其他文件，请先手动设置 0700 权限 {folder}")
            os.fchmod(fd, 0o700)
        for name in os.listdir(fd):
            if BACKUP_FILE.fullmatch(name):
                private_file(name, dir_fd=fd)
    finally:
        os.close(fd)


def rotate_log(folder, cfg):
    """Retain one private copy. Keep the active file descriptor used by the service."""
    log = folder / "panel.log"
    if log.is_symlink() or not log.is_file() or log.stat().st_size <= cfg["panel_log_mb"]*MIB:
        return
    private_file(log)
    with log.open("r+b") as current, tempfile.NamedTemporaryFile(dir=folder,delete=False) as previous:
        staged = Path(previous.name)
        try:
            shutil.copyfileobj(current, previous)
            previous.flush()
            os.replace(staged,folder / "panel.log.1")
            current.truncate(0)
        finally:
            staged.unlink(missing_ok=True)


def backups(folder):
    return sorted((p for p in folder.glob("data-*.db") if re.fullmatch(r"data-\d{8}-\d{6}(-\d{6})?\.db", p.name)
                   and p.is_file() and not p.is_symlink()), key=lambda p: p.stem, reverse=True)


def prune_incomplete(folder):
    """Only stale backup staging files bearing our exact timestamp pattern."""
    import fcntl
    count=0
    for p in folder.glob('data-*.partial'):
        if not re.fullmatch(r'data-\d{8}-\d{6}-\d{6}\.partial',p.name):continue
        try:
            info=p.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_nlink!=1 or
                    info.st_mtime>=time.time()-48*3600):continue
            if any(Path(str(p)+s).exists() for s in ('-wal','-shm','-journal')):continue
            fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if os.path.samestat(info,os.fstat(fd)) and os.path.samestat(info,p.lstat()):
                    p.unlink()
                    count+=1
            finally:os.close(fd)
        except (FileNotFoundError,BlockingIOError):continue
    return count


def prune_backups(folder, cfg):
    items = backups(folder)
    total = sum(p.stat().st_size for p in items)
    count = len(items)
    for p in reversed(items[1:]):
        if count <= cfg["backup_keep"] and (not cfg["backup_mb"] or total <= cfg["backup_mb"]*MIB):
            break
        total -= p.stat().st_size
        p.unlink(missing_ok=True)
        count -= 1
    return len(items)-count


def prune(con, folder, backup_dir, cfg, runtime=None, trigger="manual"):
    """Clean disposable history only. Keep current config, live work, counters and ACLs."""
    counts = {}
    now = dt.datetime.now(dt.timezone.utc)
    removed = []
    with con:
        con.execute("BEGIN IMMEDIATE")
        def delete(key, sql, params=()):
            n = con.execute(sql, params).rowcount
            counts[key] = counts.get(key,0)+n
            return n
        for table,prefix in DIAG_TABLES.items():
            cutoff=int(now.timestamp())-cfg[prefix+"_days"]*86400
            delete(table,f"DELETE FROM {table} WHERE stamp<=?",(cutoff,))
            delete(table,f"""DELETE FROM {table} WHERE rowid IN
                   (SELECT rowid FROM {table} ORDER BY stamp DESC,rowid DESC LIMIT -1 OFFSET ?)""",(cfg[prefix+"_rows"],))
        cutoff=int(now.timestamp())-cfg["map_days"]*86400
        for table in ("mapping_events","mapping_samples"):
            delete("mapping",f"DELETE FROM {table} WHERE stamp<?",(cutoff,))
            delete("mapping",f"DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table} ORDER BY stamp DESC,rowid DESC LIMIT -1 OFFSET ?)",(cfg["map_rows"],))
        delete("quality","DELETE FROM link_history WHERE bucket<=?",(int(now.timestamp())-cfg["quality_hours"]*3600,))
        if cfg["peer_days"]:
            delete("peers","DELETE FROM peer_snapshots WHERE observed_at<?",
                   ((now-dt.timedelta(days=cfg["peer_days"])).isoformat(timespec="seconds"),))
        delete("login","DELETE FROM login_guard WHERE expires<=?",(time.time(),))
        for table, column, key, cond in (
                ("traffic_samples", "sampled_at", "traffic", "1"),
                ("audit_events", "created_at", "audit", "1"),
                ("agent_commands", "completed_at", "command", "status IN ('failed','succeeded')")):
            delete(key, f"DELETE FROM {table} WHERE {cond} AND {column} < ?",
                        ((now-dt.timedelta(days=cfg[key+"_days"])).isoformat(timespec="seconds"),))
            order = "completed_at DESC,rowid DESC" if key=="command" else "rowid DESC"
            delete(key, f"""DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table}
                        WHERE {cond} ORDER BY {order} LIMIT -1 OFFSET ?)""", (cfg[key+"_rows"],))
        delete("configs","""DELETE FROM configs WHERE id IN (SELECT id FROM
            (SELECT c.id,ROW_NUMBER() OVER(PARTITION BY c.instance_id
             ORDER BY (c.version=i.config_version) DESC,c.version DESC) AS n FROM configs c
             JOIN node_instances i ON i.id=c.instance_id) WHERE n>?)""",(cfg["revisions"],))
        rows = con.execute("""SELECT * FROM (SELECT id,storage_name,size_bytes,
            ROW_NUMBER() OVER(PARTITION BY team_id,target ORDER BY created_at DESC,rowid DESC) AS n
            FROM agent_packages) WHERE n>1 ORDER BY n DESC""").fetchall()
        size = con.execute("SELECT COALESCE(SUM(size_bytes),0) FROM agent_packages").fetchone()[0]
        for row in rows:
            if row["n"] > cfg["package_keep"] or size > cfg["upload_mb"]*MIB:
                con.execute("DELETE FROM agent_packages WHERE id=?", (row["id"],))
                size -= row["size_bytes"]
                removed.append(folder / row["storage_name"])
        # Under storage pressure discard old samples first, then completed jobs and audit history.
        ceiling = cfg["database_mb"]*MIB*cfg["cleanup_percent"]//100
        if db_used(con) >= ceiling:
            for table,key,cond in (*[(n,n,"1") for n in ("diag_links","diag_relay","diag_focus","diag_nodes","diag_events")],("mapping_events","mapping","1"),("mapping_samples","mapping","1"),("traffic_samples","traffic","1"),("link_history","quality","1"),
                                   ("agent_commands","command","status IN ('failed','succeeded')"),("audit_events","audit","1")):
                order = "stamp" if table in DIAG_TABLES else {"link_history":"bucket","agent_commands":"completed_at"}.get(table,"rowid")
                while db_used(con) > ceiling*0.9:
                    if not delete(key,f"""DELETE FROM {table} WHERE rowid IN (SELECT rowid FROM {table}
                                         WHERE {cond} ORDER BY {order} LIMIT 5000)"""):
                        break
        result = {"rows":sum(counts.values()),"by_type":counts,"uploaded":len(removed),"trigger":trigger}
    for path in removed:
        if path.parent == folder:
            path.unlink(missing_ok=True)
    result["incomplete"] = prune_incomplete(backup_dir)
    result["backups"] = prune_backups(backup_dir, cfg)
    result["managed"] = runtime.prune() if runtime is not None else 0
    result["packages"] = result["uploaded"] + result["managed"]
    result["time"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    result["pressure"] = db_used(con) >= ceiling
    with con:
        write(con, "last_cleanup", result)
    con.execute("PRAGMA wal_checkpoint(PASSIVE)")
    return result
