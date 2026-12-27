"""Real Agent, local TLS certificate, proxy interruption and HTTP recovery."""
import os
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

class Gateway(socketserver.BaseRequestHandler):
    def handle(self):
        with tls.wrap_socket(self.request,server_side=True) as client:
            client.settimeout(5)
            initial=b''
            while b'\r\n\r\n' not in initial:
                chunk=client.recv(8192)
                if not chunk:return
                initial+=chunk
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
                    '-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1',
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
        proc=subprocess.Popen([sys.executable,'-I','-B','-u',AGENT],env=dict(os.environ,SSL_CERT_FILE=str(cert),ET_PANEL_URL=url,
            ET_PANEL_PAIRING_CODE=code,ET_AGENT_CONFIG_DIR=str(d/'cfg'),ET_AGENT_STATE_DIR=str(d/'state')))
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
    finally:
        if proc:proc.terminate();proc.wait(timeout=15)
        gateway.shutdown()
        server.terminate();server.wait(timeout=10)
