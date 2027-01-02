"""Role matrix, lifetime persistence and revocation of every signed-in member."""
import os, json, sys, subprocess, time, tempfile, secrets, base64
from smoke_test import call, SERVER, free_port

with tempfile.TemporaryDirectory() as folder:
    base='http://127.0.0.1:'+str(free_port())
    env=dict(os.environ,BIND_ADDR=base[7:],PUBLIC_BASE_URL=base,DATABASE_PATH=folder+'/db',
             BACKUP_DIR=folder+'/backups',AGENT_PACKAGES_DIR=folder+'/pkg',JWT_SECRET=secrets.token_hex(40))
    def start():
        p=subprocess.Popen([sys.executable,SERVER],env=env,stdout=subprocess.DEVNULL)
        for _ in range(80):
            try:
                if call(base,'/health')[0]==200:return p
            except OSError:time.sleep(.05)
        p.terminate()
        raise AssertionError('startup')
    def api(t,path,payload=None,method=None,status=200):
        code,_,res=call(base,'/api/'+path,method or ('POST' if payload is not None else 'GET'),payload,t)
        assert code==status,(path,code,res)
        return res
    def login(info):return api(None,'auth/login',info)['token']
    def duration(t):
        claims=json.loads(base64.urlsafe_b64decode(t.split('.')[1]+'==='))
        return claims['exp']-claims['iat']
    route='system/security'
    allout=route+'/logout-all'
    def account(name):return dict(username=name,password=secrets.token_hex(16))
    p=start()
    try:
        info=account('owner')
        owner=api(None,'bootstrap',info,status=201)['token']
        accounts={key:dict(account(key),role=key,display_name='成员 '+key) for key in ('admin','viewer','operator')}
        api(owner,'users',accounts['admin'],status=201)
        admin=login(accounts['admin'])
        api(admin,'users',accounts['viewer'],status=201)
        api(admin,'users',accounts['operator'],status=201)
        api(admin,'users',dict(account('extra'),role='admin'),status=403)
        api(owner,'users',accounts['viewer'],status=409)
        api(owner,'users',dict(account('other'),role='owner'),status=403)
        api(owner,'users',dict(username='bad',password=None),status=400)
        tokens=[owner,admin,login(accounts['viewer']),login(accounts['operator'])]
        for t in tokens[1:]:
            api(t,allout,dict(confirm=True),status=403)
            api(t,route,dict(ttl=1),'PUT',403)
            if t!=admin:api(t,'users',account('extra'),status=403)
        users=api(owner,'users')
        assert len(users)==4 and all(not any('password' in k for k in u) for u in users)
        api(tokens[-1],'me/profile',dict(display_name='Ops'),'PUT')
        assert next(x for x in api(owner,'users') if x['role']=='operator')['display_name']=='Ops'
        for x in (0,721,True,'1',None):api(owner,route,dict(ttl=x),'PUT',400)
        assert api(owner,route,dict(ttl=2),'PUT')['ttl']==2
        assert api(owner,'system/access')['ttl']==2 and duration(owner)==43200
        tokens.append(login(info))
        assert duration(tokens[-1])==7200
        p.terminate();p.wait();p=start()
        assert api(owner,route)['ttl']==2 and duration(login(info))==7200
        api(owner,allout,dict(confirm=False),status=400)
        assert api(owner,allout,dict(confirm=True))['revoked']==4
        for t in tokens:api(t,'me',status=401)
        assert api(login(info),'me')['role']=='owner'
        print('TEAM MEMBER ROLES, LOGINS, PROFILE, LIFETIME AND LOGOUT-ALL PASSED')
    finally:
        p.terminate();p.wait()
