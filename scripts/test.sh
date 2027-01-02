#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
python3 -m compileall -q app agent tests scripts
node --check app/static/app.js
node --check app/static/portmap.js
node --check app/static/diagnostics.js
node --check app/static/operations.js
node --check app/static/qr.js
node --check tests/control_browser.js
node --check tests/diagnostics_browser.js
node --check tests/operations_test.js
node --check tests/config_builder_test.js
node tests/sorting_test.js
for script in *.sh scripts/*.sh tests/*.sh; do bash -n "$script"; done
python3 tests/runtime_test.py
python3 tests/release_manager_test.py
python3 tests/migration_test.py
python3 tests/smoke_test.py
python3 tests/login_security_test.py
python3 tests/verification_test.py
python3 tests/retention_test.py
python3 tests/session_team_test.py
python3 tests/mapping_test.py
python3 tests/diagnostics_test.py
python3 tests/communication_test.py
python3 tests/upgrade_policy_test.py
python3 tests/upgrade_test.py
python3 tests/policy_test.py
python3 tests/control_test.py
python3 tests/managed_test.py
python3 tests/installer_test.py
python3 tests/panel_service_test.py
python3 tests/node_installer_test.py
python3 tests/windows_layout_test.py
python3 tests/network_link_test.py
toml="$(mktemp)"
trap 'rm -f -- "$toml"' EXIT
node tests/config_builder_test.js > "$toml"
python3 - "$toml" <<'PY'
import sys, tomllib
with open(sys.argv[1], 'rb') as f:
    config = tomllib.load(f)
assert config['vpn_portal_config']['client_cidr']=='10.10.0.0/24'
assert config['stun_servers']==['stun.example.com:3478']
assert config['mapped_listeners']==['tcp://203.0.113.10:11010']
assert config['network_identity']['network_name'] == 'office-main'
assert config['flags']['enable_manual_routes'] is True
assert config['proxy_network'][0]['mapped_cidr'] == '10.10.10.0/24'
assert config['vpn_portal_config']['clients'][0]['name'] == 'alice'
assert config['flags']['socks5'] == 1080
print('CONFIG BUILDER TEST PASSED: generated TOML parses and expected sections are present.')
PY
echo 'ALL LOCAL TESTS PASSED'
