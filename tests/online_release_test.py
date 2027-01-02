"""Run with a previous release source directory and a locally built release directory.

Only replace the fetch function in temporary copies. Exercise both Bash wrappers,
CLI parsing, real archive verification, native installation, SQLite and HTTP.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from smoke_test import ROOT, call, free_port

MOCK = '''
def fetch(url):
    import io
    meta = json.loads(Path(os.environ["TEST_RELEASE"]).read_bytes())
    if url == API:
        return io.BytesIO(json.dumps(meta).encode())
    for asset in meta["assets"]:
        if asset["browser_download_url"] == url:
            return (Path(os.environ["TEST_OUT"])/asset["name"]).open("rb")
    raise AssertionError(url)

'''


def release(out, tag, ext):
    data = dict(tag_name=tag, draft=False, prerelease=False, assets=[])
    for name in ["easytier-panel-"+tag+ext, "install-online.sh", "upgrade-online.sh"]:
        path = out/name
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream,"sha256").hexdigest()
        data["assets"].append(dict(name=name,state="uploaded",size=path.stat().st_size,
            digest="sha256:"+digest,browser_download_url=f"https://github.com/dpifox/easytier-panel/releases/download/{tag}/{name}"))
    return data


def exercise(old, out, directory, ext):
    tag = (ROOT/"VERSION").read_text().splitlines()[0].split()[-1]
    previous = (old/"VERSION").read_text().splitlines()[0].split()[-1].removeprefix("v")
    good = release(out, tag, ext)
    meta = directory/"release.json"
    meta.write_text(json.dumps(good))
    env = dict(os.environ,TEST_RELEASE=str(meta),TEST_OUT=str(out),TMPDIR=str(directory))
    password = "test-only-upgrade-2027"
    def run(script,*args,stdin="",ok=True):
        command = Path(script)
        if command.name.endswith("-online.sh"):
            source = command.read_text()
            marker = 'if __name__=="__main__":'
            assert source.count(marker)==1
            command = directory/command.name
            command.write_text(source.replace(marker,MOCK+marker))
        result = subprocess.run(["bash",str(command),*map(str,args)],cwd=directory,
            env=env,text=True,input=stdin,timeout=60,capture_output=True)
        assert (result.returncode==0)==ok, (command,result.stdout,result.stderr)
        assert password not in result.stdout+result.stderr
        return result.stdout+result.stderr

    manual = "--no-autostart"
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    first = directory/"新装 面板"
    install = out/"install-online.sh"
    upgrade = out/"upgrade-online.sh"
    assert tag in run(install,"--check") and not first.exists()
    try:
        run(install,manual,"--admin","custom","--manual",port,base,stdin=f"{first}\n{password}\n")
        assert call(base,"/health")[2]["version"]==tag[1:]
        assert call(base,"/api/auth/login","POST",dict(username="custom",password=password))[0]==200
        assert (first/"upgrade-online.sh").read_bytes()==upgrade.read_bytes()
        assert os.access(first/"scripts/upgrade.sh",os.X_OK)
        run(install,"--dir",first,ok=False)
    finally:
        if (first/"stop.sh").exists():
            run(first/"stop.sh")

    for launcher in ("new","saved"):
        folder = directory/("旧版 面板 "+launcher)
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        token = None
        def api(path,data=None,method=None,agent=None):
            code,_,body = call(base,path,method or ("GET" if data is None else "POST"),data,agent or token)
            assert code in (200,201), (path,code)
            return body
        def pid():
            return (folder/"data/panel.lock").read_text()
        try:
            run(old/"install.sh","--dir",folder,manual,"--manual",port,base,stdin=password+"\n")
            assert api("/health")["version"]==previous
            login = dict(username="admin",password=password)
            token = api("/api/auth/login",login)["token"]
            api("/api/system/labels",dict(brand="Test brand"),"PUT")
            policy = api("/api/system/security")["settings"]
            policy.update(captcha_after=4,ban_after=10,window_minutes=30)
            api("/api/system/security",policy,"PUT")
            api("/api/system/storage",dict(backup_keep=4,audit_days=45),"PUT")
            network = api("/api/networks",dict(name="Office",network_name="office",cidr="10.41.0.0/24"))["id"]
            machine = api("/api/machines",dict(name="Old node"))["id"]
            code = api("/api/machines/"+machine+"/install-link",{})["install_url"].split("token=")[1]
            agent = api("/agent/v1/pair",dict(pairing_code=code,agent_version=previous))["agent_token"]
            iid = api("/api/networks/"+network+"/instances",dict(machine_id=machine))["id"]
            path = "/api/instances/"+iid+"/config"
            toml = api(path)["toml"]
            before_mapping=None
            if previous=='1.2.0':
                api('/agent/v1/heartbeat',dict(agent_version=previous,mapping_v1=True,mapping=dict(interfaces=[],rules=[])),agent=agent)
                rule=dict(iid=iid,name='Preserve rule',kind='external',target='service.example.com',dest=443,port=8888,enabled=False)
                before_mapping=api('/api/mappings',dict(op='save',machine_id=machine,revision=0,rules=[rule]))['ids'][0]
                api('/api/users',dict(username='observer',role='viewer',password=password))
            old_pid = pid()
            config = (folder/"data/config.env").read_bytes()
            assert tag in run(upgrade,"--check","--dir",folder)
            bad = release(out, tag, ext)
            bad["assets"][0]["digest"]="sha256:"+"0"*64
            meta.write_text(json.dumps(bad))
            assert "SHA-256" in run(upgrade,"--dir",folder,ok=False)
            assert pid()==old_pid and api("/health")["version"]==previous
            meta.write_text(json.dumps(good))
            script = upgrade if launcher=="new" else folder/"upgrade-online.sh"
            assert "/health" in run(script,stdin=f"{folder}\n")
            assert pid()!=old_pid and api("/health")["version"]==tag[1:]
            security = api("/api/system/security")["settings"]
            storage = api("/api/system/storage")["settings"]
            assert all(security[k]==v for k,v in policy.items())
            assert security["captcha_mode"]=="auto" and security["captcha_provider"]=="local"
            assert (storage["backup_keep"],storage["audit_days"],storage["quality_hours"],storage["peer_days"])==(4,45,24,0)
            assert api("/api/me")["role"]=="owner"  # Original session is still valid.
            legacy=api("/agent/v1/heartbeat",dict(agent_version=previous),agent=agent)
            assert legacy["status"]=="ok" and "mapping" not in legacy
            assert storage["map_days"]==7 and storage["map_rows"]==20000
            assert b"mappingPage" in api("/static/portmap.js")
            rules=api("/api/mappings")["rules"]
            if before_mapping:
                assert rules[0]['id']==before_mapping and not rules[0]['enabled']
                assert any(u['role']=='viewer' and u['email']=='observer' for u in api('/api/users'))
            else:assert not rules
            assert b'dgPage' in api('/static/diagnostics.js')
            assert api('/api/diagnostics?view=node&a='+iid)['series']==[]
            assert storage['path_days']==7 and storage['event_days']==30
            heartbeat=dict(agent_version=tag[1:],mapping_v1=True,mapping=dict(interfaces=[],rules=[]))
            assert not api("/agent/v1/heartbeat",heartbeat,agent=agent)["mapping"]["enabled"]
            assert not api("/api/mappings")["nodes"][machine]["settings"]["public"]
            assert api("/api/auth/login",login)["token"]
            assert api("/api/setup-status")["labels"]["brand"]=="Test brand"
            assert api("/api/machines")[0]["id"]==machine and api("/api/networks")[0]["id"]==network
            assert api(path)["toml"]==toml and api("/api/quality")["nodes"][iid]["virtual_ipv4"]=="10.41.0.1/24"
            assert (folder/"data/config.env").read_bytes()==config
            assert api("/api/system/access")["autostart"] is False
            assert (folder/"upgrade-online.sh").read_bytes()==upgrade.read_bytes()
            assert b"qualityPage" in api("/static/operations.js") and api("/static/qr.js")
            latest_pid = pid()
            assert "跳过升级" in run(upgrade,"--dir",folder) and pid()==latest_pid
            backups = list((folder/"data/backups").glob("*.db"))
            assert backups
            for file in [folder/"data/data.db",*backups]:
                with sqlite3.connect(file.resolve().as_uri()+"?mode=ro",uri=True) as db:
                    assert db.execute("PRAGMA integrity_check").fetchone()==("ok",)
                    assert not db.execute("PRAGMA foreign_key_check").fetchall()
                db.close()
            api("/api/system/security",dict(captcha_mode="always",ttl=3),"PUT")
            run(folder/"stop.sh")
            run(folder/"start.sh")
            assert api("/api/system/security")["ttl"]==3
            assert api("/api/auth/challenge")["captcha"]["image"].startswith("data:image/png;")
            api("/api/system/security",dict(captcha_mode="off"),"PUT")
            assert api("/api/auth/challenge")["captcha"] is None
            assert api("/api/auth/login",login)["token"]
            print(f"{ext} {launcher}: v{previous} -> {tag} PASSED (HTTP, session, paired agent, settings, config, IP, SQLite, backup, bad digest, same version)")
        finally:
            if (folder/"stop.sh").exists():
                run(folder/"stop.sh")


if __name__=="__main__":
    old = Path(sys.argv[1]).resolve()
    out = Path(sys.argv[2]).resolve() if len(sys.argv)>2 else ROOT/"dist/release"
    files = {line.partition("  ")[2] for line in (out/"SHA256SUMS").read_text().splitlines()}
    tag = (ROOT/"VERSION").read_text().splitlines()[0].split()[-1]
    for ext in (".zip",".tar.gz"):
        if f"easytier-panel-{tag}{ext}" not in files:
            assert ext==".tar.gz"
            continue
        with tempfile.TemporaryDirectory() as temp:
            exercise(old,out,Path(temp).resolve(),ext)
