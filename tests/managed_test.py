"""Exercise the installed settings, managed networks and actual HTTP listener switch."""
from pathlib import Path
import sys,os,subprocess,tempfile,time,sqlite3,concurrent.futures,tomllib
from smoke_test import ROOT,SERVER,call,free_port

with tempfile.TemporaryDirectory() as tmp:
    folder=Path(tmp)/'easytier-panel'
    folder.mkdir()
    port=free_port()
    base=f'http://127.0.0.1:{port}'
    cfg=folder/'data/config.env'
    env=dict(os.environ,DATABASE_PATH=str(folder/'data/data.db'),BACKUP_DIR=str(folder/'data/backups'),
             AGENT_PACKAGES_DIR=str(folder/'data/packages/agent'),ET_CONFIG=str(cfg),ET_DIRECTORY=str(folder))
    subprocess.run([sys.executable,'-c',"""import sys
from pathlib import Path
sys.path.insert(0,'scripts')
import panel
panel.setup(Path(sys.argv[1]),{},dict(BIND_ADDR='127.0.0.1:'+sys.argv[2],PUBLIC_BASE_URL='',PANEL_DOMAIN='',TOKEN_TTL_HOURS='12',BACKUP_HOUR='3'),'ops_admin','Sample-password-2026')""",str(folder),str(port)],cwd=ROOT,check=True)
    assert (folder/'config.env').resolve()==cfg and 'Sample-password' not in cfg.read_text()
    def launch():
        p=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL)
        for _ in range(50):
            try:
                if call(base,'/health')[0]==200:return p
            except OSError:pass
            time.sleep(.1)
        p.terminate()
        raise RuntimeError('panel did not start')
    token=None
    def req(path,data=None,method=None,code=None,auth=None):
        c,_,r=call(base,path,method or ('GET' if data is None else 'POST'),data,auth or token)
        assert (c==code if code else c<300),(path,c,r)
        return r
    import datetime
    cfg.write_text(cfg.read_text().replace("BACKUP_HOUR=3", "BACKUP_HOUR="+str(datetime.datetime.now().hour)))
    p=launch()
    try:
        for _ in range(60):
            if (cfg.parent/"last-backup").exists(): break
            time.sleep(.05)
        assert list((cfg.parent/"backups").glob("*.db")), "scheduled backup missing"
        token=req('/api/auth/login',dict(username='ops_admin',password='Sample-password-2026'))['token']
        assert req('/api/setup-status')['initialized']
        req('/api/me/profile',dict(display_name='Alex',team_name='Operations'),'PUT')
        assert req('/api/me')['team_name']=='Operations'
        new=free_port()
        access='/api/system/access'
        record=req(access)
        assert record['port']==port
        req(access,dict(record,domain='bad / command'),'PUT',400)
        req(access,dict(record,url='https://panel.example.net',ttl=7,port=new),'PUT')
        base=f'http://127.0.0.1:{new}'
        assert req(access)['ttl']==7
        p.terminate();p.wait();p=launch()
        assert req(access)['port']==new
        route='/api/networks'
        net=dict(name='Studio',network_name='studio',default_peers=['udp://10.0.0.1:24399'],cidr='10.110.110.0/29')
        nid=req(route,net)['id']
        req(route,dict(net,network_name='dup',cidr='10.110.110.0/30'),code=400)
        req(route,dict(net,network_name='bad',cidr='10.110.110.1/24'),code=400)
        nid2=req(route,dict(net,name='Remote',network_name='remote',cidr='10.110.111.0/24',share_with=[nid]))['id']
        assert next(n for n in req(route) if n['id']==nid)['share_with']==[nid2]
        machines=[req('/api/machines',dict(name=f'node{i}'))['id'] for i in range(6)]
        ep=route+'/'+nid+'/instances'
        for bad in ('10.110.110.0','10.110.110.7','10.110.111.1','10.110.110.1/24','garbage'):
            req(ep,dict(machine_id=machines[0],virtual_ipv4=bad),code=400)
        first=req(ep,dict(machine_id=machines[0],virtual_ipv4='10.110.110.2'))
        req(ep,dict(machine_id=machines[1],virtual_ipv4='10.110.110.2'),code=400)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            bindings=list(pool.map(lambda m:req(ep,dict(machine_id=m)),machines[1:]))
        assert len({r['virtual_ipv4'] for r in bindings+[first]})==6
        conf='/api/instances/'+first['id']+'/config'
        saved=req(conf)
        assert saved['simple']['ipv4']=='10.110.110.2/29' and saved['simple']['flags']['dev_name'].startswith('et')
        assert saved['simple']['peer']==[dict(uri='udp://10.0.0.1:24399')]
        assert saved['deployment']['status']=='pending'
        req(conf,dict(toml=saved['toml'].replace('10.110.110.2','10.111.110.2')),'PUT',400)
        shared=req(route+'/'+nid2+'/instances',dict(machine_id=machines[0]))
        link=req('/api/network-links',dict(name='Share',network_a_id=nid,network_b_id=nid2,gateway_instance_a_id=first['id'],gateway_instance_b_id=shared['id'],policy='full'))['id']
        assert len(req('/api/topology'))==2
        pair=req('/api/machines/'+machines[0]+'/install-link',{})['install_url'].split('token=')[1]
        agent=req('/agent/v1/pair',dict(pairing_code=pair,agent_version='0.10.0'))['agent_token']
        req('/agent/v1/heartbeat',dict(os='linux',agent_version='0.10.0',instances=[],core_running=True),auth=agent)
        for _ in range(2):
            cmd=req('/agent/v1/commands/next',auth=agent)['command']
            assert cmd['command_type']=='deploy_config'
            req('/agent/v1/commands/'+cmd['id']+'/result',dict(status='succeeded'),auth=agent)
        req('/api/network-links/'+link+'/apply',{})
        cmd=req('/agent/v1/commands/next',auth=agent)['command']
        assert tomllib.loads(cmd['payload']['applied_a_toml'])['proxy_network'][0]['cidr']=='10.110.111.0/24'
        print('MANAGED NETWORKS / SHARING / INSTALL / LIVE SETTINGS TEST PASSED')
    finally:
        p.terminate();p.wait()
