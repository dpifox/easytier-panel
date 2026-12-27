"""Run with the paired Core and CLI paths. No TUN or outside peers required."""
import base64,json,socket,sys,tempfile,uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent'))
import agent as a
a.CORE_BIN,a.CLI_BIN=[Path(x).resolve() for x in sys.argv[1:]]
with tempfile.TemporaryDirectory() as tmp:
    a.STATE_DIR=Path(tmp)
    a.CONFIG_DIR=a.STATE_DIR/'configs'
    with socket.socket() as s:
        s.bind(('127.0.0.1',0))
        a.RPC_PORTAL='127.0.0.1:'+str(s.getsockname()[1])
    a.check_storage_paths({"file_logger":{"dir":"logs"},"credential_file":"keys/node.key"})
    for config in ({"file_logger":{"dir":"../../outside"}},{"credential_file":str(a.STATE_DIR.parent/"external.key")}):
        try:a.check_storage_paths(config)
        except ValueError:pass
        else:raise AssertionError("External storage path accepted")
    iid=str(uuid.uuid4())
    path=a.CONFIG_DIR/(iid+'.toml')
    good='listeners=[]\n[network_identity]\nnetwork_name="check"\nnetwork_secret="test"\n[flags]\nno_tun=true\ndisable_p2p=true\n'
    payload=dict(instance_id=iid,instance_name='check',config_version=1,toml=good,force=False)
    cmd=dict(command_type='deploy_config',payload=payload)
    try:
        proc,result=a.execute_command(None,cmd)
        assert result['verified']
        previous=path.read_bytes()
        payload['toml']='listeners = 123\n'
        try:a.execute_command(proc,cmd)
        except RuntimeError:pass
        else:raise AssertionError('bad config accepted')
        assert a.core_is_running(proc) and previous==path.read_bytes()
        payload['toml']=good.replace('test','replacement')
        probe=a.check_started
        def failed_probe(proc,name):
            proc.kill()
            proc.wait()
            probe(proc,name)
        a.check_started=failed_probe
        try:a.execute_command(proc,cmd)
        except RuntimeError as exc:assert '撤销' in str(exc),exc
        else:raise AssertionError('crash not detected')
        a.check_started=probe
        assert path.read_bytes()==previous
        a.query_runtime(a.CLI_BIN,'check')
        proc,_=a.execute_command(a.LAST_STARTED,dict(command_type='stop_core'))
        try:a.execute_command(proc,cmd)
        except RuntimeError as exc:assert '手动停止' in str(exc)
        else:raise AssertionError('manual stop ignored')
        path.write_text('bad = [')
        payload['force']=True
        proc,result=a.execute_command(None,cmd)
        assert result['verified'] and not (a.STATE_DIR/'manual-stop').exists()
        a.stop_core(proc)
        (a.STATE_DIR/'deploy-pending.json').write_text(json.dumps(dict(id=iid,previous=base64.b64encode(previous).decode())))
        a.recover_deployment()
        assert path.read_bytes()==previous
        print('REAL RECOVERY TEST PASSED')
    finally:a.stop_core(a.LAST_STARTED)
