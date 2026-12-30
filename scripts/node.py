"""Native Agent lifecycle. Also embedded in panel-generated standalone scripts."""
import argparse
import base64
import fcntl
import tarfile
from contextlib import contextmanager
import grp
import hashlib
import ipaddress
import json
import os
import pwd
import re
import shutil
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
    descriptions = {"Description=easytier-panel Node Agent", "Description=EasyTier Control Center Node Agent"}
    require(descriptions.intersection(lines) and "User="+NAME in lines,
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


def removal_units():
    # Keep the existing trigger on reinstall, including a dangling enablement link.
    def present(unit):
        return any(os.path.lexists(p) for p in (unit,unit.with_suffix(".service"),
                   unit.parent/"multi-user.target.wants"/unit.name))
    path=UNIT.with_name("easytier-panel-agent-remove.path")
    legacy=UNIT.with_name("etcc-agent-remove.path")
    if present(legacy):
        require(not present(path), "检测到新旧两套节点卸载服务，停止操作")
        path=legacy
    service=path.with_suffix('.service')
    link=path.parent/'multi-user.target.wants'/path.name
    for f in (path,service):
        require(not f.is_symlink() and (not f.exists() or f.read_text().startswith("# ETCC removal v1\n")),
                f"卸载服务名称冲突 {f}")
    require((not link.is_symlink() and not link.exists()) or (link.is_symlink() and link.resolve()==path),
            "卸载服务链接冲突")
    return path,service,link


def register_removal(home,root,script,base):
    # Never grant the regular Agent general sudo or a command execution API.
    # Bind the privileged entry point to the installer's digest and panel URL.
    path,service,_=removal_units()
    write(home/'remove.py',script,0o600)
    digest=hashlib.sha256(script).hexdigest()
    src=(f"import hashlib,sys;d=open('{root}/remove.py','rb').read();"
         f"hashlib.sha256(d).hexdigest()=='{digest}' or sys.exit(1);"
         f"exec(compile(d,'remove.py','exec'))")
    write(service,f"""# ETCC removal v1
[Unit]
Description=easytier-panel confirmed node removal
After=network-online.target
[Service]
Type=oneshot
ExecStart={sys.executable} -I -B -c "{src}" remote {base}
TimeoutStartSec=240
UMask=0077
""",0o644)
    write(path,f"""# ETCC removal v1
[Unit]
Description=easytier-panel removal requests
[Path]
PathExists={root}/state/retire.request
[Install]
WantedBy=multi-user.target
""",0o644)


def remote(base):
    import time
    import urllib.request
    import urllib.parse
    import stat
    require(os.geteuid()==0 and (base.startswith('https://') or urllib.parse.urlsplit(base).hostname in ('localhost','127.0.0.1','::1')),
            "远程卸载要求 HTTPS")
    with node_home(DEFAULT,create=False,fresh=False) as home:
        req=home/'state/retire.request'
        fd=os.open(req,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'rb') as f:
            req.unlink()
            require(stat.S_ISREG(os.fstat(fd).st_mode),"请求文件无效")
            data=json.loads(f.read(512))
        marker=json.loads((home/'.etcc-agent').read_text())
        ticket=dict(id=data['id'],ticket=data['ticket'],machine_id=marker['machine'])
    def notify(phase):
        for attempt in range(3):
            try:
                payload=json.dumps(dict(ticket,phase=phase)).encode()
                request=urllib.request.Request(base+'/agent/v1/retire',data=payload,headers={'Content-Type':'application/json'})
                with urllib.request.urlopen(request,timeout=10) as response:
                    require(json.load(response)['status']==phase,"卸载授权校验失败")
                return
            except OSError:
                if attempt==2:raise
                time.sleep(2)
    notify("authorize")
    try:
        sys.argv=['node.py','uninstall','--yes','--dir',str(DEFAULT)]
        main()
    except BaseException:
        notify("failed")
        raise
    notify("complete")


def uninstall(root, marker, unit, legacy, yes, home=None):
    if home is None:
        home = root
    trigger,helper,enabled=removal_units()
    link = startup_link()
    print("即将卸载节点并清空目录：",root, flush=True)
    if not yes:
        print("输入 DELETE 确认永久删除本机节点数据：",file=sys.stderr,flush=True)
        with open("/dev/tty") as terminal:
            require(terminal.readline().strip()=="DELETE","已取消")
    if unit:
        run("systemctl","stop",UNIT.name)
    cleanup_links((OLD_DATA if legacy else home) / "state")
    if trigger.exists():
        run("systemctl","disable","--now",trigger.name)
    if enabled.is_symlink():enabled.unlink()
    helper.unlink(missing_ok=True)
    trigger.unlink(missing_ok=True)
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
    same_directory(root, home)
    shutil.rmtree(root)
    print("节点已卸载，已删除",root)


def stage_bundle(stage,assets):
    # Use the verified installation directory, even when the caller is in /opt.
    base=os.environ["ET_INSTALL_BASE"]
    code=os.environ["ET_INSTALL_TOKEN"]
    target=os.environ["ET_INSTALL_TARGET"]
    digest=os.environ["ET_INSTALL_SHA"]
    require(re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?",base)
            and re.fullmatch(r"[a-zA-Z0-9_-]+",code)
            and re.fullmatch(r"[a-z0-9_-]+",target)
            and re.fullmatch(r"[a-f0-9]{64}",digest), "安装参数无效")
    url=f"{base}/agent/v1/install/package?target={target}&sha256={digest}&token={code}"
    archive=stage/'agent.tar.gz'
    # Keep the pairing token out of curl's command line. Ignore external curlrc.
    with archive.open("xb") as stream:
        subprocess.run(["curl","-q","-fsSL","--retry","3","--config","-"],
                       input=f'url = "{url}"\n',text=True,stdout=stream,check=True,timeout=600)
    with archive.open("rb") as stream:
        require(hashlib.file_digest(stream,"sha256").hexdigest()==digest,"节点包 SHA-256 校验失败")
    unpack=stage/'unpack'
    (unpack/'bin').mkdir(parents=True)
    allowed={'agent.py','bin/easytier-agent','bin/easytier-core','bin/easytier-cli'}
    with tarfile.open(archive,'r:gz') as tar:
        for item in tar:
            key=item.name.removeprefix('./').removeprefix('easytier-agent/')
            if key not in allowed:continue
            require(item.isfile() and 0<=item.size<=100*1024**2,"安装包文件不合法")
            with tar.extractfile(item) as src,(unpack/key).open("xb") as dest:
                shutil.copyfileobj(src,dest)
    for name in ("node.py","uninstall.sh","agent.service","agent.py","ws.zip"):
        (stage/name).write_bytes(base64.b64decode(assets[name],validate=True))


def prepare_dir(path,mode,user=None):
    path.mkdir(mode=mode,exist_ok=True)
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fchmod(fd,mode)
        if user:os.fchown(fd,user.pw_uid,user.pw_gid)
    finally:
        os.close(fd)


def install(root, marker, unit, legacy, stage, home=None):
    if home is None:
        with node_home(root, create=True, fresh=not unit and not legacy) as pinned:
            return install(root, marker, unit, legacy, stage, pinned)
    source = stage / "unpack"
    if (source/NAME).is_dir():
        source /= NAME
    require((source/"agent.py").is_file() and (source/"bin"/NAME).is_file(),"安装包缺少 Agent")
    base, token = os.environ["ET_INSTALL_BASE"], os.environ["ET_INSTALL_TOKEN"]
    require(re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./~-]*)?",base) and
            re.fullmatch(r"[a-zA-Z0-9_-]+",token), "面板地址或配对码格式不正确")
    if legacy:
        require(not (home/"config").exists() and not (home/"state").exists(), "新旧状态目录冲突")
    trigger,helper,_=removal_units()
    code=stage/'agent.py' if (stage/'agent.py').is_file() else source/'agent.py'
    ws=stage/'ws.zip' if (stage/'ws.zip').is_file() else source/'ws.zip'
    compile(code.read_bytes(),'agent.py','exec')
    if (stage/'node.py').exists():
        require(ws.is_file(), "缺少 WebSocket 组件")
        # The parent's /proc/self/fd path is not inherited by an isolated Python.
        subprocess.run([sys.executable,"-I","-B","-c",
                        "import sys;sys.path.insert(0,'ws.zip');import websockets.sync.client"],
                       cwd=ws.parent,check=True)
    if marker.get("machine") and os.environ.get("ET_INSTALL_ID"):
        require(marker["machine"]==os.environ["ET_INSTALL_ID"],"此命令来自另一节点，请从原节点生成升级命令")
    if os.environ.get("ET_INSTALL_ID"):marker['machine']=os.environ["ET_INSTALL_ID"]
    require(not (home/'state/retire.request').exists(),"节点卸载处理中，取消升级")
    if trigger.exists():run("systemctl","stop",trigger.name)
    if unit:
        run("systemctl","stop",UNIT.name)
    same_directory(root, home)
    home.chmod(0o755)
    if not service_account():
        run("useradd","--system","--user-group","--no-create-home","--home-dir",str(root),
            "--shell","/usr/sbin/nologin",NAME)
        user = service_account()
        marker.update(owned=True,uid=user.pw_uid,gid=user.pw_gid,home=user.pw_dir)
    user = verify_account(marker)
    write(home/".etcc-agent",json.dumps(marker))
    if legacy:
        for name in ("config","state"):
            if (OLD_DATA/name).is_dir():
                shutil.move(str(OLD_DATA/name),str(home/name))
        OLD_ENV.unlink()
        for empty in (OLD_DATA, OLD_ENV.parent):
            if empty.exists() and not any(empty.iterdir()):
                empty.rmdir()
    for name in ("config","state"):
        prepare_dir(home/name,0o700,user)
    prepare_dir(home/"bin",0o755)
    prepare_dir(home/"updates",0o700,user)
    # Manual installation selects the bundled version, keeping all user data.
    for name in ("pending.json","trial.json","current.json"):
        (home/"updates"/name).unlink(missing_ok=True)
    for binary in ("easytier-core","easytier-cli"):
        src = source/"bin"/binary
        if src.is_file():
            write(home/"bin"/binary,src.read_bytes(),0o755)
        elif not (home/"bin"/binary).exists():
            print("安装包未提供",binary,"，请补充对应版本")
    python = home/"python3"
    python.unlink(missing_ok=True)
    python.symlink_to(sys.executable)
    write(home/"agent.py",code.read_bytes(),0o644)
    if ws.is_file():write(home/"ws.zip",ws.read_bytes(),0o644)
    supported=(stage/'node.py').is_file()
    if supported:
        register_removal(home,root,(stage/'node.py').read_bytes(),base)
    write(home/"bin"/NAME,f'#!/bin/sh\nexec "{root}/python3" -I -B "{root}/agent.py" "$@"\n',0o755)
    write(home/"uninstall.sh",(stage/"uninstall.sh").read_bytes(),0o700)
    write(home/"agent.env",f"""ET_PANEL_URL={base}
ET_PANEL_PAIRING_CODE={token}
ET_AGENT_STATE_DIR={root}/state
ET_AGENT_CONFIG_DIR={root}/config
ET_AGENT_UPDATE_DIR={root}/updates
ET_EASYTIER_CORE_BIN={root}/bin/easytier-core
ET_EASYTIER_CLI_BIN={root}/bin/easytier-cli
ET_AGENT_POLL_INTERVAL=15
ET_REMOTE_REMOVE={int(supported)}
ET_AGENT_RPC_PORTAL=127.0.0.1:15888
HOME={root}/state
TMPDIR={root}/state
XDG_CACHE_HOME={root}/state
XDG_CONFIG_HOME={root}/state
XDG_DATA_HOME={root}/state
XDG_STATE_HOME={root}/state
""")
    service = (stage/"agent.service").read_text().replace("@DIR@",str(root))
    write(home/UNIT.name,service,0o644)
    same_directory(root, home)
    write(UNIT,service,0o644)
    run("systemctl","daemon-reload")
    if supported:
        run("systemctl","enable","--now",trigger.name)
        run("systemctl","is-active","--quiet",trigger.name)
        run("systemctl","is-enabled","--quiet",trigger.name)
    run("systemctl","enable","--now",UNIT.name)
    run("systemctl","is-active","--quiet",UNIT.name)
    run("systemctl","is-enabled","--quiet",UNIT.name)
    print("节点安装目录：",root)
    print("请在面板核对配对结果，日志：",root/"state/agent.log")
    print("卸载命令：sudo bash",root/"uninstall.sh")


def same_directory(root, home):
    require(os.path.samestat(root.lstat(), home.stat()), f"节点目录已变更：{root}")


@contextmanager
def node_home(root, *, create, fresh):
    # Only manage the node directory. Pin it while writing so a rename cannot
    # redirect installation into a different directory through the parent.
    if create:
        root.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        home = Path(f"/proc/self/fd/{fd}")
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            require(fresh and not os.listdir(fd), f"已存在的节点目录 {root} 归属或权限异常，已保留原文件")
            os.fchown(fd, os.geteuid(), os.getegid())
            os.fchmod(fd, 0o700)
            require(not os.listdir(fd), f"节点目录内容已变更：{root}")
        same_directory(root, home)
        for key in ("bin","state","config","updates",".etcc-agent"):
            require(not (home/key).is_symlink(),"节点目录中存在异常链接")
        yield home
    finally:
        os.close(fd)


def node_directory(args, unit):
    if args.operation == "install":
        require(args.dir is None or args.dir == DEFAULT,
                f"节点固定安装到 {DEFAULT}，请移除 --dir 参数")
        if unit and unit[0] != DEFAULT:
            raise SystemExit(f"检测到旧节点位于 {unit[0]}，已保留原数据。请先备份并卸载旧节点。")
        return DEFAULT
    # Existing nodes installed at custom paths must remain removable.
    return args.dir or (unit[0] if unit else DEFAULT)


def main(assets=None):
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
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            mount = Path(line.split()[4])
            require(root != mount and root not in mount.parents and (not legacy or OLD_DATA not in mount.parents),
                    "节点目录下有其他挂载点，请先解除挂载")
    user = service_account()
    installing = args.operation == "install"
    fresh = installing and not unit and not user
    with node_home(root, create=fresh, fresh=fresh) as home:
        marker_file = home/".etcc-agent"
        marker = {"path":str(root),"format":1}
        if legacy:
            require(OLD_ENV.is_file() and not OLD_ENV.is_symlink() and not OLD_DATA.is_symlink()
                    and (home/"agent.py").is_file() and user and user.pw_dir==str(OLD_DATA),"无法确认旧版安装归属")
            require(not any((OLD_DATA/x).is_symlink() for x in ("state","config")), "旧版目录异常")
            marker.update(uid=user.pw_uid,gid=user.pw_gid,home=user.pw_dir,owned=True)
        elif marker_file.is_file():
            marker = json.loads(marker_file.read_text())
            require(marker.get("format")==1 and marker.get("path")==str(root),"安装记录与路径不符")
        else:
            require(args.operation=="install" and not unit and not user and (not any(home.iterdir())),
                    "未找到本程序的安装记录，或目录、账号已被占用")
        verify_account(marker)
        if args.operation=="uninstall":
            uninstall(root,marker,unit,legacy,args.yes,home)
        elif assets is not None:
            with tempfile.TemporaryDirectory(prefix=".install-",dir=home) as work:
                stage=Path(work)
                stage_bundle(stage,assets)
                same_directory(root,home)
                install(root,marker,unit,legacy,stage,home)
        else:
            install(root,marker,unit,legacy,Path(os.environ["ET_STAGE"]),home)


if __name__ == "__main__":
    try:
        if len(sys.argv)==3 and sys.argv[1]=="remote":remote(sys.argv[2])
        else:main(globals().get("INSTALL_ASSETS"))
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"节点操作未完成，请检查服务和安装目录：{exc}") from exc
