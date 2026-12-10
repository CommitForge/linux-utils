#!/usr/bin/env bash
# Local AI Manager v10 — companion to install-agent.sh and test-agent.sh (mint-local-agent-v1).
# No sudo or OS changes. Explicit model downloads use a temporary owned container.
# Model choice is saved in the existing model.tsv; explicit budget changes persist in Docker.
# Optional VS Code bridge binds localhost only; it is unauthenticated.
set -Eeuo pipefail
umask 077

BASE="mint-local-ai-$(id -u)"
STATE="$HOME/.local/share/mint-local-agent-v1"
LABEL=io.local.mint-agent.owner
DEFAULT_MODEL='qwen3.6:27b-q4_K_M'
MODEL=$DEFAULT_MODEL
LAST_MODEL=$DEFAULT_MODEL
BUDGET_MODE=auto
RAM_RESERVE=16
CTX=8192
CONTEXT="$(dirname -- "${BASH_SOURCE[0]}")/agent-context.py"
context_tool(){ [[ -f "$CONTEXT" && ! -L "$CONTEXT" ]] || die 'Keep agent-context.py beside the launcher.'; python3 "$CONTEXT" "$@"; }
DOWNLOAD="$BASE-download"
DEFAULT_CPUS=8
SELF=$(realpath -- "${BASH_SOURCE[0]}")
HERE=$(dirname -- "$SELF")
TEST="$(dirname -- "$SELF")/test-agent.sh"
PROTECTION="$(dirname -- "$SELF")/agent-protection.py"
protection() { [[ -f "$PROTECTION" && ! -L "$PROTECTION" ]] || die 'Keep agent-protection.py alongside the manager.'; python3 "$PROTECTION" "$@"; }
show_trip() { if [[ -f "$STATE/protection-report.txt" && ! -L "$STATE/protection-report.txt" ]]; then say "$YELLOW" 'Last protective shutdown:'; cat -- "$STATE/protection-report.txt"; fi; }
protection_status() {
  protection status | while IFS= read -r line; do
    case "$line" in
      *'INTERLOCK ACTIVE'*|*'PROTECTIVE SHUTDOWN'*|*'STOP FAILED'*|*'shutdown threshold'*|*'critical threshold'*|*'RAM threshold'*) say "$RED" "$line";;
      *'Current threshold'*|*'shortfall'*|*'NOT configured'*|*'unavailable'*) say "$YELLOW" "$line";;
      *'watchdog active'*|*': STOPPED') say "$GREEN" "$line";;
      *) printf '%s\n' "$line";;
    esac
  done
}
protection_info() {
  read_selection
  section 'PROTECTION POLICY'
  printf 'VRAM thresholds (per-GPU, whole-system counters, supported AMD/NVIDIA dedicated VRAM counters):\\n'
  protection memory
  printf '\\n'
  printf 'Host RAM thresholds:\\n'
  printf '  - Available RAM target: %s GiB (configurable 8-24, stop if missed twice)\\n' "$RAM_RESERVE"
  printf '  - Critical threshold: 4 GiB (immediate stop)\\n'
  printf '\\n'
  printf 'Watchdog behavior:\\n'
  printf '  - Arms when AI services start via manage-agent.sh\\n'
  printf '  - Samples every 500 ms; whole-system measurements, not per-container\\n'
  printf '  - Stops Ollama first (releases GPU), then OpenClaw\\n'
  printf '  - Writes interlock file to block automatic restart\\n'
  printf '  - Acknowledge via Gaming mode OFF or explicit AI mode ON when safe\\n'
  printf '\\n'
  printf 'Container security:\\n'
  printf '  - Cap dropped to ALL; no-new-privileges enforced\\n'
  printf '  - No privileged mode, no port publishing, no host networking\\n'
  printf '  - No GPU device passthrough to editor, no Docker socket mount\\n'
  printf '  - PID limit enforced; log size capped; restart policy disabled\\n'
  printf '  - Ollama RAM/swap capped; CPU quota limited\\n'
  printf '  - Ownership validated via Docker labels on every operation\\n'
  printf '\\n'
  printf 'OOM protection:\\n'
  printf '  - Monitors Docker OOMKilled state and cgroup v2 OOM counters\\n'
  printf '  - Trips on OOM event or unexpected Ollama stop while OpenClaw running\\n'
  printf '  - Fails safe: if telemetry unavailable for 3 consecutive samples, trips\\n'
  printf '\\n'
  printf 'Protection interlock:\\n'
  printf '  - After a trip, automatic restart is blocked until acknowledged\\n'
  printf '  - Watchdog cannot re-arm while interlock is active\\n'
  printf '  - Requires explicit Gaming mode (stop) or AI mode ON to clear\\n'
  printf '  - Reports retained in protection-report.txt for audit\\n'
  printf '\\n'
  printf 'Upgrade migration:\\n'
  printf '  - Atomic rename: old container becomes upgrade-old backup\\n'
  printf '  - New container validated before commit; rollback on failure\\n'
  printf '  - Models and OpenClaw data always retained\\n'
}
D() { env -u DOCKER_HOST -u DOCKER_CONTEXT docker --host unix:///var/run/docker.sock "$@"; }
# ANSI colors only for interactive output; NO_COLOR and TERM=dumb disable them.
if [[ -t 1 && ${TERM:-dumb} != dumb && ! -v NO_COLOR ]]; then
  RESET=$'\e[0m'; CYAN=$'\e[1;36m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; RED=$'\e[31m'; BLUE=$'\e[34m'; MAGENTA=$'\e[35m'
else RESET= CYAN= GREEN= YELLOW= RED= BLUE= MAGENTA=; fi
say() { local color=$1; shift; printf '%s%s%s\n' "$color" "$*" "$RESET"; }
die() { say "$RED" "ERROR: $*" >&2; exit 1; }
menu_lines() {
  local line color
  while IFS= read -r line; do
    case "$line" in
      *'Gaming mode ON'*) color=$GREEN;;
      *'AI mode ON'*|*'Resume last AI'*) color=$CYAN;;
      *'Uninstall model'*|*'Remove optional'*|*'Recover interrupted'*) color=$YELLOW;;
      '  AI / GAMING'|'  RESOURCES'|'  DEVELOPMENT'|'  ADVANCED'|'  PROTECTION') color=$MAGENTA;;
      *'Resource snapshot'*|*'Live resource monitor'*) color=$BLUE;;
      *'qwen3.6:27b-q8_0'*) color=$GREEN;;
      *) color=$CYAN;;
    esac
    say "$color" "$line"
  done
}
section() { printf '\n'; say "$CYAN" "=== $* ==="; }
usage() {
  menu_lines <<'HELP'
Usage: bash manage-agent.sh [--approve TOKEN] [command]
  --approve TOKEN        Explicit non-interactive approval for one matching action
  (no arguments)         Interactive menu
  status                 Container status, model residency, configured limits
  resources | snapshot   One combined host / AI resource snapshot
  monitor                Live top-like resource display (q to exit)
  gpu                    GPU-only snapshot (no Docker required)
  gaming on              Gaming mode ON: stop AI services and release GPU memory
  ai on                  AI mode ON: start AI services (load model on demand)
  gaming | ai            Show current mode (derived from service state)
  resume                 Start AI and preload last known model
  start | stop           Aliases for ai on / gaming on
  gaming off             Legacy alias for ai on
  vscode                 Start services and foreground Cline API bridge
  vscode-info            Show Cline settings and security notes
  vscode-check           Test the local bridge without loading the model
  load [MODEL]           Enable AI mode and load chosen/selected model (Ctrl+C cancels)
  unload                 Unload all models and enter Gaming mode
  catalog                Recommended models, pinned digest prefixes
  install MODEL          Download a catalog model (confirmation, restore previous mode)
  download MODEL         Alias for install
  select MODEL           Save model for next resume (Cline must be changed manually)
  uninstall MODEL        Remove an optional catalog model (confirmation, restore mode)
  remove MODEL           Alias for uninstall
  benchmark              Measure selected model tokens/sec; restore previous service mode
  context [TOKENS] [--model MODEL] [--max-context TOKENS]  Choose model context
  cache [TYPE]           Show/save KV cache: f16, q8_0, q4_0 (AI must be stopped; then upgrade)
  context-default        Apply saved context to Ollama/OpenClaw/OpenCode (close agent sessions first)
  budget [auto|GiB [RESERVE_GiB]]  Show/set RAM cap and host available-RAM target
  memory [TARGET STOP CRITICAL]  Show/set free VRAM limits in GiB (AI must be stopped)
  download-cleanup       Remove an interrupted owned downloader (confirmation)
  models | chat          List installed models (any mode) / chat with resident model
  code [DIR] [--write]   Launch isolated OpenCode (default: current directory)
  cpu [1-10]             Show/set Ollama logical CPU limit (8 recommended)
  cpu-reset              Restore recommended Ollama limit of 8 CPUs
  dashboard              Show dashboard URL and private token
  logs                   Show recent service logs (may contain private data)
  quick | test           Run original checks (test loads model)
  protection             Show GPU protection and last shutdown report
  protection-info        Show current protection policy reference (thresholds, behavior)
  upgrade                One-time migration to protected Ollama (keeps models, leaves AI stopped)
  help                   Show this help
HELP
}
owned_id() {
  local info id marker
  info=$(D container inspect --format "{{.Id}} {{index .Config.Labels \"$LABEL\"}}" "$1") || die "Missing container: $1"
  read -r id marker <<< "$info"
  [[ $id =~ ^[0-9a-f]{64}$ && $marker == "$owner" ]] || die "Unexpected ownership: $1"
  printf '%s\n' "$id"
}
init() {
  [[ $EUID != 0 ]] || die 'Run as the original ordinary user, not root.'
  [[ -d "$STATE" && ! -L "$STATE" && -O "$STATE" && -f "$STATE/owner" && ! -L "$STATE/owner" && -O "$STATE/owner" ]] || die 'Valid installation state not found.'
  read -r owner < "$STATE/owner"
  [[ $owner =~ ^[0-9a-f]{32}$ ]] || die 'Invalid installation marker.'
  command -v docker >/dev/null || die 'Docker not found.'
  OLLAMA=$(owned_id "$BASE-ollama") || exit 1
  CLAW=$(owned_id "$BASE-claw") || exit 1
  read_selection
}
running() { [[ $(D container inspect --format '{{.State.Running}}' "$1") == true ]]; }
need_running() { running "$1" || die 'Required service is stopped. Run start first.'; }
helper() {
  [[ -f "$TEST" && ! -L "$TEST" ]] || die 'Put manage-agent.sh next to the original test-agent.sh.'
  bash "$TEST" "$@"
}
# Bars deliberately use ASCII, for ordinary terminals and captured logs.
bar() {
  awk -v p="$1" 'BEGIN { if(p<0)p=0; if(p>100)p=100; n=int(p/5+0.5); printf "["; for(i=0;i<20;i++)printf "%s",i<n?"#":"-"; printf "] %5.1f%%",p }'
}
usage_line() {
  local color
  color=$(awk -v p="$2" -v g="$GREEN" -v y="$YELLOW" -v r="$RED" 'BEGIN{printf "%s",(p>=90?r:(p>=75?y:g))}')
  printf '  %-16s %s%s%s  %s\n' "$1" "$color" "$(bar "$2")" "$RESET" "${3:-}"
}
gpu() {
  local dev found=0 busy used total vendor hw temp watts label pct details f gtt_used gtt_total visible
  for dev in /sys/class/drm/card*/device; do
    [[ -r "$dev/vendor" ]] || continue
    read -r vendor < "$dev/vendor" || continue
    [[ $vendor == 0x1002 ]] || continue
    found=1
    say "$CYAN" "AMD GPU ($(basename "${dev%/device}"))"
    if busy=$(cat "$dev/gpu_busy_percent" 2>/dev/null) && [[ $busy =~ ^[0-9]+$ ]]; then
      usage_line 'GPU busy' "$busy"
    else echo '  GPU busy: unavailable'; fi
    if used=$(cat "$dev/mem_info_vram_used" 2>/dev/null) && total=$(cat "$dev/mem_info_vram_total" 2>/dev/null) && [[ $used =~ ^[0-9]+$ && $total =~ ^[0-9]+$ && $total != 0 ]]; then
      pct=$(awk -v u="$used" -v t="$total" 'BEGIN{print 100*u/t}')
      details=$(awk -v u="$used" -v t="$total" 'BEGIN{printf "%.2f / %.2f GiB (%.2f GiB free)",u/1073741824,t/1073741824,(t-u)/1073741824}')
      usage_line 'VRAM' "$pct" "$details"
    else echo '  VRAM: unavailable'; fi
    if gtt_used=$(cat "$dev/mem_info_gtt_used" 2>/dev/null) && gtt_total=$(cat "$dev/mem_info_gtt_total" 2>/dev/null) && [[ $gtt_used =~ ^[0-9]+$ && $gtt_total =~ ^[0-9]+$ && $gtt_total != 0 ]]; then
      pct=$(awk -v u="$gtt_used" -v t="$gtt_total" 'BEGIN{print 100*u/t}')
      details=$(awk -v u="$gtt_used" -v t="$gtt_total" 'BEGIN{printf "%.2f / %.2f GiB (GPU-mapped system RAM)",u/1073741824,t/1073741824}')
      usage_line 'Shared RAM/GTT' "$pct" "$details"
    else echo '  Shared RAM/GTT: unavailable'; fi
    if visible=$(cat "$dev/mem_info_vis_vram_total" 2>/dev/null) && [[ $visible =~ ^[0-9]+$ ]]; then
      printf '  CPU-visible VRAM: %s GiB (large aperture suggests ReBAR)\n' "$(awk -v n="$visible" 'BEGIN{printf "%.2f",n/1073741824}')"
    fi
    for hw in "$dev"/hwmon/hwmon*; do
      [[ -d $hw ]] || continue
      for f in "$hw"/temp[0-9]*_input; do
        [[ -r $f ]] || continue
        temp=$(cat "$f" 2>/dev/null) || continue
        [[ $temp =~ ^-?[0-9]+$ ]] || continue
        label=$(cat "${f%_input}_label" 2>/dev/null || true)
        printf '  Temperature (%s): %s C\n' "${label:-$(basename "${f%_input}")}" "$(awk -v n="$temp" 'BEGIN{printf "%.1f",n/1000}')"
      done
      for f in "$hw/power1_average" "$hw/power1_input"; do
        watts=$(cat "$f" 2>/dev/null) || continue
        [[ $watts =~ ^[0-9]+$ ]] || continue
        printf '  GPU power (driver): %s W\n' "$(awk -v n="$watts" 'BEGIN{printf "%.1f",n/1000000}')"
        break
      done
    done
  done
  if command -v nvidia-smi >/dev/null; then
    nvidia-smi --query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw --format=csv,noheader || true
    found=1
  fi
  if (( ! found )); then echo 'Dedicated GPU counters unavailable (CPU mode or unsupported counters; no changes made).'; fi
}
cpu_sample() {
  awk '/^cpu /{printf "%.0f %.0f\n",$2+$3+$4+$5+$6+$7+$8+$9,$5+$6;exit}' /proc/stat
}
host_resources() {
  local a b c d pct ram available swap sf used total details
  read -r a b <<< "$(cpu_sample)"
  sleep 0.5
  read -r c d <<< "$(cpu_sample)"
  if [[ $a =~ ^[0-9]+$ && $b =~ ^[0-9]+$ && $c =~ ^[0-9]+$ && $d =~ ^[0-9]+$ ]] && (( c > a && d >= b )); then
    pct=$(awk -v a="$a" -v b="$b" -v c="$c" -v d="$d" 'BEGIN {print 100*(1-(d-b)/(c-a))}')
    usage_line 'CPU (all cores)' "$pct" "$(nproc) logical CPUs available"
  else echo '  CPU utilization unavailable'; fi
  read -r ram available swap sf <<< "$(awk '/^MemTotal:/{t=$2}/^MemAvailable:/{a=$2}/^SwapTotal:/{s=$2}/^SwapFree:/{f=$2}END{print t+0,a+0,s+0,f+0}' /proc/meminfo)"
  if (( ram > 0 )); then
    used=$((ram-available)); pct=$(awk -v u="$used" -v t="$ram" 'BEGIN{print 100*u/t}')
    details=$(awk -v u="$used" -v t="$ram" 'BEGIN{printf "%.2f / %.2f GiB (total minus available)",u/1048576,t/1048576}')
    usage_line RAM "$pct" "$details"
    printf '  Available RAM: %s GiB\n' "$(awk -v n="$available" 'BEGIN{printf "%.2f",n/1048576}')"
  fi
  if (( swap > 0 )); then
    used=$((swap-sf)); pct=$(awk -v u="$used" -v t="$swap" 'BEGIN{print 100*u/t}')
    details=$(awk -v u="$used" -v t="$swap" 'BEGIN{printf "%.2f / %.2f GiB",u/1048576,t/1048576}')
    usage_line Swap "$pct" "$details"
  else echo '  Swap: not configured'; fi
  printf '  Load averages: '; awk '{print $1,$2,$3}' /proc/loadavg
  printf '  Disk (home): '; df -hP -- "$HOME" | awk 'NR==2{printf "%s used / %s total (%s), %s free\n",$3,$2,$5,$4}'
}
status() {
  D ps -a --filter "label=$LABEL=$owner" --format 'table {{.Names}}\t{{.Status}}'
  D inspect --format '{{.Name}} {{.HostConfig.NanoCpus}} {{.HostConfig.Memory}}' "$OLLAMA" "$CLAW" |
    awk '{printf "%s: CPU limit %.2f logical CPUs, RAM limit %.2f GiB\n",$1,$2/1000000000,$3/1073741824}'
  model_summary
  protection_status || true
  if running "$OLLAMA"; then D exec "$OLLAMA" ollama ps; fi
}
gaming_status() {
  local a b
  a=$(D container inspect --format '{{.State.Running}}' "$OLLAMA") || return 1
  b=$(D container inspect --format '{{.State.Running}}' "$CLAW") || return 1
  if [[ $a == false && $b == false ]]; then
    if D container inspect "$DOWNLOAD" >/dev/null 2>&1; then
      say "$YELLOW" 'Mode: MAINTENANCE (download container exists)'
    elif [[ -e "$STATE/protection-block" ]]; then say "$YELLOW" 'Gaming mode: ON (protective shutdown; automatic restart blocked)'
    else say "$GREEN" 'Gaming mode: ON (both AI services stopped)'; fi
  elif [[ $a == true && $b == true ]]; then
    say "$CYAN" 'AI mode: ON (AI services running)'
  else say "$YELLOW" 'Mode: PARTIAL (one AI service running)'; fi
}
resources() {
  local ids; local -a active
  say "$CYAN" "LOCAL AI | RESOURCE USAGE | $(date '+%Y-%m-%d %H:%M:%S')"
  gaming_status || echo 'Mode: unknown'
  section 'GPU (whole system, not just AI)'; gpu
  section 'HOST (all applications)'; host_resources
  section 'AI CONTAINERS'
  if ids=$(D ps -q --filter "label=$LABEL=$owner" --no-trunc); then
    if [[ -n $ids ]]; then
      mapfile -t active <<< "$ids"
      D stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.MemPerc}}\t{{.NetIO}}\t{{.BlockIO}}' "${active[@]}" || echo 'Container statistics unavailable.'
      echo '  Docker CPU: 100% = one logical CPU; memory % is relative to container limit.'
      echo '  Network and block I/O: cumulative counters, not rates.'
    else echo '  No AI containers running.'; fi
  else echo '  Docker statistics unavailable.'; fi
  section 'MODEL RESIDENCY'
  model_summary
  if running "$OLLAMA"; then D exec "$OLLAMA" ollama ps || echo 'Model placement unavailable.'; fi
  printf '\nGPU/host bars show current system-wide measurements; Ollama ps shows model placement.\n'
}
monitor() (
  [[ -t 0 && -t 1 ]] || die 'Use monitor in an interactive terminal; use resources for static output.'
  command -v python3 >/dev/null || die 'Python 3 required; use resources for static output.'
  python3 - "$SELF" <<'PYMONITOR'
import os
import re
import signal
import subprocess
import sys
import time
try:
    import curses
except ImportError:
    sys.exit('Python curses is unavailable. Use manage-agent.sh resources instead.')

script = sys.argv[1]
# Python has already read the heredoc; reconnect stdin to the terminal for keys.
try:
    with open('/dev/tty', 'rb', buffering=0) as tty:
        os.dup2(tty.fileno(), 0)
except OSError as exc:
    sys.exit(f'Cannot open terminal: {exc}')

INTERVAL = 1.0  # delay after a completed sample; actual collection takes time
SAMPLE_TIMEOUT = 15.0
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')

def clean_lines(value):
    value = ANSI.sub('', value)
    return [''.join(c if c.isprintable() else ' ' for c in line.expandtabs(4))
            for line in value.splitlines()]

def cancel(proc):
    # Only terminate this monitor's own read-only sampling process group.
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.communicate()

def handle_term(signum, frame):
    raise KeyboardInterrupt

signal.signal(signal.SIGTERM, handle_term)

def display(screen):
    screen.keypad(True)
    screen.timeout(100)
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    bold = curses.A_BOLD
    heading = bold
    green = yellow = red = blue = 0
    if curses.has_colors() and "NO_COLOR" not in os.environ:
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            heading |= curses.color_pair(1)
            for i, c in enumerate((curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_BLUE), 2):
                curses.init_pair(i, c, -1)
            green, yellow, red, blue = (curses.color_pair(i) for i in range(2, 6))
        except curses.error:
            pass

    lines = ['Collecting initial resource readings...']
    status = 'Sampling...'
    proc = None
    began = 0.0
    next_sample = 0.0
    top = left = 0
    dirty = True
    last_size = None

    def render():
        nonlocal top, left
        rows, cols = screen.getmaxyx()
        body = max(0, rows - 3)
        width = max(0, cols - 1)  # avoid bottom-right terminal auto-scroll
        top = max(0, min(top, max(0, len(lines) - body)))
        left = max(0, min(left, max(0, max(map(len, lines), default=0) - width)))
        def put(y, text, attr=0):
            if 0 <= y < rows and width:
                try:
                    screen.addnstr(y, 0, text, width, attr)
                except curses.error:
                    pass
        # erase() affects only curses' virtual screen, not the physical terminal.
        # doupdate() compares old/new cells and sends only necessary changes.
        screen.erase()
        put(0, 'LOCAL AI | LIVE RESOURCE MONITOR', heading)
        for y, line in enumerate(lines[top:top + body], 1):
            attr = 0
            if line.startswith(('===', 'LOCAL AI', 'AMD GPU', 'AI mode:', 'Selected', 'Last known', 'Loaded now', 'Next resume')):
                attr = heading
            elif line.startswith('Gaming mode:'):
                attr = green | bold
            elif line.startswith(('PROTECTIVE SHUTDOWN', 'Protection: INTERLOCK')) or 'shortfall' in line.lower() or 'STOP FAILED' in line:
                attr = red | bold
            elif line.startswith(('Mode:', 'ERROR:', '  Current threshold:')) or 'unavailable' in line.lower():
                attr = yellow
            elif line.lstrip().startswith(('Temperature', 'GPU power', 'Disk', 'Load averages', 'CPU-visible VRAM', 'Available RAM')):
                attr = blue
            elif line.startswith('  - '):
                attr = green
            match = re.search(r'\]\s*([0-9.]+)%', line)
            if match:
                p = float(match[1]); attr = red if p >= 90 else yellow if p >= 75 else green
            put(y, line[left:], attr)
        put(rows - 2, status, (yellow if status.startswith(('Sampling', 'Sample')) else green) | bold)
        end = min(top + body, len(lines))
        put(rows - 1, f'q: back | r: refresh | arrows/PgUp/PgDn: scroll | {min(top + 1, end)}-{end}/{len(lines)}', bold)
        screen.noutrefresh()
        curses.doupdate()

    try:
        while True:
            now = time.monotonic()
            if proc is None and now >= next_sample:
                try:
                    proc = subprocess.Popen(['bash', script, 'resources'],
                                            stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT,
                                            start_new_session=True)
                    began = now
                    status = 'Sampling... (previous readings remain visible)'
                except OSError as exc:
                    status = f'Sample could not start: {exc}'
                    next_sample = now + INTERVAL
                dirty = True
            if proc is not None:
                try:
                    data, _ = proc.communicate(timeout=0.01)
                except subprocess.TimeoutExpired:
                    if now - began >= SAMPLE_TIMEOUT:
                        cancel(proc)
                        proc = None
                        next_sample = time.monotonic() + INTERVAL
                        status = 'Sample timed out; retrying (previous readings retained).'
                        dirty = True
                else:
                    new_lines = clean_lines(data.decode('utf-8', errors='replace'))
                    if proc.returncode == 0 and new_lines:
                        lines = new_lines
                        status = f'Updated {time.strftime("%H:%M:%S")} | read-only monitor'
                    else:
                        detail = next((s for s in new_lines if s.strip()), 'no output')
                        status = f'Sample failed ({proc.returncode}): {detail}'
                        if lines == ['Collecting initial resource readings...'] and new_lines:
                            lines = new_lines
                    proc = None
                    next_sample = time.monotonic() + INTERVAL
                    dirty = True
            size = screen.getmaxyx()
            if dirty or size != last_size:
                render()
                dirty = False
                last_size = size
            key = screen.getch()
            if key in (ord('q'), ord('Q'), 3, 27):
                break
            if key == ord('r'):
                next_sample = 0.0
            elif key == curses.KEY_UP:
                top -= 1
            elif key == curses.KEY_DOWN:
                top += 1
            elif key == curses.KEY_PPAGE:
                top -= max(1, size[0] - 4)
            elif key == curses.KEY_NPAGE:
                top += max(1, size[0] - 4)
            elif key == curses.KEY_HOME:
                top = 0
            elif key == curses.KEY_END:
                top = len(lines)
            elif key == curses.KEY_LEFT:
                left -= 8
            elif key == curses.KEY_RIGHT:
                left += 8
            elif key != curses.KEY_RESIZE:
                continue
            dirty = True
    finally:
        cancel(proc)

try:
    curses.wrapper(display)
except KeyboardInterrupt:
    pass
except curses.error as exc:
    sys.exit(f'Terminal monitor unavailable: {exc}. Use resources for static output.')
PYMONITOR
)
# Service lifecycle is separate from model residency. Temporary actions restore
# exactly the running/stopped state they found, not a possibly unsafe model load.
service_state() {
  local state
  state=$(D container inspect --format '{{.State.Running}}' "$1") || return 1
  case "$state" in true|false) printf '%s\n' "$state";; *) return 1;; esac
}
ensure_no_active_sessions() {
  local ids id
  ids=$(D ps -q --filter "label=$LABEL=$owner" --no-trunc) || die 'Cannot enumerate active sessions.'
  while IFS= read -r id; do
    [[ -z $id || $id == "$OLLAMA" || $id == "$CLAW" ]] || die 'Another agent container is active. Exit OpenCode or finish the test first.'
  done <<< "$ids"
}
wait_ollama() {
  local i
  for ((i=0;i<30;i++)); do
    if D exec "$OLLAMA" ollama list >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  say "$RED" 'Ollama did not become ready; see logs.' >&2
  return 1
}
ensure_ollama_ready() {
  no_downloader
  local a
  a=$(service_state "$OLLAMA") || die 'Cannot check Ollama state.'
  if [[ $a == false ]]; then apply_budget || return 1; fi
  protection arm --maintenance || return 1
  if [[ $a == false ]]; then D start "$OLLAMA" >/dev/null || die 'Could not start Ollama.'; fi
  wait_ollama
}
start_stack() {
  no_downloader
  local a b
  a=$(service_state "$OLLAMA") || die 'Cannot check Ollama state.'
  b=$(service_state "$CLAW") || die 'Cannot check OpenClaw state.'
  if [[ $a == false ]]; then
    apply_budget || die 'Could not apply RAM budget.'
  fi
  protection arm || return 1
  if [[ $a == false ]]; then
    D start "$OLLAMA" >/dev/null || die 'Could not start Ollama.'
  fi
  wait_ollama || return 1
  [[ ! -e "$STATE/protection-block" ]] || { show_trip; return 1; }
  if [[ $b == false ]]; then D start "$CLAW" >/dev/null || die 'Could not start OpenClaw.'; fi
  [[ $(service_state "$OLLAMA") == true && $(service_state "$CLAW") == true ]] || die 'Could not verify both services running.'
  protection require-active || return 1
  say "$CYAN" 'AI mode ON. AI services started; model loads on demand.'
}
# Run a one-time operation under the existing manager lock. Even die/INT/TERM
# inside it reaches the EXIT trap. A failed cleanup is reported as a failure.
# Never start production Ollama while a downloader still shares its volume.
restore_service_state() {
  local want_a=$1 want_b=$2 a b
  a=$(service_state "$OLLAMA") || return 1
  b=$(service_state "$CLAW") || return 1
  if [[ -e "$STATE/protection-block" && ( $want_a == true || $want_b == true ) ]]; then
    say "$YELLOW" 'Protective shutdown: automatic restart blocked.' >&2; show_trip >&2; return 1
  fi
  if [[ $a == "$want_a" && $b == "$want_b" ]]; then return 0; fi
  if D container inspect "$DOWNLOAD" >/dev/null 2>&1; then
    say "$RED" 'Downloader still exists; automatic restoration blocked. Use Advanced > Recover interrupted download.' >&2
    return 1
  fi
  if [[ $want_a == false && $a == true || $want_b == false && $b == true ]]; then
    (ensure_no_active_sessions) || return 1
  fi
  # Stop gateway first, start inference first. Preserve partial states too.
  if [[ $want_b == false && $b == true ]]; then D stop "$CLAW" >/dev/null || return 1; fi
  if [[ $want_a == false && $a == true ]]; then D stop "$OLLAMA" >/dev/null || return 1; fi
  if [[ $want_a == true && $a == false ]]; then protection arm || return 1; D start "$OLLAMA" >/dev/null || return 1; wait_ollama || return 1; fi
  [[ ! -e "$STATE/protection-block" || ( $want_a == false && $want_b == false ) ]] || return 1
  if [[ $want_b == true && $b == false ]]; then protection arm || return 1; D start "$CLAW" >/dev/null || return 1; fi
  [[ $(service_state "$OLLAMA") == "$want_a" && $(service_state "$CLAW") == "$want_b" ]] || return 1
  say "$GREEN" 'Previous service state restored. Models load on demand; restart the VS Code bridge if it closed.' >&2
}
with_service_restore() (
  local prior_a prior_b SCOPE_RESET_ON_FAILURE=0 commit_on_success=0
  if [[ ${1:-} == --commit ]]; then commit_on_success=1; shift; fi
  prior_a=$(service_state "$OLLAMA") || die 'Cannot capture Ollama state.'
  prior_b=$(service_state "$CLAW") || die 'Cannot capture OpenClaw state.'
  finish_scope() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM
    if ((commit_on_success && rc == 0)); then exit 0; fi
    if ((rc && SCOPE_RESET_ON_FAILURE)); then
      # An interrupted inference may still be running inside a container.
      # Stop it before restoring service availability (not model residency).
      if ! (stop_stack --no-remember); then
        say "$RED" 'Could not stop interrupted inference safely; check status.' >&2
      fi
    fi
    if ! restore_service_state "$prior_a" "$prior_b"; then
      say "$RED" 'Could not fully restore the previous service state. Check status and logs; retry AI/Gaming mode when safe.' >&2
      ((rc != 0)) || rc=1
    fi
    exit "$rc"
  }
  trap finish_scope EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  "$@"
)
stop_stack() {
  local a b
  ensure_no_active_sessions
  if [[ ${1:-} != --no-remember ]] && running "$OLLAMA"; then remember_loaded || say "$YELLOW" 'Could not save last loaded model; previous selection retained.' >&2; fi
  # Stopping the gateway first prevents it from submitting more inference.
  a=$(D container inspect --format '{{.State.Running}}' "$CLAW") || die 'Cannot check OpenClaw state.'
  b=$(D container inspect --format '{{.State.Running}}' "$OLLAMA") || die 'Cannot check Ollama state.'
  if [[ $a == true ]]; then D stop "$CLAW" >/dev/null || die 'Could not stop OpenClaw.'; fi
  if [[ $b == true ]]; then D stop "$OLLAMA" >/dev/null || die 'Could not stop Ollama.'; fi
  a=$(D container inspect --format '{{.State.Running}}' "$CLAW") || die 'Cannot verify OpenClaw stopped.'
  b=$(D container inspect --format '{{.State.Running}}' "$OLLAMA") || die 'Cannot verify Ollama stopped.'
  [[ $a == false && $b == false ]] || die 'AI services did not both stop.'
  if [[ -e "$STATE/protection-block" ]]; then protection confirm-stopped || true; fi
  if [[ ${1:-} == --maintenance ]]; then
    say "$CYAN" 'AI services paused for maintenance.'
  else
    say "$GREEN" 'Gaming mode ON. AI services stopped; downloaded models and agent data remain on disk.'
    say "$CYAN" "Next resume: $LAST_MODEL"
  fi
  echo 'Any manager VS Code bridge exits automatically when it detects the stopped services.'
  if [[ -e "$STATE/protection-block" && ${1:-} != --maintenance ]]; then show_trip; fi
}
run_load() (
  # Explicit load/resume requests AI mode. On error or cancellation, stop both
  # services to release resources; never interrupt an existing coding session.
  ensure_no_active_sessions
  no_downloader
  protection ack || return 1
  finish_load() {
    local rc=$?
    trap - EXIT
    trap '' INT TERM
    if ((rc)); then
      say "$YELLOW" 'Load failed or cancelled. Stopping AI services to release resources...' >&2
      if ! (stop_stack --no-remember); then
        say "$RED" 'Could not stop AI safely. Check status, exit active sessions and retry Gaming mode.' >&2
      fi
    fi
    exit "$rc"
  }
  trap finish_load EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  say "$CYAN" 'Loading model. Press Ctrl+C to cancel and enter Gaming mode.'
  start_stack
  load_model
)
load_model() {
  need_running "$OLLAMA"; need_running "$CLAW"
  ensure_no_active_sessions
  verify_model "$OLLAMA" "$MODEL"
  unload_all
  apply_budget
  local oom_before
  preflight_model || { load_diagnostics; return 1; }
  oom_before=$(oom_events)
  # The existing private network is used; no port publishing or host networking.
  if ! D exec "$CLAW" node -e '
(async()=>{const r=await fetch("http://ollama:11434/api/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:process.argv[1],prompt:"",stream:false,keep_alive:"5m",options:{num_ctx:Number(process.argv[2])}}),signal:AbortSignal.timeout(600000)});if(!r.ok)throw Error(await r.text());const j=await r.json();if(!j.done)throw Error("Load not completed");console.log("Load request completed.")})().catch(e=>{console.error(e.message);process.exit(1)})' "$MODEL" "$CTX"; then
    load_diagnostics "$oom_before"
    if running "$OLLAMA"; then (unload_all) || say "$RED" 'Cleanup failed; enable Gaming mode to release resources.' >&2; fi
    die 'Load failed; see diagnostics above.'
  fi
  if ! D exec "$OLLAMA" ollama ps; then
    load_diagnostics "$oom_before"
    if running "$OLLAMA"; then (unload_all) || true; fi
    return 1
  fi
  if ! check_headroom; then
    load_diagnostics "$oom_before"
    say "$RED" 'Memory protection blocked the load. AI services will remain stopped.'
    if running "$OLLAMA"; then (unload_all) || true; fi
    ram_headroom || true
    return 1
  fi
  save_selection "$MODEL" "$MODEL"
  say "$GREEN" "Ready: $MODEL (last known model saved)."
}
resume_ai() {
  read_selection
  MODEL=$LAST_MODEL
  say "$CYAN" "Resuming: $MODEL"
  run_load
  say "$GREEN" 'AI mode ON. Start the VS Code bridge separately if using Cline.'
}
set_cpu() {
  local limit=$1 online
  [[ $limit =~ ^([1-9]|10)$ ]] || die 'Choose a whole number between 1 and 10.'
  online=$(nproc)
  (( limit <= online )) || die "Only $online logical CPUs available."
  D update --cpus "$limit" "$OLLAMA" >/dev/null
  printf 'Ollama CPU quota set to %s logical CPUs (persistent until changed).\n' "$limit"
}
# Shared VRAM limits; saving never interrupts a running task.
configure_memory(){
  local target stop critical value_target value_stop value_critical
  if (($# == 0)); then
    protection memory || return 1
    [[ -t 0 ]] || return 0
    read -r target stop critical < <(protection memory-values)
    [[ -n $target && -n $stop && -n $critical ]] || return 1
    printf 'Enter free VRAM limits in GiB, in 0.25 GiB steps: target > sustained stop > critical.\n'
    printf 'Finish the current task and stop AI before saving; saved model/context/RAM settings are retained.\n'
    read -r -p "Allocation target [Enter = $target]: " value_target || return 0
    read -r -p "Sustained stop, two samples [Enter = $stop]: " value_stop || return 0
    read -r -p "Critical stop, immediate [Enter = $critical]: " value_critical || return 0
    [[ -n $value_target || -n $value_stop || -n $value_critical ]] || return 0
    protection memory "${value_target:-$target}" "${value_stop:-$stop}" "${value_critical:-$critical}"
  else
    (($# == 3)) || die 'Usage: memory [TARGET_GiB STOP_GiB CRITICAL_GiB]'
    protection memory "$@"
  fi
}
# Shared context selection; client edits never silently change file permissions or memory safeguards.
configure_context(){
  start_stack || return 1
  context_tool choose "$@" >/dev/null || return 1
  local chosen
  chosen=$(context_tool get --field model) || return 1
  if model_spec "$chosen" >/dev/null; then verify_model "$OLLAMA" "$chosen"; save_selection "$chosen" "$chosen" || return 1; fi
  say "$CYAN" 'Context saved for managed clients. To apply/reconnect restricted Cline: bash restrict-agent.sh context --saved'
}
apply_context_default(){
  local current cap_mb cpu selected_context sync_output
  selected_context=$(context_tool get) || return 1
  protection ack || return 1
  current=$(D inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$OLLAMA" | sed -n 's/^OLLAMA_CONTEXT_LENGTH=//p') || return 1
  start_stack || return 1
  sync_output=$(context_tool sync) || return 1
  printf '%s\n' "$sync_output"
  if [[ $current == "$selected_context" && $(protection configured) == yes ]]; then
    if [[ $sync_output == *OPENCLAW_CONTEXT_CHANGED=1* ]]; then D restart "$CLAW" >/dev/null || return 1; fi
    say "$GREEN" "Ollama default context already $selected_context."
    return 0
  fi
  no_downloader
  ensure_no_active_sessions
  cap_mb=$(D inspect --format '{{.HostConfig.Memory}}' "$OLLAMA") || return 1
  cpu=$(D inspect --format '{{.HostConfig.NanoCpus}}' "$OLLAMA") || return 1
  [[ $cap_mb =~ ^[0-9]+$ && $cpu =~ ^[0-9]+$ ]] || die 'Invalid existing resource caps.'
  cap_mb=$((cap_mb/1048576)); cpu=$(awk -v n="$cpu" 'BEGIN{print n/1000000000}')
  stop_stack --no-remember || return 1
  protection upgrade "$cap_mb" "$cpu" "$selected_context" || return 1
  OLLAMA=$(owned_id "$BASE-ollama") || return 1
  start_stack || return 1
  say "$GREEN" "Ollama / OpenClaw / OpenCode configured for $selected_context tokens; model loads on demand."
}
vscode_info() {
  cat <<INFO
VS Code / Cline HOST MODE — NOT RESTRICTED
  This bridge exposes the model only; Cline file/command tools still run on the host.
  For Docker-restricted Cline, run: bash "$(dirname -- "$SELF")/restrict-agent.sh" configure
  Continue below only if you intend unrestricted host Cline.
  Open Cline > Settings (gear icon).
  API provider: Ollama
  Base URL:     http://127.0.0.1:11434
  Model ID:     $MODEL
  Context:      $CTX (if available)
  Update the model in Cline manually after selecting a different model here.
  No API key required. Configure both Plan and Act if separate.
  Disable automatic approvals; Cline runs with your host user permissions.
  Run: bash manage-agent.sh vscode
  Keep the bridge terminal open; Ctrl+C closes the bridge only.
  Local API is unauthenticated while the bridge is open.
  Gaming mode stops the services, which also closes this manager's bridge.
INFO
}
vscode_check() {
  command -v curl >/dev/null || die 'curl is required for the connection test.'
  curl --noproxy '*' -fsS --max-time 10 http://127.0.0.1:11434/api/tags | python3 -c 'import json,sys; j=json.load(sys.stdin); names=[m.get("name") for m in j.get("models",[])]; print("Models exposed by localhost:", ", ".join(str(n) for n in names)); sys.exit(0 if sys.argv[1] in names else "Expected model not found")' "$MODEL"
  echo 'Local API responded with the expected model name (no inference).'
}
vscode_bridge() {
  command -v python3 >/dev/null || die 'Python 3 required.'
  if [[ -t 0 ]]; then configure_context || return 1; fi
  CTX=$(context_tool get) || return 1
  MODEL=$(context_tool get --field model) || return 1
  vscode_info
  bash "$SELF" ai on
  python3 - <<'PYBRIDGE'
import os, pathlib, re, socket, socketserver, subprocess, threading, signal, sys

def fail(msg):
    sys.exit('ERROR: ' + msg)
if os.geteuid() == 0:
    fail('Run as your ordinary user, not root.')
state = pathlib.Path.home()/'.local/share/mint-local-agent-v1'
marker = state/'owner'
try:
    if any(p.is_symlink() or p.stat().st_uid != os.getuid() for p in (state, marker)):
        fail('Invalid installation ownership.')
    owner = marker.read_text().strip()
except OSError:
    fail('Existing installation state not found.')
if not re.fullmatch(r'[0-9a-f]{32}', owner):
    fail('Invalid installation marker.')
env = dict(os.environ)
for key in ('DOCKER_HOST', 'DOCKER_CONTEXT'):
    env.pop(key, None)
docker = ['docker', '--host', 'unix:///var/run/docker.sock']
ids = {}
for role in ('ollama', 'claw'):
    name = f'mint-local-ai-{os.getuid()}-{role}'
    try:
        info = subprocess.check_output(docker + ['container', 'inspect', '--format', '{{.Id}} {{index .Config.Labels "io.local.mint-agent.owner"}} {{.State.Running}}', name], env=env, text=True, timeout=10).split()
    except (OSError, subprocess.SubprocessError):
        fail('Cannot inspect ' + name)
    if len(info) != 3 or not re.fullmatch(r'[0-9a-f]{64}', info[0]) or info[1:] != [owner, 'true']:
        fail('Container ownership mismatch or stopped service: ' + name + '. Run manage-agent.sh start first.')
    ids[role] = info[0]
# Fixed destination, no user-controlled shell commands. Existing Node binary in OpenClaw.
relay = '''const net = require('node:net');
const s = net.createConnection({host:'ollama',port:11434});
s.setTimeout(600000,()=>s.destroy());
s.on('error',()=>process.exit(1));
s.on('close',()=>process.exit(0));
process.stdin.on('error',()=>s.destroy());
process.stdout.on('error',()=>s.destroy());
process.stdin.pipe(s); s.pipe(process.stdout);
'''
slots = threading.BoundedSemaphore(8)
active = set()
lock = threading.Lock()
closing = threading.Event()
class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        if closing.is_set() or not slots.acquire(False):
            return
        p = None
        self.request.settimeout(600)
        try:
            with lock:
                if closing.is_set(): return
                p = subprocess.Popen(docker + ['exec','-i',ids['claw'],'node','-e',relay], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
                active.add(p)
            def upload():
                try:
                    while True:
                        data = self.request.recv(65536)
                        if not data: break
                        view = memoryview(data)
                        while view:
                            n = p.stdin.write(view)
                            if not n: raise BrokenPipeError()
                            view = view[n:]
                except OSError:
                    pass
                finally:
                    try: p.stdin.close()
                    except OSError: pass
            t = threading.Thread(target=upload, daemon=True)
            t.start()
            while True:
                data = p.stdout.read(65536)
                if not data: break
                self.request.sendall(data)
        except OSError:
            pass
        finally:
            try: self.request.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            if p is not None:
                if p.poll() is None: p.terminate()
                try: p.wait(timeout=2)
                except subprocess.TimeoutExpired: p.kill(); p.wait()
                p.stdout.close()
                with lock: active.discard(p)
            slots.release()
class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
try:
    server = Server(('127.0.0.1', 11434), Relay)
except OSError as e:
    fail('Cannot bind localhost port 11434 (possibly already in use): ' + str(e))
def stop(signum, frame):
    raise KeyboardInterrupt
signal.signal(signal.SIGTERM, stop)
print('VS Code bridge: http://127.0.0.1:11434', flush=True)
print('Local API is unauthenticated; other local processes can use it while this runs.', flush=True)
print('Press Ctrl+C to close the bridge. AI containers are not stopped.', flush=True)
# Exit when either managed container stops (e.g. gaming mode from another terminal).
def watch_services():
    while not closing.wait(2):
        try:
            status = subprocess.check_output(docker + ['container', 'inspect', '--format', '{{.State.Running}}', ids['ollama'], ids['claw']], env=env, text=True, timeout=5).split()
            if status == ['true', 'true']:
                continue
        except (OSError, subprocess.SubprocessError):
            pass
        print('\nAI service stopped or unreachable; closing bridge.', flush=True)
        server.shutdown()
        return
threading.Thread(target=watch_services, daemon=True).start()
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    closing.set()
    server.server_close()
    with lock:
        for p in active:
            if p.poll() is None: p.terminate()
    print('\nBridge closed.', flush=True)
PYBRIDGE
}
# Explicit allowlist of public registry model tags and digest prefixes.
model_spec() {
  python3 "$HERE/agent_models.py" spec "$1"
}

catalog() {
  menu_lines <<'CATALOG'
Recommended local models (download sizes in decimal GB):
  1  qwen3.6:27b-q4_K_M     17 GB  Everyday / best starting point
  2  qwen3.6:27b-q8_0       30 GB  Recommended quality upgrade (GPU + RAM)
  3  qwen3.6:35b-a3b        23 GB  MoE / speed experiment
  4  qwen3-coder-next:q4_K_M 52 GB  Coding experiment / heavy CPU offload
  5  qwen3.8:27b             18 GB  Qwen 3.8 upgrade / Q4_K_M on Linux
  6  qwen4:35b-a3b-q4_K_M    37 GB  Qwen 4 / GPU + RAM; benchmark before use
Only one loaded model at a time. Q8 is higher precision, not a guaranteed
quality gain on every task. The 80B model may be too slow or exceed the cap.
Registry digest prefixes are checked; a changed tag is rejected.
CATALOG
}
pick_model() {
  local n
  catalog >&2
  read -r -p 'Model number [0 cancel]: ' n || return 1
  case "$n" in
    1) echo "$DEFAULT_MODEL";; 2) echo qwen3.6:27b-q8_0;;
    3) echo qwen3.6:35b-a3b;; 4) echo qwen3-coder-next:q4_K_M;;
    5) echo qwen3.8:27b;; 6) echo qwen4:35b-a3b-q4_K_M;; *) return 1;;
  esac
}
read_selection() {
  local original digest selected last saved_budget saved_reserve extra
  [[ -f "$STATE/model.tsv" && ! -L "$STATE/model.tsv" && -O "$STATE/model.tsv" ]] || die 'Invalid model manifest.'
  IFS=$'\t' read -r original digest selected last saved_budget saved_reserve extra < "$STATE/model.tsv"
  [[ $original == "$DEFAULT_MODEL" && $digest == 3a40c32f1450 && -z $extra ]] || die 'Unexpected original model manifest.'
  MODEL=${selected:-$DEFAULT_MODEL}
  model_spec "$MODEL" >/dev/null || die 'Invalid saved model selection.'
  LAST_MODEL=${last:-$MODEL}
  model_spec "$LAST_MODEL" >/dev/null || die 'Invalid saved last model.'
  BUDGET_MODE=${saved_budget:-auto}
  [[ $BUDGET_MODE == auto || $BUDGET_MODE =~ ^[1-9][0-9]?$ ]] || die 'Invalid saved RAM budget.'
  CTX=$(context_tool get --model "$MODEL") || return 1
  RAM_RESERVE=${saved_reserve:-16}
  [[ $RAM_RESERVE =~ ^([89]|1[0-9]|2[0-4])$ ]] || die 'Invalid saved RAM reserve.'
}
model_id() {
  D exec "$1" ollama list | awk -v model="$2" '$1==model {print $2}'
}
verify_model() {
  local spec expected actual
  spec=$(model_spec "$2") || die 'Model not in catalog.'
  read -r expected _ _ <<< "$spec"
  actual=$(model_id "$1" "$2") || die 'Cannot list models.'
  [[ $actual == "$expected" ]] || die "Model missing or digest mismatch: $2 (expected $expected, found ${actual:-none})."
}
save_selection() {
  local chosen=$1 last=$2
  # Update the existing manifest, preserving the original installer tag and digest.
  # The v10 uninstaller also removes watchdog state and the report.
  python3 - "$STATE/model.tsv" "$chosen" "$last" "$BUDGET_MODE" "$RAM_RESERVE" <<'PYSELECT' || return 1
import os, sys, tempfile
p, chosen, last, budget, reserve = sys.argv[1:]
with open(p) as f:
    original, digest, *_ = f.readline().strip().split('\t')
fd, tmp = tempfile.mkstemp(prefix='.model-', dir=os.path.dirname(p))
try:
    with os.fdopen(fd, 'w') as f:
        suffix = f'\t{budget}\t{reserve}'
        f.write(f'{original}\t{digest}\t{chosen}\t{last}{suffix}\n')
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, p)
finally:
    if os.path.exists(tmp): os.unlink(tmp)
PYSELECT
  MODEL=$chosen
  LAST_MODEL=$last
}
# Last observed resident model, or last explicit manager selection/load if none.
# Direct external requests that have already expired cannot be reconstructed.
remember_loaded() {
  local result name
  result=$(D exec "$OLLAMA" ollama ps) || return 1
  name=$(awk 'NR==2{print $1}' <<< "$result")
  if [[ -n $name ]] && model_spec "$name" >/dev/null; then
    save_selection "$MODEL" "$name" || return 1
  fi
  return 0
}
model_summary() {
  local result name any=0
  say "$CYAN" "Selected (manager): $MODEL"
  say "$MAGENTA" "Next resume: $LAST_MODEL"
  say "$CYAN" 'Loaded now:'
  if ! running "$OLLAMA"; then say "$GREEN" '  None (Ollama stopped)'; return 0; fi
  if ! result=$(D exec "$OLLAMA" ollama ps); then say "$YELLOW" '  Unknown (could not query Ollama)'; return 0; fi
  while IFS= read -r name; do
    [[ -n $name ]] || continue
    say "$GREEN" "  - $name"
    any=1
  done < <(awk 'NR>1 {print $1}' <<< "$result")
  if (( ! any )); then say "$GREEN" '  None (on-demand loading)'; fi
}
select_model() {
  local chosen=$1
  model_spec "$chosen" >/dev/null || die 'Model not in catalog.'
  ensure_ollama_ready
  verify_model "$OLLAMA" "$chosen"
  context_tool choose --model "$chosen" >/dev/null || return 1
  save_selection "$chosen" "$chosen"
  CTX=$(context_tool get --model "$MODEL") || return 1
  say "$GREEN" "Selected for manager and next resume: $chosen"
  echo 'No model loaded. Unload the previous model if desired.'
  echo 'Apply to managed clients with: bash restrict-agent.sh context --saved'
}
no_downloader() {
  if D container inspect "$DOWNLOAD" >/dev/null 2>&1; then
    die 'Download container exists. Finish download or use download-cleanup before starting AI.'
  fi
}
confirm() {
  local reply
  if [[ -n ${APPROVED_TOKEN:-} ]]; then
    [[ $APPROVED_TOKEN == "$2" ]] || die 'Approval does not match this action.'
    printf 'Explicit non-interactive approval accepted: %s\n' "$2"
    return 0
  fi
  [[ -t 0 ]] || die 'Interactive confirmation required.'
  read -r -p "$1" reply || return 1
  [[ $reply == "$2" ]]
}
download_model() (
  local chosen=$1 spec expected gb ram marker image id='' free_kb actual i
  spec=$(model_spec "$chosen") || die 'Choose a catalog model only.'
  read -r expected gb ram <<< "$spec"
  no_downloader
  [[ $(D volume inspect --format "{{index .Labels \"$LABEL\"}}" "$BASE-models") == "$owner" ]] || die 'Model volume ownership mismatch.'
  [[ $(D network inspect --format "{{index .Labels \"$LABEL\"}}" "$BASE-front") == "$owner" ]] || die 'Download network ownership mismatch.'
  image=$(D inspect --format '{{.Image}}' "$OLLAMA")
  [[ $image =~ ^sha256:[0-9a-f]{64}$ ]] || die 'Invalid installed image ID.'
  if running "$OLLAMA"; then
    actual=$(model_id "$OLLAMA" "$chosen") || die 'Cannot inspect installed models.'
    if [[ -n $actual ]]; then verify_model "$OLLAMA" "$chosen"; echo 'Already installed; no download needed.'; return 0; fi
  fi
  echo "Download $chosen (~$gb GB). AI services pause during download; previous service mode is restored afterward."
  echo 'Close Cline/OpenCode and other inference requests first. A temporary CPU-only downloader uses the existing model volume.'
  confirm 'Type DOWNLOAD to continue: ' DOWNLOAD || { echo Cancelled.; return 0; }
  stop_stack --maintenance
  # Only this invocation's immutable container ID is removed. No production networking changes.
  cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    if [[ -z $id ]] && D container inspect "$DOWNLOAD" >/dev/null 2>&1; then
      id=$(owned_id "$DOWNLOAD") || { echo 'Cannot verify interrupted downloader ownership; automatic cleanup blocked.' >&2; exit 1; }
    fi
    if [[ $id =~ ^[0-9a-f]{64}$ ]]; then
      D rm -f "$id" >/dev/null || { echo 'Cleanup failed; run download-cleanup.' >&2; rc=1; }
    elif [[ -n $id ]]; then
      echo 'Invalid downloader ID; run download-cleanup.' >&2; rc=1
    fi
    exit "$rc"
  }
  trap cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  id=$(D run -d --pull never --name "$DOWNLOAD" --label "$LABEL=$owner" --network "$BASE-front" \
    --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 --cpus 2 --memory 3g --memory-swap 3g \
    --restart no --log-opt max-size=5m --log-opt max-file=1 \
    -e OLLAMA_HOST=127.0.0.1:11434 -e OLLAMA_NO_CLOUD=1 \
    --mount "type=volume,src=$BASE-models,dst=/root/.ollama" "$image" serve)
  [[ $id =~ ^[0-9a-f]{64}$ ]] || die 'Invalid downloader container ID.'
  for ((i=0;i<30;i++)); do if D exec "$id" ollama list >/dev/null 2>&1; then break; fi; sleep 1; done
  D exec "$id" ollama list >/dev/null || die 'Downloader failed to start.'
  actual=$(model_id "$id" "$chosen") || die 'Cannot inspect installed models.'
  if [[ -n $actual ]]; then verify_model "$id" "$chosen"; echo 'Already installed.'; return 0; fi
  free_kb=$(D exec "$id" df -Pk /root/.ollama | awk 'END{print $4}')
  [[ $free_kb =~ ^[0-9]+$ ]] || die 'Cannot measure model filesystem free space.'
  (( free_kb >= (gb+12)*1024*1024 )) || die "Insufficient disk space (require conservatively $((gb+12)) GiB free)."
  D exec "$id" ollama pull "$chosen"
  actual=$(model_id "$id" "$chosen") || die 'Cannot check downloaded digest.'
  if [[ $actual != "$expected" ]]; then
    D exec "$id" ollama rm "$chosen" || echo 'Could not remove mismatched newly downloaded tag.' >&2
    die "Downloaded digest changed: expected $expected, got ${actual:-none}."
  fi
  echo "Verified $chosen ($actual). Use Load model to start it."
)
cleanup_download() {
  local id
  if ! D container inspect "$DOWNLOAD" >/dev/null 2>&1; then echo 'No downloader exists.'; return 0; fi
  id=$(owned_id "$DOWNLOAD") || die 'Downloader ownership mismatch.'
  confirm 'Type CLEANUP to remove the interrupted downloader: ' CLEANUP || { echo Cancelled.; return 0; }
  D rm -f "$id" >/dev/null
  echo 'Downloader removed. Partial cached downloads may remain; original model volume preserved.'
  echo 'The mode before an abruptly interrupted download is unknown; use Resume last AI if desired.'
}
unload_all() {
  local result name
  result=$(D exec "$OLLAMA" ollama ps) || die 'Cannot inspect loaded models.'
  while IFS= read -r name; do
    [[ -n $name ]] || continue
    [[ $name =~ ^[A-Za-z0-9_./:-]+$ && $name != -* ]] || die 'Unexpected model name.'
    D exec "$OLLAMA" ollama stop "$name" || die "Could not unload $name."
  done < <(awk 'NR>1 {print $1}' <<< "$result")
}
remove_model() {
  local chosen=$1
  [[ $chosen != "$DEFAULT_MODEL" ]] || die 'Original model is protected for OpenClaw, OpenCode and rollback.'
  model_spec "$chosen" >/dev/null || die 'Model not in catalog.'
  echo "Remove only $chosen from Ollama storage. Other model data is preserved by Ollama."
  confirm 'Type REMOVE to continue: ' REMOVE || { echo Cancelled.; return 0; }
  no_downloader
  # Stop inference clients and release resident weights before deleting a model.
  stop_stack --maintenance
  ensure_ollama_ready
  verify_model "$OLLAMA" "$chosen"
  if D exec "$OLLAMA" ollama ps | awk -v m="$chosen" 'NR>1 && $1==m{found=1} END{exit !found}'; then
    D exec "$OLLAMA" ollama stop "$chosen"
  fi
  D exec "$OLLAMA" ollama rm "$chosen"
  if [[ $MODEL == "$chosen" ]]; then MODEL=$DEFAULT_MODEL; fi
  if [[ $LAST_MODEL == "$chosen" ]]; then LAST_MODEL=$MODEL; fi
  save_selection "$MODEL" "$LAST_MODEL"
}
# Auto leaves 20 GiB on larger hosts; custom caps leave at least the
# requested reserve plus 4 GiB for OpenClaw and other AI overhead.
# Neither is a physical reservation; other processes can consume RAM.
budget_target() {
  local mode=$1 reserve=${2:-$RAM_RESERVE} total_mb max_mb cap_mb reserve_mb
  [[ $reserve =~ ^([89]|1[0-9]|2[0-4])$ ]] || { say "$RED" 'Reserve must be 8–24 whole GiB.' >&2; return 1; }
  total_mb=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo)
  [[ $total_mb =~ ^[0-9]+$ ]] && ((total_mb >= 14000)) || die 'Cannot establish a safe RAM budget.'
  reserve_mb=$(((reserve+4)*1024))
  if [[ $mode == auto ]]; then
    if ((total_mb >= 32768)); then max_mb=$((total_mb-20480)); else max_mb=$((total_mb*65/100)); fi
    cap_mb=$max_mb
    ((cap_mb<=32768)) || cap_mb=32768
    ((cap_mb<=total_mb-reserve_mb)) || cap_mb=$((total_mb-reserve_mb))
  else
    [[ $mode =~ ^[1-9][0-9]?$ ]] || { say "$RED" 'Enter auto or a whole number of GiB.' >&2; return 1; }
    max_mb=$((total_mb-reserve_mb)); cap_mb=$((mode*1024))
    if ((cap_mb<4096 || cap_mb>max_mb)); then
      say "$RED" "Budget must be between 4 and $((max_mb/1024)) GiB for this reserve and detected physical RAM." >&2
      return 1
    fi
  fi
  ((cap_mb>=4096)) || { say "$RED" 'Not enough physical RAM for this reserve and a 4 GiB cap.' >&2; return 1; }
  printf '%s\n' "$cap_mb"
}
apply_budget() {
  local cap_mb current swap
  cap_mb=$(budget_target "$BUDGET_MODE") || return 1
  local limits
  limits=$(D inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' "$OLLAMA") || return 1
  read -r current swap <<< "$limits"
  [[ $current =~ ^[0-9]+$ && $swap =~ ^-?[0-9]+$ ]] || return 1
  if [[ $current == "$((cap_mb*1048576))" && $swap == "$current" ]]; then return 0; fi
  # When running, never resize with any resident model. The explicit load
  # path unloads first; stopped services can be adjusted without inference.
  if running "$OLLAMA"; then
    local resident
    resident=$(D exec "$OLLAMA" ollama ps) || die 'Cannot check model residency.'
    [[ -z $(awk 'NR>1 && NF{print $1}' <<< "$resident") ]] || die 'Unload models before changing RAM cap.'
  fi
  D update --memory "${cap_mb}m" --memory-swap "${cap_mb}m" "$OLLAMA" >/dev/null || return 1
  say "$GREEN" "RAM budget ($BUDGET_MODE): $cap_mb MiB, no Ollama swap."
}
budget() {
  local requested=$1 reserve=${2:-$RAM_RESERVE} cap_mb old=$BUDGET_MODE old_reserve=$RAM_RESERVE max_gib
  if [[ -z $requested ]]; then
    say "$CYAN" "RAM budget mode: $BUDGET_MODE | available host RAM target: $RAM_RESERVE GiB"
    D inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' "$OLLAMA" | awk '{printf "Ollama RAM cap: %.2f GiB; RAM+swap cap: %s\n",$1/1073741824,($2>0?sprintf("%.2f GiB",$2/1073741824):($2==-1?"unlimited":"Docker default"))}'
    max_gib=$(awk -v r="$RAM_RESERVE" '/^MemTotal:/{print int($2/1048576-r-4)}' /proc/meminfo)
    echo "Custom cap: 4–$max_gib GiB at the current reserve (physical RAM based)."
    echo 'Auto is recommended. Reserve range: 8–24 GiB. Lower reserves may slow the desktop.'
    echo 'Applying changes automatically stops services and restores their previous mode.'
    return 0
  fi
  [[ $requested != reset ]] || requested=auto
  cap_mb=$(budget_target "$requested" "$reserve") || return 1
  no_downloader
  printf 'Set Ollama RAM cap to %.2f GiB (%s), without container swap; available host RAM target %s GiB.\n' "$(awk -v n="$cap_mb" 'BEGIN{print n/1024}')" "$requested" "$reserve"
  confirm 'Type APPLY to continue: ' APPLY || { echo Cancelled.; return 0; }
  stop_stack --maintenance
  BUDGET_MODE=$requested; RAM_RESERVE=$reserve
  apply_budget || { BUDGET_MODE=$old; RAM_RESERVE=$old_reserve; return 1; }
  if ! save_selection "$MODEL" "$LAST_MODEL"; then
    say "$RED" 'Could not save budget; attempting to restore previous Docker cap.' >&2
    BUDGET_MODE=$old; RAM_RESERVE=$old_reserve
    apply_budget || say "$RED" 'Could not restore cap. Inspect budget before resuming.' >&2
    return 1
  fi
}
# Report measured shortfall, not an invented model requirement.
ram_headroom() {
  local avail target=$((RAM_RESERVE*1048576))
  avail=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
  [[ $avail =~ ^[0-9]+$ ]] || { say "$RED" 'Cannot read available host RAM.' >&2; return 1; }
  awk -v a="$avail" -v t="$target" 'BEGIN{printf "Available system RAM: %.2f GiB / target %.2f GiB\n",a/1048576,t/1048576; if(a<t) printf "RAM shortfall: %.2f GiB\n",(t-a)/1048576; else printf "RAM above target: %.2f GiB\n",(a-t)/1048576}'
  ((avail>=target))
}
load_diagnostics() {
  local before=${1:-unknown} after
  section 'LOAD FAILURE DIAGNOSTICS (before cleanup)'
  say "$CYAN" "Requested model: $MODEL | context: $CTX | RAM budget: $BUDGET_MODE"
  ram_headroom || true
  D inspect --format 'Container: running={{.State.Running}} OOMKilled={{.State.OOMKilled}} exit={{.State.ExitCode}}' "$OLLAMA" || true
  D inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}' "$OLLAMA" | awk '{printf "Container RAM cap: %.2f GiB; RAM+swap cap: %.2f GiB\n",$1/1073741824,$2/1073741824}' || true
  D stats --no-stream --format 'Container memory: {{.MemUsage}} ({{.MemPerc}})' "$OLLAMA" || true
  after=$(oom_events)
  if [[ $before =~ ^[0-9]+$ && $after =~ ^[0-9]+$ && $after -ge $before ]]; then
    printf 'Container cgroup OOM kill count: %s -> %s (increase: %s)\n' "$before" "$after" "$((after-before))"
  else
    echo 'Cgroup OOM kill delta unavailable (counter may not exist or container stopped).'
  fi
  gpu || true
  D exec "$OLLAMA" ollama ps || true
  show_trip
  say "$YELLOW" 'If container memory ran out but host RAM is plentiful, consider a higher cap in Advanced. If host RAM ran low, close apps or use a smaller model.'
  echo 'The exact additional memory required by a failed allocation is unknown unless Ollama reports it. See the API error above or Advanced > Logs.'
}
oom_events() {
  local n
  n=$(D exec "$OLLAMA" sh -c 'cat /sys/fs/cgroup/memory.events' 2>/dev/null | awk '$1=="oom_kill"{print $2}' ) || n=unknown
  printf '%s\n' "${n:-unknown}"
}
preflight_model() {
  local spec expected gb minimum cap avail
  verify_model "$OLLAMA" "$MODEL"
  spec=$(model_spec "$MODEL"); read -r expected gb minimum <<< "$spec"
  cap=$(D inspect --format '{{.HostConfig.Memory}}' "$OLLAMA")
  [[ $cap =~ ^[0-9]+$ ]] || die 'Cannot inspect RAM limit.'
  if ((cap < minimum*1073741824)); then
    awk -v c="$cap" -v m="$minimum" 'BEGIN{printf "Container cap %.2f GiB; conservative model recommendation %.2f GiB; difference %.2f GiB.\n",c/1073741824,m,m-c/1073741824}'
    say "$YELLOW" 'This is an estimate, not the measured model requirement. Trying with the configured cap; Docker still enforces it.'
  fi
  ram_headroom || { say "$RED" 'Load blocked: available host RAM below target. Close applications or adjust the reserve in Advanced.' >&2; return 1; }
}
check_headroom() {
  protection check
}
upgrade_protection() {
  local cap_mb current cpu current_context swap
  no_downloader
  ensure_no_active_sessions
  echo 'One-time upgrade: recreate only Ollama with the saved VRAM reserve, selected context and no container swap.'
  echo 'Existing model volume, OpenClaw data and selection are preserved. Both AI services remain stopped.'
  current=$(D inspect --format '{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} {{.HostConfig.NanoCpus}}' "$OLLAMA") || return 1
  read -r cap_mb swap cpu <<< "$current"
  [[ $cap_mb =~ ^[0-9]+$ && $swap == "$cap_mb" && $cpu =~ ^[0-9]+$ ]] || die 'Cannot preserve existing RAM/swap/CPU limits; inspect them before migration.'
  ((cap_mb >= 4294967296 && cap_mb % 1048576 == 0 && cpu > 0)) || die 'Invalid existing resource caps.'
  cap_mb=$((cap_mb/1048576)); cpu=$(awk -v n="$cpu" 'BEGIN {printf "%.9f",n/1000000000}')
  current_context=$(D inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$OLLAMA" | sed -n 's/^OLLAMA_CONTEXT_LENGTH=//p') || return 1
  [[ $current_context =~ ^[1-9][0-9]{3,6}$ ]] || die 'Cannot preserve the existing Ollama context.'
  stop_stack --no-remember || return 1
  protection upgrade "$cap_mb" "$cpu" "$current_context" || return 1
  say "$GREEN" 'Upgrade complete. Choose AI mode ON when ready; prefer the smaller Q4 model.'
}

benchmark() {
  echo 'Close other AI clients. Benchmark restarts AI services, runs a short local generation, then unloads again and restores the previous service mode.'
  confirm 'Type BENCHMARK to proceed: ' BENCHMARK || { echo Cancelled.; return 0; }
  no_downloader
  stop_stack --maintenance
  SCOPE_RESET_ON_FAILURE=1
  start_stack
  verify_model "$OLLAMA" "$MODEL"
  unload_all
  apply_budget
  preflight_model || { load_diagnostics; return 1; }
  local rc=0
  D exec "$CLAW" node -e '
(async()=>{const r=await fetch("http://ollama:11434/api/generate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:process.argv[1],prompt:"Write a complete Java method for binary search, then explain its time complexity in detail.",stream:false,think:false,keep_alive:"5m",options:{num_ctx:Number(process.argv[2]),num_predict:256,temperature:0,seed:42}}),signal:AbortSignal.timeout(600000)});if(!r.ok)throw Error(await r.text());const j=await r.json();if(!j.done||!j.eval_count||!j.eval_duration)throw Error("No completed generation metrics");console.log("Generated tokens:",j.eval_count);console.log("Generation tok/s:",(j.eval_count*1e9/j.eval_duration).toFixed(2));if(j.prompt_eval_duration)console.log("Prompt tok/s:",(j.prompt_eval_count*1e9/j.prompt_eval_duration).toFixed(2));console.log("Load seconds:",(j.load_duration/1e9).toFixed(2));console.log("Total seconds:",(j.total_duration/1e9).toFixed(2));})().catch(e=>{console.error(e.message);process.exit(1)})' "$MODEL" "$CTX" || rc=$?
  D exec "$OLLAMA" ollama ps || rc=1
  gpu
  if ((rc)); then load_diagnostics; else check_headroom || rc=1; fi
  if running "$OLLAMA"; then unload_all; fi
  echo 'Benchmark finished; models unloaded. This measures speed, not coding quality.'
  return "$rc"
}
# Pick from installed catalog models only, with no separate select step.
pick_installed() {
  local output n i=0 name digest spec expected
  local -a choices=()
  output=$(bash "$SELF" models) || return 1
  printf '%s\n' "$output" >&2
  while read -r name digest _; do
    spec=$(model_spec "$name") || continue
    read -r expected _ <<< "$spec"
    [[ $digest == "$expected" ]] || continue
    if [[ ${1:-load} == uninstall && $name == "$DEFAULT_MODEL" ]]; then continue; fi
    choices+=("$name"); i=$((i+1)); printf '  %d  %s\n' "$i" "$name" >&2
  done < <(tail -n +2 <<< "$output")
  ((${#choices[@]})) || { echo 'No eligible models.' >&2; return 1; }
  read -r -p 'Choose model [0 cancel]: ' n || return 1
  [[ $n =~ ^[1-9][0-9]?$ ]] && ((n<=${#choices[@]})) || return 1
  printf '%s\n' "${choices[n-1]}"
}
list_models() {
  ensure_ollama_ready
  D exec "$OLLAMA" ollama list
}
run_check() {
  local mode=$1
  no_downloader
  if [[ $mode == quick ]]; then
    start_stack
    helper --quick
  else
    stop_stack --maintenance
    SCOPE_RESET_ON_FAILURE=1
    start_stack
    helper
    unload_all
  fi
}
model_menu() {
  local mode chosen
  while :; do
    read_selection
    section 'MODEL CONTROLS'
    model_summary
    if running "$OLLAMA"; then
      say "$CYAN" 'Installed models:'
      D exec "$OLLAMA" ollama list || say "$YELLOW" 'Installed model list unavailable.'
    fi
    menu_lines <<'MENU'
  1  Install model (download)
  2  Uninstall model (remove from disk)
  3  Load model (automatically enable AI mode)
  4  Unload model (automatically enable Gaming mode)
  0  Back
MENU
    read -r -p 'Choose: ' mode || return 0
    case "$mode" in
      1) if chosen=$(pick_model); then bash "$SELF" install "$chosen" || true; fi;;
      2) if chosen=$(pick_installed uninstall); then bash "$SELF" uninstall "$chosen" || true; fi;;
      3) if chosen=$(pick_installed load); then bash "$SELF" load "$chosen" || true; fi;;
      4) bash "$SELF" unload || true;;
      0|q) return 0;; *) say "$YELLOW" 'Invalid choice.';;
    esac
  done
}
advanced_menu() {
  local mode value reserve
  while :; do
    section 'ADVANCED'
    menu_lines <<'MENU'
  1  RAM budget / minimum free RAM (auto by default)
  2  Benchmark selected model
  3  Chat with loaded model
  4  Recover interrupted download
  5  Status / diagnostics
  6  CPU limit
  7  Logs
  8  Model context window
  9  GPU memory limits (target / sustained stop / critical)
  10 KV cache precision (AI stopped; apply with upgrade)
  0  Back
MENU
    read -r -p 'Choose: ' mode || return 0
    case "$mode" in
      1) read_selection; bash "$SELF" budget || true; read -r -p "RAM cap [auto / GiB / Enter = $BUDGET_MODE]: " value || return 0; read -r -p "Available RAM target [8–24 GiB / Enter = $RAM_RESERVE]: " reserve || return 0; if [[ -n $value || -n $reserve ]]; then bash "$SELF" budget "${value:-$BUDGET_MODE}" "${reserve:-$RAM_RESERVE}" || true; fi;;
      2) bash "$SELF" benchmark || true;;
      3) bash "$SELF" chat || true;;
      4) bash "$SELF" download-cleanup || true;;
      5) bash "$SELF" status || true; bash "$SELF" quick || true;;
      6) bash "$SELF" cpu || true; read -r -p 'Logical CPUs (1-10, Enter to keep): ' value || return 0; [[ -z $value ]] || bash "$SELF" cpu "$value" || true;;
      7) bash "$SELF" logs || true;;
      8) bash "$SELF" context || true;;
      9) bash "$SELF" memory || true;;
      10) bash "$SELF" cache || true; read -r -p 'KV cache [f16 / q8_0 / q4_0, Enter to keep]: ' value || return 0; [[ -z $value ]] || bash "$SELF" cache "$value" || true;;
      0|q) return 0;; *) say "$YELLOW" 'Invalid choice.';;
    esac
  done
}

menu() {
  local choice dir limit mode a b down
  while :; do
    printf '\n'; say "$CYAN" '========== LOCAL AI MANAGER v10 =========='
    gaming_status || echo 'Mode: unknown'
    if [[ -e "$STATE/protection-block" ]]; then show_trip; fi
    read_selection
    model_summary
    a=$(D container inspect --format '{{.State.Running}}' "$OLLAMA") || a=unknown
    b=$(D container inspect --format '{{.State.Running}}' "$CLAW") || b=unknown
    down=0
    if D container inspect "$DOWNLOAD" >/dev/null 2>&1; then down=1; fi
    printf '\n'; say "$MAGENTA" '  AI / GAMING'
    if [[ $a == false && $b == false && $down == 0 ]]; then
      say "$RESET" '   1  Gaming mode ON  [already active]'
    else say "$GREEN" '   1  Gaming mode ON  (stop AI / free GPU memory)'; fi
    if [[ $a == true && $b == true ]]; then
      say "$RESET" '   2  AI mode ON      [already active]'
    elif ((down)); then say "$YELLOW" '   2  AI mode ON      [download/maintenance]'
    else say "$CYAN" '   2  AI mode ON      (start AI, load on demand)'; fi
    if ((down)); then say "$YELLOW" '   R  Resume last AI [download/maintenance]'
    else say "$CYAN" '   R  Resume last AI (start + preload last model)'; fi
    say "$CYAN" '   3  Model controls  (install / uninstall / load / unload)'
    menu_lines <<'MENU'

  RESOURCES
   4  Resource snapshot (one static output)
   5  Live resource monitor (q to return)

  DEVELOPMENT
   6  VS Code / Cline (start bridge + show settings)
   7  OpenCode (isolated terminal coding)
   8  OpenClaw dashboard (private token)

  ADVANCED
   9  Settings / diagnostics

  PROTECTION
   P  Protection policy (thresholds, behavior, interlock)

   0  Exit
MENU
    read -r -p 'Choose: ' choice || return 0
    case "$choice" in
      1) if [[ $a == false && $b == false && $down == 0 && ! -e $STATE/protection-block ]]; then say "$GREEN" 'Gaming mode already active.'; else bash "$SELF" gaming on || true; fi;;
      2) if [[ $a == true && $b == true ]]; then bash "$SELF" ai on || true; elif ((down)); then say "$YELLOW" 'Finish or recover the download first.'; else bash "$SELF" ai on || true; fi;;
      r|R) if ((down)); then say "$YELLOW" 'Finish or recover the download first.'; else bash "$SELF" resume || true; fi;;
      3) model_menu;;
      4) bash "$SELF" resources || true;;
      5) bash "$SELF" monitor || true;;
      6) say "$CYAN" '1 Start bridge (foreground)  2 Show Cline settings  3 Check connection  0 Back'; read -r -p 'Choose [1]: ' mode || return 0
         case "${mode:-1}" in 1) bash "$SELF" vscode || true;; 2) bash "$SELF" vscode-info;; 3) bash "$SELF" vscode-check || true;; esac;;
      7) read -r -p 'Project directory [current]: ' dir || return 0; dir=${dir:-$PWD}; read -r -p 'Mode: 1 read-only [default], 2 write: ' mode || return 0
         case "${mode:-1}" in 1) bash "$SELF" code "$dir" || true;; 2) bash "$SELF" code "$dir" --write || true;; *) echo 'Cancelled.';; esac;;
      8) bash "$SELF" dashboard || true;;
      9) advanced_menu;;
      p|P) protection_info;;
      0|q|Q) return 0;; *) say "$YELLOW" 'Invalid choice.';;
    esac
  done
}
APPROVED_TOKEN=''
if [[ ${1:-} == --approve ]]; then
  (($# >= 3)) || die 'Usage: --approve TOKEN COMMAND [args]'
  APPROVED_TOKEN=$2
  shift 2
fi
cmd=${1:-menu}
if (($#)); then shift; fi
if [[ -n $APPROVED_TOKEN ]]; then
  case "$cmd:$APPROVED_TOKEN" in
    install:DOWNLOAD|download:DOWNLOAD|remove:REMOVE|uninstall:REMOVE|budget:APPLY|benchmark:BENCHMARK|download-cleanup:CLEANUP) ;;
    *) die 'Approval token does not match the requested command.';;
  esac
fi
case "$cmd" in
  help|--help|-h) (($# == 0)) || die 'Unexpected arguments.'; usage; exit 0;;
  gpu) (($# == 0)) || die 'Unexpected arguments.'; gpu; exit 0;;
  menu) (($# == 0)) || die 'Unexpected arguments.'; [[ -t 0 ]] || die 'Use an interactive terminal or a direct command.'; init; menu; exit 0;;
  catalog) (($# == 0)) || die 'Unexpected arguments.'; catalog; exit 0;;
  code|cpu|gaming|ai|budget|memory|cache|download|install|select|remove|uninstall|load|context) ;;
  status|resources|snapshot|monitor|start|stop|resume|unload|models|chat|cpu-reset|dashboard|logs|quick|test|vscode|vscode-check|vscode-info|benchmark|download-cleanup|protection|protection-info|upgrade|context-default) (($# == 0)) || die 'Unexpected arguments.';;
  *) usage >&2; exit 2;;
esac
init
case "$cmd" in
  start|stop|resume|gaming|ai|download|install|select|remove|uninstall|budget|memory|cache|load|unload|benchmark|download-cleanup|cpu|cpu-reset|models|quick|test|code|dashboard|upgrade|context|context-default)
    command -v flock >/dev/null || die 'flock is required for safe concurrent operations.'
    exec 9<"$STATE"
    flock -w 1 9 || die 'Another manager operation is in progress. To cancel a model load, press Ctrl+C in its terminal; then retry. Monitoring is still available.';;
esac
case "$cmd" in
  cache) (($# <= 1)) || die 'Usage: cache [f16|q8_0|q4_0]'; protection cache "$@";;
  memory) configure_memory "$@";;
  context) configure_context "$@";; context-default) apply_context_default;;
  status) status;; protection) protection_status;; protection-info) protection_info;; upgrade) upgrade_protection;; resources|snapshot) resources;; monitor) monitor;; start) protection ack && with_service_restore --commit start_stack;; stop) stop_stack;; resume) resume_ai;;
  gaming) case "${1:-status}" in on) (($# == 1)) || die 'Usage: gaming [on|off]'; stop_stack;; off) (($# == 1)) || die 'Usage: gaming [on|off]'; protection ack && with_service_restore --commit start_stack;; status) (($# <= 1)) || die 'Usage: gaming [on|off]'; gaming_status;; *) die 'Usage: gaming [on|off]';; esac;;
  ai) case "${1:-status}" in on) (($# == 1)) || die 'Usage: ai [on|status]'; protection ack && with_service_restore --commit start_stack;; status) (($# <= 1)) || die 'Usage: ai [on|status]'; gaming_status;; *) die 'Usage: ai [on|status]';; esac;;
  vscode) vscode_bridge;; vscode-check) vscode_check;; vscode-info) vscode_info;;
  load) (($# <= 1)) || die 'Usage: load [MODEL]';
        if (($#)); then model_spec "$1" >/dev/null || die 'Model not in catalog.'; MODEL=$1; fi
        run_load;;
  unload) stop_stack;;
  download|install) (($# == 1)) || die 'Usage: download MODEL'; with_service_restore download_model "$1";;
  select) (($# == 1)) || die 'Usage: select MODEL'; with_service_restore select_model "$1";;
  remove|uninstall) (($# == 1)) || die 'Usage: remove MODEL'; with_service_restore remove_model "$1";;
  benchmark) with_service_restore benchmark;;
  budget) (($# <= 2)) || die 'Usage: budget [auto|GiB [RESERVE_GiB]]'; if (($#)); then with_service_restore budget "${1:-}" "${2:-}"; else budget "" ""; fi;;
  download-cleanup) cleanup_download;;
  models) with_service_restore list_models;;
  chat) protection require-active || exit 1; need_running "$OLLAMA"; [[ -t 0 && -t 1 ]] || die 'Interactive terminal required.'; resident=$(D exec "$OLLAMA" ollama ps) || die 'Cannot query loaded models.'; target=$(awk 'NR==2{print $1}' <<< "$resident"); [[ -n $target ]] || die 'Load a model first.'; verify_model "$OLLAMA" "$target"; D exec -it "$OLLAMA" ollama run "$target";;
  code) if [[ -t 0 ]]; then configure_context || exit 1; fi; apply_context_default || exit 1; protection ack || exit 1; with_service_restore --commit start_stack; if (($# == 0)); then helper --code "$PWD"; elif [[ $# == 1 && $1 == --write ]]; then helper --code "$PWD" --write; elif [[ $# == 1 && $1 != --* ]]; then helper --code "$1"; elif [[ $# == 2 && $1 != --* && $2 == --write ]]; then helper --code "$1" --write; else die 'Usage: code [DIR] [--write]'; fi;;
  cpu) if (($# == 0)); then D inspect --format '{{.HostConfig.NanoCpus}}' "$OLLAMA" | awk '{printf "Ollama CPU limit: %.2f logical CPUs\n",$1/1000000000}'; elif (($# == 1)); then set_cpu "$1"; else die 'Usage: cpu [1-10]'; fi;;
  cpu-reset) set_cpu "$DEFAULT_CPUS";;
  dashboard) protection ack || exit 1; with_service_restore --commit start_stack; helper --dashboard;;
  logs) helper --logs;;
  quick|test) with_service_restore run_check "$cmd";;
esac
