"""Usage: python3 tests/upgrade_from_107.py /path/to/extracted/v1.0.7"""
from pathlib import Path
import subprocess,sys,tempfile,sqlite3
from smoke_test import ROOT,free_port,call
old=Path(sys.argv[1]).resolve()
assert (old/'VERSION').read_text().splitlines()[0].endswith('v1.0.7')
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    folder=d/'panel'
    port=free_port()
    base=f'http://127.0.0.1:{port}'
    password='Local-only-upgrade-2027'
    def script(path,*args,answer=''):
        subprocess.run(['bash',path,*map(str,args)],cwd=d,input=answer,text=True,check=True)
    token=None
    def req(path,data=None):
        code,_,obj=call(base,path,'GET' if data is None else 'POST',data,token)
        assert code in (200,201),(path,code)
        return obj
    script(old/'install.sh','--dir',folder,'--no-autostart','--manual',port,base,answer=password+'\n')
    try:
        assert req('/health')['version']=='1.0.7'
        token=req('/api/auth/login',dict(username='admin',password=password))['token']
        net=req('/api/networks',dict(name='Original',network_name='original',cidr='10.44.2.0/24'))['id']
        mid=req('/api/machines',dict(name='Original node'))['id']
        iid=req('/api/networks/'+net+'/instances',dict(machine_id=mid))['id']
        text=req('/api/instances/'+iid+'/config')['toml']
        script(ROOT/'scripts/upgrade.sh','--dir',folder,'--no-autostart')
        assert req('/health')['version']=='1.2.0'
        token=req('/api/auth/login',dict(username='admin',password=password))['token']
        assert req('/api/machines')[0]['id']==mid and req('/api/networks')[0]['id']==net
        assert req('/api/instances/'+iid+'/config')['toml']==text
        assert req('/api/quality')['nodes'][iid]['virtual_ipv4']=='10.44.2.1/24'
        assert req('/api/networks/'+net+'/control')['profile']=={}
        assert b'qualityPage' in req('/static/operations.js')
        assert list((folder/'data/backups').glob('*.db'))
        with sqlite3.connect(folder/'data/data.db') as con:
            assert con.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            assert not con.execute('PRAGMA foreign_key_check').fetchall()
        print('V1.0.7 UPGRADE PASSED: login, original team, machine, network, IP, config, backup, FK and SQLite integrity')
    finally:
        script(folder/'stop.sh')
