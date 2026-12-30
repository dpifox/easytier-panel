import importlib.util
import json
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "agent" / "agent.py"
spec = importlib.util.spec_from_file_location("etcc_network_agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class FakeSystem:
    def __init__(self):
        self.routes = {}
        self.tables = {}
        self.ip_forward = "0"
        self.lan_routes = {
            "192.168.11.1": "eth-office",
            "192.168.20.1": "eth-lab",
        }
        self.nft_scripts = {}

    def run(self, args, input_text=None, timeout=15, check=True):
        command = args[0]
        stdout = ""
        stderr = ""
        code = 0
        if command == "ip":
            if args[1:4] == ["-j", "link", "show"]:
                name = args[-1]
                stdout = json.dumps([{"ifname": name, "flags": ["UP", "LOWER_UP"]}])
            elif args[1:4] == ["-j", "route", "get"]:
                probe = args[-1]
                if probe not in self.lan_routes:
                    code = 2
                    stderr = "unreachable"
                else:
                    stdout = json.dumps([{"dst": probe, "dev": self.lan_routes[probe], "prefsrc": "192.0.2.10"}])
            elif args[1:5] == ["-j", "route", "show", "exact"]:
                cidr = args[5]
                route = self.routes.get(cidr)
                stdout = json.dumps([route] if route else [])
            elif args[1:3] == ["route", "add"]:
                cidr, dev = args[3], args[5]
                if cidr in self.routes:
                    code = 2
                    stderr = "File exists"
                else:
                    self.routes[cidr] = {"dst": cidr, "dev": dev, "metric": 42760}
            elif args[1:3] == ["route", "del"]:
                cidr = args[3]
                self.routes.pop(cidr, None)
            else:
                code = 2
                stderr = "unsupported fake ip command"
        elif command == "sysctl":
            if args[1:3] == ["-n", "net.ipv4.ip_forward"]:
                stdout = self.ip_forward + "\n"
            elif args[1] == "-w":
                self.ip_forward = args[2].split("=", 1)[1]
                stdout = args[2] + "\n"
            else:
                code = 2
                stderr = "unsupported fake sysctl command"
        elif command == "nft":
            if args[1:3] == ["list", "table"]:
                table = args[-1]
                if table in self.tables:
                    stdout = self.tables[table]
                else:
                    code = 1
                    stderr = "No such file or directory"
            elif args[1:3] == ["delete", "table"]:
                self.tables.pop(args[-1], None)
            elif args[1:3] == ["-f", "-"]:
                script = input_text or ""
                import re
                for table in re.findall(r"delete table inet (etcc_[0-9a-f]{12})", script):
                    self.tables.pop(table, None)
                found = re.search(r"table inet (etcc_[0-9a-f]{12})", script)
                if found:
                    table = found.group(1)
                    self.tables[table] = script
                    self.nft_scripts[table] = script
            else:
                code = 2
                stderr = "unsupported fake nft command"
        else:
            code = 2
            stderr = "unknown command"
        result = SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)
        if check and code:
            raise RuntimeError(stderr)
        return result


def main():
    with tempfile.TemporaryDirectory(prefix="etcc-link-test-") as temp:
        fake = FakeSystem()
        agent.STATE_DIR = Path(temp) / "state"
        agent.system_binary = lambda name: name
        agent.run_system = fake.run
        payload = {
            "policy": "allowlist",
            "allowed_cidrs": ["192.168.11.0/24"],
            "instance_a_id": str(uuid.uuid4()),
            "instance_b_id": str(uuid.uuid4()),
            "lan_a_cidrs": ["192.168.11.0/24"],
            "lan_b_cidrs": ["192.168.20.0/24"],
            "applied_a_toml": 'ipv4 = "10.145.0.1/24"\n[flags]\ndev_name = "et-office-b"\nproxy_forward_by_system = true\n',
            "applied_b_toml": 'ipv4 = "10.146.0.1/24"\n[flags]\ndev_name = "et-lab-b"\nproxy_forward_by_system = true\n',
        }
        link_id = str(uuid.uuid4())
        state_file = agent.link_state_path(link_id)
        state = agent.apply_linux_interconnect(payload, link_id, state_file, {
            "original_a_b64": "YQ==", "original_b_b64": "Yg==",
            "applied_a_sha256": "a" * 64, "applied_b_sha256": "b" * 64,
        })
        assert state_file.is_file()
        assert fake.ip_forward == "1"
        assert fake.routes["10.145.0.0/24"]["dev"] == "et-office-b"
        assert fake.routes["10.146.0.0/24"]["dev"] == "et-lab-b"
        script = fake.nft_scripts[state["nft_table"]]
        assert "ip saddr { 192.168.11.0/24 }" in script
        assert "ct state established,related accept" in script
        assert " drop" in script
        agent.remove_linux_interconnect(state, state_file)
        assert not state_file.exists()
        assert not fake.routes
        assert not fake.tables
        assert fake.ip_forward == "0"

        isolated = dict(payload)
        isolated["policy"] = "isolated"
        isolated["allowed_cidrs"] = []
        isolated_id = str(uuid.uuid4())
        isolated_file = agent.link_state_path(isolated_id)
        isolated_state = agent.apply_linux_interconnect(isolated, isolated_id, isolated_file)
        assert fake.ip_forward == "0"
        assert not fake.routes
        assert " drop" in fake.nft_scripts[isolated_state["nft_table"]]

        full = dict(payload)
        full["policy"] = "full"
        full["allowed_cidrs"] = []
        full_id = str(uuid.uuid4())
        full_file = agent.link_state_path(full_id)
        try:
            agent.apply_linux_interconnect(full, full_id, full_file)
        except RuntimeError as exc:
            assert "already used by another active easytier-panel interconnect" in str(exc)
        else:
            raise AssertionError("Two interconnects cannot share gateway interfaces")
        full["lan_a_cidrs"] = []
        full["lan_b_cidrs"] = []
        full["applied_a_toml"] = full["applied_a_toml"].replace("10.145", "10.147").replace("et-office-b", "et-office-c")
        full["applied_b_toml"] = full["applied_b_toml"].replace("10.146", "10.148").replace("et-lab-b", "et-lab-c")
        full_state = agent.apply_linux_interconnect(full, full_id, full_file)
        assert fake.ip_forward == "1"
        agent.remove_linux_interconnect(full_state, full_file)
        assert fake.ip_forward == "0"  # isolated link must not keep global forwarding enabled
        assert isolated_file.exists()
        agent.remove_linux_interconnect(isolated_state, isolated_file)
        assert fake.ip_forward == "0" and not fake.tables

        # Exercise the Agent's config snapshot/apply/remove path without launching a real Core.
        config_dir = Path(temp) / "config"
        config_dir.mkdir()
        agent.CONFIG_DIR = config_dir
        id_a, id_b = str(uuid.uuid4()), str(uuid.uuid4())
        name_a, name_b = "office-bridge", "lab-bridge"
        raw_a = 'ipv4 = "10.145.0.1/24"\n[network_identity]\nnetwork_name = "office"\nnetwork_secret = "test-a"\n[flags]\ndev_name = "et-office-b"\n'
        raw_b = 'ipv4 = "10.146.0.1/24"\n[network_identity]\nnetwork_name = "lab"\nnetwork_secret = "test-b"\n[flags]\ndev_name = "et-lab-b"\n'
        original_a = agent.normalize_config(raw_a,id_a,name_a).encode()
        original_b = agent.normalize_config(raw_b,id_b,name_b).encode()
        path_a = config_dir / f"{id_a}.toml"; path_b = config_dir / f"{id_b}.toml"
        path_a.write_bytes(original_a); path_b.write_bytes(original_b)
        applied_a = raw_a.replace('dev_name = "et-office-b"','dev_name = "et-office-b"\nproxy_forward_by_system = true\n') + '\n[[proxy_network]]\ncidr = "10.146.0.0/24"\n[[proxy_network]]\ncidr = "192.168.20.0/24"\n'
        applied_b = raw_b.replace('dev_name = "et-lab-b"','dev_name = "et-lab-b"\nproxy_forward_by_system = true\n') + '\n[[proxy_network]]\ncidr = "10.145.0.0/24"\n[[proxy_network]]\ncidr = "192.168.11.0/24"\n'
        import hashlib
        payload_apply = {
            "link_id":str(uuid.uuid4()),"policy":"allowlist","allowed_cidrs":["192.168.11.0/24"],
            "instance_a_id":id_a,"instance_a_name":name_a,"applied_a_toml":applied_a,
            "expected_original_a_sha256":hashlib.sha256(original_a).hexdigest(),
            "instance_b_id":id_b,"instance_b_name":name_b,"applied_b_toml":applied_b,
            "expected_original_b_sha256":hashlib.sha256(original_b).hexdigest(),
            "lan_a_cidrs":["192.168.11.0/24"],"lan_b_cidrs":["192.168.20.0/24"],
        }
        agent.validate_with_core = lambda candidate: None
        agent.core_is_running = lambda proc: True
        agent.restart_core = lambda proc: proc
        agent.restore_active_network_links = lambda: []
        proc, apply_result = agent.apply_network_link(object(),payload_apply)
        assert apply_result["status"] == "applied"
        assert b"proxy_forward_by_system = true" in path_a.read_bytes()
        state_file_apply = agent.link_state_path(payload_apply["link_id"])
        assert state_file_apply.exists()
        proc, remove_result = agent.remove_network_link(proc,{"link_id":payload_apply["link_id"]})
        assert remove_result["status"] == "removed"
        assert path_a.read_bytes() == original_a and path_b.read_bytes() == original_b
        assert not state_file_apply.exists() and fake.ip_forward == "0" and not fake.tables
    print("NETWORK LINK TEST PASSED: allowlist filtering, isolated policy, scoped nftables cleanup, route ownership, ip_forward restoration and Agent config rollback lifecycle.")


if __name__ == "__main__":
    main()
