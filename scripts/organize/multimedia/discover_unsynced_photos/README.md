# Discover forgotten camera photos

Read-only, bounded searches of explicit directories. Uses filename patterns,
extensions and file-size ranges learned from a sample of an explicit archive.
Requires Linux and Python 3.10+. No network, root, EXIF utility or extra Python
packages. It never copies, moves, deletes or automatically synchronizes photos.

```sh
python3 discover_unsynced_photos.py \
  --library /path/to/archive --search /path/to/search \
  --out-dir /path/to/private-parent/photo-reports \
  --hash-archive --verify-content
```

Repeat `--search` for multiple roots. The output parent must exist; inputs and
reports must have separate, non-overlapping scopes. Paths containing symlink
components are rejected. A new report directory is created privately (0700).
An existing output directory must already be owned by this user with mode 0700;
it is never chmod-ed. Reusing it replaces its report files atomically (0600).
Choose a fresh output directory to keep earlier reports. Do not run as root.

Without hashing, results are heuristics, not proof of camera origin or missing
photos. `--hash-archive --verify-content` compares SHA-256 observations:

- `matches_observed_archive_content`: stable bytes matched a file observed in the
  archive, even if renamed. The report includes the observed archive path/hash.
- `not_found_in_observed_index`: no matching digest in a fully read sequential
  index. **This does not prove a photo is unsynced or currently absent.**
- `candidate_likely` / `low_confidence`: heuristic/unverified content evidence.

A live filesystem is not a transactional snapshot. Mutations can occur after
checks. Partial/unreadable/changed/empty archive files prevent absence claims.
RAW/JPEG files with matching stems remain separate; stem matches are hints only.
Default formats include JPEG, PNG, TIFF, HEIC and common RAW extensions. Renamed
files with other extensions require an explicit `--ext` filter. Contents are not
parsed to identify camera models. EXIF, persistent cache and symlink-following
prototype options are intentionally unsupported and rejected.

Useful controls: `--ext jpg,jpeg,nef`, `--name-glob 'IMG_*'`, `--min-bytes`,
`--max-bytes`, `--same-fs`, `--max-files`, `--max-archive-files`, `--max-hash-files`,
`--time-budget`, `--profile-max-files`, `--max-report`, `--cancel-file`. Defaults:
100,000 files/directories per scope, 2,000 profile samples, 1,000 report rows and
300 seconds. File/directory caps are 1..1,000,000; hash cap 0 means no additional
cap within the bounded scan. Cancellation/deadline checks are cooperative between
entries/hash chunks. Changing mounts or hostile administrators are outside the
scope of filesystem race protection. Use stable, trusted mount configuration.

`manifest.json` schema version 1 and `report.txt` are private runtime output.
`--json-stdout` emits the same JSON; otherwise stdout uses key=value summaries
with JSON-encoded paths. Progress/errors use stderr. Exit: 0 complete requested
coverage, 1 bad arguments/paths, 2 failed scan/report, 3 partial coverage/hash work,
4 cancel file, 130 interrupt. A failed/interrupted run can leave earlier private
reports; do not treat them as the new result. Check exit status and generated time.

`--redact` tokenizes paths and learned filename patterns, tokenizes matching
paths and removes hashes and reduces the timestamp to a year. Reports still contain counts, sizes and
scores: review before sharing. Keep generated output outside this checkout, or
inside an ignored private `.local/` directory. Never commit actual photo indexes,
EXIF, reports or personal filenames. Fixtures are synthetic; no real photos were
scanned during development. Reports are for manual review before using the
separate organizer; discovery cannot authorize synchronization.
