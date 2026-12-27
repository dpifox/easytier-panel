#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${1:-x86_64-unknown-linux-gnu}"
VERSION="${2:-$(awk 'NR == 1 {print substr($4, 2)}' "$ROOT/VERSION")}"
case "$TARGET" in
  x86_64-unknown-linux-gnu|aarch64-unknown-linux-gnu|armv7-unknown-linux-gnueabihf) ;;
  *) echo "Unsupported target: $TARGET" >&2; exit 2 ;;
esac
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
PKG="$STAGE/easytier-agent"
mkdir -p "$PKG/bin" "$PKG/systemd"
cp "$ROOT/agent/agent.py" "$PKG/agent.py"
cp "$ROOT/agent/ws.zip" "$PKG/ws.zip"
cat > "$PKG/bin/easytier-agent" <<'WRAPPER'
#!/usr/bin/env bash
dir="$(cd "$(dirname "$0")/.." && pwd)"
python="$dir/python3"
if [[ ! -x "$python" ]]; then python=/usr/bin/python3; fi
exec "$python" -I -B "$dir/agent.py" "$@"
WRAPPER
chmod 0755 "$PKG/bin/easytier-agent" "$PKG/agent.py"
cp "$ROOT/deploy/systemd/easytier-agent.service" "$PKG/systemd/easytier-agent.service"
if [[ -n "${EASYTIER_CORE_BIN:-}" ]]; then
  [[ -x "$EASYTIER_CORE_BIN" ]] || { echo "EASYTIER_CORE_BIN is not executable" >&2; exit 3; }
  install -m 0755 "$EASYTIER_CORE_BIN" "$PKG/bin/easytier-core"
fi
if [[ -n "${EASYTIER_CLI_BIN:-}" ]]; then
  [[ -x "$EASYTIER_CLI_BIN" ]] || { echo "EASYTIER_CLI_BIN is not executable" >&2; exit 3; }
  install -m 0755 "$EASYTIER_CLI_BIN" "$PKG/bin/easytier-cli"
fi
HAS_CORE=false
HAS_CLI=false
CORE_VERSION=""
CLI_VERSION=""
CORE_SHA256=""
CLI_SHA256=""
if [[ -f "$PKG/bin/easytier-core" ]]; then
  HAS_CORE=true
  CORE_VERSION="$("$PKG/bin/easytier-core" --version 2>/dev/null | head -n 1 | tr -d '\r')"
  CORE_SHA256="$(sha256sum "$PKG/bin/easytier-core" | awk '{print $1}')"
fi
if [[ -f "$PKG/bin/easytier-cli" ]]; then
  HAS_CLI=true
  CLI_VERSION="$("$PKG/bin/easytier-cli" --version 2>/dev/null | head -n 1 | tr -d '\r')"
  CLI_SHA256="$(sha256sum "$PKG/bin/easytier-cli" | awk '{print $1}')"
fi
verify_arch() {
  local binary="$1" expected=""
  case "$TARGET" in
    x86_64-unknown-linux-gnu) expected='Advanced Micro Devices X86-64' ;;
    aarch64-unknown-linux-gnu) expected='AArch64' ;;
    armv7-unknown-linux-gnueabihf) expected='ARM' ;;
  esac
  if command -v readelf >/dev/null 2>&1; then
    local actual
    actual="$(readelf -h "$binary" 2>/dev/null | awk -F: '/Machine:/ {sub(/^[ \t]+/,"",$2); print $2; exit}' || true)"
    if [[ -n "$actual" && "$actual" != "$expected" ]]; then
      echo "Binary architecture mismatch: $binary is $actual, expected $expected for $TARGET" >&2
      exit 5
    fi
  else
    echo "WARNING: readelf is unavailable; binary architecture could not be checked." >&2
  fi
}
[[ "$HAS_CORE" == true ]] && verify_arch "$PKG/bin/easytier-core"
[[ "$HAS_CLI" == true ]] && verify_arch "$PKG/bin/easytier-cli"
if [[ "$HAS_CORE" == true && "$HAS_CLI" == true ]]; then
  CORE_SEMVER="$(printf '%s' "$CORE_VERSION" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
  CLI_SEMVER="$(printf '%s' "$CLI_VERSION" | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
  if [[ -n "$CORE_SEMVER" && -n "$CLI_SEMVER" && "$CORE_SEMVER" != "$CLI_SEMVER" ]]; then
    echo "Core and CLI versions do not match: $CORE_VERSION / $CLI_VERSION" >&2
    exit 4
  fi
fi
python3 - "$PKG/manifest.json" "$VERSION" "$TARGET" "$HAS_CORE" "$HAS_CLI" "$CORE_VERSION" "$CLI_VERSION" "$CORE_SHA256" "$CLI_SHA256" <<'PYMANIFEST'
import datetime, json, sys
path, version, target, has_core, has_cli, core_version, cli_version, core_sha, cli_sha = sys.argv[1:]
value = {
  "version": version, "target": target,
  "has_core": has_core == "true", "has_cli": has_cli == "true",
  "core_version": core_version, "cli_version": cli_version,
  "core_sha256": core_sha, "cli_sha256": cli_sha,
  "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
}
with open(path, "w", encoding="utf-8") as f:
    json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
PYMANIFEST
cat > "$PKG/README.txt" <<EOF
EasyTier Control Center Agent package
Version: $VERSION
Target: $TARGET
Python runtime: Python 3.11+ on the target host
Core included: $HAS_CORE ($CORE_VERSION)
CLI included: $HAS_CLI ($CLI_VERSION)

The manifest.json file records target, binary versions and SHA-256 hashes.
If a binary is not bundled, install a matching executable at /usr/local/bin/easytier-core or /usr/local/bin/easytier-cli.

Automatic same-host cross-network interconnect additionally requires iproute2 (ip), nftables (nft), sysctl, and CAP_NET_ADMIN. The supplied systemd unit grants the Agent the required network-admin capability. The feature is limited to two gateways on the same Linux host and directly connected LANs.
EOF
mkdir -p "$ROOT/dist"
SUFFIX=""
[[ -n "${EASYTIER_CORE_BIN:-}" ]] || SUFFIX="${SUFFIX}-no-core"
[[ -n "${EASYTIER_CLI_BIN:-}" ]] || SUFFIX="${SUFFIX}-no-cli"
OUT="$ROOT/dist/easytier-agent-${VERSION}-${TARGET}${SUFFIX}.tar.gz"
tar -czf "$OUT" -C "$STAGE" easytier-agent
(cd "$ROOT/dist" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
echo "Created: $OUT"
echo "SHA-256: $(sha256sum "$OUT" | awk '{print $1}')"
