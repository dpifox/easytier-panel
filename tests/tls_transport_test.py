"""Real Agent, local TLS certificate, proxy interruption and HTTP recovery."""
import os
import json
import secrets
import select
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from smoke_test import call, free_port, AGENT, SERVER

blocked = threading.Event()
disconnected = threading.Event()
old_disabled = threading.Event()
new_requests = []
old_attempts = []

class Gateway(socketserver.BaseRequestHandler):
    def handle(self):
        with tls.wrap_socket(self.request,server_side=True) as client:
            client.settimeout(5)
            initial=b''
            while b'\r\n\r\n' not in initial:
                chunk=client.recv(8192)
                if not chunk:return
                initial+=chunk
            if b'host: localhost:' in initial.lower():
                new_requests.append(initial.split(b'\r\n',1)[0])
                if b'/check ' in new_requests[-1]:
                    assert b'authorization:' not in initial.lower()
            elif old_disabled.is_set():
                old_attempts.append(initial.split(b'\r\n',1)[0])
                return
            ws=initial.startswith(b'GET /agent/v1/ws ')
            if ws and blocked.is_set():
                client.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
                return
            with socket.create_connection(('127.0.0.1',port),timeout=5) as upstream:
                upstream.sendall(initial)
                while True:
                    if ws and blocked.is_set():
                        disconnected.set()
                        return
                    ready=select.select([upstream,client],[],[],.2)[0]
                    for stream in ready:
                        block=stream.recv(65536)
                        if not block:return
                        (client if stream==upstream else upstream).sendall(block)

def wait(predicate,seconds=25):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            if predicate():return
        except OSError:pass
        time.sleep(.15)
    raise AssertionError('TLS transport timeout')

with tempfile.TemporaryDirectory() as folder, socketserver.ThreadingTCPServer(('127.0.0.1',0),Gateway) as gateway:
    d=Path(folder)
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    cert=d/'cert.pem'
    subprocess.run(['openssl','req','-new','-x509','-newkey','rsa:2048','-days','1','-nodes',
                    '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1,DNS:localhost',
                    '-keyout',d/'key.pem','-out',cert],check=True,stderr=subprocess.PIPE)
    tls.load_cert_chain(cert,d/'key.pem')
    port=free_port()
    panel=f'http://127.0.0.1:{port}'
    url='https://127.0.0.1:'+str(gateway.server_address[1])
    env=dict(os.environ,DATABASE_PATH=str(d/'db'),JWT_SECRET=secrets.token_hex(32),PUBLIC_BASE_URL=url,
             AGENT_PACKAGES_DIR=str(d/'packages'),BACKUP_DIR=str(d/'backups'),BIND_ADDR=panel[7:])
    server=subprocess.Popen([sys.executable,'-u',SERVER],env=env,stdout=subprocess.DEVNULL)
    threading.Thread(target=gateway.serve_forever,daemon=True).start()
    proc=None
    try:
        wait(lambda:call(panel,'/health')[0]==200)
        token=call(panel,'/api/bootstrap','POST',dict(email='tls@example.test',password='temporary-test-user',team_name='t'))[2]['token']
        def api(path,body=None,method=None):
            status,_,result=call(panel,'/api/'+path,method or ('POST' if body is not None else 'GET'),body,token)
            assert status<300,(status,result)
            return result
        api('system/communication',dict(api('system/communication'),heartbeat=5,poll=3,retry=10),'PUT')
        mid=api('machines',dict(name='TLS'))['id']
        path='machines/'+mid
        code=api(path+'/install-link',{})['install_url'].split('token=')[1]
        updates=d/'updates'
        updates.mkdir()
        # An optional path exercises the real v1.0.2 bootstrap and staging code.
        bootstrap=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else AGENT
        binaries={}
        for name in ("core","cli"):
            binary=d/("easytier-"+name)
            binary.write_text("#!/bin/sh\necho easytier-"+name+" 2.6.4-8428a89d\n")
            binary.chmod(0o700)
            binaries["ET_EASYTIER_"+name.upper()+"_BIN"]=str(binary)
        def start():
            return subprocess.Popen([sys.executable,'-I','-B','-u',bootstrap],env=dict(os.environ,SSL_CERT_FILE=str(cert),
                ET_PANEL_URL=url,ET_PANEL_PAIRING_CODE=code,ET_AGENT_CONFIG_DIR=str(d/'cfg'),ET_AGENT_STATE_DIR=str(d/'state'),
                ET_AGENT_UPDATE_DIR=str(updates),**binaries))
        proc=start()
        def mode():return api('machines')[0]['transport']
        wait(lambda:mode()=='ws')
        blocked.set()
        assert disconnected.wait(4)
        wait(lambda:mode()=='http')
        api(path+'/actions',dict(action='stop_core'))
        wait(lambda:api(path+'/commands')[0]['status']=='succeeded')
        blocked.clear()
        wait(lambda:mode()=='ws')
        assert len(api(path+'/commands'))==1
        print('WSS DISCONNECT, HTTPS POLL, RESULT AND AUTOMATIC WSS RECONNECT PASSED')
        token_file=d/'state/agent.token'
        identity=token_file.read_bytes()
        def status(cid):
            return next(r['status'] for r in api(path+'/commands') if r['id']==cid)
        def current():return json.loads((updates/'current.json').read_bytes())
        def request(force=False):
            return api(path+'/actions',dict(action='upgrade_agent',force=force))['command_id']
        new=url.replace('127.0.0.1','localhost')
        settings=api('system/access')
        # Change the setting while the task is still queued.
        proc.terminate()
        proc.wait(timeout=15)
        cid=request()
        api('system/access',dict(settings,url=new),'PUT')
        api('system/communication',dict(api('system/communication'),poll=4),'PUT')
        proc=start()
        assert proc.wait(timeout=25)==0
        proc=start()
        wait(lambda:status(cid)=='succeeded')
        assert current()['settings']['ET_PANEL_URL']==new and current()['settings']['communication']['poll']==4
        assert current()['easytier']=='unchanged' and not list(updates.glob('runtime-*'))
        assert api('machines')[0]['agent_url']==new
        assert any(b'/check ' in r for r in new_requests) and any(b'/ws ' in r for r in new_requests)
        proc.terminate()
        proc.wait(timeout=10)
        old_disabled.set()
        new_requests.clear()
        proc=start()
        wait(lambda:any(b'/ws ' in r for r in new_requests))
        assert not old_attempts
        # A failed migration must leave both the current slot and address in place.
        api('system/access',dict(settings,url='https://127.0.0.1:'+str(free_port())),'PUT')
        bad=request()
        wait(lambda:status(bad)=='failed')
        assert current()['id']==cid and not (updates/'pending.json').exists()
        api('system/access',dict(settings,url=new),'PUT')
        forced=request(True)
        assert proc.wait(timeout=35)==0
        proc=start()
        wait(lambda:status(forced)=='succeeded',35)
        assert current()['easytier']=='forced'
        runtime=updates/current()['runtime']
        assert (runtime/'easytier-core').stat().st_size>100000
        assert (runtime/'easytier-cli').stat().st_size>100000
        previous={p:p.stat().st_ino for p in runtime.iterdir()}
        keep=request()
        assert proc.wait(timeout=35)==0
        proc=start()
        wait(lambda:status(keep)=='succeeded',35)
        assert current()['easytier']=='unchanged' and updates/current()['runtime']==runtime
        assert all(p.stat().st_ino==inode for p,inode in previous.items())
        assert not old_attempts and token_file.read_bytes()==identity
        assert len([r for r in new_requests if b'linux-gnu' in r])==1
        print('TLS MIGRATION, PERSISTENCE, UNREACHABLE TARGET, SAME-VERSION FORCE AND REUSE PASSED')
    finally:
        if proc:proc.terminate();proc.wait(timeout=15)
        gateway.shutdown()
        server.terminate();server.wait(timeout=10)
