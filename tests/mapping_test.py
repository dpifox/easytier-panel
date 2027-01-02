"""Real IPv4 TCP/UDP over loopback and the HTTP control plane, simulated TUN inventory."""
import asyncio, json, os, secrets, socket, sqlite3, sys, tempfile, subprocess, time
from pathlib import Path
from unittest.mock import patch
from smoke_test import call, free_port, SERVER, ROOT

sys.path.insert(0,str(ROOT/'agent'))
sys.path.insert(0,str(ROOT/'app'))
import agent as a
import portmap

class Running:
    def poll(self):return None

async def exercise(tmp,base,token):
    loop=asyncio.get_running_loop()
    def api(path,data=None,status=200,auth=token,verb=None):
        code,_,res=call(base,path,verb or ('POST' if data is not None else 'GET'),data,auth)
        assert code==status,(path,code,res)
        return res
    mid=api('/api/machines',dict(name='Forwarder'),201)['id']
    m2=api('/api/machines',dict(name='Peer'),201)['id']
    net=api('/api/networks',dict(name='Office',network_name='Office',cidr='10.90.0.0/24'),201)['id']
    route='/api/networks/'+net+'/instances'
    iid=api(route,dict(machine_id=mid),201)['id']
    peer=api(route,dict(machine_id=m2),201)['id']
    text=api('/api/instances/'+iid+'/config')['toml']
    a.STATE_DIR=a.CONFIG_DIR=Path(tmp)
    (a.CONFIG_DIR/(iid+'.toml')).write_text(text)
    code=api('/api/machines/'+mid+'/install-link',{})['install_url'].split('token=')[1]
    node=api('/agent/v1/pair',dict(pairing_code=code,agent_version='1.2.0'),status=200)['agent_token']
    e=a.Forwarder()
    e.proc=Running()
    e.invalid=False
    e.deadline=time.monotonic()+300
    e.ips={'10.90.0.1':('et'+iid[:8],9),'127.0.0.1':('lo',1)}
    url='/api/mappings'
    def poll(report=None):
        r=api('/agent/v1/heartbeat',dict(mapping_v1=True,mapping=e.out if report is None else report,
                agent_version='1.2.0',os='linux',core_running=True),auth=node)
        e.plan=r['mapping']
        assert not e.plan.get('error')
        return e.plan
    def action(op,status=200,auth=token,**data):
        rev=api(url)['nodes'].get(mid,{}).get('revision',0)
        return api(url,dict(dict(op=op,machine_id=mid,revision=rev),**data),status,auth)
    viewer=dict(username='reader',password=secrets.token_hex(14),role='viewer')
    api('/api/users',viewer,201)
    readonly=api('/api/auth/login',viewer)['token']
    action('settings',400,settings={'enabled':True})
    poll()
    action('settings',403,auth=readonly,settings={})
    action('settings',409,settings={},revision=55)
    action('settings',400,settings={'public':True})
    action('settings',settings={'enabled':True,'local':True,'public':True,'lan':True},confirm_public=True)

    async def echo(reader,writer):
        try:
            while data:=await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:writer.close()
    server=await asyncio.start_server(echo,'127.0.0.1',0)
    dest=server.sockets[0].getsockname()[1]
    class Echo(asyncio.DatagramProtocol):
        def connection_made(self,t): self.t=t
        def datagram_received(self,data,addr):self.t.sendto(data,addr)
    udp,_=await loop.create_datagram_endpoint(Echo,local_addr=('127.0.0.1',dest))
    port=free_port()
    rule=dict(iid=iid,name='echo',kind='local',scope='local',proto='both',target='127.0.0.1',port=port,dest=dest)
    for bad in [dict(target='169.254.169.254'),dict(port=0),dict(target='100.100.100.200'),
                dict(scope='public',bind='0.0.0.0'),dict(scope='lan',bind='192.168.0.2'),
                dict(port=15888),dict(iid=peer),dict(dest=15888),dict(kind='external',target='10.0.0.7'),
                dict(count=2,port=65535),dict(scope='public',bind='192.168.1.6')]:
        action('save',400,rules=[dict(rule,**bad)])
    action('save',400,rules=[rule,rule])
    action('save',400,rules=[dict(rule,dest=port)])
    assert not api(url)['rules']
    rid=action('save',rules=[rule])['ids'][0]
    action('save',400,rules=[rule])
    assert 'target' not in api(url,auth=readonly)['rules'][0]
    api(url+'?id='+rid,status=403,auth=readonly)
    poll()
    await e.reconcile()
    assert rid in e.live,e.out
    async def stream():
        return await asyncio.open_connection('127.0.0.1',port)
    async def check_tcp():
        r,w=await stream()
        w.write(b'session')
        await w.drain()
        assert await asyncio.wait_for(r.readexactly(7),3)==b'session'
        return r,w
    r,w=await check_tcp()
    for n in range(2):
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as c:
            c.setblocking(False)
            await loop.sock_sendto(c,b'hello'+bytes([n]),('127.0.0.1',port))
            ans,src=await asyncio.wait_for(loop.sock_recvfrom(c,100),2)
            assert ans==b'hello'+bytes([n]) and src[1]==port
    action('probe',ids=[rid])
    poll()
    await e.reconcile()
    await asyncio.sleep(.08)
    await e.reconcile()
    poll()
    detail=api(url+'?id='+rid)
    info=detail['rules'][0]['report']
    assert info['up']==info['down']==19 and info['active']==3 and info['day_up']==19,info
    assert '成功' in info['test'] and detail['samples'] and detail['events']
    assert api('/api/usage')[0]['total']==0
    # Worker thread applies heartbeat snapshots and closes existing sessions.
    action('disable',ids=[rid])
    poll()
    await e.reconcile()
    assert await asyncio.wait_for(r.read(1),2)==b''
    w.close()
    assert not e.live and not e.active
    action('enable',ids=[rid])
    snapshot=poll()
    worker=a.Forwarder()
    with patch.object(a,'mapping_interfaces',return_value=dict(e.ips)):
        worker.start()
        try:
            worker.sync(snapshot,Running(),time.monotonic())
            for _ in range(100):
                if rid in worker.live:break
                await asyncio.sleep(.05)
            assert rid in worker.live,worker.out
            r,w=await check_tcp()
            worker.invalidate()
            assert await asyncio.wait_for(r.read(1),2)==b''
            w.close()
        finally:worker.shutdown()
        assert not worker.worker.is_alive()
    poll()
    with socket.socket() as conflict:
        conflict.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        conflict.bind(('127.0.0.1',port))
        conflict.listen()
        await e.reconcile()
        assert not e.live and e.out['rules'][0]['state']=='error'
    await e.reconcile()
    assert rid in e.live
    action('save',rules=[dict(rule,id=rid,quota_mib=1,up_kib=1,down_kib=1,connections=2)])
    poll()
    await e.reconcile()
    obj=e.live[rid]
    async def fake_send(data): pass
    started=time.monotonic()
    for _ in range(2):await obj.send('up',b'c'*300,fake_send)
    assert time.monotonic()-started>.25
    obj.meter['month_up']=1048576
    await e.reconcile()
    assert not e.live and e.out['rules'][0]['state']=='quota'
    e.save()
    assert a.Forwarder().meters[rid]['month_up']==1048576
    action('save',rules=[dict(rule,id=rid)])
    poll()
    await e.reconcile()
    e.deadline=0
    await e.reconcile()
    assert not e.live
    e.deadline=time.monotonic()+60
    await e.reconcile()
    assert rid in e.live
    e.ips.pop('10.90.0.1')
    await e.reconcile()
    assert not e.live
    e.ips['10.90.0.1']=('et'+iid[:8],9)
    poll()
    with sqlite3.connect(tmp+'/db') as db:
        db.execute('UPDATE mapping_samples SET stamp=0')
        db.execute('UPDATE mapping_events SET stamp=0')
    result=api('/api/system/storage/cleanup',{})
    assert result['by_type']['mapping']>=2,result
    poll()
    assert api('/api/mappings')['rules'][0]['id']==rid
    assert not api(url+'?id='+rid)['events']
    api('/api/system/storage',dict(map_rows=100),verb='PUT')
    with sqlite3.connect(tmp+'/db') as db:
        db.executemany('INSERT INTO mapping_events VALUES(?,?,?,?,?)',((rid,str(k),int(time.time()),'','sample') for k in range(120)))
        db.executemany('INSERT OR REPLACE INTO mapping_samples VALUES(?,?,?,?,?)',((rid,int(time.time())-k,1,2,0) for k in range(120)))
    api('/api/system/storage/cleanup',{})
    with sqlite3.connect(tmp+'/db') as db:
        for table in ['mapping_events','mapping_samples']:
            assert db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==100
    assert api(url+'?id='+rid)['rules'][0]['report']['month_up']>=1048576
    action('delete',ids=[rid])
    vpn=dict(rule,name='virtual',scope='vpn',kind='virtual',target_id=peer,peers=[peer],count=2)
    ext=dict(rule,name='restricted',port=port+4,scope='both',bind='192.168.20.1',kind='external',
             target='service.example.com',outside=['192.0.2.0/24'])
    ids=action('save',rules=[vpn,ext],confirm_public=True)['ids']
    plan=poll()
    assert len(plan['rules'])==2
    f=next(x for x in plan['rules'] if x['id']==ids[0])
    assert f['target']=='10.90.0.2' and f['sources']==['10.90.0.2/32'],f
    v=a.ForwardRule(e,f,plan['networks'][iid],None,e.merge(f))
    assert len(list(v.endpoints()))==4
    assert not v.begin(0,('10.90.0.3',1200),'tcp',port,'vpn')
    assert v.begin(1,('10.90.0.2',1200),'tcp',port,'vpn')
    v.end(1)
    v.net['acl']=dict(enabled=True,default='deny',rules=[])
    assert not v.begin(1,('10.90.0.2',1200),'tcp',port,'vpn')
    g=next(x for x in plan['rules'] if x['id']==ids[1])
    external=a.ForwardRule(e,g,plan['networks'][iid],None,e.merge(g))
    assert not external.begin(0,('198.51.100.1',100),'tcp',port,'public')
    with patch.object(loop,'getaddrinfo',return_value=[(0,0,0,0,('169.254.169.254',0))]):
        try:await external.resolve()
        except ValueError:pass
        else:raise AssertionError('metadata address allowed')
    if sys.platform.startswith('linux'):
        # Exercise binding and source isolation with a real Linux loopback device.
        localnet=dict(cidr='127.0.0.0/8',ip='127.0.0.2',acl={})
        overlay=dict(g,scope='vpn',ip='127.0.0.2',port=port,kind='local',target='127.0.0.1',
                     bind='',dest=dest,sources=['127.0.0.1/32'])
        e.ips['127.0.0.2']=('lo',1)
        relay=a.ForwardRule(e,overlay,localnet,None,e.merge(g))
        try:
            for args in relay.endpoints():await relay.listen(*args)
            relay.ready=True
            for source,ok in [('127.0.0.1',True),('127.0.0.3',False)]:
                r,w=await asyncio.open_connection('127.0.0.2',port,local_addr=(source,0))
                try:
                    w.write(b'access')
                    reply=await asyncio.wait_for(r.read(6),2)
                except ConnectionResetError:reply=b''
                finally:w.close()
                assert reply==(b'access' if ok else b'')
            with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as c:
                c.setblocking(False)
                c.bind(('127.0.0.1',0))
                await loop.sock_sendto(c,b'allowed',('127.0.0.2',port))
                data,src=await asyncio.wait_for(loop.sock_recvfrom(c,40),2)
                assert data==b'allowed' and src[0]=='127.0.0.2'
        finally:await relay.close()
    action('settings',settings=dict(public=False))
    assert next(x for x in poll()['rules'] if x['id']==ids[1])['pause']
    code=api('/api/machines/'+mid+'/install-link',{})['install_url'].split('token=')[1]
    old=node
    node=api('/agent/v1/pair',dict(pairing_code=code,agent_version='1.2.0'))['agent_token']
    api('/agent/v1/heartbeat',{},auth=old,status=401)
    assert not poll()['enabled']
    assert not api(url)['nodes'][mid]['settings']['public']
    action('delete',ids=ids)
    poll()
    await e.reconcile()
    assert not e.meters
    udp.close()
    server.close()
    await server.wait_closed()
    print('MAPPING HTTP + TCP AND UDP RELAY, QUOTA, LIMITS, HOT RELOAD, ACL, BATCH, LEASE AND DESTINATION CHECKS PASSED')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        base='http://127.0.0.1:'+str(free_port())
        env=dict(os.environ,BIND_ADDR=base[7:],PUBLIC_BASE_URL=base,DATABASE_PATH=tmp+'/db',
                 BACKUP_DIR=tmp+'/backup',AGENT_PACKAGES_DIR=tmp+'/packages',JWT_SECRET=secrets.token_hex(40))
        p=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL)
        try:
            for _ in range(80):
                try:
                    if call(base,'/health')[0]==200:break
                except OSError:time.sleep(.05)
            t=call(base,'/api/bootstrap','POST',dict(username='tester',password=secrets.token_hex(16)))[2]['token']
            asyncio.run(exercise(tmp,base,t))
            with sqlite3.connect(env['DATABASE_PATH']) as db:
                assert db.execute("PRAGMA integrity_check").fetchone()[0]=='ok'
                assert not db.execute('SELECT * FROM mapping_events').fetchall()
                assert not db.execute('PRAGMA foreign_key_check').fetchall()
        finally:p.terminate();p.wait()
