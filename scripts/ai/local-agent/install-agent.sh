#!/usr/bin/env bash
# Linux / x86_64. Installs only dedicated Docker resources; no sudo or apt.
set -Eeuo pipefail
shopt -s inherit_errexit
umask 077
D() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker --host unix:///var/run/docker.sock "$@"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
BASE="mint-local-ai-$(id -u)"
STATE="$HOME/.local/share/mint-local-agent-v1"
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
LABEL=io.local.mint-agent.owner
if [[ ${1:-} == --help || ${1:-} == -h ]]; then
  printf 'Usage: bash install-agent.sh [--backend auto|amd|nvidia|cpu]\nInteractive model/context/client selection. Local Docker 28+, Python 3 and compatible drivers are prerequisites.\n'
  exit 0
fi
# Shared, reviewed model catalog. Registry digest changes fail closed.
declare -A MODEL_DIGEST MODEL_GB MODEL_MINRAM MODEL_RECCTX
catalog_data=$(python3 "$HERE/agent_models.py" list) || die 'Missing or invalid model catalog.'
while IFS=$'\t' read -r tag digest gb ram context; do
  MODEL_DIGEST["$tag"]=$digest; MODEL_GB["$tag"]=$gb
  MODEL_MINRAM["$tag"]=$ram; MODEL_RECCTX["$tag"]=$context
done <<< "$catalog_data"

DEFAULT_MODEL='qwen3.6:27b-q4_K_M'
MODEL="$DEFAULT_MODEL"
MODEL_ID="${MODEL_DIGEST[$DEFAULT_MODEL]}"
CTX=8192
OLLAMA_VERSION=0.40.21
BACKEND=${LOCAL_AI_BACKEND:-auto}
OLLAMA=
if [[ ${1:-} == --backend ]]; then
  [[ $# == 2 ]] || { printf 'Usage: bash install-agent.sh [--backend auto|amd|nvidia|cpu]\n' >&2; exit 2; }
  BACKEND=$2; shift 2
fi
CLAW='ghcr.io/openclaw/openclaw:2026.12.3'
CODE='ghcr.io/anomalyco/opencode:2.4.5'

# Agent selection flags (set by interactive prompt or defaulted)
INSTALL_CLINE=1    # VS Code / Cline bridge + restricted workspace
INSTALL_OPencode=1 # OpenCode isolated terminal coding
INSTALL_OPENCLAW=1 # OpenClaw dashboard/gateway

# --- ANSI colors ---
if [[ -t 1 && ${TERM:-dumb} != dumb && ! -v NO_COLOR ]]; then
  RESET=$'\e[0m'; CYAN=$'\e[1;36m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; RED=$'\e[31m'; BLUE=$'\e[34m'; MAGENTA=$'\e[35m'
else RESET= CYAN= GREEN= YELLOW= RED= BLUE= MAGENTA=; fi
say() { local color=$1; shift; printf '%s%s%s\n' "$color" "$*" "$RESET"; }

# --- Interactive model picker ---
pick_install_model() {
  local n
  say "$MAGENTA" '=== Choose model ==='
  printf '\nRecommended local models (download sizes in decimal GB):\n'
  printf '%b  %-4s %-24s %3s GB  %s\n' "$GREEN" '1' 'qwen3.6:27b-q4_K_M' '17' 'Everyday / best starting point'
  printf '  %-4s %-24s %3s GB  %s\n' '2' 'qwen3.6:27b-q8_0' '30' 'Higher quality (needs more GPU/RAM)'
  printf '  %-4s %-24s %3s GB  %s\n' '3' 'qwen3.6:35b-a3b' '23' 'MoE / speed experiment'
  printf '  %-4s %-24s %3s GB  %s\n' '4' 'qwen3-coder-next:q4_K_M' '52' 'Coding focus / heavy offload'
  printf '  %-4s %-24s %3s GB  %s\n' '5' 'qwen3.8:27b' '18' 'Optional catalog model'
  printf '  %-4s %-24s %3s GB  %s\n' '6' 'qwen4:35b-a3b-q4_K_M' '37' 'Large model; verify memory headroom'
  printf '\nOnly one loaded model at a time. The model weights persist across runs.\n'
  read -r -p "Model number [Enter = 1; q = cancel]: " n || return 1
  case "${n:-1}" in
    1) MODEL='qwen3.6:27b-q4_K_M';;
    2) MODEL='qwen3.6:27b-q8_0';;
    3) MODEL='qwen3.6:35b-a3b';;
    4) MODEL='qwen3-coder-next:q4_K_M';;
    5) MODEL='qwen3.8:27b';;
    6) MODEL='qwen4:35b-a3b-q4_K_M';;
    [qQ]) die 'Cancelled model selection.';;
    *) die "Invalid choice: $n";;
  esac
  MODEL_ID="${MODEL_DIGEST[$MODEL]}"
  printf 'Selected model: %s (%s GB download)\n' "$MODEL" "${MODEL_GB[$MODEL]}" >&2
}

# --- Interactive context picker ---
pick_install_context() {
  local rec_max n
  rec_max="${MODEL_RECCTX[$MODEL]:-65536}"
  say "$MAGENTA" '=== Choose context window size ==='
  printf '\nModel: %s\n' "$MODEL"
  printf 'Recommended maximum: %,d tokens\n' "$rec_max"
  printf 'Actual residency depends on your GPU VRAM and system RAM.\n'
  printf '\nLarger context = more conversation history retained,\n'
  printf 'but uses more memory. Smaller context = faster, less memory,\n'
  printf 'but the model forgets earlier parts of the conversation sooner.\n\n'
  printf 'Predefined options (all ≤ recommended max):\n'
  local presets=()
  for p in 4096 8192 16384 32768 65536 131072 262144; do
    (( p <= rec_max )) && presets+=("$p")
  done
  (( ${#presets[@]} == 0 || rec_max > ${presets[-1]} )) && presets+=("$rec_max")
  local i
  for i in "${!presets[@]}"; do
    printf '  %-3s  %,d tokens\n' "$((i+1))" "${presets[$i]}"
  done
  printf '\n'
  read -r -p "Context [option number or tokens; Enter = $rec_max; q = cancel]: " n || return 1
  case "${n:-}" in
    [qQ]) die 'Cancelled context selection.';;
    '')  CTX="$rec_max";;
    *)
      if [[ "$n" =~ ^[1-9][0-9]*$ ]] && (( n >= 1 && n <= ${#presets[@]} )); then
        CTX="${presets[$((n-1))]}"
      elif [[ "$n" =~ ^[1-9][0-9]*$ ]] && (( n >= 1024 && n <= rec_max )); then
        CTX="$n"
      else
        die "Invalid input: $n (choose option 1-${#presets[@]}, a token count 1024–${rec_max}, or q)"
      fi
      ;;
  esac
  printf 'Selected context: %,d tokens\n' "$CTX" >&2
}

# --- Interactive agent picker ---
pick_install_agents() {
  local all_choice yn_c yn_o yn_a
  say "$MAGENTA" '=== Choose AI agents to configure ==='
  printf '\nThis installation can set up context for one or more AI clients:\n'
  printf '%b  %s\n' "$GREEN" '  C  —  Cline (VS Code extension — recommended for coding tasks)'
  printf '  %s\n' '  O  —  OpenCode (isolated terminal coding assistant)'
  printf '  %s\n' '  A  —  OpenClaw (web dashboard / gateway for model management)'
  printf '\nAll agents share the same local Ollama model and context settings.\n'
  printf 'Disabling an agent simply skips its configuration — you can re-enable later.\n\n'
  read -r -p "All agents [a], Custom pick [c], or Enter for all [Enter = a; q = cancel]: " all_choice || return 0
  case "${all_choice,,}" in
    a|''|all) INSTALL_CLINE=1; INSTALL_OPencode=1; INSTALL_OPENCLAW=1;;
    c|custom)
      read -r -p 'Include Cline (VS Code extension)? [Y/n]: ' yn_c || true
      INSTALL_CLINE=$([[ "${yn_c,,}" != n ]] && echo 1 || echo 0)
      read -r -p 'Include OpenCode (terminal coding)? [Y/n]: ' yn_o || true
      INSTALL_OPencode=$([[ "${yn_o,,}" != n ]] && echo 1 || echo 0)
      read -r -p 'Include OpenClaw (dashboard)? [Y/n]: ' yn_a || true
      INSTALL_OPENCLAW=$([[ "${yn_a,,}" != n ]] && echo 1 || echo 0)
      (( INSTALL_CLINE || INSTALL_OPencode || INSTALL_OPENCLAW )) || die 'At least one agent must be selected.'
      ;;
    [qQ]) INSTALL_CLINE=0; INSTALL_OPencode=0; INSTALL_OPENCLAW=0
          printf 'Minimal install — no AI client configuration.\n' >&2;;
    *) die "Invalid choice: $all_choice";;
  esac
}

# Run interactive prompts if on a terminal with no arguments
if [[ $# -eq 0 && -t 0 ]]; then
  say "$CYAN" '========== Local AI Agent Installer =========='
  printf '\n'
  pick_install_model
  pick_install_context
  pick_install_agents
  printf '\n'
else
  [[ $# -eq 0 ]] || die 'Usage: bash install-agent.sh [--backend auto|amd|nvidia|cpu]'
fi
[[ $EUID != 0 && $(uname -m) == x86_64 ]] || die 'Run as your ordinary x86_64 Linux user, not root.'
for cmd in docker python3 curl ss timeout stat df awk flock; do command -v "$cmd" >/dev/null || die "Missing prerequisite: $cmd"; done
[[ -f "$HERE/uninstall-agent.sh" && -f "$HERE/test-agent.sh" && -f "$HERE/manage-agent.sh" && -f "$HERE/agent-protection.py" && -f "$HERE/agent-context.py" ]] || die 'Keep all five supplied files together.'
[[ ! -e "$STATE" && ! -L "$STATE" ]] || die "Installation state already exists: $STATE. Run the uninstall script first if appropriate."
[[ -S /var/run/docker.sock ]] || die 'A local Docker Engine installation is required; this script will not install or modify Docker.'
version=$(D version --format '{{.Server.Version}}') || die 'Cannot access local Docker. Do not run this script with sudo.'
[[ $version =~ ^([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 28 )) || die 'Docker Engine 28 or newer is required for localhost publishing security.'
[[ -f "$HERE/agent_hardware.py" && ! -L "$HERE/agent_hardware.py" ]] || die 'Missing agent_hardware.py.'
if [[ $BACKEND == auto ]]; then
  BACKEND=$(python3 "$HERE/agent_hardware.py" detect | python3 -c 'import json,sys; print(json.load(sys.stdin)["suggestedBackend"])')
  if [[ -t 0 ]]; then
    read -r -p "Accelerator backend [$BACKEND; amd/nvidia/cpu]: " requested || die 'Cancelled.'
    BACKEND=${requested:-$BACKEND}
  fi
fi
python3 "$HERE/agent_hardware.py" check "$BACKEND" >/dev/null || die 'Accelerator prerequisites failed; nothing changed.'
case $BACKEND in
  amd) OLLAMA="docker.io/ollama/ollama:$OLLAMA_VERSION-rocm";;
  nvidia|cpu) OLLAMA="docker.io/ollama/ollama:$OLLAMA_VERSION";;
  *) die 'Choose amd, nvidia or cpu.';;
esac
printf 'Accelerator backend: %s\n' "$BACKEND"
[[ -z $(ss -H -ltn 'sport = :18789') ]] || die 'TCP port 18789 is already in use; nothing changed.'
for item in "$BASE-ollama" "$BASE-claw"; do if D container inspect "$item" >/dev/null 2>&1; then die "Container exists: $item"; fi; done
for item in "$BASE-models" "$BASE-claw-state"; do if D volume inspect "$item" >/dev/null 2>&1; then die "Volume exists: $item"; fi; done
for item in "$BASE-private" "$BASE-front"; do if D network inspect "$item" >/dev/null 2>&1; then die "Network exists: $item"; fi; done
root=$(D info --format '{{.DockerRootDir}}')
# Docker's data directory can be inaccessible to ordinary users. Check its nearest readable ancestor.
probe=$root
while [[ ! -x "$probe" ]]; do probe=$(dirname -- "$probe"); done
free_kb=$(df -Pk -- "$probe" | awk 'END {print $4}')
disk_gib=$((MODEL_GB[$MODEL] + 12))
(( disk_gib >= 32 )) || disk_gib=32
(( free_kb >= disk_gib*1024*1024 )) || die "Allow at least ${disk_gib} GiB free on Docker storage for this model and image/runtime headroom."
ram_mb=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
model_min_gb="${MODEL_MINRAM[$MODEL]:-12}"
ram_min_mb=$((model_min_gb * 1024))
(( ram_mb >= ram_min_mb )) || die "At least ${model_min_gb} GiB usable physical RAM is required for ${MODEL}."
(( ram_mb >= (model_min_gb + 20)*1024 )) || die "Allow at least $((model_min_gb + 20)) GiB RAM for this model plus host/runtime reserve; choose a smaller model or review your reserve policy."
ollama_mb=$((ram_mb - 20*1024)); (( ollama_mb <= 32768 )) || ollama_mb=32768
(( ollama_mb >= 4096 )) || die "Protection preset requires at least ${model_min_gb} GiB usable physical RAM."
printf 'Docker %s; RAM %s MiB; Ollama RAM limit %s MiB.\n' "$version" "$ram_mb" "$ollama_mb"
printf 'Will download model (~%s GB) and three container images. No OS packages or drivers will be changed.\n' "${MODEL_GB[$MODEL]}"
mkdir -p -- "$HOME/.local/share"
mkdir -m 700 -- "$STATE"
rollback() {
  rc=$?
  trap - EXIT INT TERM
  if ((rc != 0)); then
    printf '\nInstallation failed (exit %s). Attempting scoped rollback.\n' "$rc" >&2
    if [[ ! -f "$STATE/owner" ]]; then rmdir -- "$STATE" 2>/dev/null || true; else
    bash "$HERE/uninstall-agent.sh" --yes || printf 'Rollback incomplete; run uninstall-agent.sh again after resolving the error.\n' >&2
    fi
  fi
  exit "$rc"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
owner=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '%s\n' "$owner" > "$STATE/owner"
python3 - "$STATE/backend.json" "$BACKEND" <<'PYBACKEND'
import json,sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps({'version':1,'backend':sys.argv[2]})+'\n')
PYBACKEND
token=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
printf '%s\n' "$token" > "$STATE/token"
: > "$STATE/new-images.tsv"
: > "$STATE/images.tsv"
# Never overwrite an existing local tag. Record exact image IDs and registry digests.
fetch_image() {
  local tag=$1 old=0 image_id digest
  if D image inspect "$tag" >/dev/null 2>&1; then old=1; else D pull "$tag" >&2 || return 1; fi
  image_id=$(D image inspect --format '{{.Id}}' "$tag") || return 1
  [[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
  digest=$(D image inspect --format '{{json .RepoDigests}}' "$tag") || return 1
  if ((old == 0)); then printf '%s\t%s\n' "$tag" "$image_id" >> "$STATE/new-images.tsv"; fi
  printf '%s\t%s\t%s\n' "$tag" "$image_id" "$digest" >> "$STATE/images.tsv"
  printf '%s\n' "$image_id"
}
oi=$(fetch_image "$OLLAMA")
ci=$(fetch_image "$CLAW")
ki=$(fetch_image "$CODE")
printf '%s\n' "$ki" > "$STATE/code-image"
# Private, host-isolated network for inference and coding. A separate normal
# network is used by OpenClaw's dashboard, and temporarily for the model pull.
D network create --driver bridge --internal --opt com.docker.network.bridge.gateway_mode_ipv4=isolated --label "$LABEL=$owner" "$BASE-private" >/dev/null
D network create --driver bridge --label "$LABEL=$owner" "$BASE-front" >/dev/null
D volume create --label "$LABEL=$owner" "$BASE-models" >/dev/null
D volume create --label "$LABEL=$owner" "$BASE-claw-state" >/dev/null
common=(--label "$LABEL=$owner" --cap-drop ALL --security-opt no-new-privileges --pids-limit 512 --log-opt max-size=10m --log-opt max-file=2 --restart no)
# Only inference receives accelerator devices; editing workspaces never do.
gpu_args=()
case $BACKEND in
  amd)
    gpu_args=(--device /dev/kfd --device /dev/dri --group-add "$(stat -c %g /dev/kfd)")
    for dev in /dev/dri/renderD*; do gpu_args+=(--group-add "$(stat -c %g "$dev")"); done;;
  nvidia) gpu_args=(--gpus all);;
  cpu) gpu_args=();;
esac
D run -d --name "$BASE-ollama" "${common[@]}" --network "$BASE-front" --cpus 8 --memory "${ollama_mb}m" --memory-swap "${ollama_mb}m" \
  "${gpu_args[@]}" \
  -e OLLAMA_HOST=0.0.0.0:11434 -e OLLAMA_NO_CLOUD=1 -e OLLAMA_CONTEXT_LENGTH="$CTX" \
  -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_KEEP_ALIVE=5m \
  -e OLLAMA_GPU_OVERHEAD=7516192768 -e LLAMA_ARG_FIT_TARGET=7168 \
  -e OLLAMA_FLASH_ATTENTION=1 -e OLLAMA_KV_CACHE_TYPE=q8_0 \
  --mount "type=volume,src=$BASE-models,dst=/root/.ollama" "$oi" >/dev/null
for ((i=0;i<60;i++)); do if D exec "$BASE-ollama" ollama list >/dev/null 2>&1; then break; fi; sleep 2; done
D exec "$BASE-ollama" ollama list >/dev/null || die 'Ollama did not start.'
D exec "$BASE-ollama" ollama pull "$MODEL"
actual=$(D exec "$BASE-ollama" ollama list | awk -v model="$MODEL" '$1==model {print $2}')
[[ $actual == "$MODEL_ID"* ]] || die "Unexpected model digest: $actual (expected $MODEL_ID). Refusing changed model tag."
printf '%s\t%s\n' "$MODEL" "$actual" > "$STATE/model.tsv"
CTX=$(python3 "$HERE/agent-context.py" choose --model "$MODEL") || die 'Context selection cancelled.'
D network connect --alias ollama "$BASE-private" "$BASE-ollama"
D network disconnect "$BASE-front" "$BASE-ollama"
# Use a private named volume, not a bind mount of your host home directory.
# The one-off init process runs as root INSIDE the container, solely to chown its volume.
if (( INSTALL_OPENCLAW )); then
python3 - "$STATE/token" "$MODEL" "$CTX" <<'PY' | D run --rm -i --label "$LABEL=$owner" --network none --user 0:0 --security-opt no-new-privileges --entrypoint sh --mount "type=volume,src=$BASE-claw-state,dst=/state" "$ci" -c 'umask 077; cat > /state/openclaw.json; mkdir -p /state/workspace; chown -R 1000:1000 /state; chmod 700 /state /state/workspace; chmod 600 /state/openclaw.json'
import json,sys
_,token_file,model,ctx=sys.argv; ctx=int(ctx)
with open(token_file) as f: token=f.read().strip()
json.dump({
 "gateway":{"mode":"local","bind":"lan","port":18789,"auth":{"mode":"token","token":token},"controlUi":{"allowedOrigins":["http://127.0.0.1:18789","http://localhost:18789"]}},
 "models":{"mode":"replace","providers":{"ollama":{"baseUrl":"http://ollama:11434","apiKey":"ollama-local","api":"ollama","timeoutSeconds":600,"models":[{"id":model,"name":"Qwen 3.6 27B (local)","reasoning":True,"input":["text"],"cost":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0},"contextWindow":ctx,"contextTokens":ctx,"maxTokens":4096,"params":{"num_ctx":ctx}}]}}},
 "agents":{"defaults":{"workspace":"/home/node/.openclaw/workspace","model":{"primary":"ollama/"+model},"memorySearch":{"enabled":False},"maxConcurrent":1}},
 "tools":{"profile":"coding","deny":["group:runtime","group:web","group:nodes","browser","gateway"],"fs":{"workspaceOnly":True},"exec":{"security":"deny","ask":"always"},"elevated":{"enabled":False}}
},sys.stdout,indent=2)
PY
D create --name "$BASE-claw" "${common[@]}" --network "$BASE-front" --publish 127.0.0.1:18789:18789 \
  --user 1000:1000 --cpus 3 --memory 3g --workdir /app \
  -e HOME=/home/node -e OPENCLAW_STATE_DIR=/home/node/.openclaw -e OPENCLAW_CONFIG_PATH=/home/node/.openclaw/openclaw.json \
  -e OPENCLAW_DISABLE_BONJOUR=1 -e OLLAMA_API_KEY=ollama-local \
  --mount "type=volume,src=$BASE-claw-state,dst=/home/node/.openclaw" \
  --entrypoint node "$ci" dist/index.js gateway --bind lan --port 18789 >/dev/null
D network connect "$BASE-private" "$BASE-claw"
else
  printf 'Skipping OpenClaw configuration (not selected).\n' >&2
fi
D stop "$BASE-ollama" >/dev/null
if (( INSTALL_OPencode )); then
mkdir -m 700 -- "$STATE/opencode"
cat > "$STATE/opencode/opencode.json" <<JSON
{
  "model": "ollama/$MODEL",
  "providers": {"ollama": {"settings": {"baseURL": "http://ollama:11434/v1"}, "models": {"$MODEL": {"modelID": "$MODEL", "name": "Qwen 3.6 27B local", "limit": {"context": $CTX, "output": 4096}}}}},
  "permissions": [
    {"action":"*","resource":"*","effect":"ask"},
    {"action":"read","resource":"*","effect":"allow"},
    {"action":"read","resource":"*.env*","effect":"deny"},
    {"action":"shell","resource":"*","effect":"ask"},
    {"action":"edit","resource":"*","effect":"ask"}
  ]
}
JSON
else
  printf 'Skipping OpenCode configuration (not selected).\n' >&2
fi
# Start through the manager so protection is active before the gateway is exposed.
bash "$HERE/manage-agent.sh" ai on
bash "$HERE/manage-agent.sh" context-default
# Test actual services and policy, not merely successful docker run.
if (( INSTALL_OPENCLAW )); then
  bash "$HERE/test-agent.sh" --quick
fi
trap - EXIT TERM
printf '\nInstalled successfully. No automatic startup configured.\n'
agents_installed=()
(( INSTALL_CLINE )) && agents_installed+=("Cline (VS Code)")
(( INSTALL_OPencode )) && agents_installed+=("OpenCode")
(( INSTALL_OPENCLAW )) && agents_installed+=("OpenClaw")
if (( ${#agents_installed[@]} )); then
  printf 'Agents configured: %s\n' "$(IFS=', '; echo "${agents_installed[*]}")"
  printf 'Run: bash %q --dashboard\n' "$HERE/test-agent.sh"
else
  printf 'No AI agents configured (minimal install).\n'
fi
printf 'Full GPU/inference test: bash %q\n' "$HERE/test-agent.sh"
printf 'Uninstall: bash %q\n' "$HERE/uninstall-agent.sh"
