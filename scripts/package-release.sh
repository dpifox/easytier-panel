#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TAG="$(awk 'NR == 1 {print $NF}' "$ROOT/VERSION")"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "VERSION 首行版本无效" >&2; exit 1; }
NAME="easytier-panel-$TAG"
OUT="$ROOT/dist/release"
if (( $# > 1 )) || [[ -n "${1:-}" && "$1" != "--zip-only" ]]; then
  echo "用法：bash scripts/package-release.sh [--zip-only]" >&2
  exit 2
fi
mkdir -p "$OUT"
STAGE="$(mktemp -d "$ROOT/dist/.release-XXXXXXXX")"
trap 'rm -rf -- "$STAGE"' EXIT
mkdir -p "$STAGE/$NAME" "$STAGE/out"
python3 -I -B "$ROOT/scripts/build-online.py"
cp -a "$ROOT"/{VERSION,README.md,CHANGELOG.md,install.sh,install-online.sh,upgrade-online.sh,start.sh,stop.sh,status.sh,uninstall.sh,agent,app,deploy,docs,examples,scripts,tests} "$STAGE/$NAME/"
find "$STAGE/$NAME" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$STAGE/$NAME" -type f -name '*.pyc' -delete
if [[ -n "$(find "$STAGE/$NAME" ! -type d ! -type f -print -quit)" ]]; then
  echo "发行目录包含链接或特殊文件，停止打包" >&2
  exit 1
fi
python3 -I -B "$ROOT/scripts/release_payload.py" "$STAGE/$NAME"
chmod 0644 "$STAGE/$NAME/bundle/catalog.json"
chmod 0755 "$STAGE/$NAME/"*.sh "$STAGE/$NAME/scripts/"*.sh
cp "$STAGE/$NAME/"{install-online.sh,upgrade-online.sh} "$STAGE/out/"
(cd "$STAGE" && zip -qr "out/$NAME.zip" "$NAME")
files=("$NAME.zip" install-online.sh upgrade-online.sh)
if [[ "${1:-}" != "--zip-only" ]]; then
  tar -czf "$STAGE/out/$NAME.tar.gz" -C "$STAGE" "$NAME"
  files+=("$NAME.tar.gz")
fi
(cd "$STAGE/out" && sha256sum "${files[@]}" > SHA256SUMS)
python3 -I -B "$ROOT/scripts/check-release.py" "$STAGE/out"
for file in "${files[@]}" SHA256SUMS; do
  mv -f -- "$STAGE/out/$file" "$OUT/$file"
done
echo "仅将以下清单中的文件和 SHA256SUMS 上传到 $TAG 正式版。文件位于 $OUT"
cat "$OUT/SHA256SUMS"
