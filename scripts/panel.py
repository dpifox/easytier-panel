"""Portable Linux installation. The running server owns a file lock inside its directory."""
import argparse
import fcntl
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import stat
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "app"))
from panel_service import PanelService
from release_payload import check_runtime, copy_bundle
import access
import login_security

FILES = ("app", "agent", "bundle", "deploy", "docs", "scripts", "VERSION",
         "README.md", "CHANGELOG.md", "upgrade-online.sh", "start.sh", "stop.sh", "status.sh", "uninstall.sh")
FORMAT = "etcc-native-v1"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def setup(directory, values, settings, username, password):
    data = directory / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    data.chmod(0o700)
    (data/"tmp").mkdir(mode=0o700,exist_ok=True)
    os.environ["SQLITE_TMPDIR"] = str(data/"tmp")
    os.environ.update(DATABASE_PATH=str(data/"data.db"), BACKUP_DIR=str(data/"backups"),
                      AGENT_PACKAGES_DIR=str(data/"packages/agent"), ET_CONFIG=str(data/"config.env"))
    access.path = data/"config.env"
    import server
    server.init_db()
    con = server.db_connect()
    try:
        with con:
            con.execute("BEGIN IMMEDIATE")
            if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                require(username and len(password) >= 12, "原库缺少管理员，取消升级")
                uid, tid, now = server.uid(), server.uid(), server.utcnow()
                con.execute("INSERT INTO users(id,email,display_name,password_hash,created_at) VALUES(?,?,?,?,?)",
                            (uid, username.lower(), username, server.password_hash(password), now))
                con.execute("INSERT INTO teams(id,name,created_by,created_at) VALUES(?,?,?,?)", (tid,"我的团队",uid,now))
                con.execute("INSERT INTO team_members(team_id,user_id,role,created_at) VALUES(?,?,?,?)",(tid,uid,"owner",now))
                server.audit(con,tid,uid,"bootstrap","team",tid)
    finally:
        con.close()
    settings["JWT_SECRET"] = values.get("JWT_SECRET") or secrets.token_hex(48)
    if any(values.get(k)!=v for k,v in settings.items()):
        access.write(data/"config.env",settings)
    link = directory/"config.env"
    if not link.is_symlink():
        link.symlink_to("data/config.env")


def check_data_tree(folder):
    """Reject redirected writes, including nested cache and SQLite sidecar files."""
    data=folder/"data"
    if data.is_symlink():
        raise SystemExit("数据目录不能使用软链接")
    if not data.exists():return
    def fail(exc):raise exc
    for parent,dirs,files in os.walk(data,followlinks=False,onerror=fail):
        for name in dirs+files:
            item=Path(parent)/name
            try:
                info=item.lstat()
            except FileNotFoundError:
                continue  # A running panel may replace a temporary file.
            require(not stat.S_ISLNK(info.st_mode) and
                    (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink==1),
                    f"数据目录存在外部链接或特殊文件，请核实 {item}")


def safe_tree(folder):
    require(folder != Path("/") and folder != Path.home() and not folder.is_mount(),
            "请为面板使用独立的子目录，不能选根目录、主目录或挂载点")
    require(folder.stat().st_uid == os.geteuid() or (not any(folder.iterdir()) and os.geteuid()==0),
            "请用安装目录的所有者身份运行")
    with open("/proc/self/mountinfo") as mounts:
        for line in mounts:
            target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
            require(folder not in Path(target).parents, "安装目录中存在额外挂载点，已停止操作")
    for name in ("data", ".etcc", "data/config.env", "data/data.db", "data/panel.lock",
                 "data/.stop","data/last-backup","data/panel.log","data/panel.log.1","data/backups","data/tmp","data/caddy","data/packages","caddy"):
        require(not (folder/name).is_symlink(), f"检测到异常链接 {name}，已停止")
    link = folder/"config.env"
    if link.exists() or link.is_symlink():
        require(link.is_symlink() and os.readlink(link)=="data/config.env", "配置链接异常，请核对安装目录")


def installation(folder):
    marker = folder/".etcc"
    require(marker.is_file() and (folder/"data").is_dir(), "请从正确的面板安装目录运行")
    lines = marker.read_text().splitlines()
    if len(lines)==3 and lines[0]==f"etcc-docker-v1 {folder}" and lines[1] in ("0","1") and re.fullmatch("[0-9a-f]{24}",lines[2]):
        return "docker",lines[2]
    if lines in (["0"],["1"]) and (folder/"deploy/systemd/easytier-panel.service").is_file():
        return "systemd",None
    meta = json.loads(marker.read_text())
    require(isinstance(meta,dict) and meta.get("format")==FORMAT and meta.get("path")==str(folder),
            "安装标记与目录不匹配，已停止")
    return "native",meta.get("service")


def runtime_env(folder):
    # The database and package paths follow the open working directory, even during removal.
    return dict(PATH="/usr/local/bin:/usr/bin:/bin", LANG="C.UTF-8", HOME=str(folder/"data"),
                TMPDIR=str(folder/"data/tmp"), SQLITE_TMPDIR=str(folder/"data/tmp"),
                XDG_CACHE_HOME=str(folder/"data/tmp"), XDG_STATE_HOME=str(folder/"data"),
                XDG_CONFIG_HOME=str(folder/"data"),XDG_DATA_HOME=str(folder/"data"),
                ET_DIRECTORY=str(folder), ET_NATIVE="1",
                ET_CONFIG="data/config.env", DATABASE_PATH="data/data.db",
                BACKUP_DIR="data/backups", AGENT_PACKAGES_DIR="data/packages/agent")


def running(folder):
    with (folder/"data/panel.lock").open("a+") as handle:
        try:
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            return True


def stop(folder):
    stop_file = folder/"data/.stop"
    if running(folder):
        stop_file.touch(exist_ok=True)
        deadline = time.monotonic()+30
        while running(folder):
            require(time.monotonic()<deadline, "面板仍在停止中，保留数据，请检查日志")
            time.sleep(.1)
    stop_file.unlink(missing_ok=True)


def launch(folder, service=None):
    data = folder/"data"
    (data/"tmp").mkdir(mode=0o700,exist_ok=True)
    require((data/"data.db").is_file() and (data/"config.env").is_file(), "缺少数据库或配置文件，拒绝启动空面板")
    cfg = access.read(data/"config.env")
    require(len(cfg.get("JWT_SECRET",""))>=32, "JWT 密钥缺失或过短")
    require(not running(folder), "该目录的面板正在运行")
    if cfg.get("PANEL_DOMAIN"):
        require(os.access(folder/"caddy",os.X_OK),"启用 HTTPS 需要在安装目录内提供可执行的 caddy")
    (data/".stop").unlink(missing_ok=True)
    if service:
        content=service.render(folder/"deploy/systemd/easytier-panel.service.in")
        registered = service.owned()
        try:
            service.enable(content)
            require(running(folder), "服务已返回，但未检测到面板运行锁")
        except (OSError,subprocess.CalledProcessError,SystemExit):
            print(f"面板服务启动失败，请保留数据和备份，检查 {data/'panel.log'}。修复后可执行 bash start.sh 重试。",file=sys.stderr)
            # Do not leave a new, broken service restarting at every boot.
            if registered:
                service.stop()
            elif service.owned():
                service.remove()
            raise
        print("面板已启动，开机自启已启用",service.name)
    else:
        launch_detached(folder,data)
    print("本地地址 http://"+cfg["BIND_ADDR"])
    url = "https://"+cfg["PANEL_DOMAIN"] if cfg.get("PANEL_DOMAIN") else cfg.get("PUBLIC_BASE_URL")
    if url and url!="http://"+cfg["BIND_ADDR"]:
        print("外部地址",url)


def launch_detached(folder,data):
    with (data/"panel.lock").open("a+") as lock, (data/"panel.log").open("ab") as log:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        reader, writer = os.pipe()
        try:
            try:
                proc = subprocess.Popen([sys.executable,"-I","-B","-u","scripts/panel.py","serve"],
                    env=dict(runtime_env(folder), ET_READY_FD=str(writer), ET_LOCK_FD=str(lock.fileno())),
                    cwd=folder, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                    pass_fds=(writer,lock.fileno()), start_new_session=True)
            finally:
                os.close(writer)
            ready = select.select([reader],[],[],120)[0] and os.read(reader,1)==b"1"
            if not ready or proc.poll() is not None:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=20)
                raise SystemExit(f"面板启动失败，请检查端口及日志 {data/'panel.log'}，修复后运行 bash start.sh")
        finally:
            os.close(reader)
    print("面板已启动，进程号",proc.pid)

def service_main():
    require(Path.cwd()==ROOT, "systemd 工作目录不符")
    kind, name = installation(ROOT)
    require(kind=="native" and name, "未找到面板服务标记")
    service = PanelService(ROOT,name)
    address=os.environ.get("NOTIFY_SOCKET")
    require(address, "请通过 systemd 或 start.sh 启动服务")
    safe_tree(ROOT)
    check_data_tree(ROOT)
    os.environ.clear()
    os.environ.update(runtime_env(ROOT),ET_SERVICE_LINK=str(service.link),ET_SERVICE_UNIT=str(service.unit))
    data=ROOT/"data"
    access.path = Path(os.environ["ET_CONFIG"])
    with (data/"panel.log").open("ab",buffering=0) as log:
        os.dup2(log.fileno(),1)
        os.dup2(log.fileno(),2)
    def notify():
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as channel:
            channel.sendto(b"READY=1", "\0"+address[1:] if address.startswith("@") else address)
    with (data/"panel.lock").open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        (data/".stop").unlink(missing_ok=True)
        (data/"tmp").mkdir(mode=0o700,exist_ok=True)
        lock.truncate(0)
        lock.write(str(os.getpid())+"\n")
        lock.flush()
        import server
        server.main(notify=notify)


def serve():
    require(os.getenv("ET_NATIVE")=="1" and Path.cwd()==ROOT,"请使用 start.sh")
    fd = int(os.environ.pop("ET_LOCK_FD"))
    os.set_inheritable(fd,False)
    require(os.path.samestat(os.fstat(fd),Path("data/panel.lock").stat()), "运行锁失效")
    os.ftruncate(fd,0)
    os.write(fd,f"{os.getpid()}\n".encode())
    ready = int(os.environ.pop("ET_READY_FD"))
    os.set_inheritable(ready,False)
    import server
    server.main(ready)


def old_service(folder, kind, instance, removed):
    if kind=="native":
        if instance:
            PanelService(folder,instance).stop()
        stop(folder)
    elif kind=="docker":
        if removed:
            require(not shutil.which("docker"), "本机有 Docker，请去掉 --container-removed 以核实旧容器")
            (folder/"data/.ready").unlink(missing_ok=True)
            return
        require(shutil.which("docker"), "请确认旧容器已经删除后使用 --container-removed，或在原 Docker 主机执行升级")
        name = "etcc-panel-"+instance
        def containers():
            return subprocess.check_output(["docker","container","ls","-a","--format","{{.Names}}"],text=True).splitlines()
        if name in containers():
            info = json.loads(subprocess.check_output(["docker","container","inspect",name]))[0]
            labels = info.get("Config",{}).get("Labels") or {}
            require(labels.get("etcc.directory")==str(folder) and
                    any(m.get("Destination")=="/panel/data" and m.get("Source")==str(folder/"data") for m in info.get("Mounts",[])),
                    "旧容器与安装路径不符，已停止迁移")
            subprocess.run(["docker","container","stop","--time","20",info["Id"]],check=True)
            if name in containers():
                result = subprocess.run(["docker","container","rm",info["Id"]])
                require(result.returncode==0 or name not in containers(),"旧容器仍在，取消迁移")
        (folder/"data/.ready").unlink(missing_ok=True)
    else:
        units = [Path(base)/"easytier-panel.service" for base in ("/etc/systemd/system","/run/systemd/system")]
        found = [u for u in units if u.exists()]
        for unit in found:
            require(not unit.is_symlink() and "Environment=ET_DIRECTORY="+str(folder) in unit.read_text().splitlines(),
                    "旧版服务登记与目录不符")
        if found:
            subprocess.run(["systemctl","stop","easytier-panel.service"],check=True)
            if units[0] in found:
                subprocess.run(["systemctl","disable","easytier-panel.service"],check=True)
            for unit in found:
                unit.unlink(missing_ok=True)
            subprocess.run(["systemctl","daemon-reload"],check=True)
        if os.geteuid()==0:
            check_data_tree(folder)
            subprocess.run(["chown","-hR","0:0",str(folder/"data")],check=True)


def stage_files(stage, folder, args, domain):
    for name in FILES:
        if name == "bundle":
            continue
        src = ROOT/name
        if src.is_dir():
            shutil.copytree(src,stage/name,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
        else:
            shutil.copy2(src,stage/name)
    for base in (stage, stage/"scripts"):
        for script in base.glob("*.sh"):
            script.chmod(0o755)
    version = check_runtime(stage)
    copy_bundle(ROOT/"bundle", stage/"bundle", version)
    caddy = args.caddy or (ROOT/"caddy" if (ROOT/"caddy").is_file() else None)
    if not caddy and not (folder/"caddy").is_file():
        caddy = shutil.which("caddy")
    if caddy:
        shutil.copyfile(caddy,stage/"caddy")
    elif domain and not (folder/"caddy").is_file():
        require(shutil.which("apt-get") and shutil.which("dpkg-deb"),
                "自动 HTTPS 需要 Caddy 2，请用 --caddy 指定本机可执行文件")
        subprocess.run(["apt-get","-o","Dir::Cache::pkgcache=","-o","Dir::Cache::srcpkgcache=",
                        "download","caddy"],cwd=stage,check=True,timeout=180)
        package = next(stage.glob("*.deb"),None)
        require(package,"未下载到 Caddy，请通过 --caddy 提供")
        subprocess.run(["dpkg-deb","-x",package,"extract"],cwd=stage,check=True)
        shutil.copyfile(stage/"extract/usr/bin/caddy",stage/"caddy")
    if (stage/"caddy").is_file():
        (stage/"caddy").chmod(0o755)
    if domain:
        require(any(os.access(base/"caddy",os.X_OK) for base in (folder, stage)), "Caddy 缺少执行权限")
    return version


def check_health(folder, settings, version):
    # Probe the native listener directly, even behind Caddy or a system HTTP proxy.
    port = int(settings["BIND_ADDR"].rsplit(":",1)[1])
    for attempt in range(3):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", "/health")
            response = connection.getresponse()
            body = json.loads(response.read(4096))
            if (response.status==200 and isinstance(body,dict) and body.get("status")=="ok"
                    and body.get("version")==version and running(folder)):
                print(f"本机 /health 检查通过，运行版本 v{version}")
                return
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            connection.close()
        if attempt < 2:
            time.sleep(.5)
    raise SystemExit(f"程序已写入，但未确认本机端口 {port} 正在运行 v{version}。请检查 bash status.sh 和 {folder/'data/panel.log'}，保留备份。")


def ask_https():
    while True:
        answer=input("是否启用自动 HTTPS？[y/n]：").strip().lower()
        if answer in ("y","yes"):
            while True:
                domain=input("请输入公网域名（不含协议和端口）：").strip()
                try:
                    if not domain.rstrip("."):
                        raise ValueError("域名不能为空")
                    return access.validate(dict(domain=domain,port=8080,ttl=12,backup_hour=3))["PANEL_DOMAIN"]
                except ValueError as exc:
                    print(exc)
        if answer in ("n","no"):
            return None
        print("请输入 y 或 n。")


def options(args, old):
    interactive = sys.stdin.isatty()
    name = password = ""
    if args.op=="install":
        name = args.admin or ((input("管理员用户名 [admin]：").strip() or "admin") if interactive else os.getenv("ET_ADMIN_USER","admin"))
        password = getpass.getpass("管理员密码（至少 12 位）：") if interactive else sys.stdin.readline().rstrip("\n")
        if interactive:
            require(password==getpass.getpass("确认密码："),"两次密码不一致")
        require(re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.-]{2,63}",name) and len(password)>=12,"用户名格式错误或密码不足 12 位")
        if interactive and args.auto_domain is None and not args.manual:
            args.auto_domain = ask_https()
            if not args.auto_domain:
                args.manual = [input("本地端口 [8080]：").strip() or "8080",input("外部访问地址（可稍后填写）：").strip()]
    domain = old.get("PANEL_DOMAIN","")
    port = old.get("BIND_ADDR","127.0.0.1:8080").rsplit(":",1)[-1]
    url = old.get("PUBLIC_BASE_URL","")
    if args.auto_domain is not None:
        require(args.auto_domain.strip(),"请填写域名")
        domain = args.auto_domain
    elif args.manual:
        require(len(args.manual)<=2,"--manual 只接受端口和可选外部地址")
        port, url, domain = args.manual[0], (args.manual+[""])[1], ""
    settings = access.validate(dict(port=port,url=url,domain=domain,old_domain=old.get("OLD_AGENT_DOMAIN","") if domain==old.get("PANEL_DOMAIN") else "",ttl=old.get("TOKEN_TTL_HOURS",12),
                                    backup_hour=old.get("BACKUP_HOUR",3)))
    security = login_security.Settings.load(old)
    if settings["PANEL_DOMAIN"]:
        require(any(login_security.address("127.0.0.1") in n for n in security.proxies),
                "内置 HTTPS 需要将 127.0.0.1 设为可信代理")
    # Do not rewrite a legacy config simply to add omitted defaults.
    optional = {login_security.KEYS[n] for n in login_security.OPTIONS} | {login_security.SECRET}
    settings.update({k:v for k,v in security.env.items() if not old or k in old or k not in optional})
    return settings,name,password


def install(folder,args,folder_fd):
    fresh = args.op=="install"
    kind, instance = "native", None
    if fresh:
        require(not any(folder.iterdir()), "目标目录非空，请指定独立空目录。已有安装请运行 scripts/upgrade.sh")
        old = {}
    else:
        kind, instance = installation(folder)
        old = access.read(folder/"data/config.env")
        require(len(old.get("JWT_SECRET",""))>=32 and (folder/"data/data.db").is_file(),"原配置或数据库缺失，取消升级")
    previous_service=PanelService(folder,instance) if kind=="native" and instance else None
    service = None
    if not args.no_autostart:
        service=previous_service or PanelService(folder,"easytier-panel-"+secrets.token_hex(12)+".service")
        service.render(ROOT/"deploy/systemd/easytier-panel.service.in")
        service.preflight()
    elif previous_service:
        previous_service.preflight()
    settings,name,password = options(args,old)
    if fresh:
        if os.geteuid()==0:
            os.fchown(folder_fd,0,0)
        os.fchmod(folder_fd,0o700)
    with tempfile.TemporaryDirectory(dir=folder,prefix=".install-") as work:
        stage = Path(work)
        version = stage_files(stage,folder,args,settings["PANEL_DOMAIN"])
        if fresh:
            setup(stage,old,settings,name,password)
        else:
            database = folder/"data/data.db"
            wal = folder/"data/data.db-wal"
            needed = database.stat().st_size + (wal.stat().st_size if wal.is_file() else 0) + 32*1024**2
            require(shutil.disk_usage(folder).free >= needed, "数据库备份空间不足，尚未停止面板。请释放空间后重试")
            old_service(folder,kind,instance,args.container_removed)
            (folder/"data/tmp").mkdir(mode=0o700,exist_ok=True)
            subprocess.run([sys.executable,"-I","-B",stage/"scripts/backup-db.py"],env=runtime_env(folder),cwd=folder,check=True)
            setup(folder,old,settings,name,password)
        if not fresh:
            os.fchmod(folder_fd,0o700)
        if previous_service and not service:
            previous_service.remove()
        meta=dict(format=FORMAT,path=str(folder),service=service.name if service else None)
        (stage/".etcc").write_text(json.dumps(meta,ensure_ascii=False))
        parts = list(FILES)
        if (stage/"caddy").is_file():
            parts.append("caddy")
        if fresh:
            parts.extend(["data","config.env"])
        parts.append(".etcc")
        previous = stage/".previous"
        previous.mkdir()
        moved = []
        try:
            for part in parts:
                target = folder/part
                if target.exists() or target.is_symlink():
                    require(not fresh,"目标目录内容已变动，请核对后重试")
                    target.replace(previous/part)
                moved.append(part)
                (stage/part).replace(target)
        except BaseException:
            for part in reversed(moved):
                target = folder/part
                if target.exists() or target.is_symlink():
                    target.replace(stage/part)
                if (previous/part).exists() or (previous/part).is_symlink():
                    (previous/part).replace(target)
            raise
    launch(folder,service)
    check_health(folder,settings,version)


def main():
    os.umask(0o077)
    if sys.argv[1:]==["service"]:
        return service_main()
    if sys.argv[1:]==["serve"]:
        return serve()
    parser = argparse.ArgumentParser()
    parser.add_argument("op",choices=["install","upgrade","start","stop","status","uninstall"])
    parser.add_argument("--dir")
    parser.add_argument("--no-autostart",action="store_true",help="仅安装或升级时使用，保留手动启停模式")
    parser.add_argument("--admin")
    parser.add_argument("--caddy",type=Path)
    parser.add_argument("--container-removed",action="store_true")
    parser.add_argument("--yes",action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--auto-domain")
    modes.add_argument("--manual",nargs="+")
    args = parser.parse_args()
    if args.op in ("install","upgrade"):
        default = ROOT if args.op=="upgrade" and (ROOT/".etcc").exists() else Path("/opt/easytier-panel")
        chosen = args.dir
        if not chosen and sys.stdin.isatty():
            title = "现有面板安装目录" if args.op=="upgrade" else "面板安装目录"
            chosen = input(f"{title} [{default}]：").strip()
        path = Path(chosen or default).expanduser()
        require(not path.is_symlink() and not any(ord(c)<32 for c in str(path)),"请指定真实目录，路径不能含控制字符")
        folder = path.resolve()
        require(folder not in ROOT.parents and (folder!=ROOT or args.op=="upgrade"),"请选择独立安装目录")
        require(not any(folder.is_relative_to(ROOT/part) for part in FILES if (ROOT/part).is_dir()),
                "不能安装在程序源文件子目录中")
        if args.op=="install":
            require(str(folder) not in ("/opt","/etc","/home","/root","/usr","/srv","/var","/tmp","/run")
                    and folder!=Path.cwd() and folder not in Path.cwd().parents,
                    "请选择独立的面板子目录，不能将当前目录、上级目录或系统公共目录作为安装目录")
            try:
                folder.mkdir(mode=0o700,parents=True,exist_ok=True)
            except PermissionError:
                raise SystemExit(f"无权创建 {folder}，请使用有写入权限的账号，或重新运行并输入其他安装目录。") from None
    else:
        require(not args.dir and not args.no_autostart,"请在已安装的面板目录执行，启停和卸载不接受安装参数")
        folder = ROOT
    print("面板安装目录：",folder,flush=True)
    safe_tree(folder)
    fd = os.open(folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(os.path.samestat(os.fstat(fd),folder.lstat()), "安装目录已变更")
        if args.op in ("upgrade","start"):
            check_data_tree(folder)
        if args.op in ("install","upgrade"):
            install(folder,args,fd)
        else:
            kind,instance=installation(folder)
            require(kind=="native","请先从新版发行包执行升级")
            service=PanelService(folder,instance) if instance else None
            if args.op=="status":
                active=running(folder)
                enabled=service and service.owned() and service.link.is_symlink()
                print("面板运行中" if active else "面板已停止")
                print("开机自启已启用" if enabled else "开机自启未启用")
                if service:
                    print("服务名称",service.name)
                return
            if args.op=="uninstall":
                require(args.yes or input("将移除面板服务并永久清空上述目录及备份，输入 DELETE 确认：").strip()=="DELETE","已取消")
            if service:
                service.preflight()
                if args.op=="uninstall":
                    service.remove()
                else:
                    service.stop()
            stop(folder)
            if args.op=="start":
                launch(folder,service)
            elif args.op=="stop":
                print("面板已停止，开机自启设置保留")
            elif args.op=="uninstall":
                require(os.path.samestat(os.fstat(fd),folder.stat()),"目录已变更，取消删除")
                shutil.rmtree(folder)
                print("已删除面板及本地数据",folder)
        if args.op in ("install","upgrade","start"):
            print("安装目录：",folder)
            print("日志文件：",folder/"data/panel.log")
            if not installation(folder)[1]:
                print("手动模式，重启主机后请在安装目录执行 bash start.sh")
    finally:
        os.close(fd)


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,EOFError,sqlite3.Error,subprocess.SubprocessError) as exc:
        raise SystemExit(f"面板操作未完成：{exc}") from exc
