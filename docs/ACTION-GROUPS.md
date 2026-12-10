# Shared action groups

`scripts/dashboard-actions.json` owns display groups, sections, action order and
portable suggested values for dashboard adapters. Script paths and standalone
interfaces stay in their existing folders and READMEs. The seven domains are:

| Group | Native sources |
| --- | --- |
| AI | `scripts/ai/local-agent`: Status, Models, Resources, Services & setup, Updates |
| Workspace | `scripts/ai/local-agent/restrict-agent.sh`: Open a project, Current workspace, Setup & context |
| WebUI | `scripts/ai/local-agent/webui-api.py` |
| System | `scripts/server/hardware`, `scripts/system/memory` |
| Files | `scripts/system/filesystem` |
| Photos | `scripts/organize/multimedia` |
| Security | `scripts/server/security` |

Keep five to nine top-level groups where practical and at most nine sections or
actions per section. Split a growing section by user purpose rather than adding
another unrelated top-level group. Small domains need fewer actions; do not add
filler. A script may supply multiple capabilities, so its actions can have distinct
sections without copying its implementation.

When adding an action, update the native command/help and tests, its typed adapter,
then its unique operation ID in this JSON file. New optional hints go in
`suggestions`, keyed by parameter name. Do not put actual machine paths, model
selections, hardware identities, credentials or other local values in this file.
Current values and the user's last-used inputs belong to runtime/browser state.

This file is presentation metadata. It cannot grant permissions, supply executable
paths/arguments, change read-only classifications or bypass native confirmation.
The dashboard validates commands independently. Unsupported or privileged native
interfaces remain terminal-only. Changes still require an explicit reviewed plan;
read-only commands can obtain and execute that same server plan in one user click.
