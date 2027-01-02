#!/usr/bin/env python3
"""easytier-panel node Agent. Python 3.11+, bundled WebSocket transport."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import platform
import shutil
import signal
import socket
import secrets
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0,str(Path(__file__).resolve().with_name("ws.zip")))
VERSION = "1.3.0"
INSTALL_URL = SERVER_URL = os.environ.get("ET_PANEL_URL", "").rstrip("/")
PAIRING_CODE = os.environ.get("ET_PANEL_PAIRING_CODE", "")
STATE_DIR = Path(os.environ.get("ET_AGENT_STATE_DIR", "/opt/easytier-agent/state"))
CONFIG_DIR = Path(os.environ.get("ET_AGENT_CONFIG_DIR", "/opt/easytier-agent/config"))
CORE_BIN = Path(os.environ.get("ET_EASYTIER_CORE_BIN", "/opt/easytier-agent/bin/easytier-core"))
CLI_BIN = Path(os.environ.get("ET_EASYTIER_CLI_BIN", "/opt/easytier-agent/bin/easytier-cli"))
RPC_PORTAL = os.environ.get("ET_AGENT_RPC_PORTAL", "127.0.0.1:15888")
POLL_INTERVAL = max(2, int(os.environ.get("ET_AGENT_POLL_INTERVAL", "15")))
UPDATES = Path(os.environ["ET_AGENT_UPDATE_DIR"]) if os.environ.get("ET_AGENT_UPDATE_DIR") else None
TOKEN_FILE = STATE_DIR / "agent.token"
RUNNING = True
LAST_STARTED = None


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


def request_json(method: str, path: str, token: str | None = None, payload: dict | None = None, timeout: int = 30, claim: str = "") -> dict:
    url = SERVER_URL + path
    data = json.dumps(payload or {}).encode() if payload is not None else None
    headers = {"User-Agent": f"easytier-agent/{VERSION}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if claim:headers["X-ETCC-Claim"]=claim
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1000]
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc
    return json.loads(raw or b"{}")


def hostname() -> str:
    return os.environ.get("HOSTNAME") or socket.gethostname()


def pair_or_load_token() -> str:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    marker = TOKEN_FILE.with_name("paired-code.sha256")
    previous = TOKEN_FILE.read_text().strip() if TOKEN_FILE.is_file() else ""
    fingerprint = hashlib.sha256(PAIRING_CODE.encode()).hexdigest()
    used_code = marker.read_text().strip() if marker.is_file() else ""
    if previous and (not PAIRING_CODE or fingerprint == used_code):
        return previous
    if not SERVER_URL or not PAIRING_CODE:
        raise RuntimeError("No Agent token found. Set ET_PANEL_URL and ET_PANEL_PAIRING_CODE to pair this node.")
    try:
        result = request_json("POST", "/agent/v1/pair", payload={
            "pairing_code": PAIRING_CODE,
            "hostname": hostname(),
            "os": sys.platform,
            "agent_version": VERSION,
        })
    except RuntimeError as exc:
        if previous and isinstance(exc.__cause__, urllib.error.HTTPError) and exc.__cause__.code == 401:
            return previous
        raise
    token = str(result.get("agent_token", ""))
    if len(token) < 32:
        raise RuntimeError("easytier-panel returned an invalid Agent token")
    temporary = TOKEN_FILE.with_suffix(".new")
    temporary.write_text(token + "\n")
    temporary.chmod(0o600)
    temporary.replace(TOKEN_FILE)
    marker.write_text(fingerprint + "\n")
    marker.chmod(0o600)
    log(f"Agent paired; token saved at {TOKEN_FILE}")
    return token


def resolve_binary(path: Path, fallback_name: str) -> Path:
    if path.is_file():
        return path
    from shutil import which
    found = which(fallback_name)
    return Path(found) if found else path


def core_is_running(proc: subprocess.Popen | None) -> bool:
    return proc is not None and proc.poll() is None


def config_files() -> list[Path]:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(p for p in CONFIG_DIR.glob("*.toml") if p.is_file())


def quota():
    state = STATE_DIR / "quota.json"
    return json.loads(state.read_text()) if state.exists() else {"all":False, "instances":[]}


def allowed_configs(rule):
    return [] if rule["all"] else [f for f in config_files() if f.stem not in rule["instances"] and f.stem not in rule.get("detached",[])]


def reconcile_quota(proc, rule):
    if not isinstance(rule, dict) or type(rule.get("all")) is not bool or not isinstance(rule.get("instances"), list):
        return proc
    previous = quota()
    if rule == previous and not (STATE_DIR/"quota-retry").exists():
        return proc
    changed = allowed_configs(previous) != allowed_configs(rule)
    retry = STATE_DIR / "quota-retry"
    if changed or retry.exists():
        retry.touch(mode=0o600)
        stop_core(proc)
        proc = None
    atomic_write_bytes(STATE_DIR/"quota.json",json.dumps(rule).encode())
    if retry.exists():
        if allowed_configs(rule) and not (STATE_DIR/"manual-stop").exists():
            proc = start_core(None)
            restore_active_network_links()
        retry.unlink(missing_ok=True)
    return proc


def check_storage_paths(config):
    # EasyTier resolves relative log and credential paths from its working directory.
    logger=config.get("file_logger")
    paths=[config.get("credential_file"),config.get("file_log_dir")]
    if isinstance(logger,dict):paths.append(logger.get("dir"))
    base=STATE_DIR.resolve()
    for value in paths:
        if not value:continue
        dest=base/"core-state"/str(value)
        if not dest.resolve().is_relative_to(base):
            raise ValueError("节点日志及凭据文件必须位于本节点 state 目录内")


def verify_local_data():
    for base in (CONFIG_DIR,STATE_DIR):
        if base.is_symlink():raise RuntimeError("节点数据目录不能是软链接")
        base.mkdir(parents=True,exist_ok=True)
        for parent,dirs,files in os.walk(base,followlinks=False):
            for name in dirs+files:
                item=Path(parent)/name
                info=item.lstat()
                if item.is_symlink() or getattr(info,"st_file_attributes",0)&0x400 or (item.is_file() and info.st_nlink>1):
                    raise RuntimeError("节点数据存在异常链接 "+str(item))


def start_core(proc: subprocess.Popen | None) -> subprocess.Popen:
    if core_is_running(proc):
        return proc
    files = allowed_configs(quota())
    if not files:
        raise RuntimeError("No managed TOML config exists; Core was not started")
    core_bin = resolve_binary(CORE_BIN, "easytier-core")
    if not core_bin.is_file():
        raise RuntimeError(f"EasyTier Core binary not found: {core_bin}")
    state = STATE_DIR / "core-state"
    state.mkdir(parents=True, exist_ok=True)
    for file in files:
        check_storage_paths(tomllib.loads(file.read_text()))
    active = CONFIG_DIR
    if quota()["instances"] or quota().get("detached"):
        # Keep the source TOMLs intact. Only the permitted instances enter Core's directory.
        active = STATE_DIR / "quota-active"
        active.mkdir(mode=0o700, exist_ok=True)
        for old in active.glob("*.toml"):
            old.unlink()
        for file in files:
            atomic_write_bytes(active/file.name,file.read_bytes())
    args = [str(core_bin.resolve()), "--config-dir", str(active.resolve()),
            "--rpc-portal", RPC_PORTAL, "--rpc-portal-whitelist", "127.0.0.1/32,::1/128"]
    with open(STATE_DIR / "easytier-core.log", "ab", buffering=0) as log_file:
        env = dict(os.environ, XDG_STATE_HOME=str(state.resolve()), XDG_DATA_HOME=str(state.resolve()))
        # Never inherit a host's EasyTier file locations or the panel pairing secret.
        for key in ("ET_FILE_LOG_DIR","ET_CREDENTIAL_FILE","ET_CONFIG_DIR","ET_CONFIG_FILE","ET_PANEL_PAIRING_CODE"):
            env.pop(key,None)
        proc = subprocess.Popen(args, cwd=state, env=env, stdin=subprocess.DEVNULL,
                                stdout=log_file, stderr=subprocess.STDOUT, start_new_session=os.name!="nt")
    time.sleep(1.0)
    if proc.poll() is not None:
        raise RuntimeError(f"EasyTier Core exited during startup (code {proc.returncode}); inspect {STATE_DIR/'easytier-core.log'}")
    global LAST_STARTED
    LAST_STARTED = proc
    log(f"EasyTier Core started with {len(files)} config file(s)")
    return proc


def stop_core(proc: subprocess.Popen | None) -> None:
    if MAPPER:MAPPER.invalidate()
    if not core_is_running(proc):
        return
    assert proc is not None
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    log("EasyTier Core stopped")


def restart_core(proc: subprocess.Popen | None) -> subprocess.Popen:
    stop_core(proc)
    new_proc = start_core(None)
    restore_active_network_links()
    return new_proc


class NetworkLinkError(RuntimeError):
    def __init__(self, message: str, rolled_back: bool = False):
        super().__init__(message)
        self.rolled_back = rolled_back


def run_system(args: list[str], input_text: str | None = None, timeout: int = 15, check: bool = True):
    result = subprocess.run(args, input=input_text, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or f"exit {result.returncode}").strip()[:1000]
        raise RuntimeError(f"{args[0]} failed: {detail}")
    return result


def system_binary(name: str) -> str:
    from shutil import which
    found = which(name)
    if not found:
        raise RuntimeError(f"Required system tool is missing: {name}")
    return found


def network_links_dir() -> Path:
    path = STATE_DIR / "network-links"
    path.mkdir(parents=True, exist_ok=True)
    return path


def link_state_path(link_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", link_id):
        raise RuntimeError("Invalid network link id")
    return network_links_dir() / f"{link_id}.json"


def atomic_write_bytes(path: Path, content: bytes, mode: int = 0o600) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(temp,"wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp,mode)
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def parse_ipv4_network(value: str, label: str) -> ipaddress.IPv4Network:
    try:
        network = ipaddress.ip_network(value, strict=False)
    except Exception as exc:
        raise RuntimeError(f"Invalid {label}: {value}") from exc
    if not isinstance(network, ipaddress.IPv4Network):
        raise RuntimeError(f"Only IPv4 is supported for network interconnect: {label}")
    return network


def config_link_details(text: str) -> tuple[str, ipaddress.IPv4Network]:
    config = tomllib.loads(text)
    flags = config.get("flags") if isinstance(config.get("flags"), dict) else {}
    dev_name = str(flags.get("dev_name") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", dev_name):
        raise RuntimeError("Gateway config must set [flags].dev_name (Linux interface name, max 15 chars)")
    if flags.get("no_tun") is True:
        raise RuntimeError(f"TUN is disabled for gateway interface {dev_name}")
    ipv4 = config.get("ipv4")
    if config.get("dhcp") is True:
        raise RuntimeError("DHCP gateway addresses are not supported for automatic cross-network interconnect")
    if flags.get("use_smoltcp") is True:
        raise RuntimeError("use_smoltcp must be disabled for system-kernel interconnect forwarding")
    if not isinstance(ipv4, str) or "/" not in ipv4:
        raise RuntimeError("Gateway config requires a static IPv4 with prefix, e.g. 10.20.0.1/24")
    try:
        interface = ipaddress.ip_interface(ipv4)
    except ValueError as exc:
        raise RuntimeError(f"Invalid gateway IPv4: {ipv4}") from exc
    if not isinstance(interface, ipaddress.IPv4Interface):
        raise RuntimeError("Only IPv4 gateway overlays are supported in this release")
    return dev_name, interface.network


def _json_command(args: list[str]) -> list[dict]:
    result = run_system(args)
    try:
        value = json.loads(result.stdout or "[]")
    except Exception as exc:
        raise RuntimeError(f"Invalid JSON from {' '.join(args[:3])}: {exc}") from exc
    if not isinstance(value, list):
        raise RuntimeError(f"Unexpected JSON response from {' '.join(args[:3])}")
    return value


def require_link_interface(name: str, label: str, wait_seconds: int = 20) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", name):
        raise RuntimeError(f"Invalid {label} interface name")
    deadline = time.monotonic() + wait_seconds
    last_state = "not found"
    while time.monotonic() <= deadline:
        try:
            rows = _json_command([system_binary("ip"), "-j", "link", "show", "dev", name])
            if rows and rows[0].get("ifname") == name:
                flags = rows[0].get("flags") or []
                if "UP" in flags:
                    return
                last_state = "found but not UP"
        except Exception as exc:
            last_state = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Linux interface {name} for {label} is not ready after {wait_seconds}s ({last_state})")


def route_exact(cidr: str) -> list[dict]:
    return _json_command([system_binary("ip"), "-j", "route", "show", "exact", cidr])


def ensure_overlay_route(cidr: str, dev: str) -> bool:
    routes = route_exact(cidr)
    if routes:
        if all(route.get("dev") == dev for route in routes):
            return False
        raise RuntimeError(f"Route {cidr} already exists through another interface: {routes}")
    try:
        run_system([system_binary("ip"), "route", "add", cidr, "dev", dev, "proto", "static", "metric", "42760"])
        return True
    except Exception:
        raced = route_exact(cidr)
        if raced and all(route.get("dev") == dev for route in raced):
            return False
        raise


def discover_lan_interface(cidr: str, tun_names: set[str]) -> str:
    network = parse_ipv4_network(cidr, "LAN CIDR")
    if network.prefixlen >= 31:
        raise RuntimeError(f"LAN CIDR must contain at least two host addresses: {network}")
    probe = str(network.network_address + 1)
    rows = _json_command([system_binary("ip"), "-j", "route", "get", probe])
    if not rows:
        raise RuntimeError(f"No Linux route found for LAN {network}")
    route = rows[0]
    dev = str(route.get("dev") or "")
    if not dev or dev in tun_names or route.get("gateway") or route.get("via"):
        raise RuntimeError(f"LAN {network} is not directly connected to this gateway host (route: {route})")
    return dev


def nft_table_name(link_id: str) -> str:
    return "etcc_" + re.sub(r"[^0-9a-f]", "", link_id.lower())[:12]


def _nft_iface(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", value):
        raise RuntimeError("Invalid interface name for nftables")
    return '"' + value + '"'


def apply_nft_policy(link_id: str, policy: str, side_a_ifaces: list[str], side_b_ifaces: list[str],
                     side_a_cidrs: list[str], side_b_cidrs: list[str], allowed_cidrs: list[str]) -> str:
    nft = system_binary("nft")
    table = nft_table_name(link_id)
    existing = run_system([nft, "list", "table", "inet", table], check=False)
    lines = []
    if existing.returncode == 0:
        lines.append(f"delete table inet {table}")
    lines.extend([f"table inet {table} {{", "  chain forward {", "    type filter hook forward priority -50; policy accept;"])
    allowed = [str(parse_ipv4_network(x, "allowlist CIDR")) for x in allowed_cidrs]
    allowed_a = [x for x in allowed if any(ipaddress.ip_network(x).subnet_of(ipaddress.ip_network(net)) for net in side_a_cidrs)]
    allowed_b = [x for x in allowed if any(ipaddress.ip_network(x).subnet_of(ipaddress.ip_network(net)) for net in side_b_cidrs)]
    a_set = "{ " + ", ".join(side_a_cidrs) + " }"
    b_set = "{ " + ", ".join(side_b_cidrs) + " }"
    for iface_a in side_a_ifaces:
        for iface_b in side_b_ifaces:
            a = _nft_iface(iface_a); b = _nft_iface(iface_b)
            if policy == "full":
                lines.append(f"    iifname {a} oifname {b} accept")
                lines.append(f"    iifname {b} oifname {a} accept")
            elif policy == "allowlist":
                if allowed_a:
                    allow_set = "{ " + ", ".join(allowed_a) + " }"
                    lines.append(f"    iifname {a} oifname {b} ip saddr {allow_set} ip daddr {b_set} accept")
                if allowed_b:
                    allow_set = "{ " + ", ".join(allowed_b) + " }"
                    lines.append(f"    iifname {b} oifname {a} ip saddr {allow_set} ip daddr {a_set} accept")
                lines.append(f"    iifname {a} oifname {b} ct state established,related accept")
                lines.append(f"    iifname {b} oifname {a} ct state established,related accept")
            elif policy != "isolated":
                raise RuntimeError("Unsupported network interconnect policy")
            lines.append(f"    iifname {a} oifname {b} drop")
            lines.append(f"    iifname {b} oifname {a} drop")
    lines.extend(["  }", "}"])
    run_system([nft, "-f", "-"], input_text="\n".join(lines) + "\n")
    return table


def _active_link_states(exclude: Path | None = None):
    for state_file in network_links_dir().glob("*.json"):
        if state_file == exclude:
            continue
        try:
            state = json.loads(state_file.read_text())
            if not isinstance(state, dict):
                raise ValueError("expected a JSON object")
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Cannot read active interconnect state {state_file.name}: {exc}") from exc
        yield state


def has_active_forwarding_link(exclude: Path | None = None) -> bool:
    try:
        return any(state.get("policy") in ("full", "allowlist") for state in _active_link_states(exclude))
    except RuntimeError:
        # Keep forwarding enabled when a state file cannot be read.
        return True


def _read_ip_forward() -> str:
    result = run_system([system_binary("sysctl"), "-n", "net.ipv4.ip_forward"])
    value = result.stdout.strip()
    if value not in ("0", "1"):
        raise RuntimeError("Unexpected net.ipv4.ip_forward value")
    return value


def _set_ip_forward(value: str) -> None:
    if value not in ("0", "1"):
        raise RuntimeError("Invalid ip_forward value")
    run_system([system_binary("sysctl"), "-w", f"net.ipv4.ip_forward={value}"])


def apply_linux_interconnect(payload: dict, link_id: str, state_file: Path | None = None,
                             previous_state: dict | None = None) -> dict:
    """Apply only easytier-panel-owned routes and a dedicated nftables table; never flush host firewall rules."""
    ip = system_binary("ip")
    system_binary("nft")
    system_binary("sysctl")
    dev_a, overlay_a = config_link_details(payload.get("applied_a_toml") or payload.get("config_a_toml") or "")
    dev_b, overlay_b = config_link_details(payload.get("applied_b_toml") or payload.get("config_b_toml") or "")
    if dev_a == dev_b:
        raise RuntimeError("Both EasyTier instances must use different TUN interfaces")
    lan_a = [str(parse_ipv4_network(x, "LAN A CIDR")) for x in payload.get("lan_a_cidrs", [])]
    lan_b = [str(parse_ipv4_network(x, "LAN B CIDR")) for x in payload.get("lan_b_cidrs", [])]
    overlay_a_s, overlay_b_s = str(overlay_a), str(overlay_b)
    side_a_cidrs = [overlay_a_s] + lan_a
    side_b_cidrs = [overlay_b_s] + lan_b
    all_cidrs = [ipaddress.ip_network(x) for x in side_a_cidrs + side_b_cidrs]
    for idx, left in enumerate(all_cidrs):
        for right in all_cidrs[idx+1:]:
            if left.overlaps(right):
                raise RuntimeError(f"Interconnect CIDRs overlap: {left} and {right}")
    require_link_interface(dev_a, "TUN A")
    require_link_interface(dev_b, "TUN B")
    tun_names = {dev_a, dev_b}
    lan_a_ifaces = sorted({discover_lan_interface(x, tun_names) for x in lan_a})
    lan_b_ifaces = sorted({discover_lan_interface(x, tun_names) for x in lan_b})
    side_a_ifaces = sorted(set([dev_a] + lan_a_ifaces))
    side_b_ifaces = sorted(set([dev_b] + lan_b_ifaces))
    if set(side_a_ifaces) & set(side_b_ifaces):
        raise RuntimeError("两侧 LAN/TUN 使用了相同 Linux 网卡，无法安全隔离互通流量")
    new_ifaces = set(side_a_ifaces + side_b_ifaces)
    for existing_state in _active_link_states(exclude=state_file):
        existing_ifaces = set(existing_state.get("side_a_ifaces",[]) + existing_state.get("side_b_ifaces",[]))
        if new_ifaces & existing_ifaces:
            raise RuntimeError("Linux interface is already used by another active easytier-panel interconnect; v0.8 requires disjoint gateway/LAN interfaces")
    state_dir = network_links_dir()
    baseline_file = state_dir / "ip_forward.baseline"
    state_file_preexisting = bool(state_file and state_file.exists())
    policy = str(payload.get("policy") or "isolated")
    forwarding_enabled = policy in ("full","allowlist")
    if forwarding_enabled:
        if not baseline_file.exists():
            if state_file_preexisting or has_active_forwarding_link(exclude=state_file):
                raise RuntimeError("An active interconnect exists but the saved ip_forward baseline is missing; refusing to guess a restore value")
            baseline_file.write_text(_read_ip_forward() + "\n")
            os.chmod(baseline_file, 0o600)
        _set_ip_forward("1")
    routes_added = []
    table = None
    try:
        if forwarding_enabled:
            if ensure_overlay_route(overlay_a_s, dev_a): routes_added.append({"cidr":overlay_a_s,"dev":dev_a})
            if ensure_overlay_route(overlay_b_s, dev_b): routes_added.append({"cidr":overlay_b_s,"dev":dev_b})
        table = apply_nft_policy(link_id, policy, side_a_ifaces, side_b_ifaces,
                                 side_a_cidrs, side_b_cidrs, list(payload.get("allowed_cidrs") or []))
    except Exception:
        if table:
            run_system([system_binary("nft"),"delete","table","inet",table],check=False)
        for route in routes_added:
            run_system([ip,"route","del",route["cidr"],"dev",route["dev"],"metric","42760"],check=False)
        if forwarding_enabled and not state_file_preexisting and not has_active_forwarding_link(exclude=state_file) and baseline_file.exists():
            try:
                _set_ip_forward(baseline_file.read_text().strip())
                baseline_file.unlink(missing_ok=True)
            except Exception:
                pass
        raise
    state = {
        "link_id":link_id,"policy":str(payload.get("policy") or "isolated"),"allowed_cidrs":list(payload.get("allowed_cidrs") or []),
        "instance_a_id":str(payload.get("instance_a_id") or ""),"instance_b_id":str(payload.get("instance_b_id") or ""),
        "dev_a":dev_a,"dev_b":dev_b,"overlay_a_cidr":overlay_a_s,"overlay_b_cidr":overlay_b_s,
        "lan_a_cidrs":lan_a,"lan_b_cidrs":lan_b,"side_a_ifaces":side_a_ifaces,"side_b_ifaces":side_b_ifaces,
        "side_a_cidrs":side_a_cidrs,"side_b_cidrs":side_b_cidrs,"routes_added":routes_added,"nft_table":table,
    }
    if previous_state:
        state.update({k:v for k,v in previous_state.items() if k in ("original_a_b64","original_b_b64","applied_a_sha256","applied_b_sha256","instance_a_name","instance_b_name")})
        previous_routes = previous_state.get("routes_added", [])
        route_keys = {(x.get("cidr"),x.get("dev")) for x in state.get("routes_added", [])}
        for old_route in previous_routes:
            key = (old_route.get("cidr"),old_route.get("dev"))
            if key not in route_keys:
                state.setdefault("routes_added", []).append(old_route)
                route_keys.add(key)
    if state_file:
        try:
            state_file.write_text(json.dumps(state,ensure_ascii=False,separators=(",",":")))
            os.chmod(state_file,0o600)
        except Exception:
            if table:
                run_system([system_binary("nft"),"delete","table","inet",table],check=False)
            for route in routes_added:
                run_system([ip,"route","del",route["cidr"],"dev",route["dev"],"metric","42760"],check=False)
            if forwarding_enabled and not state_file_preexisting and not has_active_forwarding_link(exclude=state_file) and baseline_file.exists():
                try:
                    _set_ip_forward(baseline_file.read_text().strip())
                    baseline_file.unlink(missing_ok=True)
                except Exception:
                    pass
            raise
    return state


def remove_linux_interconnect(state: dict, state_file: Path | None = None) -> None:
    ip = system_binary("ip")
    nft = system_binary("nft")
    table = str(state.get("nft_table") or nft_table_name(str(state.get("link_id") or "")))
    if re.fullmatch(r"etcc_[0-9a-f]{12}",table):
        existing = run_system([nft,"list","table","inet",table],check=False)
        if existing.returncode == 0:
            run_system([nft,"delete","table","inet",table])
    for route in state.get("routes_added",[]):
        cidr = str(route.get("cidr") or ""); dev = str(route.get("dev") or "")
        if cidr and re.fullmatch(r"[A-Za-z0-9_.-]{1,15}",dev):
            current = route_exact(cidr)
            owned = any(x.get("dev") == dev and str(x.get("metric")) == "42760" for x in current)
            if owned:
                run_system([ip,"route","del",cidr,"dev",dev,"metric","42760"])
    state_dir = network_links_dir()
    baseline_file = state_dir / "ip_forward.baseline"
    if not has_active_forwarding_link(exclude=state_file) and baseline_file.exists():
        _set_ip_forward(baseline_file.read_text().strip())
        baseline_file.unlink(missing_ok=True)
    if state_file:
        state_file.unlink(missing_ok=True)


def restore_active_network_links() -> list[str]:
    global NETWORK_LINK_RESTORE_ERRORS
    state_dir = network_links_dir()
    errors = []
    for state_file in sorted(state_dir.glob("*.json")):
        try:
            state = json.loads(state_file.read_text())
            network_payload = {
                "policy":state["policy"],"allowed_cidrs":state.get("allowed_cidrs",[]),
                "instance_a_id":state.get("instance_a_id"),"instance_b_id":state.get("instance_b_id"),
                "lan_a_cidrs":state["lan_a_cidrs"],"lan_b_cidrs":state["lan_b_cidrs"],
                "applied_a_toml":(CONFIG_DIR / f"{state['instance_a_id']}.toml").read_text(),
                "applied_b_toml":(CONFIG_DIR / f"{state['instance_b_id']}.toml").read_text(),
            }
            apply_linux_interconnect(network_payload,state["link_id"],state_file,state)
            log(f"Restored network interconnect {state['link_id']}")
        except Exception as exc:
            message = f"{state_file.stem}: {exc}"
            errors.append(message)
            log(f"Could not restore network interconnect {message}")
    NETWORK_LINK_RESTORE_ERRORS = errors
    return errors


def validate_with_core(candidate: Path) -> None:
    core_bin = resolve_binary(CORE_BIN, "easytier-core")
    if not core_bin.is_file():
        raise RuntimeError(f"EasyTier Core binary not found: {core_bin}")
    result = subprocess.run([str(core_bin), "--check-config", "--config-file", str(candidate)], capture_output=True, text=True, timeout=30)
    if result.returncode != 0:
        raise RuntimeError("Core 配置校验失败，请检查地址、字段类型和版本兼容性，原配置未替换")


def normalize_config(text: str, instance_id: str, instance_name: str) -> str:
    # Only remove top-level identity fields. A same-named key inside a TOML table is not an instance identity.
    check_storage_paths(tomllib.loads(text))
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


def recover_deployment():
    marker = STATE_DIR / "deploy-pending.json"
    if not marker.exists():
        return
    record = json.loads(marker.read_text())
    if not re.fullmatch(r"[0-9a-fA-F-]{36}",record["id"]):
        raise RuntimeError("Invalid deployment journal")
    target = CONFIG_DIR / (record["id"]+".toml")
    if record["previous"] is None:
        target.unlink(missing_ok=True)
    else:
        atomic_write_bytes(target,base64.b64decode(record["previous"],validate=True))
    marker.unlink()
    log("Restored configuration after incomplete deployment")


def check_started(proc, name):
    # A live shared process can still have failed to load the requested instance.
    for attempt in range(5):
        if not core_is_running(proc):
            raise RuntimeError("Core 在启动检查期间退出")
        try:
            query_runtime(CLI_BIN,name)
            if core_is_running(proc):
                return
        except Exception:
            pass
        time.sleep(0.6)
    raise RuntimeError("CLI 无法确认目标实例启动，请检查节点 Core 日志和 CLI 版本")


def deploy_config(proc: subprocess.Popen | None, payload: dict) -> tuple[subprocess.Popen | None, dict]:
    instance_id = str(payload.get("instance_id", ""))
    instance_name = str(payload.get("instance_name", ""))
    for state_file in network_links_dir().glob("*.json"):
        try:
            state = json.loads(state_file.read_text())
        except Exception as exc:
            raise RuntimeError(f"Cannot read network-link state {state_file.name}; refusing to change config: {exc}") from exc
        if instance_id in (state.get("instance_a_id"),state.get("instance_b_id")):
            raise RuntimeError("This instance belongs to an active cross-network link; remove the link before changing its TOML")
    toml_text = str(payload.get("toml", ""))
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", instance_id):
        raise RuntimeError("Invalid instance_id")
    if not instance_name or len(instance_name) > 128:
        raise RuntimeError("Invalid instance_name")
    normalized = normalize_config(toml_text, instance_id, instance_name)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    target = CONFIG_DIR / f"{instance_id}.toml"
    temp = CONFIG_DIR / f".{instance_id}.toml.tmp"
    marker = STATE_DIR / "deploy-pending.json"
    if marker.exists():
        recover_deployment()
    manual = STATE_DIR / "manual-stop"
    if manual.exists() and payload.get("force") is False:
        raise RuntimeError("节点已手动停止，请使用强制下发并启动")
    previous = base64.b64encode(target.read_bytes()).decode() if target.exists() else None
    try:
        atomic_write_bytes(temp,normalized.encode())
        validate_with_core(temp)
        atomic_write_bytes(marker,json.dumps(dict(id=instance_id,previous=previous)).encode())
        new_proc = None
        try:
            stop_core(proc)
            os.replace(temp,target)
            new_proc = start_core(None)
            check_started(new_proc,instance_name)
            restore_active_network_links()
            manual.unlink(missing_ok=True)
            marker.unlink()
        except Exception as exc:
            stop_core(new_proc)
            recover_deployment()
            if allowed_configs(quota()) and not manual.exists():
                try:
                    start_core(None)
                    restore_active_network_links()
                except Exception as rollback_error:
                    raise RuntimeError(f"{exc}；配置已回滚，但原 Core 启动失败：{rollback_error}") from exc
            raise RuntimeError(f"{exc}；已撤销本次配置替换") from exc
        return new_proc,dict(instance_id=instance_id,config_version=payload.get("config_version"),
                             status="deployed",core_restarted=True,verified=True)
    finally:
        temp.unlink(missing_ok=True)


def u64(value: Any) -> int:
    try:
        number = int(value)
        return max(0, number)
    except (TypeError, ValueError):
        return 0


def value_string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    return None


def parse_ipv4(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return None
    address = value.get("address")
    raw = None
    if isinstance(address, dict):
        raw = address.get("addr", address.get("ipv4", {}).get("addr") if isinstance(address.get("ipv4"), dict) else None)
    if raw is None:
        return None
    try:
        ip = str(ipaddress.IPv4Address(u64(raw)))
        prefix = u64(value.get("network_length")) or 32
        return f"{ip}/{prefix}"
    except Exception:
        return None


def nat_name(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    try:
        code = int(value)
    except (TypeError, ValueError):
        return None
    names = {0:"Unknown",1:"OpenInternet",2:"NoPAT",3:"FullCone",4:"Restricted",5:"PortRestricted",6:"Symmetric",7:"SymUdpFirewall",8:"SymmetricEasyInc",9:"SymmetricEasyDec"}
    return names.get(code, f"Unknown({code})")


def parse_runtime_snapshot(value: dict) -> dict:
    node = value.get("node_info")
    routes = value.get("peer_routes")
    if not isinstance(node, dict) or not isinstance(routes, list):
        raise RuntimeError("RPC route response has no node_info / peer_routes")
    peer_id = u64(node.get("peer_id"))
    peers = []
    counters = {}
    for pair in routes:
        if not isinstance(pair, dict):
            continue
        route = pair.get("route")
        if not isinstance(route, dict):
            continue
        peer_num = u64(route.get("peer_id"))
        if not peer_num:
            continue
        cost = int(route.get("cost") or 0)
        mode = "p2p" if cost == 1 else "relay"
        peer = pair.get("peer") if isinstance(pair.get("peer"), dict) else {}
        conns = peer.get("conns") if isinstance(peer.get("conns"), list) else []
        active = [c for c in conns if isinstance(c, dict) and c.get("is_closed") is not True]
        direct = cost == 1 or bool(peer.get("directly_connected_conns"))
        counted = active if direct else []
        rx = tx = rxp = txp = latency_total = latency_count = 0
        loss_total = 0.0
        loss_count = 0
        tunnels = []
        for index,conn in enumerate(counted):
            stats = conn.get("stats") if isinstance(conn.get("stats"), dict) else {}
            if mode == "p2p":
                identity = conn.get("conn_id") or conn.get("id") or index
                key = json.dumps([peer_id,peer_num,identity],sort_keys=True)
                counters[hashlib.sha256(key.encode()).hexdigest()] = [u64(stats.get("rx_bytes")),u64(stats.get("tx_bytes"))]
            rx += u64(stats.get("rx_bytes")); tx += u64(stats.get("tx_bytes"))
            rxp += u64(stats.get("rx_packets")); txp += u64(stats.get("tx_packets"))
            latency = u64(stats.get("latency_us"))
            if latency:
                latency_total += latency; latency_count += 1
            try:
                loss = max(0.0, min(1.0, float(conn.get("loss_rate"))))
                loss_total += loss; loss_count += 1
            except (TypeError, ValueError):
                pass
            tunnel = conn.get("tunnel") if isinstance(conn.get("tunnel"), dict) else {}
            tname = value_string(tunnel.get("tunnel_type"))
            if tname and tname not in tunnels:
                tunnels.append(tname)
        route_latency = route.get("path_latency")
        latency_ms = (latency_total / latency_count / 1000.0) if latency_count else (float(route_latency) if isinstance(route_latency,(int,float)) and route_latency >= 0 else None)
        loss_rate = loss_total / loss_count if loss_count else None
        next_hop = u64(route.get("next_hop_peer_id"))
        peers.append({
            "peer_id": str(peer_num), "ipv4": parse_ipv4(route.get("ipv4_addr")),
            "hostname": value_string(route.get("hostname")) or "",
            "next_hop_peer_id": str(next_hop) if next_hop else None,
            "cost": cost, "mode": mode, "tunnel_type": ",".join(tunnels) if tunnels else None,
            "nat_type": nat_name((route.get("stun_info") or {}).get("udp_nat_type") if isinstance(route.get("stun_info"),dict) else None),
            "latency_ms": latency_ms, "loss_rate": loss_rate,
            "rx_bytes": rx, "tx_bytes": tx, "rx_packets": rxp, "tx_packets": txp,
            "version": value_string(route.get("version")),
        })
    return {
        "node_peer_id": str(peer_id) if peer_id else None,
        "virtual_ipv4": value_string(node.get("ipv4_addr")) or parse_ipv4(node.get("ipv4_addr")),
        "rx_bytes": sum(p["rx_bytes"] for p in peers if p["mode"] == "p2p"),
        "tx_bytes": sum(p["tx_bytes"] for p in peers if p["mode"] == "p2p"),
        "peers": peers, "counters":counters,
    }


def query_runtime(cli_bin: Path, instance_name: str) -> dict:
    cli = resolve_binary(cli_bin, "easytier-cli")
    if not cli.is_file():
        raise RuntimeError(f"easytier-cli missing: {cli}")
    command = [str(cli), "-p", RPC_PORTAL, "-n", instance_name, "-v", "-o", "json", "route"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=5)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or "easytier-cli route failed").strip()[:500])
    try:
        return parse_runtime_snapshot(json.loads(result.stdout))
    except Exception as exc:
        raise RuntimeError(f"Invalid easytier-cli JSON: {exc}") from exc


def collect_instances(core_running: bool) -> list[dict]:
    reports = []
    rule = quota()
    for path in config_files():
        instance_id = path.stem
        instance_name = path.stem
        virtual_ipv4 = None
        try:
            config = tomllib.loads(path.read_text())
            instance_name = str(config.get("instance_name") or instance_name)
            virtual_ipv4 = config.get("ipv4") or config.get("ipv4_addr")
        except Exception:
            pass
        report = {"instance_id": instance_id, "instance_name": instance_name,
                  "state": "running" if core_running else "stopped", "virtual_ipv4": virtual_ipv4,
                  "node_peer_id": None, "telemetry_status": "core_stopped" if not core_running else "unknown",
                  "telemetry_error": None, "rx_bytes": None, "tx_bytes": None, "peers": []}
        if instance_id in rule.get("detached",[]):
            report.update(state="detached",telemetry_status="detached")
        elif rule["all"] or instance_id in rule["instances"]:
            report.update(state="paused",telemetry_status="quota_paused")
        elif core_running:
            try:
                snapshot = query_runtime(CLI_BIN, instance_name)
                report.update(snapshot)
                report["telemetry_status"] = "ok"
            except Exception as exc:
                report["telemetry_status"] = "cli_missing" if "missing" in str(exc) else "unavailable"
                report["telemetry_error"] = str(exc)[:500]
        reports.append(report)
    return reports


_versions = {}


def binary_version(binary, name, *, upgrading=False):
    path = resolve_binary(binary, name)
    if not path.is_file():
        return None
    try:
        stat = path.stat()
        key = (path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        if name in _versions and _versions[name][0] == key:
            return _versions[name][1]
        result = subprocess.run([path,"--version"],capture_output=True,text=True,timeout=15 if upgrading else 4)
        value = result.stdout.strip()[:100] if result.returncode==0 else None
        if value:
            _versions[name] = key, value
        return value
    except subprocess.TimeoutExpired:
        if upgrading:
            raise RuntimeError(name+" 版本检测超时，未替换文件")
    except (OSError, UnicodeError):
        return None


def core_version() -> str | None:
    return binary_version(CORE_BIN, "easytier-core")


def cli_version() -> str | None:
    return binary_version(CLI_BIN, "easytier-cli")


class Channel:
    """One outstanding request. Preserve claim keys on WS -> HTTP replay."""
    def __init__(self,token):
        self.token=token
        self.ws=None
        self.retry=0
        self.claim=''
        self.wake=True
        self.config=dict(mode='auto',poll=POLL_INTERVAL,heartbeat=15,traffic=30,topology=30,retry=60)
        self.sample={'traffic':0,'topology':0}

    def update(self,cfg):
        if not cfg:return
        if self.config['mode']=='http' and cfg.get('mode')=='auto':self.retry=0
        for k in self.config:
            v=cfg.get(k)
            if (k=='mode' and v in ('auto','http')) or (k!='mode' and type(v) is int and 2<=v<=600):
                self.config[k]=v
        if self.config['mode']=='http' and self.ws:
            self.disconnect()

    def disconnect(self):
        ws,self.ws=self.ws,None
        self.retry=time.monotonic()+self.config['retry']
        self.wake=True
        if ws:
            try:ws.close()
            except Exception:pass
            log('Switching to HTTP polling')

    def connect(self):
        if self.ws or self.config['mode']!='auto' or time.monotonic()<self.retry:return
        try:
            from websockets.sync.client import connect
            url=re.sub('^http','ws',SERVER_URL)+'/agent/v1/ws'
            self.ws=connect(url,additional_headers={'Authorization':'Bearer '+self.token},proxy=None,
                            open_timeout=5,close_timeout=1,ping_interval=None,compression=None,
                            max_size=8*1024*1024,max_queue=4)
            self.wake=True
            log('Connected via WebSocket')
            return True
        except Exception as exc:
            self.disconnect()
            log('WS unavailable (%s), using HTTP'%type(exc).__name__)

    def push(self,message):
        if 'wake' in message:
            self.wake |= bool(message['wake'])
            self.update(message.get('settings'))
            return True
        return False

    def wait(self,delay):
        if not self.ws:
            time.sleep(delay)
            return
        try:self.push(json.loads(self.ws.recv(timeout=delay)))
        except TimeoutError:pass
        except Exception:self.disconnect()

    def request(self,method,path,payload=None):
        if path.endswith('/next'):
            if not self.claim:self.claim=secrets.token_hex(16)
            response=self.exchange(method,path,payload,self.claim)
            self.claim=''
            return response
        return self.exchange(method,path,payload,'')

    def exchange(self,method,path,payload,claim):
        if self.ws:
            try:
                self.ws.send(json.dumps(dict(path=path,body=payload or {},claim=claim),separators=(',',':')))
                deadline=time.monotonic()+15
                while True:
                    msg=json.loads(self.ws.recv(timeout=max(0,deadline-time.monotonic())))
                    if not self.push(msg):break
            except Exception:
                self.disconnect()
            else:
                if msg['code']>=400:raise RuntimeError(str(msg['data'].get('error'))[:300])
                return msg['data']
        return request_json(method,path,self.token,payload,claim=claim)

LINK=None

def communicate(method,path,token,payload=None):
    return LINK.request(method,path,payload) if LINK else request_json(method,path,token,payload)


def can_upgrade():
    # Only supervised installations can restart and select an updated Agent.
    url=urllib.parse.urlsplit(SERVER_URL)
    return (UPDATES is not None and UPDATES.is_dir() and not UPDATES.is_symlink()
            and (url.scheme=="https" or (url.scheme=="http" and url.hostname in ("127.0.0.1","::1","localhost"))))


def check_slot(record):
    if record["slot"] not in ("a","b"):
        raise ValueError("升级目录无效")
    folder=UPDATES/record["slot"]
    if folder.is_symlink():
        raise ValueError("升级目录不能是链接")
    for name in ("agent.py","ws.zip"):
        path=folder/name
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=record["sha256"][name]:
            raise ValueError(name+" SHA-256 校验失败")
    return folder/"agent.py"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def upgrade_get(base, cid, resource, token=None):
    if not re.fullmatch(r"[a-f0-9-]{36}", cid):
        raise ValueError("无效的升级任务")
    url = f"{base}/agent/v1/upgrades/{cid}/{resource}"
    headers = {"Authorization":"Bearer " + token} if token else {}
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.build_opener(NoRedirect).open(req, timeout=120 if resource not in ("check","plan") else 12)


def check_panel(plan, cid):
    base = plan["panel_url"]
    parsed = urllib.parse.urlsplit(base)
    if (not re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?", base)
            or not parsed.hostname or parsed.port == 0
            or (parsed.scheme != "https" and parsed.hostname not in ("127.0.0.1","localhost","::1"))):
        raise ValueError("无效的升级地址")
    if base == SERVER_URL:
        return
    # Check the new origin without a bearer token or following a redirect.
    with upgrade_get(base, cid, "check") as response:
        proof = json.loads(response.read(4096)).get("proof", "")
    if not secrets.compare_digest(proof, plan["proof"]):
        raise ValueError("新地址未指向同一面板，保留原配置")


def release_version(value):
    # EasyTier prints e.g. 2.6.4-8428a89d. Build hashes aren't prereleases.
    match = re.search(r"\b[vV]?(\d+)\.(\d+)\.(\d+)(?:[-.](alpha|beta|rc|preview|pre)[.-]?(\d*))?",
                      value or "", re.I)
    if not match:
        return None
    major, minor, patch, label, number = match.groups()
    rank = {"alpha":0, "beta":1, "pre":2, "preview":2, "rc":3, "":4}
    return (int(major), int(minor), int(patch), rank[(label or "").lower()], int(number or 0))


def linux_target():
    arch = platform.machine().lower()
    if arch in ("amd64","x86_64"):return "x86_64-unknown-linux-gnu"
    if arch in ("aarch64","arm64"):return "aarch64-unknown-linux-gnu"
    if arch in ("armv7","armv7l","armhf"):return "armv7-unknown-linux-gnueabihf"
    return None


def runtime_action(core, cli, target, force):
    if not target:
        if force:
            raise ValueError("当前架构缺少可用的 Core / CLI 版本，无法强制更新")
        return "unavailable"
    if force:
        return "forced"
    local = [release_version(v) for v in (core, cli)]
    if any(v and v > target for v in local):
        return "newer"
    return "unchanged" if local == [target, target] else "updated"


def fetch_linux_pair(folder, cid, target, package, token):
    import tarfile
    import tempfile
    # Only extract the two named binaries, never a package's scripts or links.
    with tempfile.TemporaryFile(dir=UPDATES) as file:
        with upgrade_get(SERVER_URL, cid, target, token) as res:
            digest = hashlib.sha256()
            while chunk := res.read(256*1024):
                if file.tell() + len(chunk) > 110*1024**2:
                    raise ValueError("EasyTier 安装包过大")
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != package["sha256"]:
            raise ValueError("EasyTier 安装包 SHA-256 校验失败")
        file.seek(0)
        required = {"easytier-core", "easytier-cli"}
        with tarfile.open(fileobj=file, mode="r:gz") as tar:
            for entry in tar:
                name = entry.name.removeprefix("./").removeprefix("easytier-agent/")
                if name not in ("bin/easytier-core", "bin/easytier-cli"):
                    continue
                binary = name[4:]
                if binary not in required or not entry.isfile() or not 0 < entry.size <= 100*1024**2:
                    raise ValueError("EasyTier 安装包文件无效")
                with tar.extractfile(entry) as src, (folder/binary).open("xb") as dest:
                    shutil.copyfileobj(src, dest, 256*1024)
                (folder/binary).chmod(0o700)
                required.remove(binary)
        if required:
            raise ValueError("EasyTier 安装包缺少 Core 或 CLI")


def runtime_paths(slot):
    if slot not in ("runtime-a", "runtime-b"):
        raise ValueError("无效的 EasyTier 版本目录")
    folder = UPDATES/slot
    if folder.is_symlink() or (folder.exists() and getattr(folder.lstat(),"st_file_attributes",0) & 0x400):
        raise ValueError("EasyTier 目录不能是链接")
    ext = ".exe" if os.name == "nt" else ""
    return [folder/("easytier-"+name+ext) for name in ("core","cli")]


def prepare_runtime(record, plan, force, token):
    # Runtime slots alternate independently of Agent releases. A config-only
    # update never has to copy, download or overwrite the active binaries.
    current = UPDATES/"current.json"
    active = json.loads(current.read_bytes()).get("runtime") if current.is_file() else None
    record["runtime"] = active
    if os.name == "nt":
        # Use the signed-off Windows installer's pinned upstream ZIP and DLLs.
        target_version = release_version("2.6.4")
    else:
        target = linux_target()
        package = plan["packages"].get(target, {})
        target_version = release_version(package.get("core"))
        if target_version != release_version(package.get("cli")):
            raise ValueError("目标 Core 与 CLI 版本不匹配")
    core = binary_version(CORE_BIN,"easytier-core",upgrading=True) if not force else None
    cli = binary_version(CLI_BIN,"easytier-cli",upgrading=True) if not force else None
    action = runtime_action(core, cli, target_version, force)
    log(f"EasyTier update: {action}, local=({core}, {cli}), target={target_version}")
    record["easytier"] = action
    if action not in ("forced","updated"):
        return
    slot = "runtime-b" if active == "runtime-a" else "runtime-a"
    folder = UPDATES/slot
    if folder.exists():
        runtime_paths(slot)
        shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    if os.name == "nt":
        import runpy
        installer = runpy.run_path(str(UPDATES.parent/"windows.py"))
        for name, data in installer["download"]().items():
            atomic_write_bytes(folder/name, data)
    else:
        fetch_linux_pair(folder, record["id"], target, package, token)
    for binary in runtime_paths(slot):
        result = subprocess.run([binary,"--version"],capture_output=True,text=True,timeout=10)
        if result.returncode or release_version(result.stdout) != target_version:
            raise ValueError(binary.name+" 版本或启动校验失败")
    record["runtime"] = slot


def prepare_settings(record, payload, token):
    plan = payload["plan"]
    check_panel(plan, record["id"])
    prepare_runtime(record, plan, payload["force"], token)
    record["settings"] = dict(ET_PANEL_URL=plan["panel_url"], communication=plan["communication"])


def activate_update():
    global SERVER_URL, CORE_BIN, CLI_BIN, POLL_INTERVAL
    if not UPDATES or Path(__file__).parent not in (UPDATES/"a", UPDATES/"b"):
        return {}
    for filename in ("trial.json", "current.json"):
        path = UPDATES/filename
        if not path.is_file():
            continue
        record = json.loads(path.read_bytes())
        if Path(__file__).parent != UPDATES/record["slot"]:
            continue
        if filename == "trial.json" and "settings" not in record:
            # v1.0.2 staged only Agent files. Recover its claim using the old
            # address exactly once, before starting Core or sending a heartbeat.
            token = TOKEN_FILE.read_text().strip()
            with upgrade_get(SERVER_URL, record["id"], "plan", token) as response:
                payload = json.loads(response.read(65536))
            prepare_settings(record, payload, token)
            atomic_write_bytes(path, json.dumps(record).encode())
        settings = record["settings"]
        SERVER_URL = settings["ET_PANEL_URL"]
        communication = settings["communication"]
        POLL_INTERVAL = communication["poll"]
        if record.get("runtime"):
            CORE_BIN, CLI_BIN = runtime_paths(record["runtime"])
        os.environ.update(ET_PANEL_URL=SERVER_URL, ET_AGENT_POLL_INTERVAL=str(POLL_INTERVAL),
                          ET_EASYTIER_CORE_BIN=str(CORE_BIN), ET_EASYTIER_CLI_BIN=str(CLI_BIN))
        return communication
    return {}


def stage_upgrade(command,proc):
    if not can_upgrade():
        raise RuntimeError("自动升级需要 HTTPS 和新版节点安装器")
    if any((UPDATES/name).exists() for name in ("pending.json","trial.json")):
        raise RuntimeError("已有升级任务")
    payload=command["payload"]
    target=payload["version"]
    if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}",target) or tuple(map(int,target.split(".")))<tuple(map(int,VERSION.split("."))):
        raise ValueError("目标版本无效或低于当前版本")
    # Alternate between two slots. The installer and the last good release stay intact.
    slot="b" if Path(__file__).parent==UPDATES/"a" else "a"
    record=dict(id=command["id"],slot=slot,version=target,sha256=payload["sha256"],running=core_is_running(proc))
    folder=UPDATES/slot
    folder.mkdir(mode=0o700,exist_ok=True)
    if folder.is_symlink():
        raise ValueError("升级目录不能是链接")
    for name in ("agent.py","ws.zip"):
        data=base64.b64decode(payload["files"][name],validate=True)
        if hashlib.sha256(data).hexdigest()!=record["sha256"][name]:
            raise ValueError(name+" SHA-256 校验失败")
        atomic_write_bytes(folder/name,data)
    program=check_slot(record)
    result=subprocess.run([sys.executable,"-I","-B",program,"--upgrade-check"],
                          capture_output=True,timeout=15)
    if result.returncode or result.stdout.strip()!=target.encode():
        raise RuntimeError("新 Agent 版本或启动检查失败，保留当前版本")
    prepare_settings(record, payload, TOKEN_FILE.read_text().strip())
    atomic_write_bytes(UPDATES/"pending.json",json.dumps(record).encode())


def finish_upgrade(token,proc):
    # Only commit after the selected version's first acknowledged heartbeat.
    # Keep the trial receipt for retry if the connection drops while reporting.
    trial=UPDATES/"trial.json"
    if not trial.exists():return
    record=json.loads(trial.read_bytes())
    if record["version"]==VERSION and Path(__file__).parent==UPDATES/record["slot"]:
        if record.get("running") and not core_is_running(proc) and allowed_configs(quota()) and not (STATE_DIR/"manual-stop").exists():
            raise RuntimeError("等待 Core 恢复后确认升级")
        atomic_write_bytes(UPDATES/"current.json",trial.read_bytes())
        report_command(token,record["id"],"succeeded",dict(version=VERSION, panel_url=SERVER_URL,
                       easytier=record["easytier"]))
    else:
        report_command(token,record["id"],"failed",{"error":"新版启动未完成，已恢复原版本","version":VERSION})
    trial.unlink()


def launch():
    import runpy
    if UPDATES is None or not UPDATES.is_dir() or UPDATES.is_symlink():
        return main()
    pending,trial,current=(UPDATES/name for name in ("pending.json","trial.json","current.json"))
    # If a trial process exited before its first heartbeat, restart the previous slot.
    choices=[current]
    if pending.exists() and not trial.exists():
        pending.replace(trial)
        choices.insert(0,trial)
    for path in choices:
        if not path.is_file():continue
        try:
            record=json.loads(path.read_bytes())
            program=check_slot(record)
            namespace=runpy.run_path(str(program))
            if namespace["VERSION"]!=record["version"]:
                raise ValueError("Agent 版本不符")
            entry=namespace["main"]
        except Exception as exc:
            log(f"Cannot load updated Agent: {exc}")
            continue
        return entry()
    return main()


def can_retire():
    # Legacy privileged uninstall helpers are pinned to the installation URL.
    return (os.environ.get('ET_REMOTE_REMOVE')=='1' and (SERVER_URL == INSTALL_URL or os.getenv("ET_DYNAMIC_REMOVE")=="1") and
            (SERVER_URL.startswith('https://') or os.name!='nt' and urllib.parse.urlsplit(SERVER_URL).hostname in ('127.0.0.1','localhost','::1')))


def request_removal(command):
    if not can_retire():
        raise RuntimeError('远程卸载需要 HTTPS 和新版节点安装器')
    ticket=command['payload']['ticket']
    if not re.fullmatch('[a-f0-9]{64}',ticket):raise ValueError('Invalid ticket')
    data=json.dumps(dict(id=command['id'],ticket=ticket)).encode()
    atomic_write_bytes(STATE_DIR/'retire.request',data)


def trim_node_log(logfile,limit):
    """Preserve the append handle and last 256 KiB. Do not traverse links."""
    import stat
    if type(limit) is not int or not 1<=limit<=4096:return
    try:before=logfile.lstat()
    except FileNotFoundError:return
    if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size<=limit*1048576:return
    fd=os.open(logfile,os.O_RDWR|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_BINARY',0))
    with os.fdopen(fd,'r+b') as handle:
        if not os.path.samestat(before,os.fstat(fd)):return
        handle.seek(-262144,os.SEEK_END)
        tail=handle.read(262144)
        handle.seek(0)
        handle.write(tail)
        handle.truncate()


def send_heartbeat(token: str, proc: subprocess.Popen | None) -> subprocess.Popen | None:
    running = core_is_running(proc)
    now=time.monotonic()
    due={k for k in ('traffic','topology') if not LINK or now-LINK.sample[k]>=LINK.config[k] or not LINK.sample[k]}
    reports=collect_instances(running) if due else []
    for item in reports:
        if 'traffic' not in due:
            for key in ('rx_bytes','tx_bytes','counters'):item.pop(key,None)
        if 'topology' not in due:item.pop('peers',None)
    trial=UPDATES/"trial.json" if UPDATES else None
    response = communicate("POST","/agent/v1/heartbeat",token,{
        "upgrade_id":json.loads(trial.read_bytes())["id"] if trial and trial.is_file() else None,
        "panel_url":SERVER_URL, "can_retire":can_retire(),"can_upgrade":can_upgrade(),
        "hostname":hostname(),"os":sys.platform,"agent_version":VERSION,
        "core_version":core_version(),"cli_version":cli_version(),"core_running":running,
        "instances":reports,
        **({"mapping_v1":True,"mapping":MAPPER.out} if MAPPER else {}),
    })
    if LINK:
        for k in due:LINK.sample[k]=now
        LINK.update(response.get('communication'))
    for name,option in (("easytier-core.log","log_mb"),("agent.log","agent_log_mb")):
        try:trim_node_log(STATE_DIR/name,response.get(option))
        except OSError as exc:log(f"Log cleanup failed: {exc}")
    proc = reconcile_quota(proc,response.get("quota"))
    if MAPPER:MAPPER.sync(response.get("mapping"),proc,now)
    return proc


def poll_command(token: str) -> dict | None:
    result = communicate("GET","/agent/v1/commands/next",token)
    return result.get("command")


def apply_network_link(proc: subprocess.Popen | None, payload: dict) -> tuple[subprocess.Popen | None, dict]:
    link_id = str(payload.get("link_id") or "")
    state_file = link_state_path(link_id)
    if state_file.exists():
        raise NetworkLinkError("Network link state already exists on this node; remove or inspect it before reapplying")
    id_a = str(payload.get("instance_a_id") or ""); id_b = str(payload.get("instance_b_id") or "")
    name_a = str(payload.get("instance_a_name") or ""); name_b = str(payload.get("instance_b_name") or "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}",id_a) or not re.fullmatch(r"[0-9a-fA-F-]{36}",id_b) or id_a == id_b:
        raise NetworkLinkError("Invalid gateway instance ids",rolled_back=True)
    path_a = CONFIG_DIR / f"{id_a}.toml"; path_b = CONFIG_DIR / f"{id_b}.toml"
    if not path_a.is_file() or not path_b.is_file():
        raise NetworkLinkError("Both gateway instance TOML files must already be deployed",rolled_back=True)
    original_a = path_a.read_bytes(); original_b = path_b.read_bytes()
    actual_hash_a = hashlib.sha256(original_a).hexdigest(); actual_hash_b = hashlib.sha256(original_b).hexdigest()
    if actual_hash_a != str(payload.get("expected_original_a_sha256") or "") or actual_hash_b != str(payload.get("expected_original_b_sha256") or ""):
        raise NetworkLinkError("Gateway config changed after the easytier-panel snapshot; refresh configs before applying",rolled_back=True)
    network_state = None
    changed = False
    temp_a = CONFIG_DIR / f".{id_a}.link.tmp"; temp_b = CONFIG_DIR / f".{id_b}.link.tmp"
    try:
        text_a = normalize_config(str(payload.get("applied_a_toml") or ""),id_a,name_a)
        text_b = normalize_config(str(payload.get("applied_b_toml") or ""),id_b,name_b)
        tomllib.loads(text_a); tomllib.loads(text_b)
        # For routed policies, both gateway configs must advertise system-kernel forwarding.
        if payload.get("policy") in ("full","allowlist"):
            for text in (text_a,text_b):
                cfg = tomllib.loads(text); flags = cfg.get("flags") if isinstance(cfg.get("flags"),dict) else {}
                if flags.get("proxy_forward_by_system") is not True:
                    raise RuntimeError("proxy_forward_by_system must be enabled on both gateways")
        temp_a.write_text(text_a); temp_b.write_text(text_b)
        os.chmod(temp_a,0o600); os.chmod(temp_b,0o600)
        validate_with_core(temp_a); validate_with_core(temp_b)
        changed = text_a.encode() != original_a or text_b.encode() != original_b
        os.replace(temp_a,path_a); os.replace(temp_b,path_b)
        if changed:
            proc = restart_core(proc)
        else:
            if not core_is_running(proc):
                proc = start_core(None)
            restore_active_network_links()
        previous_state = {
            "instance_a_name":name_a,"instance_b_name":name_b,
            "original_a_b64":base64.b64encode(original_a).decode("ascii"),
            "original_b_b64":base64.b64encode(original_b).decode("ascii"),
            "applied_a_sha256":hashlib.sha256(path_a.read_bytes()).hexdigest(),
            "applied_b_sha256":hashlib.sha256(path_b.read_bytes()).hexdigest(),
        }
        network_state = apply_linux_interconnect(payload,link_id,state_file,previous_state)
        return proc,{"status":"applied","link_id":link_id,"policy":payload.get("policy"),"interfaces":{"a":network_state["dev_a"],"b":network_state["dev_b"]},"lan_interfaces":{"a":network_state["side_a_ifaces"],"b":network_state["side_b_ifaces"]},"nft_table":network_state["nft_table"],"ip_forward":1,"core_restarted":changed}
    except Exception as exc:
        rolled_back = True
        try:
            if state_file.exists():
                remove_linux_interconnect(json.loads(state_file.read_text()),state_file)
            elif network_state:
                remove_linux_interconnect(network_state,None)
            temp_a.unlink(missing_ok=True); temp_b.unlink(missing_ok=True)
            atomic_write_bytes(path_a,original_a); atomic_write_bytes(path_b,original_b)
            if changed and core_is_running(proc):
                proc = restart_core(proc)
            elif changed and config_files():
                proc = start_core(None)
                restore_active_network_links()
        except Exception as rollback_error:
            rolled_back = False
            log(f"Network link rollback failed: {rollback_error}")
        raise NetworkLinkError(f"Network interconnect apply failed: {exc}",rolled_back=rolled_back) from exc


def remove_network_link(proc: subprocess.Popen | None, payload: dict) -> tuple[subprocess.Popen | None, dict]:
    link_id = str(payload.get("link_id") or "")
    state_file = link_state_path(link_id)
    if not state_file.is_file():
        raise NetworkLinkError("No local network link state exists; refusing to guess what to remove")
    state = json.loads(state_file.read_text())
    id_a = str(state.get("instance_a_id") or ""); id_b = str(state.get("instance_b_id") or "")
    if not all(re.fullmatch(r"[0-9a-fA-F-]{36}", k) for k in (id_a,id_b)) or id_a==id_b:
        raise NetworkLinkError("Invalid gateway instance ids")
    path_a = CONFIG_DIR / f"{id_a}.toml"; path_b = CONFIG_DIR / f"{id_b}.toml"
    if not path_a.is_file() or not path_b.is_file():
        raise NetworkLinkError("Gateway config file is missing; manual recovery is required")
    applied_a = path_a.read_bytes(); applied_b = path_b.read_bytes()
    if hashlib.sha256(applied_a).hexdigest() != state.get("applied_a_sha256") or hashlib.sha256(applied_b).hexdigest() != state.get("applied_b_sha256"):
        raise NetworkLinkError("Gateway TOML changed after interconnect apply; refusing to overwrite manual edits",rolled_back=True)
    original_a = base64.b64decode(state["original_a_b64"]); original_b = base64.b64decode(state["original_b_b64"])
    try:
        atomic_write_bytes(path_a,original_a); atomic_write_bytes(path_b,original_b)
        if original_a != applied_a or original_b != applied_b:
            proc = restart_core(proc)
            if state_file.exists():
                state = json.loads(state_file.read_text())
        remove_linux_interconnect(state,state_file)
        return proc,{"status":"removed","link_id":link_id,"core_restarted":original_a != applied_a or original_b != applied_b}
    except Exception as exc:
        rolled_back = True
        try:
            atomic_write_bytes(path_a,applied_a); atomic_write_bytes(path_b,applied_b)
            if core_is_running(proc):
                proc = restart_core(proc)
            elif config_files():
                proc = start_core(None)
            restore_payload = {
                "policy":state["policy"],"allowed_cidrs":state.get("allowed_cidrs",[]),
                "instance_a_id":id_a,"instance_b_id":id_b,
                "lan_a_cidrs":state["lan_a_cidrs"],"lan_b_cidrs":state["lan_b_cidrs"],
                "applied_a_toml":path_a.read_text(),"applied_b_toml":path_b.read_text(),
            }
            apply_linux_interconnect(restore_payload,link_id,state_file,state)
        except Exception as rollback_error:
            rolled_back = False
            log(f"Network link removal rollback failed: {rollback_error}")
        raise NetworkLinkError(f"Network interconnect removal failed: {exc}",rolled_back=rolled_back) from exc


def read_portal(payload):
    """Read the local CLI on demand, returning at most one requested secret."""
    iid=payload['instance_id']
    path=next((p for p in config_files() if p.stem==iid),None)
    if not path or int(payload['expires'])<time.time():
        raise RuntimeError('Portal request expired or instance missing')
    config=tomllib.loads(path.read_text())
    if not config.get('vpn_portal_config'):
        raise RuntimeError('VPN Portal disabled')
    name=payload.get('client','')
    result=subprocess.run([str(resolve_binary(CLI_BIN,'easytier-cli')),'-p',RPC_PORTAL,
        '-n',str(config.get('instance_name') or iid),'-o','json','vpn-portal'],
        capture_output=True,text=True,timeout=6)
    if result.returncode:
        raise RuntimeError('VPN Portal unavailable')
    info=json.loads(result.stdout)
    if not isinstance(info,dict):
        raise RuntimeError('Unexpected VPN Portal response')
    if 'clients' in info:
        clients=info['clients'] or []
        states={x['name']:x.get('state',0) for x in clients}
        client=next((x for x in clients if x.get('name')==name),{}) if name else {}
        return dict(states=states,config=client.get('client_config',''),ip=client.get('virtual_ip'))
    return dict(connected=info.get('connected_clients') or [],config=info.get('client_config','') if name else '')


def diagnostic_ping(payload):
    """One operator-initiated, short ICMP test. Only the local managed overlay is eligible."""
    iid=str(payload.get('instance_id',''))
    if not re.fullmatch(r'[a-f0-9-]{36}',iid) or not 0<=payload.get('expires',0)-time.time()<=180:
        raise ValueError('检测已过期，请重新发起')
    cfg=tomllib.loads((CONFIG_DIR/(iid+'.toml')).read_text())
    src=ipaddress.IPv4Interface(cfg['ipv4'])
    dst=ipaddress.IPv4Address(payload['target'])
    flags=cfg.get('flags',{})
    dev=flags.get('dev_name','')
    if (not re.fullmatch(r'[a-zA-Z0-9_.-]{1,15}',dev) or flags.get('no_tun') or cfg.get('dhcp') or
        str(src)!=payload['source'] or dst not in src.network or dst in (src.ip,src.network.network_address,src.network.broadcast_address)
        or dst.is_multicast or dst.is_loopback or dst.is_unspecified or dst.is_link_local or dst.is_reserved):
        raise ValueError('需要同一 TUN 网段内的有效固定虚拟地址')
    if mapping_interfaces().get(str(src.ip),('',))[0]!=dev or dev in ('lo','lo0'):
        raise ValueError('实例网卡未就绪，已取消检测')
    if os.name=='nt':
        exe=str(Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32/ping.exe')
        args=[exe,'-4','-n','1','-w','700','-S',str(src.ip),str(dst)]
    else:
        args=[system_binary('ping'),'-n','-I',dev,'-c','1','-W','1',str(dst)]
    ms=[]
    for _ in range(5):
        before=time.monotonic()
        try:
            p=subprocess.run(args,capture_output=True,timeout=1.5,env=dict(os.environ,LC_ALL='C'))
            if p.returncode not in (0,1):raise ValueError('请核对 ping 命令、网卡和 ICMP 权限')
            match=re.search(rb'([=<])\s*(\d+(?:[.,]\d+)?)\s*ms\b',p.stdout,re.I)
            if p.returncode==0 and match:
                ms.append(float(match[2].replace(b',',b'.'))*(.5 if match[1]==b'<' else 1))
            else:ms.append(None)
        except subprocess.TimeoutExpired:ms.append(None)
        time.sleep(max(0,.2-(time.monotonic()-before)))
    return dict(ms=ms)



def execute_command(proc: subprocess.Popen | None, command: dict) -> tuple[subprocess.Popen | None, dict]:
    kind = command.get("command_type")
    payload = command.get("payload") or {}
    rule = quota()
    manual = STATE_DIR/"manual-stop"
    if kind != "stop_core" and (rule["all"] or any(payload.get(k) in rule["instances"]+rule.get("detached",[])
            for k in ("instance_id","instance_a_id","instance_b_id"))):
        if kind in ("apply_network_link","remove_network_link"):
            raise NetworkLinkError("Node paused by traffic policy",rolled_back=True)
        raise RuntimeError("Instance is detached or the traffic quota has been reached")
    if os.name=="nt" and kind in ("apply_network_link","remove_network_link"):
        raise RuntimeError("仅 Linux 支持网关互通")
    if kind == "diag_ping":
        if not core_is_running(proc):raise ValueError('Core 未运行')
        return proc,diagnostic_ping(payload)
    if kind == "portal_read":
        return proc,read_portal(payload)
    if kind == "deploy_config":
        deployed = deploy_config(proc,payload)
        manual.unlink(missing_ok=True)
        return deployed
    if kind == "apply_network_link":
        return apply_network_link(proc,payload)
    if kind == "remove_network_link":
        return remove_network_link(proc,payload)
    if kind == "restart_core":
        proc = restart_core(proc)
        manual.unlink(missing_ok=True)
        return proc,{"status":"restarted"}
    if kind == "start_core":
        proc = start_core(proc)
        restore_active_network_links()
        manual.unlink(missing_ok=True)
        return proc,{"status":"started"}
    if kind == "stop_core":
        manual.touch(mode=0o600)
        stop_core(proc); return None,{"status":"stopped"}
    raise RuntimeError(f"Unsupported command type: {kind}")


def report_command(token: str, command_id: str, status: str, result: dict) -> None:
    communicate("POST",f"/agent/v1/commands/{urllib.parse.quote(command_id)}/result",token,{"status":status,"result":result})


def handle_signal(signum, frame) -> None:
    global RUNNING
    RUNNING = False


def main() -> int:
    global CORE_BIN, CLI_BIN, LINK
    try:
        communication = activate_update()
    except Exception as exc:
        log(f"Upgrade preparation failed, restarting previous slot: {exc}")
        return 1
    if not SERVER_URL:
        log("ET_PANEL_URL is required")
        return 2
    verify_local_data()
    CORE_BIN = resolve_binary(CORE_BIN,"easytier-core")
    CLI_BIN = resolve_binary(CLI_BIN,"easytier-cli")
    cv, qv = core_version(), cli_version()
    if cv and qv:
        c_match = re.search(r"\d+\.\d+\.\d+", cv)
        q_match = re.search(r"\d+\.\d+\.\d+", qv)
        if c_match and q_match and c_match.group(0) != q_match.group(0):
            log(f"WARNING: EasyTier Core ({cv}) and CLI ({qv}) versions differ; telemetry compatibility is not guaranteed")
    signal.signal(signal.SIGTERM,handle_signal)
    signal.signal(signal.SIGINT,handle_signal)
    token = pair_or_load_token()
    proc = None
    try:
        recover_deployment()
    except Exception as exc:
        log(f"Deployment recovery failed: {exc}")
    if allowed_configs(quota()) and not (STATE_DIR/"manual-stop").exists() and not (STATE_DIR/"deploy-pending.json").exists():
        try:
            proc = start_core(proc)
            restore_active_network_links()
        except Exception as exc: log(f"Initial Core start failed: {exc}")
    else:
        log("No managed instances yet; waiting for configuration deployment")
    global MAPPER
    try:
        MAPPER=Forwarder()
        MAPPER.start()
    except (OSError,ValueError,RuntimeError) as exc:
        MAPPER=None
        log(f"Port mapping unavailable: {exc}")
    LINK=Channel(token)
    LINK.update(communication)
    last_poll=0.0
    last_heartbeat = 0.0
    retries = 0
    next_retry = 0.0
    trial_started=time.monotonic() if UPDATES and (UPDATES/"trial.json").is_file() else None
    log(f"Connected to {SERVER_URL}; poll interval {POLL_INTERVAL}s")
    while RUNNING:
        if os.name=="nt" and (STATE_DIR/"stop.request").exists():break
        if LINK.connect():last_heartbeat=0
        try:
            if proc is not None and not core_is_running(proc):
                if retries < 3 and time.monotonic() >= next_retry and allowed_configs(quota()) and not (STATE_DIR/"manual-stop").exists():
                    retries += 1
                    next_retry = time.monotonic() + 10 * retries
                    proc = start_core(None)
                    restore_active_network_links()
            elif core_is_running(proc) and time.monotonic() > next_retry + 60:
                retries = 0
        except Exception as exc:
            log(f"Core recovery attempt failed: {exc}")
        try:
            if time.monotonic()-last_heartbeat >= LINK.config['heartbeat'] or not last_heartbeat:
                proc = send_heartbeat(token,proc)
                if trial_started is not None:
                    finish_upgrade(token,proc)
                    trial_started=None
                last_heartbeat = time.monotonic()
        except Exception as exc:
            last_heartbeat = time.monotonic()
            log(f"Heartbeat failed: {exc}")
            if trial_started is not None and time.monotonic()-trial_started>120:
                log("Upgrade confirmation timed out; restarting")
                break
        if trial_started is not None:
            LINK.wait(0.5)
            continue
        try:
            command=None
            if LINK.wake or time.monotonic()-last_poll >= (max(60,LINK.config['poll']) if LINK.ws else LINK.config['poll']):
                LINK.wake=False
                last_poll=time.monotonic()
                command=poll_command(token)
            if command:
                command_id = str(command.get("id",""))
                log(f"Received command {command.get('command_type')} ({command_id})")
                try:
                    if command.get("command_type")=="upgrade_agent":
                        stage_upgrade(command,proc)
                        log("Upgrade verified; restarting through local supervisor")
                        break
                    if command.get("command_type")=="uninstall":
                        request_removal(command)
                        log("Removal requested; waiting for local supervisor")
                        if os.name=="nt":break
                        LINK.wait(1)
                        continue
                    proc,result = execute_command(proc,command)
                    status = "succeeded"
                    retries = 0
                except Exception as exc:
                    # A failed deployment may already have restarted Core on the previous TOML.
                    if not core_is_running(proc) and core_is_running(LAST_STARTED):
                        proc = LAST_STARTED
                    log(f"Command failed: {exc}")
                    result = {"error":str(exc)[:1500]}
                    if hasattr(exc,"rolled_back"):
                        result["rolled_back"] = bool(getattr(exc,"rolled_back"))
                    status = "failed"
                LINK.sample=dict(traffic=0,topology=0)
                LINK.wake=True
                last_heartbeat = 0
                for attempt in range(3):
                    try:
                        report_command(token,command_id,status,result)
                        break
                    except Exception as report_exc:
                        log(f"Could not report command result: {report_exc}")
                        time.sleep(1)
        except Exception as exc:
            log(f"Command polling failed: {exc}")
        if LINK.wake and command:continue
        LINK.wait(0.5)
    if LINK.ws: LINK.disconnect()
    if MAPPER:MAPPER.shutdown()
    stop_core(proc)
    return 0





# Forwarding is embedded here so both legacy supervisors can upgrade a single agent.py.
# The panel never carries service traffic. No listener is recovered from disk alone.
import asyncio
import collections
import datetime as _datetime
import threading

MAPPER = None
_MAP_FIELDS = ('up','down','month_up','month_down','day_up','day_down','peak','accepted','denied')
_MAP_LANS = tuple(map(ipaddress.ip_network, ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))


def mapping_interfaces():
    """Only up interfaces. On Windows require strong host receive and send."""
    found = {}
    if os.name == 'nt':
        # This command is constant. Never embed panel data in PowerShell.
        command = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$ifs = Get-NetIPInterface -AddressFamily IPv4 -ErrorAction Stop
$ips = Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred -ErrorAction Stop
$out = foreach ($row in $ips) {
 $iface = $ifs | Where-Object { $_.InterfaceIndex -eq $row.InterfaceIndex }
 if ($iface.ConnectionState -eq 'Connected' -and $iface.WeakHostReceive -eq 'Disabled' -and $iface.WeakHostSend -eq 'Disabled') {
   [pscustomobject]@{ip=$row.IPAddress;name=$row.InterfaceAlias;index=$row.InterfaceIndex}
 }
}
ConvertTo-Json -Compress -InputObject @($out)
"""
        exe = Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
        proc = subprocess.run([str(exe),'-NoProfile','-NonInteractive','-Command',command],
                              capture_output=True,timeout=9,check=True)
        for row in json.loads(proc.stdout.decode('utf-8-sig')):
            found[row['ip']] = (row['name'],int(row['index']))
    else:
        # iproute2 is already used by the managed gateway.
        proc = subprocess.run([system_binary('ip'),'-j','-4','address','show','up'],
                              capture_output=True,timeout=3,check=True)
        for row in json.loads(proc.stdout):
            for item in row.get('addr_info',[]):
                if item['family']=='inet':
                    found[item['local']] = (row['ifname'],row['ifindex'])
    return found


def map_socket(proto, addr, interface, outgoing=False):
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM if proto=='tcp' else socket.SOCK_DGRAM)
    try:
        sock.setblocking(False)
        if os.name=='nt':
            if not outgoing:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            elif interface:
                sock.setsockopt(socket.IPPROTO_IP,31,socket.htonl(interface[1]))  # IP_UNICAST_IF
        else:
            if interface:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,interface[0].encode()+b'\0')
            if proto=='tcp' and not outgoing:
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        if addr:
            sock.bind(addr)
        return sock
    except BaseException:
        sock.close()
        raise


def map_today():
    return _datetime.datetime.now(_datetime.timezone.utc).date().isoformat()


def map_period(meter):
    today=map_today()
    if meter.get('day')!=today:
        if meter.get('day','')[:7]!=today[:7]:
            meter['month_up']=meter['month_down']=0
        meter['day_up']=meter['day_down']=0
        meter['day']=today


def map_acl(acl,source,dest,proto,port):
    if not acl.get('enabled'):return True
    for rule in acl['rules']:
        if not rule['enabled'] or rule['proto'] not in ('any',proto):continue
        if rule['src'] and source not in ipaddress.ip_network(rule['src']):continue
        if rule['dst'] and dest not in ipaddress.ip_network(rule['dst']):continue
        if rule['ports']:
            spans=[list(map(int,p.split('-'))) for p in rule['ports'].split(',')]
            if not any(s[0]<=port<=s[-1] for s in spans):continue
        return rule['action']=='allow'
    return acl['default']=='allow'


class ForwardRule:
    """One rule owns all of its listeners, sessions and aggregate rate limits."""
    def __init__(self,engine,rule,network,identity,meter):
        self.engine,self.rule,self.net,self.identity=engine,rule,network,identity
        self.meter=meter
        self.closed=False
        self.ready=False
        self.listeners=[]
        self.tasks=set()
        self.sessions={}
        self.flows={}
        self.opened=collections.deque()
        self.next_send={'up':0.,'down':0.}
        self.reserved=0
        self.nets=[ipaddress.ip_network(s) for s in rule['sources']]
        self.outside=[ipaddress.ip_network(s) for s in rule['outside']]
        self.network=ipaddress.ip_network(network['cidr'])

    def spawn(self,coro):
        task=asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def note(self,source,action):
        self.engine.note(self.rule['id'],source,action)

    def check_target(self,s):
        a=ipaddress.IPv4Address(s)
        kind=self.rule['kind']
        if (a.is_unspecified or a.is_link_local or a.is_multicast or a.is_reserved or int(a)<2**24 or
            s in ('100.100.100.200','168.63.129.16','192.0.0.192')):
            raise ValueError('禁止访问保留地址或元数据地址')
        if kind!='local' and (s in self.engine.ips or a.is_loopback):
            raise ValueError('本机目标必须单独授权并使用回环地址')
        if kind!='virtual' and any(a in block for block in self.engine.overlays):
            raise ValueError('虚拟节点请使用虚拟目标类型')
        if not {'local':a.is_loopback,'virtual':a in self.network,
                'lan':any(a in block for block in _MAP_LANS),'external':a.is_global}.get(kind):
            raise ValueError('目标地址与授权范围不一致')
        if kind!='local' and self.rule['target'].lower()==self.engine.panel:
            raise ValueError('禁止转发到面板自身')
        return s

    async def resolve(self):
        target=self.rule['target']
        try: literal=ipaddress.IPv4Address(target)
        except ValueError:
            # Recheck every resolved address. Connect to the checked numeric IP only.
            answers=await asyncio.get_running_loop().getaddrinfo(target,None,family=socket.AF_INET,type=socket.SOCK_STREAM)
            addresses=[self.check_target(a[4][0]) for a in answers]
            if not addresses:raise ValueError('域名无有效 IPv4')
            return addresses[0]
        return self.check_target(str(literal))

    def limits(self):
        map_period(self.meter)
        if self.rule['quota_mib']:
            return max(0,self.rule['quota_mib']*1048576-self.meter['month_up']-self.meter['month_down']-self.reserved)
        return 2**62

    def begin(self,key,addr,proto,port,scope):
        f=self.rule
        if self.closed or not self.engine.healthy():return False
        src=ipaddress.IPv4Address(addr[0])
        allow=self.outside if scope=='public' else self.nets
        ok=not allow or any(src in block for block in allow)
        if scope=='vpn':
            ok=ok and src in self.network and map_acl(self.net['acl'],src,ipaddress.ip_address(f['ip']),proto,port)
        elif scope=='local':
            ok=ok and src.is_loopback
        elif scope=='lan':
            ok=ok and bool(allow) and any(src in block for block in _MAP_LANS)
        elif scope=='public':
            ok=ok and not any(src in block for block in self.engine.overlays)
        else:ok=False
        now=time.monotonic()
        while self.opened and self.opened[0]<now-60:self.opened.popleft()
        if (not ok or len(self.sessions)>=f['connections'] or self.engine.active>=self.engine.maximum
                or len(self.opened)>=f['opens'] or not self.limits()):
            self.meter['denied']+=1
            self.note(addr[0],'来源拒绝' if not ok else '超过连接或流量限制')
            return False
        self.opened.append(now)
        self.sessions[key]=f'{proto} {addr[0]}:{addr[1]} → {port}'
        self.meter['peak']=max(self.meter['peak'],len(self.sessions))
        self.meter['accepted']+=1
        self.engine.active+=1
        self.note(addr[0],f'{scope} {proto} {port}')
        return True

    def end(self,key):
        if self.sessions.pop(key,None) is not None:self.engine.active-=1

    async def remote(self,proto,offset):
        f=self.rule
        remote=await self.resolve()
        port=f['dest']+offset
        if (proto,remote,port) in self.engine.endpoints or port in self.engine.control_ports and f['kind']!='external':
            raise ValueError('禁止循环转发或访问管理端口')
        virtual=f['kind']=='virtual'
        if virtual and not map_acl(self.net['acl'],ipaddress.ip_address(f['ip']),ipaddress.ip_address(remote),proto,port):
            raise ValueError('目标被网络 ACL 拒绝')
        sock=map_socket(proto,(f['ip'],0) if virtual else None,self.engine.ips[f['ip']] if virtual else None,True)
        try:
            await asyncio.get_running_loop().sock_connect(sock,(remote,port))
            return sock
        except BaseException:
            sock.close()
            raise

    async def send(self,way,data,send,datagram=False):
        # Reserve bytes before awaiting I/O so concurrent sessions cannot overspend.
        size=min(len(data),self.limits())
        if not size or datagram and size<len(data):return False
        self.reserved+=size
        try:
            rate=self.rule[way+'_kib']*1024
            if rate:
                now=time.monotonic()
                slot=max(now,self.next_send[way])
                self.next_send[way]=slot+size/rate
                if slot>now:await asyncio.sleep(slot-now)
            if self.closed or not self.engine.healthy():return False
            await send(data[:size])
            map_period(self.meter)
            for prefix in ('','month_','day_'):self.meter[prefix+way]+=size
            return size==len(data) and (not self.rule['quota_mib'] or self.meter['month_up']+self.meter['month_down'] < self.rule['quota_mib']*1048576)
        finally:
            self.reserved-=size

    def error(self,exc):
        message=str(exc)[:120] or type(exc).__name__
        self.engine.errors[self.rule['id']]=message
        self.note('','连接异常 '+message)

    async def tcp(self,reader,writer,port,scope,off):
        key=asyncio.current_task()
        addr=writer.get_extra_info('peername')
        upstream=None
        pumps=[]
        try:
            if not addr or not self.begin(key,addr,'tcp',port,scope):return
            async with asyncio.timeout(self.rule['timeout']):
                sock=await self.remote('tcp',off)
                try: incoming,upstream=await asyncio.open_connection(sock=sock)
                except BaseException:
                    sock.close()
                    raise
            self.engine.errors.pop(self.rule['id'],None)
            async def pump(src,dst,direction):
                async def write(buf):
                    dst.write(buf)
                    await dst.drain()
                cap=self.rule[direction+'_kib']*1024
                chunk=min(65536,cap or 65536)
                while not self.closed:
                    buf=await src.read(chunk)
                    if not buf:
                        if dst.can_write_eof():dst.write_eof()
                        return
                    idle.reschedule(asyncio.get_running_loop().time()+self.rule['idle'])
                    if not await self.send(direction,buf,write):
                        writer.close()
                        upstream.close()
                        return
                    idle.reschedule(asyncio.get_running_loop().time()+self.rule['idle'])
            async with asyncio.timeout(self.rule['idle']) as idle:
                pumps=[asyncio.create_task(pump(reader,upstream,'up')),asyncio.create_task(pump(incoming,writer,'down'))]
                await asyncio.gather(*pumps)
        except TimeoutError:
            if upstream is None:self.error(ValueError('目标连接超时'))
        except (ValueError,OSError,KeyError,RuntimeError) as exc:self.error(exc)
        finally:
            for t in pumps:t.cancel()
            writer.close()
            if upstream:upstream.close()
            self.end(key)

    def datagram(self,transport,buf,addr,port,scope,off):
        key=(transport,addr)
        if self.closed or not self.ready or not buf:return
        if key not in self.flows:
            if not self.begin(key,addr,'udp',port,scope):return
            self.flows[key]=asyncio.Queue(8)
            self.spawn(self.udp(key,off))
        q=self.flows[key]
        if not q.full() and self.engine.queued+len(buf)<=8*1048576:
            self.engine.queued+=len(buf)
            q.put_nowait(buf)

    async def udp(self,key,off):
        transport,addr=key
        q=self.flows[key]
        sock=None
        loop=asyncio.get_running_loop()
        tasks=[]
        try:
            sock=await asyncio.wait_for(self.remote('udp',off),self.rule['timeout'])
            async def forward(b):await loop.sock_sendall(sock,b)
            async def reply(b):transport.sendto(b,addr)
            async def pump(up):
                while not self.closed:
                    data=await q.get() if up else await loop.sock_recv(sock,65535)
                    if up:self.engine.queued-=len(data)
                    else:self.engine.errors.pop(self.rule['id'],None)
                    idle.reschedule(loop.time()+self.rule['idle'])
                    if not await self.send('up' if up else 'down',data,forward if up else reply,True):return
            async with asyncio.timeout(self.rule['idle']) as idle:
                tasks=[asyncio.create_task(pump(True)),asyncio.create_task(pump(False))]
                done,_=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
                for task in done:task.result()
        except TimeoutError:pass
        except (OSError,ValueError,KeyError,RuntimeError) as exc:self.error(exc)
        finally:
            for task in tasks:task.cancel()
            if tasks:await asyncio.gather(*tasks,return_exceptions=True)
            self.flows.pop(key,None)
            while not q.empty():self.engine.queued-=len(q.get_nowait())
            self.end(key)
            if sock:sock.close()

    def endpoints(self):
        f=self.rule
        for off in range(f['count']):
            for proto in (('tcp','udp') if f['proto']=='both' else (f['proto'],)):
                if f['scope'] in ('vpn','both'):yield proto,f['ip'],f['port']+off,'vpn',off
                if f['scope'] in ('public','both'):yield proto,f['bind'],f['outer']+off,'public',off
                if f['scope'] in ('local','lan'):yield proto,f['bind'] or '127.0.0.1',f['port']+off,f['scope'],off

    async def listen(self,proto,addr,port,scope,off):
        if port in self.engine.control_ports:raise ValueError('管理端口不可用于监听')
        nic=None if scope=='local' else self.engine.ips[addr]
        if scope in ('public','lan') and (nic==self.engine.ips[self.rule['ip']] or
                any(ipaddress.ip_address(addr) in net for net in self.engine.overlays)):
            raise ValueError('物理网卡与虚拟网络冲突')
        if addr=='0.0.0.0':raise ValueError('禁止通配监听')
        sock=map_socket(proto,(addr,port),nic)
        try:
            if proto=='tcp':
                def accept(r,w):
                    if self.closed or not self.ready:w.close()
                    else:self.spawn(self.tcp(r,w,port,scope,off))
                listener=await asyncio.start_server(accept,sock=sock,backlog=64)
            else:
                rule=self
                class Receiver(asyncio.DatagramProtocol):
                    def connection_made(self,t):self.transport=t
                    def datagram_received(self,data,peer):
                        rule.datagram(self.transport,data,peer,port,scope,off)
                listener,_=await asyncio.get_running_loop().create_datagram_endpoint(Receiver,sock=sock)
            self.listeners.append(listener)
        except BaseException:
            sock.close()
            raise

    async def close(self):
        self.closed=True
        for listener in self.listeners:listener.close()
        jobs=list(self.tasks)
        for task in jobs:task.cancel()
        if jobs:await asyncio.gather(*jobs,return_exceptions=True)
        # A task cancelled before its first step cannot run its finally block.
        self.engine.active-=len(self.sessions)
        self.sessions.clear()
        for q in self.flows.values():
            while not q.empty(): self.engine.queued-=len(q.get_nowait())
        self.flows.clear()



class Forwarder:
    """Single event loop for all mappings. The Agent control thread exchanges snapshots only."""
    def __init__(self):
        self.live={}
        self.meters={}
        self.events={}
        self.errors={}
        self.probes={}
        self.rates={}
        self.endpoints=set()
        self.ips={}
        self.overlays=[]
        self.control_ports=set()
        self.panel=''
        self.active=self.queued=0
        self.maximum=256
        self.deadline=0
        self.proc=None
        self.plan={}
        self.out={'interfaces':[],'rules':[]}
        self.mailbox=None
        self.loop=None
        self.stopping=False
        self.invalid=True
        self.saved=None
        self.checkpoint=STATE_DIR/'mapping-counters.json'
        if self.checkpoint.is_file():
            self.meters=json.loads(self.checkpoint.read_text())
            if not isinstance(self.meters,dict):raise ValueError('映射计数文件异常')

    def healthy(self):
        return not self.invalid and not self.stopping and time.monotonic()<self.deadline and core_is_running(self.proc)

    def sync(self,plan,proc,sent):
        # Coalesce snapshots. Never extend a lease with time spent waiting for a response.
        self.mailbox=(plan or {},proc,sent)
        if not plan or plan.get('error'): self.invalidate()

    def invalidate(self):
        self.invalid=True
        self.mailbox=None
        if self.loop and self.loop.is_running():
            try:self.loop.call_soon_threadsafe(self.abort)
            except RuntimeError:pass

    def abort(self):
        for rule in self.live.values():
            rule.closed=True
            for listener in rule.listeners:listener.close()
            for task in list(rule.tasks):task.cancel()

    def note(self,rid,source,action):
        # One small ring per rule. Never collect payloads.
        buf=self.events.setdefault(rid,collections.deque(maxlen=12))
        if buf and buf[-1]['source']==source and buf[-1]['action']==action and time.time()-buf[-1]['at']<5:return
        buf.append(dict(id=secrets.token_hex(10),source=source,action=action,at=int(time.time())))

    def save(self):
        data=json.dumps(self.meters,separators=(',',':')).encode()
        if self.saved!=data and (self.meters or self.checkpoint.exists()):
            atomic_write_bytes(self.checkpoint,data)
            self.saved=data

    def merge(self,r):
        rid=r['id']
        m=self.meters.setdefault(rid,dict.fromkeys(_MAP_FIELDS,0))
        map_period(m)
        other=dict(r['meters'])
        map_period(other)
        for k in _MAP_FIELDS:m[k]=max(m.get(k,0),other.get(k,0))
        return m

    async def probe(self,rule,key):
        rid=rule.rule['id']
        result='检测中'
        self.probes[rid]=('',result)
        try:
            proto='udp' if rule.rule['proto']=='udp' else 'tcp'
            async with asyncio.timeout(rule.rule['timeout']):
                sock=await rule.remote(proto,0)
                sock.close()
            result='TCP 连接成功' if proto=='tcp' else 'UDP 路由有效，未验证服务响应'
            self.errors.pop(rid,None)
        except (OSError,ValueError,KeyError,TimeoutError) as exc:
            result='检测失败 '+(str(exc) or '超时')[:90]
            self.errors[rid]=result
        self.probes[rid]=(key,result)
        self.note(rid,'',result)

    def check_binding(self,r,net,cache):
        if not re.fullmatch('[a-fA-F0-9-]{36}',r['iid']):raise ValueError('实例无效')
        path=CONFIG_DIR/(r['iid']+'.toml')
        if path not in cache:cache[path]=tomllib.loads(path.read_text())
        cfg=cache[path]
        flags=cfg.get('flags',{})
        if (flags.get('no_tun') or cfg.get('dhcp') or cfg.get('ipv4','').split('/')[0]!=net['ip']
                or flags.get('dev_name')!=net['dev'] or net['dev'] in ('lo','lo0')
                or self.ips.get(net['ip'],('',))[0]!=net['dev']):
            raise ValueError('等待本实例 TUN 地址和网卡就绪')
        if r.get('bind') and r['bind'] not in self.ips: raise ValueError('物理地址不可用')
        return (self.ips[net['ip']],self.ips.get(r.get('bind')))

    async def drop(self,rid):
        old=self.live.pop(rid,None)
        if old:
            await old.close()
            self.note(rid,'','已关闭入口和会话')

    async def reconcile(self):
        plan=self.plan
        rules=plan.get('rules',[])
        desired={}
        config_cache={}
        stats={}
        self.maximum=plan.get('connections',256)
        self.control_ports=set(plan.get('protected',[]))|{int(RPC_PORTAL.rsplit(':',1)[1])}
        self.panel=plan.get('panel','')
        self.overlays=[ipaddress.ip_network(x) for x in plan.get('overlays',[])]
        self.endpoints=set()
        for f in rules:
            rid=f['id']
            meter=self.merge(f)
            state='running'
            reason=f.get('pause','')
            if reason:state='paused'
            elif not self.healthy():state,reason='paused','心跳授权过期或 Core 未运行'
            elif f['quota_mib'] and meter['month_up']+meter['month_down']>=f['quota_mib']*1048576:
                state,reason='quota','本月配额用尽'
            else:
                try:
                    net=plan['networks'][f['iid']]
                    binding=self.check_binding(f,net,config_cache)
                    signature=({k:v for k,v in f.items() if k not in ('probe','meters')},net,binding,
                               self.control_ports,self.panel,self.overlays)
                    item=ForwardRule(self,f,net,signature,meter)
                    self.endpoints.update((p,a,n) for p,a,n,_,_ in item.endpoints())
                    desired[rid]=item
                except (OSError,ValueError,KeyError,TypeError) as exc:
                    state,reason='error',str(exc)[:160]
            stats[rid]=dict(id=rid,state=state,error=reason,revision=plan.get('revision',0))
        for rid,old in list(self.live.items()):
            if rid not in desired or old.closed or old.identity!=desired[rid].identity:
                await self.drop(rid)
                self.errors.pop(rid,None)
                self.probes.pop(rid,None)
        for rid,item in desired.items():
            if rid not in self.live:
                try:
                    if not self.healthy():raise ValueError('授权已过期')
                    for args in item.endpoints():await item.listen(*args)
                    item.ready=True
                    self.live[rid]=item
                    self.note(rid,'','已应用监听')
                except (OSError,KeyError,RuntimeError,ValueError) as exc:
                    await item.close()
                    stats[rid].update(state='error',error=str(exc)[:160])
                    continue
            live=self.live[rid]
            key=item.rule.get('probe','')
            prev=self.probes.get(rid)
            if key and (not prev or prev[0] and prev[0]!=key):live.spawn(self.probe(live,key))
        now=time.monotonic()
        for rid,row in stats.items():
            m=self.meters[rid]
            row.update(m)
            live=self.live.get(rid)
            prev=self.rates.get(rid,(now,dict(m),{}))
            if now-prev[0]>=1:
                rates={k+'_rate':int((m[k]-prev[1][k])/(now-prev[0])) for k in ('up','down')}
                self.rates[rid]=(now,dict(m),rates)
            else:
                self.rates[rid]=prev
            row.update(self.rates[rid][2])
            probe,test=self.probes.get(rid,('',''))
            row.update(active=len(live.sessions) if live else 0,
                       clients=list(live.sessions.values())[:20] if live else [],
                       events=list(self.events.get(rid,())),probe=probe,test=test,
                       last_error=self.errors.get(rid,''))
        self.out=dict(interfaces=[a for a in self.ips if not a.startswith('127.') and not any(
            ipaddress.ip_address(a) in block for block in self.overlays)][:64],rules=list(stats.values()))
        if 'revision' in plan:
            for collection in (self.meters,self.probes,self.errors,self.events,self.rates):
                for key in set(collection)-stats.keys():collection.pop(key,None)

    async def run(self):
        self.loop=asyncio.get_running_loop()
        last_scan=last_save=0
        scan=None
        try:
            while not self.stopping:
                try:
                    msg=self.mailbox
                    if msg is not None:
                        self.mailbox=None
                        self.plan,self.proc,sent=msg
                        self.deadline=sent+min(390,self.plan.get('ttl',0))
                        self.invalid=False
                    now=time.monotonic()
                    if not self.healthy() and self.live:self.abort()
                    if self.plan.get('enabled'):
                        if scan and scan.done():
                            try:self.ips=scan.result()
                            except Exception:self.ips={}
                            scan=None
                        if not scan and now-last_scan>=(5 if os.name=='nt' else 2):
                            last_scan=now
                            scan=asyncio.create_task(asyncio.to_thread(mapping_interfaces))
                    else:
                        self.ips={}
                        if scan:
                            if scan.done() and not scan.cancelled():scan.exception()
                            scan.cancel()
                            scan=None
                    if msg or self.plan.get('rules') or self.live or self.plan.get('enabled') and self.ips:await self.reconcile()
                    if now-last_save>5:
                        self.save()
                        last_save=now
                except Exception as exc:
                    self.abort()
                    self.invalid=True
                    log('Port mapping paused: '+str(exc)[:150])
                await asyncio.sleep(.5)
        finally:
            if scan:scan.cancel()
            for rid in list(self.live):await self.drop(rid)
            self.save()

    def start(self):
        self.worker=threading.Thread(target=asyncio.run,args=(self.run(),),name='port-mapping',daemon=True)
        self.worker.start()

    def shutdown(self):
        self.stopping=True
        self.invalidate()
        self.worker.join(timeout=4)



if __name__ == "__main__":
    if sys.argv[1:]==["--upgrade-check"]:
        import websockets.sync.client
        print(VERSION)
    else:
        raise SystemExit(launch())
