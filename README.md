# LinuxUtils

Development software, licensed under [GPLv3](LICENSE). Provided AS IS, without
warranty; use at your own risk. See [third-party notices](THIRD-PARTY-NOTICES.md).

Collection of Linux utility scripts. Each script has its own folder with a runnable `.sh` file and a dedicated `README.md`.

## Interface and safety

Each script remains independently usable. A separate authenticated dashboard framework is under development; no web server is required for these tools. Archived GUI files have been removed; restore information is in [REMOVED.md](REMOVED.md).

The IP collector previews by default and requires `--apply` to save. Its previous automatic firewall parsing has been replaced with explicit reviewed IP/CIDR lists. See its README before upgrading a scheduled command. Other scripts retain their existing interfaces unless their own README says otherwise.

## Script Layout

```text
scripts/
├── ai/local-agent/
├── ai/piper/
├── ai/webui/
├── organize/multimedia/organize_photos_by_date/
├── server/hardware/hardware_amdgpu_firmware_update/
├── server/hardware/hardware_cpu_find_best_core/
├── server/security/security_ips_collect_suspicious/
├── system/filesystem/files_cat_by_round/
├── system/filesystem/files_compare_meaningful_diff/
└── system/memory/memory_ramdisk_mount/
```

Groups and action order are described in [Shared action groups](docs/ACTION-GROUPS.md).
The machine-readable catalog is `scripts/dashboard-actions.json`; keep it aligned
with native command help when adding capabilities. It contains display metadata,
not executable commands or permission grants.

## Script Index

- `ai/webui`
  - Portable Open WebUI Compose, private `.env`, shared restricted inference relay
  - Start/stop/status and setup: [WebUI tools](scripts/ai/webui/README.md)

- `ai/piper`
  - Free local female-voice speech service in Docker, CPU only, MP3/WAV output
  - Install/start/stop/status/speak: [Piper tools](scripts/ai/piper/README.md)
  - Optional standalone service; dashboard controls are not yet registered

- `ai/local-agent`
  - Install, manage, restrict and monitor local AI; Open WebUI adapter
  - Docs: [local AI tools](scripts/ai/local-agent/README.md)

- `organize/multimedia/discover_unsynced_photos`
  - Script: `discover_unsynced_photos.py` (read-only candidates; no synchronization)
  - Docs: `scripts/organize/multimedia/discover_unsynced_photos/README.md`
- `organize/multimedia/organize_photos_by_date`
  - Script: `organize_photos_by_date.sh`
  - Docs: `scripts/organize/multimedia/organize_photos_by_date/README.md`
- `server/hardware/hardware_amdgpu_firmware_update`
  - Script: `hardware_amdgpu_firmware_update.sh`
  - Docs: `scripts/server/hardware/hardware_amdgpu_firmware_update/README.md`
- `server/hardware/hardware_cpu_find_best_core`
  - Script: `hardware_cpu_find_best_core.sh`
  - Docs: `scripts/server/hardware/hardware_cpu_find_best_core/README.md`
- `server/security/security_ips_collect_suspicious`
  - Script: `security_ips_collect_suspicious.sh`
  - Docs: `scripts/server/security/security_ips_collect_suspicious/README.md`
- `system/filesystem/files_cat_by_round`
  - Script: `files_cat_by_round.sh`
  - Docs: `scripts/system/filesystem/files_cat_by_round/README.md`
- `system/filesystem/files_compare_meaningful_diff`
  - Script: `files_compare_meaningful_diff.sh`
  - Docs: `scripts/system/filesystem/files_compare_meaningful_diff/README.md`
- `system/memory/memory_ramdisk_mount`
  - Script: `memory_ramdisk_mount.sh`
  - Docs: `scripts/system/memory/memory_ramdisk_mount/README.md`

## Notes

- Review each script README before running in production.
- Some scripts require root privileges and/or system-specific tools.

## Offline regression checks

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

These use synthetic temporary files; no firewall, network, firmware, mount or driver operations are performed. The firmware updater now previews distribution package updates and requires an explicit reviewed candidate for interactive installation. The photo organizer now previews by default and requires explicit source/target paths and `--apply` for verified non-overwriting copies. The RAM mount helper now requires an explicit path and previews by default; privileged apply remains a terminal action. CPU tuning suggestions remain observations and conservative starting guidance, not hardware-specific safe-voltage guarantees.

Keep private settings, actual logs, photo indexes, model/session data and generated reports outside this repository. Ignoring files does not remove tracked secrets or Git history; review the staged content and history before publishing.

## Photo discovery

The read-only [photo discovery utility](scripts/organize/multimedia/discover_unsynced_photos/README.md)
finds heuristic candidates and optionally compares observed SHA-256 contents.
It does not synchronize files or prove current archive absence. Output is private
and on demand; no real photos are included in source or regression fixtures.

## Publication review

AI deployment tools are maintained here; the optional Java/React dashboard is a separate repository. See the [entrypoint manifest](scripts/ai/local-agent/manifest.json) and [launcher documentation](scripts/ai/local-agent/README.md). Portable Compose templates are maintained here. Private `.env` files, runtime data, recovery archives and model/session data remain outside this checkout.

Run `python3 scripts/development/publication_check.py` before publishing. This scans tracked and unignored candidate files without printing matched private values. It cannot certify Git history or detect every secret; review the final diff and existing history separately. No push or history rewrite is performed by this tool.

For the exact branch you intend to publish, also run `python3 scripts/development/publication_check.py --history-ref BRANCH`. Fixing a current file does not remove older copies. A clean public branch/export must exclude any private historical blobs; retain private history separately and never use `git push --all` for that repository.
