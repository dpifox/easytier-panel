"""Offline Windows layout test. Host task scheduler and ACL commands are simulated."""
import sys,os,base64,json,codecs,io,hashlib,zipfile,platform,tempfile
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,'agent')
import windows as w
codecs.register(lambda name: codecs.lookup('utf-8') if name=='mbcs' else None)
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    w.ROOT=d/'Program Files'/'EasyTier-Agent'
    w.ROOT.parent.mkdir()
    sentinel=w.ROOT.parent/'other-program'
    sentinel.write_text('unchanged')
    def metadata():
        return [(item.st_uid,item.st_gid,item.st_ino,item.st_mode) for item in (w.ROOT.parent.stat(),sentinel.stat())]
    before=metadata()
    def acl(args,check):
        assert check and args[0]==w.SYSTEM/'icacls.exe' and args[1]==w.ROOT and '/T' not in args

    w.STATE=w.ROOT/'state'
    w.STOP=w.STATE/'stop.request'
    w.REQUEST=w.STATE/'retire.request'
    w.MARK=w.ROOT/'.etcc-agent'
    w.SYSTEM=d
    cache=d/'package.zip'
    with zipfile.ZipFile(cache,'w') as z:
        for item in (*w.EXES,'wintun.dll','driver.sys'):
            z.writestr('et/'+item,'data')
    sha=hashlib.sha256(cache.read_bytes()).hexdigest()
    data=dict(files={k:base64.b64encode((Path('agent')/k).read_bytes()).decode() for k in ['windows.py','agent.py','ws.zip']},id='example',base='https://test.invalid',code='temporary_code')
    task='absent'
    def ps(code):
        global task
        if 'Get-ScheduledTask' in code:return task.encode()
        if 'Unregister-ScheduledTask' in code:task='absent';return b''
        if 'Register-ScheduledTask' in code:
            assert 'AtStartup' in code and "'SYSTEM'" in code
            task='running'
            return b''
        raise AssertionError(code)
    def wait(sec):
        global task
        if w.STOP.is_file():task='stopped'
    old=Path.cwd()
    with patch.object(sys,'executable',str(w.ROOT.parent/'Python 311'/'python.exe')),patch.object(w,'ps',ps),patch.object(w.subprocess,'run',side_effect=acl),patch.object(w.time,'sleep',wait),patch.dict(w.ASSETS,{platform.machine().upper():('x86_64',sha)}),patch.dict(os.environ,ETCC_WINDOWS_ZIP=str(cache)):
        w.install(data)
        assert w.task_name()=='easytier-panel-Agent'
        record=json.loads(w.MARK.read_bytes())
        del record['task']
        w.MARK.write_text(json.dumps(record))
        assert w.task_name()=='ETCC-EasyTier-Agent'
        (w.ROOT/'config/a.toml').write_text('test')
        (w.STATE/'agent.token').write_text('test')
        try:w.install(dict(data,id='other'))
        except RuntimeError:pass
        else:raise AssertionError('ID mismatch accepted')
        w.install(dict(data,code='second'))
        assert (w.ROOT/'config/a.toml').read_text()=='test' and (w.STATE/'agent.token').read_text()=='test'
        assert json.loads((w.ROOT/'agent.json').read_bytes())['ET_PANEL_PAIRING_CODE']=='second'
        env=w.agent_environment()
        assert env['ET_DYNAMIC_REMOVE']=='1'
        current=w.ROOT/'updates/current.json'
        current.write_text(json.dumps(dict(settings=dict(ET_PANEL_URL='https://new.example.test'))))
        w.REQUEST.touch()
        with patch.object(w,'retire') as retire:
            w.run()
            retire.assert_called_once_with('https://new.example.test')
        w.REQUEST.unlink()
        current.unlink()
        for key in ('HOME','APPDATA','LOCALAPPDATA','USERPROFILE','TEMP','TMP','TMPDIR','XDG_CONFIG_HOME',
                    'XDG_DATA_HOME','XDG_CACHE_HOME','XDG_STATE_HOME','ET_AGENT_CONFIG_DIR','ET_AGENT_STATE_DIR'):
            assert Path(env[key]).is_relative_to(w.ROOT)
        assert metadata()==before
        (w.STATE/'link').symlink_to(sentinel)
        try:w.owner()
        except RuntimeError:pass
        else:raise AssertionError('linked state accepted')
        (w.STATE/'link').unlink()
        assert (w.ROOT/'uninstall.cmd').is_file() and task=='running' and not w.STOP.exists()
        with patch('builtins.input',return_value='DELETE'):w.cleanup(True)
        assert task=='absent' and not w.ROOT.exists()
        assert metadata()==before and sentinel.read_text()=='unchanged'
        os.chdir(old)
        print('MOCK WINDOWS TASK: INSTALL, ID, REINSTALL, STATE, STOP AND REMOVE PASSED')
