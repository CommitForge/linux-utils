#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
action=${1:-status}
shift || true
if [[ $action == build-relay ]]; then
  exec env -u DOCKER_HOST -u DOCKER_CONTEXT docker build -f "$HERE/Dockerfile.relay" -t linuxutils/inference-relay:1 "$HERE/../local-agent"
fi
exec python3 "$HERE/../local-agent/webui-api.py" --compose-file "$HERE/compose.yml" "$@" "$action"
