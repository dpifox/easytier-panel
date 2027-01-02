"""Retention boundaries against the panel API, real SQLite and temporary files."""
import http.server
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from contextlib import closing
from smoke_test import ROOT, call

def exercise(base, s):
    token = None
    def req(path, data=None, method=None, status=None):
        code, _, result = call(base, "/api/"+path, method or ("GET" if data is None else "POST"),data,token)
        assert (code==status if status else code < 300), (path,code,result)
        return result
    token = req("bootstrap",dict(username="owner",password=secrets.token_hex(18)))["token"]
    mid = req("machines",dict(name="retention"))["id"]
    nid = req("networks",dict(name="test",network_name="test",cidr="10.20.0.0/24"))["id"]
    iid = req("networks/"+nid+"/instances",dict(machine_id=mid,instance_name="test"))["id"]
    route = "system/storage"
    legacy = req(route)
    assert legacy["settings"]["quality_hours"]==24 and legacy["settings"]["peer_days"]==0
    assert legacy["settings"]["map_days"]==7 and legacy["settings"]["map_rows"]==20000
    for key, value in dict(map_days=0,map_rows=99,quality_hours=25,peer_days=-1,panel_log_mb=0,revisions=False).items():
        req(route,{key:value},"PUT",400)
    cfg = dict(auto=False,quality_hours=1,peer_days=1,panel_log_mb=1,backup_keep=1,
               package_keep=1,revisions=1,command_days=1)
    saved = req(route,cfg,"PUT")["settings"]
    assert saved == {**legacy["settings"],**cfg}
    assert req(route,dict(interval_minutes=5),"PUT")["settings"]==saved
    past, now, stamp = "2000-01-01T00:00:00+00:00", s.utcnow(), int(time.time())
    with closing(s.db_connect()) as db, db:
        tid,uid = db.execute("SELECT id,created_by FROM teams").fetchone()
        db.execute("DELETE FROM peer_snapshots")
        db.execute("DELETE FROM link_history")
        db.execute("DELETE FROM agent_commands")
        db.execute("DELETE FROM configs")
        for i, when in enumerate([past, now]):
            db.execute("INSERT INTO peer_snapshots(instance_id,peer_id,observed_at) VALUES(?,?,?)",(iid,str(i),when))
            db.execute("INSERT INTO link_history VALUES(?,?,1,2)",(nid,stamp if i else stamp-4000))
            db.execute("INSERT INTO configs VALUES(?,?,?,?,?,?)",(str(i),iid,i+1,'hostname="sample"',uid,when))
            db.execute("""INSERT INTO agent_commands(id,team_id,machine_id,command_type,status,created_at,completed_at)
                VALUES(?,?,?,'status',?,?,?)""",(str(i),tid,mid,"pending" if i else "succeeded",now,None if i else past))
            name = str(i)+".tar.gz"
            (s.PACKAGE_DIR/name).write_bytes(b"data")
            db.execute("""INSERT INTO agent_packages(id,team_id,version,target,file_name,storage_name,sha256,size_bytes,uploaded_by,created_at)
                         VALUES(?,?,?,?,?,?,?,4,?,?)""",(str(i),tid,str(i),"linux",name,name,str(i)*64,uid,when))
        db.execute("UPDATE node_instances SET config_version=1 WHERE id=?",(iid,))
        db.execute("INSERT INTO login_guard VALUES('192.0.2.4','[]',?,?)",(stamp+1000,stamp+1000))
    active, pinned, stale, undated = (c*64 for c in "abcd")
    cache = s.RUNTIME.directory
    cache.mkdir(parents=True,exist_ok=True)
    for name in [active,pinned,stale,undated]:
        (cache/(name+".tar.gz")).write_bytes(b"archive")
    s.RUNTIME.state_path.write_text(json.dumps(dict(active={"stable":{"linux":active}},entries={
        active:dict(retired_at=0),pinned:dict(retired_at=stamp-5),stale:dict(retired_at=stamp-7200),undated:{}})))
    for name in ["data-20270101-000000.db","data-20270101-000000-000001.db","personal.db"]:
        (s.BACKUP_DIR/name).write_bytes(b"fixture")
    s.cleanup_storage()
    before=req(route)
    assert before["row_counts"]["peer_snapshots"]==before["backup_count"]==2
    assert before["last"]==legacy["last"] and before["package_bytes"]==8
    with closing(s.db_connect()) as db, db:
        db.execute("INSERT INTO login_guard VALUES('192.0.2.5','[]',0,0)")
        assert s.quality.snapshot(db,tid)["history_hours"]==1
    result = req(route+"/cleanup",{})
    after = req(route)
    assert after["settings"]==saved and after["last"]==result and result["trigger"]=="manual"
    assert result["packages"]==2 and result["managed"]==result["uploaded"]==result["backups"]==1
    assert result["rows"]==sum(result["by_type"].values())
    for key in ["peers","quality","command","configs","login"]:
        assert result["by_type"][key]==1, result
    assert after["package_bytes"]==4 and after["backup_count"]==1
    assert (s.BACKUP_DIR/"data-20270101-000000-000001.db").exists() and (s.BACKUP_DIR/"personal.db").exists()
    assert (s.PACKAGE_DIR/"1.tar.gz").exists()
    assert not (cache/(stale+".tar.gz")).exists()
    assert all((cache/(name+".tar.gz")).exists() for name in (active,pinned,undated))
    assert after["row_counts"]["active_commands"]==1 and after["row_counts"]["commands"]==0
    with closing(s.db_connect()) as db, db:
        assert db.execute("SELECT version FROM configs").fetchone()[0]==1
        assert db.execute("SELECT ip FROM login_guard").fetchone()[0]=="192.0.2.4"
        assert db.execute("SELECT peer_id FROM peer_snapshots").fetchone()[0]=="1"
        assert db.execute("SELECT bucket FROM link_history").fetchone()[0]==stamp
        db.execute("UPDATE peer_snapshots SET observed_at=?",(past,))
        db.execute("DELETE FROM schema_meta WHERE key='last_cleanup'")
    req(route,dict(auto=True,peer_days=0),"PUT")
    s.cleanup_storage()
    auto = req(route)
    assert auto["last"]["trigger"]=="auto" and auto["row_counts"]["peer_snapshots"]==1
    folder=s.DB_PATH.parent
    log = folder/"panel.log"
    log.write_bytes(b"L"*(s.policy.MIB+1))
    s.policy.rotate_log(folder,legacy["settings"])
    assert log.stat().st_size>s.policy.MIB
    s.policy.rotate_log(folder,saved)
    assert log.stat().st_size==0 and (folder/"panel.log.1").stat().st_size==s.policy.MIB+1
    with closing(s.db_connect()) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
    print("STORAGE: AUTO/OFF/MANUAL, LOG ROTATION, BACKUPS, PACKAGES, PEERS, QUALITY, ACTIVE CONFIG AND JOBS PASSED")

if __name__=="__main__":
    sys.path.insert(0,str(ROOT/"app"))
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATABASE_PATH=tmp+"/db",BACKUP_DIR=tmp+"/backup",AGENT_PACKAGES_DIR=tmp+"/pkg",
                          ET_CONFIG=tmp+"/config.env",JWT_SECRET=secrets.token_hex(40),ET_NATIVE="0")
        import server as s
        s.init_db()
        with http.server.ThreadingHTTPServer(("127.0.0.1",0),s.Handler) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                exercise("http://127.0.0.1:"+str(server.server_port),s)
            finally:
                server.shutdown()
