import os,sys,time,sqlite3,json,subprocess,tempfile,secrets
from pathlib import Path
from smoke_test import ROOT, SERVER, free_port, call

with tempfile.TemporaryDirectory() as tmp:
    base = "http://127.0.0.1:"+str(free_port())
    env = dict(os.environ,DATABASE_PATH=tmp+'/db',BACKUP_DIR=tmp+'/backup',AGENT_PACKAGES_DIR=tmp+'/pkg',
               JWT_SECRET=secrets.token_hex(40),PUBLIC_BASE_URL=base,BIND_ADDR=base[7:])
    def start():
        proc=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                if call(base,"/health")[0]==200: return proc
            except OSError: pass
            time.sleep(.1)
        proc.terminate()
        raise RuntimeError('startup failed')
    proc=start()
    token=None
    def request(url,payload=None,method=None,expected=None,auth=None):
        code,_,data=call(base,url,method or ('POST' if payload is not None else 'GET'),payload,auth or token)
        assert (code==expected if expected else code<300),(url,code,data)
        return data
    try:
        token=request('/api/bootstrap',dict(email='admin@example.net',password='Example-Password-2026',display_name='owner',team_name='QA'))['token']
        mid=request('/api/machines',dict(name='node'))['id']
        url='/api/machines/'+mid
        request(url,dict(name='node <test>',notes='edge'),'PUT')
        assert request('/api/machines')[0]['notes']=='edge'
        nids=[]; iids=[]
        for name in ['a','b']:
            nid=request('/api/networks',dict(name=name,network_name=name,cidr=f'10.{len(nids)}.0.0/24'))['id']
            request('/api/networks/'+nid,dict(name=name+'1',network_name=name,description='test'),'PUT')
            # Legacy nodes in this fixture have no managed reservation.
            with sqlite3.connect(env['DATABASE_PATH']) as db:
                db.execute("UPDATE networks SET cidr='',network_secret=''")
            nids.append(nid)
            iids.append(request('/api/networks/'+nid+'/instances',dict(machine_id=mid,instance_name=name))['id'])
        pair=request(url+'/install-link',{})['install_url'].split('token=')[1]
        agent=request('/agent/v1/pair',dict(pairing_code=pair,agent_version='0.9.0'))['agent_token']
        def beat(conns,other=20):
            rows=[dict(instance_id=iids[j],instance_name='ab'[j],telemetry_status='ok',state='running',
                       rx_bytes=sum(x[0] for x in counters.values()),tx_bytes=sum(x[1] for x in counters.values()),counters=counters)
                  for j,counters in enumerate([conns,{'x':[other,0]}])]
            return request('/agent/v1/heartbeat',dict(agent_version='0.9.0',core_version='easytier-core 2.6.4-8428a89d',
                                                      cli_version='easytier-cli v2.6.3',instances=rows,core_running=True),auth=agent)['quota']
        def usage(nid=''):
            return next(g for g in request('/api/usage') if g['network_id']==nid)
        beat({'a':[100,30],'b':[50,20]})
        beat({'b':[80,25]})
        assert usage()['total']==255 and usage(nids[0])['total']==235
        rule=dict(limit_bytes=250,cycle='monthly',action='pause',network_id=nids[0])
        request(url+'/quota',rule,'PUT')
        assert beat({'b':[90,30]})==dict(all=False,instances=[iids[0]])
        request(url+'/quota',{**rule,'network_id':''},'PUT')
        assert beat({'b':[90,30]})['all']
        request(url+'/actions',dict(action='start_core'),expected=409)
        request(url+'/quota',{**rule,'network_id':'','reset':True},'PUT')
        request(url+'/quota',{**rule,'action':'warn'},'PUT')
        assert beat({'b':[90,30]})==dict(all=False,instances=[])
        assert usage()['used']==0 and usage()['total']==270 and usage(nids[0])['exceeded']
        beat({'b':[10,5]})
        assert usage()['used']==15
        binding='/api/instances/'+iids[1]+'/binding'
        request(binding,{'bound':False},'PUT')
        assert beat({'b':[10,5]})['detached']==[iids[1]]
        request('/api/instances/'+iids[1]+'/deploy',{},expected=400)
        request(binding,{'bound':True},'PUT')
        assert not beat({'b':[10,5]}).get('detached')
        assert usage()['total']==285
        settings='/api/system/storage' 
        request(settings,dict(cleanup_percent=100),'PUT',400)
        request(settings,dict(backup_keep=1,traffic_days=1,auto=True,revisions=2,database_mb=100),'PUT')
        request('/api/system/labels',dict(brand='Test',nodes='设备管理'),'PUT')
        assert request('/api/setup-status')['labels']['brand']=='Test'
        request('/api/system/labels',dict(brand='x'*100),'PUT',400)
        viewer=dict(email='readonly@example.net',password='Example-Password-2026',role='viewer')
        request('/api/users',viewer)
        readtoken=request('/api/auth/login',viewer)['token']
        for route,body in [(settings,dict(auto=False)),('/api/system/labels',{}),(url+'/quota',rule)]:
            request(route,body,'PUT',403,readtoken)
        request(settings+'/cleanup',{},expected=403,auth=readtoken)
        for i in range(4):
            request('/api/instances/'+iids[0]+'/config',dict(toml=f'hostname="a{i}"'),'PUT')
        with sqlite3.connect(env['DATABASE_PATH']) as con:
            assert con.execute("select count(*) from agent_commands where command_type='deploy_config' and status='pending'").fetchone()[0]==1
            assert con.execute('select count(*) from configs').fetchone()[0]==2
            con.execute("UPDATE traffic_samples SET sampled_at='2000-01-01T00:00:00+00:00'")
        for i in range(2):
            subprocess.run([sys.executable,ROOT/'scripts/backup-db.py'],env=env,check=True,stdout=subprocess.DEVNULL)
        assert request(settings)['backup_count']==1
        request(settings+'/cleanup',{})
        assert not request('/api/instances/'+iids[0]+'/traffic')
        assert usage()['total']==285
        proc.terminate();proc.wait();proc=start()
        assert request(settings)['settings']['database_mb']==100
        beat({'b':[11,6]})
        assert usage()['total']==287
        subprocess.run(['node',ROOT/'tests/ui_test.js'],env=dict(env,TEST_BASE=base,TEST_TOKEN=token),check=True)
        pair=request(url+'/install-link',{})['install_url'].split('token=')[1]
        agent=request('/agent/v1/pair',dict(pairing_code=pair,agent_version='1.0.0'))['agent_token']
        new=request('/api/machines')[0]
        assert new['agent_version']=='1.0.0' and new['agent_status']=='paired'
        assert not new['core_version'] and not new['cli_version'] and not new['last_seen_at']
        print('POLICY TEST PASSED')
    finally:
        proc.terminate();proc.wait()
