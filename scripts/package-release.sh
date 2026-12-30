#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="easytier-panel-$(awk 'NR == 1 {print $NF}' "$ROOT/VERSION")"
OUT="$ROOT/dist/release"
[[ -f "$ROOT/bundle/catalog.json" ]] || {
  echo "先使用 scripts/build-bundled-easytier.py 构建内置 Agent 包。" >&2
  exit 1
}
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$OUT" "$STAGE/$NAME"
python3 "$ROOT/scripts/build-online.py"
cp -a "$ROOT"/{VERSION,README.md,CHANGELOG.md,install.sh,install-online.sh,upgrade-online.sh,start.sh,stop.sh,status.sh,uninstall.sh,agent,app,deploy,docs,examples,scripts,tests} "$STAGE/$NAME/"
mkdir -p "$STAGE/$NAME/bundle"
cp -a "$ROOT"/bundle/{catalog.json,*.tar.gz} "$STAGE/$NAME/bundle/"
chmod 0644 "$STAGE/$NAME/bundle/catalog.json"
find "$STAGE/$NAME" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE/$NAME" -type f -name '*.pyc' -delete
rm -f "$OUT/$NAME.tar.gz" "$OUT/$NAME.zip" "$OUT/SHA256SUMS"
cp "$STAGE/$NAME/"{install-online.sh,upgrade-online.sh} "$OUT/"
tar -czf "$OUT/$NAME.tar.gz" -C "$STAGE" "$NAME"
(cd "$STAGE" && zip -qr "$OUT/$NAME.zip" "$NAME")
(cd "$OUT" && sha256sum "$NAME.tar.gz" "$NAME.zip" install-online.sh upgrade-online.sh > SHA256SUMS)
echo "Release files created in $OUT"
cat "$OUT/SHA256SUMS"
