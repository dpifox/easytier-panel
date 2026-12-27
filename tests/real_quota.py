"""Run with a matched Core and CLI to verify actual multi-instance suspension."""
import sys, socket, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"agent"))
import agent
agent.CORE_BIN,agent.CLI_BIN = [Path(x).resolve() for x in sys.argv[1:]]
with tempfile.TemporaryDirectory() as tmp:
    agent.STATE_DIR = Path(tmp)/"state"
    agent.CONFIG_DIR = Path(tmp)/"configs"
    agent.STATE_DIR.mkdir()
    agent.CONFIG_DIR.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        agent.RPC_PORTAL="127.0.0.1:"+str(sock.getsockname()[1])
    for name in ("alpha","beta"):
        (agent.CONFIG_DIR/(name+".toml")).write_text(f'''instance_name="{name}"
listeners=[]
[network_identity]
network_name="{name}"
network_secret="test-only"
[flags]
no_tun=true
disable_p2p=true
''')
    proc=None
    try:
        proc=agent.start_core(None)
        def check(expected):
            rows=agent.collect_instances(agent.core_is_running(proc))
            assert {x['instance_name'] for x in rows if x['telemetry_status']=='ok'}==set(expected),rows
            for name in set(('alpha','beta'))-set(expected):
                try: agent.query_runtime(agent.CLI_BIN,name)
                except RuntimeError: pass
                else: raise AssertionError('Paused instance still available')
        check(['alpha','beta'])
        proc=agent.reconcile_quota(proc,dict(all=False,instances=['alpha']))
        check(['beta'])
        proc=agent.reconcile_quota(proc,dict(all=False,instances=[],detached=['beta']))
        check(['alpha'])
        proc=agent.reconcile_quota(proc,dict(all=True,instances=['alpha']))
        assert not proc
        proc=agent.reconcile_quota(proc,dict(all=False,instances=[]))
        check(['alpha','beta'])
        proc,_=agent.execute_command(proc,{"command_type":"stop_core"})
        for flag in [True,False]:
            proc=agent.reconcile_quota(proc,dict(all=flag,instances=[]))
            assert not proc
        print('REAL MULTI-INSTANCE QUOTA TEST PASSED')
    finally:
        agent.stop_core(proc)
