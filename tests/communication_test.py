"""Live local WebSocket, settings, fallback, revoked credentials and two-phase removal."""
import json,os,sys,subprocess,tempfile,time,secrets,sqlite3
from pathlib import Path
from smoke_test import SERVER,AGENT,call,free_port
sys.path.insert(0,str(AGENT.parent))
import agent
import windows
import hashlib, io, zipfile, re, base64
from unittest.mock import patch

def windows_bundle(base,code,mid):
    status,_,script=call(base,'/install.ps1?token='+code)
    assert status==200
    payload=re.search(rb"\$payload = '([a-zA-Z0-9+/=]+)'",script)[1]
    code_str=re.search(rb'\$bootstrap = "([^"]+)"',script)[1]
    env={'__name__':'windows_installer_test'}
    with patch('sys.stdin',io.TextIOWrapper(io.BytesIO(payload+b'\r\n'))):
        exec(compile(code_str,'bootstrap','exec'),env)
    data=env['bundle']
    assert data['base']==base and data['id']==mid and data['code']==code
    assert set(data['files'])=={'agent.py','windows.py','ws.zip'}
    for k,v in data['files'].items():
        assert base64.b64decode(v)==(AGENT.parent/k).read_bytes()
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as zf:
        for name in (*windows.EXES,'wintun.dll','README.md'):
            zf.writestr('folder/'+name,b'test')
    raw=buf.getvalue()
    assert set(windows.extract_release(raw,hashlib.sha256(raw).hexdigest()))==windows.EXES|{'wintun.dll'}
    try:windows.extract_release(raw,'0'*64)
    except ValueError:pass
    else:raise AssertionError('unsigned release accepted')
    print('Generated Windows payload and release validation OK')

def refused_upgrade(base,token):
    from http.server import HTTPServer,BaseHTTPRequestHandler
    import threading
    seen=[]
    class Reject(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append(self.path)
            if self.path=='/agent/v1/ws':
                self.send_error(403)
                return
            assert self.path=='/agent/v1/commands/next'
            status,_,body=call(base,self.path,token=token,headers={'X-ETCC-Claim':self.headers['X-ETCC-Claim']})
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())
    with HTTPServer(('127.0.0.1',0),Reject) as http:
        thread=threading.Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            c=agent.Channel(token)
            with patch.object(agent,'SERVER_URL','http://127.0.0.1:'+str(http.server_port)):
                c.connect()
                assert c.ws is None and c.retry>time.monotonic()
                assert c.request('GET','/agent/v1/commands/next')=={'command':None}
                assert seen==['/agent/v1/ws','/agent/v1/commands/next']
            with patch.object(agent,'SERVER_URL',base):
                c.retry=0
                assert c.connect()
                assert c.request('GET','/agent/v1/commands/next')=={'command':None}
                c.disconnect()
        finally:http.shutdown();thread.join()
    print('HTTP fallback through blocking proxy and WS recovery OK')

with tempfile.TemporaryDirectory() as td:
    d=Path(td)
    base=f'http://127.0.0.1:{free_port()}'
    env=dict(os.environ,DATABASE_PATH=str(d/'db'),JWT_SECRET=secrets.token_hex(32),PUBLIC_BASE_URL=base,
             AGENT_PACKAGES_DIR=str(d/'packages'),BACKUP_DIR=str(d/'backups'),BIND_ADDR=base[7:])
    server=subprocess.Popen([sys.executable,'-u',SERVER],env=env,stdout=subprocess.DEVNULL)
    proc=None
    def wait(fn,timeout=12):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            try:
                if fn():return
            except OSError:pass
            time.sleep(.1)
        raise AssertionError('timeout')
    try:
        wait(lambda:call(base,'/health')[0]==200)
        owner=call(base,'/api/bootstrap','POST',dict(email='test@example.com',password='temporary-test-user',team_name='t'))[2]['token']
        def api(path,data=None,method=None,expected=None):
            status,_,body=call(base,'/api/'+path,method or ('GET' if data is None else 'POST'),data,owner)
            assert status==expected if expected else status<300,(path,status,body)
            return body
        cfg=api('system/communication')
        assert cfg['poll']==15 and cfg['heartbeat']==15
        api('system/communication',dict(cfg,poll=1),'PUT',400)
        cfg.update(heartbeat=5,poll=3,retry=10)
        api('system/communication',cfg,'PUT')
        mid=api('machines',dict(name='node'))['id']
        m='machines/'+mid
        code=api(m+'/install-link',{})['install_url'].split('token=')[1]
        windows_bundle(base,code,mid)
        proc=subprocess.Popen([sys.executable,'-I','-B','-u',AGENT],env=dict(os.environ,ET_PANEL_URL=base,
               ET_PANEL_PAIRING_CODE=code,ET_AGENT_CONFIG_DIR=str(d/'cfg'),ET_AGENT_STATE_DIR=str(d/'state')))
        def mode():return api('machines')[0]['transport']
        wait(lambda:mode()=='ws')
        time.sleep(1)
        before=time.monotonic()
        api(m+'/actions',dict(action='stop_core'))
        wait(lambda:api(m+'/commands')[0]['status']=='succeeded',5)
        print('Live WS push and result',round(time.monotonic()-before,2))
        api('system/communication',dict(cfg,mode='http'),'PUT')
        wait(lambda:mode()=='http')
        api(m+'/actions',dict(action='stop_core'))
        wait(lambda:api(m+'/commands')[0]['status']=='succeeded')
        api('system/communication',cfg,'PUT')
        wait(lambda:mode()=='ws',25)
        print('WS to HTTP and automatic return OK')
        api(m,dict(uninstall=True,confirm='node'),'DELETE',409)
        token=(d/'state/agent.token').read_text().strip()
        refused_upgrade(base,token)
        assert call(base,'/install.ps1?token='+code)[0]==401
        api(m,dict(uninstall=False,confirm='wrong'),'DELETE',400)
        api(m,dict(uninstall=False,confirm='node'),'DELETE')
        assert call(base,'/agent/v1/heartbeat','POST',{},token)[0]==401
        assert not api('machines') and (d/'state/agent.token').exists()
        for delete in [False,True]:
            mid=api('machines',dict(name='old'))['id']
            m='machines/'+mid
            code=api(m+'/install-link',{})['install_url'].split('token=')[1]
            token=call(base,'/agent/v1/pair','POST',dict(pairing_code=code))[2]['agent_token']
            call(base,'/agent/v1/heartbeat','POST',dict(can_retire=True,instances=[]),token)
            api(m if delete else m+'/uninstall',dict(uninstall=True,confirm='old'),'DELETE' if delete else 'POST',202)
            claim={'X-ETCC-Claim':secrets.token_hex(16)}
            def next_task():return call(base,'/agent/v1/commands/next',token=token,headers=claim)[2]['command']
            if not delete:
                for expired in ('pending','running'):
                    if expired=='running':assert next_task()['command_type']=='uninstall'
                    with sqlite3.connect(d/'db') as db:
                        db.execute("UPDATE agent_commands SET created_at=datetime('now','-2 days'),claimed_at=datetime('now','-1 hour') WHERE machine_id=?",(mid,))
                    assert next_task() is None, expired
                    assert not api('machines')[0]['retiring'], expired
                    api(m+'/uninstall',dict(uninstall=True,confirm='old'),'POST',202)
            cmd=next_task()
            assert next_task()==cmd and cmd['command_type']=='uninstall'
            def receipt(phase,key=cmd['payload']['ticket'],machine=mid):
                return call(base,'/agent/v1/retire','POST',dict(id=cmd['id'],ticket=key,phase=phase,machine_id=machine))[0]
            assert receipt('complete')==409 and receipt('authorize','a'*64)==403
            assert receipt('authorize',machine='wrong')==403
            if delete:
                sys.path.insert(0,str(AGENT.parents[1]/'scripts'))
                import node
                home=d/'node'
                state=home/'state'
                state.mkdir(parents=True)
                (home/'.etcc-agent').write_text(json.dumps(dict(machine=mid)))
                with patch.object(agent,'SERVER_URL',base),patch.object(agent,'INSTALL_URL',base),patch.object(agent,'STATE_DIR',state),patch.dict(os.environ,ET_REMOTE_REMOVE='1'):
                    agent.request_removal(cmd)
                from contextlib import nullcontext
                with patch.object(node,'main') as cleanup,patch.object(node,'node_home',return_value=nullcontext(home)),patch.object(os,'geteuid',return_value=0),patch.object(sys,'argv',[]):
                    node.remote(base)
                    cleanup.assert_called_once()
                    assert not (state/'retire.request').exists()
            else:
                assert receipt('authorize')==200 and receipt('authorize')==409
                assert receipt('complete')==200
            assert call(base,'/agent/v1/commands/next',token=token)[0]==401
            assert bool(api('machines'))!=delete
            if not delete:api(m,dict(uninstall=False,confirm='old'),'DELETE')
        with sqlite3.connect(d/'db') as db:
            assert not db.execute('PRAGMA foreign_key_check').fetchall()
            assert not db.execute('SELECT * FROM agent_commands').fetchall()
        print('DELETION, RECEIPTS AND REVOCATION PASSED')
    finally:
        if proc:proc.terminate();proc.wait(timeout=20)
        server.terminate();server.wait(timeout=8)
