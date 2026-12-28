"""Local panel, real supervised Agent restarts and a synthetic next patch release."""
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

from smoke_test import ROOT, SERVER, AGENT, call, free_port


def wait(check):
    for _ in range(140):
        try:
            if check():return
        except OSError:pass
        time.sleep(.1)
    raise AssertionError("Upgrade test timed out")


with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    base="http://127.0.0.1:"+str(free_port())
    env=dict(os.environ,BIND_ADDR=base[7:],PUBLIC_BASE_URL=base,JWT_SECRET=secrets.token_hex(32),
             DATABASE_PATH=str(d/"db"),BACKUP_DIR=str(d/"backups"),AGENT_PACKAGES_DIR=str(d/"pkg"))
    server=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL)
    proc=None
    owner=None
    def api(path,data=None,expected=None,token=None,method=None):
        code,_,result=call(base,path,method or ("GET" if data is None else "POST"),data,token or owner)
        assert code==expected if expected else code<300,(path,code,result)
        return result
    try:
        wait(lambda:call(base,"/health")[0]==200)
        version=api("/health")["version"]
        owner=api("/api/bootstrap",dict(email="test@example.net",team_name="QA",password="Temporary-Test-2026"))["token"]
        cfg=dict(api("/api/system/communication"),heartbeat=5,poll=2)
        api("/api/system/communication",cfg,method="PUT")
        mid=api("/api/machines",dict(name="host"))["id"]
        m="/api/machines/"+mid
        action=dict(action="upgrade_agent")
        api(m+"/actions",action,409)
        code=api(m+"/install-link",{})["install_url"].split("token=")[1]
        legacy=api("/agent/v1/pair",dict(pairing_code=code,agent_version="1.0.1"))["agent_token"]
        api("/agent/v1/heartbeat",dict(agent_version="1.0.1"),token=legacy)
        assert "手动升级" in api(m+"/actions",action,409)["error"]
        assert not api(m+"/commands")
        for role in ("viewer","operator"):
            credentials=dict(email=role+"@example.net",role=role,password="Temporary-Test-2026")
            api("/api/users",credentials)
            api(m+"/actions",action,403,api("/api/auth/login",credentials)["token"])

        state,config,updates=(d/name for name in ("state","config","updates"))
        for path in (state,config,updates):path.mkdir()
        (state/"manual-stop").touch()
        (config/"keep.toml").write_text('instance_name="keep"')
        pairing=api(m+"/install-link",{})["install_url"].split("token=")[1]
        agent_env=dict(os.environ,ET_PANEL_URL=base,ET_PANEL_PAIRING_CODE=pairing,ET_AGENT_CONFIG_DIR=str(config),
                       ET_AGENT_STATE_DIR=str(state),ET_AGENT_UPDATE_DIR=str(updates))
        def start():
            return subprocess.Popen([sys.executable,"-I","-B",AGENT],env=agent_env,cwd=state)
        def machine():return api("/api/machines")[0]
        def status(cid):return next(c["status"] for c in api(m+"/commands") if c["id"]==cid)
        proc=start()
        wait(lambda:machine()["can_upgrade"] and machine()["transport"]=="ws")
        token=(state/"agent.token").read_text().strip()
        api(m+"/actions",dict(action,force="true"),400)
        api(m+"/actions",dict(action,version="0.0.0"),409)
        cid=api(m+"/actions",action,202)["command_id"]
        api(m+"/actions",action,409)
        api(m+"/install-link",{},409)
        api(m+"/actions",dict(action="stop_core"),409)
        api(m,dict(confirm="host",uninstall=False),409,method="DELETE")
        assert proc.wait(timeout=15)==0 and status(cid)=="running"
        api("/agent/v1/commands/"+cid+"/result",dict(status="succeeded",result=dict(version=version)),409,token)
        proc=start()
        wait(lambda:status(cid)=="succeeded")
        assert json.loads((updates/"current.json").read_text())["slot"]=="a"
        proc.terminate()
        proc.wait(timeout=10)
        # The rollback test uses real code and intentionally damages the inactive slot.
        cid=api(m+"/actions",action,202)["command_id"]
        proc=start()
        assert proc.wait(timeout=15)==0 and status(cid)=="running"
        (updates/"b/agent.py").write_bytes(b"invalid")
        proc=start()
        wait(lambda:status(cid)=="failed")
        assert json.loads((updates/"current.json").read_text())["slot"]=="a"
        proc.terminate()
        proc.wait(timeout=10)
        cid=api(m+"/actions",action,202)["command_id"]
        with sqlite3.connect(d/"db") as db:
            db.execute("UPDATE agent_commands SET created_at=datetime('now','-2 days') WHERE id=?",(cid,))
        assert api("/agent/v1/commands/next",token=token)["command"] is None and status(cid)=="failed"

        # Exercise an actual version transition through the HTTP fallback path.
        api("/api/system/communication",dict(cfg,mode="http"),method="PUT")
        server.terminate()
        server.wait(timeout=10)
        for name in ("app","agent"):
            shutil.copytree(ROOT/name,d/name)
        major,minor,patch=version.split(".")
        target=f"{major}.{minor}.{int(patch)+1}"
        for path in (d/"app/server.py",d/"agent/agent.py"):
            path.write_text(path.read_text().replace('VERSION = "'+version+'"','VERSION = "'+target+'"'))
        server=subprocess.Popen([sys.executable,d/"app/server.py"],env=env,stdout=subprocess.DEVNULL)
        wait(lambda:call(base,"/health")[0]==200)
        assert api("/health")["version"]==target
        proc=start()
        wait(lambda:machine()["transport"]=="http")
        cid=api(m+"/actions",action,202)["command_id"]
        assert proc.wait(timeout=15)==0 and status(cid)=="running"
        proc=start()
        wait(lambda:status(cid)=="succeeded")
        assert machine()["agent_version"]==target and not machine()["upgrading"]
        assert (state/"agent.token").read_text().strip()==token and (state/"manual-stop").exists()
        assert (config/"keep.toml").read_text()=='instance_name="keep"'
        print("UPGRADE TEST PASSED: roles, legacy, WS, restart, receipt, rollback, expiry, HTTP version change, state")
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)
        server.terminate()
        server.wait(timeout=10)
