#!/usr/bin/env bash
# Test / start / stop / launch coding agent from a VS Code integrated terminal.
set -Eeuo pipefail
umask 077
D() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker --host unix:///var/run/docker.sock "$@"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
BASE="mint-local-ai-$(id -u)"
STATE="$HOME/.local/share/mint-local-agent-v1"
LABEL=io.local.mint-agent.owner
MODEL=
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
MODEL=$(python3 "$HERE/agent-context.py" get --field model) || exit 1
spec=$(python3 "$HERE/agent_models.py" spec "$MODEL") || exit 1
read -r EXPECTED_DIGEST _ _ <<< "$spec"
CTX=$(python3 "$HERE/agent-context.py" get --model "$MODEL") || exit 1
protected() { [[ -f "$HERE/agent-protection.py" && ! -L "$HERE/agent-protection.py" ]] || die 'Missing agent-protection.py.'; python3 "$HERE/agent-protection.py" require-active; }
[[ $EUID != 0 && -d "$STATE" && ! -L "$STATE" && -O "$STATE" && -f "$STATE/owner" ]] || die 'Run as the original user after installation.'
read -r owner < "$STATE/owner"
[[ $owner =~ ^[0-9a-f]{32}$ ]] || die 'Invalid installation marker.'
for name in "$BASE-ollama" "$BASE-claw"; do
  actual=$(D container inspect --format "{{index .Config.Labels \"$LABEL\"}}" "$name") || die "Missing container: $name"
  [[ $actual == "$owner" ]] || die "Wrong container owner: $name"
done
mode=${1:-test}
case "$mode" in
  --start) [[ $# == 1 ]] || die 'Usage: --start'; exec bash "$HERE/manage-agent.sh" ai on;;
  --stop) [[ $# == 1 ]] || die 'Usage: --stop'; exec bash "$HERE/manage-agent.sh" gaming on;;
  --dashboard) [[ $# == 1 ]] || die 'Usage: --dashboard'; read -r token < "$STATE/token"; printf 'Open http://127.0.0.1:18789/\nPaste this gateway token in the Control UI if requested (keep private):\n%s\n' "$token"; exit 0;;
  --devices) [[ $# == 1 ]] || die 'Usage: --devices'; D exec "$BASE-claw" node /app/dist/index.js devices list; exit 0;;
  --approve) [[ $# == 2 && $2 =~ ^[A-Za-z0-9_-]+$ ]] || die 'Usage: --approve REQUEST_ID'; D exec "$BASE-claw" node /app/dist/index.js devices approve "$2"; exit 0;;
  --logs) [[ $# == 1 ]] || die 'Usage: --logs'; D logs --tail 60 "$BASE-ollama"; D logs --tail 60 "$BASE-claw"; exit 0;;
  --code)
    protected || exit 1
    [[ $# == 2 || ( $# == 3 && $3 == --write ) ]] || die 'Usage: --code /path/to/project [--write]'
    [[ -t 0 && -t 1 ]] || die 'Run inside an interactive terminal, e.g. VS Code.'
    project=$(realpath -e -- "$2") || die 'Project does not exist.'
    home=$(realpath -e -- "$HOME")
    # Only a child directory of your home, never home itself or system paths.
    [[ -d "$project" && "$project" == "$home/"* && "$project" != "$home/".* && "$project" != *','* && "$project" != *$'\n'* ]] || die 'Choose a non-hidden project subdirectory inside your home (not your whole home).'
    # Refuse known sensitive file types in the selected tree. This is only a guardrail,
    # not secret detection; review the project before granting access.
    secret=$(find "$project" -xdev \( \( -type d \( -name .ssh -o -name .gnupg -o -name .aws -o -name .kube -o -name .docker \) \) -o \( -type f \( -name '.env' -o -name '.env.*' -o -name '*.pem' -o -name '*.key' -o -name '*.p12' -o -name '*.jks' -o -name '*.pfx' \) ! -name '.env.example' \) \) -print -quit)
    [[ -z $secret ]] || die "Potential credential in project: $secret. Use a sanitized copy."
    [[ -z $(find "$project" -xdev \( -type s -o -type p -o -type b -o -type c \) -print -quit) ]] || die 'Project contains a socket, pipe or device. Use a sanitized copy.'
    # Prevent nested host mount exposure by using bind-recursive=disabled.
    # Read-only by default; explicit --write grants modification of THIS project.
    mount="type=bind,src=$project,dst=/workspace,bind-recursive=disabled"
    if [[ $# == 2 ]]; then mount+=',readonly'; else
      if [[ ${MINT_AI_PROJECT_STORAGE:-direct} == ram ]]; then printf 'OpenCode edits stay in RAM until Finish and sync. Source: %s\nType WRITE to grant access: ' "$project"; else printf 'OpenCode may change files in %s. Use a clean Git branch or a backup.\nType WRITE to grant access: ' "$project"; fi
      read -r answer; [[ $answer == WRITE ]] || { echo 'Cancelled.'; exit 0; }
    fi
    read -r image < "$STATE/code-image"
    [[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || die 'Invalid image lock.'
    memory=3g
    storage=${MINT_AI_PROJECT_STORAGE:-direct}
    ram_size=${MINT_AI_RAM_GIB:-2}
    if [[ $storage == ram ]]; then
      [[ -f "$HERE/agent-workspace.py" && ! -L "$HERE/agent-workspace.py" ]] || die 'Keep agent-workspace.py beside this launcher.'
      ram_image=$(D container inspect --format '{{.Image}}' "$BASE-claw")
      ram_args=(begin "$project" --size-gib "$ram_size" --image "$ram_image")
      [[ $# != 3 ]] || ram_args+=(--write)
      python3 "$HERE/agent-workspace.py" "${ram_args[@]}" >/dev/null
      mount=$(python3 "$HERE/agent-workspace.py" mount)
      memory=$(python3 "$HERE/agent-workspace.py" memory --base-gib 3)
      printf 'RAM workspace: up to %s GiB. Exit OpenCode, then use restrict-agent.sh finish to sync.\n' "$ram_size"
    elif [[ $storage != direct ]]; then die 'Unknown project storage mode.'; fi
    marker=$(D network inspect --format "{{index .Labels \"$LABEL\"}}" "$BASE-private")
    [[ $marker == "$owner" ]] || die 'Wrong network ownership.'
    [[ $(D network inspect --format '{{.Internal}} {{index .Options "com.docker.network.bridge.gateway_mode_ipv4"}}' "$BASE-private") == 'true isolated' ]] || die 'Private network is not isolated.'
    printf 'Launching containerized OpenCode in %s. Sessions are temporary; only approved project edits persist.\n' "$project"
    D run --rm -it --label "$LABEL=$owner" --label io.local.mint-agent.workspace-role=code --network "$BASE-private" --user "$(id -u):$(id -g)" \
      --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --cpus 4 --memory "$memory" --memory-swap "$memory" \
      --read-only --tmpfs /tmp:rw,nosuid,nodev,size=2g,mode=1777 \
      -e HOME=/tmp -e XDG_CONFIG_HOME=/agent-config -e XDG_DATA_HOME=/tmp/data -e XDG_CACHE_HOME=/tmp/cache -e XDG_STATE_HOME=/tmp/state \
      --mount "type=bind,src=$STATE/opencode,dst=/agent-config/opencode,readonly,bind-recursive=disabled" \
      --mount "$mount" --workdir /workspace "$image"; exit $?;;
  test|--quick) [[ $# -le 1 ]] || die 'Too many arguments.';;
  *) die 'Usage: test-agent.sh [--quick|--start|--stop|--dashboard|--devices|--approve ID|--logs|--code DIR [--write]]';;
esac
protected || exit 1
BACKEND=$(python3 - "$HERE" <<'PYBACKEND'
from pathlib import Path
import sys
sys.path.insert(0,sys.argv[1])
from agent_hardware import backend
print(backend(Path.home()/".local/share/mint-local-agent-v1"))
PYBACKEND
) || exit 1
# Wait for initial startup without changing anything.
for ((i=0;i<60;i++)); do
  if curl --noproxy '*' -fsS --max-time 2 http://127.0.0.1:18789/readyz >/dev/null 2>&1 && D exec "$BASE-ollama" ollama list >/dev/null 2>&1; then break; fi
  sleep 2
done
for name in "$BASE-ollama" "$BASE-claw"; do
  [[ $(D inspect --format '{{.State.Running}} {{.HostConfig.Privileged}} {{.HostConfig.RestartPolicy.Name}}' "$name") == 'true false no' ]] || die "Bad runtime/security status: $name (use --logs)"
  [[ $(D inspect --format '{{json .HostConfig.Binds}}' "$name") == 'null' || $(D inspect --format '{{json .HostConfig.Binds}}' "$name") == '[]' ]] || die "Unexpected bind mounts: $name"
  [[ $(D inspect --format '{{range .Mounts}}{{println .Type}}{{end}}' "$name") == 'volume' ]] || die "Unexpected mount type or count: $name"
done
[[ $(D port "$BASE-claw" 18789/tcp) == '127.0.0.1:18789' ]] || die 'Gateway is not loopback-only.'
[[ -z $(D port "$BASE-ollama") ]] || die 'Ollama has published ports.'
[[ $(D network inspect --format '{{.Internal}} {{index .Options "com.docker.network.bridge.gateway_mode_ipv4"}}' "$BASE-private") == 'true isolated' ]] || die 'Private network is not isolated.'
[[ $(D inspect --format '{{range $k,$v := .NetworkSettings.Networks}}{{println $k}}{{end}}' "$BASE-ollama") == "$BASE-private" ]] || die 'Ollama has an unexpected network.'
curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:18789/ >/dev/null || die 'Dashboard unavailable (use --logs).'
D exec "$BASE-ollama" ollama list | awk -v model="$MODEL" -v expected="$EXPECTED_DIGEST" '$1==model && index($2,expected)==1{found=1} END{exit !found}' || die 'Model missing or digest mismatch.'
D exec "$BASE-claw" node -e 'fetch("http://ollama:11434/api/tags").then(r=>{if(!r.ok)throw Error(r.status);return r.json()}).then(j=>{if(!j.models.some(m=>m.name===process.argv[1]))throw Error("model not found")}).catch(e=>{console.error(e);process.exit(1)})' "$MODEL"
# Readiness is distinct from merely serving the HTML dashboard.
D exec "$BASE-claw" node -e 'fetch("http://127.0.0.1:18789/readyz",{signal:AbortSignal.timeout(10000)}).then(r=>{if(!r.ok)throw Error("Gateway readiness HTTP "+r.status)}).catch(e=>{console.error(e);process.exit(1)})'
version=$(D exec "$BASE-ollama" ollama --version 2>&1)
[[ $version == *0.40.21* ]] || die "Unexpected Ollama version: $version"
version=$(D exec "$BASE-claw" node /app/dist/index.js --version)
[[ $version == *2026.12.3* ]] || die "Unexpected OpenClaw version: $version"
echo 'PASS: containers, private inference network, model digest, gateway readiness, software versions and model connectivity.'
if [[ $mode == --quick ]]; then exit 0; fi
# Real inference and GPU residency. This may take a while for first model load.
D exec "$BASE-claw" node -e '
(async()=>{const base="http://ollama:11434";const model=process.argv[1];const r=await fetch(base+"/api/chat",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({model,stream:false,think:false,messages:[{role:"user",content:"Reply with exactly OK."}],options:{num_ctx:Number(process.argv[2]),num_predict:64},keep_alive:"5m"}),signal:AbortSignal.timeout(600000)});if(!r.ok)throw Error(await r.text());const j=await r.json();if(!j.done||!j.message?.content?.trim())throw Error("No completed answer");console.log("Inference response:",j.message.content.trim());const p=await (await fetch(base+"/api/ps")).json();const m=p.models.find(x=>x.name===model);if(!m)throw Error("No loaded model residency reported");if(process.argv[3]!=="cpu"&&!m.size_vram)throw Error("No GPU model residency reported");const pct=100*(m.size_vram||0)/m.size;console.log("GPU residency: "+pct.toFixed(1)+"% ("+Math.round(m.size_vram/1073741824)+" GiB VRAM)");if(process.argv[3]!=="cpu"&&pct<95)console.warn("WARNING: partial GPU offload; reduce context or close GPU-heavy apps.");})().catch(e=>{console.error(e);process.exit(1)});' "$MODEL" "$CTX" "$BACKEND"
D exec "$BASE-ollama" ollama ps
python3 "$HERE/agent-protection.py" check || exit 1
# Confirm coding image exists and reports expected version without network access.
read -r code_image < "$STATE/code-image"
[[ $code_image =~ ^sha256:[0-9a-f]{64}$ ]] || die 'Invalid coding image lock.'
version=$(D run --rm --label "$LABEL=$owner" --network none --cap-drop ALL --security-opt no-new-privileges "$code_image" --version)
[[ $version == *2.4.5* ]] || die "Unexpected OpenCode version: $version"
printf 'OpenCode: %s\n' "$version"
printf '\nPASS: local model generated a response and reported GPU residency.\nOpenClaw end-to-end chat and OpenCode project behavior still need a manual first-use check.\n'
