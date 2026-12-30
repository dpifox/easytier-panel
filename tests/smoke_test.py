from pathlib import Path
#!/usr/bin/env python3
"""End-to-end smoke test for the dependency-free deployment package."""
import base64
import hashlib
import importlib.util
import json
import os
import pathlib
import secrets
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER = ROOT / "app" / "server.py"
AGENT = ROOT / "agent" / "agent.py"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base, path, method="GET", payload=None, token=None, headers=None, content_type=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    data = None
    if payload is not None:
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
            h["Content-Type"] = content_type or "application/octet-stream"
        else:
            data = json.dumps(payload).encode()
            h["Content-Type"] = content_type or "application/json"
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8) as res:
            raw = res.read()
            try: body = json.loads(raw) if raw else {}
            except Exception: body = raw
            return res.status, dict(res.headers), body
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try: body = json.loads(raw) if raw else {}
        except Exception: body = raw
        return exc.code, dict(exc.headers), body


def main():
    with tempfile.TemporaryDirectory(prefix="etcc-smoke-") as temp:
        data = pathlib.Path(temp)
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env.update({
            "BIND_ADDR": f"127.0.0.1:{port}",
            "DATABASE_PATH": str(data / "data.db"),
            "DATABASE_MAX_SIZE_MB": "64",
            "AGENT_PACKAGES_DIR": str(data / "packages"),
            "BACKUP_DIR": str(data / "backups"),
            "JWT_SECRET": secrets.token_hex(48),
            "PUBLIC_BASE_URL": base,
        })
        proc = subprocess.Popen([sys.executable, str(SERVER)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                try:
                    status, _, _ = call(base, "/health")
                    if status == 200: break
                except Exception: pass
                time.sleep(.15)
            else: raise AssertionError("server did not start")

            assert call(base, "/api/setup-status")[2]["initialized"] is False
            status, headers, html = call(base, "/")
            assert status == 200 and b"EasyTier Control Center" in html
            assert headers.get("Content-Security-Policy") and headers.get("X-Content-Type-Options") == "nosniff"
            status, cors_headers, _ = call(base, "/api/me", method="OPTIONS", headers={"Origin":"https://evil.example"})
            assert status == 204 and "Access-Control-Allow-Origin" not in cors_headers
            status, _, js = call(base, "/static/app.js")
            assert status == 200 and b"function render" in js
            status, _, body = call(base, "/api/bootstrap", "POST", {
                "email":"owner@example.test", "display_name":"Owner",
                "password":"Smoke-Test-Strong-Password-2026", "team_name":"Smoke Team"
            })
            assert status == 201, body
            owner = body["token"]
            assert call(base, "/api/me", token=owner)[2]["role"] == "owner"

            status, _, body = call(base, "/api/networks", "POST", {"name":"Office","network_name":"office-main","description":"smoke","cidr":"10.145.0.0/24"}, owner)
            assert status == 201, body
            network_id = body["id"]
            # Exercise the original unmanaged database path for existing deployments.
            with sqlite3.connect(env["DATABASE_PATH"]) as db:
                db.execute("UPDATE networks SET cidr='',network_secret=''")
            status, _, network_rows = call(base, "/api/networks", token=owner)
            assert status == 200 and network_rows[0]["network_name"] == "office-main" and network_rows[0]["description"] == "smoke"
            status, _, body = call(base, "/api/machines", "POST", {"name":"node-01"}, owner)
            assert status == 201, body
            machine_id = body["id"]
            status, _, body = call(base, f"/api/networks/{network_id}/instances", "POST", {"machine_id":machine_id,"instance_name":"office-node"}, owner)
            assert status == 201, body
            instance_id = body["id"]
            status, _, network_b = call(base, "/api/networks", "POST", {"name":"Lab","network_name":"lab-main","cidr":"10.146.0.0/24"}, owner)
            assert status == 201, network_b
            network_b_id = network_b["id"]
            with sqlite3.connect(env["DATABASE_PATH"]) as db:
                db.execute("UPDATE networks SET cidr='',network_secret=''")
            status, _, network_rows = call(base, "/api/networks", token=owner)
            assert status == 200 and next(n for n in network_rows if n["id"]==network_b_id)["network_name"] == "lab-main"
            status, _, instance_b = call(base, f"/api/networks/{network_b_id}/instances", "POST", {"machine_id":machine_id,"instance_name":"lab-node"}, owner)
            assert status == 201, instance_b
            instance_b_id = instance_b["id"]

            status, _, lan = call(base, "/api/lan-segments", "POST", {"network_id":network_id,"gateway_instance_id":instance_id,"name":"Office LAN","cidr":"192.168.10.0/24","mapped_cidr":"10.10.10.0/24","notes":"smoke LAN"}, owner)
            assert status == 201, lan
            lan_id = lan["id"]
            status, _, duplicate_lan = call(base, "/api/lan-segments", "POST", {"network_id":network_id,"gateway_instance_id":instance_id,"name":"Office LAN","cidr":"172.20.0.0/24"}, owner)
            assert status == 409, duplicate_lan
            status, _, snippet = call(base, f"/api/lan-segments/{lan_id}/snippet", token=owner)
            assert status == 200 and "[[proxy_network]]" in snippet["toml"] and "mapped_cidr" in snippet["toml"]
            status, _, overlap = call(base, "/api/lan-segments", "POST", {"network_id":network_id,"gateway_instance_id":instance_id,"name":"Overlap LAN","cidr":"192.168.10.128/25"}, owner)
            assert status == 409, overlap
            status, _, link = call(base, "/api/network-links", "POST", {"name":"Office to Lab","network_a_id":network_id,"network_b_id":network_b_id,"gateway_instance_a_id":instance_id,"gateway_instance_b_id":instance_b_id,"policy":"allowlist","allowed_cidrs":["192.168.10.0/24"]}, owner)
            assert status == 201 and link["status"] == "design_only", link
            link_id = link["id"]
            status, _, design = call(base, "/api/network-design", token=owner)
            assert status == 200 and len(design["lan_segments"]) == 1 and len(design["network_links"]) == 1

            toml_text = '[network_identity]\nnetwork_name = "office-main"\nnetwork_secret = "test-secret"\n'
            status, _, body = call(base, f"/api/instances/{instance_id}/config", "PUT", {"toml":toml_text}, owner)
            assert status == 200 and body["config_version"] == 1, body
            status, _, body = call(base, f"/api/instances/{instance_id}/config", "PUT", {"toml":"[broken\n"}, owner)
            assert status == 400, body

            package_path = data / "agent.tar.gz"
            with tarfile.open(package_path, "w:gz") as tf:
                wrapper = b"#!/usr/bin/env bash\nexit 0\n"
                agent_bytes = AGENT.read_bytes()
                core_bytes = b"#!/usr/bin/env bash\necho 'easytier-core 2.6.4'\n"
                cli_bytes = b"#!/usr/bin/env bash\necho 'easytier-cli 2.6.4'\n"
                manifest = json.dumps({"version":"0.8.0","target":"x86_64-unknown-linux-gnu","has_core":True,"has_cli":True,"core_version":"easytier-core 2.6.4","cli_version":"easytier-cli 2.6.4","core_sha256":hashlib.sha256(core_bytes).hexdigest(),"cli_sha256":hashlib.sha256(cli_bytes).hexdigest()}).encode()
                for name, content, mode in (("easytier-agent/bin/easytier-agent",wrapper,0o755),("easytier-agent/agent.py",agent_bytes,0o644),("easytier-agent/bin/easytier-core",core_bytes,0o755),("easytier-agent/bin/easytier-cli",cli_bytes,0o755),("easytier-agent/manifest.json",manifest,0o644)):
                    import io
                    info = tarfile.TarInfo(name); info.size=len(content); info.mode=mode
                    tf.addfile(info,io.BytesIO(content))
            boundary = "----Smoke" + uuid.uuid4().hex
            pkg = package_path.read_bytes()
            chunks = []
            for name, value in (("version","0.8.0"),("target","x86_64-unknown-linux-gnu")):
                chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
            chunks.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"agent.tar.gz\"\r\nContent-Type: application/gzip\r\n\r\n".encode()+pkg+b"\r\n")
            chunks.append(f"--{boundary}--\r\n".encode())
            req = urllib.request.Request(base+"/api/agent-packages",data=b"".join(chunks),headers={"Authorization":"Bearer "+owner,"Content-Type":f"multipart/form-data; boundary={boundary}"},method="POST")
            with urllib.request.urlopen(req,timeout=10) as res:
                upload = json.loads(res.read())
                assert res.status == 201
            assert upload["sha256"] == hashlib.sha256(pkg).hexdigest() and upload["has_core"] and upload["has_cli"]
            # A manifest with an incorrect binary hash must be rejected.
            bad_path = Path(temp) / "bad-hash.tar.gz"
            bad_manifest = json.dumps({"version":"0.8.0-bad","target":"x86_64-unknown-linux-gnu","has_core":True,"has_cli":True,"core_version":"easytier-core 2.6.4","cli_version":"easytier-cli 2.6.4","core_sha256":"0"*64,"cli_sha256":hashlib.sha256(cli_bytes).hexdigest()}).encode()
            with tarfile.open(bad_path,"w:gz") as tf:
                import io
                for name, content, mode in (("easytier-agent/bin/easytier-agent",wrapper,0o755),("easytier-agent/agent.py",agent_bytes,0o644),("easytier-agent/bin/easytier-core",core_bytes,0o755),("easytier-agent/bin/easytier-cli",cli_bytes,0o755),("easytier-agent/manifest.json",bad_manifest,0o644)):
                    info=tarfile.TarInfo(name);info.size=len(content);info.mode=mode;tf.addfile(info,io.BytesIO(content))
            bad_data=bad_path.read_bytes()
            bad_fields=[("version","0.8.0-bad"),("target","x86_64-unknown-linux-gnu")]
            bad_parts=[]
            for name,value in bad_fields: bad_parts.extend([f"--{boundary}\r\n".encode(),f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),value.encode()+b"\r\n"])
            bad_parts.extend([f"--{boundary}\r\n".encode(),b'Content-Disposition: form-data; name="package"; filename="bad-hash.tar.gz"\r\nContent-Type: application/gzip\r\n\r\n',bad_data,b"\r\n",f"--{boundary}--\r\n".encode()])
            bad_status,_,_=call(base,"/api/agent-packages","POST",payload=b"".join(bad_parts),token=owner,content_type=f"multipart/form-data; boundary={boundary}")
            assert bad_status == 400, bad_status
            # Symbolic links are not allowed in uploaded Agent archives.
            link_path=Path(temp)/"symlink.tar.gz"
            with tarfile.open(link_path,"w:gz") as tf:
                import io
                for name,content in (("easytier-agent/bin/easytier-agent",wrapper),("easytier-agent/agent.py",agent_bytes)):
                    info=tarfile.TarInfo(name);info.size=len(content);tf.addfile(info,io.BytesIO(content))
                link_info=tarfile.TarInfo("easytier-agent/bin/escape");link_info.type=tarfile.SYMTYPE;link_info.linkname="/etc/passwd";tf.addfile(link_info)
            link_data=link_path.read_bytes()
            link_fields=[("version","0.8.0-symlink"),("target","x86_64-unknown-linux-gnu")]
            link_parts=[]
            for name,value in link_fields: link_parts.extend([f"--{boundary}\r\n".encode(),f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),value.encode()+b"\r\n"])
            link_parts.extend([f"--{boundary}\r\n".encode(),b'Content-Disposition: form-data; name="package"; filename="symlink.tar.gz"\r\nContent-Type: application/gzip\r\n\r\n',link_data,b"\r\n",f"--{boundary}--\r\n".encode()])
            link_status,_,_=call(base,"/api/agent-packages","POST",payload=b"".join(link_parts),token=owner,content_type=f"multipart/form-data; boundary={boundary}")
            assert link_status == 400, link_status
            status, _, package_rows = call(base,"/api/agent-packages",token=owner)
            assert status == 200
            assert any(row["source"] == "uploaded" and row["core_version"] == "easytier-core 2.6.4" for row in package_rows)

            status, _, link = call(base,f"/api/machines/{machine_id}/install-link","POST",{},owner)
            assert status == 200, link
            token_value = link["install_url"].split("token=",1)[1]
            status, _, script = call(base,"/install.sh?token="+token_value)
            assert status == 200 and b'hashlib.file_digest' in script and b'mktemp -d' not in script
            assets=json.loads(script.split(b"\nINSTALL_ASSETS=",1)[1].splitlines()[0])
            status, _, removal = call(base,"/uninstall.sh")
            assert call(base,"/api/agent-uninstall")[0]==401
            assert link["uninstall_url"]==base+"/uninstall.sh"
            assert call(base,"/api/agent-uninstall",token=owner)[2]["command"]=="curl -fsSL '"+base+"/uninstall.sh' | sudo bash"
            assert status==200 and base64.b64decode(assets["uninstall.sh"])==removal and token_value.encode() not in removal
            assert b"ETCC_AGENT" in removal and b"config" in removal
            subprocess.run(["bash","-n"],input=removal,check=True)
            pathlib.Path(temp,"install.sh").write_bytes(script)
            subprocess.run(["bash","-n",str(pathlib.Path(temp,"install.sh"))],check=True)
            active = next(row for row in package_rows if row["target"] == "x86_64-unknown-linux-gnu" and row["active"])
            assert active["sha256"].encode() in script
            status, headers, downloaded = call(base,f"/agent/v1/install/package?target=x86_64-unknown-linux-gnu&sha256={active['sha256']}&token={token_value}")
            assert status == 200 and hashlib.sha256(downloaded).hexdigest() == headers["X-Checksum-Sha256"]

            status, _, paired = call(base,"/agent/v1/pair","POST",{"pairing_code":token_value,"hostname":"node-01","os":"linux","agent_version":"0.8.0"})
            assert status == 200, paired
            agent_token = paired["agent_token"]
            peers = [{"peer_id":"1002","ipv4":"10.144.144.2/24","hostname":"peer-2","next_hop_peer_id":"1002","cost":1,"mode":"p2p","tunnel_type":"udp","nat_type":"FullCone","latency_ms":12.5,"loss_rate":0.0,"rx_bytes":4096,"tx_bytes":2048,"rx_packets":30,"tx_packets":20,"version":"2.7.0"}]
            heartbeat = {"hostname":"node-01","os":"linux","agent_version":"0.8.0","core_version":"easytier-core 2.6.4","cli_version":"easytier-cli 2.6.4","core_running":True,"instances":[{"instance_id":instance_id,"instance_name":"office-node","state":"running","virtual_ipv4":"10.144.144.1/24","node_peer_id":"1001","telemetry_status":"ok","rx_bytes":4096,"tx_bytes":2048,"peers":peers}]}
            status, _, body = call(base,"/agent/v1/heartbeat","POST",heartbeat,agent_token)
            assert status == 200, body
            time.sleep(.2)
            heartbeat["instances"][0]["rx_bytes"] = 8192
            heartbeat["instances"][0]["tx_bytes"] = 4096
            peers[0]["rx_bytes"] = 8192
            heartbeat["instances"][0]["peers"] = peers
            call(base,"/agent/v1/heartbeat","POST",heartbeat,agent_token)
            status, _, traffic = call(base,f"/api/instances/{instance_id}/traffic",token=owner)
            assert status == 200 and len(traffic) >= 2, traffic
            assert instance_id in {row["id"] for row in call(base, "/api/instances", token=owner)[2]}
            status, _, runtime = call(base, "/api/system/easytier", token=owner)
            assert status == 200 and not runtime["enabled"] and runtime["channel"] == "stable"
            status, _, runtime = call(base, "/api/system/easytier", "PUT", {"enabled": False, "channel": "preview"}, owner)
            assert status == 200 and runtime["channel"] == "preview"
            assert call(base, "/api/system/easytier", "PUT", {"enabled": "false", "channel": "preview"}, owner)[0] == 400
            status, _, peers_out = call(base,f"/api/instances/{instance_id}/peers",token=owner)
            assert status == 200 and peers_out[0]["mode"] == "p2p", peers_out
            status, _, topo = call(base,"/api/topology",token=owner)
            office_topology = next(n for n in topo if n["id"] == network_id)
            assert status == 200 and office_topology["instances"][0]["peers"] and len(office_topology["lan_segments"]) == 1, topo
            status, _, machine_rows = call(base,"/api/machines",token=owner)
            assert status == 200 and machine_rows[0]["cli_version"] == "easytier-cli 2.6.4", machine_rows

            # The original design has no LAN on side B and a mapped CIDR on side A; applying must be rejected safely.
            status, _, rejected_apply = call(base,f"/api/network-links/{link_id}/apply","POST",{},owner)
            assert status == 400, rejected_apply
            status, _, _ = call(base,f"/api/network-links/{link_id}","DELETE",{},owner)
            assert status == 200

            endpoint=f"/api/instances/{instance_id}"
            def claim(expected_force):
                cmd=call(base,"/agent/v1/commands/next",token=agent_token)[2]["command"]
                assert cmd["command_type"]=="deploy_config" and cmd["payload"]["force"]==expected_force,cmd
                assert call(base,f"/agent/v1/commands/{cmd['id']}/result","POST",{"status":"succeeded"},agent_token)[0]==200
            claim(False)
            assert call(base,endpoint+"/config",token=owner)[2]["simple"]["network_identity"]["network_name"]=="office-main"
            assert call(base,endpoint+"/config","PUT",{"toml":toml_text,"base_version":0},owner)[0]==409
            assert call(base,endpoint+"/config","PUT",{"toml":toml_text},owner)[2]["deployment_status"]=="unchanged"
            assert call(base,endpoint+"/deploy","POST",{"base_version":1},owner)[0]==202
            claim(True)
            # Build a second, non-overlapping same-host pair for the real apply/remove command lifecycle.
            status, _, a2 = call(base,f"/api/networks/{network_id}/instances","POST",{"machine_id":machine_id,"instance_name":"office-bridge"},owner)
            assert status == 201, a2
            status, _, b2 = call(base,f"/api/networks/{network_b_id}/instances","POST",{"machine_id":machine_id,"instance_name":"lab-bridge"},owner)
            assert status == 201, b2
            a2_id, b2_id = a2["id"], b2["id"]
            status, _, lan_a2 = call(base,"/api/lan-segments","POST",{"network_id":network_id,"gateway_instance_id":a2_id,"name":"Office bridge LAN","cidr":"192.168.11.0/24"},owner)
            assert status == 201, lan_a2
            status, _, lan_b2 = call(base,"/api/lan-segments","POST",{"network_id":network_b_id,"gateway_instance_id":b2_id,"name":"Lab bridge LAN","cidr":"192.168.20.0/24"},owner)
            assert status == 201, lan_b2
            original_a2 = 'ipv4 = "10.145.0.1/24"\n\n[network_identity]\nnetwork_name = "office-main"\nnetwork_secret = "test-a"\n\n[flags]\ndev_name = "et-office-b"\n'
            original_b2 = 'ipv4 = "10.146.0.1/24"\n\n[network_identity]\nnetwork_name = "lab-main"\nnetwork_secret = "test-b"\n\n[flags]\ndev_name = "et-lab-b"\n'
            status, _, saved_a2 = call(base,f"/api/instances/{a2_id}/config","PUT",{"toml":original_a2},owner)
            assert status == 200, saved_a2
            status, _, saved_b2 = call(base,f"/api/instances/{b2_id}/config","PUT",{"toml":original_b2},owner)
            assert status == 200, saved_b2
            claim(False)
            claim(False)
            status, _, link2 = call(base,"/api/network-links","POST",{"name":"Office bridge to Lab","network_a_id":network_id,"network_b_id":network_b_id,"gateway_instance_a_id":a2_id,"gateway_instance_b_id":b2_id,"policy":"allowlist","allowed_cidrs":["192.168.11.0/24"]},owner)
            assert status == 201, link2
            link2_id = link2["id"]
            link_id = link2_id
            status, _, queued_link = call(base,f"/api/network-links/{link2_id}/apply","POST",{},owner)
            assert status == 202, queued_link
            status, _, link_command = call(base,"/agent/v1/commands/next",token=agent_token)
            command = link_command.get("command") or {}
            assert status == 200 and command.get("command_type") == "apply_network_link", link_command
            command_payload = command["payload"]
            assert "proxy_forward_by_system = true" in command_payload["applied_a_toml"]
            assert 'cidr = "10.146.0.0/24"' in command_payload["applied_a_toml"]
            status, _, _ = call(base,f"/agent/v1/commands/{command['id']}/result","POST",{"status":"succeeded","result":{"status":"applied","nft_table":"etcc_test"}},agent_token)
            assert status == 200
            status, _, active_cfg_edit = call(base,f"/api/instances/{a2_id}/config","PUT",{"toml":original_a2},owner)
            assert status == 409, active_cfg_edit
            status, _, removed_link = call(base,f"/api/network-links/{link2_id}/remove","POST",{},owner)
            assert status == 202, removed_link
            status, _, remove_command = call(base,"/agent/v1/commands/next",token=agent_token)
            assert status == 200 and remove_command["command"]["command_type"] == "remove_network_link", remove_command
            status, _, _ = call(base,f"/agent/v1/commands/{remove_command['command']['id']}/result","POST",{"status":"succeeded","result":{"status":"removed"}},agent_token)
            assert status == 200
            status, _, restored_a2 = call(base,f"/api/instances/{a2_id}/config",token=owner)
            assert status == 200 and restored_a2["toml"] == original_a2, restored_a2
            status, _, design_after_remove = call(base,"/api/network-design",token=owner)
            assert status == 200 and next(x for x in design_after_remove["network_links"] if x["id"]==link2_id)["status"] == "removed"
            status, _, _ = call(base,f"/api/network-links/{link2_id}","DELETE",{},owner)
            assert status == 200

            status, _, queued = call(base,f"/api/machines/{machine_id}/actions","POST",{"action":"restart_core"},owner)
            assert status == 202, queued
            status, _, command = call(base,"/agent/v1/commands/next",token=agent_token)
            assert status == 200 and command["command"]["command_type"] == "restart_core", command
            status, _, _ = call(base,f"/agent/v1/commands/{command['command']['id']}/result","POST",{"status":"succeeded","result":{"status":"restarted"}},agent_token)
            assert status == 200

            status, _, created = call(base,"/api/users","POST",{"email":"viewer@example.test","display_name":"Viewer","password":"Viewer-Strong-Password-2026","role":"viewer"},owner)
            assert status == 201, created
            status, _, users = call(base,"/api/users",token=owner)
            assert status == 200 and len(users)==2
            status, _, viewer_login = call(base,"/api/auth/login","POST",{"email":"viewer@example.test","password":"Viewer-Strong-Password-2026"})
            viewer = viewer_login["token"]
            status, _, denied = call(base,"/api/networks","POST",{"name":"Nope","network_name":"nope"},viewer)
            assert status == 403, denied
            status, _, denied_lan = call(base,"/api/lan-segments","POST",{"network_id":network_id,"gateway_instance_id":instance_id,"name":"Viewer LAN","cidr":"172.20.0.0/24"},viewer)
            assert status == 403, denied_lan
            status, _, storage = call(base,"/api/system/storage",token=owner)
            assert status == 200 and storage["database_limit_bytes"] == 64*1024*1024
            status, _, _ = call(base,"/api/machines",token=owner)
            assert status == 200
            status, _, _ = call(base,f"/api/lan-segments/{lan_id}","DELETE",{},owner)
            assert status == 200
            # An IP-wide block survives changes of login name, without blocking other clients.
            for attempt in range(1, 9):
                status, _, result = call(base,"/api/auth/login","POST",{"email":f"blocked{attempt}@example.test","password":"wrong"},
                                         headers={"X-Forwarded-For":"192.0.2.40"})
                assert status == (429 if attempt == 8 else 401), result
                assert bool(result.get("captcha")) == (3 <= attempt < 8)
            status, _, limited = call(base,"/api/auth/login","POST",{"email":"blocked@example.test","password":"wrong"},
                                      headers={"X-Forwarded-For":"192.0.2.40"})
            assert status == 429, limited
            status, _, _ = call(base,"/api/me/password","POST",{"old_password":"Smoke-Test-Strong-Password-2026","new_password":"Smoke-Test-New-Password-2026"},owner)
            assert status == 200
            status, _, revoked = call(base,"/api/me",token=owner)
            assert status == 401, revoked
            status, _, relogin = call(base,"/api/auth/login","POST",{"email":"owner@example.test","password":"Smoke-Test-New-Password-2026"})
            assert status == 200 and relogin.get("token"), relogin
            print("SMOKE TEST PASSED: auth hardening, RBAC, network/host/instance, LAN and interconnect design, TOML, Core/CLI package manifest, one-time pairing, heartbeat, telemetry, topology, command queue, storage and session revocation.")
        finally:
            proc.terminate()
            try: proc.wait(timeout=5)
            except subprocess.TimeoutExpired: proc.kill()

    # Agent parser and config normalization tests.
    spec = importlib.util.spec_from_file_location("etcc_agent", AGENT)
    module = importlib.util.module_from_spec(spec); sys.modules[spec.name]=module; spec.loader.exec_module(module)
    snapshot = module.parse_runtime_snapshot({
        "node_info":{"peer_id":1001,"ipv4_addr":"10.144.144.1/24"},
        "peer_routes":[{"route":{"peer_id":1002,"ipv4_addr":"10.144.144.2/24","next_hop_peer_id":1002,"cost":1,"path_latency":15,"hostname":"peer-2","version":"2.7.0"},"peer":{"conns":[{"is_closed":False,"stats":{"rx_bytes":10,"tx_bytes":20,"rx_packets":1,"tx_packets":2,"latency_us":1000},"loss_rate":0.0,"tunnel":{"tunnel_type":"udp"}}],"directly_connected_conns":[{}]}}]
    })
    assert snapshot["node_peer_id"] == "1001" and snapshot["rx_bytes"] == 10 and snapshot["peers"][0]["mode"] == "p2p"
    normalized = module.normalize_config('[flags]\nlatency_first = true\n','12345678-1234-1234-1234-123456789abc','node-a')
    assert 'instance_id =' in normalized and 'latency_first = true' in normalized
    nested = module.normalize_config('[flags]\ninstance_name = "nested-value"\nlatency_first = true\n','12345678-1234-1234-1234-123456789abc','node-a')
    assert 'instance_name = "nested-value"' in nested
    print("AGENT TEST PASSED: RPC route parsing and TOML instance identity injection.")


if __name__ == "__main__":
    main()
