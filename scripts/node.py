"""Native Agent lifecycle. Also embedded in panel-generated standalone scripts."""
import argparse
import errno
import grp
import ipaddress
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

NAME = "easytier-agent"
DEFAULT = Path("/opt/easytier-agent")
UNIT = Path("/etc/systemd/system/easytier-agent.service")
OLD_ENV = Path("/etc/easytier-agent/agent.env")
OLD_DATA = Path("/var/lib/easytier-agent")


def run(*args):
    return subprocess.run(args, text=True, check=True, stdout=subprocess.PIPE).stdout


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        dest = Path(f.name)
        try:
            f.write(data.encode() if isinstance(data, str) else data)
            f.flush()
            dest.chmod(mode)
            dest.replace(path)
        finally:
            dest.unlink(missing_ok=True)


def cleanup_links(state):
    """Read only owned state. Never execute code from an installed Agent package as root."""
    folder = state / "network-links"
    require(not state.is_symlink() and not folder.is_symlink(), "互通状态目录异常")
    if not folder.exists():
        return
    files = sorted(folder.glob("*.json"))
    tables = run("nft", "list", "tables").splitlines() if files else []
    baseline = folder / "ip_forward.baseline"
    for file in files:
        require(file.is_file() and not file.is_symlink() and file.stat().st_size < 16*1024**2, "互通记录异常")
        record = json.loads(file.read_text())
        key = file.stem
        require(re.fullmatch(r"[a-fA-F0-9-]{36}", key) and record["link_id"] == key, "互通 ID 不符")
        table = "etcc_" + key.replace("-", "").lower()[:12]
        require(re.fullmatch("etcc_[a-f0-9]{12}", table) and record["nft_table"] == table, "互通表名不符")
        if record.get("policy") in ("full","allowlist"):
            require(baseline.is_file(), "缺少原 IPv4 转发值，请先恢复互通状态文件")
        for route in record.get("routes_added", []):
            dev = route["dev"]
            cidr = str(ipaddress.IPv4Network(route["cidr"]))
            require(re.fullmatch("[A-Za-z0-9_.-]{1,15}",dev) and dev in (record["dev_a"], record["dev_b"])
                    and cidr in (record["overlay_a_cidr"],record["overlay_b_cidr"]), "互通路由记录不符")
            rows = json.loads(run("ip","-j","route","show","exact",cidr))
            if any(r.get("dev")==dev and str(r.get("metric"))=="42760" for r in rows):
                run("ip","route","del",cidr,"dev",dev,"metric","42760")
        if "table inet "+table in tables:
            run("nft","delete","table","inet",table)
    if baseline.exists():
        require(not baseline.is_symlink() and baseline.is_file(), "转发记录异常")
        value = baseline.read_text().strip()
        require(value in ("0","1"), "原转发值异常")
        run("sysctl","-w","net.ipv4.ip_forward="+value)


def startup_link():
    link = UNIT.parent / "multi-user.target.wants" / UNIT.name
    if link.is_symlink():
        require(link.resolve()==UNIT, "节点自启链接指向其他服务，已停止操作")
    else:
        require(not link.exists(), "节点自启路径被占用，已停止操作")
    return link


def managed_unit():
    startup_link()
    require(not UNIT.is_symlink(), "请先核对 systemd 服务链接")
    if not UNIT.exists():
        return None
    lines = UNIT.read_text().splitlines()
    require("Description=EasyTier Control Center Node Agent" in lines and "User="+NAME in lines,
            "发现同名的其他服务，已停止")
    env = next((Path(x.split("=",1)[1]) for x in lines if x.startswith("EnvironmentFile=")),None)
    if env == OLD_ENV:
        require(any(x.startswith("ExecStart=") and x.endswith(" /opt/easytier-agent/agent.py") for x in lines),
                "旧版服务路径不符")
        return DEFAULT, True
    require(env and env.name == "agent.env" and f"ExecStart={env.parent}/python3 -I -B {env.parent}/agent.py" in lines,
            "服务配置不符")
    return env.parent, False


def service_account():
    try:
        return pwd.getpwnam(NAME)
    except KeyError:
        return None


def verify_account(marker):
    account = service_account()
    if account:
        require(account.pw_uid != 0 and account.pw_gid != 0 and
                account.pw_uid == marker.get("uid") and account.pw_gid == marker.get("gid") and
                account.pw_dir == marker.get("home") and account.pw_shell.endswith("/nologin"),
                "系统账号与安装记录不匹配，已停止")
    return account


def uninstall(root, marker, unit, legacy, yes):
    link = startup_link()
    print("即将卸载节点并清空目录：",root, flush=True)
    if not yes:
        print("输入 DELETE 确认永久删除本机节点数据：",file=sys.stderr,flush=True)
        with open("/dev/tty") as terminal:
            require(terminal.readline().strip()=="DELETE","已取消")
    if unit:
        run("systemctl","stop",UNIT.name)
    cleanup_links((OLD_DATA if legacy else root) / "state")
    if unit:
        run("systemctl","disable",UNIT.name)
    # Also handle an interrupted removal with a dangling enablement link.
    if startup_link().is_symlink():
        link.unlink()
    if unit:
        UNIT.unlink(missing_ok=True)
    run("systemctl","daemon-reload")
    require(not UNIT.exists() and not link.is_symlink(), "服务清理失败，已保留节点目录")
    if marker.get("owned"):
        if verify_account(marker):
            run("userdel", NAME)
        try:
            group = grp.getgrnam(NAME)
        except KeyError:
            group = None
        if group and group.gr_gid == marker.get("gid") and not group.gr_mem:
            run("groupdel", NAME)
    if legacy:
        OLD_ENV.unlink(missing_ok=True)
        if OLD_ENV.parent.exists() and not any(OLD_ENV.parent.iterdir()):
            OLD_ENV.parent.rmdir()
        if OLD_DATA.exists():
            shutil.rmtree(OLD_DATA)
    shutil.rmtree(root)
    print("节点已卸载，已删除",root)


def install(root, marker, unit, legacy, stage):
    source = stage / "unpack"
    if (source/NAME).is_dir():
        source /= NAME
    require((source/"agent.py").is_file() and (source/"bin"/NAME).is_file(),"安装包缺少 Agent")
    base, token = os.environ["ET_INSTALL_BASE"], os.environ["ET_INSTALL_TOKEN"]
    require(re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?",base) and
            re.fullmatch(r"[a-zA-Z0-9_-]+",token), "面板地址或配对码格式不正确")
    if legacy:
        require(not (root/"config").exists() and not (root/"state").exists(), "新旧状态目录冲突")
    if unit:
        run("systemctl","stop",UNIT.name)
    if not root.parent.exists():
        root.parent.mkdir()
        root.parent.chmod(0o755)
    for path in (root.parent, root):
        if path == root and not path.exists():
            path.mkdir()
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid(),
                f"节点目录已变更：{path}")
    root.chmod(0o755)
    if not service_account():
        run("useradd","--system","--user-group","--no-create-home","--home-dir",str(root),
            "--shell","/usr/sbin/nologin",NAME)
        user = service_account()
        marker.update(owned=True,uid=user.pw_uid,gid=user.pw_gid,home=user.pw_dir)
    user = verify_account(marker)
    write(root/".etcc-agent",json.dumps(marker))
    if legacy:
        for name in ("config","state"):
            if (OLD_DATA/name).is_dir():
                shutil.move(str(OLD_DATA/name),str(root/name))
        OLD_ENV.unlink()
        for empty in (OLD_DATA, OLD_ENV.parent):
            if empty.exists() and not any(empty.iterdir()):
                empty.rmdir()
    for name in ("config","state"):
        path = root/name
        path.mkdir(exist_ok=True)
        path.chmod(0o700)
        os.chown(path,user.pw_uid,user.pw_gid)
    (root/"bin").mkdir(mode=0o755,exist_ok=True)
    (root/"bin").chmod(0o755)
    for binary in ("easytier-core","easytier-cli"):
        src = source/"bin"/binary
        if src.is_file():
            write(root/"bin"/binary,src.read_bytes(),0o755)
        elif not (root/"bin"/binary).exists():
            print("安装包未提供",binary,"，请补充对应版本")
    python = root/"python3"
    python.unlink(missing_ok=True)
    python.symlink_to(sys.executable)
    write(root/"agent.py",(source/"agent.py").read_bytes(),0o644)
    write(root/"bin"/NAME,f'#!/bin/sh\nexec "{python}" -I -B "{root}/agent.py" "$@"\n',0o755)
    write(root/"uninstall.sh",(stage/"uninstall.sh").read_bytes(),0o700)
    write(root/"agent.env",f"""ET_PANEL_URL={base}
ET_PANEL_PAIRING_CODE={token}
ET_AGENT_STATE_DIR={root}/state
ET_AGENT_CONFIG_DIR={root}/config
ET_EASYTIER_CORE_BIN={root}/bin/easytier-core
ET_EASYTIER_CLI_BIN={root}/bin/easytier-cli
ET_AGENT_POLL_INTERVAL=5
ET_AGENT_RPC_PORTAL=127.0.0.1:15888
HOME={root}/state
TMPDIR={root}/state
XDG_CACHE_HOME={root}/state
XDG_CONFIG_HOME={root}/state
XDG_DATA_HOME={root}/state
XDG_STATE_HOME={root}/state
""")
    service = (stage/"agent.service").read_text().replace("@DIR@",str(root))
    write(root/UNIT.name,service,0o644)
    write(UNIT,service,0o644)
    run("systemctl","daemon-reload")
    run("systemctl","enable","--now",UNIT.name)
    run("systemctl","is-active","--quiet",UNIT.name)
    run("systemctl","is-enabled","--quiet",UNIT.name)
    print("节点安装目录：",root)
    print("请在面板核对配对结果，日志：",root/"state/agent.log")
    print("卸载命令：sudo bash",root/"uninstall.sh")


def root_group_only(path, info):
    # With an extended access ACL, the group bits may represent an ACL mask.
    if info.st_gid != 0:
        return False
    try:
        os.getxattr(path, "system.posix_acl_access", follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
            raise
    else:
        return False
    return (not any(member != "root" for member in grp.getgrgid(0).gr_mem)
            and not any(u.pw_uid and u.pw_gid == 0 for u in pwd.getpwall()))


def check_node_path(root, installing):
    for path in (*reversed(root.parents), root):
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        mode = stat.S_IMODE(info.st_mode)
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0,
                f"节点路径 {path} 必须是 root 所有的真实目录，当前 uid={info.st_uid}，权限 {mode:04o}")
        if not mode & 0o022:
            continue
        # A sticky parent protects the root-owned child against rename/removal.
        # Never change permissions on /, /opt, or a previous custom parent.
        if path != root and mode & stat.S_ISVTX:
            continue
        if not mode & 0o002 and root_group_only(path, info):
            continue
        if path == root and installing and not any(path.iterdir()):
            # Only tighten the empty, designated node directory, then recheck.
            path.chmod(0o755)
            require(not any(path.iterdir()), f"{path} 内容已变动，停止安装")
            continue
        raise SystemExit(f"目录 {path} 权限 {mode:04o}（uid={info.st_uid}, gid={info.st_gid}），"
                         "其他用户可替换节点文件，请检查该目录的写入权限。未修改父目录。")


def node_directory(args, unit):
    if args.operation == "install":
        require(args.dir is None or args.dir == DEFAULT,
                f"节点固定安装到 {DEFAULT}，请移除 --dir 参数")
        if unit and unit[0] != DEFAULT:
            raise SystemExit(f"检测到旧节点位于 {unit[0]}，已保留原数据。请先备份并卸载旧节点。")
        return DEFAULT
    # Existing nodes installed at custom paths must remain removable.
    return args.dir or (unit[0] if unit else DEFAULT)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["install","uninstall"])
    parser.add_argument("--dir", type=Path)
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    require(os.geteuid()==0, "请使用 sudo 执行")
    os.umask(0o077)
    unit = managed_unit()
    legacy = bool(unit and unit[1])
    root = node_directory(args, unit)
    require(root.is_absolute() and root == root.resolve() and len(root.parts)>=3 and
            re.fullmatch(r"/[a-zA-Z0-9_./+-]+",str(root)) and root.parts[1] not in ("home","root","tmp","run","proc","dev","sys"),
            "请使用独立的绝对目录，例如 /opt/easytier-agent，不能包含软链接")
    require(not unit or unit[0]==root, "已登记的节点目录与目标不符")
    for key in ("bin","state","config",".etcc-agent"):
        require(not (root/key).is_symlink(),"节点目录中存在异常链接")
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            mount = Path(line.split()[4])
            require(root != mount and root not in mount.parents and (not legacy or OLD_DATA not in mount.parents),
                    "节点目录下有其他挂载点，请先解除挂载")
    user = service_account()
    check_node_path(root, args.operation == "install" and not unit and not user)
    marker_file = root/".etcc-agent"
    marker = {"path":str(root),"format":1}
    if legacy:
        require(OLD_ENV.is_file() and not OLD_ENV.is_symlink() and not OLD_DATA.is_symlink()
                and (root/"agent.py").is_file() and user and user.pw_dir==str(OLD_DATA),"无法确认旧版安装归属")
        require(not any((OLD_DATA/x).is_symlink() for x in ("state","config")), "旧版目录异常")
        marker.update(uid=user.pw_uid,gid=user.pw_gid,home=user.pw_dir,owned=True)
    elif marker_file.is_file():
        marker = json.loads(marker_file.read_text())
        require(marker.get("format")==1 and marker.get("path")==str(root),"安装记录与路径不符")
    else:
        require(args.operation=="install" and not unit and not user and (not root.exists() or not any(root.iterdir())),
                "未找到本程序的安装记录，或目录、账号已被占用")
    verify_account(marker)
    if args.operation=="uninstall":
        uninstall(root,marker,unit,legacy,args.yes)
    else:
        install(root,marker,unit,legacy,Path(os.environ["ET_STAGE"]))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"节点操作未完成，请检查服务和安装目录：{exc}") from exc
