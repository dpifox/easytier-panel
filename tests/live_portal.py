"""Loopback end-to-end deploy of a no-TUN ACL/WireGuard instance. No system service."""
import os
import secrets
import sys
import subprocess
import tempfile
import time
from pathlib import Path
from smoke_test import call,free_port,SERVER,AGENT
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)
    port=free_port()
    url='http://127.0.0.1:'+str(port)
    env=dict(os.environ,BIND_ADDR='127.0.0.1:'+str(port),DATABASE_PATH=str(path/'data.db'),
        AGENT_PACKAGES_DIR=str(path/'packages'),BACKUP_DIR=str(path/'backups'),
        JWT_SECRET=secrets.token_hex(48),PUBLIC_BASE_URL=url)
    panel=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    token=None
    def req(route,payload=None,verb=None):
        code,_,data=call(url,'/api/'+route,verb or ('GET' if payload is None else 'POST'),payload,token)
        assert code in (200,201,202),(route,code,data.get('error'))
        return data
    proc=None
    try:
        for _ in range(60):
            try:
                if call(url,'/health')[0]==200:break
            except OSError:pass
            time.sleep(.1)
        token=req('bootstrap',dict(email='owner@example.test',display_name='Tester',team_name='Local',password='Temp-local-Password-2027'))['token']
        req('system/communication',dict(mode='auto',poll=2,heartbeat=5,traffic=5,topology=5,offline=45,retry=10),'PUT')
        n=req('networks',dict(name='Home',network_name='home',cidr='10.68.12.0/24'))['id']
        m=req('machines',dict(name='Linux'))['id']
        c=req('machines/'+m+'/install-link',{})['install_url'].split('token=')[1]
        path_net='networks/'+n
        path_ctl=path_net+'/control'
        i=req(path_net+'/instances',dict(machine_id=m))['id']
        path_cfg='instances/'+i+'/config'
        text='listeners=[]\nstun_servers=[]\nstun_servers_v6=[]\n'+req(path_cfg)['toml']+'\nno_tun=true\n'
        req(path_cfg,dict(toml=text),'PUT')
        def apply(kind,value):
            obj=dict(kind=kind,value=value,instance=i,revision=req(path_ctl)['revision'])
            assert len(req(path_ctl+'/preview',obj)['changes'])==1
            req(path_ctl+'/apply',obj)
        apply('acl',dict(enabled=True,default='allow',rules=[dict(enabled=True,proto='tcp',ports='80',src='10.68.12.2',dst='',action='deny')]))
        proc=subprocess.Popen([sys.executable,AGENT],env=dict(os.environ,
            ET_PANEL_URL=url,ET_PANEL_PAIRING_CODE=c,ET_AGENT_STATE_DIR=str(path/'state'),ET_AGENT_CONFIG_DIR=str(path/'config'),
            ET_EASYTIER_CORE_BIN=str(Path(sys.argv[1]).resolve()),ET_EASYTIER_CLI_BIN=str(Path(sys.argv[2]).resolve()),
            ET_AGENT_RPC_PORTAL='127.0.0.1:'+str(free_port()),ET_AGENT_POLL_INTERVAL='2'))
        def deployed():
            for _ in range(100):
                status=req(path_cfg)['deployment']
                if status and status['status']=='succeeded':return
                assert not status or status['status']!='failed',status
                assert proc.poll() is None
                time.sleep(.25)
            raise AssertionError('delivery timeout')
        deployed()
        apply('portal',dict(enabled=True,listen='127.0.0.1:'+str(free_port()),endpoint='vpn.example.com:11013',
             cidr='10.33.33.0/24',clients=[dict(name='temp',virtual_ip='10.33.33.1/24')]))
        deployed()
        cid=req(path_ctl+'/portal',dict(instance=i,client='temp'))['id']
        for _ in range(100):
            response=req(path_ctl+'/reply?id='+cid)
            if response['result']:break
            assert response['status']!='failed'
            time.sleep(.25)
        config=response['result']['config']
        assert 'PrivateKey' in config and '[Peer]' in config
        assert 'PrivateKey' not in str(req('machines/'+m+'/commands'))
        assert req(path_ctl+'/reply?id='+cid)['result'] is None
        print('END TO END: Agent, local ACL, Portal deploy and one-use CLI secret successfully verified.')
    finally:
        if proc:proc.terminate();proc.wait(timeout=20)
        panel.terminate();panel.wait(timeout=12)
