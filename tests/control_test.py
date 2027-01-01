"""Local HTTP regression tests. ET_TEST_CORE + ET_TEST_CLI enable a live no-TUN test.
ET_TEST_BROWSER=1 adds a Chromium run using locally installed Node Playwright.
"""
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from unittest.mock import patch
from pathlib import Path
from smoke_test import ROOT,SERVER,call,free_port
sys.path.insert(0,str(ROOT/'app'))
import control
import quality

def modern_cli_fixture(folder):
    """Exercise the 2.7 JSON shape without requiring a second Core installation."""
    sys.path.insert(0,str(ROOT/'agent'))
    import agent
    path=folder/'sample.toml'
    path.write_text('instance_name="sample"\n[vpn_portal_config]\nenabled=true\n')
    data=dict(clients=[dict(name='phone',virtual_ip='10.17.0.8/24',state=3,client_config='phone-only'),
                       dict(name='laptop',virtual_ip='10.17.0.9/24',state=1,client_config='laptop-only')])
    payload=dict(instance_id='sample',expires=int(time.time())+60)
    with patch.object(agent,'config_files',return_value=[path]), patch.object(agent,'resolve_binary',return_value='cli'), \
         patch.object(agent.subprocess,'run',return_value=subprocess.CompletedProcess([],0,json.dumps(data))):
        status=agent.read_portal(payload)
        assert status['config']=='' and status['states']=={'phone':3,'laptop':1}
        conf=agent.read_portal(dict(payload,client='phone'))
        assert conf['ip']=='10.17.0.8/24' and conf['config']=='phone-only' and 'laptop-only' not in str(conf)
    with patch.object(control.time,'monotonic',return_value=100):
        control.replies(('owner','task'),conf)
    with patch.object(control.time,'monotonic',return_value=191):
        control.replies()
        assert not control._replies
    print('PORTAL 2.7 JSON FIXTURE + EXPIRED EXPORT CLEANUP PASSED')

def live(core,cli,text,folder,instance):
    sys.path.insert(0,str(ROOT/'agent'))
    import agent
    agent.CLI_BIN=Path(cli).resolve()
    agent.CORE_BIN=Path(core).resolve()
    agent.CONFIG_DIR=folder/'configs'
    agent.STATE_DIR=folder/'local'
    agent.CONFIG_DIR.mkdir()
    agent.STATE_DIR.mkdir()
    agent.RPC_PORTAL=f'127.0.0.1:{free_port()}'
    data=tomllib.loads(text)
    data['flags']['no_tun']=True
    data.update(listeners=[],stun_servers=[],stun_servers_v6=[])
    data.pop('peer',None)
    path=agent.CONFIG_DIR/(instance+'.toml')
    path.write_text(control.rewrite(text,data))
    agent.validate_with_core(path)
    proc=None
    try:
        proc=agent.start_core(None)
        assert agent.collect_instances(True)[0]['telemetry_status']=='ok'
        cmd=[str(agent.CLI_BIN),'-p',agent.RPC_PORTAL,'-n',data['instance_name'],'-o','json','acl']
        res=json.loads(subprocess.check_output(cmd))
        assert res['rules'][0]['rule']['ports']==['80','400-420'],res
        portal=agent.read_portal(dict(instance_id=instance,client='handset',expires=time.time()+20))
        assert '[Interface]' in portal['config'] and 'PrivateKey' in portal['config']
        print('LIVE CORE / CLI: ACL loaded + WireGuard client export passed')
    finally:
        agent.stop_core(proc)

def suite(base,folder):
    owner=None
    def req(path,data=None,status=200,auth=None,method=None):
        code,_,r=call(base,path,method or ('POST' if data is not None else 'GET'),data,auth or owner)
        assert code==status,(path,code,r if code>=400 else 'unexpected response')
        return r
    owner=req('/api/bootstrap',dict(email='owner@example.test',display_name='Administrator',
        password='Example-Test-Password-2027',team_name='Test Lab'),201)['token']
    nid=req('/api/networks',dict(name='工作室',network_name='studio',cidr='10.17.0.0/24'),201)['id']
    url='/api/networks/'+nid
    endpoint=url+'/control'
    def change(kind,value,iid='',commit=True,**kwargs):
        spec=dict(kind=kind,value=value,instance=iid,revision=req(endpoint)['revision'],**kwargs)
        preview=req(endpoint+'/preview',spec)
        assert not preview['applied'] and req(endpoint)['revision']==spec['revision']
        if not commit:return spec
        saved=req(endpoint+'/apply',spec)
        assert saved['applied'] and len(saved['changes'])==len(preview['changes'])
        return saved
    def config(iid):
        return req('/api/instances/'+iid+'/config')
    mids=[];ids=[];agents=[]
    for name in ['北京','上海','香港','日本','广州']:
        mid=req('/api/machines',dict(name=name),201)['id']
        mids.append(mid)
        link=req('/api/machines/'+mid+'/install-link',{})['install_url']
        agent=req('/agent/v1/pair',dict(pairing_code=link.split('token=')[1],hostname='node-'+str(len(mids)),os='linux',agent_version='1.1.0'))['agent_token']
        agents.append(agent)
    for mid in mids[:3]:
        ids.append(req(url+'/instances',dict(machine_id=mid),201)['id'])
    def beat(j,v='2.6.4'):
        peers=[]
        for k in range(3):
            if k==j:continue
            direct=2 not in (j,k)
            peers.append(dict(peer_id=str(k+10),ipv4=f'10.17.0.{k+1}',hostname='node-'+str(k),nat_type='FullCone',
                mode='p2p' if direct else 'relay',tunnel_type='udp' if direct else None,
                next_hop_peer_id=str(k+10) if direct else str(13-j-k),loss_rate=.007 if direct else None,
                latency_ms=18+j if direct else (220 if 0 in (j,k) else 85),rx_bytes=1024,tx_bytes=2048))
        req('/agent/v1/heartbeat',dict(hostname='node-'+str(j),os='Linux',agent_version='1.1.0' if j!=1 else '1.0.7',
             core_running=True,core_version=v,cli_version=v,instances=[
             dict(instance_id=ids[j],instance_name='studio',node_peer_id=str(j+10),state='running',
                  telemetry_status='ok',rx_bytes=1000,tx_bytes=2000,peers=peers)] if j<len(ids) else []),auth=agents[j])
    for j in range(5):beat(j)
    q=req('/api/quality')
    assert len(q['pairs'])==3 and sum(x['mode']=='p2p' for x in q['pairs'])==1
    assert all(p['disabled'] for p in q['pairs']) and 'toml' not in str(q)
    with sqlite3.connect(folder/'data.db') as db:
        db.row_factory=sqlite3.Row
        quality.sample(db)
    assert req('/api/quality')['history'][0]['direct']==1
    i=ids[0]
    individual=endpoint+'?instance='+i
    change('profile',dict(mtu=1360,disable_p2p=False,disable_ipv6=True,peer=['udp://127.0.0.1:20000']))
    stale=change('profile',dict(mtu=1400),commit=False)
    change('overrides',dict(mtu=1250,disable_ipv6=None),i)
    req(endpoint+'/apply',stale,409)
    change('profile',dict(mtu=1310,disable_p2p=False,disable_ipv6=True))
    for j,x in enumerate(ids):
        f=tomllib.loads(config(x)['toml'])['flags']
        assert f['mtu']==(1250 if j==0 else 1310) and ('disable_ipv6' in f)==(j!=0)
    change('overrides',{},i)
    assert tomllib.loads(config(i)['toml'])['flags']['mtu']==1310
    acl=dict(enabled=True,default='allow',rules=[dict(name='仅允许内网',src='10.17.0.2',dst='10.17.0.1',
        action='allow',proto='tcp',enabled=True,ports='80,400-420')])
    change('acl',acl)
    req(endpoint+'/preview',dict(kind='acl',revision=req(endpoint)['revision'],
        value=dict(acl,rules=[dict(acl['rules'][0],ports='99999')])),400)
    old=req(endpoint+'/secret')['secret']
    spec=change('rotate',None,commit=False)
    assert old not in json.dumps(req(endpoint+'/preview',spec))
    req(endpoint+'/apply',spec)
    assert old!=req(endpoint+'/secret')['secret']
    assert all(old not in config(x)['toml'] for x in ids)
    text=config(i)['toml']
    data=tomllib.loads(text)
    del data['acl']
    req('/api/instances/'+i+'/config',dict(toml=control.rewrite(text,data)),400,method='PUT')
    previous=config(i)['version']
    change('edit',text+'\n[custom]\na=[1,2]\n',i,base_version=previous)
    change('restore',previous,i)
    assert 'custom' not in tomllib.loads(config(i)['toml'])
    form=dict(enabled=True,listen='127.0.0.1:'+str(free_port()),cidr='10.98.0.0/24',endpoint='vpn.example.com:11013',
         clients=[dict(name='handset',virtual_ip='10.98.0.1/24')])
    change('portal',form,i)
    assert req(individual)['portal']['clients'][0]['name']=='handset'
    if os.getenv('ET_TEST_CORE'):
        live(os.environ['ET_TEST_CORE'],os.environ['ET_TEST_CLI'],config(i)['toml'],folder,i)
    agent=agents[0]
    task=req(endpoint+'/portal',dict(instance=i,client='handset'),202)['id']
    for _ in range(12):
        c=req('/agent/v1/commands/next',auth=agent)['command']
        if not c:raise AssertionError('portal command missing')
        req('/agent/v1/commands/'+c['id']+'/result',dict(status='succeeded',result={'config':'TEST-PRIVATE-KEY'} if c['id']==task else {}),auth=agent)
        if c['id']==task:break
    assert req(endpoint+'/reply?id='+task)['result']['config']=='TEST-PRIVATE-KEY'
    assert req(endpoint+'/reply?id='+task)['result'] is None
    assert 'TEST-PRIVATE-KEY' not in str(req('/api/machines/'+mids[0]+'/commands'))
    beat(2,'2.7.1')
    modern=dict(form,clients=[dict(name='laptop',virtual_ip='10.17.0.4/24')])
    change('portal',modern,ids[2])
    new=tomllib.loads(config(ids[2])['toml'])['vpn_portal_config']
    assert new['clients'][0]['name']=='laptop' and 'client_cidr' not in new and new.get('wireguard_private_key')
    req(url+'/instances',dict(machine_id=mids[3],virtual_ipv4='10.17.0.4'),400)
    req('/api/users',dict(email='readonly@test.test',display_name='Viewer',password='Example-Viewer-2027',role='viewer'),201)
    viewer=req('/api/auth/login',dict(email='readonly@test.test',password='Example-Viewer-2027'))['token']
    for address in [endpoint,endpoint+'/secret','/api/instances/'+i+'/config']:
        req(address,status=403,auth=viewer)
    if os.getenv('ET_TEST_BROWSER'):
        subprocess.run(['node',ROOT/'tests/control_browser.js'],env=dict(os.environ,
            TEST_BASE=base,TEST_TOKEN=owner,TEST_NET=nid,TEST_INSTANCE=i,TEST_MACHINE=mids[0]),check=True)
    else:
        subprocess.run(['node',ROOT/'tests/operations_test.js'],env=dict(os.environ,
            TEST_BASE=base,TEST_TOKEN=owner,TEST_NET=nid,TEST_INSTANCE=i,TEST_MACHINE=mids[0]),check=True)
    added=[x for x in req(url+'/instances') if x['id'] not in ids]
    assert len(added)==2 and all('acl' in tomllib.loads(config(x['id'])['toml']) for x in added)
    print('NETWORK CONTROL HTTP TESTS PASSED')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        modern_cli_fixture(folder)
        port=free_port()
        base=f'http://127.0.0.1:{port}'
        env=dict(os.environ,BIND_ADDR='127.0.0.1:'+str(port),DATABASE_PATH=str(folder/'data.db'),
            AGENT_PACKAGES_DIR=str(folder/'packages'),BACKUP_DIR=str(folder/'backups'),
            JWT_SECRET=secrets.token_hex(48),PUBLIC_BASE_URL=base)
        p=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                try:
                    if call(base,'/health')[0]==200:break
                except OSError:pass
                time.sleep(.1)
            suite(base,folder)
        finally:
            p.terminate()
            p.wait(timeout=10)
