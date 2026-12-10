# RAM filesystem helper

Preview a dedicated volatile tmpfs mount. Python 3, `findmnt` and the normal Linux `mount` / `umount` tools are required. No package is installed and `/etc/fstab` is never changed.

```bash
mkdir "$HOME/ram-work"
bash memory_ramdisk_mount.sh create "$HOME/ram-work" 2G
sudo bash memory_ramdisk_mount.sh create "$HOME/ram-work" 2G --apply
bash memory_ramdisk_mount.sh remove "$HOME/ram-work"
sudo bash memory_ramdisk_mount.sh remove "$HOME/ram-work" --apply
```

The path must be explicit, absolute, existing and empty for creation. Symlink paths, overlapping mounts and top-level system directories are rejected. Size uses positive whole M/G units and cannot exceed half of currently available RAM. Applied mounts use mode 0700 with `nosuid,nodev,noexec`; ownership retains the selected directory owner/group. This is separate from the AI workspace helper, which manages its own restricted Docker RAM volume and explicit Finish and sync.

`--apply` requires root and rechecks the planned action; the dashboard must not run itself as root or bypass this step. Unmounting is allowed only for a tmpfs with this helper's source marker, without force or lazy unmount. Mount source names are identification, not cryptographic proof of ownership. Do not edit the mount directory concurrently. Copy needed files out first: unmounting, reboot or power loss discards RAM data.
