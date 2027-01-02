"""Run native installers, the HTTP panel, in-place upgrades and deletion in temporary directories."""
from pathlib import Path
import datetime
import fcntl
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import sys
from unittest.mock import patch
from smoke_test import ROOT, call, free_port

PASSWORD = "test-only-secret-2026"


def wait_for(predicate):
    for _ in range(120):
        if predicate():
            return
        time.sleep(.05)
    raise AssertionError("timed out")


def offline(url):
    try:
        call(url,"/health")
    except OSError:
        return True
    return False


# Stop before mkdir so the test never writes to the real /opt.
sys.path.insert(0, str(ROOT/"scripts"))
import panel

class PathSelected(Exception):
    pass

def check_path(answer, expected, *args):
    with patch.object(sys, "argv", ["panel.py","install",*args]), patch("sys.stdin.isatty",return_value=True), \
         patch("builtins.input",return_value=answer) as ask, \
         patch.object(Path,"mkdir",autospec=True,side_effect=PathSelected) as mkdir:
        old_mask = os.umask(0o077)
        try:
            panel.main()
        except PathSelected:
            assert mkdir.call_args.args[0] == Path(expected).resolve()
        finally:
            os.umask(old_mask)
        if args:
            ask.assert_not_called()
        else:
            ask.assert_called_once_with("面板安装目录 [/opt/easytier-panel]：")

check_path("", "/opt/easytier-panel")
check_path("/srv/我的 面板", "/srv/我的 面板")
check_path("", "/srv/etcc", "--dir", "/srv/etcc")

with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp).resolve()
    folder = work/"easytier-panel"
    def run(script,*args,answer=PASSWORD,ok=True):
        if Path(script).name in ("install.sh","upgrade.sh"):
            args=("--no-autostart",*args)
        r = subprocess.run(["bash",script,*args],cwd=work,text=True,input=answer+"\n",
                           env=env,timeout=40,capture_output=True)
        if (r.returncode==0)!=ok:
            log=folder/"data/panel.log"
            raise AssertionError((script,r.stdout,r.stderr,log.read_text()[-1500:] if log.exists() else ""))
        return r.stdout

    # Any attempt to require Docker/systemctl for a native operation fails this test.
    tools=work/"tools"
    tools.mkdir()
    for name in ("docker","systemctl","useradd","apt-get"):
        script = tools/name
        script.write_text('#!/bin/sh\ntouch "$UNEXPECTED_COMMAND"\nexit 88\n')
        script.chmod(0o755)
    env=dict(os.environ,PATH=str(tools)+":"+os.environ["PATH"],UNEXPECTED_COMMAND=str(work/"unexpected"))
    sentinel=work/"unrelated"
    sentinel.write_text("keep")
    work.chmod(0o751)
    def ownership(p):
        st=p.stat()
        return st.st_uid,st.st_gid,st.st_mode,st.st_ino
    before=ownership(work),ownership(sentinel)
    def unchanged():
        assert before==(ownership(work),ownership(sentinel)) and sentinel.read_text()=="keep"
    env.update(DATABASE_PATH=str(work/"outside.db"),BACKUP_DIR=str(work/"outside-backup"),
               AGENT_PACKAGES_DIR=str(work/"outside-pkgs"),XDG_CACHE_HOME=str(work/"outside-cache"))

    run(ROOT/"uninstall.sh","--yes",ok=False)
    run(ROOT/"install.sh","--dir",work,ok=False)
    run(ROOT/"install.sh","--dir",folder,answer="short",ok=False)
    run(ROOT/"install.sh","--dir",folder,"--manual","0",ok=False)
    assert not any(folder.iterdir())
    port=free_port()
    url=f"http://127.0.0.1:{port}"
    output=run(ROOT/"install.sh","--dir",folder,"--manual",str(port),url)
    unchanged()
    assert str(folder) in output and PASSWORD not in output
    assert (folder/"data/data.db").is_file() and (folder/"data/packages/agent").is_dir()
    subprocess.run(["/usr/bin/python3","-I","-B",folder/"scripts/backup-db.py"],env=env,cwd=work,check=True)
    assert list((folder/"data/backups").glob("data-*.db")) and not list(work.glob("outside*"))

    assert (folder/"config.env").resolve()==folder/"data/config.env"
    assert (folder/"data/config.env").stat().st_mode & 0o777==0o600
    assert PASSWORD not in (folder/"config.env").read_text()
    assert "运行中" in run(folder/"status.sh")
    login=call(url,"/api/auth/login","POST",dict(username="admin",password=PASSWORD))[2]
    token=login["token"]
    def api(path,data=None,method=None):
        code,_,body=call(url,path,method or ("GET" if data is None else "POST"),data,token)
        assert code<300,(code,path,body)
        return body
    assert api("/api/system/access")["directory"]==str(folder)
    assert api("/api/system/access")["autostart"] is False
    mid=api("/api/machines",dict(name="安装回归"))["id"]
    net=api("/api/networks",dict(name="网络一",network_name="net1",cidr="10.65.0.0/24"))["id"]
    new=free_port()
    settings=api("/api/system/access")
    api("/api/system/access",dict(settings,port=new,backup_hour=datetime.datetime.now().hour),"PUT")
    url=f"http://127.0.0.1:{new}"
    assert api("/api/system/access")["port"]==new
    run(ROOT/"install.sh","--dir",folder,ok=False)
    run(folder/"uninstall.sh",answer="cancel",ok=False)
    assert api("/api/me")["role"]=="owner"
    # A partial v1.1.0 upload must fail before stopping or migrating the old panel.
    broken=work/"partial"
    for name in panel.FILES:
        if (ROOT/name).is_dir():
            shutil.copytree(ROOT/name,broken/name,ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(ROOT/name,broken/name)
    orig_pid=(folder/"data/panel.lock").read_text()
    for name in ("app/diagnostics.py","app/static/diagnostics.js","app/portmap.py","app/static/portmap.js","app/quality.py","app/static/qr.js","app/static/operations.js"):
        (broken/name).unlink()
        run(broken/"scripts/upgrade.sh","--dir",folder,ok=False)
        shutil.copy2(ROOT/name,broken/name)
        assert (folder/"data/panel.lock").read_text()==orig_pid and api("/api/me")["role"]=="owner"
    archive=next((broken/"bundle").glob("*.tar.gz"))
    with archive.open("r+b") as f:
        f.write(b"bad")
    run(broken/"scripts/upgrade.sh","--dir",folder,ok=False)
    assert (folder/"data/panel.lock").read_text()==orig_pid and api("/api/me")["role"]=="owner"
    shutil.rmtree(broken)
    run(folder/"stop.sh")
    assert offline(url) and "已停止" in run(folder/"status.sh")
    run(folder/"stop.sh")
    with socket.socket() as occupied:
        occupied.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        occupied.bind(("127.0.0.1",new))
        occupied.listen()
        run(folder/"start.sh",ok=False)
    run(folder/"start.sh")
    wait_for(lambda:(folder/"data/last-backup").exists())
    run(folder/"start.sh")
    cfg=(folder/"config.env").read_text()
    run(ROOT/"scripts/upgrade.sh","--dir",folder)
    unchanged()
    assert not list(work.glob("outside*"))
    assert (folder/"config.env").read_text()==cfg
    assert api("/api/machines")[0]["id"]==mid and api("/api/networks")[0]["id"]==net
    backups=list((folder/"data/backups").glob("*.db"))
    assert len(backups)>=2
    for backup in backups:
        con=sqlite3.connect(backup)
        assert con.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
        con.close()
    assert not (work/"unexpected").exists()
    run(folder/"stop.sh")
    nested=folder/"data/packages/agent/test-link"
    nested.symlink_to(work,target_is_directory=True)
    run(folder/"start.sh",ok=False)
    nested.unlink()
    os.link(sentinel,nested)
    run(ROOT/"scripts/upgrade.sh","--dir",folder,ok=False)
    nested.unlink()
    unchanged()
    # Rehearse old Docker marker migration with a mock CLI, while keeping real SQLite data.
    instance="a"*24
    (folder/".etcc").write_text(f"etcc-docker-v1 {folder}\n1\n{instance}\n")
    docker=tools/"docker"
    docker.write_text("""#!/usr/bin/env python3
import os,json,sys
from pathlib import Path
p=Path("docker-fixture")
folder=str(Path.cwd()/"easytier-panel")
if sys.argv[2]=="ls":
    if p.exists():print("etcc-panel-"+"a"*24)
elif sys.argv[2]=="inspect":
    print(json.dumps([{"Config":{"Labels":{"etcc.directory":p.read_text()}},"Id":"old-id","Mounts":[{"Destination":"/panel/data","Source":folder+"/data"}]}]))
elif sys.argv[2]=="stop":
    assert sys.argv[-1]=="old-id"
    Path("docker-stopped").touch()
elif sys.argv[2]=="rm":
    assert Path("docker-stopped").exists()
    p.unlink()
else:sys.exit(1)
""")
    fixture=work/"docker-fixture"
    fixture.write_text("/unrelated")
    run(ROOT/"scripts/upgrade.sh","--dir",folder,ok=False)
    assert fixture.exists() and not (work/"docker-stopped").exists()
    fixture.write_text(str(folder))
    run(ROOT/"scripts/upgrade.sh","--dir",folder)
    assert not fixture.exists() and api("/api/machines")[0]["id"]==mid
    marker=folder/".etcc"
    original=marker.read_text()
    marker.write_text(json.dumps(dict(format="etcc-native-v1",path="/wrong")))
    run(folder/"uninstall.sh","--yes",ok=False)
    marker.write_text(original)
    run(folder/"uninstall.sh",answer="DELETE")
    assert offline(url) and not folder.exists() and sentinel.read_text()=="keep"

    unchanged()
    # Substitute a local foreground proxy process to confirm direct deletion closes both processes.
    proxy=work/"proxy"
    proxy.write_text("""#!/usr/bin/env python3
import os,signal,time,sys
from pathlib import Path
for key in ("HOME","TMPDIR","XDG_DATA_HOME","XDG_STATE_HOME","XDG_CACHE_HOME","XDG_CONFIG_HOME"):
    assert Path.cwd().samefile(Path(os.environ[key]))
assert Path.cwd().parts[-2:]==("data","caddy")
print("proxy started", flush=True)
signal.signal(signal.SIGTERM,lambda *args:sys.exit(0))
try:
    while True:time.sleep(.1)
finally:print("proxy stopped", flush=True)
""")
    proxy.chmod(0o755)
    folder=work/"自定义 面板 #1"
    port=free_port()
    url=f"http://127.0.0.1:{port}"
    run(ROOT/"install.sh","--dir",folder,"--manual",str(port),"--caddy",proxy)
    token=call(url,"/api/auth/login","POST",dict(username="admin",password=PASSWORD))[2]["token"]
    settings=api("/api/system/access")
    migrated=api("/api/system/access",dict(settings,domain="panel.example.test",old_domain="old.example.test"),"PUT")
    assert migrated["https"] and migrated["old_domain"]=="old.example.test"
    migration=(folder/"data/caddy/Caddyfile.migration").read_text()
    assert "handle /agent/v1/*" in migration and "respond 404" in migration
    assert api("/api/system/access",dict(migrated,old_domain=""),"PUT")["old_domain"]==""
    run(folder/"start.sh")
    assert api("/api/system/access")["https"]
    with (folder/"data/panel.lock").open("r") as lock, (folder/"data/panel.log").open() as log:
        def released():
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False
        assert not released()
        shutil.rmtree(folder)
        wait_for(released)
        assert offline(url)
        # Removing the migration domain restarts the proxy once, then the
        # service restart and final directory deletion each stop it again.
        events=log.read()
        assert events.count("proxy started")==events.count("proxy stopped")==3, events
    time.sleep(.5)
    assert not folder.exists() and sentinel.read_text()=="keep"
    assert not (work/"unexpected").exists()
    unchanged()
    assert not list(work.glob("outside*"))
    print("NATIVE PANEL INSTALL, AUTH, REAL RESTART, BACKUP, UPGRADE, MIGRATION, PURGE AND DIRECT DELETION PASSED")
