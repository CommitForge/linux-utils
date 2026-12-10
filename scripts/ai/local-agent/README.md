# Local AI tools

These tools belong to LinuxUtils. The optional Java/React dashboard is a separate repository and invokes these entrypoints; it does not contain another installer implementation. All files in this directory must remain together. Keep your project, model data, sessions, credentials and generated reports outside the checkout.

## Install and restrict

Prerequisites: Linux x86_64, Bash, Python 3, a local Docker Engine 28+ accessible as an ordinary user, and the compatible driver for a GPU backend. The installer does not install drivers or Docker, use sudo, or modify other installations.

```bash
bash install-agent.sh                         # interactive model, context, clients, backend
bash install-agent.sh --backend amd           # ROCm / compatible existing kernel driver
bash install-agent.sh --backend nvidia        # NVIDIA driver + Container Toolkit required
bash install-agent.sh --backend cpu           # no GPU devices; slower inference
python3 agent_hardware.py detect              # local capability evidence, no changes
bash restrict-agent.sh configure              # choose one project and permissions
bash restrict-agent.sh open "$HOME/Projects/example" --write --ram 2
bash restrict-agent.sh finish                 # explicit Finish and sync only
```

NVIDIA mode verifies `nvidia-smi` and Docker's NVIDIA runtime before installation. GPU compatibility depends on driver, architecture and the selected Ollama image; detection is not a successful inference benchmark. GPU modes require readable whole-system dedicated VRAM counters; loss of counters stops protected AI use. AMD guard requires at least 8 GiB reported dedicated VRAM. CPU mode retains RAM/cgroup guards and has no GPU access. Both backends keep GPU devices out of editing containers. Run `test-agent.sh` after installation; a real inference test is necessary before trusting compatibility.

The wizard asks before creating the workspace and separately requires `WRITE` for modification. Read/write bind mode changes real source files immediately. Optional RAM mode defaults to 2 GiB and syncs back only on Finish; it is volatile until then. Stop or finish existing tasks before changing model, cache, context or containers. Normal host VS Code/Cline stays separate; editor IPC and Docker-group membership are not hardened hostile-user security boundaries.

## Shared settings and lifecycle

```bash
bash manage-agent.sh status
bash manage-agent.sh models
bash manage-agent.sh context                   # supported sizes or explicit model limit
bash manage-agent.sh memory                    # free-VRAM target / sustained / critical
bash manage-agent.sh cache                     # f16, q8_0, q4_0
bash manage-agent.sh cpu                       # CPU cap
bash manage-agent.sh budget                    # container RAM cap / host RAM reserve
bash restrict-agent.sh stop
bash manage-agent.sh gaming on
bash manage-agent.sh cache q4_0                # only while stopped
bash manage-agent.sh upgrade                   # retains models, resource caps, isolation
bash manage-agent.sh context-default
bash manage-agent.sh resume
bash restrict-agent.sh context --saved
bash restrict-agent.sh reconnect
```

Use the interactive Advanced menu to change settings safely. Available model tags and image versions are catalog entries, not a claim that the latest release has been tested. Unknown model maximums require an explicit choice; large contexts can exceed available RAM/VRAM. KV precision and weight quantization are independent. GPU thresholds and allocator reserves are shared and configurable; conservative defaults are not tied to a particular GPU model.

The historical `mint-local-ai-*` names and private state under `$HOME/.local/share` are retained for existing installations; they contain no fixed username or personal disk path. Do not copy private runtime state into Git. `uninstall-agent.sh` is destructive to this installation's model volumes and asks for confirmation; backups and source files remain your responsibility. It validates resource ownership before removal.

## Dashboard entrypoints and discovery

`manifest.json` identifies the entrypoints and interactive actions. Clone the dashboard and LinuxUtils as siblings, or set explicit per-script properties. The dashboard lists each candidate location and selected file. It must not search arbitrary executable files or run commands from untrusted manifests. Paths in local properties must stay outside both repositories.

`agent-monitor.py` is the dashboard's read-only metric interface. Tokens/s and prompt rates are observations of measured inference timings, not CPU utilization or invented estimates. Unavailable readings must retain their reason and timestamp. `agent-operations.py check-update ollama` (also `openclaw` / `opencode`) compares the configured image tag with registry evidence for the local platform. `agent-operations.py latest-release ollama` (also `openclaw` / `opencode`) checks the fixed upstream GitHub stable-release API and reports the available release, source URL, publication/check times and semantic version comparison when possible. Neither check downloads images or activates an unreviewed upgrade; image compatibility and activation support remain explicitly false until a reviewed migration exists. Registry/upstream failures are reported as unavailable, never as up to date.

`webui-api.py --compose-file /path/to/compose.yml status` supports `start`, `stop`, `check-update`, and `update` for an existing trusted Open WebUI Compose service. The portable deployment now lives in `../webui/compose.yml`; configure that path individually in private dashboard properties. Its private `.env` and persistent data remain in `/opt/open-webui` by default, overridable with `--state-dir`. See [WebUI setup](../webui/README.md). Update checks storage/RAM and pulls before replacing only the selected service, refusing a registry tag race. A fixed minimum free-space check is not proof that an unknown image download fits. Review volume compatibility and keep a backup before updating.

## Offline verification

```bash
# From the LinuxUtils repository root:
python3 -m unittest discover -s tests -p 'test_*.py'
python3 scripts/development/publication_check.py
```

Tests use mocks and temporary fixtures. `test-agent.sh` is explicitly separate: it accesses the installed containers and may load a real model. Never publish output from real sessions, logs, project scans, diagnostic bundles or photo reports without reviewing it for private content. The repository-level publication check scans tracked and staged source for common private-path/credential patterns; it is a guardrail, not proof that every possible secret is absent. Existing Git history needs its own review before publication.

## Headless workspace API

An authenticated application may pass `--approve WORKSPACE open /path/to/project`
with explicit `--write` and/or `--ram 2` options only after a reviewed execution
plan. This approval is bound to this command and its explicit arguments; an
environment variable cannot grant it. It bypasses only the corresponding WRITE
prompt. All native scans, ownership, isolation, memory and context checks remain.
The containers start without opening a desktop editor. Ordinary interactive
commands retain their prompts; mismatched existing resources are never replaced.
Use `finish --expect-source /path/to/project` to bind a GUI sync to the reviewed
original project. The source must still match under the RAM session lock before
any clients are stopped or edits synced. `finish` without this optional argument
remains the explicit native command for a local operator.


## Dashboard action layout

The shared [action catalog](../../dashboard-actions.json) groups these commands as
AI (Status, Models, Resources, Services & setup, Updates), Workspace, and WebUI.
See [maintenance rules](../../../docs/ACTION-GROUPS.md). Native command validation
and consent remain authoritative; metadata changes cannot authorize execution.

## Canonical location

Run these scripts directly from this LinuxUtils checkout. Obsolete installer-folder wrappers and historical source copies are retired; private model, editor, workspace and protection state stays in its existing user-data directories. No migration of AI model weights or task history is needed. The inference gateway is maintained once in `inference-relay.js`; workspace launchers and the WebUI image consume that same source.
