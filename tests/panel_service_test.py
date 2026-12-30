"""Isolated service-manager fixture with real ExecStart, readiness datagram, HTTP and SQLite."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from smoke_test import ROOT, call, free_port

sys.path.insert(0, str(ROOT/"scripts"))
import panel

password="temporary-admin-password"
def interact(answers):
    prompts=[]
    args=SimpleNamespace(op="install", admin="admin", auto_domain=None, manual=None)
    def ask(prompt):
        prompts.append(prompt)
        return answers.pop(0)
    with patch("builtins.input", ask), patch("getpass.getpass",return_value=password), patch("sys.stdin.isatty",return_value=True):
        cfg=panel.options(args, {})[0]
    assert not answers and "[y/n]" in prompts[0]
    return cfg,prompts

cfg,prompts=interact(["", "invalid", " Y ", "", "https://wrong", "Panel.Example.net"])
assert cfg["PANEL_DOMAIN"]=="panel.example.net"
assert all("[y/n]" in p for p in prompts[:3]) and all("域名" in p for p in prompts[3:])
cfg,prompts=interact(["N","9678",""])
assert not cfg["PANEL_DOMAIN"] and cfg["BIND_ADDR"]=="127.0.0.1:9678"
assert not any("域名" in p for p in prompts)

MANAGER=r'''#!/usr/bin/env python3
import fcntl, os, shlex, signal, socket, subprocess, sys, time
from pathlib import Path

root=Path(__file__).resolve().parent.parent/"units"
action=sys.argv[1]
if (root/("fail-"+action)).exists():sys.exit(1)
if action in ("daemon-reload","show"):sys.exit(0)
unit=root/sys.argv[-1]
link=root/"multi-user.target.wants"/unit.name
cfg=dict(line.split("=",1) for line in unit.read_text().splitlines() if "=" in line)
folder=Path(cfg["WorkingDirectory"].replace("%%","%"))
lock=folder/"data/panel.lock"
def active():
    if not lock.exists():return False
    with lock.open() as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return True
        return False
if action=="enable":
    assert cfg["WantedBy"]=="multi-user.target"
    if not link.is_symlink():link.symlink_to(unit)
elif action=="disable":link.unlink(missing_ok=True)
elif action=="is-active":sys.exit(not active())
elif action=="is-enabled":sys.exit(not link.is_symlink())
elif action=="is-failed":sys.exit(1)
elif action=="restart":
    assert cfg["Type"]=="notify" and cfg["NotifyAccess"]=="main" and not active()
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as s:
        addr="etcc-test-"+str(os.getpid())
        s.bind("\0"+addr)
        s.settimeout(.2)
        child=subprocess.Popen(shlex.split(cfg["ExecStart"]),cwd=folder,env=dict(NOTIFY_SOCKET="@"+addr),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
        for i in range(60):
            try:
                assert s.recv(128)==b"READY=1" and active()
                break
            except socket.timeout:
                assert child.poll() is None, (folder/"data/panel.log").read_text()[-600:]
        else:
            child.terminate()
            sys.exit(1)
elif action=="stop":
    if active():
        pid=int(lock.read_text())
        assert Path("/proc",str(pid),"cwd").samefile(folder)
        os.kill(pid,signal.SIGTERM)
        for i in range(160):
            if not active():break
            time.sleep(.05)
        assert not active()
else:raise AssertionError(sys.argv)
'''

with tempfile.TemporaryDirectory() as tmp:
    work=Path(tmp).resolve()
    src=work/"source"
    tools=work/"tools"
    units=work/"units"
    wants=units/"multi-user.target.wants"
    tools.mkdir()
    wants.mkdir(parents=True)
    src.mkdir()
    for name in (*panel.FILES,"install.sh"):
        if (ROOT/name).is_dir():shutil.copytree(ROOT/name,src/name,ignore=shutil.ignore_patterns("__pycache__"))
        else:shutil.copy2(ROOT/name,src/name)
    module=src/"scripts/panel_service.py"
    original='SYSTEM = Path("/etc/systemd/system")'
    assert module.read_text().count(original)==1
    module.write_text(module.read_text().replace(original, f"SYSTEM = Path({str(units)!r})"))
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).close()
    except PermissionError:
        # Some CI sandboxes disallow AF_UNIX. Only replace the notification transport
        # in the test copy. Keep the service startup and exact READY payload checks.
        print("AF_UNIX unavailable, emulating notify transport with a temporary file")
        script=src/"scripts/panel.py"
        old_socket="socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM)"
        replacement="__import__('contextlib').nullcontext(TestChannel())"
        sender="""
class TestChannel:
    def sendto(self,payload,destination):
        assert destination.startswith(chr(0)+"etcc-test-")
        (ROOT/"data/notify.test").write_bytes(payload)
"""
        receiver="""
class TestChannel:
    def bind(self,address):
        (folder/"data/notify.test").unlink(missing_ok=True)
    def settimeout(self,t):
        self.interval=t
    def recv(self,n):
        time.sleep(self.interval)
        try:return (folder/"data/notify.test").read_bytes()
        except FileNotFoundError:raise socket.timeout
"""
        script.write_text(sender+script.read_text().replace(old_socket,replacement))
        MANAGER=MANAGER.replace("root=Path",receiver+"root=Path").replace(old_socket,replacement)
    for cmd,body in {
        "sudo":'#!/bin/sh\n[ "$1" = -v ] && exit 0\n[ "$1" = -- ] || exit 1\nshift\nexec "$@"\n',
        "install":'#!/usr/bin/env python3\nimport shutil,sys\nshutil.copyfile(*sys.argv[-2:])\n',
        "systemctl":MANAGER
    }.items():
        (tools/cmd).write_text(body)
        (tools/cmd).chmod(0o755)
    env=dict(os.environ,PATH=str(tools)+":"+os.environ["PATH"])
    folder=work/"测试 面板 %a"
    def run(script,*args,answer=password,ok=True):
        result=subprocess.run(["bash",script,*map(str,args)],cwd=work,env=env,input=answer+"\n",
                              capture_output=True,text=True,timeout=30)
        assert (result.returncode==0)==ok,(script,result.stdout,result.stderr)
        return result.stdout
    port=free_port()
    url=f"http://127.0.0.1:{port}"
    def login():
        return call(url,"/api/auth/login","POST",dict(username="admin",password=password))[2]["token"]
    def autostart():
        return call(url,"/api/system/access",token=token)[2]["autostart"]
    install=src/"install.sh"
    upgrade=src/"scripts/upgrade.sh"
    uninstall=folder/"uninstall.sh"
    marker=folder/".etcc"
    database=folder/"data/data.db"
    def name():return json.loads(marker.read_text())["service"]
    (units/"fail-restart").touch()
    run(install,"--dir",folder,"--manual",port,ok=False)
    assert name().startswith("easytier-panel-")
    unit=units/name()
    link=wants/name()
    assert not unit.exists() and not link.is_symlink() and database.is_file()
    (units/"fail-restart").unlink()
    run(folder/"start.sh")
    token=login()
    assert autostart() and "开机自启已启用" in run(folder/"status.sh")
    assert password not in unit.read_text() and "Restart=on-failure" in unit.read_text()
    link.unlink()
    assert not autostart()
    link.symlink_to(unit)
    run(folder/"stop.sh")
    assert "已停止" in run(folder/"status.sh") and link.samefile(unit)
    # Simulate multi-user.target starting the enabled service without any installer.
    subprocess.run([tools/"systemctl","restart",link.name],env=env,check=True,timeout=20)
    assert autostart()
    # Simulate the original unit name of an installation upgraded in place.
    run(folder/"stop.sh")
    meta=json.loads(marker.read_text())
    legacy=unit.name.replace("easytier-panel-", "etcc-panel-")
    meta["service"]=legacy
    marker.write_text(json.dumps(meta))
    link.unlink()
    unit=unit.rename(units/legacy)
    link=wants/legacy
    link.symlink_to(unit)
    run(upgrade,"--dir",folder)
    assert name()==unit.name and autostart()
    run(uninstall,answer="cancel",ok=False)
    original=unit.read_text()
    unit.write_text(original.replace("ETCC managed","unrelated"))
    run(uninstall,"--yes",ok=False)
    assert database.exists() and autostart()
    unit.write_text(original)
    (units/"fail-disable").touch()
    run(uninstall,"--yes",ok=False)
    assert database.exists() and link.is_symlink()
    (units/"fail-disable").unlink()
    run(uninstall,answer="DELETE")
    assert not folder.exists() and not unit.exists() and not link.is_symlink()
    run(install,"--dir",folder,"--manual",port,"--no-autostart")
    token=login()
    assert not autostart()
    meta=json.loads(marker.read_text())
    del meta["service"]  # Original v0.12 metadata.
    marker.write_text(json.dumps(meta))
    run(folder/"start.sh")
    (units/"fail-show").touch()
    run(upgrade,"--dir",folder,ok=False)
    assert not autostart() and json.loads(marker.read_text())==meta
    (units/"fail-show").unlink()
    run(upgrade,"--dir",folder)
    assert autostart() and (wants/name()).is_symlink()
    run(upgrade,"--dir",folder,"--no-autostart")
    assert not autostart() and not list(units.glob("*.service")) and not list(wants.iterdir())
    run(uninstall,"--yes")
    proxy=work/"proxy"
    proxy.write_text("""#!/usr/bin/env python3
import os,signal,sys,time
assert os.environ["PANEL_DOMAIN"]=="panel.example.test"
signal.signal(signal.SIGTERM,lambda *args:sys.exit(0))
try:
    while True:time.sleep(.1)
finally:print("test proxy stopped",flush=True)
""")
    proxy.chmod(0o755)
    run(install,"--dir",folder,"--manual",port,"--caddy",proxy)
    token=login()
    assert autostart()
    run(upgrade,"--dir",folder,"--auto-domain","panel.example.test")
    assert call(url,"/api/system/access",token=token)[2]["https"]
    with (folder/"data/panel.log").open() as log:
        run(uninstall,"--yes")
        assert "test proxy stopped" in log.read()
    assert not folder.exists() and not list(units.glob("*.service")) and not list(wants.iterdir())
print("HTTPS PROMPTS, SERVICE READINESS, SIMULATED BOOT, UPGRADE, ROLLBACK AND UNINSTALL PASSED")
