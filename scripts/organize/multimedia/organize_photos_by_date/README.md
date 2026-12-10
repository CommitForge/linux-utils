# Photo organizer

Copy photos into `YYYY/MM/DD` folders using EXIF `DateTimeOriginal`. The source is never removed or edited. Python 3 and `exiftool` are required; no package is installed automatically.

```bash
bash organize_photos_by_date.sh --source "$HOME/Pictures/inbox" --target "$HOME/Pictures/archive"
bash organize_photos_by_date.sh --source "$HOME/Pictures/inbox" --target "$HOME/Pictures/archive" --apply
```

Preview is the default. Both directories must already exist and must not overlap or contain symlinks in their directory paths. No private path is stored in the checkout. Use `--extensions nef,jpeg,jpg,png` to choose formats and `--json` for structured output. `--max-files` caps total scanned entries across source and archive (default 100,000, at most 1,000,000), and aborts before copying if exceeded.

SHA-256 detects duplicate content in the archive and within this run. Missing dates fall back to a file with the same stem in the same source folder; photos without dates are skipped. Existing files are never overwritten: conflicting names get a numeric suffix. Applied copies are rehashed while writing and removed if verification fails. New directories and files are private to the current user. Symlink files and directories are skipped.

Archive contents are read for hashing, including files with other extensions. Runtime output contains the paths you selected; keep reports outside the repository. This is a local organization tool, not a transactional backup system: interruption can leave an incomplete new file, so review after a crash. Do not edit the source or archive concurrently.
