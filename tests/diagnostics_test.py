"""Real HTTP/auth and SQLite. Topology, time-dependent samples and ping replies are fixtures."""
from contextlib import closing
from pathlib import Path
import os,sys,sqlite3,time,secrets,threading,tempfile,http.server,subprocess
from unittest.mock import patch
from smoke_test import call,ROOT
sys.path[:0]=[str(ROOT/'app'),str(ROOT/'agent')]
import agent
import diagnostics as dg
import quality

def exercise(base,s):
    token=None
    def api(path,data=None,status=200,auth=None,method=None):
        code,_,result=call(base,path,method or ('POST' if data is not None else 'GET'),data,auth or token)
        assert code==status,(path,result,code)
        return result
    token=api('/api/bootstrap',dict(username='tester',password=secrets.token_hex(16)),201)['token']
    login=dict(username='viewer',password=secrets.token_hex(16))
    api('/api/users',dict(login,role='viewer'),201)
    viewer=api('/api/auth/login',login)['token']
    net=api('/api/networks',dict(name='Office',network_name='office',cidr='10.44.0.0/24'),201)['id']
    ids=[];agents=[];mids=[]
    for name in ['Office laptop','Storage','Gateway']:
        mid=api('/api/machines',dict(name=name),201)['id']
        mids.append(mid)
        ids.append(api('/api/networks/'+net+'/instances',dict(machine_id=mid),201)['id'])
        code=api('/api/machines/'+mid+'/install-link',{})['install_url'].split('token=')[1]
        agents.append(api('/agent/v1/pair',dict(pairing_code=code))['agent_token'])
    a,b,c=ids
    root='/api/diagnostics'
    pair=root+'?view=pair&a='+a+'&b='+b
    node=root+'?view=node&a='+a
    matrix=root+'?view=matrix&network='+net+'&metric=rate'
    def report(k,mode='p2p',lat=14,loss=0,nat='Cone',via='12',version='1.3.0'):
        peers=[dict(peer_id=str(j+10),mode=mode if j==1 and k==0 else 'p2p',latency_ms=lat,
            loss_rate=loss,tunnel_type='udp',next_hop_peer_id=via,nat_type=nat,rx_bytes=1000,tx_bytes=2000)
            for j in range(3) if j!=k and (mode!='none' or j!=1)]
        return api('/agent/v1/heartbeat',dict(agent_version=version,core_running=True,os='linux',instances=[
            dict(instance_name='office',instance_id=ids[k],telemetry_status='ok',state='running',
                 node_peer_id=str(k+10),peers=peers,rx_bytes=500,tx_bytes=400)]),auth=agents[k])
    for k in [2,1,0,2,1]:report(k)
    assert api(node)['series'][-1]['d']==2
    opt=api(root)['settings']
    api(root,dict(op='settings',settings=dict(opt,drop=101)),400)
    api(root,dict(op='settings',settings=opt),403,viewer)
    api(root,dict(op='watch',a=a,b=b),403,viewer)
    api(root,dict(op='watch',a=a,b=a),400)
    api(root,dict(op='watch',a=a,b=b,delay=70))
    api(root,dict(op='capacity',a=c,mbps=30))
    api(pair,auth=viewer)
    api(root+'?view=node&a=bogus',status=400)
    api(root+'?start=1',status=400)
    report(0,'relay',91,None)
    result=api(pair)
    assert result['series'][-1]['via']=='Gateway' and result['series'][-1]['disabled']
    assert not api('/api/quality')['alerts']
    with closing(s.db_connect()) as db,db:
        db.execute("UPDATE configs SET toml=replace(toml,'disable_p2p = true','disable_p2p = false')")
    report(0,'p2p',22,.002)
    report(0,'relay',115,None,'Restricted')
    assert {x['reason'] for x in api('/api/quality')['alerts']} >= {'drop','gateway'}
    report(0,'relay',144,None,'Restricted','99')
    assert 'switches' in {x['reason'] for x in api('/api/quality')['alerts']}
    assert api(matrix)['matrix'][a][b][2]>=3
    assert api(root)['live'][a][b]['day'][2]>=3
    assert len(api(pair)['paths'])>=4
    # Artificial time stamps exercise sustained alarms and recovery without wait timers.
    with closing(s.db_connect()) as db,db:
        team=db.execute('SELECT id FROM teams').fetchone()[0]
        now=int(time.time())
        obj={}
        dg.alarm(db,a,b,now-300,obj,'loss',True,'5%',300)
        assert not obj['raised']
        dg.alarm(db,a,b,now,obj,'loss',True,'5%',300)
        assert 'loss' in obj['raised']
        dg.alarm(db,a,b,now,obj,'loss',False,'',300)
        assert not obj['raised']
        db.execute("UPDATE machines SET last_seen_at='2020-01-01T00:00:00+00:00' WHERE id=?",(mids[2],))
    report(2)
    assert api(root+'?view=events&kind=gap')['events']
    assert api(pair)['live'][a][b]['loss'] is None
    assert api(root+'?view=pair&a='+b+'&b='+a)['live'][b][a]['mode']=='p2p'
    report(0,'none');report(0,'p2p',15,.01)
    result=api(pair)
    kinds={e['kind'] for e in result['events']}
    assert {'alert','recover','nat','path','lost','return'}<=kinds,kinds
    assert result['stats']['p95']==144 and result['stats']['jitter']>0,result
    assert api(root+'?view=events&kind=nat')['events'][0]['kind']=='nat'
    assert api(node+'&point='+str(api(node)['series'][-1]['t']))['point'][b]['mode']=='p2p'
    with closing(s.db_connect()) as db,db:
        quality.sample(db)
        assert db.execute('SELECT COUNT(*) FROM diag_relay').fetchone()[0]>=3
    report(0,version='1.2.0')
    api(root,dict(op='probe',a=a,b=b),400)
    report(0)
    api(root,dict(op='probe',a=a,b=b),403,viewer)
    cmd=api(root,dict(op='probe',a=a,b=b))['id']
    api(root,dict(op='probe',a=a,b=b),400)
    for _ in range(6):
        job=api('/agent/v1/commands/next',auth=agents[0])['command']
        if job['id']==cmd:break
        api('/agent/v1/commands/'+job['id']+'/result',dict(status='succeeded'),auth=agents[0])
    assert job['id']==cmd and job['payload']['target']=='10.44.0.2'
    agent.CONFIG_DIR=s.DB_PATH.parent
    (agent.CONFIG_DIR/(a+'.toml')).write_text(api('/api/instances/'+a+'/config')['toml'])
    with patch.object(agent,'mapping_interfaces',return_value={'10.44.0.1':('et'+a[:8],1)}), \
         patch.object(agent,'system_binary',return_value='ping'),patch.object(agent.subprocess,'run') as run:
        run.return_value=subprocess.CompletedProcess([],0,b'time=13.4 ms')
        info=agent.diagnostic_ping(job['payload'])
        assert info['ms']==[13.4]*5
        assert run.call_args.args[0][-1]=='10.44.0.2'
        for bad in [dict(target='1.2.3.4'),dict(target='127.0.0.1'),dict(expires=1),dict(source='10.44.0.5/24')]:
            try:agent.diagnostic_ping(dict(job['payload'],**bad))
            except ValueError:pass
            else:raise AssertionError('invalid probe accepted')
    api('/agent/v1/commands/'+cmd+'/result',dict(status='succeeded',result=info),auth=agents[0])
    assert '5/5' in api(pair)['events'][0]['description']
    if os.getenv('ET_TEST_BROWSER'):
        subprocess.run(['node',ROOT/'tests/diagnostics_browser.js'],env=dict(os.environ,
              TEST_BASE=base,TEST_TOKEN=token,TEST_NET=net,TEST_A=a,TEST_B=b,TEST_C=c),check=True)
    path=agent.CONFIG_DIR/'agent.log'
    path.write_bytes(b'x'*1048576+b'y'*262144)
    agent.trim_node_log(path,0)
    assert path.stat().st_size>1048576
    link=path.with_suffix('.link')
    link.symlink_to(path)
    agent.trim_node_log(link,1)
    assert path.stat().st_size>1048576
    agent.trim_node_log(path,1)
    assert path.read_bytes()==b'y'*262144
    route='/api/system/storage'
    settings=api(route)['settings']
    api(route,dict(node_days=-1),400,method='PUT')
    api(route,dict(path_rows=99),400,method='PUT')
    keys=s.policy.DIAG_TABLES
    api(route,dict(auto=False,**{k+'_rows':100 for k in keys.values()}),method='PUT')
    stamp=int(time.time())
    with closing(s.db_connect()) as db,db:
        for table in dg.TABLES[:-1]:
            db.executemany('INSERT OR IGNORE INTO '+table+' VALUES(?,?,?)',
                ((a,stamp-i,dg.pack({})) for i in range(500,630)))
            db.execute('INSERT INTO '+table+' VALUES(?,?,?)',(a,1,dg.pack({})))
        for i in range(130):dg.event(db,a,b,stamp-i,'path','test')
        dg.event(db,a,b,1,'path','old')
    s.cleanup_storage()
    assert api(route)['row_counts']['diag_links']>100
    import fcntl
    tmp=s.BACKUP_DIR/'data-20000101-001122-123456.partial'
    tmp.write_text('test')
    os.utime(tmp,(10,10))
    other=s.BACKUP_DIR/'other.partial'
    other.write_text('test')
    os.utime(other,(10,10))
    with tmp.open() as fd:
        fcntl.flock(fd,fcntl.LOCK_EX)
        assert s.policy.prune_incomplete(s.BACKUP_DIR)==0
    cleaned=api(route+'/cleanup',{})
    assert cleaned['incomplete']==1 and other.exists() and not tmp.exists()
    by=cleaned['by_type']
    assert all(by[k]>0 for k in keys)
    with closing(s.db_connect()) as db,db:
        for table in keys:
            assert db.execute('SELECT count(*) FROM '+table).fetchone()[0]==100
            assert db.execute('SELECT min(stamp) FROM '+table).fetchone()[0]>1
        db.execute("DELETE FROM schema_meta WHERE key='last_cleanup'")
    # Real SQLite page pressure. Older ordinary paths should be pruned before
    # losing the watch list, key history, transfer meters or a working config.
    api(route,dict(database_mb=64,cleanup_percent=50,path_rows=10000),method='PUT')
    with closing(s.db_connect()) as db,db:
        db.executemany('INSERT INTO diag_links VALUES(?,?,zeroblob(16384))',
                       ((a,stamp-50000-i) for i in range(2300)))
        assert s.policy.db_used(db)>32*s.policy.MIB
    cleared=api(route+'/cleanup',{})
    assert cleared['by_type']['diag_links']>=2300 and not cleared['pressure']
    assert not cleared['by_type']['diag_focus']
    assert api('/api/instances/'+a+'/config')['toml']
    with closing(s.db_connect()) as db,db:
        assert db.execute('SELECT count(*) FROM meters').fetchone()[0]>=3
        db.execute("DELETE FROM schema_meta WHERE key='last_cleanup'")
    api(route,dict(auto=True,path_days=0,focus_days=0),method='PUT')
    s.cleanup_storage()
    assert api(route)['last']['trigger']=='auto'
    report(0)
    assert api(route)['row_counts']['diag_links']==api(route)['row_counts']['diag_focus']==0
    assert api(root)['watch'] and api(root)['capacity'][mids[2]]==30
    with closing(s.db_connect()) as db:
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    print('DIAGNOSTICS: directional history, alerts, missing values, next hops, ACL, probe queue, cleanup and persistence passed')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        os.environ.update(DATABASE_PATH=tmp+'/db',BACKUP_DIR=tmp+'/backup',AGENT_PACKAGES_DIR=tmp+'/pkg',
                          PUBLIC_BASE_URL='http://127.0.0.1:8000',ET_CONFIG=tmp+'/config.env',JWT_SECRET=secrets.token_hex(40),ET_NATIVE='0')
        import server as s
        s.init_db()
        with http.server.ThreadingHTTPServer(('127.0.0.1',0),s.Handler) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:exercise('http://127.0.0.1:'+str(server.server_port),s)
            finally:server.shutdown()

