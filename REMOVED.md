# Removed legacy files

| Path | Previous purpose | Restore source |
| --- | --- | --- |
| `obsolete/gui_launcher.py` | Archived unauthenticated Python web launcher; its script root no longer matched the archived location. Superseded by the separately developed authenticated dashboard. | `b9af250` |
| `obsolete/run_gui.sh` | Wrapper for that archived launcher. | `b9af250` |

Restore locally with `git restore --source=b9af250 -- <path>`. Neither file is required by the operational scripts. The new dashboard is still under development.

## AI source consolidation

The obsolete standalone installer launchers, nested historical source copies and source ZIP are retired after a private recovery checkpoint. LinuxUtils `scripts/ai/local-agent/` is the canonical implementation. Personal documents and private runtime data are excluded from this repository. Open WebUI Compose moved to `scripts/ai/webui/compose.yml`; the shared gateway moved to `scripts/ai/local-agent/inference-relay.js`. The former runtime directory retains only private `.env`, database/uploads and backups. No model weights, editor task history or WebUI accounts are removed. Restore source from the consolidation commit or the private operator checkpoint; do not publish private checkpoint history.
