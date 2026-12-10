#!/usr/bin/env bash
# v5 — Companion to Local AI Manager v10. Single-project Docker workspace for VS Code.
# No host Docker socket/home mount or GPU passthrough. Optional RAM storage syncs only on Finish.
# Run as the original user. Read-only unless --write is explicitly confirmed.
set -Eeuo pipefail
umask 077
SELF=$(realpath -- "${BASH_SOURCE[0]}")
HERE=$(dirname -- "$SELF")
BASE="mint-local-ai-$(id -u)"
STATE="$HOME/.local/share/mint-local-agent-v1"
PROFILE="$HOME/.local/share/mint-ai-workspace-v1"
LABEL=io.local.mint-agent.owner
ROLE=io.local.mint-agent.workspace-role
WORK="$BASE-workspace"
RELAY="$BASE-workspace-api"
NET="$BASE-workspace-net"
PRIVATE="$BASE-private"
MODEL='qwen3.6:27b-q4_K_M'
CTX=8192
storage=direct
ram_size=2
approved_workspace=0
workspace_tool(){ [[ -f "$HERE/agent-workspace.py" && ! -L "$HERE/agent-workspace.py" ]] || die 'Keep agent-workspace.py beside this launcher.'; python3 "$HERE/agent-workspace.py" --state "$STATE" --base "$BASE" "$@"; }
context_tool(){ [[ -f "$HERE/agent-context.py" && ! -L "$HERE/agent-context.py" ]] || die 'Keep agent-context.py beside the launcher.'; python3 "$HERE/agent-context.py" "$@"; }
read_context(){ MODEL=$(context_tool get --field model); CTX=$(context_tool get); CONTEXT_LIMITS=$(context_tool limits); }
if [[ -t 1 && ${TERM:-dumb} != dumb && ! -v NO_COLOR ]]; then
  C=$'\e[1;36m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; M=$'\e[35m'; N=$'\e[0m'
else C= G= Y= R= M= N=; fi
say(){ printf '%s%s%s\n' "$1" "$2" "$N"; }
die(){ say "$R" "ERROR: $*" >&2; exit 1; }
D(){ timeout --foreground 60s env -u DOCKER_HOST -u DOCKER_CONTEXT docker --host unix:///var/run/docker.sock "$@"; }
usage(){ cat <<'HELP'
Usage: bash restrict-agent.sh [command]
  (no arguments)               Interactive restriction wizard / menu
  configure                    Guided project and permission setup
  resume                       Reopen saved Cline workspace (re-check project)
  --approve WORKSPACE open DIR [--write] [--ram GiB]
                               Start verified containers without opening an editor; exact command approval
  open [DIR] [--write] [--ram [GiB]]
                               Open a restricted project; RAM defaults to 2 GiB
  code [DIR] [--write] [--ram [GiB]]
                               Isolated OpenCode; same optional RAM storage
  finish                       Finish and sync RAM changes, preserving recovery copies
  discard                      Discard RAM changes after explicit confirmation
  context [TOKENS] [--model MODEL] [--max-context TOKENS]
                               Choose context and reconnect saved Cline (preserves files/history)
  context --saved              Apply the saved choice without prompting again
  memory [TARGET STOP CRITICAL] Set shared free VRAM limits in GiB (AI must be stopped)
  reconnect                    Reconnect existing restricted window; keep Cline preferences
  editor                       Open the separate VS Code window again
  prepare DIR                  Create an independent copy without private/generated files
  status                       Show whether a restricted workspace actually exists
  check                        Verify Docker boundary and report where Cline runs
  stop                         Stop Cline workspace + relay (keep settings)
  gaming                       Stop workspace, then enter manager Gaming mode
  remove                       Remove workspace containers/network, keep project & editor profile
  remove-profile               Remove only the separate editor profile (close its windows first)
  info                         Cline setup instructions
  help                         This help
HELP
}
init(){
  local dependency
  [[ $EUID != 0 ]] || die 'Run as your ordinary Linux user, not root.'
  # Keep the dependency loop variable local; cmd is the requested action.
  for dependency in docker python3 flock realpath timeout; do
    command -v "$dependency" >/dev/null || die "Missing $dependency; nothing installed."
  done
  [[ -d "$STATE" && ! -L "$STATE" && -O "$STATE" && -f "$STATE/owner" && ! -L "$STATE/owner" && -O "$STATE/owner" ]] || die 'Existing local AI installation not found.'
  read -r owner < "$STATE/owner"
  [[ $owner =~ ^[0-9a-f]{32}$ ]] || die 'Invalid installation ownership marker.'
  [[ -f "$HERE/manage-agent.sh" && -f "$HERE/agent-protection.py" ]] || die 'Keep this script beside your v10 manager and agent-protection.py.'
  D info --format '{{.ServerVersion}}' >/dev/null || die 'Cannot access local Docker.'
  if [[ ${cmd:-} != finish && ${cmd:-} != discard ]]; then read_context; fi
}
lock(){ exec 9<"$STATE"; flock -w 2 9 || die 'Another manager operation is active; finish it first.'; }
unlock(){ flock -u 9; exec 9<&-; }
container_id(){
  local v id o r
  v=$(D container inspect --format "{{.Id}} {{index .Config.Labels \"$LABEL\"}} {{index .Config.Labels \"$ROLE\"}}" "$1") || return 1
  read -r id o r <<< "$v"
  [[ $id =~ ^[a-f0-9]{64}$ && $o == "$owner" && $r == "$2" ]] || { say "$R" "Unexpected container ownership: $1" >&2; return 2; }
  printf '%s\n' "$id"
}
exists(){ D container inspect "$1" >/dev/null 2>&1; }
owned(){ container_id "$1" "$2" || die "Cannot verify ownership: $1"; }
net_id(){
  local v id o r
  v=$(D network inspect --format "{{.Id}} {{index .Labels \"$LABEL\"}} {{index .Labels \"$ROLE\"}}" "$NET") || return 1
  read -r id o r <<< "$v"
  [[ $id =~ ^[a-f0-9]{64}$ && $o == "$owner" && $r == network ]] || return 2
  printf '%s\n' "$id"
}
check_private(){
  [[ $(D network inspect --format "{{index .Labels \"$LABEL\"}} {{.Internal}} {{index .Options \"com.docker.network.bridge.gateway_mode_ipv4\"}}" "$PRIVATE") == "$owner true isolated" ]] || die 'Existing private network failed ownership/isolation check.'
}
project_check(){
  local raw=$1
  project=$(realpath -e -- "$raw") || die 'Project directory not found.'
  # The host path is never passed to a shell in the container.
  python3 - "$project" "$HOME" "$HERE" "$STATE" "$PROFILE" <<'PY'
import os,sys,stat,re
from pathlib import Path
p,h,s,a,b=map(lambda x:Path(x).resolve(),sys.argv[1:])
def fail(s): raise SystemExit('ERROR: '+s+'\nNothing was restricted. Choose a narrower, credential-free project folder or a sanitized working copy; existing host Cline is unaffected.')
if not p.is_dir() or p==h or h not in p.parents: fail('Select one project subdirectory inside your home, not your whole home.')
if any(x.startswith('.') for x in p.relative_to(h).parts): fail('Hidden/system directories are not permitted as the selected project.')
if any(ord(c)<32 or ord(c)==127 or c in ',"' for c in str(p)): fail('Unsupported character in project path.')
for x in (s,a,b):
    if p==x or p in x.parents or x in p.parents: fail('Project overlaps manager scripts or private agent/editor state. Move scripts outside the project.')
# Nonrecursive bind mounting is also enforced. Reject nested mountpoints, even same-device binds.
with open('/proc/self/mountinfo') as f:
    for line in f:
        m=Path(re.sub(r'\\([0-7]{3})',lambda z:chr(int(z[1],8)),line.split()[4]))
        if p in m.parents: fail('Nested mount inside the project; use a clean project directory.')
sensitive_dirs={'.ssh','.gnupg','.aws','.kube','.docker','.azure','.password-store'}
sensitive_names={'.env','.netrc','.npmrc','.pypirc','id_rsa','id_ed25519','credentials','credentials.json','secrets.json'}
try:
    for root,dirs,files in os.walk(p,followlinks=False,onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in dirs+files:
            x=Path(root)/name; mode=x.lstat()
            if name in sensitive_dirs or name in sensitive_names or (name.startswith('.env.') and name not in {'.env.example','.env.sample','.env.template'}) or x.suffix.lower() in {'.pem','.key','.p12','.pfx','.jks','.kdbx'}:
                fail('Potential credential inside project: '+str(x.relative_to(p)))
            if stat.S_ISLNK(mode.st_mode):
                target=os.readlink(x)
                if os.path.isabs(target) or not (x.resolve()==p or p in x.resolve().parents): fail('External/absolute symlink: '+str(x.relative_to(p)))
            elif stat.S_ISREG(mode.st_mode):
                if mode.st_nlink!=1: fail('Hard-linked file: '+str(x.relative_to(p))+'. Use an independent copy.')
            elif not stat.S_ISDIR(mode.st_mode): fail('Socket, pipe or device inside project: '+str(x.relative_to(p)))
except (OSError,RuntimeError) as e: fail('Project scan failed: '+str(e))
print('Project scan passed (filename/links guardrail, not a secret scanner).')
PY
}
# This is a command argument, never an inherited environment grant. Validate the
# complete approved operation before init, Docker access, project scan or prompts.
validate_workspace_approval(){
  approved_workspace=0
  [[ ${1:-} == --approve ]] || return 0
  (($# >= 4)) || die 'Usage: --approve WORKSPACE open /absolute/project [--write] [--ram GiB]'
  [[ $2 == WORKSPACE && $3 == open ]] || die 'Approval token does not match the requested command.'
  [[ $4 == /* ]] || die 'Approved workspace creation requires an explicit absolute project path.'
  shift 4
  local write=0 ram=0
  while (($#)); do
    case $1 in
      --write) ((write==0)) || die 'Duplicate --write.'; write=1; shift;;
      --ram)
        ((ram==0)) || die 'Duplicate --ram.'
        (($# >= 2)) && [[ $2 =~ ^([0-9]+([.][0-9]+)?|[.][0-9]+)$ ]] || die 'Approved --ram requires an explicit GiB size.'
        workspace_tool size "$2" >/dev/null || die 'Approved --ram size must be between 0.25 and 64 GiB.'
        ram=1; shift 2;;
      *) die 'Unexpected approved workspace argument.';;
    esac
  done
  approved_workspace=1
}
parse_project(){
  local arg dir= write=0
  while (($#)); do
    arg=$1; shift
    case "$arg" in
      --write) ((write==0)) || die 'Duplicate --write.'; write=1;;
      --ram) storage=ram; if (($#)) && [[ $1 =~ ^([0-9]+([.][0-9]+)?|[.][0-9]+)$ ]]; then ram_size=$1; shift; fi;;
      --*) die "Unknown option: $arg";;
      *) [[ -z $dir ]] || die 'Choose just one project directory.'; dir=$arg;;
    esac
  done
  [[ $storage != ram ]] || workspace_tool size "$ram_size" >/dev/null
  project_check "${dir:-$PWD}"
  access=ro; ((write==0)) || access=rw
  say "$C" "Project: $project"
  if [[ $access == rw ]]; then
    if [[ $storage == ram ]]; then
      say "$Y" "RAM workspace: up to $ram_size GiB. Real files change only with Finish and sync."
      say "$Y" 'RAM contents are lost on power failure or Docker restart; use Finish and sync before either.'
    else
      say "$Y" 'Write access modifies real source files immediately. Use a clean branch or backup.'
    fi
    if [[ ${cmd:-open} != code && $approved_workspace != 1 ]]; then
      read -r -p 'Type WRITE to grant access: ' answer || die 'Confirmation required.'
      [[ $answer == WRITE ]] || die 'Cancelled; no access granted.'
    fi
  else say "$G" 'Project access: READ-ONLY'; fi
}
# Inspect the actual container configuration, not just its name or intended flags.
verify_workspace(){
  local wid rid nid ram_name='' ram_access=''
  if [[ -f "$STATE/ram-workspace/active.json" && $(D container inspect --format '{{(index .Mounts 0).Type}}' "$WORK") == volume ]]; then
    ram_name=$(workspace_tool volume --optional) || return 1
    ram_access=$(workspace_tool access) || return 1
  fi
  wid=$(owned "$WORK" editor) || return 1; rid=$(owned "$RELAY" relay) || return 1; nid=$(net_id) || die 'Unexpected workspace network ownership.'
  D network inspect "$nid" | python3 -c 'import json,sys; n=json.load(sys.stdin)[0]; assert n["Internal"] and not n["EnableIPv6"] and n["Options"].get("com.docker.network.bridge.gateway_mode_ipv4")=="isolated", "Workspace network is not isolated"; assert set(n.get("Containers") or {}) <= set(sys.argv[1:]), "Unexpected peer on workspace network"' "$wid" "$rid" || return 1
  D container inspect "$wid" "$rid" | python3 -c '
import sys,json
w,r=json.load(sys.stdin); net,private,uid,gid,ram_name,ram_access=sys.argv[1:]
def require(x,msg):
    if not x: raise SystemExit("ERROR: "+msg)
for o,networks in ((w,{net}),(r,{net,private})):
    h=o["HostConfig"]; c=o["Config"]
    require(not h["Privileged"] and not h.get("CapAdd") and "ALL" in (h.get("CapDrop") or []),"Unexpected privileges")
    require(not h.get("Devices") and not h.get("DeviceRequests") and not h.get("DeviceCgroupRules"),"Unexpected device access")
    require(any(x.startswith("no-new-privileges") for x in h.get("SecurityOpt") or []) and not any("unconfined" in x for x in h.get("SecurityOpt") or []),"Unexpected security profile")
    require(not h.get("PortBindings") and h.get("PidMode")!="host" and h.get("IpcMode")!="host" and h.get("UTSMode")!="host" and h.get("UsernsMode")!="host","Unexpected host namespace or port")
    require(not h.get("ExtraHosts") and not h.get("Links") and not h.get("GroupAdd"),"Unexpected host/network/group access")
    require(not h.get("Binds") and not h.get("VolumesFrom"),"Unexpected extra mounts")
    require(set(o["NetworkSettings"]["Networks"])==networks,"Unexpected network attachments")
    require(c["User"]==uid+":"+gid and h["RestartPolicy"]["Name"]=="no","Unexpected user or restart policy")
    require(h["Memory"]>0 and h["MemorySwap"]==h["Memory"] and h["NanoCpus"]>0,"Resource cap missing")
mounts=w["Mounts"]; hm=w["HostConfig"].get("Mounts") or []
require(len(mounts)==1 and mounts[0]["Destination"]=="/workspace","Expected exactly one project mount")
if mounts[0]["Type"]=="bind":
    require(len(hm)==1 and hm[0].get("BindOptions",{}).get("NonRecursive") is True,"Recursive bind restriction missing")
else:
    require(mounts[0]["Type"]=="volume" and ram_name and mounts[0].get("Name")==ram_name,"Unexpected RAM project volume")
    require(len(hm)==1 and hm[0].get("VolumeOptions",{}).get("NoCopy") is True,"RAM mount must disable image copy")
    require(mounts[0]["RW"]==(ram_access=="rw"),"RAM write access differs from the approved session")
require(not r["Mounts"] and r["HostConfig"]["ReadonlyRootfs"],"Unexpected relay storage")
require(r["HostConfig"].get("Sysctls",{}).get("net.ipv4.ip_forward")=="0","Relay IP forwarding must be disabled")
print("Project mount:",mounts[0]["Source"],"-> /workspace ("+("read/write" if mounts[0]["RW"] else "read-only")+")")
print("PASS: one project mount; isolated network; no host ports, Docker socket or GPU devices; non-root; resource caps.")
' "$NET" "$PRIVATE" "$(id -u)" "$(id -g)" "$ram_name" "$ram_access"
}
# This HTTP gateway exposes inference and model discovery only. No pull/push/create/delete/copy.
load_relay(){
  relay_js=$(cat -- "$HERE/inference-relay.js") || die 'Missing canonical inference-relay.js; restore the LinuxUtils checkout.'
}

start_workspace(){
  load_relay
  local image claw_owner probe oldmount oldrw wid rid nid memory=4g mount_kind
  if ((approved_workspace==0)); then command -v code >/dev/null || die 'VS Code command code is not available. Existing OpenCode option still works.'; fi
  check_private
  # Deliberately use the image already installed by the manager (immutable local image ID).
  claw_owner=$(D container inspect --format "{{index .Config.Labels \"$LABEL\"}}" "$BASE-claw") || die 'OpenClaw missing.'
  [[ $claw_owner == "$owner" ]] || die 'Wrong OpenClaw ownership.'
  image=$(D container inspect --format '{{.Image}}' "$BASE-claw") || die 'Cannot identify existing image.'
  [[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || die 'Invalid image ID.'
  [[ $(D image inspect --format '{{len .Config.Volumes}}' "$image") == 0 ]] || die 'Existing image declares additional storage; refusing an unexpected mount.'
  if exists "$WORK"; then
    mount_kind=$(D container inspect --format '{{(index .Mounts 0).Type}}' "$WORK")
    [[ ( $storage == direct && $mount_kind == bind ) || ( $storage == ram && $mount_kind == volume ) ]] || die 'Storage mode differs. Use Configure; finish any pending RAM workspace first.'
  fi
  if [[ $storage == ram ]]; then
    local -a ram_args=(begin "$project" --size-gib "$ram_size" --image "$image")
    [[ $access != rw ]] || ram_args+=(--write)
    say "$C" "Preparing RAM project copy ($ram_size GiB maximum)..."
    workspace_tool "${ram_args[@]}" >/dev/null || return 1
    memory=$(workspace_tool memory) || return 1
  fi
  # Preflight before starting AI or creating any persistent resources.
  if exists "$WORK" || exists "$RELAY" || D network inspect "$NET" >/dev/null 2>&1; then
    verify_workspace || die 'Incomplete workspace; run remove before retrying.'
    oldmount=$(D container inspect --format '{{(index .Mounts 0).Source}}' "$WORK")
    [[ $storage != ram ]] || oldmount=$(workspace_tool source)
    oldrw=$(D container inspect --format '{{(index .Mounts 0).RW}}' "$WORK")
    [[ $oldmount == "$project" && ( ( $oldrw == true && $access == rw ) || ( $oldrw == false && $access == ro ) ) ]] || die 'A different project/access mode is saved. Close the sandbox VS Code window and run remove first.'
  else
    probe=$(D run --rm --pull never --network none --cap-drop ALL --security-opt no-new-privileges --entrypoint /bin/sh "$image" -c 'set -e; id -u node; id -g node; for x in bash tar node sleep; do command -v "$x" >/dev/null; done; test -d /home/node') || die 'Existing image lacks VS Code prerequisites.'
    [[ $probe == "$(id -u)"$'\n'"$(id -g)" ]] || die 'Container node user UID/GID does not match your host; refusing to change ownership.'
  fi
  # This is an explicit AI start, through the existing watchdog-aware manager.
  bash "$HERE/manage-agent.sh" ai on || die 'AI services could not start.'
  if ((approved_workspace==0)) && [[ -t 0 ]]; then bash "$HERE/manage-agent.sh" context || return 1; fi
  read_context
  [[ $CONTEXT_LIMITS != '{}' ]] || die 'Choose context first: bash restrict-agent.sh context TOKENS'
  if exists "$WORK"; then context_workspace --saved; else bash "$HERE/manage-agent.sh" context-default || return 1; fi
  lock
  [[ ! -e "$STATE/protection-block" ]] || die 'Protective shutdown active; inspect the manager report.'
  python3 "$HERE/agent-protection.py" require-active || die 'AI protection is not active.'
  [[ $(D container inspect --format '{{.State.Running}}' "$BASE-ollama") == true ]] || die 'Ollama not running.'
  if exists "$WORK"; then
    verify_workspace || die 'Saved configuration changed.'
    rid=$(owned "$RELAY" relay); wid=$(owned "$WORK" editor)
    D start "$rid" "$wid" >/dev/null || die 'Could not start saved workspace; use stop and retry.'
  else
    # Roll back only resources created during this invocation, in reverse order.
    (
      local created_net='' created_relay='' created_work=''
      rollback(){ local rc=$?; trap - EXIT INT TERM; if ((rc)); then
        [[ -z $created_work ]] || D rm -fv "$created_work" >/dev/null || true
        [[ -z $created_relay ]] || D rm -fv "$created_relay" >/dev/null || true
        [[ -z $created_net ]] || D network rm "$created_net" >/dev/null || true
        say "$Y" 'Workspace creation failed; scoped rollback attempted. AI services may still be running.' >&2
      fi; exit "$rc"; }
      trap rollback EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
      created_net=$(D network create --driver bridge --internal --ipv6=false --opt com.docker.network.bridge.gateway_mode_ipv4=isolated --label "$LABEL=$owner" --label "$ROLE=network" "$NET")
      common=(--pull never --label "$LABEL=$owner" --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --restart no --init --no-healthcheck -e HTTP_PROXY= -e HTTPS_PROXY= -e ALL_PROXY= -e NO_PROXY= -e http_proxy= -e https_proxy= -e all_proxy= -e no_proxy= --log-opt max-size=5m --log-opt max-file=2)
      created_relay=$(D create --name "$RELAY" "${common[@]}" --label "$ROLE=relay" --network "$PRIVATE" --sysctl net.ipv4.ip_forward=0 --read-only --pids-limit 64 --cpus 0.5 --memory 256m --memory-swap 256m --env "MINT_AI_CONTEXT_LIMITS=$CONTEXT_LIMITS" --env MINT_AI_RELAY_VERSION=5 --entrypoint node "$image" -e "$relay_js")
      D network connect --alias ai-api "$NET" "$created_relay"
      mount="type=bind,src=$project,dst=/workspace,bind-recursive=disabled"
      [[ $access == rw ]] || mount+=',readonly'
      [[ $storage != ram ]] || mount=$(workspace_tool mount)
      created_work=$(D create --name "$WORK" "${common[@]}" --label "$ROLE=editor" --network "$NET" --pids-limit 512 --cpus 4 --memory "$memory" --memory-swap "$memory" --mount "$mount" --workdir /workspace -e HOME=/home/node -e USER=node -e LOGNAME=node --entrypoint /bin/sh "$image" -c 'exec sleep infinity')
      D start "$created_relay" "$created_work" >/dev/null
      verify_workspace
    )
  fi
  unlock
  local i ready=0
  for ((i=0;i<10;i++)); do
    if D exec "$WORK" node -e 'fetch("http://ai-api:11434/api/tags",{signal:AbortSignal.timeout(2000)}).then(r=>{if(!r.ok)process.exit(1)}).catch(()=>process.exit(1))' >/dev/null 2>&1; then ready=1; break; fi
    [[ ! -e "$STATE/protection-block" ]] || break
    sleep 1
  done
  if (( ! ready )); then stop_workspace; die 'Local model API did not become ready; workspace stopped. Check manager status/protection.'; fi
  check_workspace --boundary-only || { stop_workspace; die 'Workspace verification failed; workspace stopped.'; }
  if ((approved_workspace)); then
    say "$G" 'Verified restricted workspace started without opening a desktop editor.'
    say "$C" 'Connect separately with: bash restrict-agent.sh editor'
  else editor; fi
}
check_workspace(){
  if ! exists "$WORK"; then
    say "$Y" 'NOT RESTRICTED: no workspace container exists. Run: bash restrict-agent.sh configure'
    host_agent_warning
    return 3
  fi
  verify_workspace || return 1
  local wid rid
  wid=$(owned "$WORK" editor); rid=$(owned "$RELAY" relay)
  D ps -a --filter "id=$wid" --filter "id=$rid" --format 'table {{.Names}}\t{{.Status}}' || return 1
  if [[ $(D container inspect --format '{{.State.Running}}' "$wid") != true ]]; then say "$Y" 'NOT RUNNING: workspace stopped; use resume. Host Cline is unaffected.'; return 3; fi
  [[ $(D exec "$rid" cat /proc/sys/net/ipv4/ip_forward) == 0 ]] || { say "$R" 'Relay IP forwarding is not disabled.' >&2; return 1; }
  D exec "$wid" node -e '
(async()=>{for(const [p,want] of [["/api/tags",200],["/api/pull",403]]){let r=await fetch("http://ai-api:11434"+p,{signal:AbortSignal.timeout(10000)});if(r.status!==want)throw Error(p+" HTTP "+r.status+" expected "+want);if(p==="/api/tags"){let j=await r.json();console.log("Available local models:",j.models.map(m=>m.name).join(", "));}}console.log("PASS: inference API reachable; model-management endpoint denied.");})().catch(e=>{console.error(e.message);process.exit(1)})' || return 1
  if [[ ${1:-} != --boundary-only ]]; then
    host_agent_warning
    runtime_check "$wid" || return $?
  fi
}
stop_workspace(){
  local id name role
  lock
  for role in editor relay; do
    if [[ $role == editor ]]; then name=$WORK; else name=$RELAY; fi
    if exists "$name"; then id=$(owned "$name" "$role") || return 1; D stop -t 5 "$id" >/dev/null || die "Failed to stop $name"; fi
  done
  unlock
  say "$G" 'Workspace stopped. Its VS Code server/extensions and project mount configuration are retained.'
}
finish_project(){
  workspace_tool "$@" || return 1
  if exists "$WORK" && [[ $(D container inspect --format '{{(index .Mounts 0).Name}}' "$WORK") == "$BASE-project-ram" ]]; then
    stop_workspace
  fi
}
remove_workspace(){
  local id role name nid=''
  read -r -p 'Close sandbox VS Code windows first. Type REMOVE to remove workspace containers/network: ' answer || die 'Confirmation required.'
  [[ $answer == REMOVE ]] || die 'Cancelled.'
  lock
  if D network inspect "$NET" >/dev/null 2>&1; then nid=$(net_id) || die 'Unexpected network ownership.'; fi
  # Validate all existing resources before deleting anything.
  local -a ids=()
  for role in editor relay; do
    if [[ $role == editor ]]; then name=$WORK; else name=$RELAY; fi
    if exists "$name"; then id=$(owned "$name" "$role") || return 1; ids+=("$id"); fi
  done
  for id in "${ids[@]}"; do D rm -f "$id" >/dev/null || die 'Container removal incomplete.'; done
  [[ -z $nid ]] || D network rm "$nid" >/dev/null || die 'Network removal incomplete (another container attached?).'
  unlock
  say "$G" 'Removed workspace resources only. Project files, model storage and existing editor profile remain.'
}
# Optional independent source copy for projects that also contain private runtime material.
# This is a filename/link guardrail, not a content-secret scanner or automatic synchronization.
prepare_copy(){
  python3 - "$1" "$HOME" "$HERE" "$STATE" "$PROFILE" <<'PYCLEAN'
import json,os,shutil,stat,sys,tempfile,re
from pathlib import Path
src,home,manager,state,profile=map(lambda x:Path(x).resolve(),sys.argv[1:])
base=home/'Projects/ai-workspaces'
def fail(s):raise SystemExit('ERROR: '+s)
if not src.is_dir() or home not in src.parents or any(x.startswith('.') for x in src.relative_to(home).parts):fail('Choose a non-hidden project subdirectory inside your home.')
if any(src==p or src in p.parents or p in src.parents for p in (manager,state,profile,base)):fail('Source overlaps private agent state or working-copy storage.')
for p in (home/'Projects',base):
    if p.is_symlink() or (p.exists() and (not p.is_dir() or p.stat().st_uid!=os.getuid())):fail('Unsafe working-copy parent.')
    p.mkdir(mode=0o700,exist_ok=True)
if base.resolve()!=base:fail('Working-copy path includes a symlink.')
# Skip complete private/generated trees before traversing them, including inaccessible database data.
skip_dirs={'.git','.aws','.ssh','.gnupg','.kube','.docker','.azure','.password-store','.local','.idea','.vscode','.codex','.agents',
 '.cline','.devcontainer','node_modules','target','dist','build','out','dbdata','backup','Artifacts','systemFolder','secrets','legacy','jdk-19','__pycache__','.gradle','.cache'}
skip_names={'.env','.netrc','.npmrc','.pypirc','id_rsa','id_ed25519','credentials','credentials.json','secrets.json','.git','.devcontainer.json'}
private_suffix={'.pem','.key','.p12','.pfx','.jks','.kdbx','.log','.deployed','.ignored','.undeployed'}
mountpoints=set()
with open('/proc/self/mountinfo') as f:
    for line in f:
        mountpoints.add(Path(re.sub(r'\\([0-7]{3})',lambda z:chr(int(z[1],8)),line.split()[4])))
excluded=[];files=0;total=0;dst=Path(tempfile.mkdtemp(prefix=src.name+'-',dir=base))
try:
    for root,dirs,names in os.walk(src,followlinks=False,onerror=lambda e: (_ for _ in ()).throw(e)):
        rel=Path(root).relative_to(src);out=dst/rel;out.mkdir(mode=0o700,parents=True,exist_ok=True)
        for name in list(dirs):
            p=Path(root)/name
            if name in skip_dirs or name in skip_names or name.startswith('.env.') or p.is_symlink() or p in mountpoints or p.is_mount():
                dirs.remove(name);excluded.append(str(p.relative_to(src))+'/')
        for name in names:
            p=Path(root)/name;meta=p.lstat()
            private=(name in skip_names or name.startswith('.env.') and name not in {'.env.example','.env.sample','.env.template'}
                or p.suffix.lower() in private_suffix or '.log.' in name or name.endswith('.properties') and not name.endswith('.template.properties'))
            if private or p in mountpoints or not stat.S_ISREG(meta.st_mode):excluded.append(str(p.relative_to(src)));continue
            # Open without following a swapped symlink; hard-linked sources become independent copies.
            fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,'rb') as f:
                current=os.fstat(f.fileno())
                if not stat.S_ISREG(current.st_mode):raise ValueError('Source changed during copy')
                if current.st_size>100*1024*1024:excluded.append(str(p.relative_to(src))+' (over 100 MiB)');continue
                with open(out/name,'xb') as target:shutil.copyfileobj(f,target)
                (out/name).chmod(0o700 if meta.st_mode&0o111 else 0o600)
                files+=1;total+=current.st_size
            if total>2*1024**3:raise ValueError('Source copy exceeds 2 GiB; choose a narrower folder')
    (dst/'AI-COPY-ORIGIN.json').write_text(json.dumps({'source':str(src),'files':files,'excluded':sorted(excluded),
        'synchronization':'Independent working copy. Review and copy changes back yourself; no automatic sync.',
        'coverage':'Filename/links guardrail only; review file contents for credentials before AI use.'},indent=2)+'\n')
except (OSError,ValueError):
    shutil.rmtree(dst);raise SystemExit('Copy failed; incomplete working copy removed. Original source was not modified.')
print('Created independent working copy: '+str(dst),file=sys.stderr)
print(str(files)+' files; '+str(len(excluded))+' private/generated entries excluded. See AI-COPY-ORIGIN.json.',file=sys.stderr)
print('Review contents before sharing. Changes here DO NOT automatically update the original project.',file=sys.stderr)
print(dst)
PYCLEAN
}

# The host model bridge does not sandbox file tools. Show live host sessions separately.
host_agent_warning(){
  python3 - <<'PYHOST'
import json,os,stat
from pathlib import Path
sessions=Path.home()/'.cline/data/sessions'
active=[]
for p in sessions.glob('*/*.json'):
    if p.name.endswith(('.messages.json','.compaction.json')):continue
    try:
        fd=os.open(p,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
        try:
            st=os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size>65536:continue
            s=json.loads(os.read(fd,65537))
        finally:os.close(fd)
        pid=s.get('pid')
        if s.get('status')=='running' and isinstance(pid,int) and pid>0:
            os.kill(pid,0)
            active.append(s.get('workspace_root') or s.get('cwd') or '(unknown project)')
    except (OSError,ValueError,TypeError):continue
if active:
    print('HOST CLINE IS STILL ACTIVE — NOT RESTRICTED by this script:')
    for folder in sorted(set(active)):print('  '+json.dumps(folder,ensure_ascii=False))
    print('Cancel the task in its existing Cline window. Start a NEW task in the RESTRICTED AI container window.')
else:print('No live host Cline session found in current Cline session records (not a system-wide sandbox claim).')
PYHOST
}
# Reuse installed extension PROGRAM files only, never host Cline state or credentials.
prepare_extensions(){
  local dc
  dc=$(extension_source ms-vscode-remote.remote-containers) || die 'Install Microsoft Dev Containers in your normal VS Code, then rerun configure.'
  CLINE_SOURCE=$(extension_source saoudrizwan.claude-dev) || die 'Install Cline in your normal VS Code, then rerun configure.'
  python3 - "$dc" "$PROFILE/extensions" <<'PYCOPY'
import os,sys,shutil,json
from pathlib import Path
src,dst=map(Path,sys.argv[1:]); target=dst/src.name
if target.exists():
    if target.is_symlink() or not target.is_dir() or target.stat().st_uid!=os.getuid():raise SystemExit('Unsafe separate-profile extension directory.')
    if json.loads((target/'package.json').read_text()).get('version')!=json.loads((src/'package.json').read_text()).get('version'):raise SystemExit('Unexpected extension version in separate profile.')
else:shutil.copytree(src,target,symlinks=False)
print('Prepared Dev Containers locally; Cline will be installed only inside Docker.')
PYCOPY
}
extension_source(){
  python3 - "$HOME/.vscode/extensions" "$1" <<'PYSOURCE'
import json,sys,os
from pathlib import Path
root=Path(sys.argv[1]); extension=sys.argv[2]; found=[]
for p in root.glob(extension+'-*'):
    try:
        j=json.loads((p/'package.json').read_text())
        if p.is_symlink() or p.stat().st_uid!=os.getuid() or j.get('publisher')+'.'+j.get('name')!=extension:continue
        version=tuple(int(n) for n in j['version'].split('.'))
        found.append((version,p.resolve()))
    except (OSError,ValueError,TypeError,KeyError):continue
if not found:raise SystemExit(1)
print(max(found)[1])
PYSOURCE
}
prepare_remote_editor(){
  local wid extension
  wid=$(owned "$WORK" editor) || return 1
  extension=$(basename -- "$CLINE_SOURCE")
  [[ $extension == saoudrizwan.claude-dev-* ]] || die 'Unexpected Cline extension source.'
  # The container has no internet. Copy the already installed trusted extension offline.
  D exec "$wid" mkdir -p /home/node/.vscode-server/extensions
  if ! D exec "$wid" test -f "/home/node/.vscode-server/extensions/$extension/package.json"; then
    D cp "$CLINE_SOURCE" "$wid:/home/node/.vscode-server/extensions/$extension"
  fi
  # Every write is within the container's own home. No host configuration is imported.
  D exec -i "$wid" node - "$MODEL" "$CTX" "${1:-setup}" <<'PYNODE'
const fs=require('fs'),path=require('path');
const model=process.argv[2],context=Number(process.argv[3]),root='/home/node/.cline/data';
const parents=file=>{
 if(!file.startsWith('/home/node/')||path.resolve(file)!==file)throw Error('Unsafe editor state path');
 let current='';
 for(const part of path.dirname(file).split('/').filter(Boolean)){
  current+='/'+part;let st;
  try{st=fs.lstatSync(current);}catch(e){if(e.code!=='ENOENT')throw e;
   fs.mkdirSync(current,{mode:0o700});st=fs.lstatSync(current);}
  if(!st.isDirectory()||st.isSymbolicLink())throw Error('Unsafe editor state directory: '+current);
 }
};
const regular=(fd,file)=>{const st=fs.fstatSync(fd);
 if(!st.isFile()||st.nlink!==1)throw Error('Unsafe editor state file: '+file);return st;};
const readState=file=>{parents(file);let fd;
 try{
  try{fd=fs.openSync(file,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);}
  catch(e){if(e.code==='ENOENT')return {};if(e.code==='ELOOP')throw Error('Unsafe editor state file: '+file);throw e;}
  const maximum=1024*1024;if(regular(fd,file).size>maximum)throw Error('Editor state file is too large');
  const b=Buffer.alloc(maximum+1),n=fs.readSync(fd,b,0,b.length,0);
  if(n>maximum)throw Error('Editor state file is too large');
  const state=JSON.parse(b.subarray(0,n).toString('utf8'));
  if(!state||typeof state!=='object'||Array.isArray(state))throw Error('Invalid editor state object');return state;
 }finally{if(fd!==undefined)fs.closeSync(fd);}
};
const put=(file,data)=>{parents(file);let fd;
 try{
  try{fd=fs.openSync(file,fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK,0o600);}
  catch(e){if(e.code==='ELOOP')throw Error('Unsafe editor state file: '+file);throw e;}
  regular(fd,file);fs.fchmodSync(fd,0o600);fs.ftruncateSync(fd,0);
  fs.writeFileSync(fd,JSON.stringify(data,null,2)+'\n','utf8');
 }finally{if(fd!==undefined)fs.closeSync(fd);}
};
const stateFile=root+'/globalState.json';
let state=readState(stateFile);
if(process.argv[4]==='context-only'){
 Object.assign(state,{ollamaApiOptionsCtxNum:String(context),planModeOllamaModelId:model,actModeOllamaModelId:model});
 put(stateFile,state);
 const providers=readState(root+'/settings/providers.json');
 const provider=providers.providers?.ollama;
 if(provider)Object.assign(provider.settings,{model,contextWindow:context});
 put(root+'/settings/providers.json',providers);
 console.log('Updated remote Cline context to '+context+'; task history and approval settings preserved.');process.exit(0);
}
const previousApprovals=state.autoApprovalSettings;
const keepApprovals=previousApprovals&&typeof previousApprovals==='object'
 &&typeof previousApprovals.enabled==='boolean'&&previousApprovals.actions&&typeof previousApprovals.actions==='object';
Object.assign(state,{welcomeViewCompleted:true,mode:'act',planModeApiProvider:'ollama',actModeApiProvider:'ollama',
 ollamaBaseUrl:'http://ai-api:11434',planModeOllamaModelId:model,actModeOllamaModelId:model,ollamaApiOptionsCtxNum:String(context),
 telemetrySetting:'disabled',openTelemetryEnabled:false,backgroundEditEnabled:false,enableParallelToolCalling:false,
 hooksEnabled:false,multiRootEnabled:false,browserSettings:{disableToolUse:true},webSearchEnabled:false,mcpMarketplaceEnabled:false,subagentsEnabled:false,worktreesEnabled:false,cloudSessionsEnabled:false,
 autoApprovalSettings:keepApprovals?previousApprovals:{version:28,enabled:false,maxRequests:20,favorites:[],enableNotifications:false,
 actions:{readFiles:false,readFilesExternally:false,editFiles:false,editFilesExternally:false,executeSafeCommands:false,executeAllCommands:false,useBrowser:false,useMcp:false}}});
put(stateFile,state);
// Preserve only validated local reasoning preferences, never credentials/headers/endpoints.
const previousReasoning=readState(root+'/settings/providers.json').providers?.ollama?.settings?.reasoning;
const reasoning={};
if(previousReasoning&&typeof previousReasoning==='object'&&!Array.isArray(previousReasoning)){
 if(typeof previousReasoning.enabled==='boolean')reasoning.enabled=previousReasoning.enabled;
 if(['none','low','medium','high','xhigh','max'].includes(previousReasoning.effort))reasoning.effort=previousReasoning.effort;
 if(Number.isInteger(previousReasoning.budgetTokens)&&previousReasoning.budgetTokens>0&&previousReasoning.budgetTokens<=context)
  reasoning.budgetTokens=previousReasoning.budgetTokens;
}
put(root+'/settings/providers.json',{version:1,lastUsedProvider:'ollama',modes:{},providers:{ollama:{settings:{provider:'ollama',model,contextWindow:context,baseUrl:'http://ai-api:11434',
 ...(Object.keys(reasoning).length?{reasoning}:{})},updatedAt:new Date().toISOString(),tokenSource:'manual'}}});
put(root+'/settings/global-settings.json',{autoUpdateEnabled:false,telemetryOptOut:true});
put(root+'/settings/cline_mcp_settings.json',{mcpServers:{}});
put('/home/node/.vscode-server/data/Machine/settings.json',{'remote.autoForwardPorts':false,'remote.restoreForwardedPorts':false,
 'task.allowAutomaticTasks':'off','git.enabled':false,'git.terminalAuthentication':false,'git.useIntegratedAskPass':false,
 'terminal.integrated.defaultProfile.linux':'bash','telemetry.telemetryLevel':'off','extensions.ignoreRecommendations':true,
 'remote.extensionKind':{'saoudrizwan.claude-dev':['workspace']}});
console.log('Prepared remote Cline: local Ollama only, '+context+' context, '+(keepApprovals?'saved approval preferences preserved':'automatic approvals off')+', no MCP servers.');
PYNODE
}
# Replace only the inference relay when its selected per-model limits change.
# The editor container and all its task data are retained.
refresh_relay(){
  load_relay
  local old image replacement='' previous="$RELAY-context-old"
  old=$(owned "$RELAY" relay) || return 1
  image=$(D inspect --format '{{.Image}}' "$old") || return 1
  [[ $image =~ ^sha256:[a-f0-9]{64}$ ]] || die 'Unexpected relay image.'
  ! exists "$previous" || die 'Interrupted context relay update exists; inspect before retrying.'
  (
    local renamed=0 committed=0
    rollback_context(){ local rc=$?; trap - EXIT INT TERM
      if ((rc && !committed)); then
        [[ -z $replacement ]] || D rm -f "$replacement" >/dev/null || true
        if ((renamed)); then D rename "$old" "$RELAY" >/dev/null || true; fi
      fi
      exit "$rc"
    }
    trap rollback_context EXIT; trap 'exit 130' INT; trap 'exit 143' TERM
    D rename "$old" "$previous"; renamed=1
    replacement=$(D create --name "$RELAY" --pull never --label "$LABEL=$owner" --label "$ROLE=relay" \
      --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges --restart no --init --no-healthcheck \
      -e HTTP_PROXY= -e HTTPS_PROXY= -e ALL_PROXY= -e NO_PROXY= -e http_proxy= -e https_proxy= -e all_proxy= -e no_proxy= \
      --log-opt max-size=5m --log-opt max-file=2 --network "$PRIVATE" --sysctl net.ipv4.ip_forward=0 --read-only \
      --pids-limit 64 --cpus 0.5 --memory 256m --memory-swap 256m \
      --env "MINT_AI_CONTEXT_LIMITS=$CONTEXT_LIMITS" --env MINT_AI_RELAY_VERSION=5 --entrypoint node "$image" -e "$relay_js")
    D network connect --alias ai-api "$NET" "$replacement"
    verify_workspace || exit 1
    D rm "$old" >/dev/null
    committed=1
  )
}
context_workspace(){
  local wid='' previous_context version limits current
  if [[ ${1:-} == --saved ]]; then
    (($#==1)) || die 'Unexpected context arguments.'
  else
    bash "$HERE/manage-agent.sh" context "$@" || return 1
  fi
  read_context
  [[ $CONTEXT_LIMITS != '{}' ]] || die 'No context choice saved. Run: bash restrict-agent.sh context'
  if ! exists "$WORK"; then
    bash "$HERE/manage-agent.sh" context-default || return 1
    return 0
  fi
  verify_workspace || return 1
  wid=$(owned "$WORK" editor) || return 1
  if [[ $(D inspect --format '{{.State.Running}}' "$wid") != true ]]; then D start "$wid" >/dev/null || return 1; fi
  version=$(D inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$RELAY" | sed -n 's/^MINT_AI_RELAY_VERSION=//p')
  limits=$(D inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$RELAY" | sed -n 's/^MINT_AI_CONTEXT_LIMITS=//p')
  current=$(D inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$BASE-ollama" | sed -n 's/^OLLAMA_CONTEXT_LENGTH=//p')
  previous_context=$(D exec "$wid" node -e 'const fs=require("fs");const read=p=>{let fd;try{fd=fs.openSync(p,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);const s=fs.fstatSync(fd);if(!s.isFile()||s.nlink!==1||s.size>1048576)throw Error("Unsafe Cline settings");return JSON.parse(fs.readFileSync(fd,"utf8"));}catch(e){if(e.code==="ENOENT")return {};throw e;}finally{if(fd!==undefined)fs.closeSync(fd);}};const s=read("/home/node/.cline/data/globalState.json"),p=read("/home/node/.cline/data/settings/providers.json").providers?.ollama?.settings;console.log(Number(s.ollamaApiOptionsCtxNum)===Number(process.argv[2])&&s.planModeOllamaModelId===process.argv[1]&&s.actModeOllamaModelId===process.argv[1]&&Number(p?.contextWindow)===Number(process.argv[2])&&p?.model===process.argv[1]?String(s.ollamaApiOptionsCtxNum):"");' "$MODEL" "$CTX")
  if [[ $version == 5 && $limits == "$CONTEXT_LIMITS" && $current == "$CTX" && $previous_context == "$CTX" && $(python3 "$HERE/agent-protection.py" configured) == yes ]]; then
    bash "$HERE/manage-agent.sh" ai on || return 1
    D start "$RELAY" "$wid" >/dev/null || return 1
    say "$G" "Saved context already applied: $MODEL / $CTX tokens."
    return 0
  fi
  say "$Y" "Applying $CTX tokens. The restricted editor reconnects; project files and Cline task history are retained."
  prepare_extensions
  prepare_remote_editor context-only
  stop_workspace
  bash "$HERE/manage-agent.sh" context-default || return 1
  lock
  refresh_relay || { unlock; return 1; }
  D start "$RELAY" "$wid" >/dev/null || { unlock; return 1; }
  unlock
  check_workspace --boundary-only || return 1
  say "$G" "Applied: $MODEL / $CTX tokens. Reconnect the existing RESTRICTED AI window; resume or start a task there."
}
# Runtime evidence is separate from a container merely existing. Missing evidence is a failure, not PASS.
runtime_check(){
  local wid=$1 source
  source=$(D container inspect --format '{{(index .Mounts 0).Source}}' "$wid")
  if [[ $(D container inspect --format '{{(index .Mounts 0).Type}}' "$wid") == volume ]]; then source=$(workspace_tool source); fi
  D exec -i "$wid" node - "$source" <<'PYCHECK'
const fs=require('fs'),net=require('net'),hostProject=process.argv[2];
const fail=s=>{console.error('FAIL: '+s);process.exit(1);};
if(process.getuid()===0)fail('Editor tools run as root');
for(const p of ['/var/run/docker.sock','/run/docker.sock',hostProject])if(fs.existsSync(p))fail('Unexpected host access: '+p);
for(const k of ['SSH_AUTH_SOCK','GIT_ASKPASS','SSH_ASKPASS'])if(process.env[k])fail('Credential forwarding present: '+k);
console.log('PASS: runtime is non-root; original host path and Docker socket are inaccessible.');
const readSession=p=>{let fd;
 try{fd=fs.openSync(p,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);
  const st=fs.fstatSync(fd);if(!st.isFile()||st.size>65536)return null;
  const b=Buffer.alloc(65537),n=fs.readSync(fd,b,0,b.length,0);if(n>65536)return null;
  return JSON.parse(b.subarray(0,n).toString('utf8'));
 }catch{return null;}finally{if(fd!==undefined)fs.closeSync(fd);}};
const root='/home/node/.cline/data/sessions';let verified=false;
if(fs.existsSync(root))for(const d of fs.readdirSync(root)){
 const p=root+'/'+d+'/'+d+'.json';if(!fs.existsSync(p))continue;
 try{const s=readSession(p);
  if(!s||s.status!=='running'||!Number.isInteger(s.pid))continue;
  process.kill(s.pid,0);
  const proc=fs.readFileSync('/proc/'+s.pid+'/cmdline','utf8');
  const folder=s.workspace_root||s.cwd;
  if((folder==='/workspace'||folder?.startsWith('/workspace/'))&&proc.includes('.vscode-server')&&s.provider==='ollama'){
   console.log('PASS: active Cline runs inside Docker at '+folder+' using '+s.model);verified=true;
  }
 }catch{}
}
if(!verified){console.error('NOT VERIFIED: no active container-side Cline task. In the RESTRICTED AI window, open Cline and start a new task, then run check again.');process.exitCode=3;}
PYCHECK
}

# Separate local VS Code instance, without importing your main editor's logins or credentials.
profile_prepare(){
  python3 - "$PROFILE" <<'PY'
import json,os,sys,stat
from pathlib import Path
p=Path(sys.argv[1]); marker=p/'managed-profile-v1'
def fail(s):raise SystemExit('ERROR: '+s)
if p.is_symlink() or p.resolve()!=p.absolute():fail('Editor profile path includes a symlink; refusing.')
if p.exists():
    if not p.is_dir() or p.stat().st_uid!=os.getuid() or marker.is_symlink() or not marker.is_file() or marker.read_text()!='mint-ai-workspace-v1\n':fail('Existing profile is not managed by this script.')
else:
    p.mkdir(mode=0o700);marker.write_text('mint-ai-workspace-v1\n')
for d in ('home','config','data','cache','docker','extensions','user-data','user-data/User'):
    x=p/d
    if x.is_symlink() or (x.exists() and (not x.is_dir() or x.stat().st_uid!=os.getuid())):fail('Unexpected profile directory: '+d)
    x.mkdir(mode=0o700,exist_ok=True)
settings=p/'user-data/User/settings.json'
if settings.is_symlink():fail('Unexpected settings symlink.')
try: j=json.loads(settings.read_text()) if settings.exists() else {}
except (OSError,ValueError):fail('Separate profile settings are not plain JSON; fix them or reset the separate profile.')
if not isinstance(j,dict):fail('Invalid separate profile settings.')
j.update({'remote.extensionKind':{'saoudrizwan.claude-dev':['workspace']},'remote.autoForwardPorts':False,'dev.containers.mountWaylandSocket':False,'dev.containers.experimentalMountGitWorktreeCommonDir':False,'remote.restoreForwardedPorts':False,'dev.containers.copyGitConfig':False,'dev.containers.gitCredentialHelperConfigLocation':'none','dev.containers.dockerCredentialHelper':False,'dev.containers.githubCLILoginWithToken':False,'dev.containers.defaultExtensions':[],'git.enabled':False,'git.terminalAuthentication':False,'git.useIntegratedAskPass':False,'github.gitAuthentication':False,'telemetry.telemetryLevel':'off','extensions.ignoreRecommendations':True,'extensions.autoUpdate':False,'window.title':'RESTRICTED AI · ${remoteName} · ${rootName}','extensions.autoCheckUpdates':False,'task.allowAutomaticTasks':'off','security.workspace.trust.enabled':True})
# Replace atomically within the private profile only.
import tempfile
fd,tmp=tempfile.mkstemp(dir=settings.parent,prefix='settings-');
with os.fdopen(fd,'w') as f:json.dump(j,f,indent=2);f.write('\n')
os.replace(tmp,settings)
# The host-side Dev Containers process gets a blank Git config and Docker config directory.
x=p/'empty.gitconfig'
if x.is_symlink() or (x.exists() and (not x.is_file() or x.stat().st_nlink!=1)):fail('Unexpected Git configuration file.')
x.write_text('')
PY
}
editor(){
  command -v code >/dev/null || die 'VS Code command code is missing.'
  profile_prepare
  verify_workspace || die 'No verified restricted workspace. Run configure first.'
  check_workspace --boundary-only || die 'Workspace or inference boundary check failed. Run resume.'
  [[ $(D container inspect --format '{{.State.Running}}' "$WORK") == true ]] || die 'Restricted workspace is stopped. Run resume.'
  prepare_extensions
  prepare_remote_editor "${1:-setup}"
  local authority
  authority=$(python3 - "$WORK" <<'PYURI'
import json,sys
print('attached-container+'+json.dumps({'containerName':'/'+sys.argv[1],'settings':{'host':'unix:///var/run/docker.sock'}},separators=(',',':')).encode().hex())
PYURI
)
  host_agent_warning
  say "$C" 'Opening the RESTRICTED AI window directly at /workspace inside Docker.'
  say "$Y" 'Use Cline in that new window. Existing host Cline sessions are NOT moved or restricted.'
  # Preserve only graphical session variables needed by the local editor. Do not copy SSH,
  # cloud API, Git or browser credential environment variables, or inherit the main editor IPC.
  local -a gui=() args=()
  local key
  for key in DISPLAY WAYLAND_DISPLAY XDG_RUNTIME_DIR DBUS_SESSION_BUS_ADDRESS XAUTHORITY LANG LC_ALL LC_CTYPE; do
    if [[ -v $key ]]; then gui+=("$key=${!key}"); fi
  done
  if [[ ! -v XAUTHORITY && -r $HOME/.Xauthority ]]; then gui+=("XAUTHORITY=$HOME/.Xauthority"); fi
  local window_option=--new-window
  [[ ${1:-} != context-only ]] || window_option=--reuse-window
  args=(--folder-uri "vscode-remote://$authority/workspace" --user-data-dir "$PROFILE/user-data" --extensions-dir "$PROFILE/extensions" "$window_option" --disable-extension vscode.git --disable-extension vscode.github-authentication --disable-extension vscode.github)
  (
    cd -- "$PROFILE/home"
    env -i PATH="/usr/bin:/bin:/usr/local/bin" HOME="$PROFILE/home" USER="$(id -un)" LOGNAME="$(id -un)" SHELL=/bin/bash \
      XDG_CONFIG_HOME="$PROFILE/config" XDG_DATA_HOME="$PROFILE/data" XDG_CACHE_HOME="$PROFILE/cache" \
      GIT_CONFIG_GLOBAL="$PROFILE/empty.gitconfig" GIT_CONFIG_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 \
      GIT_CEILING_DIRECTORIES="$PROFILE" DOCKER_CONFIG="$PROFILE/docker" DOCKER_HOST=unix:///var/run/docker.sock \
      "${gui[@]}" "$(command -v code)" "${args[@]}"
  ) || die 'Could not launch separate VS Code. Workspace remains available; run editor to retry.'
}
info(){
  cat <<INFO

RESTRICTED AI — host VS Code window, Cline tools inside Docker
  Run: bash "$SELF" configure
  Choose one credential-free project folder and Read-only or Read/write.
  If the folder contains secrets/runtime state, the wizard offers a separate
  filtered working copy. Review it for credentials; edits there do not sync back.
  The script prepares the extensions and opens /workspace directly in Docker.
  Use the NEW window titled RESTRICTED AI. Its bottom-left status must show
  Container: $WORK. Accept VS Code's trust prompt only for this owned container.
  Open Cline there and START A NEW TASK. Existing host tasks cannot be moved.
  The first task can ask: "Show pwd and id; do not change any files."
  Then, from a HOST terminal, run: bash "$SELF" check
  The final check must report an active Cline session INSIDE Docker at /workspace.
  If it says NOT VERIFIED or FAIL, do not treat the host Cline window as restricted.

  Preconfigured: Ollama http://ai-api:11434 · $MODEL · $CTX context.
  Automatic approvals off; MCP empty; direct internet blocked; no host home,
  Docker socket, credentials, GPU or extra host folders mounted into this workspace.
  Cline can read container system files; only /workspace is a shared host folder.
  Read/write changes are reflected in the chosen host folder immediately.
  Your normal VS Code settings are untouched. Cancel its old Cline task yourself.
  Docker and the trusted VS Code/Dev Containers bridge remain part of the boundary;
  this does not protect against a hostile host-side extension or a kernel exploit.

  Resume later: bash "$SELF" resume
  Show setup:   bash "$SELF" status
  Stop tools:   bash "$SELF" stop
  Stop all AI:  bash "$SELF" gaming
INFO
}
remove_profile(){
  say "$Y" 'Close ALL separate-profile VS Code windows first. Deletes the dedicated editor profile, not normal VS Code.'
  read -r -p 'Type PROFILE to proceed: ' answer || die 'Confirmation required.'; [[ $answer == PROFILE ]] || die 'Cancelled.'
  python3 - "$PROFILE" <<'PY'
import os,sys,shutil
from pathlib import Path
p=Path(sys.argv[1]);m=p/'managed-profile-v1'
if not p.exists() and not p.is_symlink():print('No separate profile.');raise SystemExit(0)
if p.is_symlink() or p.resolve()!=p.absolute() or not p.is_dir() or p.stat().st_uid!=os.getuid() or m.is_symlink() or not m.is_file() or m.read_text()!='mint-ai-workspace-v1\n':raise SystemExit('Invalid managed profile; nothing removed.')
# Do not delete a live Chromium/Electron profile. This is intentionally conservative.
if os.path.lexists(p/'user-data/SingletonLock'):raise SystemExit('Editor lock exists; close editor before removal (inspect stale lock manually).')
if not shutil.rmtree.avoids_symlink_attacks:raise SystemExit('Safe directory deletion unavailable.')
shutil.rmtree(p);print('Separate editor profile removed.')
PY
}
# Read the existing mount, never trust a separate saved path or configuration file.
# Full verification and a fresh project scan are performed before opening/resuming.
saved_workspace(){
  local id path rw running
  id=$(container_id "$WORK" editor 2>/dev/null) || return 1
  path=$(D container inspect --format '{{(index .Mounts 0).Source}}' "$id") || return 1
  if [[ $(D container inspect --format '{{(index .Mounts 0).Type}}' "$id") == volume ]]; then path=$(workspace_tool source) || return 1; fi
  rw=$(D container inspect --format '{{(index .Mounts 0).RW}}' "$id") || return 1
  running=$(D container inspect --format '{{.State.Running}}' "$id") || return 1
  [[ -n $path && $path != *$'\n'* && ( $rw == true || $rw == false ) && ( $running == true || $running == false ) ]] || return 1
  printf '%s\n%s\n%s\n' "$path" "$rw" "$running"
}
show_saved(){
  local saved path rw running
  if saved=$(saved_workspace) && verify_workspace >/dev/null 2>&1; then
    { read -r path; read -r rw; read -r running; } <<< "$saved"
    say "$C" "  Saved folder: $path"
    say "$C" "  Model: $MODEL / configured context $CTX tokens"
    if [[ $(D container inspect --format '{{(index .Mounts 0).Type}}' "$WORK") == volume ]]; then say "$M" "  RAM: $(workspace_tool preference) GiB maximum; session $(workspace_tool phase); Finish and sync required"; fi
    if [[ $rw == true ]]; then say "$Y" '  Access: READ / WRITE'; else say "$G" '  Access: READ-ONLY'; fi
    if [[ $running == true ]]; then say "$G" '  Workspace container: running'; else say "$Y" '  Workspace container: stopped'; fi
    say "$M" '  Docker boundary configured. Run check to verify Cline actually runs inside it.'
  else
    say "$Y" '  NOT RESTRICTED: no verified saved Docker workspace exists. Choose Configure.'
    say "$Y" '  Choosing a model or starting the host API bridge does not restrict host Cline.'
  fi
}
resume_workspace(){
  local saved path rw running
  local -a args=()
  if saved=$(saved_workspace); then
    { read -r path; read -r rw; read -r running; } <<< "$saved"
  elif [[ -f "$STATE/ram-workspace/active.json" && $(workspace_tool phase) == active ]]; then
    path=$(workspace_tool source); rw=$(workspace_tool access); [[ $rw != rw ]] || rw=true
    args=(open "$path" --ram "$(workspace_tool preference)"); [[ $rw != true ]] || args+=(--write)
    bash "$SELF" "${args[@]}"; return $?
  else
    say "$Y" 'No saved Cline workspace. Choose Configure / open first.'; return 1
  fi
  args=(open "$path"); [[ $rw != true ]] || args+=(--write)
  if [[ $(D container inspect --format '{{(index .Mounts 0).Type}}' "$WORK") == volume ]]; then args+=(--ram "$(workspace_tool preference)"); fi
  bash "$SELF" "${args[@]}"
}
configure_wizard(){
  local kind dir mode target saved oldpath oldrw running newrw answer canonical default_dir storage_choice oldstorage newstorage=ram chosen_size=2
  local -a args=()
  printf '\n'; say "$C" '========== CONFIGURE AI RESTRICTIONS =========='
  say "$M" 'Step 1 / 4 — Choose the coding agent'
  say "$G" '  1  Cline in Docker — graphical VS Code (default)'
  say "$C" '  2  OpenCode in Docker — terminal, stronger isolation'
  read -r -p 'Choose [1], or q to cancel: ' kind || return 0
  case ${kind:-1} in 1) target=open;; 2) target=code;; q|Q) return 0;; *) say "$Y" 'Invalid choice; no changes.'; return 1;; esac
  printf '\n'; say "$M" 'Step 2 / 4 — Choose the only project folder the agent can access'
  default_dir=$PWD
  if [[ $target == open ]] && saved=$(saved_workspace); then
    { read -r oldpath; read -r oldrw; read -r running; } <<< "$saved"
    default_dir=$oldpath
  fi
  say "$C" "  Default: $default_dir"
  say "$C" '  Enter a full path or ~/projects/example (no shell expansion).'
  read -r -p 'Project folder [default]: ' dir || return 0
  dir=${dir:-$default_dir}
  # Support common typed paths without eval or executing shell syntax.
  case "$dir" in '~') dir=$HOME;; '~/'*) dir="$HOME/${dir:2}";; esac
  canonical=$(realpath -e -- "$dir") || { say "$R" 'Folder not found; no changes.'; return 1; }
  # Scan before asking for destructive workspace replacement. Run in a subshell
  # because project_check may exit on a failed safety check.
  if ! (project_check "$canonical"); then
    say "$Y" 'The source cannot be mounted safely as selected.'
    say "$C" 'You can create an independent working copy excluding credential filenames,'
    say "$C" 'private runtime/settings, Git history, caches and generated outputs.'
    say "$Y" 'Review the copy for secrets. Edits there do NOT sync back automatically.'
    read -r -p 'Create a separate clean working copy? [y/N]: ' answer || return 0
    [[ $answer == y || $answer == Y || $answer == yes || $answer == YES ]] || return 1
    canonical=$(prepare_copy "$canonical") || return 1
    (project_check "$canonical") || return 1
  fi
  printf '\n'; say "$M" 'Step 3 / 4 — Choose file permissions'
  say "$G" '  1  Read-only — analyze and explain code (default)'
  say "$Y" '  2  Read/write — allow edits to the real project files'
  read -r -p 'Choose [1], or q to cancel: ' mode || return 0
  case ${mode:-1} in 1) newrw=false;; 2) newrw=true;; q|Q) return 0;; *) say "$Y" 'Invalid choice; no changes.'; return 1;; esac
  printf '\n'; say "$M" 'Step 4 / 4 — Project storage'
  say "$G" '  1  RAM working copy — sync only with Finish and sync (default)'
  say "$C" '  2  Direct project folder — writes are immediate'
  read -r -p 'Choose [1], or q to cancel: ' storage_choice || return 0
  case ${storage_choice:-1} in 1) newstorage=ram;; 2) newstorage=direct;; q|Q) return 0;; *) return 1;; esac
  if [[ $newstorage == ram ]]; then
    chosen_size=$(workspace_tool preference) || return 1
    read -r -p "RAM capacity in GiB [$chosen_size], e.g. 1, 2, 4: " answer || return 0
    chosen_size=${answer:-$chosen_size}
    workspace_tool size "$chosen_size" >/dev/null || return 1
    say "$Y" 'Save files, then use Finish and sync. RAM is lost on power failure or Docker restart.'
  fi
  printf '\n'; say "$C" '========== REVIEW RESTRICTIONS =========='

  say "$C" "  Folder: $canonical"
  if [[ $newstorage == ram ]]; then
    say "$C" "  Storage: RAM working copy, maximum $chosen_size GiB; Finish and sync only"
    if [[ $newrw == true ]]; then say "$Y" '  Access: READ / WRITE in RAM; delayed sync to source'; else say "$G" '  Access: READ-ONLY'; fi
  elif [[ $newrw == true ]]; then say "$Y" '  Access: READ / WRITE — real files can change'; else say "$G" '  Access: READ-ONLY'; fi
  say "$C" '  Planned: single-project Docker workspace (verified only after creation)'
  say "$G" '  Other host folders / Docker socket: not mounted'
  say "$C" '  Planned: direct internet blocked; local inference only'
  say "$G" '  Local Ollama inference: allowed'
  if [[ $target == open ]]; then
    say "$C" '  VS Code stays on the host. A new RESTRICTED AI window opens in Docker.'
    say "$C" '  Existing Cline + Dev Containers extensions are copied; no host settings/logins.'
    say "$Y" '  Normal VS Code/Cline is unaffected; editor IPC is not a hard boundary.'
  fi
  read -r -p 'Create verified container and open NEW restricted window? [y/N]: ' answer || return 0
  [[ $answer == y || $answer == Y || $answer == yes || $answer == YES ]] || { say "$Y" 'Cancelled; no changes.'; return 0; }
  if [[ $target == open ]] && saved=$(saved_workspace); then
    { read -r oldpath; read -r oldrw; read -r running; } <<< "$saved"
    oldstorage=direct
    [[ $(D container inspect --format '{{(index .Mounts 0).Type}}' "$WORK") != volume ]] || oldstorage=ram
    if [[ $oldstorage == ram && $(workspace_tool phase) == active && ( $oldpath != "$canonical" || $oldrw != "$newrw" || $newstorage != ram || $(workspace_tool preference) != "$chosen_size" ) ]]; then
      say "$Y" 'Finish and sync (or explicitly discard) the current RAM session before changing it.'; return 1
    fi
    if [[ $oldpath != "$canonical" || $oldrw != "$newrw" || $oldstorage != "$newstorage" || ( $oldstorage == ram && $(workspace_tool preference) != "$chosen_size" ) ]]; then
      say "$Y" 'Changing the folder or permissions requires replacing the old workspace containers.'
      say "$Y" 'Close the restricted VS Code window. Project files and AI models are kept, but remote extensions/settings inside the old container may be lost.'
      say "$Y" 'The next prompt requires REMOVE. No workspace is removed without that confirmation.'
      bash "$SELF" remove || return 1
    fi
  fi
  args=("$target" "$canonical"); [[ $newrw != true ]] || args+=(--write)
  [[ $newstorage != ram ]] || args+=(--ram "$chosen_size")
  bash "$SELF" "${args[@]}"
}
advanced_menu(){
  local choice
  while :; do
    printf '\n'; say "$C" '========== ADVANCED / CLEANUP =========='
    say "$C" '  1  Reopen separate VS Code window'
    say "$C" '  2  Cline connection / setup instructions'
    say "$C" '  5  Model / context window'
    say "$C" '  6  GPU memory limits (target / sustained stop / critical)'
    say "$Y" '  3  Remove workspace containers (keep project)'
    say "$Y" '  4  Remove separate editor profile'
    say "$C" '  0  Back'
    read -r -p 'Choose: ' choice || return 0
    case $choice in
      1) bash "$SELF" editor || true;; 2) bash "$SELF" info || true;;
      5) bash "$SELF" context || true;;
      6) bash "$SELF" memory || true;;
      3) bash "$SELF" remove || true;; 4) bash "$SELF" remove-profile || true;;
      0|q|Q) return 0;; *) say "$Y" 'Invalid choice.';;
    esac
  done
}
menu(){
  local choice
  while :; do
    printf '\n'; say "$C" '========== RESTRICTED AI WORKSPACE v5 =========='
    show_saved
    say "$M" 'WORKSPACE'
    say "$G" '  1  Configure restrictions / open project'
    say "$G" '  2  Resume last restricted Cline workspace'
    say "$C" '  3  Check actual restrictions'
    say "$G" '  8  Finish and sync RAM workspace'
    say "$Y" '  9  Discard RAM changes'
    say "$M" 'CONTROL'
    say "$Y" '  4  Stop workspace'
    say "$G" '  5  Gaming mode (stop workspace and AI)'
    say "$M" 'OTHER'
    say "$C" '  6  Advanced / cleanup'
    say "$C" '  7  Model / context window'
    say "$C" '  0  Exit'
    read -r -p 'Choose: ' choice || return 0
    case $choice in
      1) configure_wizard || true;; 2) resume_workspace || true;;
      3) bash "$SELF" check || true;; 4) bash "$SELF" stop || true;;
      5) bash "$SELF" gaming || true;; 6) advanced_menu;; 7) bash "$SELF" context || true;;
      8) bash "$SELF" finish || true;; 9) bash "$SELF" discard || true;;
      0|q|Q) return 0;; *) say "$Y" 'Invalid choice.';;
    esac
  done
}
validate_workspace_approval "$@"
if ((approved_workspace)); then shift 2; fi
cmd=${1:-menu}; (($#==0)) || shift
case "$cmd" in help|-h|--help) usage; exit 0;; info) read_context; info; exit 0;; remove-profile) [[ $EUID != 0 && $# == 0 ]] || die 'Run as the original ordinary user.'; remove_profile; exit 0;; esac
init
case "$cmd" in
  memory) exec bash "$HERE/manage-agent.sh" memory "$@";;
  context) context_workspace "$@";;
  prepare) [[ $# == 1 ]] || die 'Usage: prepare /path/to/project'; prepare_copy "$1";;
  finish) (($#==0)) || [[ $# == 2 && $1 == --expect-source && $2 == /* ]] || die 'Usage: finish [--expect-source /absolute/project]'; say "$Y" 'Save project files first. Any RAM editor will stop; recovery copies are retained.'; finish_project finish "$@";;
  discard) (($#==0)) || die 'Unexpected arguments.'; read -r -p 'Type DISCARD to discard RAM edits without syncing: ' answer || die 'Confirmation required.'; [[ $answer == DISCARD ]] || die 'Cancelled.'; finish_project discard;;
  open) parse_project "$@"; start_workspace;;
  code) parse_project "$@"; export MINT_AI_PROJECT_STORAGE=$storage MINT_AI_RAM_GIB=$ram_size; if [[ $access == rw ]]; then exec bash "$HERE/manage-agent.sh" code "$project" --write; else exec bash "$HERE/manage-agent.sh" code "$project"; fi;;
  menu|configure|resume|editor|reconnect|status|check|stop|gaming|remove|remove-profile)
    (($#==0)) || die 'Unexpected arguments.'
    case $cmd in menu) menu;; configure) configure_wizard;; resume) resume_workspace;; editor) editor;; reconnect) editor context-only;; status) show_saved; host_agent_warning;; check) check_workspace;; stop) stop_workspace;; gaming) stop_workspace; bash "$HERE/manage-agent.sh" gaming on;; remove) remove_workspace;; remove-profile) remove_profile;; esac;;
  *) usage >&2; exit 2;;
esac
