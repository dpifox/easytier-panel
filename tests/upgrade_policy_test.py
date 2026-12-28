"""Version comparisons, staged package validation and safe retention."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"agent"))
import agent

v=agent.release_version
decide=agent.runtime_action
target=v("v2.6.4")
assert v("easytier-cli 2.6.4-8428a89d")==target
assert v("v2.6.4-rc.1") < v("v2.6.4-rc.10") < target < v("v2.10.0")
assert decide("2.6.4", "2.6.4", target, False)=="unchanged"
assert decide("2.6.3", "2.6.3", target, False)=="updated"
assert decide(None, "2.6.4", target, False)=="updated"
assert decide("2.6.4", "2.7.0", target, False)=="newer"
assert decide("2.7.0", "2.7.0", target, True)=="forced"
assert decide("2.6.4", "2.6.4", target, True)=="forced"
assert decide("2.6.4", "2.6.4", None, False)=="unavailable"
try:decide(None,None,None,True)
except ValueError:pass
else:raise AssertionError("force without a package")

with tempfile.TemporaryDirectory() as directory:
    root=Path(directory)
    current=root/"current.json"
    current.write_text(json.dumps(dict(runtime="runtime-b")))
    agent.UPDATES=root
    active=root/"runtime-b"
    active.mkdir()
    for binary in agent.runtime_paths("runtime-b"):
        binary.write_text("#!/bin/sh\necho 2.6.3\n")
        binary.chmod(0o700)
    agent.CORE_BIN,agent.CLI_BIN=agent.runtime_paths("runtime-b")
    plan=dict(packages={agent.linux_target():dict(core="2.6.4",cli="2.6.4",sha256=hashlib.sha256(b"expected").hexdigest())})
    with patch.object(agent,"upgrade_get",return_value=io.BytesIO(b"damaged")):
        try:agent.prepare_runtime(dict(id="example"),plan,False,"test-token")
        except ValueError as error:assert "SHA-256" in str(error)
        else:raise AssertionError("damaged package accepted")
    assert all("2.6.3" in path.read_text() for path in active.iterdir())
    assert json.loads(current.read_bytes())["runtime"]=="runtime-b"
    with patch.object(agent,"upgrade_get",return_value=io.BytesIO(b'{"proof":"wrong"}')):
        try:agent.check_panel(dict(panel_url="https://new.example.test",proof="expected"),"example")
        except ValueError:pass
        else:raise AssertionError("wrong panel accepted")
print("UPGRADE POLICY TEST PASSED")
