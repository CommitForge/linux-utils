# Firmware package update

Preview an update for an already installed `linux-firmware` or
`firmware-amd-graphics` package on an APT/dpkg system. Requires Bash and Python 3.
No root is needed for preview. Unsupported distributions use their own updater.

```bash
bash hardware_amdgpu_firmware_update.sh
bash hardware_amdgpu_firmware_update.sh --package firmware-amd-graphics --json
```

The plan reports installed/candidate versions, package holds and an APT simulation.
It uses local package indexes; their freshness is unknown. Refresh those indexes
through your distribution's normal procedure, then review a new plan. A simulation
does not reserve disk space, prove hardware compatibility or guarantee rollback.
`current_or_newer` means the installed version is at least the candidate, including
a package pinned to an older version; the helper does not downgrade it.

To apply, use an interactive terminal and the exact package/candidate from the
reviewed plan:

```bash
sudo bash hardware_amdgpu_firmware_update.sh --apply \
  --package firmware-amd-graphics --expected-version 20250410-2
```

The version above is an example, not a recommended or current version. A changed
candidate or held/current package refuses activation. APT handles package locking,
authentication, capacity checks and package hooks. The command disallows removals,
does not assume yes, and retains APT's interactive behavior. Package hooks can
refresh initramfs and installation can fail partway through; use the distribution's
package recovery procedure. Reboot after a successful update when appropriate.
There is no automatic backup/rollback or guarantee that older packages remain
available. Review dependencies and ensure recovery access before applying remotely.

Exit codes: `0` valid plan/current/held, `2` invalid arguments or unavailable/failed
checks. With `--apply`, APT's exit status becomes the helper's status. `--json` is
preview-only, schema version 1. Runtime plans can disclose installed software
versions; keep their storage private. The dashboard must not run this as a root
web service; privileged activation requires its own narrowly scoped helper.

This replaces the previous no-argument root operation that cloned upstream and
copied raw firmware files. It performs no raw firmware writes, driver installation,
repository edits, automatic index refresh or reboot. Existing scripts invoking the
old interface must be updated explicitly. Old implementation: Git commit `5ad646b`.

Reference: [APT command and version-selection documentation](https://manpages.debian.org/trixie/apt/apt-get.8.en.html).
