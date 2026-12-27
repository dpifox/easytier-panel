#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE="${1:-}"
CLI="${2:-}"
if [[ -z "$CORE" || -z "$CLI" || ! -x "$CORE" || ! -x "$CLI" ]]; then
  echo "Usage: $0 /path/to/easytier-core /path/to/easytier-cli" >&2
  exit 2
fi
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT
mkdir -p "$TMP/config" "$TMP/state"
cat > "$TMP/config/runtime-smoke.toml" <<'TOML'
instance_name = "runtime-smoke"
listeners = []
exit_nodes = []

[network_identity]
network_name = "runtime-smoke-net"
network_secret = "test-only-secret"

[flags]
no_tun = true
disable_p2p = true
TOML
ET_AGENT_MODULE="$ROOT/agent/agent.py" ET_TEST_CLI="$CLI" ET_TEST_CORE="$CORE" \
  ET_TEST_CONFIG="$TMP/config" ET_TEST_STATE="$TMP/state" python3 - <<'PY'
import importlib.util
import os
import socket
from pathlib import Path

spec = importlib.util.spec_from_file_location("et_agent_real_core_smoke", os.environ["ET_AGENT_MODULE"])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.CLI_BIN = Path(os.environ["ET_TEST_CLI"]).resolve()
module.CORE_BIN = Path(os.environ["ET_TEST_CORE"]).resolve()
module.CONFIG_DIR = Path(os.environ["ET_TEST_CONFIG"])
module.STATE_DIR = Path(os.environ["ET_TEST_STATE"])
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    module.RPC_PORTAL = f"127.0.0.1:{listener.getsockname()[1]}"
module.validate_with_core(module.CONFIG_DIR / "runtime-smoke.toml")
proc = None
try:
    proc = module.start_core(proc)
    instances = module.collect_instances(True)
    assert len(instances) == 1 and instances[0]["instance_name"] == "runtime-smoke", instances
    assert instances[0]["telemetry_status"] == "ok", instances
finally:
    module.stop_core(proc)
print("REAL CORE + CLI RPC ADAPTER TEST PASSED")
PY
