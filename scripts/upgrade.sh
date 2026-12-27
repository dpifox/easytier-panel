#!/usr/bin/env bash
set -euo pipefail
exec bash "$(dirname "$0")/panel-common.sh" "$(basename "$0" .sh)" "$@"
