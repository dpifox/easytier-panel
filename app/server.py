#!/usr/bin/env python3
"""easytier-panel. Includes a vendored WebSocket transport."""
from __future__ import annotations

import sys
import base64
import struct
import zlib
import os
import subprocess
import policy
import portmap
import control
import copy
import quality
import diagnostics
import login_security
import transport
from contextlib import closing
import access
import networks as managed
import datetime as dt
import email.policy
import hashlib
import hmac
import http.server
import ipaddress
import json
import mimetypes
import re
import secrets
import shutil
import signal
import sqlite3
import tarfile
import threading
import time
import tomllib
import urllib.parse
import uuid
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from easytier_runtime import CHANNELS, DIGEST, TARGETS, RuntimePackages

if os.environ.get("ET_CONFIG"):
    for key,value in access.read(access.path).items():
        if key in access.KEYS or key=="JWT_SECRET":
            os.environ[key]=value

def encode_logo(data):
    # Accept only fixed-size RGBA pixels. Never serve uploaded file bytes or metadata.
    size = 256
    if not isinstance(data, str) or len(data) != 4 * ((size * size * 4 + 2) // 3):
        raise ValueError("Logo 像素数据长度错误")
    try:
        pixels = base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError("Logo 编码无效") from None
    stride = size * 4
    if len(pixels) != size * stride or not any(pixels[3::4]):
        raise ValueError("Logo 必须是有效的非空图像")

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    rows = b"".join(bytes(1) + pixels[i:i+stride] for i in range(0, len(pixels), stride))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (bytes.fromhex("89504e470d0a1a0a") + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


APP_VERSION = "1.3.0"
NATIVE = os.getenv("ET_NATIVE")=="1"
STOP = threading.Event()
ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DB_PATH = Path(os.environ.get("DATABASE_PATH", ROOT.parent / "data/data.db"))
PACKAGE_DIR = Path(os.environ.get("AGENT_PACKAGES_DIR", ROOT.parent / "data/packages/agent"))
RUNTIME = RuntimePackages(PACKAGE_DIR / "managed", ROOT.parent, APP_VERSION)
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", ROOT.parent / "data/backups"))
PANEL_DOMAIN = os.environ.get("PANEL_DOMAIN", "").strip()
PUBLIC_BASE_URL = (
    f"https://{PANEL_DOMAIN}" if PANEL_DOMAIN else os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
)
BIND_ADDR = os.environ.get("BIND_ADDR", "127.0.0.1:8080")
JWT_SECRET = os.environ.get("JWT_SECRET", "")
TOKEN_TTL_HOURS = max(1, int(access.config()["TOKEN_TTL_HOURS"]))
MAX_BODY = 110 * 1024 * 1024
MAX_PACKAGE = 100 * 1024 * 1024
ROLES = ("owner", "admin", "operator", "viewer")
INSTANCE_COLUMNS = """id,bound,network_id,machine_id,instance_name,virtual_ipv4,reserved_ip,desired_state,observed_state,
                      p2p_policy,config_version,node_peer_id,telemetry_status,telemetry_error,last_telemetry_at"""
ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}
LOGIN_GUARD = login_security.Guard()
SECURITY = login_security.Settings.load({**os.environ, **access.read(access.path)})

if not JWT_SECRET:
    JWT_SECRET = secrets.token_hex(32)
    # Only used in development without an installed config.


def utcnow() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def uid() -> str:
    return str(uuid.uuid4())


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64udata(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    n, r, p = 2**14, 8, 1
    key = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${b64u(salt)}${b64u(key)}"


def password_verify(password: str, encoded: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = encoded.split("$")
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(password.encode(), salt=b64udata(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(actual, b64udata(expected))
    except Exception:
        return False


DUMMY_PASSWORD = password_hash(secrets.token_urlsafe(32))


def issue_token(user_id: str, token_version: int = 0) -> str:
    now = int(time.time())
    header = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64u(json.dumps({"sub": user_id, "tv": int(token_version), "iat": now, "exp": now + TOKEN_TTL_HOURS * 3600}, separators=(",", ":")).encode())
    signing = f"{header}.{payload}".encode()
    signature = hmac.new(JWT_SECRET.encode(), signing, hashlib.sha256).digest()
    return f"{header}.{payload}.{b64u(signature)}"


def verify_token(token: str) -> dict | None:
    try:
        header, payload, signature = token.split(".")
        signing = f"{header}.{payload}".encode()
        expected = hmac.new(JWT_SECRET.encode(), signing, hashlib.sha256).digest()
        if not hmac.compare_digest(expected, b64udata(signature)):
            return None
        claims = json.loads(b64udata(payload))
        if int(claims.get("exp", 0)) <= int(time.time()):
            return None
        if not claims.get("sub"):
            return None
        return {"sub": str(claims["sub"]), "tv": int(claims.get("tv", 0))}
    except Exception:
        return None


def db_connect() -> sqlite3.Connection:
    if NATIVE:
        con = sqlite3.connect("file:data/data.db?mode=rw", uri=True, timeout=5, isolation_level="DEFERRED")
    else:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=5, isolation_level="DEFERRED")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=5000")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA wal_autocheckpoint=1000")
    con.execute("PRAGMA journal_size_limit=16777216")
    try:
        page_size = con.execute("PRAGMA page_size").fetchone()[0]
        con.execute(f"PRAGMA max_page_count={max(1, policy.settings(con)['database_mb'] * policy.MIB // page_size)}")
    except sqlite3.DatabaseError:
        pass
    return con


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    PACKAGE_DIR.mkdir(parents=True, exist_ok=True)
    if NATIVE:
        DB_PATH.parent.chmod(0o700)
        policy.private_file(access.path)
    policy.secure_backups(BACKUP_DIR)
    policy.private_files(DB_PATH)

    con = sqlite3.connect(DB_PATH, timeout=5)
    policy.private_files(DB_PATH)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("PRAGMA foreign_keys=ON")
    schema = r"""
    CREATE TABLE IF NOT EXISTS users (
      id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
      display_name TEXT NOT NULL, password_hash TEXT NOT NULL,
      created_at TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0,
      token_version INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS login_guard (
      ip TEXT PRIMARY KEY, failures TEXT NOT NULL, blocked_until REAL NOT NULL, expires REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_login_expiry ON login_guard(expires);
    CREATE TABLE IF NOT EXISTS schema_meta (
      key TEXT PRIMARY KEY, value TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS teams (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, created_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS team_members (
      team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      role TEXT NOT NULL CHECK(role IN ('owner','admin','operator','viewer')),
      created_at TEXT NOT NULL, PRIMARY KEY(team_id,user_id)
    );
    CREATE TABLE IF NOT EXISTS networks (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', network_name TEXT NOT NULL,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(team_id,network_name)
    );
    CREATE TABLE IF NOT EXISTS share_plans (
      a TEXT REFERENCES networks(id) ON DELETE CASCADE, b TEXT REFERENCES networks(id) ON DELETE CASCADE,
      PRIMARY KEY(a,b)
    );
    CREATE TABLE IF NOT EXISTS machines (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      name TEXT NOT NULL, hostname TEXT NOT NULL DEFAULT '', os TEXT NOT NULL DEFAULT '',
      agent_status TEXT NOT NULL DEFAULT 'unpaired', last_seen_at TEXT, created_at TEXT NOT NULL,
      agent_token_hash TEXT, pairing_code_hash TEXT, pairing_expires_at TEXT,
      agent_version TEXT NOT NULL DEFAULT '', core_version TEXT NOT NULL DEFAULT '', cli_version TEXT NOT NULL DEFAULT '', core_running INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS node_instances (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      network_id TEXT NOT NULL REFERENCES networks(id) ON DELETE CASCADE,
      machine_id TEXT NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
      instance_name TEXT NOT NULL, virtual_ipv4 TEXT, desired_state TEXT NOT NULL DEFAULT 'stopped',
      observed_state TEXT NOT NULL DEFAULT 'unknown', p2p_policy TEXT NOT NULL DEFAULT 'auto',
      config_version INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
      node_peer_id TEXT, telemetry_status TEXT NOT NULL DEFAULT 'unknown', telemetry_error TEXT, last_telemetry_at TEXT,
      UNIQUE(machine_id,instance_name)
    );
    CREATE TABLE IF NOT EXISTS configs (
      id TEXT PRIMARY KEY, instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
      version INTEGER NOT NULL, toml TEXT NOT NULL, created_by TEXT REFERENCES users(id), created_at TEXT NOT NULL,
      UNIQUE(instance_id,version)
    );
    CREATE TABLE IF NOT EXISTS traffic_samples (
      id INTEGER PRIMARY KEY AUTOINCREMENT, instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
      sampled_at TEXT NOT NULL, rx_bytes INTEGER NOT NULL, tx_bytes INTEGER NOT NULL,
      rx_rate_bps REAL NOT NULL DEFAULT 0, tx_rate_bps REAL NOT NULL DEFAULT 0,
      rx_delta_bytes INTEGER NOT NULL DEFAULT 0, tx_delta_bytes INTEGER NOT NULL DEFAULT 0, elapsed_secs REAL NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS peer_snapshots (
      instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE, peer_id TEXT NOT NULL,
      ipv4 TEXT NOT NULL DEFAULT '', hostname TEXT NOT NULL DEFAULT '', next_hop_peer_id TEXT,
      cost INTEGER NOT NULL DEFAULT 0, mode TEXT NOT NULL DEFAULT 'unknown', tunnel_type TEXT, nat_type TEXT,
      latency_ms REAL, loss_rate REAL, rx_bytes INTEGER NOT NULL DEFAULT 0, tx_bytes INTEGER NOT NULL DEFAULT 0,
      rx_packets INTEGER NOT NULL DEFAULT 0, tx_packets INTEGER NOT NULL DEFAULT 0, version TEXT,
      observed_at TEXT NOT NULL, PRIMARY KEY(instance_id,peer_id)
    );
    CREATE TABLE IF NOT EXISTS agent_commands (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      machine_id TEXT NOT NULL REFERENCES machines(id) ON DELETE CASCADE,
      instance_id TEXT REFERENCES node_instances(id) ON DELETE SET NULL,
      command_type TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending',
      result_json TEXT NOT NULL DEFAULT '{}', created_by TEXT REFERENCES users(id), created_at TEXT NOT NULL,
      claimed_at TEXT, completed_at TEXT
    );
    CREATE TABLE IF NOT EXISTS agent_packages (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      version TEXT NOT NULL, target TEXT NOT NULL, file_name TEXT NOT NULL, storage_name TEXT NOT NULL,
      sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, uploaded_by TEXT NOT NULL REFERENCES users(id), created_at TEXT NOT NULL,
      has_core INTEGER NOT NULL DEFAULT 0, has_cli INTEGER NOT NULL DEFAULT 0,
      core_version TEXT NOT NULL DEFAULT '', cli_version TEXT NOT NULL DEFAULT '', manifest_json TEXT NOT NULL DEFAULT '{}',
      UNIQUE(team_id,version,target)
    );
    CREATE TABLE IF NOT EXISTS audit_events (
      id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT REFERENCES teams(id) ON DELETE SET NULL,
      actor_user_id TEXT REFERENCES users(id) ON DELETE SET NULL, action TEXT NOT NULL,
      resource_type TEXT NOT NULL, resource_id TEXT, detail_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS lan_segments (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      network_id TEXT NOT NULL REFERENCES networks(id) ON DELETE CASCADE,
      gateway_instance_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
      name TEXT NOT NULL, cidr TEXT NOT NULL, mapped_cidr TEXT,
      notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      UNIQUE(network_id,name)
    );
    CREATE TABLE IF NOT EXISTS network_links (
      id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
      name TEXT NOT NULL, network_a_id TEXT NOT NULL REFERENCES networks(id) ON DELETE CASCADE,
      network_b_id TEXT NOT NULL REFERENCES networks(id) ON DELETE CASCADE,
      gateway_instance_a_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
      gateway_instance_b_id TEXT NOT NULL REFERENCES node_instances(id) ON DELETE CASCADE,
      policy TEXT NOT NULL CHECK(policy IN ('isolated','allowlist','full')),
      allowed_cidrs_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'design_only',
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      applied_at TEXT, last_error TEXT, last_result_json TEXT NOT NULL DEFAULT '{}',
      CHECK(network_a_id <> network_b_id)
    );
    CREATE TABLE IF NOT EXISTS network_link_snapshots (
      link_id TEXT PRIMARY KEY REFERENCES network_links(id) ON DELETE CASCADE,
      original_a_toml TEXT NOT NULL, original_b_toml TEXT NOT NULL,
      applied_a_sha256 TEXT NOT NULL, applied_b_sha256 TEXT NOT NULL,
      original_a_version INTEGER NOT NULL, original_b_version INTEGER NOT NULL,
      created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_networks_team ON networks(team_id);
    CREATE INDEX IF NOT EXISTS idx_machines_team ON machines(team_id);
    CREATE INDEX IF NOT EXISTS idx_instances_network ON node_instances(network_id);
    CREATE INDEX IF NOT EXISTS idx_traffic_instance_time ON traffic_samples(instance_id,sampled_at,id);
    CREATE INDEX IF NOT EXISTS idx_commands_instance_type ON agent_commands(instance_id,command_type);
    CREATE INDEX IF NOT EXISTS idx_commands_machine_status ON agent_commands(machine_id,status,created_at);
    CREATE INDEX IF NOT EXISTS idx_packages_team_target ON agent_packages(team_id,target,created_at);
    CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_events(created_at,id);
    CREATE INDEX IF NOT EXISTS idx_lans_network ON lan_segments(network_id,created_at);
    CREATE INDEX IF NOT EXISTS idx_links_team ON network_links(team_id,created_at);
    """
    con.executescript(schema)
    con.executescript("""CREATE TRIGGER IF NOT EXISTS block_busy_node BEFORE INSERT ON agent_commands
      WHEN EXISTS (SELECT 1 FROM agent_commands WHERE machine_id=NEW.machine_id AND command_type='uninstall' AND status IN ('running','pending'))
      BEGIN SELECT RAISE(ABORT,'节点正在卸载'); END;""")
    con.executescript("""CREATE TRIGGER IF NOT EXISTS block_upgrading_node BEFORE INSERT ON agent_commands
      WHEN EXISTS (SELECT 1 FROM agent_commands WHERE machine_id=NEW.machine_id AND command_type='upgrade_agent' AND status IN ('pending','running'))
      BEGIN SELECT RAISE(ABORT,'节点正在升级，请稍后重试'); END;""")
    policy.migrate(con)
    control.migrate(con)
    portmap.migrate(con)
    diagnostics.migrate(con)
    RUNTIME.limit = policy.settings(con)["managed_mb"] * policy.MIB
    # Backward-compatible schema upgrades for databases created by v0.6.0.
    upgrades = {
        "networks":{"default_peers":"TEXT NOT NULL DEFAULT '[]'","cidr":"TEXT NOT NULL DEFAULT ''","network_secret":"TEXT NOT NULL DEFAULT ''"},
        "node_instances":{"reserved_ip":"TEXT NOT NULL DEFAULT ''","bound":"INTEGER NOT NULL DEFAULT 1"},
        "users": {"token_version": "INTEGER NOT NULL DEFAULT 0"},
        "agent_commands":{"claim_key":"TEXT"},
        "machines": {"agent_url":"TEXT NOT NULL DEFAULT ''","can_upgrade":"INTEGER NOT NULL DEFAULT 0","transport":"TEXT NOT NULL DEFAULT ''","can_retire":"INTEGER NOT NULL DEFAULT 0","notes":"TEXT NOT NULL DEFAULT ''", "cli_version": "TEXT NOT NULL DEFAULT ''"},
        "agent_packages": {
            "has_core": "INTEGER NOT NULL DEFAULT 0",
            "has_cli": "INTEGER NOT NULL DEFAULT 0",
            "core_version": "TEXT NOT NULL DEFAULT ''",
            "cli_version": "TEXT NOT NULL DEFAULT ''",
            "manifest_json": "TEXT NOT NULL DEFAULT '{}'",
        },
        "network_links": {
            "applied_at": "TEXT",
            "last_error": "TEXT",
            "last_result_json": "TEXT NOT NULL DEFAULT '{}'",
        },
    }
    for table, columns in upgrades.items():
        present = {row[1] for row in con.execute(f"PRAGMA table_info({table})").fetchall()}
        for column, declaration in columns.items():
            if column not in present:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ip_reserve ON node_instances(network_id,reserved_ip) WHERE reserved_ip<>''")
    # v0.6.0 accidentally swapped the network_name and description insert values.
    # Reverse the stored columns once when upgrading an existing v0.6 database.
    marker = con.execute("SELECT value FROM schema_meta WHERE key='v0.7-network-column-fix'").fetchone()
    if not marker:
        if con.execute("SELECT COUNT(*) FROM networks").fetchone()[0] > 0:
            con.execute("UPDATE networks SET network_name=description, description=network_name")
        con.execute("INSERT INTO schema_meta(key,value) VALUES('v0.7-network-column-fix','applied')")
    con.commit()
    check = con.execute("PRAGMA quick_check").fetchone()[0]
    if check != "ok":
        con.close()
        raise RuntimeError(f"SQLite integrity check failed: {check}")
    page_size = con.execute("PRAGMA page_size").fetchone()[0]
    max_pages = max(1, policy.settings(con)["database_mb"] * policy.MIB // page_size)
    actual_max = con.execute(f"PRAGMA max_page_count={max_pages}").fetchone()[0]
    current_pages = con.execute("PRAGMA page_count").fetchone()[0]
    if current_pages > actual_max:
        con.close()
        raise RuntimeError("Existing SQLite database exceeds DATABASE_MAX_SIZE_MB; increase the limit or prune data first")
    con.close()


def audit(con: sqlite3.Connection, team_id: str | None, actor: str | None, action: str, resource_type: str, resource_id: str | None = None, detail: dict | None = None) -> None:
    con.execute(
        "INSERT INTO audit_events(team_id,actor_user_id,action,resource_type,resource_id,detail_json,created_at) VALUES(?,?,?,?,?,?,?)",
        (team_id, actor, action, resource_type, resource_id, json.dumps(detail or {}, ensure_ascii=False), utcnow()),
    )


def team_for_user(con: sqlite3.Connection, user_id: str) -> tuple[str, str] | None:
    row = con.execute("SELECT team_id,role FROM team_members WHERE user_id=? ORDER BY created_at LIMIT 1", (user_id,)).fetchone()
    return (row["team_id"], row["role"]) if row else None


def has_role(con: sqlite3.Connection, user_id: str, team_id: str, roles: tuple[str, ...] | list[str]) -> bool:
    row = con.execute("SELECT role FROM team_members WHERE user_id=? AND team_id=?", (user_id, team_id)).fetchone()
    return bool(row and row["role"] in roles)


def safe_json(value: Any) -> Any:
    if isinstance(value, sqlite3.Row):
        return dict(value)
    return value


def simple_config(data):
    """Only offer visual editing if every setting is representable."""
    if set(data) - {"instance_name","ipv4","dhcp","listeners","network_identity","peer","flags"}:
        return None
    identity, flags = data.get("network_identity"), data.get("flags",{})
    if not isinstance(identity,dict) or set(identity)-{"network_name","network_secret"} or not identity.get("network_name"):
        return None
    if not isinstance(flags,dict) or set(flags)-{"disable_p2p","dev_name"} or type(flags.get("disable_p2p",False)) is not bool:
        return None
    if type(data.get("dhcp",True)) is not bool or data.get("dhcp",not data.get("ipv4")) != (not data.get("ipv4")):
        return None
    if "dev_name" in flags and not re.fullmatch(r"et[0-9a-f]{8}",str(flags["dev_name"])): return None
    peers, listeners = data.get("peer",[]), data.get("listeners",[])
    if not isinstance(peers,list) or not isinstance(listeners,list) or any(not isinstance(p,dict) or set(p)!={"uri"} for p in peers):
        return None
    values = [data.get("instance_name",""),data.get("ipv4",""),*identity.values(),*listeners,*(p["uri"] for p in peers)]
    if any(not isinstance(v,str) or "\n" in v or "\r" in v for v in values):
        return None
    return data


def parse_config(text):
    if not isinstance(text,str) or not text.strip() or len(text.encode()) > 1024*1024:
        raise ApiError(400,"TOML 不能为空且不能超过 1 MiB")
    try:
        return tomllib.loads(text)
    except ValueError as exc:
        raise ApiError(400,f"TOML 语法错误：{exc}")


def normalize_agent_config(text: str, instance_id: str, instance_name: str) -> str:
    """Mirror the Agent's top-level identity normalization for stable hashes."""
    tomllib.loads(text)
    kept = []
    current_table = None
    for line in text.splitlines():
        header = re.match(r"^\s*(\[\[?[^\]]+\]\]?)\s*(?:#.*)?$", line)
        if header:
            current_table = header.group(1)
        if current_table is None and re.match(r"^\s*(instance_id|instance_name)\s*=", line):
            continue
        kept.append(line)
    prefix = f"instance_id = {json.dumps(instance_id)}\ninstance_name = {json.dumps(instance_name)}\n\n"
    normalized = prefix + "\n".join(kept).lstrip("\n") + "\n"
    tomllib.loads(normalized)
    return normalized


def set_toml_flag(text: str, key: str, value: bool) -> str:
    lines = text.splitlines()
    start = next((i for i,line in enumerate(lines) if re.match(r"^\s*\[flags\]\s*(?:#.*)?$", line)), -1)
    if start < 0:
        if lines and lines[-1].strip(): lines.append("")
        lines.extend(["[flags]", f"{key} = {'true' if value else 'false'}"])
        return "\n".join(lines) + "\n"
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r"^\s*\[\[?[^\]]+\]\]?\s*(?:#.*)?$", lines[i]):
            end = i
            break
    key_re = re.compile(r"^\s*" + re.escape(key) + r"\s*=")
    for i in range(start + 1, end):
        if key_re.match(lines[i]):
            lines[i] = f"{key} = {'true' if value else 'false'}"
            return "\n".join(lines) + "\n"
    lines.insert(end, f"{key} = {'true' if value else 'false'}")
    return "\n".join(lines) + "\n"


def add_proxy_networks(text: str, cidrs: list[str]) -> str:
    parsed = tomllib.loads(text)
    existing = set()
    current = parsed.get("proxy_network", [])
    if isinstance(current, dict): current = [current]
    if isinstance(current, list):
        for item in current:
            if isinstance(item, dict) and item.get("cidr"):
                existing.add(str(item["cidr"]))
    additions = [cidr for cidr in sorted(set(cidrs)) if cidr not in existing]
    if not additions:
        return text if text.endswith("\n") else text + "\n"
    lines = text.rstrip().splitlines()
    for cidr in additions:
        lines.extend(["", "[[proxy_network]]", f"cidr = {json.dumps(cidr)}"])
    result = "\n".join(lines) + "\n"
    tomllib.loads(result)
    return result


def config_interconnect_details(text: str) -> tuple[str, ipaddress.IPv4Network]:
    config = tomllib.loads(text)
    flags = config.get("flags") if isinstance(config.get("flags"), dict) else {}
    dev_name = str(flags.get("dev_name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", dev_name):
        raise ValueError("两个网关配置都必须在 [flags] 中设置合法的 dev_name（最多 15 个字符）")
    if flags.get("no_tun") is True:
        raise ValueError(f"TUN 模式已关闭：{dev_name}")
    ipv4 = config.get("ipv4")
    if config.get("dhcp") is True:
        raise ValueError("跨主网互通暂不支持 DHCP 网关地址，请配置静态 IPv4")
    if flags.get("use_smoltcp") is True:
        raise ValueError("跨主网互通需要系统 TUN 转发，请关闭 use_smoltcp")
    if not isinstance(ipv4, str) or "/" not in ipv4:
        raise ValueError("跨主网互通要求两个网关都配置带前缀长度的静态 ipv4，例如 10.20.0.1/24")
    try:
        interface = ipaddress.ip_interface(ipv4)
    except ValueError as exc:
        raise ValueError(f"网关 IPv4 配置无效：{ipv4}") from exc
    if not isinstance(interface, ipaddress.IPv4Interface):
        raise ValueError("自动互通目前只支持 IPv4 overlay")
    return dev_name, interface.network


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "easytier-panel"
    sys_version = ""

    def version_string(self) -> str:
        return "easytier-panel"

    def security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")

    def log_message(self, fmt: str, *args: Any) -> None:
        message = fmt % args
        message = re.sub(r"([?&]token=)[^\s&]+", r"\1[redacted]", message)
        source = getattr(self, "client_ip", self.client_address[0])
        print(f"[{utcnow()}] {source} {message}", flush=True)

    def do_OPTIONS(self) -> None:
        # The UI is same-origin behind the user's reverse proxy; do not reflect arbitrary CORS origins.
        self.send_response(204)
        self.security_headers()
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self) -> None: self.dispatch()
    def do_POST(self) -> None: self.dispatch()
    def do_PUT(self) -> None: self.dispatch()
    def do_DELETE(self) -> None: self.dispatch()

    def send_json(self, status: int, data: Any) -> None:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if status==429 and isinstance(data, dict) and data.get("retry_after"):
            self.send_header("Retry-After", str(data["retry_after"]))
        if status==200 and self.path=="/api/machines":
            # Existing dashboard refresh also picks up a panel upgraded in another tab.
            self.send_header("X-ETCC-Version", APP_VERSION)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        self.end_headers()
        self.wfile.write(payload)

    def send_bytes(self, status: int, payload: bytes, content_type: str, filename: str | None = None, extra: dict[str, str] | None = None) -> None:
        self.send_payload_headers(status, len(payload), content_type, filename, extra)
        self.wfile.write(payload)

    def send_payload_headers(self, status: int, length: int, content_type: str,
                             filename: str | None = None, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.security_headers()
        if filename:
            clean = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
            self.send_header("Content-Disposition", f'attachment; filename="{clean}"')
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def read_body(self, limit: int = MAX_BODY) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Invalid Content-Length")
        if length < 0 or length > limit:
            raise ApiError(413, "Request body too large")
        return self.rfile.read(length) if length else b""

    def json_body(self, limit=MAX_BODY) -> dict:
        raw = self.read_body(limit)
        try:
            value = json.loads(raw or b"{}")
        except Exception:
            raise ApiError(400, "Invalid JSON body")
        if not isinstance(value, dict):
            raise ApiError(400, "JSON body must be an object")
        return value

    def multipart_body(self) -> tuple[dict[str, str], tuple[str, bytes] | None]:
        raw = self.read_body(MAX_PACKAGE + 1024 * 1024)
        content_type = self.headers.get("Content-Type", "")
        message = BytesParser(policy=email.policy.default).parsebytes(
            b"MIME-Version: 1.0\r\nContent-Type: " + content_type.encode("ascii", "ignore") + b"\r\n\r\n" + raw
        )
        fields: dict[str, str] = {}
        upload = None
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            data = part.get_payload(decode=True) or b""
            filename = part.get_filename()
            if filename:
                upload = (filename, data)
            else:
                fields[name] = data.decode("utf-8", "replace")
        return fields, upload

    def current_user(self, con: sqlite3.Connection) -> tuple[str, sqlite3.Row]:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise ApiError(401, "Missing bearer token")
        claims = verify_token(auth[7:].strip())
        if not claims:
            raise ApiError(401, "Invalid or expired token")
        user_id = claims["sub"]
        user = con.execute("SELECT id,email,display_name,disabled,token_version FROM users WHERE id=?", (user_id,)).fetchone()
        if not user or user["disabled"] or int(user["token_version"]) != int(claims["tv"]):
            raise ApiError(401, "User is disabled or session has been revoked")
        return user_id, user

    def require_team_role(self, con: sqlite3.Connection, user_id: str, roles: tuple[str, ...] | list[str]) -> str:
        membership = team_for_user(con, user_id)
        if not membership:
            raise ApiError(403, "No team membership")
        team_id, role = membership
        if role not in roles:
            raise ApiError(403, "Insufficient permission")
        return team_id

    def agent_machine(self, con: sqlite3.Connection) -> sqlite3.Row:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            raise ApiError(401, "Missing Agent bearer token")
        token_hash = hashlib.sha256(auth[7:].strip().encode()).hexdigest()
        machine = con.execute("SELECT * FROM machines WHERE agent_token_hash=?", (token_hash,)).fetchone()
        if not machine:
            raise ApiError(401, "Invalid Agent token")
        return machine

    def audit_actor(self, con: sqlite3.Connection, user_id: str, action: str, resource_type: str, resource_id: str | None = None, detail: dict | None = None) -> None:
        membership = team_for_user(con, user_id)
        audit(con, membership[0] if membership else None, user_id, action, resource_type, resource_id, detail)

    def dispatch(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        query = urllib.parse.parse_qs(parsed.query)
        method = self.command
        try:
            # Keep node provisioning, heartbeats and health probes independent of admin IPs.
            if not path.startswith("/agent/v1/") and path not in ("/install.sh", "/install.ps1", "/uninstall.sh", "/health"):
                self.security = SECURITY
                try:
                    self.client_ip = self.security.client(self.client_address[0], self.headers)
                except ValueError:
                    raise ApiError(403, "此来源无权访问管理面板，请检查 IP 白名单及反向代理")
            if path=="/agent/v1/ws" and method=="GET":
                with closing(db_connect()) as db:
                    machine=self.agent_machine(db)
                    if transport.config(db,machine['team_id'])['mode']!='auto':
                        raise ApiError(409,"Polling only")
                try: self.agent_source=SECURITY.identify(self.client_address[0],self.headers)['client_ip']
                except ValueError: self.agent_source=None
                transport.serve(self,db_connect,machine,STOP,ApiError)
                return
            if method == "GET" and path == "/uninstall.sh":
                self.send_bytes(200, agent_uninstaller().encode(), "text/x-shellscript; charset=utf-8", "uninstall-agent.sh")
                return
            if method == "GET" and path == "/health":
                self.send_json(200, {"status": "ok", "version": APP_VERSION})
                return
            if method == "GET" and path == "/api/setup-status":
                con = db_connect()
                try:
                    self.send_json(200, {"initialized": con.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0, "version": APP_VERSION, "labels":policy.read(con,"labels"), "logo_version":policy.read(con,"logo_version").get("id","")})
                finally:
                    con.close()
                return
            if method == "GET" and path == "/logo.png":
                with closing(db_connect()) as con:
                    logo = policy.read(con, "panel_logo")
                if not logo:
                    raise ApiError(404, "未设置自定义 Logo")
                self.send_bytes(200, base64.b64decode(logo["png"]), "image/png")
                return
            if method == "GET" and path == "/":
                index = STATIC / "index.html"
                self.send_bytes(200, index.read_bytes(), "text/html; charset=utf-8")
                return
            if method == "GET" and path.startswith("/static/"):
                name = path.removeprefix("/static/")
                if "/" in name or name in ("", ".", ".."):
                    raise ApiError(404, "Not found")
                file = STATIC / name
                if not file.is_file():
                    raise ApiError(404, "Not found")
                self.send_bytes(200, file.read_bytes(), mimetypes.guess_type(str(file))[0] or "application/octet-stream")
                return

            con = db_connect()
            try:
                if method == "POST" and path == "/api/bootstrap":
                    self.api_bootstrap(con); return
                if method == "GET" and path == "/api/auth/challenge":
                    self.send_json(*LOGIN_GUARD.attempt(con, self.client_ip, self.security.values, None, None,
                                                        query.get("refresh") == ["1"]))
                    return
                if method == "POST" and path == "/api/auth/login":
                    self.api_login(con); return
                if path=="/agent/v1/retire" and method=="POST":
                    self.receipt(con);return
                if path=="/install.ps1" and method=="GET":
                    self.windows_script(con,query); return
                if method == "GET" and path == "/install.sh":
                    self.install_script(con, query); return
                if method == "GET" and path == "/agent/v1/install/package":
                    self.download_agent_package(con, query); return
                if path.startswith("/agent/v1/"):
                    self.agent_api(con, path, method); return
                user_id, user = self.current_user(con)
                if path=="/api/diagnostics":
                    return self.api_diagnostics(con,user_id,method,query)
                if path == "/api/mappings":
                    return self.api_mappings(con,user_id,method,query)
                if path == "/api/quality" and method=="GET":
                    team=self.require_team_role(con,user_id,ROLES)
                    con.execute("BEGIN")
                    data=quality.snapshot(con,team)
                    data["alerts"]=diagnostics.notifications(con,team,int(time.time()))
                    return self.send_json(200,data)
                control_match=re.fullmatch(r"/api/networks/([^/]+)/control(?:/(secret|preview|apply|portal|reply))?",path)
                if control_match:
                    try:
                        return self.api_control(con,user_id,*control_match.groups(),method,query)
                    except (ValueError,TypeError,KeyError,AttributeError,IndexError) as exc:
                        raise ApiError(400,str(exc) if isinstance(exc,ValueError) else "参数格式错误，请检查输入")

                if path == "/api/agent-uninstall" and method == "GET":
                    self.require_team_role(con,user_id,("owner","admin","operator"))
                    url = PUBLIC_BASE_URL + "/uninstall.sh" if PUBLIC_BASE_URL else ""
                    self.send_json(200,{"url":url,"command":f"curl -fsSL {sh_quote(url)} | sudo bash" if url else ""})
                    return
                if path == "/api/me" and method == "GET":
                    membership = team_for_user(con, user_id)
                    team_name = ""
                    role = ""
                    if membership:
                        team = con.execute("SELECT name FROM teams WHERE id=?", (membership[0],)).fetchone()
                        team_name = team["name"] if team else ""
                        role = membership[1]
                    self.send_json(200, {"id": user_id, "email": user["email"], "display_name": user["display_name"], "team_name": team_name, "role": role})
                    return
                if path == "/api/networks":
                    self.api_networks(con, user_id, method); return
                if path == "/api/lan-segments":
                    self.api_lan_segments(con, user_id, method); return
                if path == "/api/network-links":
                    self.api_network_links(con, user_id, method); return
                if path == "/api/network-design" and method == "GET":
                    self.api_network_design(con, user_id); return
                m = re.fullmatch(r"/api/lan-segments/([^/]+)/snippet", path)
                if m and method == "GET":
                    self.api_lan_snippet(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/lan-segments/([^/]+)", path)
                if m and method == "DELETE":
                    self.api_delete_lan_segment(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/network-links/([^/]+)/apply", path)
                if m and method == "POST":
                    self.api_apply_network_link(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/network-links/([^/]+)/remove", path)
                if m and method == "POST":
                    self.api_remove_network_link(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/network-links/([^/]+)", path)
                if m and method == "DELETE":
                    self.api_delete_network_link(con, user_id, m.group(1)); return
                if path=="/api/system/communication":
                    self.communication(con,user_id,method);return
                match=re.fullmatch(r"/api/machines/([^/]+)(/uninstall)?",path)
                if match and ((not match[2] and method=="DELETE") or (match[2] and method=="POST")):
                    self.retire(con,user_id,match[1],method=="DELETE");return
                if path == "/api/machines":
                    self.api_machines(con, user_id, method); return
                if path == "/api/users":
                    self.api_users(con, user_id, method); return
                if path=="/api/me/profile" and method=="PUT":
                    team,role=team_for_user(con,user_id)
                    body=self.json_body()
                    display=str(body.get("display_name","")).strip()
                    name=str(body.get("team_name","")).strip()
                    if not 1<=len(display)<=80 or ("team_name" in body and not 1<=len(name)<=100):
                        raise ApiError(400,"请检查显示名称和团队名称")
                    if "team_name" in body and role!="owner":raise ApiError(403,"只有 Owner 可修改团队名称")
                    with con:
                        con.execute("UPDATE users SET display_name=? WHERE id=?",(display,user_id))
                        if name: con.execute("UPDATE teams SET name=? WHERE id=?",(name,team))
                        audit(con,team,user_id,"update","profile",user_id)
                    self.send_json(200,{"status":"saved"}); return
                if path == "/api/me/password" and method == "POST":
                    self.api_change_password(con, user_id); return
                if path == "/api/agent-packages":
                    self.api_packages(con, user_id, method); return
                if path in ("/api/system/security", "/api/system/security/unblock", "/api/system/security/preview","/api/system/security/logout-all"):
                    self.api_security(con, user_id, path, method); return
                if path == "/api/system/access":
                    self.api_access(con,user_id,method); return
                if path == "/api/system/easytier":
                    self.api_easytier_settings(con, user_id, method); return
                if path in ("/api/system/storage","/api/system/labels"):
                    self.api_settings(con,user_id,path.rsplit("/",1)[1],method); return
                if path == "/api/system/storage/cleanup" and method == "POST":
                    team = self.require_team_role(con,user_id,("owner",))
                    with policy.CLEAN_LOCK:
                        result = policy.prune(con,PACKAGE_DIR,BACKUP_DIR,policy.settings(con),RUNTIME)
                    with con:
                        audit(con,team,user_id,"cleanup","storage",None,result)
                    self.send_json(200,result); return
                if path == "/api/trend" and method == "GET":
                    team = self.require_team_role(con,user_id,ROLES)
                    since = (dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=23)).replace(minute=0,second=0,microsecond=0)
                    rows = con.execute("""SELECT substr(t.sampled_at,1,13) hour,SUM(t.rx_delta_bytes) rx,
                        SUM(t.tx_delta_bytes) tx FROM traffic_samples t JOIN node_instances i ON t.instance_id=i.id
                        WHERE i.team_id=? AND t.sampled_at>=? GROUP BY hour""",(team,since.isoformat()))
                    data = {r["hour"]:dict(r) for r in rows}
                    hours = [(since+dt.timedelta(hours=i)).isoformat()[:13] for i in range(24)]
                    self.send_json(200,[data.get(h,{"hour":h,"rx":None,"tx":None}) for h in hours]); return
                if path == "/api/usage" and method == "GET":
                    team = self.require_team_role(con,user_id,ROLES)
                    self.send_json(200,policy.summary(con,team)); return
                m = re.fullmatch(r"/api/machines/([^/]+)/quota",path)
                if m and method == "PUT":
                    self.api_quota(con,user_id,m[1]); return
                m = re.fullmatch(r"/api/(machines|networks)/([^/]+)",path)
                if m and method == "PUT":
                    self.api_edit(con,user_id,m[1],m[2]); return
                if path == "/api/topology" and method == "GET":
                    self.api_topology(con, user_id); return
                if path == "/api/instances" and method == "GET":
                    team_id = self.require_team_role(con, user_id, ROLES)
                    rows = con.execute(
                        f"SELECT {INSTANCE_COLUMNS} FROM node_instances WHERE team_id=? ORDER BY created_at DESC,id",
                        (team_id,),
                    )
                    self.send_json(200, [dict(row) for row in rows]); return
                m = re.fullmatch(r"/api/networks/([^/]+)/instances", path)
                if m:
                    self.api_instances(con, user_id, m.group(1), method); return
                m = re.fullmatch(r"/api/instances/([^/]+)/binding",path)
                if m and method == "PUT":
                    self.api_binding(con,user_id,m[1]); return
                m = re.fullmatch(r"/api/instances/([^/]+)/config", path)
                if m:
                    self.api_config(con, user_id, m.group(1), method); return
                m = re.fullmatch(r"/api/instances/([^/]+)/deploy", path)
                if m and method == "POST":
                    self.api_deploy(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/instances/([^/]+)/traffic", path)
                if m and method == "GET":
                    self.api_traffic(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/instances/([^/]+)/peers", path)
                if m and method == "GET":
                    self.api_peers(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/machines/([^/]+)/install-link", path)
                if m and method == "POST":
                    self.api_install_link(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/machines/([^/]+)/actions", path)
                if m and method == "POST":
                    self.api_machine_action(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/machines/([^/]+)/commands", path)
                if m and method == "GET":
                    self.api_machine_commands(con, user_id, m.group(1)); return
                m = re.fullmatch(r"/api/agent-packages/([^/]+)", path)
                if m and method == "DELETE":
                    self.api_delete_package(con, user_id, m.group(1)); return
                raise ApiError(404, "API endpoint not found")
            finally:
                con.close()
        except ApiError as exc:
            self.send_json(exc.status, {"error": exc.message})
        except sqlite3.IntegrityError as exc:
            self.send_json(409, {"error": f"Database constraint: {exc}"})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            print(f"[{utcnow()}] ERROR {type(exc).__name__}: {exc}", flush=True)
            try:
                self.send_json(500, {"error": "Internal server error"})
            except Exception:
                pass

    def api_bootstrap(self, con: sqlite3.Connection) -> None:
        body = self.json_body()
        email = str(body.get("username") or body.get("email", "")).strip().lower()
        display = str(body.get("display_name", "")).strip() or "团队管理员"
        password = str(body.get("password", ""))
        team_name = str(body.get("team_name", "")).strip() or "我的团队"
        if not re.fullmatch(r"(?:[a-z0-9_][a-z0-9_.-]{2,63}|[^\s@]+@[^\s@]+\.[^\s@]+)", email):
            raise ApiError(400, "请输入有效用户名或邮箱")
        if len(password) < 12:
            raise ApiError(400, "初始管理员密码至少 12 位")
        user_id, team_id = uid(), uid()
        try:
            con.execute("BEGIN IMMEDIATE")
            if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
                con.rollback()
                raise ApiError(409, "Bootstrap is already completed")
            con.execute("INSERT INTO users(id,email,display_name,password_hash,created_at) VALUES(?,?,?,?,?)", (user_id,email,display,password_hash(password),utcnow()))
            con.execute("INSERT INTO teams(id,name,created_by,created_at) VALUES(?,?,?,?)", (team_id,team_name,user_id,utcnow()))
            con.execute("INSERT INTO team_members(team_id,user_id,role,created_at) VALUES(?,?,?,?)", (team_id,user_id,"owner",utcnow()))
            audit(con,team_id,user_id,"bootstrap","team",team_id,{"email":email})
            con.commit()
        except Exception:
            if con.in_transaction:
                con.rollback()
            raise
        self.send_json(201, {"token": issue_token(user_id, 0)})

    def api_login(self, con: sqlite3.Connection) -> None:
        body = self.json_body(16384)
        email = str(body.get("username") or body.get("email", "")).strip().lower()
        password = str(body.get("password", ""))
        def authenticate():
            user = con.execute("SELECT id,password_hash,disabled,token_version FROM users WHERE email=?", (email,)).fetchone()
            # Keep password verification cost comparable for unknown and disabled users.
            valid = password_verify(password, user["password_hash"] if user else DUMMY_PASSWORD)
            if valid and user and not user["disabled"]:
                return issue_token(user["id"], user["token_version"])
        if SECURITY is not self.security:
            raise ApiError(409, "登录规则已更改，请刷新登录页")
        status, result = LOGIN_GUARD.attempt(con, self.client_ip, self.security.values, body,
                                             authenticate, secret=self.security.secret)
        if status == 200 and SECURITY is not self.security:
            raise ApiError(409, "登录规则已更改，请刷新登录页")
        self.send_json(status, result)

    def api_diagnostics(self,con,user_id,method,query):
        team=self.require_team_role(con,user_id,ROLES if method=="GET" else ("owner","admin"))
        try:
            if method=="GET":
                con.execute("BEGIN")
                result=diagnostics.read(con,team,query)
            elif method=="POST":
                body=self.json_body(8192)
                with con:
                    con.execute("BEGIN IMMEDIATE")
                    self.current_user(con)
                    result=diagnostics.change(con,team,user_id,body,utcnow())
                    audit(con,team,user_id,body["op"],"diagnostics",body.get("a"),{"target":body.get("b")})
            else:raise ApiError(405,"Method not allowed")
        except (ValueError,KeyError,TypeError,AttributeError,OverflowError,sqlite3.IntegrityError) as err:
            raise ApiError(400,str(err) if isinstance(err,ValueError) else "请检查诊断参数和节点状态")
        self.send_json(200,result)

    def api_mappings(self,con,user_id,method,query):
        team=self.require_team_role(con,user_id,ROLES if method=="GET" else ("owner","admin"))
        if method=="GET":
            con.execute("BEGIN")
            detail=query.get("id",[""])[0]
            if detail and not has_role(con,user_id,team,("owner","admin")):
                raise ApiError(403,"仅管理员可查看访问日志")
            return self.send_json(200,portmap.view(con,team,detail,query.get("summary")==["1"],
                has_role(con,user_id,team,("owner","admin"))))
        if method!="POST": raise ApiError(405,"Method not allowed")
        body=self.json_body(256*1024)
        try:
            with con:
                con.execute("BEGIN IMMEDIATE")
                self.current_user(con)
                result=portmap.change(con,team,body,has_role(con,user_id,team,("owner",)),utcnow(),
                    int(BIND_ADDR.rsplit(":",1)[1]), PUBLIC_BASE_URL)
                audit(con,team,user_id,body["op"],"port_mapping",body["machine_id"],result)
        except PermissionError as exc: raise ApiError(403,str(exc))
        except portmap.Conflict as exc: raise ApiError(409,str(exc))
        except ValueError as exc: raise ApiError(400,str(exc))
        except (KeyError,TypeError,AttributeError,OverflowError): raise ApiError(400,"映射参数格式不正确")
        self.send_json(200,result)

    def api_security(self, con, user_id, path, method):
        global SECURITY, TOKEN_TTL_HOURS
        team = self.require_team_role(con, user_id, ("owner","admin"))
        owner = has_role(con,user_id,team,("owner",))
        if not owner and path != "/api/system/security":
            raise ApiError(403, "仅 Owner 可管理来源限制和封禁")
        if path.endswith("/logout-all"):
            if method!="POST": raise ApiError(405,"Method not allowed")
            if self.json_body(256).get("confirm") is not True:
                raise ApiError(400,"请确认强制登出所有用户")
            with con:
                con.execute("BEGIN IMMEDIATE")
                self.current_user(con)
                n=con.execute("""UPDATE users SET token_version=token_version+1
                              WHERE id IN (SELECT user_id FROM team_members WHERE team_id=?)""",(team,)).rowcount
                audit(con,team,user_id,"logout_all","security",detail={"accounts":n})
            return self.send_json(200,{"revoked":n})
        if path.endswith("/unblock"):
            if method != "POST":
                raise ApiError(405, "Method not allowed")
            try:
                ip = str(login_security.address(str(self.json_body(1024).get("ip", ""))))
            except ValueError:
                raise ApiError(400, "请输入有效 IP")
            with LOGIN_GUARD.lock_for(ip), con:
                con.execute("DELETE FROM login_guard WHERE ip=?", (ip,))
                audit(con, team, user_id, "unblock", "login", ip)
            self.send_json(200, {"ok": True})
            return
        preview = path.endswith("/preview")
        if preview and method != "POST":
            raise ApiError(405, "Method not allowed")
        if preview or method == "PUT":
            before = SECURITY
            body = self.json_body(16384)
            proof = body.pop("turnstile_token", None)
            ttl = None
            if "ttl" in body:
                if not owner: raise ApiError(403,"仅 Owner 可设置登录有效期")
                ttl = body.pop("ttl")
                if type(ttl) is not int or not 1 <= ttl <= 720:
                    raise ApiError(400,"单次登录有效期为 1 至 720 个整小时")
            try:
                settings = login_security.Settings.update(before,body,owner)
                source = settings.identify(self.client_address[0], self.headers)
            except PermissionError as exc:
                raise ApiError(403, str(exc))
            except ValueError as exc:
                raise ApiError(400, str(exc))
            # Never wait on the external service while holding the configuration lock.
            if not preview and settings.needs_test(before):
                try:
                    if not LOGIN_GUARD.verify_cloud(settings.values,settings.secret,proof,self.client_ip,"panel_setup"):
                        raise ApiError(400,"尚未保存，请完成 Turnstile 验证并核对站点密钥、登录域名与密钥配对")
                except login_security.VerificationUnavailable:
                    raise ApiError(503,"尚未保存，请检查 Cloudflare 密钥及服务器到验证服务的连接")
            with access.lock:
                if SECURITY is not before:
                    raise ApiError(409, "安全设置已变更，请刷新后重试")
                try:
                    if PANEL_DOMAIN and not any(ipaddress.ip_address("127.0.0.1") in n for n in settings.proxies):
                        raise ValueError("内置 HTTPS 需要将 127.0.0.1 设为可信代理")
                    if settings.allowed and source["has_forwarded"] and not source["trusted_peer"]:
                        raise ValueError("检测到转发头，请先核实直连地址是否为可信代理")
                    settings.check(source)
                except ValueError as exc:
                    if preview:
                        self.send_json(200, {**source, "allowed": False, "reason": str(exc)})
                        return
                    raise ApiError(400, "未保存，" + str(exc))
                if preview:
                    self.send_json(200, {**source, "allowed": True})
                    return
                self.client_ip = source["client_ip"]
                changes = dict(settings.env)
                if ttl is not None:
                    changes["TOKEN_TTL_HOURS"] = str(ttl)
                access.write(access.path, changes)
                if ttl is not None:
                    TOKEN_TTL_HOURS = ttl
                SECURITY = settings
                with LOGIN_GUARD.image_lock:
                    LOGIN_GUARD.images.clear()
                with con:
                    audit(con, team, user_id, "settings", "security", detail={"ip": self.client_ip,
                          "ttl":TOKEN_TTL_HOURS,"mode":settings.values["captcha_mode"],"provider":settings.values["captcha_provider"]})
        elif method != "GET":
            raise ApiError(405, "Method not allowed")
        active = SECURITY
        response = {"turnstile_configured":bool(active.secret and active.values["turnstile_site_key"]
                                                and active.values["turnstile_hostname"])}
        if owner:
            blocked = con.execute("SELECT ip,blocked_until FROM login_guard WHERE blocked_until>? ORDER BY blocked_until DESC LIMIT 100",
                                  (time.time(),)).fetchall()
            response.update(ttl=TOKEN_TTL_HOURS,settings=active.values,blocked=[dict(row) for row in blocked],
                            **active.identify(self.client_address[0], self.headers))
        else:
            visible = login_security.ADMIN_FIELDS | login_security.ADMIN_READ_ONLY
            response["settings"] = {k:active.values[k] for k in visible}
        self.send_json(200,response)

    def api_networks(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        if method == "GET":
            rows = con.execute("SELECT id,name,network_name,description,cidr,default_peers,created_at FROM networks WHERE team_id=? ORDER BY created_at DESC,rowid DESC", (team_id,)).fetchall()
            plans=con.execute("SELECT a,b FROM share_plans").fetchall()
            self.send_json(200,[dict(r,default_peers=json.loads(r["default_peers"]),share_with=[b if r['id']==a else a for a,b in plans if r['id'] in (a,b)]) for r in rows]); return
        if method == "POST":
            self.require_team_role(con,user_id,("owner","admin","operator"))
            body = self.json_body()
            name = str(body.get("name", "")).strip()
            network_name = str(body.get("network_name", "")).strip()
            description = str(body.get("description", "")).strip()
            if not name or not network_name:
                raise ApiError(400,"主网名称和 EasyTier 网络标识不能为空")
            if len(network_name) > 128 or len(name) > 120:
                raise ApiError(400,"名称过长")
            network_id = uid()
            with con:
                con.execute("BEGIN IMMEDIATE")
                try:
                    cidr,secret=managed.options(con,team_id,network_id,body,network_name)
                    con.execute("INSERT INTO networks(id,team_id,name,network_name,description,cidr,network_secret,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)", (network_id,team_id,name,network_name,description,cidr,secret,utcnow(),utcnow()))
                    managed.peers(con,network_id,body)
                    managed.plans(con,team_id,network_id,body.get("share_with"))
                except ValueError as exc: raise ApiError(400,str(exc))
                audit(con,team_id,user_id,"create","network",network_id,{"name":name})
            self.send_json(201,{"id":network_id,"status":"created"}); return
        raise ApiError(405,"Method not allowed")

    def api_machines(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        if method == "GET":
            rows = con.execute("""SELECT id,name,notes,hostname,os,created_at,transport,can_retire,can_upgrade,agent_url,
              (SELECT address FROM node_addresses WHERE machine_id=machines.id) AS address,
              (SELECT status FROM agent_commands c WHERE c.machine_id=machines.id AND c.command_type='upgrade_agent' AND status IN ('pending','running') LIMIT 1) AS upgrading,
              (SELECT status FROM agent_commands c WHERE c.machine_id=machines.id AND c.command_type='uninstall' AND status IN ('pending','running') LIMIT 1) AS retiring,
              CASE WHEN agent_token_hash IS NULL THEN 'unpaired'
                   WHEN last_seen_at IS NULL THEN 'paired'
                   WHEN julianday('now')-julianday(last_seen_at) < ?/86400.0 THEN 'online' ELSE 'offline' END AS agent_status,
              last_seen_at,agent_version,core_version,cli_version,core_running FROM machines WHERE team_id=? ORDER BY created_at DESC,rowid DESC""", (transport.config(con,team_id)["offline"],team_id)).fetchall()
            self.send_json(200,[dict(r,upgrade_url=PUBLIC_BASE_URL) for r in rows]); return
        if method == "POST":
            self.require_team_role(con,user_id,("owner","admin","operator"))
            body = self.json_body()
            name = str(body.get("name", "")).strip()
            if not name or len(name)>120:
                raise ApiError(400,"节点名称需为 1–120 字")
            machine_id = uid()
            with con:
                con.execute("INSERT INTO machines(id,team_id,name,created_at,notes) VALUES(?,?,?,?,?)", (machine_id,team_id,name,utcnow(),str(body.get("notes",""))[:1000]))
                audit(con,team_id,user_id,"create","machine",machine_id,{"name":name})
            self.send_json(201,{"id":machine_id,"status":"created","agent_status":"unpaired"}); return
        raise ApiError(405,"Method not allowed")

    def normalize_lan_cidr(self, value: Any, label: str) -> str:
        try:
            network = ipaddress.ip_network(str(value).strip(), strict=False)
        except Exception:
            raise ApiError(400, f"Invalid {label}; expected an IPv4 CIDR such as 192.168.10.0/24")
        if not isinstance(network, ipaddress.IPv4Network):
            raise ApiError(400, f"{label} must be IPv4")
        if network.prefixlen < 8:
            raise ApiError(400, f"{label} is too broad; use /8 through /32")
        if network.is_multicast or network.is_loopback or network.is_link_local or network.is_unspecified:
            raise ApiError(400, f"{label} must be a routable unicast IPv4 network")
        return str(network)

    def api_lan_segments(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con, user_id, ROLES)
        if method == "GET":
            rows = con.execute("""SELECT l.id,l.network_id,n.name AS network_name,n.network_name AS easytier_network_name,
                l.gateway_instance_id,i.instance_name,m.name AS gateway_machine_name,l.name,l.cidr,l.mapped_cidr,l.notes,l.created_at,l.updated_at
                FROM lan_segments l JOIN networks n ON n.id=l.network_id
                JOIN node_instances i ON i.id=l.gateway_instance_id JOIN machines m ON m.id=i.machine_id
                WHERE l.team_id=? ORDER BY n.name,l.name""", (team_id,)).fetchall()
            self.send_json(200, [dict(r) for r in rows]); return
        if method == "POST":
            self.require_team_role(con, user_id, ("owner", "admin", "operator"))
            body = self.json_body()
            con.execute("BEGIN IMMEDIATE")
            network_id = str(body.get("network_id", ""))
            gateway_id = str(body.get("gateway_instance_id", ""))
            name = str(body.get("name", "")).strip()
            cidr = self.normalize_lan_cidr(body.get("cidr", ""), "LAN CIDR")
            mapped_raw = str(body.get("mapped_cidr", "")).strip()
            mapped = self.normalize_lan_cidr(mapped_raw, "mapped CIDR") if mapped_raw else None
            notes = str(body.get("notes", "")).strip()[:500]
            if not name or len(name) > 120:
                raise ApiError(400, "LAN name is required and must be at most 120 characters")
            network = con.execute("SELECT id FROM networks WHERE id=? AND team_id=?", (network_id, team_id)).fetchone()
            gateway = con.execute("SELECT id FROM node_instances WHERE bound=1 AND id=? AND network_id=? AND team_id=?", (gateway_id, network_id, team_id)).fetchone()
            if not network or not gateway:
                raise ApiError(400, "Choose a gateway instance that belongs to the selected EasyTier network")
            source_net = ipaddress.ip_network(cidr)
            if mapped:
                mapped_net = ipaddress.ip_network(mapped)
                if source_net.prefixlen != mapped_net.prefixlen:
                    raise ApiError(400, "mapped_cidr must use the same prefix length as cidr")
                if source_net.overlaps(mapped_net):
                    raise ApiError(400, "cidr and mapped_cidr must not overlap")
            duplicate_name = con.execute("SELECT id FROM lan_segments WHERE network_id=? AND name=?", (network_id,name)).fetchone()
            if duplicate_name:
                raise ApiError(409, "A LAN segment with this name already exists in the selected network")
            existing = con.execute("SELECT cidr,mapped_cidr FROM lan_segments WHERE network_id=?", (network_id,)).fetchall()
            proposed = [source_net] + ([ipaddress.ip_network(mapped)] if mapped else [])
            for row in existing:
                for old_value in (row["cidr"], row["mapped_cidr"]):
                    if not old_value:
                        continue
                    old_net = ipaddress.ip_network(old_value)
                    if any(new_net.overlaps(old_net) for new_net in proposed):
                        raise ApiError(409, f"LAN prefix overlaps an existing segment ({old_net}) in this EasyTier network")
            lan_id = uid()
            now = utcnow()
            with con:
                con.execute("INSERT INTO lan_segments(id,team_id,network_id,gateway_instance_id,name,cidr,mapped_cidr,notes,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (lan_id,team_id,network_id,gateway_id,name,cidr,mapped,notes,now,now))
                audit(con,team_id,user_id,"create","lan_segment",lan_id,{"network_id":network_id,"cidr":cidr,"mapped_cidr":mapped})
            self.send_json(201,{"id":lan_id,"status":"created","cidr":cidr,"mapped_cidr":mapped}); return
        raise ApiError(405, "Method not allowed")

    def api_lan_snippet(self, con: sqlite3.Connection, user_id: str, lan_id: str) -> None:
        row = con.execute("SELECT l.*,n.name AS network_name,i.instance_name,m.name AS machine_name FROM lan_segments l JOIN networks n ON n.id=l.network_id JOIN node_instances i ON i.id=l.gateway_instance_id JOIN machines m ON m.id=i.machine_id WHERE l.id=?", (lan_id,)).fetchone()
        if not row or not has_role(con,user_id,row["team_id"],ROLES):
            raise ApiError(404,"LAN segment not found")
        snippet = "[[proxy_network]]\n" + f'cidr = {json.dumps(row["cidr"])}\n'
        if row["mapped_cidr"]:
            snippet += f'mapped_cidr = {json.dumps(row["mapped_cidr"])}\n'
        self.send_json(200,{"toml":snippet,"network_name":row["network_name"],"instance_name":row["instance_name"],"machine_name":row["machine_name"]})

    def api_delete_lan_segment(self, con: sqlite3.Connection, user_id: str, lan_id: str) -> None:
        row = con.execute("SELECT team_id FROM lan_segments WHERE id=?", (lan_id,)).fetchone()
        if not row or not has_role(con,user_id,row["team_id"],("owner","admin","operator")):
            raise ApiError(404,"LAN segment not found or permission denied")
        active = con.execute("""SELECT nl.id FROM network_links nl JOIN lan_segments ls ON
            (ls.gateway_instance_id=nl.gateway_instance_a_id OR ls.gateway_instance_id=nl.gateway_instance_b_id)
            WHERE ls.id=? AND (nl.status IN ('applying','applied','removing') OR EXISTS
              (SELECT 1 FROM network_link_snapshots s WHERE s.link_id=nl.id)) LIMIT 1""",(lan_id,)).fetchone()
        if active:
            raise ApiError(409,"该 LAN 正被已应用的互通方案使用，请先移除互通方案")
        with con:
            con.execute("DELETE FROM lan_segments WHERE id=?",(lan_id,))
            audit(con,row["team_id"],user_id,"delete","lan_segment",lan_id)
        self.send_json(200,{"status":"deleted"})

    def api_network_links(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        if method == "GET":
            rows = con.execute("""SELECT l.id,l.name,l.network_a_id,l.network_b_id,l.gateway_instance_a_id,l.gateway_instance_b_id,
                l.policy,l.allowed_cidrs_json,l.status,l.created_at,l.applied_at,l.last_error,l.last_result_json,
                na.name AS network_a_name,nb.name AS network_b_name,
                ia.instance_name AS instance_a_name,ib.instance_name AS instance_b_name,ma.name AS gateway_machine_name
                FROM network_links l JOIN networks na ON na.id=l.network_a_id JOIN networks nb ON nb.id=l.network_b_id
                JOIN node_instances ia ON ia.id=l.gateway_instance_a_id JOIN node_instances ib ON ib.id=l.gateway_instance_b_id
                JOIN machines ma ON ma.id=ia.machine_id WHERE l.team_id=? ORDER BY l.created_at DESC""",(team_id,)).fetchall()
            self.send_json(200,[{**dict(r),"allowed_cidrs":json.loads(r["allowed_cidrs_json"])} for r in rows]); return
        if method == "POST":
            self.require_team_role(con,user_id,("owner","admin","operator"))
            body = self.json_body()
            con.execute("BEGIN IMMEDIATE")
            name = str(body.get("name", "")).strip() or "Network interconnect"
            network_a_id = str(body.get("network_a_id", ""))
            network_b_id = str(body.get("network_b_id", ""))
            instance_a_id = str(body.get("gateway_instance_a_id", ""))
            instance_b_id = str(body.get("gateway_instance_b_id", ""))
            policy = str(body.get("policy", "isolated"))
            if network_a_id == network_b_id or not network_a_id or not network_b_id:
                raise ApiError(400,"Choose two different EasyTier networks")
            if policy not in ("isolated","allowlist","full"):
                raise ApiError(400,"Invalid interconnect policy")
            networks = con.execute("SELECT id FROM networks WHERE team_id=? AND id IN (?,?)",(team_id,network_a_id,network_b_id)).fetchall()
            if len(networks) != 2:
                raise ApiError(404,"One or both networks were not found")
            a = con.execute("SELECT id,machine_id FROM node_instances WHERE bound=1 AND id=? AND network_id=? AND team_id=?",(instance_a_id,network_a_id,team_id)).fetchone()
            b = con.execute("SELECT id,machine_id FROM node_instances WHERE bound=1 AND id=? AND network_id=? AND team_id=?",(instance_b_id,network_b_id,team_id)).fetchone()
            if not a or not b:
                raise ApiError(400,"Each selected gateway instance must belong to its corresponding network")
            if a["machine_id"] != b["machine_id"]:
                raise ApiError(400,"The two gateway instances must run on the same managed Linux host")
            raw_allowed = body.get("allowed_cidrs", [])
            if isinstance(raw_allowed,str):
                raw_allowed = [line.strip() for line in raw_allowed.splitlines() if line.strip()]
            if not isinstance(raw_allowed,list) or len(raw_allowed) > 64:
                raise ApiError(400,"allowed_cidrs must be a list of at most 64 IPv4 CIDRs")
            allowed = []
            if policy == "allowlist":
                if not raw_allowed:
                    raise ApiError(400,"Allowlist policy requires at least one CIDR")
                allowed = sorted({self.normalize_lan_cidr(x,"allowed CIDR") for x in raw_allowed})
            elif raw_allowed:
                raise ApiError(400,"allowed_cidrs is only valid with allowlist policy")
            duplicate = con.execute("SELECT id FROM network_links WHERE team_id=? AND ((network_a_id=? AND network_b_id=?) OR (network_a_id=? AND network_b_id=?))",(team_id,network_a_id,network_b_id,network_b_id,network_a_id)).fetchone()
            if duplicate:
                raise ApiError(409,"An interconnect design already exists for this network pair; delete it before recreating")
            link_id = uid(); now = utcnow()
            with con:
                con.execute("INSERT INTO network_links(id,team_id,name,network_a_id,network_b_id,gateway_instance_a_id,gateway_instance_b_id,policy,allowed_cidrs_json,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,'design_only',?,?)",
                    (link_id,team_id,name[:120],network_a_id,network_b_id,instance_a_id,instance_b_id,policy,json.dumps(allowed),now,now))
                audit(con,team_id,user_id,"create","network_link",link_id,{"network_a_id":network_a_id,"network_b_id":network_b_id,"policy":policy,"status":"design_only"})
            self.send_json(201,{"id":link_id,"status":"design_only","policy":policy,"allowed_cidrs":allowed}); return
        raise ApiError(405,"Method not allowed")

    def api_apply_network_link(self, con: sqlite3.Connection, user_id: str, link_id: str) -> None:
        con.execute("BEGIN IMMEDIATE")
        link = con.execute("SELECT * FROM network_links WHERE id=?",(link_id,)).fetchone()
        if not link or not has_role(con,user_id,link["team_id"],("owner","admin","operator")):
            raise ApiError(404,"Network link not found or permission denied")
        if link["status"] in ("applying","removing"):
            raise ApiError(409,"该互通方案已有操作正在执行")
        if con.execute("SELECT 1 FROM network_link_snapshots WHERE link_id=?",(link_id,)).fetchone():
            raise ApiError(409,"检测到未完成的互通快照；请先检查节点状态，避免覆盖现有配置")
        instances = con.execute("""SELECT i.*,m.agent_status,m.core_running,m.last_seen_at
            FROM node_instances i JOIN machines m ON m.id=i.machine_id
            WHERE i.id IN (?,?) AND i.team_id=?""",(link["gateway_instance_a_id"],link["gateway_instance_b_id"],link["team_id"])).fetchall()
        if len(instances) != 2:
            raise ApiError(400,"两个网关实例不存在或不属于当前团队")
        by_id = {r["id"]: r for r in instances}
        inst_a = by_id[link["gateway_instance_a_id"]]
        inst_b = by_id[link["gateway_instance_b_id"]]
        if inst_a["machine_id"] != inst_b["machine_id"]:
            raise ApiError(400,"当前仅支持同一台 Linux 主机上的两个网关实例")
        if not inst_a["bound"] or not inst_b["bound"]:
            raise ApiError(409,"请先恢复网关绑定")
        if policy.blocked(policy.summary(con,link["team_id"],inst_a["machine_id"]))["all"]:
            raise ApiError(409,"节点已达流量上限，请先解除暂停")
        if con.execute("""SELECT 1 FROM quotas WHERE machine_id=? AND network_id IN (?,?)
            AND limit_bytes>0 AND action='pause'""",(inst_a["machine_id"],inst_a["network_id"],inst_b["network_id"])).fetchone():
            raise ApiError(409,"请先将网关的分网络超额措施改为仅提醒")
        shared = con.execute("""SELECT id FROM network_links WHERE id<>? AND
            (gateway_instance_a_id IN (?,?) OR gateway_instance_b_id IN (?,?)) AND
            (status IN ('applying','applied','removing') OR EXISTS
              (SELECT 1 FROM network_link_snapshots s WHERE s.link_id=network_links.id)) LIMIT 1""",
            (link_id,inst_a["id"],inst_b["id"],inst_a["id"],inst_b["id"])).fetchone()
        if shared:
            raise ApiError(409,"暂不允许同一网关实例同时参与多个已应用的互通方案")
        machine = con.execute("SELECT * FROM machines WHERE id=?",(inst_a["machine_id"],)).fetchone()
        if not machine or machine["agent_status"] != "online" or not machine["core_running"] or not machine["last_seen_at"] or (dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(machine["last_seen_at"])).total_seconds() >= transport.config(con,link["team_id"])["offline"]:
            raise ApiError(409,"双网关主机必须在线，且 EasyTier Core 正在运行")
        if not str(machine["os"] or "").lower().startswith("linux"):
            raise ApiError(400,"自动互通仅支持 Linux 网关主机")
        lans_a = con.execute("SELECT cidr,mapped_cidr FROM lan_segments WHERE gateway_instance_id=? ORDER BY cidr",(inst_a["id"],)).fetchall()
        lans_b = con.execute("SELECT cidr,mapped_cidr FROM lan_segments WHERE gateway_instance_id=? ORDER BY cidr",(inst_b["id"],)).fetchall()

        if any(r["mapped_cidr"] for r in lans_a + lans_b):
            raise ApiError(400,"当前自动互通暂不支持 mapped_cidr；请先使用不重叠的实际 LAN CIDR")
        cfg_a = con.execute("SELECT version,toml FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(inst_a["id"],)).fetchone()
        cfg_b = con.execute("SELECT version,toml FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(inst_b["id"],)).fetchone()
        if not cfg_a or not cfg_b:
            raise ApiError(400,"两个网关实例都必须先保存并下发 EasyTier TOML 配置")
        if con.execute("SELECT 1 FROM agent_commands WHERE instance_id IN (?,?) AND command_type='deploy_config' AND status IN ('pending','running')",(inst_a["id"],inst_b["id"])).fetchone():
            raise ApiError(409,"网关配置仍在下发，请等两个节点的下发回执后再应用")
        try:
            dev_a, overlay_a = config_interconnect_details(cfg_a["toml"])
            dev_b, overlay_b = config_interconnect_details(cfg_b["toml"])
            if dev_a == dev_b:
                raise ValueError("两个网关必须使用不同的 TUN dev_name")
            lan_a = [ipaddress.ip_network(r["cidr"],strict=False) for r in lans_a]
            lan_b = [ipaddress.ip_network(r["cidr"],strict=False) for r in lans_b]
            side_a = [overlay_a] + lan_a
            side_b = [overlay_b] + lan_b
            all_nets = side_a + side_b
            for idx, left in enumerate(all_nets):
                for right in all_nets[idx+1:]:
                    if left.overlaps(right):
                        raise ValueError(f"互通网段存在重叠：{left} 与 {right}")
            allowed = json.loads(link["allowed_cidrs_json"] or "[]")
            if link["policy"] == "allowlist":
                if not allowed:
                    raise ValueError("CIDR 白名单不能为空")
                for raw in allowed:
                    candidate = ipaddress.ip_network(raw,strict=False)
                    if not any(candidate.subnet_of(net) for net in side_a + side_b):
                        raise ValueError(f"白名单 CIDR {candidate} 必须位于两侧已登记的 LAN 或 overlay 网段内")
            if link["policy"] in ("full","allowlist"):
                applied_a = set_toml_flag(cfg_a["toml"],"proxy_forward_by_system",True)
                applied_b = set_toml_flag(cfg_b["toml"],"proxy_forward_by_system",True)
                applied_a = add_proxy_networks(applied_a,[str(overlay_b)] + [str(x) for x in lan_b])
                applied_b = add_proxy_networks(applied_b,[str(overlay_a)] + [str(x) for x in lan_a])
            else:
                applied_a, applied_b = cfg_a["toml"], cfg_b["toml"]
            normalized_a = normalize_agent_config(applied_a,inst_a["id"],inst_a["instance_name"])
            normalized_b = normalize_agent_config(applied_b,inst_b["id"],inst_b["instance_name"])
            original_hash_a = hashlib.sha256(normalize_agent_config(cfg_a["toml"],inst_a["id"],inst_a["instance_name"]).encode()).hexdigest()
            original_hash_b = hashlib.sha256(normalize_agent_config(cfg_b["toml"],inst_b["id"],inst_b["instance_name"]).encode()).hexdigest()
        except Exception as exc:
            raise ApiError(400,f"互通前置检查失败：{exc}") from exc
        command_id = uid(); now = utcnow()
        version_a = int(con.execute("SELECT COALESCE(MAX(version),0)+1 FROM configs WHERE instance_id=?",(inst_a["id"],)).fetchone()[0])
        version_b = int(con.execute("SELECT COALESCE(MAX(version),0)+1 FROM configs WHERE instance_id=?",(inst_b["id"],)).fetchone()[0])
        payload = {
            "link_id":link_id,"policy":link["policy"],"allowed_cidrs":allowed,
            "instance_a_id":inst_a["id"],"instance_a_name":inst_a["instance_name"],"applied_a_toml":applied_a,
            "expected_original_a_sha256":original_hash_a,
            "instance_b_id":inst_b["id"],"instance_b_name":inst_b["instance_name"],"applied_b_toml":applied_b,
            "expected_original_b_sha256":original_hash_b,
            "overlay_a_cidr":str(overlay_a),"overlay_b_cidr":str(overlay_b),
            "lan_a_cidrs":[str(x) for x in lan_a],"lan_b_cidrs":[str(x) for x in lan_b],
        }
        with con:
            con.execute("INSERT INTO network_link_snapshots(link_id,original_a_toml,original_b_toml,applied_a_sha256,applied_b_sha256,original_a_version,original_b_version,created_at) VALUES(?,?,?,?,?,?,?,?)",
                (link_id,cfg_a["toml"],cfg_b["toml"],hashlib.sha256(normalized_a.encode()).hexdigest(),hashlib.sha256(normalized_b.encode()).hexdigest(),cfg_a["version"],cfg_b["version"],now))
            con.execute("INSERT INTO configs(id,instance_id,version,toml,created_by,created_at) VALUES(?,?,?,?,?,?)",(uid(),inst_a["id"],version_a,applied_a,user_id,now))
            con.execute("INSERT INTO configs(id,instance_id,version,toml,created_by,created_at) VALUES(?,?,?,?,?,?)",(uid(),inst_b["id"],version_b,applied_b,user_id,now))
            con.execute("UPDATE node_instances SET config_version=?,desired_state='running' WHERE id=?",(version_a,inst_a["id"]))
            con.execute("UPDATE node_instances SET config_version=?,desired_state='running' WHERE id=?",(version_b,inst_b["id"]))
            con.execute("UPDATE network_links SET status='applying',last_error=NULL,last_result_json='{}',updated_at=? WHERE id=?",(now,link_id))
            con.execute("INSERT INTO agent_commands(id,team_id,machine_id,command_type,payload_json,status,result_json,created_by,created_at) VALUES(?,?,?,?,?,'pending','{}',?,?)",
                (command_id,link["team_id"],inst_a["machine_id"],"apply_network_link",json.dumps(payload,ensure_ascii=False),user_id,now))
            audit(con,link["team_id"],user_id,"apply","network_link",link_id,{"command_id":command_id,"policy":link["policy"]})
        self.send_json(202,{"command_id":command_id,"status":"applying","message":"互通配置已排队；Agent 将校验 Core 配置、重启共享 Core 并应用路由/防火墙"})

    def api_remove_network_link(self, con: sqlite3.Connection, user_id: str, link_id: str) -> None:
        con.execute("BEGIN IMMEDIATE")
        link = con.execute("SELECT * FROM network_links WHERE id=?",(link_id,)).fetchone()
        if not link or not has_role(con,user_id,link["team_id"],("owner","admin","operator")):
            raise ApiError(404,"Network link not found or permission denied")
        if link["status"] != "applied":
            raise ApiError(409,"只有已应用的互通方案可以移除")
        machine_id = con.execute("SELECT machine_id FROM node_instances WHERE id=?",(link["gateway_instance_a_id"],)).fetchone()["machine_id"]
        if policy.blocked(policy.summary(con,link["team_id"],machine_id))["all"]:
            raise ApiError(409,"请先解除节点的流量暂停")
        command_id = uid(); now = utcnow()
        with con:
            con.execute("UPDATE network_links SET status='removing',last_error=NULL,updated_at=? WHERE id=?",(now,link_id))
            con.execute("INSERT INTO agent_commands(id,team_id,machine_id,command_type,payload_json,status,result_json,created_by,created_at) VALUES(?,?,?,?,?,'pending','{}',?,?)",
                (command_id,link["team_id"],machine_id,"remove_network_link",json.dumps({"link_id":link_id}),user_id,now))
            audit(con,link["team_id"],user_id,"remove","network_link",link_id,{"command_id":command_id})
        self.send_json(202,{"command_id":command_id,"status":"removing"})

    def api_delete_network_link(self, con: sqlite3.Connection, user_id: str, link_id: str) -> None:
        row = con.execute("SELECT team_id,status FROM network_links WHERE id=?",(link_id,)).fetchone()
        if not row or not has_role(con,user_id,row["team_id"],("owner","admin","operator")):
            raise ApiError(404,"Network link not found or permission denied")
        if row["status"] in ("applying","applied","removing") or con.execute("SELECT 1 FROM network_link_snapshots WHERE link_id=?",(link_id,)).fetchone():
            raise ApiError(409,"该方案仍有运行配置，请先执行移除互通，再删除记录")
        with con:
            con.execute("DELETE FROM network_links WHERE id=?",(link_id,))
            audit(con,row["team_id"],user_id,"delete","network_link",link_id)
        self.send_json(200,{"status":"deleted"})

    def api_network_design(self, con: sqlite3.Connection, user_id: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        lans = con.execute("""SELECT l.id,l.network_id,n.name AS network_name,l.name,l.cidr,l.mapped_cidr,
            l.gateway_instance_id,i.instance_name,m.name AS gateway_machine_name,l.notes
            FROM lan_segments l JOIN networks n ON n.id=l.network_id JOIN node_instances i ON i.id=l.gateway_instance_id
            JOIN machines m ON m.id=i.machine_id WHERE l.team_id=? ORDER BY n.name,l.name""",(team_id,)).fetchall()
        links = con.execute("""SELECT l.id,l.name,l.network_a_id,l.network_b_id,l.policy,l.allowed_cidrs_json,l.status,
            na.name AS network_a_name,nb.name AS network_b_name,ia.instance_name AS instance_a_name,
            ib.instance_name AS instance_b_name,ma.name AS gateway_machine_name,l.applied_at,l.last_error,l.last_result_json
            FROM network_links l JOIN networks na ON na.id=l.network_a_id JOIN networks nb ON nb.id=l.network_b_id
            JOIN node_instances ia ON ia.id=l.gateway_instance_a_id JOIN node_instances ib ON ib.id=l.gateway_instance_b_id
            JOIN machines ma ON ma.id=ia.machine_id WHERE l.team_id=? ORDER BY l.created_at DESC""",(team_id,)).fetchall()
        self.send_json(200,{"lan_segments":[dict(r) for r in lans],"network_links":[{**dict(r),"allowed_cidrs":json.loads(r["allowed_cidrs_json"])} for r in links]})

    def api_instances(self, con: sqlite3.Connection, user_id: str, network_id: str, method: str) -> None:
        network = con.execute("SELECT team_id FROM networks WHERE id=?", (network_id,)).fetchone()
        if not network or not has_role(con,user_id,network["team_id"],ROLES):
            raise ApiError(404,"Network not found")
        if method == "GET":
            rows = con.execute(
                f"SELECT {INSTANCE_COLUMNS} FROM node_instances WHERE network_id=? ORDER BY created_at DESC,id",
                (network_id,),
            )
            self.send_json(200,[dict(r) for r in rows]); return
        if method == "POST":
            self.require_team_role(con,user_id,("owner","admin","operator"))
            body = self.json_body()
            con.execute("BEGIN IMMEDIATE")
            machine_id = str(body.get("machine_id", ""))
            network=con.execute("SELECT * FROM networks WHERE id=?",(network_id,)).fetchone()
            instance_name=str(body.get("instance_name") or network["network_name"]).strip()
            ip=str(body.get("virtual_ipv4") or "").strip()
            if network["cidr"]:
                if con.execute("SELECT 1 FROM node_instances WHERE network_id=? AND machine_id=?",(network_id,machine_id)).fetchone():
                    raise ApiError(409,"节点已有绑定记录，解绑后请恢复原绑定")
                try: ip=managed.reserve(con,network_id,network["cidr"],ip)
                except ValueError as exc: raise ApiError(400,str(exc))
            machine = con.execute("SELECT id FROM machines WHERE id=? AND team_id=?", (machine_id,network["team_id"])).fetchone()
            if not machine or not instance_name or len(instance_name)>128:
                raise ApiError(400,"请选择当前团队主机并填写实例名称")
            if con.execute("SELECT 1 FROM node_instances WHERE machine_id=? AND instance_name=?",(machine_id,instance_name)).fetchone():
                raise ApiError(409,"同一节点的实例名称必须唯一。若已解绑，可从原网络恢复绑定。")
            instance_id = uid()
            with con:
                con.execute("INSERT INTO node_instances(id,team_id,network_id,machine_id,instance_name,virtual_ipv4,reserved_ip,created_at) VALUES(?,?,?,?,?,?,?,?)",(instance_id,network["team_id"],network_id,machine_id,instance_name,ip or None,ip if network["cidr"] else "",utcnow()))
                if network["cidr"]:
                    if policy.blocked(policy.summary(con,network["team_id"],machine_id))["all"]:
                        raise ApiError(409,"请先解除节点配额暂停")
                    try:
                        text=control.initial(con,network,managed.initial(network,ip,instance_name,instance_id))
                    except ValueError as e:
                        raise ApiError(400,str(e))
                    payload=dict(instance_id=instance_id,instance_name=instance_name,config_version=1,toml=text,force=False)
                    con.execute("INSERT INTO configs VALUES(?,?,?,?,?,?)",(uid(),instance_id,1,text,user_id,utcnow()))
                    con.execute("UPDATE node_instances SET config_version=1,desired_state='running' WHERE id=?",(instance_id,))
                    con.execute("INSERT INTO agent_commands(id,team_id,machine_id,instance_id,command_type,payload_json,status,created_by,created_at) VALUES(?,?,?,?,'deploy_config',?,'pending',?,?)",(uid(),network["team_id"],machine_id,instance_id,json.dumps(payload),user_id,utcnow()))
                audit(con,network["team_id"],user_id,"create","instance",instance_id,{"name":instance_name})
            self.send_json(201,{"id":instance_id,"status":"created","virtual_ipv4":ip}); return
        raise ApiError(405,"Method not allowed")

    def api_binding(self, con, user_id, iid):
        team = self.require_team_role(con,user_id,("owner","admin","operator"))
        bound = self.json_body().get("bound")
        if type(bound) is not bool:
            raise ApiError(400,"请选择绑定状态")
        with con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("""SELECT i.*,m.agent_version FROM node_instances i JOIN machines m ON m.id=i.machine_id
                               WHERE i.id=? AND i.team_id=?""",(iid,team)).fetchone()
            if not row:
                raise ApiError(404,"找不到该绑定")
            if not bound:
                if con.execute("SELECT 1 FROM lan_segments WHERE gateway_instance_id=?",(iid,)).fetchone() or con.execute(
                        "SELECT 1 FROM network_links WHERE gateway_instance_a_id=? OR gateway_instance_b_id=?",(iid,iid)).fetchone():
                    raise ApiError(409,"请先移除相关互通方案和 LAN 网段登记")
                if con.execute("SELECT 1 FROM agent_commands WHERE instance_id=? AND status IN ('pending','running')",(iid,)).fetchone():
                    raise ApiError(409,"请等待该实例的命令完成")
                if row["desired_state"]=="running" or row["observed_state"]=="running":
                    if tuple(map(int,re.findall(r"\d+",row["agent_version"])[:2])) < (0,9):
                        raise ApiError(409,"请先安装新版 Agent 并等待心跳")
            con.execute("UPDATE node_instances SET bound=? WHERE id=?",(bound,iid))
            audit(con,team,user_id,"bind" if bound else "unbind","instance",iid)
        self.send_json(200,{"bound":bound})

    def api_config(self, con: sqlite3.Connection, user_id: str, instance_id: str, method: str) -> None:
        self.require_team_role(con,user_id,("owner","admin","operator"))
        inst = con.execute("SELECT * FROM node_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst or not has_role(con,user_id,inst["team_id"],ROLES):
            raise ApiError(404,"Instance not found")
        if method == "GET":
            row = con.execute("SELECT version,toml,created_at FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(instance_id,)).fetchone()
            if not row: raise ApiError(404,"No config saved")
            cmd = con.execute("SELECT status,result_json,payload_json FROM agent_commands WHERE instance_id=? AND command_type='deploy_config' ORDER BY rowid DESC LIMIT 1",(instance_id,)).fetchone()
            deployment = None
            if cmd and json.loads(cmd["payload_json"]).get("config_version")==row["version"]:
                deployment = {"status":cmd["status"]}
                if cmd["status"]=="failed":
                    try: deployment["error"]=str(json.loads(cmd["result_json"]).get("error",""))[:500]
                    except ValueError: pass
            identity=con.execute("SELECT network_secret FROM networks WHERE id=?",(inst["network_id"],)).fetchone()
            self.send_json(200,dict(row,identity_secret=identity[0],simple=simple_config(tomllib.loads(row["toml"])),deployment=deployment))
            return
        if method == "POST":
            self.send_json(200,{"simple":simple_config(parse_config(self.json_body().get("toml")))})
            return
        if method != "PUT":
            raise ApiError(405,"Method not allowed")
        self.api_deploy(con,user_id,instance_id,save=True)

    def api_deploy(self, con, user_id, instance_id, save=False):
        body = self.json_body()
        with con:
            con.execute("BEGIN IMMEDIATE")
            result=self.stage_deploy(con,user_id,instance_id,body,save)
        self.send_json(200 if save else 202,result)

    def stage_deploy(self,con,user_id,instance_id,body,save=True,managed_change=False):
        inst = con.execute("SELECT * FROM node_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst or not has_role(con,user_id,inst["team_id"],("owner","admin","operator")):
            raise ApiError(403,"无权下发配置")
        if body.get("base_version",inst["config_version"]) != inst["config_version"]:
            raise ApiError(409,"配置已被其他人修改，请先复制当前修改并刷新")
        active_link = con.execute("SELECT id FROM network_links WHERE (status IN ('applying','applied','removing') OR EXISTS (SELECT 1 FROM network_link_snapshots s WHERE s.link_id=network_links.id)) AND (gateway_instance_a_id=? OR gateway_instance_b_id=?) LIMIT 1",(instance_id,instance_id)).fetchone()
        if active_link:
            raise ApiError(409,"该实例属于已应用的跨主网互通方案；请先移除互通，再单独下发配置")
        cfg = con.execute("SELECT version,toml FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT 1",(instance_id,)).fetchone()
        if not save and not cfg: raise ApiError(400,"请先保存配置")
        blocked = policy.blocked(policy.summary(con,inst["team_id"],inst["machine_id"]))
        if not inst["bound"]:
            raise ApiError(409,"请先恢复节点绑定")
        if blocked["all"] or instance_id in blocked["instances"]:
            raise ApiError(409, "已达到流量上限，请先调整或重置配额")
        name = inst["instance_name"]
        if save:
            text = body.get("toml")
            data = parse_config(text)
            network = con.execute("SELECT * FROM networks WHERE id=?",(inst["network_id"],)).fetchone()
            if network["cidr"]:
                ident=data.get("network_identity")
                if not isinstance(ident,dict) or ident.get("network_name")!=network["network_name"] or ident.get("network_secret")!=network["network_secret"]:
                    raise ApiError(400,"网络标识和密钥须与主网络一致")
                if not data.get("ipv4") or data.get("dhcp"):
                    raise ApiError(400,"托管网段要求静态 IPv4，请使用自动分配的地址")
                try: ip=managed.reserve(con,inst["network_id"],network["cidr"],data["ipv4"],instance_id)
                except ValueError as exc: raise ApiError(400,str(exc))
                if data["ipv4"]!=ip: raise ApiError(400,"请使用完整地址 "+ip)
                con.execute("UPDATE node_instances SET reserved_ip=? WHERE id=?",(ip,instance_id))
            name = data.get("instance_name",name)
            if not isinstance(name,str) or not name.strip() or name!=name.strip() or len(name)>128:
                raise ApiError(400,"实例名称应为 1 至 128 字符，首尾不能有空格")
            if con.execute("SELECT 1 FROM node_instances WHERE machine_id=? AND instance_name=? AND id<>?",(inst["machine_id"],name,instance_id)).fetchone():
                raise ApiError(409,"同一节点的实例名称必须唯一")
            if "ipv4" in data:
                try: ipaddress.IPv4Interface(str(data["ipv4"]))
                except ValueError: raise ApiError(400,"虚拟 IPv4 格式错误，自动分配请移除 ipv4")
                if data.get("dhcp"): raise ApiError(400,"静态地址不能与 DHCP 同时启用")
            try:
                normalize_agent_config(text,instance_id,name)
            except ValueError:
                raise ApiError(400,"请使用单行 instance_name 并移除自定义 instance_id")
            if cfg and cfg["toml"]==text and name==inst["instance_name"]:
                return {"config_version":cfg["version"],"deployment_status":"unchanged"}
            if not managed_change:
                try:
                    control.track_edit(con,inst,data,tomllib.loads(cfg["toml"]) if cfg else {})
                except (ValueError,TypeError,AttributeError) as exc:
                    raise ApiError(400,str(exc)) from exc
            version = inst["config_version"]+1
            con.execute("INSERT INTO configs(id,instance_id,version,toml,created_by,created_at) VALUES(?,?,?,?,?,?)",(uid(),instance_id,version,text,user_id,utcnow()))
            con.execute("UPDATE node_instances SET config_version=?,instance_name=?,virtual_ipv4=? WHERE id=?",(version,name,data.get("ipv4"),instance_id))
            opts = policy.settings(con)
            if opts["auto"]:
                con.execute("DELETE FROM configs WHERE instance_id=? AND version NOT IN (SELECT version FROM configs WHERE instance_id=? ORDER BY version DESC LIMIT ?)",(instance_id,instance_id,opts["revisions"]))
            audit(con,inst["team_id"],user_id,"save_config","instance",instance_id,{"version":version})
        else:
            version,text = cfg["version"],cfg["toml"]
        payload = dict(instance_id=instance_id,instance_name=name,config_version=version,toml=text,force=not save)
        command_id = uid()
        con.execute("""UPDATE agent_commands SET status='failed',completed_at=?,result_json=?,payload_json='{}'
            WHERE instance_id=? AND command_type='deploy_config' AND status='pending'""",
            (utcnow(),json.dumps({"error":"已由更新的下发任务替代"},ensure_ascii=False),instance_id))
        con.execute("INSERT INTO agent_commands(id,team_id,machine_id,instance_id,command_type,payload_json,status,result_json,created_by,created_at) VALUES(?,?,?,?,? ,?,'pending','{}',?,?)",(command_id,inst["team_id"],inst["machine_id"],instance_id,"deploy_config",json.dumps(payload,ensure_ascii=False),user_id,utcnow()))
        con.execute("UPDATE node_instances SET desired_state='running' WHERE id=?",(instance_id,))
        audit(con,inst["team_id"],user_id,"deploy_config" if save else "force_deploy","instance",instance_id,{"command_id":command_id,"version":version})
        return dict(instance_id=instance_id,config_version=version,command_id=command_id,status="queued",deployment_status="queued")

    def api_control(self,db,user,nid,op,method,query):
        team=self.require_team_role(db,user,("owner","admin","operator"))
        if (method,op) not in (("GET",None),("GET","secret"),("GET","reply"),("POST","portal"),("POST","preview"),("POST","apply")):
            raise ApiError(405,"Method not allowed")
        body=self.json_body(2*1024*1024) if method=="POST" else {}
        db.execute("BEGIN IMMEDIATE" if method=="POST" else "BEGIN")
        net=db.execute("SELECT * FROM networks WHERE id=? AND team_id=?",(nid,team)).fetchone()
        if not net: raise ApiError(404,"网络不存在")
        if op=="secret":
            return self.send_json(200,{"secret":net['network_secret']})
        if op=='reply':
            cid=query.get('id',[''])[0]
            r=db.execute("""SELECT c.status FROM agent_commands c JOIN node_instances i ON c.instance_id=i.id
               WHERE c.id=? AND c.team_id=? AND c.created_by=? AND i.network_id=? AND c.command_type='portal_read'""",
               (cid,team,user,nid)).fetchone()
            if not r: raise ApiError(404,'查询任务不存在')
            result=control.replies((user,cid)) if r[0]=='succeeded' else None
            return self.send_json(200,dict(status=r[0],result=result))
        profile,acl,_=control.settings(db,nid)
        revision=control.fingerprint(db,net)
        rows=db.execute("""SELECT i.*,m.core_version,m.agent_version,m.name machine FROM node_instances i
                JOIN machines m ON m.id=i.machine_id WHERE network_id=? AND i.team_id=? ORDER BY i.id""",(nid,team)).fetchall()
        iid=body.get('instance') or query.get('instance',[''])[0]
        inst=next((r for r in rows if r['id']==iid),None)
        if iid and not inst: raise ApiError(404,'实例不属于当前网络')
        if op is None:
            view=dict(revision=revision,profile=profile,acl=acl,overridden=[r['id'] for r in rows if control.personal(db,r['id'])[0]])
            view['reserved']=[c['virtual_ip'] for r in rows for c in control.personal(db,r['id'])[1].get('clients',[])]
            if inst:
                own,portal,_=control.personal(db,iid)
                data=tomllib.loads(control.current(db,iid))
                view.update(overrides=own,effective={k:control.read_field(data,k) for k in control.FIELDS},
                            portal=control.portal_view(data,portal,control.modern(inst['core_version'])),
                            history=[dict(r) for r in db.execute("""SELECT c.version,c.created_at,u.display_name FROM configs c
                              LEFT JOIN users u ON c.created_by=u.id WHERE c.instance_id=? ORDER BY c.version DESC""",(iid,))])
            return self.send_json(200,view)
        if op=='portal':
            if not inst or not inst['bound']: raise ApiError(409,'请先绑定节点')
            if tuple(map(int,re.findall(r'\d+',inst['agent_version'])[:3])) < (1,1,0):
                raise ApiError(409,'请先升级 Agent 到 1.1.0 并等待心跳')
            name=body.get('client','')
            cfg=tomllib.loads(control.current(db,iid)).get('vpn_portal_config')
            if not cfg: raise ApiError(409,'请先启用 VPN Portal')
            clients=control.personal(db,iid)[1].get('clients',[]) or cfg.get('clients',[])
            if name and name not in [c['name'] for c in clients]: raise ApiError(409,'请先保存客户端')
            cid=uid()
            payload=dict(instance_id=iid,client=name,expires=int(time.time())+90)
            db.execute("""INSERT INTO agent_commands(id,team_id,machine_id,instance_id,command_type,payload_json,status,created_by,created_at)
                         VALUES(?,?,?,?,'portal_read',?,'pending',?,?)""",(cid,team,inst['machine_id'],iid,json.dumps(payload),user,utcnow()))
            audit(db,team,user,"portal_read","instance",iid)
            db.commit()
            return self.send_json(202,{"id":cid})
        if body.get('revision')!=revision: raise ApiError(409,'网络或实例已发生变化，请刷新后重新预览')
        kind=body.get('kind')
        value=body.get('value')
        if kind in ('acl','profile','rotate'):
            self.require_team_role(db,user,("owner","admin"))
            if not net['cidr']: raise ApiError(409,'请先设置托管网段')
            targets=rows
        elif kind in ('overrides','portal','restore','edit') and inst and inst['bound']:
            targets=[inst]
        else: raise ApiError(400,'操作或实例无效')
        newprofile=control.validate_fields(value) if kind=='profile' else profile
        newacl=control.validate_acl(value) if kind=='acl' else acl
        if kind in ('profile','acl','rotate'):
            db.execute("""INSERT INTO network_controls(network_id,profile,acl,revision) VALUES(?,?,?,1)
                ON CONFLICT(network_id) DO UPDATE SET profile=excluded.profile,acl=excluded.acl,revision=revision+1""",
                (nid,json.dumps(newprofile),json.dumps(newacl)))
        if kind=='rotate':
            secret=secrets.token_urlsafe(32)
            db.execute("UPDATE networks SET network_secret=?,updated_at=? WHERE id=?",(secret,utcnow(),nid))
        changes=[]
        for row in targets:
            rid=row['id']
            text=control.current(db,rid)
            old=tomllib.loads(text)
            data=copy.deepcopy(old)
            own,portal,_=control.personal(db,rid)
            if kind=='acl':
                if old.get('acl') and (not acl.get('enabled') or old['acl']!=control.chain(acl)):
                    raise ApiError(409,row['machine']+' 已有自定义 ACL，请先在专家模式核对，不能自动覆盖')
                if newacl['enabled']: data['acl']=control.chain(newacl)
                else: data.pop('acl',None)
            if kind=='rotate':
                data['network_identity']['network_secret']=secret
            if kind=='profile':
                control.apply_fields(data,newprofile,own,(set(profile)|set(newprofile))-set(own))
            if kind=='overrides':
                updated=control.validate_fields(value,True)
                control.apply_fields(data,profile,updated,set(profile)|set(own)|set(updated))
                own=updated
            if kind=='portal':
                if not row['core_version']: raise ApiError(409,'等待 Core 上报版本后再编辑 VPN Portal')
                portal=control.portal_change(db,net,row,data,value,portal,control.modern(row['core_version']))
            if kind in ('portal','overrides'):
                db.execute("""INSERT INTO instance_controls(instance_id,overrides,portal,revision) VALUES(?,?,?,1)
                    ON CONFLICT(instance_id) DO UPDATE SET overrides=excluded.overrides,portal=excluded.portal,revision=revision+1""",
                    (rid,json.dumps(own),json.dumps(portal)))
            if kind=='restore':
                prev=db.execute('SELECT toml FROM configs WHERE instance_id=? AND version=?',(rid,value)).fetchone()
                if not prev: raise ApiError(404,'历史版本已不存在')
                data=tomllib.loads(prev[0])
                if net['cidr']: data['network_identity']['network_secret']=net['network_secret']
                if acl.get('enabled'): data['acl']=control.chain(acl)
                if portal:
                    data.pop('vpn_portal_config',None)
                    if 'vpn_portal_config' in old: data['vpn_portal_config']=old['vpn_portal_config']
                proposed=control.rewrite(prev[0],data)
            elif kind=='edit':
                proposed=value
                data=parse_config(proposed)
                if body.get('base_version')!=row['config_version']: raise ApiError(409,'配置版本已变化，请刷新')
            else:
                proposed=control.rewrite(text,data)
            if text==proposed: continue
            if not row['bound']:
                raise ApiError(409,row['machine']+' 有已解绑的保留配置，请先恢复绑定再统一修改')
            result=self.stage_deploy(db,user,rid,dict(toml=proposed,base_version=row['config_version']),
                                     managed_change=kind not in ('restore','edit'))
            peers=[r[0] for r in db.execute("""SELECT n.name FROM node_instances i JOIN networks n ON n.id=i.network_id
                      WHERE i.machine_id=? AND i.bound=1 AND i.id<>?""",(row['machine_id'],rid))]
            changes.append(dict(id=rid,name=row['machine'],version=result['config_version'],others=peers,
                                fields=control.diff(old,data),command=result.get('command_id') if op=='apply' else None))
        if op=='apply':
            audit(db,team,user,'control_'+kind,'network',nid,{'count':len(changes)})
            db.commit()
        else:
            db.rollback()
        self.send_json(200,dict(changes=changes,applied=op=='apply'))

    def api_easytier_settings(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con, user_id, ("owner",))
        if method == "PUT":
            body = self.json_body()
            enabled, channel = body.get("enabled"), body.get("channel")
            if type(enabled) is not bool or channel not in CHANNELS:
                raise ApiError(400, "请选择有效的 EasyTier 更新通道和自动更新选项")
            RUNTIME.configure(enabled, channel)
            with con:
                audit(con, team_id, user_id, "configure", "easytier_runtime", detail={"enabled": enabled, "channel": channel})
        elif method == "POST":
            if not RUNTIME.queue():
                raise ApiError(409, "已有 EasyTier 同步任务正在运行")
            with con:
                audit(con, team_id, user_id, "sync", "easytier_runtime")
        elif method != "GET":
            raise ApiError(405, "Method not allowed")
        self.send_json(202 if method == "POST" else 200, RUNTIME.status())

    def install_packages(self, con: sqlite3.Connection, team_id: str) -> dict:
        packages = {}
        rows = con.execute(
            "SELECT * FROM agent_packages WHERE team_id=? ORDER BY created_at DESC, rowid DESC", (team_id,)
        )
        for row in rows:
            if (PACKAGE_DIR / row["storage_name"]).is_file():
                packages.setdefault(row["target"], dict(row))
        for row in RUNTIME.status()["packages"]:
            manual = packages.get(row["target"])
            if row["source"] != "bundled" or not manual or not (manual["has_core"] and manual["has_cli"]):
                packages[row["target"]] = row
        return packages

    def api_install_link(self, con: sqlite3.Connection, user_id: str, machine_id: str) -> None:
        if not PUBLIC_BASE_URL or not PUBLIC_BASE_URL.startswith(("https://","http://")) or PUBLIC_BASE_URL in {"http://panel.example.com", "https://panel.example.com"}:
            raise ApiError(503,"请先在系统设置 → 访问与域名填写外部地址")
        machine = con.execute("SELECT * FROM machines WHERE id=?",(machine_id,)).fetchone()
        if not machine or not has_role(con,user_id,machine["team_id"],("owner","admin","operator")):
            raise ApiError(404,"Machine not found or permission denied")
        if not self.install_packages(con, machine["team_id"]):
            raise ApiError(400, "当前没有可用的 Agent 安装包")
        code = secrets.token_urlsafe(32)
        expires = (dt.datetime.now(dt.timezone.utc)+dt.timedelta(minutes=15)).isoformat(timespec="seconds")
        with con:
            con.execute("BEGIN IMMEDIATE")
            expire_lifecycle_commands(con,machine_id)
            if con.execute("SELECT 1 FROM agent_commands WHERE machine_id=? AND command_type IN ('uninstall','upgrade_agent') AND status IN ('pending','running')",(machine_id,)).fetchone():
                raise ApiError(409,"卸载或升级处理中，无法生成配对码")
            con.execute("UPDATE machines SET pairing_code_hash=?,pairing_expires_at=? WHERE id=?",(hashlib.sha256(code.encode()).hexdigest(),expires,machine_id))
            audit(con,machine["team_id"],user_id,"create_install_link","machine",machine_id)
        install_url = f"{PUBLIC_BASE_URL}/install.sh?token={urllib.parse.quote(code)}"
        command = f"curl -fsSL {sh_quote(install_url)} | sudo bash"
        win_url=install_url.replace('/install.sh?', '/install.ps1?')
        ps="& ([scriptblock]::Create((Invoke-RestMethod -UseBasicParsing -Uri '"+win_url.replace("'","''")+"')))"
        self.send_json(200,{"windows_command":ps,"install_url":install_url,"install_command":command,"expires_in_seconds":900,"uninstall_url":PUBLIC_BASE_URL+"/uninstall.sh"})

    def windows_script(self,con,query):
        token=(query.get('token') or [''])[0]
        match=con.execute("SELECT id FROM machines WHERE pairing_code_hash=? AND julianday(pairing_expires_at)>julianday('now')",
                          (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not match:
            raise ApiError(401,"安装链接已过期或已失效")
        target_id=match[0]
        agent=ROOT.parent/'agent'
        files={name:base64.b64encode((agent/name).read_bytes()).decode() for name in ('agent.py','ws.zip','windows.py')}
        script=(ROOT.parent/'scripts/install-windows.ps1').read_text()
        script=script.replace('@BUNDLE@',base64.b64encode(json.dumps(dict(files=files,base=PUBLIC_BASE_URL,code=token,id=target_id)).encode()).decode())
        self.send_bytes(200,script.encode(),'text/plain; charset=utf-8')

    def install_script(self, con: sqlite3.Connection, query: dict[str,list[str]]) -> None:
        token = (query.get("token") or [""])[0]
        if not token: raise ApiError(400,"Missing token")
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        machine = con.execute("SELECT * FROM machines WHERE pairing_code_hash=? AND julianday(pairing_expires_at)>julianday('now')",(token_hash,)).fetchone()
        if not machine: raise ApiError(401,"安装链接已过期或已失效，请在管理面板重新生成")
        targets = self.install_packages(con, machine["team_id"])
        if not targets: raise ApiError(404,"No Agent package uploaded")
        package_meta = {k:{"sha":v["sha256"],"version":v["version"]} for k,v in targets.items()}
        base = PUBLIC_BASE_URL
        script = f'''#!/usr/bin/env bash
set -euo pipefail
umask 077
command -v curl >/dev/null 2>&1 || {{ echo "curl is required" >&2; exit 1; }}
if [[ "$(id -u)" -ne 0 ]]; then echo "Run this installer with sudo: curl ... | sudo bash" >&2; exit 5; fi
PYTHON=
for candidate in /usr/bin/python3 /usr/local/bin/python3; do
  if [[ -x "$candidate" ]] && "$candidate" -I -B -c 'import tomllib' 2>/dev/null; then
    case "$(readlink -f "$candidate")" in /home/*|/root/*|/run/user/*) continue ;; esac
    PYTHON="$candidate"
    break
  fi
done
[[ -n "$PYTHON" ]] || {{ echo "A system-wide Python 3.11+ is required" >&2; exit 1; }}
TOKEN={sh_quote(token)}
BASE={sh_quote(base)}
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64|amd64) TARGET="x86_64-unknown-linux-gnu" ;;
  aarch64|arm64) TARGET="aarch64-unknown-linux-gnu" ;;
  armv7l|armv7*) TARGET="armv7-unknown-linux-gnueabihf" ;;
  *) echo "Unsupported CPU architecture: $ARCH" >&2; exit 2 ;;
esac
case "$TARGET" in
'''
        for target, meta in package_meta.items():
            script += f"  {sh_quote(target)}) PACKAGE_SHA={sh_quote(meta['sha'])} ;;\n"
        script += '''  *) echo "No Agent package for $TARGET. Upload the matching package first." >&2; exit 3 ;;
esac
export ET_INSTALL_BASE="$BASE" ET_INSTALL_TOKEN="$TOKEN"
export ET_INSTALL_TARGET="$TARGET" ET_INSTALL_SHA="$PACKAGE_SHA"
'''
        script += "export ET_INSTALL_ID="+sh_quote(machine["id"])+"\n"
        root=ROOT.parent
        files={"node.py":(root/"scripts/node.py").read_bytes(),
               "agent.service":(root/"deploy/systemd/easytier-agent.service").read_bytes(),
               "uninstall.sh":agent_uninstaller().encode(),
               "agent.py":(root/"agent/agent.py").read_bytes(),"ws.zip":(root/"agent/ws.zip").read_bytes()}
        assets={name:base64.b64encode(value).decode() for name,value in files.items()}
        script += '''exec "$PYTHON" -I -B - install "$@" <<'ETCC_PYTHON'
INSTALL_ASSETS=''' + json.dumps(assets) + "\n" + files["node.py"].decode() + "ETCC_PYTHON\n"
        self.send_bytes(200,script.encode(),"text/x-shellscript; charset=utf-8")

    def download_agent_package(self, con: sqlite3.Connection, query: dict[str,list[str]]) -> None:
        token = (query.get("token") or [""])[0]
        target = (query.get("target") or [""])[0]
        if not token or not target: raise ApiError(400,"Missing token or target")
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        machine = con.execute("SELECT team_id FROM machines WHERE pairing_code_hash=? AND julianday(pairing_expires_at)>julianday('now')",(token_hash,)).fetchone()
        if not machine: raise ApiError(401,"Invalid or expired install token")
        expected_sha = (query.get("sha256") or [""])[0]
        if target not in TARGETS or (expected_sha and not DIGEST.fullmatch(expected_sha)):
            raise ApiError(400, "无效的安装包架构或 SHA-256")
        self.serve_package(con, machine["team_id"], target, expected_sha)

    def serve_package(self, con, team_id, target, expected_sha):
        if expected_sha:
            row = con.execute(
                "SELECT * FROM agent_packages WHERE team_id=? AND target=? AND sha256=? LIMIT 1",
                (team_id, target, expected_sha),
            ).fetchone()
            item = (row, PACKAGE_DIR / row["storage_name"]) if row else RUNTIME.lookup(target, expected_sha)
        else:
            row = self.install_packages(con, team_id).get(target)
            if row and "storage_name" in row:
                item = row, PACKAGE_DIR / row["storage_name"]
            else:
                item = RUNTIME.lookup(target, row["sha256"]) if row else None
        if item is None:
            raise ApiError(404, "目标架构的安装包已不可用，请重新获取安装脚本")
        package, file = item
        try:
            stream = file.open("rb")
        except FileNotFoundError:
            raise ApiError(404, "安装包文件已不可用，请重新获取安装脚本")
        with stream:
            length = os.fstat(stream.fileno()).st_size
            self.send_payload_headers(200, length, "application/gzip", package["file_name"],
                                      {"X-Checksum-Sha256": package["sha256"]})
            shutil.copyfileobj(stream, self.wfile, 256 * 1024)

    def api_packages(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        if method == "GET":
            rows = con.execute("SELECT id,version,target,file_name,sha256,size_bytes,has_core,has_cli,core_version,cli_version,manifest_json,created_at FROM agent_packages WHERE team_id=? ORDER BY created_at DESC",(team_id,)).fetchall()
            available = self.install_packages(con, team_id)
            uploaded = [{**dict(r), "source": "uploaded", "active": available.get(r["target"], {}).get("sha256") == r["sha256"]} for r in rows]
            managed = [
                {**r, "id": r["sha256"], "has_core": True, "has_cli": True, "core_version": r["tag"], "cli_version": r["tag"],
                 "active": available.get(r["target"], {}).get("sha256") == r["sha256"]}
                for r in RUNTIME.status()["packages"]
            ]
            self.send_json(200, managed + uploaded); return
        if method == "POST":
            self.require_team_role(con,user_id,("owner","admin"))
            fields, upload = self.multipart_body()
            if not upload: raise ApiError(400,"缺少安装包文件")
            filename, data = upload
            version = fields.get("version", "").strip() or APP_VERSION
            target = fields.get("target", "").strip()
            if target not in TARGETS: raise ApiError(400,"不支持的目标架构")
            if len(data) > MAX_PACKAGE: raise ApiError(413,"安装包最大 100 MiB")
            if not filename.endswith((".tar.gz",".tgz")): raise ApiError(400,"只接受 .tar.gz / .tgz")
            manifest = {}
            has_core = has_cli = False
            try:
                import io
                with tarfile.open(fileobj=io.BytesIO(data),mode="r:gz") as tf:
                    members = tf.getmembers()
                    if len(members) > 10000:
                        raise ApiError(400,"安装包文件数量超过限制")
                    total_unpacked = 0
                    normalized_names = []
                    for m in members:
                        name = m.name.replace("\\", "/")
                        parts = [part for part in name.split("/") if part not in ("", ".")]
                        if name.startswith("/") or ".." in parts or "\\" in m.name or (parts and ":" in parts[0]):
                            raise ApiError(400,"安装包包含不安全路径")
                        if m.issym() or m.islnk() or m.isdev() or (not (m.isfile() or m.isdir())):
                            raise ApiError(400,"安装包不允许包含符号链接、硬链接或设备文件")
                        if m.isfile():
                            total_unpacked += m.size
                            if m.size > 100 * 1024 * 1024 or total_unpacked > 300 * 1024 * 1024:
                                raise ApiError(413,"安装包解压后体积超过限制")
                        normalized_names.append((m, "/".join(parts)))
                    if not any(name.endswith("bin/easytier-agent") and m.isfile() for m,name in normalized_names):
                        raise ApiError(400,"安装包必须包含 bin/easytier-agent")
                    if not any(name.endswith("agent.py") and m.isfile() for m,name in normalized_names):
                        raise ApiError(400,"安装包必须包含 agent.py")
                    core_member = next((m for m,name in normalized_names if name.endswith("bin/easytier-core") and m.isfile()),None)
                    cli_member = next((m for m,name in normalized_names if name.endswith("bin/easytier-cli") and m.isfile()),None)
                    has_core = core_member is not None
                    has_cli = cli_member is not None
                    manifest_member = next((m for m,name in normalized_names if name.endswith("manifest.json") and m.isfile()),None)
                    if manifest_member:
                        stream = tf.extractfile(manifest_member)
                        manifest = json.loads(stream.read(65536).decode("utf-8")) if stream else {}
                        if not isinstance(manifest,dict):
                            raise ApiError(400,"manifest.json must be a JSON object")
                        if manifest.get("target") != target:
                            raise ApiError(400,"安装包 manifest 的 target 与上传目标不一致")
                        if str(manifest.get("version") or "") != version:
                            raise ApiError(400,"安装包 manifest 的 version 与上传版本不一致")
                        if type(manifest.get("has_core")) is not bool or type(manifest.get("has_cli")) is not bool:
                            raise ApiError(400,"manifest.json must contain boolean has_core and has_cli fields")
                        if manifest["has_core"] != has_core or manifest["has_cli"] != has_cli:
                            raise ApiError(400,"安装包 manifest 与实际二进制文件不一致")
                        def member_sha256(member):
                            digest = hashlib.sha256()
                            source = tf.extractfile(member)
                            if source is None:
                                return ""
                            with source:
                                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                                    digest.update(chunk)
                            return digest.hexdigest()
                        if has_core:
                            if not manifest.get("core_version") or not manifest.get("core_sha256"):
                                raise ApiError(400,"Core is present but manifest version/hash metadata is missing")
                            if not hmac.compare_digest(member_sha256(core_member),str(manifest["core_sha256"])):
                                raise ApiError(400,"Core binary SHA-256 does not match manifest.json")
                        if has_cli:
                            if not manifest.get("cli_version") or not manifest.get("cli_sha256"):
                                raise ApiError(400,"CLI is present but manifest version/hash metadata is missing")
                            if not hmac.compare_digest(member_sha256(cli_member),str(manifest["cli_sha256"])):
                                raise ApiError(400,"CLI binary SHA-256 does not match manifest.json")
                        core_match = re.search(r"\d+\.\d+\.\d+",str(manifest.get("core_version") or ""))
                        cli_match = re.search(r"\d+\.\d+\.\d+",str(manifest.get("cli_version") or ""))
                        if has_core and has_cli and core_match and cli_match and core_match.group(0) != cli_match.group(0):
                            raise ApiError(400,"Core and CLI versions in manifest.json do not match")
            except ApiError: raise
            except Exception as exc: raise ApiError(400,f"安装包不是有效 gzip tar：{exc}")
            with policy.CLEAN_LOCK:
                current_bytes = sum(p.stat().st_size for p in PACKAGE_DIR.glob("*.tar.gz") if p.is_file() and not p.is_symlink())
                cfg = policy.settings(con)
                if current_bytes + len(data) > cfg["upload_mb"]*policy.MIB:
                    raise ApiError(413,"Agent 安装包目录达到空间上限，请先删除旧版本")
                sha = hashlib.sha256(data).hexdigest()
                package_id = uid()
                storage_name = f"{package_id}.tar.gz"
                path = PACKAGE_DIR / storage_name
                try:
                    path.write_bytes(data)
                    with con:
                        con.execute("INSERT INTO agent_packages(id,team_id,version,target,file_name,storage_name,sha256,size_bytes,uploaded_by,created_at,has_core,has_cli,core_version,cli_version,manifest_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(package_id,team_id,version,target,Path(filename).name,storage_name,sha,len(data),user_id,utcnow(),1 if has_core else 0,1 if has_cli else 0,str(manifest.get("core_version") or ""),str(manifest.get("cli_version") or ""),json.dumps(manifest,ensure_ascii=False)))
                        old = con.execute("SELECT id,storage_name FROM agent_packages WHERE team_id=? AND target=? ORDER BY created_at DESC,rowid DESC LIMIT -1 OFFSET ?",(team_id,target,cfg["package_keep"])).fetchall() if cfg["auto"] else []
                        for row in old:
                            con.execute("DELETE FROM agent_packages WHERE id=?",(row["id"],))
                        audit(con,team_id,user_id,"upload","agent_package",package_id,{"target":target,"version":version,"size":len(data)})
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
                # Remove previous files only after committing their replacement.
                for row in old:
                    retired = PACKAGE_DIR / row["storage_name"]
                    if retired.parent == PACKAGE_DIR:
                        retired.unlink(missing_ok=True)
            self.send_json(201,{"id":package_id,"sha256":sha,"size_bytes":len(data),"has_core":has_core,"has_cli":has_cli,"core_version":str(manifest.get("core_version") or ""),"cli_version":str(manifest.get("cli_version") or "")}); return
        raise ApiError(405,"Method not allowed")

    def api_delete_package(self, con: sqlite3.Connection, user_id: str, package_id: str) -> None:
        with policy.CLEAN_LOCK:
            package = con.execute("SELECT * FROM agent_packages WHERE id=?",(package_id,)).fetchone()
            if not package or not has_role(con,user_id,package["team_id"],("owner","admin")):
                raise ApiError(404,"Package not found or permission denied")
            with con:
                con.execute("DELETE FROM agent_packages WHERE id=?",(package_id,))
                audit(con,package["team_id"],user_id,"delete","agent_package",package_id)
            path = PACKAGE_DIR / package["storage_name"]
            if path.parent == PACKAGE_DIR:
                path.unlink(missing_ok=True)
        self.send_json(200,{"status":"deleted"})

    def upgrade_plan(self, con, team):
        # Freeze settings and package identities on first claim, including WS retries.
        packages = {}
        for target, row in self.install_packages(con, team).items():
            core = row.get("tag") or row.get("core_version")
            cli = row.get("tag") or row.get("cli_version")
            if core and cli and (row.get("tag") or (row["has_core"] and row["has_cli"])):
                packages[target] = dict(core=core, cli=cli, sha256=row["sha256"])
        return dict(panel_url=PUBLIC_BASE_URL, communication=transport.config(con, team),
                    packages=packages, proof=secrets.token_hex(32))

    def upgrade_resource(self, con, cid, resource):
        # A new origin must prove it serves this pending change before receiving
        # any Agent credentials. The random receipt is never an authorization.
        row = con.execute("""SELECT machine_id,payload_json FROM agent_commands
            WHERE id=? AND command_type='upgrade_agent' AND status='running'
            AND julianday(claimed_at)>julianday('now','-30 minutes')""", (cid,)).fetchone()
        if not row:
            raise ApiError(404, "升级任务不存在或已过期")
        manifest = json.loads(row["payload_json"])
        plan = manifest.get("plan")
        if not plan or plan["panel_url"] != PUBLIC_BASE_URL or manifest["version"] != APP_VERSION:
            raise ApiError(409, "面板地址或版本已变化，请重新下发")
        if resource == "check":
            return self.send_json(200, {"proof":plan["proof"]})
        machine = self.agent_machine(con)
        if machine["id"] != row["machine_id"]:
            raise ApiError(403, "升级任务与节点不符")
        if resource == "plan":
            # v1.0.2 persists only the two file hashes and the command ID.
            return self.send_json(200, dict(plan=plan, force=manifest["force"]))
        if resource not in TARGETS or resource not in plan["packages"]:
            raise ApiError(404, "目标架构没有可用的升级包")
        sha = plan["packages"][resource]["sha256"]
        return self.serve_package(con, machine["team_id"], resource, sha)

    def queue_upgrade(self,con,user_id,mid,body):
        team=self.require_team_role(con,user_id,("owner","admin"))
        force = body.get("force", False)
        if type(force) is not bool:
            raise ApiError(400, "force 必须为布尔值")
        if body.get("version",APP_VERSION)!=APP_VERSION:
            raise ApiError(409,"主控版本已变化，请刷新后重试")
        with con:
            con.execute("BEGIN IMMEDIATE")
            machine=con.execute("SELECT * FROM machines WHERE id=? AND team_id=?",(mid,team)).fetchone()
            if not machine:raise ApiError(404,"节点不存在")
            error=upgrade_error(machine)
            if error:raise ApiError(409,error)
            expire_lifecycle_commands(con,mid)
            if con.execute("SELECT 1 FROM agent_commands WHERE machine_id=? AND status IN ('pending','running')",(mid,)).fetchone():
                raise ApiError(409,"请等待已有节点任务完成")
            cid=uid()
            manifest=dict(version=APP_VERSION,sha256=upgrade_assets()[0],force=force)
            con.execute("""INSERT INTO agent_commands(id,team_id,machine_id,command_type,payload_json,status,created_by,created_at)
                         VALUES(?,?,?,'upgrade_agent',?,'pending',?,?)""",(cid,team,mid,json.dumps(manifest),user_id,utcnow()))
            con.execute("UPDATE machines SET pairing_code_hash=NULL,pairing_expires_at=NULL WHERE id=?",(mid,))
            audit(con,team,user_id,"upgrade_agent","machine",mid,dict(command_id=cid,version=APP_VERSION,force=force))
        self.send_json(202,dict(command_id=cid,status="queued",version=APP_VERSION,force=force))

    def api_machine_action(self, con: sqlite3.Connection, user_id: str, machine_id: str) -> None:
        body = self.json_body(); action = str(body.get("action", ""))
        if action == "upgrade_agent":
            return self.queue_upgrade(con,user_id,machine_id,body)
        if action not in ("restart_core","start_core","stop_core"):
            raise ApiError(400,"Unsupported action")
        machine = con.execute("SELECT * FROM machines WHERE id=?",(machine_id,)).fetchone()
        if not machine or not has_role(con,user_id,machine["team_id"],("owner","admin","operator")):
            raise ApiError(404,"Machine not found or permission denied")
        if action != "stop_core" and policy.blocked(policy.summary(con,machine["team_id"],machine_id))["all"]:
            raise ApiError(409, "节点已达到流量上限")
        command_id = uid()
        with con:
            con.execute("INSERT INTO agent_commands(id,team_id,machine_id,command_type,payload_json,status,result_json,created_by,created_at) VALUES(?,?,?,?,?,'pending','{}',?,?)",(command_id,machine["team_id"],machine_id,action,"{}",user_id,utcnow()))
            audit(con,machine["team_id"],user_id,action,"machine",machine_id,{"command_id":command_id})
        self.send_json(202,{"command_id":command_id,"status":"queued"})

    def api_machine_commands(self, con: sqlite3.Connection, user_id: str, machine_id: str) -> None:
        machine = con.execute("SELECT team_id FROM machines WHERE id=?",(machine_id,)).fetchone()
        if not machine or not has_role(con,user_id,machine["team_id"],ROLES): raise ApiError(404,"Machine not found")
        rows = con.execute("SELECT id,command_type,status,result_json,created_at,completed_at FROM agent_commands WHERE machine_id=? ORDER BY created_at DESC LIMIT 100",(machine_id,)).fetchall()
        self.send_json(200,[dict(r) for r in rows])

    def api_traffic(self, con: sqlite3.Connection, user_id: str, instance_id: str) -> None:
        inst = con.execute("SELECT team_id FROM node_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst or not has_role(con,user_id,inst["team_id"],ROLES): raise ApiError(404,"Instance not found")
        rows = con.execute("SELECT sampled_at,rx_bytes,tx_bytes,rx_rate_bps,tx_rate_bps,rx_delta_bytes,tx_delta_bytes,elapsed_secs FROM traffic_samples WHERE instance_id=? ORDER BY id DESC LIMIT 5760",(instance_id,)).fetchall()
        self.send_json(200,[dict(r) for r in reversed(rows)])

    def api_peers(self, con: sqlite3.Connection, user_id: str, instance_id: str) -> None:
        inst = con.execute("SELECT team_id FROM node_instances WHERE id=?",(instance_id,)).fetchone()
        if not inst or not has_role(con,user_id,inst["team_id"],ROLES): raise ApiError(404,"Instance not found")
        rows = con.execute("SELECT peer_id,ipv4,hostname,next_hop_peer_id,cost,mode,tunnel_type,nat_type,latency_ms,loss_rate,rx_bytes,tx_bytes,rx_packets,tx_packets,version FROM peer_snapshots WHERE instance_id=? ORDER BY hostname,peer_id",(instance_id,)).fetchall()
        self.send_json(200,[dict(r) for r in rows])

    def api_topology(self, con: sqlite3.Connection, user_id: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        networks = con.execute("SELECT id,name,network_name,cidr FROM networks WHERE team_id=? ORDER BY name",(team_id,)).fetchall()
        output = []
        for network in networks:
            instances = con.execute("""SELECT i.*,m.name AS machine_name,m.hostname,m.agent_status,m.last_seen_at
              FROM node_instances i JOIN machines m ON m.id=i.machine_id WHERE i.network_id=? AND i.bound=1 ORDER BY i.instance_name""",(network["id"],)).fetchall()
            inst_out = []
            for inst in instances:
                peers = con.execute("SELECT * FROM peer_snapshots WHERE instance_id=? ORDER BY hostname,peer_id",(inst["id"],)).fetchall()
                inst_out.append({**dict(inst),"peers":[dict(p) for p in peers]})
            lans = con.execute("SELECT l.id,l.name,l.cidr,l.mapped_cidr,l.gateway_instance_id,i.instance_name,m.name AS machine_name FROM lan_segments l JOIN node_instances i ON i.id=l.gateway_instance_id JOIN machines m ON m.id=i.machine_id WHERE l.network_id=? ORDER BY l.name",(network["id"],)).fetchall()
            output.append({"cidr":network["cidr"],"id":network["id"],"name":network["name"],"network_name":network["network_name"],"instances":inst_out,"lan_segments":[dict(x) for x in lans]})
        self.send_json(200,output)

    def api_access(self,con,user_id,method):
        global TOKEN_TTL_HOURS,PUBLIC_BASE_URL,BIND_ADDR,PANEL_DOMAIN
        team=self.require_team_role(con,user_id,("owner",))
        if method=="GET":
            self.send_json(200,access.status()); return
        if method!="PUT": raise ApiError(405,"Method not allowed")
        body=self.json_body()
        with access.lock:
            if STOP.is_set() or hasattr(self.server,"next_server"):
                raise ApiError(409,"监听地址正在切换，请稍后重试")
            new=None
            try:
                cfg=access.validate(body)
                if cfg["PANEL_DOMAIN"] and not any(ipaddress.ip_address("127.0.0.1") in n for n in SECURITY.proxies):
                    raise ValueError("请先在登录安全中将 127.0.0.1 设为可信代理")
                if cfg["BIND_ADDR"]!=BIND_ADDR:
                    new=http.server.ThreadingHTTPServer(("127.0.0.1",int(body["port"])),Handler)
                access.apply(cfg)
            except (ValueError,OSError) as exc:
                if new: new.server_close()
                raise ApiError(400,"访问设置未应用，请检查端口和代理："+str(exc))
            BIND_ADDR,PANEL_DOMAIN=cfg["BIND_ADDR"],cfg["PANEL_DOMAIN"]
            PUBLIC_BASE_URL="https://"+PANEL_DOMAIN if PANEL_DOMAIN else cfg["PUBLIC_BASE_URL"]
            TOKEN_TTL_HOURS=int(cfg["TOKEN_TTL_HOURS"])
            if new:
                self.server.next_server=new
            with con: audit(con,team,user_id,"settings","access")
            self.send_json(200,access.status())

    def api_settings(self, con, user_id, kind, method):
        team = self.require_team_role(con, user_id, ROLES if method == "GET" else ("owner",))
        if method == "PUT":
            try:
                body = self.json_body(512 * 1024)
                change_logo = kind == "labels" and "_logo_rgba" in body
                if change_logo:
                    raw = body.pop("_logo_rgba")
                    png = None if raw is None else encode_logo(raw)
                values = policy.validate(body, kind)
            except ValueError as exc:
                raise ApiError(400, str(exc))
            with con:
                con.execute("BEGIN IMMEDIATE")
                if kind == "storage":
                    values = {**policy.settings(con), **values}
                    current_limit = policy.settings(con)["database_mb"]
                    if values["database_mb"] < current_limit and values["database_mb"]*policy.MIB < con.execute("PRAGMA page_count").fetchone()[0]*con.execute("PRAGMA page_size").fetchone()[0]:
                        raise ApiError(409, "SQLite 文件已分配的空间大于所选上限，请保留当前上限或先离线压缩数据库")
                    if values["database_mb"] != current_limit and values["database_mb"]*policy.MIB < policy.db_used(con)+2*policy.MIB:
                        raise ApiError(409, "数据库上限至少要比已用空间多 2 MiB，请先清理")
                if change_logo:
                    if png is None:
                        con.execute("DELETE FROM schema_meta WHERE key IN ('panel_logo','logo_version')")
                    else:
                        policy.write(con, "panel_logo", {"png": base64.b64encode(png).decode("ascii")})
                        policy.write(con, "logo_version", {"id": hashlib.sha256(png).hexdigest()})
                policy.write(con, kind, values)
                audit(con,team,user_id,"settings",kind)
            if kind == "storage":
                RUNTIME.limit = values["managed_mb"]*policy.MIB
        elif method != "GET":
            raise ApiError(405, "Method not allowed")
        if kind == "labels":
            self.send_json(200, policy.read(con, kind))
            return
        cfg = policy.settings(con)
        def bytes_used(files):
            total = 0
            for file in files:
                try:
                    if not file.is_symlink() and file.is_file():
                        total += file.stat().st_size
                except FileNotFoundError:
                    continue  # The cache and the backup task rotate files in the background.
            return total
        def size(folder):
            return bytes_used(folder.glob("*.tar.gz"))
        backups = policy.backups(BACKUP_DIR)
        logs = [DB_PATH.parent/name for name in ("panel.log","panel.log.1")] if NATIVE else []
        try:
            latest = dt.datetime.fromtimestamp(backups[0].stat().st_mtime,dt.timezone.utc).isoformat() if backups else None
        except FileNotFoundError:
            latest = None
        last = policy.read(con,"last_cleanup")
        row_counts = {table:con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in
            ("traffic_samples","link_history","peer_snapshots","audit_events","configs")}
        for table in diagnostics.TABLES:
            row_counts[table]=con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        row_counts["mapping"] = con.execute("SELECT (SELECT COUNT(*) FROM mapping_events)+(SELECT COUNT(*) FROM mapping_samples)").fetchone()[0]
        row_counts["commands"] = con.execute("SELECT COUNT(*) FROM agent_commands WHERE status IN ('failed','succeeded')").fetchone()[0]
        row_counts["active_commands"] = con.execute("SELECT COUNT(*) FROM agent_commands WHERE status IN ('pending','running')").fetchone()[0]
        self.send_json(200, {
            "settings":cfg, "bounds":policy.BOUNDS, "last":last,
            "row_counts":row_counts,"panel_log_bytes":bytes_used(logs),"native":NATIVE,
            "latest_backup":latest,"backup_hour":int(access.config()["BACKUP_HOUR"]) if NATIVE else None,
            "reusable_bytes":con.execute("PRAGMA freelist_count").fetchone()[0]*con.execute("PRAGMA page_size").fetchone()[0],
            "database_bytes":DB_PATH.stat().st_size, "used_bytes":policy.db_used(con),
            "database_limit_bytes":cfg["database_mb"]*policy.MIB,
            "wal_bytes":bytes_used([Path(str(DB_PATH)+"-wal")]),
            "package_bytes":size(PACKAGE_DIR), "package_limit_bytes":cfg["upload_mb"]*policy.MIB,
            "managed_bytes":size(RUNTIME.directory), "bundle_bytes":size(RUNTIME.seed),
            "backup_bytes":bytes_used(backups),
            "backup_limit_bytes":cfg["backup_mb"]*policy.MIB,"backup_count":len(backups),
            "backup_retention_count":cfg["backup_keep"],"database_volume_free_bytes":shutil.disk_usage(DB_PATH.parent).free,
            "package_volume_free_bytes":shutil.disk_usage(PACKAGE_DIR).free,"backup_volume_free_bytes":shutil.disk_usage(BACKUP_DIR).free,
            "traffic_retention_days":cfg["traffic_days"],"traffic_global_max_rows":cfg["traffic_rows"],
            "config_revisions_per_instance":cfg["revisions"],"audit_retention_days":cfg["audit_days"],
            "audit_max_rows":cfg["audit_rows"],"command_retention_days":cfg["command_days"],
            "command_max_rows":cfg["command_rows"],"package_retain_per_target":cfg["package_keep"]})

    def api_quota(self, con, user_id, mid):
        team = self.require_team_role(con,user_id,("owner","admin"))
        data = self.json_body()
        nid = data.get("network_id","")
        limit, cycle, action = data.get("limit_bytes"), data.get("cycle"), data.get("action")
        if type(limit) is not int or not 0 <= limit < 2**53 or cycle not in ("monthly","total") or action not in ("warn","pause"):
            raise ApiError(400,"请检查流量上限、周期和超额措施")
        with con:
            con.execute("BEGIN IMMEDIATE")
            g = next((g for g in policy.summary(con,team,mid) if g["network_id"] == nid),None)
            if not g:
                raise ApiError(404,"未找到节点或网络绑定")
            if limit and action == "pause":
                version = con.execute("SELECT agent_version FROM machines WHERE id=?",(mid,)).fetchone()[0]
                if tuple(map(int,re.findall(r"\d+", version)[:2])) < (0,9):
                    raise ApiError(409,"请先在节点安装 v0.9.0 或更新的 Agent 并等待上线")
                if nid and con.execute("""SELECT 1 FROM network_links l JOIN node_instances i
                    ON i.id IN (l.gateway_instance_a_id,l.gateway_instance_b_id)
                    WHERE i.machine_id=? AND i.network_id=? AND (l.status IN ('applied','applying','removing')
                    OR EXISTS(SELECT 1 FROM network_link_snapshots s WHERE s.link_id=l.id))""",(mid,nid)).fetchone():
                    raise ApiError(409,"该网络正在承担跨网互通，请先移除互通或选择仅提醒")
            base = g.get("baseline",0) if cycle == g["cycle"] else 0
            month = g.get("reset_month","")
            if data.get("reset") is True:
                base = g[cycle]
                month = utcnow()[:7]
            con.execute("INSERT OR REPLACE INTO quotas VALUES(?,?,?,?,?,?,?)",(mid,nid,limit,cycle,action,base,month))
            audit(con,team,user_id,"set_quota","machine",mid,{"network":nid,"limit":limit,"cycle":cycle,"action":action,"reset":data.get("reset") is True})
        self.send_json(200, {"status":"saved"})

    def api_edit(self, con, user_id, kind, item):
        team = self.require_team_role(con,user_id,("owner","admin","operator"))
        data = self.json_body()
        name = str(data.get("name","")).strip()
        if not 1 <= len(name) <= 120:
            raise ApiError(400,"请填写 1–120 字的名称")
        with con:
            if kind == "networks":
                tag = str(data.get("network_name","")).strip()
                if not 1 <= len(tag) <= 128:
                    raise ApiError(400,"请填写 EasyTier 网络标识")
                con.execute("BEGIN IMMEDIATE")
                if not con.execute("SELECT 1 FROM networks WHERE team_id=? AND id=?",(team,item)).fetchone(): raise ApiError(404,"网络不存在")
                try:
                    cidr,secret=managed.options(con,team,item,data,tag)
                    managed.peers(con,item,data)
                    managed.plans(con,team,item,data.get("share_with"))
                except ValueError as exc: raise ApiError(400,str(exc))
                result = con.execute("UPDATE networks SET name=?,network_name=?,description=?,cidr=?,network_secret=?,updated_at=? WHERE team_id=? AND id=?",
                                     (name,tag,str(data.get("description",""))[:1000],cidr,secret,utcnow(),team,item))
            else:
                result = con.execute("UPDATE machines SET name=?,notes=? WHERE team_id=? AND id=?",
                                     (name,str(data.get("notes",""))[:1000],team,item))
            if not result.rowcount:
                raise ApiError(404,"未找到记录")
            audit(con,team,user_id,"edit",kind,item)
        self.send_json(200,{"status":"saved"})

    def api_users(self, con: sqlite3.Connection, user_id: str, method: str) -> None:
        team_id = self.require_team_role(con,user_id,ROLES)
        if method == "GET":
            rows = con.execute("SELECT u.id,u.email,u.display_name,tm.role,u.created_at,u.disabled FROM users u JOIN team_members tm ON tm.user_id=u.id WHERE tm.team_id=? ORDER BY tm.created_at",(team_id,)).fetchall()
            self.send_json(200,[dict(r) for r in rows]); return
        if method == "POST":
            role = con.execute("SELECT role FROM team_members WHERE team_id=? AND user_id=?",(team_id,user_id)).fetchone()["role"]
            if role not in ("owner","admin"): raise ApiError(403,"仅 Owner/Admin 可添加成员")
            body = self.json_body()
            email = str(body.get("username") or body.get("email", "")).strip().lower()
            display = str(body.get("display_name", "")).strip() or email
            password = str(body.get("password", ""))
            new_role = str(body.get("role", "viewer"))
            if not re.fullmatch(r"(?:[a-z0-9_][a-z0-9_.-]{2,63}|[^\s@]+@[^\s@]+\.[^\s@]+)",email): raise ApiError(400,"用户名或邮箱格式无效")
            if len(display)>80 or len(email)>254 or not isinstance(body.get("password"),str):
                raise ApiError(400,"请检查名称、登录账号与密码格式")
            if len(password)<12: raise ApiError(400,"初始密码至少 12 位")
            if new_role not in ("admin","operator","viewer") or (new_role=="admin" and role!="owner"):
                raise ApiError(403,"只能创建 admin/operator/viewer；只有 Owner 可创建 Admin")
            existing = con.execute("SELECT id FROM users WHERE email=?",(email,)).fetchone()
            if existing: raise ApiError(409,"该账号已存在；当前版本不支持跨团队邀请已有账号")
            new_id = uid()
            with con:
                con.execute("INSERT INTO users(id,email,display_name,password_hash,created_at) VALUES(?,?,?,?,?)",(new_id,email,display,password_hash(password),utcnow()))
                con.execute("INSERT INTO team_members(team_id,user_id,role,created_at) VALUES(?,?,?,?)",(team_id,new_id,new_role,utcnow()))
                audit(con,team_id,user_id,"create_user","user",new_id,{"email":email,"role":new_role})
            self.send_json(201,{"id":new_id,"status":"created"}); return
        raise ApiError(405,"Method not allowed")

    def api_change_password(self, con: sqlite3.Connection, user_id: str) -> None:
        body = self.json_body(); old = str(body.get("old_password", "")); new = str(body.get("new_password", ""))
        row = con.execute("SELECT password_hash FROM users WHERE id=?",(user_id,)).fetchone()
        if not row or not password_verify(old,row["password_hash"]): raise ApiError(401,"当前密码不正确")
        if len(new)<12: raise ApiError(400,"新密码至少 12 位")
        with con: con.execute("UPDATE users SET password_hash=?,token_version=token_version+1 WHERE id=?",(password_hash(new),user_id))
        self.send_json(200,{"status":"updated","session_revoked":True})

    def communication(self, con, user_id, method):
        team=self.require_team_role(con,user_id,("owner","admin"))
        if method=="PUT":
            try: cfg=transport.validate(self.json_body())
            except ValueError as exc: raise ApiError(400,str(exc))
            with con:
                policy.write(con,'communication:'+team,cfg)
                audit(con,team,user_id,"update","communication",team)
        elif method!="GET": raise ApiError(405,"Method not allowed")
        self.send_json(200,transport.config(con,team))

    def retire(self,con,user_id,mid,delete):
        team=self.require_team_role(con,user_id,("owner","admin"))
        body=self.json_body()
        remote=body.get("uninstall")
        if type(remote) is not bool or (not delete and not remote):
            raise ApiError(400,"请明确选择是否卸载节点")
        with con:
            con.execute("BEGIN IMMEDIATE")
            m=con.execute("SELECT * FROM machines WHERE id=? AND team_id=?",(mid,team)).fetchone()
            if not m:raise ApiError(404,"节点不存在")
            if body.get("confirm")!=m["name"]:raise ApiError(400,"请输入完整节点名称确认")
            expire_lifecycle_commands(con,mid)
            if con.execute("SELECT 1 FROM agent_commands WHERE machine_id=? AND command_type='upgrade_agent' AND status IN ('pending','running')",(mid,)).fetchone():
                raise ApiError(409,"请等待节点升级完成")
            pending=con.execute("SELECT * FROM agent_commands WHERE machine_id=? AND command_type='uninstall' AND status IN ('pending','running')",(mid,)).fetchone()
            if pending and remote:raise ApiError(409,"已有卸载请求，请在操作记录中查看")
            if not remote:
                if pending and pending['status']=='running' and not body.get('acknowledge_running'):
                    raise ApiError(409,"节点可能正在卸载，不能通过删除记录中止已执行的操作")
                self.erase_machine(con,team,mid,user_id)
                result={"status":"deleted"}
            else:
                if not (PUBLIC_BASE_URL.startswith('https://') or urllib.parse.urlsplit(PUBLIC_BASE_URL).hostname in ('localhost','127.0.0.1','::1')):
                    raise ApiError(409,"远程卸载要求主控配置 HTTPS 地址")
                if not m['agent_token_hash'] or not m['can_retire']:
                    raise ApiError(409,"请先使用本节点安装命令升级至支持远程卸载的 Agent")
                if con.execute("SELECT 1 FROM agent_commands WHERE machine_id=? AND status IN ('pending','running')",(mid,)).fetchone():
                    raise ApiError(409,"请等待已有节点任务完成")
                cid=uid()
                payload=json.dumps(dict(delete=delete,ticket=secrets.token_hex(32)))
                con.execute("INSERT INTO agent_commands(id,team_id,machine_id,command_type,payload_json,status,created_by,created_at) VALUES(?,?,?,'uninstall',?,'pending',?,?)",(cid,team,mid,payload,user_id,utcnow()))
                con.execute("UPDATE machines SET pairing_code_hash=NULL,pairing_expires_at=NULL WHERE id=?",(mid,))
                audit(con,team,user_id,"uninstall_requested","machine",mid,dict(delete=delete))
                result={"status":"queued","command_id":cid}
        self.send_json(202 if remote else 200,result)

    def erase_machine(self,con,team,mid,actor):
        # All instance descendants, counters, quotas, snapshots, links and commands
        # reference their owners with ON DELETE CASCADE. Keep audit history.
        con.execute("DELETE FROM machines WHERE id=? AND team_id=?",(mid,team))
        audit(con,team,actor,"delete","machine",mid)

    def receipt(self,con):
        body=self.json_body()
        cid=body.get('id')
        token=body.get('ticket')
        phase=body.get('phase')
        if not isinstance(cid,str) or not isinstance(token,str) or not re.fullmatch('[a-f0-9]{64}',token):
            raise ApiError(400,"Invalid receipt")
        with con:
            con.execute("BEGIN IMMEDIATE")
            row=con.execute("SELECT * FROM agent_commands WHERE id=? AND command_type='uninstall' AND status='running'",(cid,)).fetchone()
            if not row:raise ApiError(409,"No active removal")
            payload=json.loads(row['payload_json'])
            if body.get('machine_id')!=row['machine_id'] or not hmac.compare_digest(payload.get("ticket",""),token):
                raise ApiError(403,"Invalid receipt")
            mid=row['machine_id']
            if phase=='authorize' and not payload.get('authorized'):
                if (dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(row['claimed_at'])).total_seconds()>600:
                    raise ApiError(409,"Expired removal")
                payload['authorized']=True
                con.execute("UPDATE agent_commands SET payload_json=? WHERE id=?",(json.dumps(payload),cid))
            elif phase in ('complete','failed') and payload.get('authorized'):
                ok=phase=='complete'
                con.execute("UPDATE agent_commands SET status=?,payload_json='{}',result_json=?,completed_at=? WHERE id=?",
                            ('succeeded' if ok else 'failed',json.dumps({'removal':phase}),utcnow(),cid))
                if ok:
                    if payload['delete']:
                        self.erase_machine(con,row['team_id'],mid,row['created_by'])
                    else:
                        con.execute("UPDATE machines SET agent_token_hash=NULL,agent_status='unpaired',agent_url='',core_running=0,can_retire=0,can_upgrade=0,transport='' WHERE id=?",(mid,))
                audit(con,row['team_id'],row['created_by'],'uninstall_'+phase,'machine',mid)
            else:
                raise ApiError(409,"Invalid phase")
        self.send_json(200,dict(status=phase))

    def agent_api(self, con: sqlite3.Connection, path: str, method: str) -> None:
        upgrade = re.fullmatch(r"/agent/v1/upgrades/([a-f0-9-]{36})/([a-z0-9_-]+)",path)
        if upgrade and method == "GET":
            return self.upgrade_resource(con, *upgrade.groups())
        if path == "/agent/v1/pair" and method == "POST":
            body = self.json_body(); code = str(body.get("pairing_code", ""))
            if not code: raise ApiError(400,"Missing pairing code")
            code_hash = hashlib.sha256(code.encode()).hexdigest()
            machine = con.execute("SELECT * FROM machines WHERE pairing_code_hash=? AND julianday(pairing_expires_at)>julianday('now')",(code_hash,)).fetchone()
            if not machine: raise ApiError(401,"配对码无效或已过期")
            agent_token = secrets.token_hex(32)
            with con:
                paired = con.execute("UPDATE machines SET agent_token_hash=?,can_retire=0,can_upgrade=0,transport='',agent_url='',last_seen_at=NULL,core_version='',cli_version='',core_running=0,pairing_code_hash=NULL,pairing_expires_at=NULL,hostname=CASE WHEN ?='' THEN hostname ELSE ? END,os=CASE WHEN ?='' THEN os ELSE ? END,agent_version=? WHERE id=? AND pairing_code_hash=?",(hashlib.sha256(agent_token.encode()).hexdigest(),str(body.get("hostname","")),str(body.get("hostname","")),str(body.get("os","")),str(body.get("os","")),str(body.get("agent_version","")),machine["id"],code_hash))
                if paired.rowcount != 1:
                    raise ApiError(401, "配对码无效或已过期")
                # A pairing code may move an existing machine to a different host.
                # Keep rules and counters, revoke prior forwarding permissions.
                con.execute("DELETE FROM diag_live WHERE a IN (SELECT id FROM node_instances WHERE machine_id=?)",(machine["id"],))
                con.execute("UPDATE agent_commands SET status='failed',completed_at=? WHERE command_type='diag_ping' AND machine_id=? AND status IN ('pending','running')",(utcnow(),machine["id"]))
                con.execute("UPDATE mapping_nodes SET config='{}',inventory='[]',seen=0,revision=revision+1 WHERE mid=?",(machine['id'],))
                con.execute("UPDATE mapping_rules SET probe='' WHERE mid=?",(machine['id'],))
            transport.invalidate()
            self.send_json(200,{"machine_id":machine["id"],"agent_token":agent_token,"poll_interval_seconds":transport.config(con,machine["team_id"])["poll"]}); return
        if path == "/agent/v1/heartbeat" and method == "POST":
            machine = self.agent_machine(con); body = self.json_body(); now = utcnow()
            try:
                source = getattr(self,'agent_source',None) or SECURITY.identify(self.client_address[0],self.headers)['client_ip']
            except (ValueError,AttributeError):
                source = None
            with con:
                con.execute("BEGIN IMMEDIATE")
                machine=self.agent_machine(con)
                diagnostics.machine_change(con,machine,source,body.get('core_running'),int(time.time()))
                if source:
                    con.execute("INSERT OR REPLACE INTO node_addresses VALUES(?,?)",(machine['id'],str(source)))
                agent_url = str(body.get("panel_url") or "")[:1024]
                con.execute("UPDATE machines SET agent_url=?,transport=?,can_retire=?,can_upgrade=? WHERE id=?",(agent_url,"ws" if getattr(self,"is_ws",False) else "http",int(body.get("can_retire") is True),int(body.get("can_upgrade") is True),machine["id"]))
                con.execute("UPDATE machines SET hostname=?,os=?,agent_version=?,core_version=?,cli_version=?,core_running=?,agent_status='online',last_seen_at=? WHERE id=?",(str(body.get("hostname","")),str(body.get("os","")),str(body.get("agent_version","")),str(body.get("core_version") or ""),str(body.get("cli_version") or ""),1 if body.get("core_running") else 0,now,machine["id"]))
                # Bind the heartbeat to this trial, including same-version reinstalls.
                trial=body.get("upgrade_id")
                if isinstance(trial,str) and trial:
                    con.execute("""UPDATE agent_commands SET result_json=? WHERE id=? AND machine_id=?
                        AND command_type='upgrade_agent' AND status='running'""",
                        (json.dumps({"heartbeat":body.get("agent_version"),"panel_url":agent_url}),trial,machine["id"]))
                for report in body.get("instances",[]):
                    instance_id = str(report.get("instance_id","")); instance_name = str(report.get("instance_name",""))
                    inst = con.execute("SELECT id FROM node_instances WHERE id=? AND machine_id=? AND instance_name=?",(instance_id,machine["id"],instance_name)).fetchone()
                    if not inst: continue
                    status = str(report.get("telemetry_status") or "unknown")
                    con.execute("UPDATE node_instances SET observed_state=?,virtual_ipv4=COALESCE(NULLIF(reserved_ip,''),?,virtual_ipv4),node_peer_id=COALESCE(?,node_peer_id),telemetry_status=?,telemetry_error=?,last_telemetry_at=CASE WHEN ?='ok' THEN ? ELSE last_telemetry_at END WHERE id=?",(str(report.get("state","unknown")),report.get("virtual_ipv4"),report.get("node_peer_id"),status,report.get("telemetry_error"),status,now,instance_id))
                    rx = max(0,int(report.get("rx_bytes") or 0)); tx = max(0,int(report.get("tx_bytes") or 0))
                    if status == "ok" and report.get("rx_bytes") is not None and report.get("tx_bytes") is not None:
                        policy.record(con, instance_id, now, rx, tx, report.get("counters"))
                    if status == "ok" and "peers" in report:
                        peers = report.get("peers") or []
                        con.execute("DELETE FROM peer_snapshots WHERE instance_id=?",(instance_id,))
                        for peer in peers[:1000]:
                            con.execute("""INSERT INTO peer_snapshots(instance_id,peer_id,ipv4,hostname,next_hop_peer_id,cost,mode,tunnel_type,nat_type,latency_ms,loss_rate,rx_bytes,tx_bytes,rx_packets,tx_packets,version,observed_at)
                              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",(instance_id,str(peer.get("peer_id","")),str(peer.get("ipv4") or ""),str(peer.get("hostname") or ""),peer.get("next_hop_peer_id"),int(peer.get("cost") or 0),str(peer.get("mode") or "unknown"),peer.get("tunnel_type"),peer.get("nat_type"),peer.get("latency_ms"),peer.get("loss_rate"),int(peer.get("rx_bytes") or 0),int(peer.get("tx_bytes") or 0),int(peer.get("rx_packets") or 0),int(peer.get("tx_packets") or 0),peer.get("version"),now))
                        # Reject a malformed diagnostic sample without losing the heartbeat.
                        con.execute("SAVEPOINT diag")
                        try:
                            diagnostics.observe(con,machine["team_id"],instance_id,peers,int(time.time()))
                        except (ValueError,TypeError,OverflowError,KeyError,AttributeError) as exc:
                            con.execute("ROLLBACK TO diag")
                            print("Skipped diagnostic sample:",type(exc).__name__,flush=True)
                        finally:con.execute("RELEASE diag")
                blocked = policy.blocked(policy.summary(con,machine["team_id"],machine["id"]))
                detached = [x[0] for x in con.execute("SELECT id FROM node_instances WHERE machine_id=? AND bound=0 ORDER BY id",(machine["id"],))]
                if detached:
                    blocked["detached"] = detached
            cfg = policy.settings(con)
            comm = transport.config(con,machine["team_id"])
            response = {"status":"ok","communication":comm,"quota":blocked,"log_mb":cfg["log_mb"] if cfg["auto"] else 0,
                        "agent_log_mb":cfg["agent_log_mb"] if cfg["auto"] else 0}
            if body.get("mapping_v1") is True:
                try:
                    with con:
                        con.execute("BEGIN IMMEDIATE")
                        machine=self.agent_machine(con)
                        response["mapping"]=portmap.sync(con,machine,body.get("mapping"),blocked,comm,now,
                            int(BIND_ADDR.rsplit(":",1)[1]), PUBLIC_BASE_URL)
                except (ValueError,TypeError,KeyError,OverflowError,AttributeError) as exc:
                    print("Mapping synchronization failed:",type(exc).__name__,flush=True)
                    response["mapping"]={"rules":[],"error":True}
            self.send_json(200,response); return
        if path == "/agent/v1/commands/next" and method == "GET":
            machine = self.agent_machine(con)
            with con:
                con.execute("BEGIN IMMEDIATE")
                machine=self.agent_machine(con)
                expire_lifecycle_commands(con,machine["id"])
                claim=self.headers.get("X-ETCC-Claim","")
                if claim and not re.fullmatch("[a-f0-9]{32}",claim):
                    raise ApiError(400,"Invalid claim")
                row=None
                if claim:
                    row=con.execute("SELECT * FROM agent_commands WHERE machine_id=? AND claim_key=? AND status='running'",(machine["id"],claim)).fetchone()
                if not row:
                    row=con.execute("SELECT * FROM agent_commands WHERE machine_id=? AND status='pending' ORDER BY created_at,rowid LIMIT 1",(machine["id"],)).fetchone()
                    if row:
                        con.execute("UPDATE agent_commands SET status='running',claimed_at=?,claim_key=? WHERE id=? AND status='pending'",(utcnow(),claim,row["id"]))
                # Only the immutable panel release may supply executable assets.
                # Keep the blobs out of SQLite and bind retries to the queued hashes.
                if row and row["command_type"]=="upgrade_agent":
                    hashes,files=upgrade_assets()
                    manifest=json.loads(row["payload_json"])
                    error=upgrade_error(machine)
                    if (error or manifest.get("version") != APP_VERSION or manifest.get("sha256") != hashes
                            or type(manifest.get("force")) is not bool):
                        result=json.dumps({"error":error or "主控升级包已变化，请重新下发"},ensure_ascii=False)
                        con.execute("UPDATE agent_commands SET status='failed',completed_at=?,result_json=? WHERE id=?",(utcnow(),result,row["id"]))
                        row=None
                    elif "plan" not in manifest:
                        manifest["plan"] = self.upgrade_plan(con, machine["team_id"])
                        con.execute("UPDATE agent_commands SET payload_json=? WHERE id=?",
                                    (json.dumps(manifest), row["id"]))
            # Commit expiry and claims before any network write, including an empty queue.
            command=None if row is None else {"id":row["id"],"command_type":row["command_type"],"payload":json.loads(row["payload_json"] or "{}")}
            if command and command["command_type"]=="upgrade_agent":
                command["payload"]=manifest
                command["payload"]["files"]={k:base64.b64encode(v).decode("ascii") for k,v in files.items()}
            self.send_json(200,{"command":command}); return
        m = re.fullmatch(r"/agent/v1/commands/([^/]+)/result",path)
        if m and method == "POST":
            command_id = m.group(1); body = self.json_body()
            status = str(body.get("status","failed"))
            if status not in ("succeeded","failed"): raise ApiError(400,"Invalid command status")
            con.execute("BEGIN IMMEDIATE")
            machine = self.agent_machine(con)
            row = con.execute("SELECT * FROM agent_commands WHERE id=? AND machine_id=?",(command_id,machine["id"])).fetchone()
            if not row: raise ApiError(404,"Command not found")
            if row['command_type']=='uninstall' and status=='succeeded':
                raise ApiError(409,"Removal requires a separate receipt")
            if row["status"] in ("succeeded","failed"):
                self.send_json(200,{"status":"recorded"}); return
            if row["status"]!="running":
                raise ApiError(409,"Command not claimed")
            result = body.get("result",{}) if isinstance(body.get("result",{}),dict) else {"detail":str(body.get("result"))}
            if row["command_type"]=="portal_read":
                if status=="succeeded" and len(json.dumps(result))<=65536:
                    control.replies((row["created_by"],command_id),result)
                else:
                    status="failed"
                result={"status":status}
            if row["command_type"]=="upgrade_agent" and status=="succeeded":
                manifest = json.loads(row["payload_json"])
                target = manifest["version"]
                receipt = json.loads(row["result_json"] or "{}")
                url = manifest.get("plan", {}).get("panel_url")
                if (result.get("version") != target or machine["agent_version"] != target or
                        receipt.get("heartbeat") != target or not url or receipt.get("panel_url") != url or
                        result.get("panel_url") != url or (manifest["force"] and result.get("easytier") != "forced")):
                    raise ApiError(409,"请等待目标版本节点从新地址确认升级")
                result.update(core_version=machine["core_version"], cli_version=machine["cli_version"])
            now = utcnow()
            with con:
                con.execute("UPDATE agent_commands SET status=?,result_json=?,completed_at=? WHERE id=?",(status,json.dumps(result,ensure_ascii=False)[:16000],now,command_id))
                if row["command_type"]=="diag_ping":
                    diagnostics.probe_result(con,row,status,result,int(time.time()))
                if row["command_type"]=="deploy_config" and row["instance_id"]:
                    diagnostics.event(con,row["instance_id"],None,int(time.time()),'config','配置下发成功' if status=='succeeded' else '配置下发失败')
                if row["command_type"]=="restart_core" and status=="succeeded":
                    for a, in con.execute("SELECT id FROM node_instances WHERE machine_id=? AND bound=1",(machine['id'],)):
                        diagnostics.event(con,a,None,int(time.time()),'core','Core 重启成功')
                if row["command_type"]=="uninstall":
                    con.execute("UPDATE agent_commands SET payload_json='{}' WHERE id=?",(command_id,))
                if status == "succeeded":
                    cmd = con.execute("SELECT instance_id,command_type,payload_json FROM agent_commands WHERE id=?",(command_id,)).fetchone()
                    if cmd and cmd["instance_id"] and cmd["command_type"]=="deploy_config":
                        con.execute("UPDATE node_instances SET desired_state='running' WHERE id=?",(cmd["instance_id"],))
                    if cmd and cmd["command_type"] in ("apply_network_link","remove_network_link"):
                        payload = json.loads(cmd["payload_json"] or "{}")
                        link_id = str(payload.get("link_id") or "")
                        if cmd["command_type"] == "apply_network_link":
                            con.execute("UPDATE network_links SET status='applied',applied_at=?,last_error=NULL,last_result_json=?,updated_at=? WHERE id=?",(now,json.dumps(result,ensure_ascii=False)[:16000],now,link_id))
                        else:
                            link_id = str(payload.get("link_id") or "")
                            snap = con.execute("SELECT * FROM network_link_snapshots WHERE link_id=?",(link_id,)).fetchone()
                            link = con.execute("SELECT gateway_instance_a_id,gateway_instance_b_id,team_id FROM network_links WHERE id=?",(link_id,)).fetchone()
                            if snap and link:
                                for inst_id, original in ((link["gateway_instance_a_id"],snap["original_a_toml"]),(link["gateway_instance_b_id"],snap["original_b_toml"])):
                                    version = int(con.execute("SELECT COALESCE(MAX(version),0)+1 FROM configs WHERE instance_id=?",(inst_id,)).fetchone()[0])
                                    con.execute("INSERT INTO configs(id,instance_id,version,toml,created_by,created_at) VALUES(?,?,?,?,NULL,?)",(uid(),inst_id,version,original,now))
                                    con.execute("UPDATE node_instances SET config_version=? WHERE id=?",(version,inst_id))
                                con.execute("DELETE FROM network_link_snapshots WHERE link_id=?",(link_id,))
                            con.execute("UPDATE network_links SET status='removed',last_error=NULL,last_result_json=?,updated_at=? WHERE id=?",(json.dumps(result,ensure_ascii=False)[:16000],now,link_id))
                else:
                    cmd = con.execute("SELECT command_type,payload_json FROM agent_commands WHERE id=?",(command_id,)).fetchone()
                    if cmd and cmd["command_type"] in ("apply_network_link","remove_network_link"):
                        payload = json.loads(cmd["payload_json"] or "{}")
                        link_id = str(payload.get("link_id") or "")
                        if cmd["command_type"] == "apply_network_link":
                            rolled_back = bool(result.get("rolled_back"))
                            next_state = "failed" if rolled_back else "error"
                            con.execute("UPDATE network_links SET status=?,last_error=?,last_result_json=?,updated_at=? WHERE id=?",(next_state,str(result.get("error") or "Agent apply failed")[:2000],json.dumps(result,ensure_ascii=False)[:16000],now,link_id))
                            if rolled_back:
                                snap = con.execute("SELECT * FROM network_link_snapshots WHERE link_id=?",(link_id,)).fetchone()
                                link = con.execute("SELECT gateway_instance_a_id,gateway_instance_b_id FROM network_links WHERE id=?",(link_id,)).fetchone()
                                if snap and link:
                                    for inst_id, original in ((link["gateway_instance_a_id"],snap["original_a_toml"]),(link["gateway_instance_b_id"],snap["original_b_toml"])):
                                        version = int(con.execute("SELECT COALESCE(MAX(version),0)+1 FROM configs WHERE instance_id=?",(inst_id,)).fetchone()[0])
                                        con.execute("INSERT INTO configs(id,instance_id,version,toml,created_by,created_at) VALUES(?,?,?,?,NULL,?)",(uid(),inst_id,version,original,now))
                                        con.execute("UPDATE node_instances SET config_version=? WHERE id=?",(version,inst_id))
                                    con.execute("DELETE FROM network_link_snapshots WHERE link_id=?",(link_id,))
                        else:
                            next_state = "applied" if bool(result.get("rolled_back")) else "error"
                            con.execute("UPDATE network_links SET status=?,last_error=?,last_result_json=?,updated_at=? WHERE id=?",(next_state,str(result.get("error") or "Agent remove failed")[:2000],json.dumps(result,ensure_ascii=False)[:16000],now,link_id))
            self.send_json(200,{"status":"recorded"}); return
        raise ApiError(404,"Agent endpoint not found")


def agent_uninstaller():
    return """#!/usr/bin/env bash
set -euo pipefail
for python in /usr/bin/python3 /usr/local/bin/python3; do
  if [[ -x "$python" ]] && "$python" -I -B -c 'import tomllib' 2>/dev/null; then
    # Keep local custom-path uninstall retryable even after its unit was removed.
    if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
      here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
      if [[ -f "$here/.etcc-agent" ]]; then set -- --dir "$here" "$@"; fi
    fi
    exec "$python" -I -B - uninstall "$@" <<'ETCC_AGENT'
""" + (ROOT.parent/"scripts/node.py").read_text() + """ETCC_AGENT
  fi
done
echo '需要系统 Python 3.11+' >&2
exit 1
"""


def sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def upgrade_error(machine):
    if not machine["agent_token_hash"]:
        return "请先安装并配对节点"
    version=machine["agent_version"]
    current=tuple(map(int,version.split("."))) if re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}",version) else ()
    if not machine["can_upgrade"] or current<(1,0,2):
        return "当前节点不支持自动升级，请在原主机手动升级到 v1.0.2 或更高版本，使用 HTTPS 连接后等待心跳"
    try:
        u = urllib.parse.urlsplit(PUBLIC_BASE_URL)
        if (len(PUBLIC_BASE_URL) > 1024 or not u.hostname or u.hostname == "panel.example.com" or u.port == 0 or
                not re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?",PUBLIC_BASE_URL) or
                (u.scheme != "https" and u.hostname not in ("localhost","127.0.0.1","::1"))):
            raise ValueError
    except ValueError:
        return "请先在访问与域名中设置节点可访问的 HTTPS 地址"
    if current>tuple(map(int,APP_VERSION.split("."))):
        return "节点版本高于主控，不能自动降级"


def upgrade_assets():
    files={name:(ROOT.parent/"agent"/name).read_bytes() for name in ("agent.py","ws.zip")}
    return {k:hashlib.sha256(v).hexdigest() for k,v in files.items()},files


def expire_lifecycle_commands(con,mid=None):
    # Do not run stale upgrades or removals when a disconnected host returns.
    sql="""UPDATE agent_commands SET status='failed',completed_at=?,payload_json='{}',
           result_json=CASE WHEN status='pending' THEN ? ELSE ? END
           WHERE command_type=? AND
           ((status='pending' AND julianday(created_at)<=julianday('now','-24 hours')) OR
            (status='running' AND julianday(claimed_at)<=julianday('now','-30 minutes')))"""
    if mid is not None:sql+=" AND machine_id=?"
    for kind,name in (("uninstall","卸载"),("upgrade_agent","升级")):
        args=[utcnow(),json.dumps({"error":name+"命令已过期，未领取"}),
              json.dumps({"error":"未收到"+name+"完成回执，请人工核实节点状态"}),kind]
        if mid is not None:args.append(mid)
        con.execute(sql,args)


def cleanup_storage() -> None:
    con = db_connect()
    try:
        with policy.CLEAN_LOCK:
            cfg = policy.settings(con)
            last = policy.read(con,"last_cleanup").get("time")
            if cfg["auto"] and (not last or time.time()-dt.datetime.fromisoformat(last).timestamp() >= cfg["interval_minutes"]*60
                                or policy.db_used(con) >= cfg["database_mb"]*policy.MIB*cfg["cleanup_percent"]/100):
                policy.prune(con,PACKAGE_DIR,BACKUP_DIR,cfg,RUNTIME,"auto")
        with con:
            con.execute("DELETE FROM login_guard WHERE expires<=?", (time.time(),))
            expire_lifecycle_commands(con)
            con.execute("""UPDATE agent_commands SET status='failed',completed_at=?,result_json='{"error":"检测已过期"}'
                WHERE command_type='diag_ping' AND status IN ('pending','running')
                AND CAST(strftime('%s',created_at) AS INTEGER)<?""",(utcnow(),int(time.time())-150))
            con.execute("DELETE FROM diag_live WHERE stamp<? OR a IN (SELECT id FROM node_instances WHERE NOT bound)",(int(time.time())-3600,))
            con.execute("""UPDATE agent_commands SET status='failed',result_json=?,completed_at=?
                WHERE status IN ('pending','running') AND julianday(created_at)<julianday('now','-7 days')""",
                (json.dumps({"error":"command expired after 7 days"}),utcnow()))
    except Exception as exc:
        print(f"[{utcnow()}] storage cleanup failed: {exc}",flush=True)
    finally:
        con.close()


def local_services():
    mark=DB_PATH.parent/'last-backup'
    while not STOP.is_set():
        try:
            if NATIVE:
                with closing(db_connect()) as db:
                    policy.rotate_log(DB_PATH.parent, policy.settings(db))
            with access.lock:
                cfg=access.config()
                if not STOP.is_set() and cfg["PANEL_DOMAIN"] and not access.status()["https"]:
                    try:
                        access.start(cfg)
                    except (OSError, ValueError) as exc:
                        print(f"Caddy: {exc}",flush=True)
            now=dt.datetime.now()
            day=now.date().isoformat()
            if now.hour==int(cfg["BACKUP_HOUR"]) and (not mark.exists() or mark.read_text()!=day):
                with subprocess.Popen([sys.executable,"-I","-B",str(ROOT.parent/"scripts/backup-db.py")]) as backup:
                    deadline=time.monotonic()+600
                    while backup.poll() is None:
                        if STOP.wait(.2) or time.monotonic()>deadline:
                            backup.terminate()
                            try: backup.wait(timeout=3)
                            except subprocess.TimeoutExpired: backup.kill()
                            break
                    if backup.wait()==0 and not STOP.is_set():
                        mark.write_text(day)
        except Exception as exc: print(f"Local service: {exc}",flush=True)
        STOP.wait(60)


def maintenance_loop() -> None:
    while True:
        try:
            RUNTIME.queue(automatic=True)
        except (OSError, ValueError) as exc:
            print(f"Could not check EasyTier update settings: {exc}", flush=True)
        if STOP.wait(60):return
        control.replies()  # Purge expired one-use exports even when the portal is idle.
        cleanup_storage()
        try:
            with closing(db_connect()) as stats:
                quality.sample(stats)
        except Exception as exc:
            print(f"Link sampling failed: {type(exc).__name__}",flush=True)


def main(ready_fd=None, *, notify=None) -> None:
    if NATIVE and (not (ROOT.parent/".etcc").is_file() or not DB_PATH.is_file()
                                   or not access.read(access.path).get("JWT_SECRET")):
        raise SystemExit("安装标记、数据库或密钥缺失，拒绝启动空面板")
    if not JWT_SECRET or len(JWT_SECRET) < 32:
        raise SystemExit("JWT_SECRET must be configured with at least 32 characters in config.env")
    if not PUBLIC_BASE_URL:
        print("WARNING: PUBLIC_BASE_URL is empty; node install links will be unavailable until configured.",flush=True)
    try:
        host, port_text = BIND_ADDR.rsplit(":", 1)
        port = int(port_text)
        if not host or not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise SystemExit("BIND_ADDR must look like 127.0.0.1:8080")
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    os.umask(0o077)
    init_db()
    cleanup_storage()
    try:
        httpd = http.server.ThreadingHTTPServer((host, port), Handler)
    except OSError as exc:
        raise SystemExit(f"Cannot listen on BIND_ADDR={BIND_ADDR}: {exc}") from exc
    local = None
    marker = Path(".etcc")
    original = marker.stat() if NATIVE else None
    lock = Path("data/panel.lock")
    original_lock = lock.stat() if NATIVE else None

    def keep_running():
        if STOP.is_set():
            return False
        if not NATIVE:
            return True
        try:
            return (not Path("data/.stop").exists() and DB_PATH.is_file()
                    and os.path.samestat(marker.stat(), original)
                    and os.path.samestat(lock.stat(),original_lock)
                    and Path(".").samefile(ROOT.parent))
        except OSError:
            return False

    try:
        if NATIVE and PANEL_DOMAIN:
            with access.lock:
                access.start(access.config())
        threading.Thread(target=maintenance_loop, daemon=True).start()
        if os.environ.get("ET_CONFIG"):
            local=threading.Thread(target=local_services,daemon=True)
            local.start()
        if notify is not None:
            notify()
        if ready_fd is not None:
            os.write(ready_fd,b"1")
            os.close(ready_fd)
        while httpd and keep_running():
            print(f"easytier-panel {APP_VERSION} listening on {BIND_ADDR}",flush=True)
            with httpd:
                httpd.timeout=.2
                while keep_running() and not hasattr(httpd,"next_server"):
                    httpd.handle_request()
            httpd=getattr(httpd,"next_server",None)
    finally:
        STOP.set()
        if httpd:
            httpd.server_close()
        with access.lock:
            access.stop()
        if local:
            local.join(timeout=5)


if __name__ == "__main__":
    main()
