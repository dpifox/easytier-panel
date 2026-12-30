"""Local panel -> bundled Agent -> heartbeat. No root privileges or TUN required."""
import hashlib
import json
import stat
from types import SimpleNamespace
from unittest.mock import patch
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from smoke_test import call, free_port, ROOT

target={"x86_64":"x86_64-unknown-linux-gnu","aarch64":"aarch64-unknown-linux-gnu",
        "armv7l":"armv7-unknown-linux-gnueabihf"}[platform.machine()]
with tempfile.TemporaryDirectory() as temp:
    d=Path(temp)
    url="http://127.0.0.1:"+str(free_port())
    panel=d/"easytier-panel"
    subprocess.run(["bash",ROOT/"install.sh","--dir",panel,"--no-autostart","--manual",url.rsplit(":",1)[1],url],
                   cwd=d,input="local-only-test-password\n",text=True,check=True)
    agent=None
    try:
        owner=call(url,"/api/auth/login","POST",dict(username="admin",password="local-only-test-password"))[2]["token"]
        mid=call(url,"/api/machines","POST",dict(name="local-agent"),owner)[2]["id"]
        link=call(url,"/api/machines/"+mid+"/install-link","POST",{},owner)[2]
        code=link["install_url"].split("token=")[1]
        script=call(url,"/install.sh?token="+code)[2].decode()
        sha=re.search(re.escape("'"+target+"') PACKAGE_SHA='")+r"([a-f0-9]{64})'",script)[1]
        raw=call(url,f"/agent/v1/install/package?target={target}&sha256={sha}&token={code}")[2]
        assert hashlib.sha256(raw).hexdigest()==sha
        # Execute the generated Python body inside a fake /opt with the real local
        # download, archive verification, pinned directory and installation logic.
        parent=d/"opt"
        parent.mkdir()
        parent.chmod(0o755)
        sibling=parent/"keep"
        sibling.write_text("unchanged")
        def permissions():
            return [(v.st_ino,v.st_uid,v.st_gid,stat.S_IMODE(v.st_mode))
                    for v in (parent.stat(),sibling.stat())]
        before=permissions()
        node=parent/"easytier-agent"
        system=d/"system"
        system.mkdir()
        ns={"__name__":"node_script_test"}
        subprocess.run(["bash","-n"],input=script,text=True,check=True)
        program=script.split("<<'ETCC_PYTHON'\n")[1].rsplit("\nETCC_PYTHON",1)[0]
        exec(compile(program,"node.py","exec"),ns)
        account=None
        def fake_run(*args):
            global account
            if args[0]=="useradd":
                account=SimpleNamespace(pw_uid=202,pw_gid=203,pw_dir=str(node),pw_shell="/usr/sbin/nologin")
            elif args[0]=="userdel":account=None
            else:assert args[0]=="systemctl",args
        class NodeOS:
            def __getattr__(self,name):return getattr(os,name)
            def geteuid(self):return 0
            def fstat(self,fd):
                info=os.fstat(fd)
                if os.path.samestat(info,node.stat()):
                    data=list(info)
                    data[stat.ST_UID]=0
                    return os.stat_result(data)
                return info
            def fchown(self,fd,*args):
                assert Path("/proc/self/fd",str(fd)).resolve() in (node/"state",node/"config",node/"updates")
            def fchmod(self,fd,mode):
                assert Path("/proc/self/fd",str(fd)).resolve().is_relative_to(node)
                os.fchmod(fd,mode)
        def stage_checked(stage,assets):
            assert stage.resolve().parent==node and stage.name.startswith(".install-")
            prepare(stage,assets)
        prepare=ns["stage_bundle"]
        ns.update(os=NodeOS(),DEFAULT=node,UNIT=system/"easytier-agent.service",run=fake_run,
                  service_account=lambda:account,stage_bundle=stage_checked)
        def operate(*args):
            old=os.umask(0o077)
            try:
                with patch.object(sys,"argv",["node.py",*args]), patch.object(ns["grp"],"getgrnam",side_effect=KeyError):
                    ns["main"](ns["INSTALL_ASSETS"])
            finally:os.umask(old)
            assert permissions()==before and sibling.read_text()=="unchanged"
            assert not list(node.glob(".install-*"))
        with patch.dict(os.environ,ET_INSTALL_BASE=url,ET_INSTALL_TOKEN=code,ET_INSTALL_TARGET=target,
                        ET_INSTALL_SHA=sha,ET_INSTALL_ID=mid):
            operate("install")
            (node/"config/keep.txt").write_text("existing data")
            operate("install")
            assert (node/"config/keep.txt").read_text()=="existing data"
        env=dict(line.split("=",1) for line in (node/"agent.env").read_text().splitlines())
        for key in ("ET_AGENT_CONFIG_DIR","ET_AGENT_STATE_DIR","ET_EASYTIER_CORE_BIN","ET_EASYTIER_CLI_BIN",
                    "HOME","TMPDIR","XDG_CACHE_HOME","XDG_STATE_HOME","XDG_DATA_HOME","XDG_CONFIG_HOME"):
            assert Path(env[key]).resolve().is_relative_to(node)
        agent=subprocess.Popen([sys.executable,"-I","-B",node/"agent.py"],cwd=node/"state",env=dict(os.environ,**env))
        for _ in range(100):
            row=call(url,"/api/machines",token=owner)[2][0]
            if row["agent_status"]=="online":break
            time.sleep(.1)
        assert row["agent_status"]=="online" and row["agent_version"]==call(url,"/health")[2]["version"],row
        assert "2.6.4" in row["core_version"] and "2.6.4" in row["cli_version"]
        assert (node/"state/agent.token").exists() and call(url,"/install.sh?token="+code)[0]==401
        agent.terminate()
        agent.wait(timeout=12)
        agent=None
        operate("uninstall","--yes")
        assert not node.exists() and not list(system.iterdir())
        print("PARENT PERMISSIONS UNCHANGED, LOCAL STAGING AND DATA-PRESERVING REINSTALL PASSED")
        print("LIVE BUNDLED AGENT DOWNLOAD, PAIRING AND HEARTBEAT PASSED",target)
    finally:
        if agent:
            agent.terminate()
            agent.wait(timeout=10)
        subprocess.run(["bash",panel/"uninstall.sh","--yes"],check=True)
