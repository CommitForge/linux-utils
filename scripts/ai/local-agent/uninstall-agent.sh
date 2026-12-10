#!/usr/bin/env bash
# Removes only resources created by install-agent.sh. Never prunes Docker globally.
set -Eeuo pipefail
umask 077
D() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker --host unix:///var/run/docker.sock "$@"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
BASE="mint-local-ai-$(id -u)"
STATE="$HOME/.local/share/mint-local-agent-v1"
LABEL=io.local.mint-agent.owner
[[ $EUID != 0 ]] || die 'Run as the original ordinary user, not root.'
[[ $# == 0 || ( $# == 1 && $1 == --yes ) ]] || die 'Usage: bash uninstall-agent.sh [--yes]'
if [[ ! -e "$STATE" && ! -L "$STATE" ]]; then echo 'No installation state found; nothing removed.'; exit 0; fi
[[ -d "$STATE" && ! -L "$STATE" && -O "$STATE" && -f "$STATE/owner" && ! -L "$STATE/owner" ]] || die 'Invalid installation state; refusing to remove anything.'
read -r owner < "$STATE/owner"
[[ $owner =~ ^[0-9a-f]{32}$ ]] || die 'Invalid ownership marker.'
D info >/dev/null || die 'Cannot access local Docker.'
command -v flock >/dev/null || die 'flock required for safe cleanup.'
exec 9<"$STATE"
flock -w 3 9 || die 'Another manager operation is active; finish it before uninstalling.'
ram=$(D ps -aq --filter "label=$LABEL=$owner" --filter label=io.local.mint-agent.workspace-role=ram-keeper) || die 'Cannot check RAM workspace.'
[[ -z $ram ]] || die 'RAM project changes may be unsynced. Use restrict-agent.sh finish (or explicitly discard) before uninstalling.'
if [[ $# == 0 ]]; then
  printf 'This deletes the installed model, OpenClaw conversations/memory, and dedicated config.\nProject directories are NOT deleted or reverted.\nType REMOVE to proceed: '
  read -r answer; [[ $answer == REMOVE ]] || { echo 'Cancelled.'; exit 0; }
fi
failed=0
# Exact random installation label prevents deletion of unrelated containers,
# including if another user has installed a similar stack.
ids=$(D ps -aq --filter "label=$LABEL=$owner") || die 'Cannot enumerate owned containers.'
while IFS= read -r id; do
  [[ -n $id ]] || continue
  D rm -f "$id" >/dev/null || failed=1
done <<< "$ids"
# Stop and join the watchdog only after all owned containers have been removed.
# Holding the manager directory lock prevents any concurrent restart.
((failed == 0)) || die 'Container removal incomplete; protection and state retained.'
if [[ -e "$STATE/protection.lock" ]]; then
  [[ -f "$STATE/protection.lock" && ! -L "$STATE/protection.lock" && -O "$STATE/protection.lock" ]] || die 'Unexpected protection lock.'
  [[ ! -L "$STATE/protection-exit" ]] || die 'Unexpected protection exit marker.'
  printf 'Uninstalling\n' > "$STATE/protection-exit"
  exec 8<"$STATE/protection.lock"
  flock -w 30 8 || die 'Watchdog did not exit; rerun cleanup.'
fi
for name in "$BASE-claw-state" "$BASE-models" "$BASE-project-ram"; do
  if D volume inspect "$name" >/dev/null 2>&1; then
    marker=$(D volume inspect --format "{{index .Labels \"$LABEL\"}}" "$name")
    if [[ $marker == "$owner" ]]; then D volume rm "$name" >/dev/null || failed=1; else echo "Unowned volume retained: $name"; fi
  fi
done
for name in "$BASE-private" "$BASE-front" "$BASE-workspace-net"; do
  if D network inspect "$name" >/dev/null 2>&1; then
    marker=$(D network inspect --format "{{index .Labels \"$LABEL\"}}" "$name")
    if [[ $marker == "$owner" ]]; then D network rm "$name" >/dev/null || failed=1; else echo "Unowned network retained: $name"; fi
  fi
done
if [[ -f "$STATE/new-images.tsv" ]]; then
  while IFS=$'\t' read -r tag id; do
    [[ -n $tag ]] || continue
    case "$tag" in docker.io/ollama/ollama:0.40.21|docker.io/ollama/ollama:0.40.21-rocm|ghcr.io/openclaw/openclaw:2026.12.3|ghcr.io/anomalyco/opencode:2.4.5) ;; *) echo "Unknown image record ignored: $tag"; continue;; esac
    [[ $id =~ ^sha256:[0-9a-f]{64}$ ]] || { failed=1; continue; }
    current=$(D image inspect --format '{{.Id}}' "$tag" 2>/dev/null) || continue
    if [[ $current != "$id" ]]; then echo "Changed image retained: $tag"; continue; fi
    users=$(D ps -aq --filter "ancestor=$id") || { failed=1; continue; }
    if [[ -n $users ]]; then echo "Image used by another container, retained: $tag"; continue; fi
    # No force: Docker protects shared images and other references.
    D image rm "$tag" >/dev/null || { echo "Image retained: $tag"; failed=1; }
  done < "$STATE/new-images.tsv"
fi
((failed == 0)) || die 'Cleanup incomplete; state retained. Resolve the Docker error and rerun.'
# Preserve RAM sync backups outside the installation being removed.
if [[ -e "$STATE/ram-workspace" || -L "$STATE/ram-workspace" ]]; then
  [[ -d "$STATE/ram-workspace" && ! -L "$STATE/ram-workspace" && -O "$STATE/ram-workspace" ]] || die 'Unexpected RAM recovery directory.'
  recovery="$STATE-ram-recovery-$(date -u +%Y%m%dT%H%M%SZ)-$$"
  [[ ! -e $recovery && ! -L $recovery ]] || die 'Recovery destination already exists.'
  mv -- "$STATE/ram-workspace" "$recovery"
  printf 'RAM workspace recovery copies preserved: %s\n' "$recovery"
fi
# Delete known generated files only. Do not recursively remove a home directory.
if [[ -L "$STATE/opencode" ]]; then die 'Unexpected config symlink; inspect state manually.'; fi
rm -f -- "$STATE/opencode/opencode.json"
if [[ -d "$STATE/opencode" ]]; then rmdir -- "$STATE/opencode" || die 'Unexpected files in config folder; state retained.'; fi
rm -f -- "$STATE/context.json" "$STATE/memory-policy.json" "$STATE/cache-policy.json" "$STATE/backend.json"
rm -f -- "$STATE/token" "$STATE/code-image" "$STATE/model.tsv" "$STATE/images.tsv" "$STATE/new-images.tsv"
rm -f -- "$STATE/protection.lock" "$STATE/protection-event.lock" "$STATE/protection-report.txt" "$STATE/protection-block" "$STATE/protection-exit" "$STATE/protection-report.txt.tmp" "$STATE/protection-block.tmp"
# Preserve marker if unexpected files exist so that cleanup can be retried.
if [[ $(find "$STATE" -mindepth 1 -maxdepth 1 ! -name owner -print -quit) ]]; then die "Unexpected files retained in $STATE"; fi
rm -f -- "$STATE/owner"
rmdir -- "$STATE"
echo 'Scoped uninstall complete. Existing Docker configuration, drivers, packages, VS Code and project files were not removed.'
