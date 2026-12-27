#!/usr/bin/env python3
"""EasyTier Control Center node Agent. Python 3.11+, standard library only."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

VERSION = "0.13.0"
SERVER_URL = os.environ.get("ET_PANEL_URL", "").rstrip("/")
PAIRING_CODE = os.environ.get("ET_PANEL_PAIRING_CODE", "")
STATE_DIR = Path(os.environ.get("ET_AGENT_STATE_DIR", "/opt/easytier-agent/state"))
CONFIG_DIR = Path(os.environ.get("ET_AGENT_CONFIG_DIR", "/opt/easytier-agent/config"))
CORE_BIN = Path(os.environ.get("ET_EASYTIER_CORE_BIN", "/opt/easytier-agent/bin/easytier-core"))
CLI_BIN = Path(os.environ.get("ET_EASYTIER_CLI_BIN", "/opt/easytier-agent/bin/easytier-cli"))
RPC_PORTAL = os.environ.get("ET_AGENT_RPC_PORTAL", "127.0.0.1:15888")
POLL_INTERVAL = max(2, int(os.environ.get("ET_AGENT_POLL_INTERVAL", "5")))
TOKEN_FILE = STATE_DIR / "agent.token"
RUNNING = True
LAST_STARTED = None


def log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%dT%H:%M:%S%z')}] {message}", flush=True)


def request_json(method: str, path: str, token: str | None = None, payload: dict | None = None, timeout: int = 30) -> dict:
    url = SERVER_URL + path
    data = json.dumps(payload or {}).encode() if payload is not None else None
    headers = {"User-Agent": f"easytier-agent/{VERSION}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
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
    return os.environ.get("HOSTNAME") or os.uname().nodename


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
        raise RuntimeError("Control Center returned an invalid Agent token")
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
        proc = subprocess.Popen(args, cwd=state, env=env, stdin=subprocess.DEVNULL,
                                stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True)
    time.sleep(1.0)
    if proc.poll() is not None:
        raise RuntimeError(f"EasyTier Core exited during startup (code {proc.returncode}); inspect {STATE_DIR/'easytier-core.log'}")
    global LAST_STARTED
    LAST_STARTED = proc
    log(f"EasyTier Core started with {len(files)} config file(s)")
    return proc


def stop_core(proc: subprocess.Popen | None) -> None:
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
    """Apply only ETCC-owned routes and a dedicated nftables table; never flush host firewall rules."""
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
            raise RuntimeError("Linux interface is already used by another active ETCC interconnect; v0.8 requires disjoint gateway/LAN interfaces")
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


def core_version() -> str | None:
    core = resolve_binary(CORE_BIN,"easytier-core")
    if not core.is_file(): return None
    try:
        result = subprocess.run([str(core),"--version"],capture_output=True,text=True,timeout=4)
        return result.stdout.strip()[:100] if result.returncode==0 else None
    except Exception: return None


def cli_version() -> str | None:
    cli = resolve_binary(CLI_BIN, "easytier-cli")
    if not cli.is_file(): return None
    try:
        result = subprocess.run([str(cli), "--version"], capture_output=True, text=True, timeout=4)
        return result.stdout.strip()[:100] if result.returncode == 0 else None
    except Exception: return None


def send_heartbeat(token: str, proc: subprocess.Popen | None) -> subprocess.Popen | None:
    running = core_is_running(proc)
    response = request_json("POST","/agent/v1/heartbeat",token,{
        "hostname":hostname(),"os":sys.platform,"agent_version":VERSION,
        "core_version":core_version(),"cli_version":cli_version(),"core_running":running,
        "instances":collect_instances(running),
    })
    limit = response.get("log_mb")
    logfile = STATE_DIR / "easytier-core.log"
    if type(limit) is int and 1 <= limit <= 4096:
        try:
            if logfile.exists() and logfile.stat().st_size > limit*1024*1024:
                # Core opens this file in append mode. Keep the last 256 KiB for diagnostics.
                with logfile.open("r+b") as handle:
                    handle.seek(-262144,os.SEEK_END)
                    tail = handle.read(262144)
                    handle.seek(0)
                    handle.write(tail)
                    handle.truncate()
        except OSError as exc:
            log(f"Log cleanup failed: {exc}")
    return reconcile_quota(proc,response.get("quota"))


def poll_command(token: str) -> dict | None:
    result = request_json("GET","/agent/v1/commands/next",token)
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
        raise NetworkLinkError("Gateway config changed after the control-center snapshot; refresh configs before applying",rolled_back=True)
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
    request_json("POST",f"/agent/v1/commands/{urllib.parse.quote(command_id)}/result",token,{"status":status,"result":result})


def handle_signal(signum, frame) -> None:
    global RUNNING
    RUNNING = False


def main() -> int:
    global CORE_BIN, CLI_BIN
    if not SERVER_URL:
        log("ET_PANEL_URL is required")
        return 2
    CORE_BIN = resolve_binary(CORE_BIN,"easytier-core")
    CLI_BIN = resolve_binary(CLI_BIN,"easytier-cli")
    cv, qv = core_version(), cli_version()
    if cv and qv:
        c_match = re.search(r"\d+\.\d+\.\d+", cv)
        q_match = re.search(r"\d+\.\d+\.\d+", qv)
        if c_match and q_match and c_match.group(0) != q_match.group(0):
            log(f"WARNING: EasyTier Core ({cv}) and CLI ({qv}) versions differ; telemetry compatibility is not guaranteed")
    STATE_DIR.mkdir(parents=True,exist_ok=True)
    CONFIG_DIR.mkdir(parents=True,exist_ok=True)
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
    last_heartbeat = 0.0
    retries = 0
    next_retry = 0.0
    log(f"Connected to {SERVER_URL}; poll interval {POLL_INTERVAL}s")
    while RUNNING:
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
            if time.time() - last_heartbeat >= 15:
                proc = send_heartbeat(token,proc)
                last_heartbeat = time.time()
        except Exception as exc:
            log(f"Heartbeat failed: {exc}")
        try:
            command = poll_command(token)
            if command:
                command_id = str(command.get("id",""))
                log(f"Received command {command.get('command_type')} ({command_id})")
                try:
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
        time.sleep(POLL_INTERVAL)
    stop_core(proc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
