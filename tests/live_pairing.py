"""Local panel -> bundled Agent -> heartbeat. No root privileges or TUN required."""
import hashlib
import io
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from smoke_test import call, free_port, ROOT

target={"x86_64":"x86_64-unknown-linux-gnu","aarch64":"aarch64-unknown-linux-gnu",
        "armv7l":"armv7-unknown-linux-gnueabihf"}[platform.machine()]
with tempfile.TemporaryDirectory() as temp:
    d=Path(temp)
    url="http://127.0.0.1:"+str(free_port())
    panel=d/"easytier-panel"
    subprocess.run(["bash",ROOT/"install.sh","--no-autostart","--manual",url.rsplit(":",1)[1],url],
                   cwd=d,input="local-only-test-password\n",text=True,check=True)
    agent=None
    try:
        owner=call(url,"/api/auth/login","POST",dict(username="admin",password="local-only-test-password"))[2]["token"]
        mid=call(url,"/api/machines","POST",dict(name="local-agent"),owner)[2]["id"]
        link=call(url,"/api/machines/"+mid+"/install-link","POST",{},owner)[2]
        code=link["install_url"].split("token=")[1]
        script=call(url,"/install.sh?token="+code)[2].decode()
        sha=re.search(re.escape("'"+target+"') PACKAGE_SHA='")+r"([a-f0-9]{64})'",script)[1]
        raw=call(url,f"/agent/v1/install/package?target={target}&sha256={sha}&token={code}")[2]
        assert hashlib.sha256(raw).hexdigest()==sha
        node=d/"node"
        node.mkdir()
        with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
            for binary in ["agent.py","bin/easytier-core","bin/easytier-cli"]:
                path=node/Path(binary).name
                path.write_bytes(tf.extractfile("easytier-agent/"+binary).read())
                path.chmod(0o700)
        agent=subprocess.Popen([sys.executable,"-I","-B",node/"agent.py"],cwd=node,env=dict(os.environ,
            ET_PANEL_URL=url,ET_PANEL_PAIRING_CODE=code,ET_AGENT_STATE_DIR=str(node/"state"),
            ET_AGENT_CONFIG_DIR=str(node/"config"),ET_EASYTIER_CORE_BIN=str(node/"easytier-core"),
            ET_EASYTIER_CLI_BIN=str(node/"easytier-cli"),ET_AGENT_POLL_INTERVAL="2"))
        for _ in range(100):
            row=call(url,"/api/machines",token=owner)[2][0]
            if row["agent_status"]=="online":break
            time.sleep(.1)
        assert row["agent_status"]=="online" and row["agent_version"]==call(url,"/health")[2]["version"],row
        assert "2.6.4" in row["core_version"] and "2.6.4" in row["cli_version"]
        assert (node/"state/agent.token").exists() and call(url,"/install.sh?token="+code)[0]==401
        print("LIVE BUNDLED AGENT DOWNLOAD, PAIRING AND HEARTBEAT PASSED",target)
    finally:
        if agent:
            agent.terminate()
            agent.wait(timeout=10)
        subprocess.run(["bash",panel/"uninstall.sh","--yes"],check=True)
