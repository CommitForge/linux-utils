#!/usr/bin/env python3
"""Read-only camera-photo discovery using filename/extension/size heuristics and optional SHA-256.
Sequential observations are not a live archive snapshot or proof of camera origin/unsynced status.
Only explicit inputs are scanned. Reports are private; no photos are copied, moved or deleted.
"""

import argparse
import errno
import fnmatch
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import time
from collections import Counter
from dataclasses import dataclass, field

TOOL = "discover_unsynced_photos"
VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_FATAL = 2
EXIT_INCOMPLETE = 3
EXIT_CANCEL = 4

# Pseudo / virtual filesystems: refused as search roots, never descended.
PSEUDO_PREFIXES = ("/proc", "/sys", "/dev", "/run")

# Generic image extensions (heuristic aid only; narrow with --ext).
IMAGE_EXTS = frozenset({
    "jpg", "jpeg", "png", "tif", "tiff", "webp", "heic", "heif", "gif", "bmp",
    "nef", "raw", "orf", "arw", "cr2", "cr3", "rw2", "dng", "raf",
})

# Generic camera-like name prefixes (deliberately small, documented heuristic).
CAMERA_PREFIXES = ("img", "dsc", "imag", "photo", "pic", "p1")

# Heuristic threshold; it does not establish camera origin.
CANDIDATE_THRESHOLD = 2.0
HASH_CHUNK = 1 << 20


class TimeBudgetExceeded(Exception):
    pass


@dataclass
class FileRec:
    path: str
    size: int
    ext: str
    stem: str
    score: float = 0.0
    evidence: list = field(default_factory=list)
    flags: list = field(default_factory=list)
    hint: list = field(default_factory=list)
    verdict: str = "unclassified"
    hash256: str | None = None
    exif_date: str | None = None


def eprint(*args):
    print(*args, file=sys.stderr)


def is_pseudo(p):
    p = p.rstrip("/") or "/"
    return any(p == x or p.startswith(x + "/") for x in PSEUDO_PREFIXES)


def strictly_inside(child, parent):
    if child == parent:
        return False
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:
        return False


def percentile(sorted_vals, q):
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


class ScanCancelled(Exception):
    pass


def _open_directory(path, create=False):
    """Pin every directory component, refusing symlinks; create only private dirs."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in os.path.abspath(path).split(os.sep)[1:]:
            if not part:
                continue
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, mode=0o700, dir_fd=fd)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as error:
                raise ValueError("Directory path contains a symlink or invalid component") from error
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _matches_filters(path, meta, args):
    ext = split_name(path)[1]
    extensions = {value.strip().lower().lstrip(".") for value in args.ext.split(",")} if args.ext else IMAGE_EXTS
    return (ext in extensions and meta.st_size >= args.min_bytes
            and (not args.max_bytes or meta.st_size <= args.max_bytes)
            and (not args.name_glob or fnmatch.fnmatch(os.path.basename(path), args.name_glob)))

def hash_verified(path, deadline, cancel_file=None):
    """SHA-256 with no-follow FD, identity validation, and nonblocking open.

    Returns (hash_or_None, error_or_None). Errors: 'stat-failed',
    'unreadable', 'changed-during-hash', 'not-regular', 'is-link',
    'path-vanished'. Raises TimeBudgetExceeded on budget exhaustion.

    Safety guarantees:
    - Uses O_NOFOLLOW to prevent symlink races
    - Uses O_NONBLOCK to prevent blocking on FIFOs
    - Compares inode/dev/size/mtime_ns/ctime_ns across the pre-read FD
      stat, the post-read FD stat and a final no-follow stat of the path
    - A vanished/inaccessible path is reported as unverified, never as a
      silent pass: old FD evidence is not current-path verification
    - Rejects non-regular files (FIFOs, sockets, devices)
    """
    try:
        # Open with no-follow and nonblock to prevent symlink and FIFO races.
        parent = _open_directory(os.path.dirname(os.path.abspath(path)))
        try:
            pinned = os.open(os.path.basename(path), os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        finally:
            os.close(parent)
        try:
            mode = os.fstat(pinned).st_mode
            if not stat.S_ISREG(mode):
                return None, "is-link" if stat.S_ISLNK(mode) else "not-regular"
            fd = os.open("/proc/self/fd/" + str(pinned), os.O_RDONLY | os.O_NONBLOCK)
        finally:
            os.close(pinned)
    except PermissionError:
        return None, "unreadable"
    except ValueError:
        return None, "stat-failed"
    except OSError as e:
        # ELOOP = too many symlinks, ENXIO = no device on FIFO, etc.
        if e.errno in (errno.ELOOP, errno.ENXIO, errno.ENOENT):
            return None, "is-link" if e.errno == errno.ELOOP else "stat-failed"
        return None, "stat-failed"

    try:
        # Get initial descriptor identity and validate it is a regular file.
        pre_fd_stat = os.fstat(fd)
        if not stat.S_ISREG(pre_fd_stat.st_mode):
            return None, "not-regular"

        # Hash with deadline checks.
        h = hashlib.sha256()
        while True:
            if cancel_file and os.path.lexists(cancel_file):
                raise ScanCancelled()
            if time.monotonic() > deadline:
                raise TimeBudgetExceeded()
            b = os.read(fd, HASH_CHUNK)
            if not b:
                break
            h.update(b)

        # Post-read validation: descriptor must still describe the same file.
        post_fd_stat = os.fstat(fd)
        pre_ident = (pre_fd_stat.st_ino, pre_fd_stat.st_dev, pre_fd_stat.st_size,
                     pre_fd_stat.st_mtime_ns, pre_fd_stat.st_ctime_ns)
        post_ident = (post_fd_stat.st_ino, post_fd_stat.st_dev, post_fd_stat.st_size,
                      post_fd_stat.st_mtime_ns, post_fd_stat.st_ctime_ns)
        if pre_ident != post_ident:
            return None, "changed-during-hash"

        # Final path revalidation: the path must still resolve to the very
        # file we hashed, with identical inode/dev/size/mtime_ns/ctime_ns.
        # A vanished or replaced path is NOT verified; old FD evidence must
        # never be silently trusted as current-path verification.
        try:
            path_stat = os.stat(path, follow_symlinks=False)
        except OSError:
            return None, "path-vanished"
        path_ident = (path_stat.st_ino, path_stat.st_dev, path_stat.st_size,
                      path_stat.st_mtime_ns, path_stat.st_ctime_ns)
        if path_ident != pre_ident:
            return None, "changed-during-hash"

        return h.hexdigest(), None

    finally:
        os.close(fd)


def new_ctx(args):
    return {
        "t0": time.monotonic(),
        "files_seen": 0,
        "hashed": 0,
        "errors": 0,
        "skipped_symlinks": 0,
        "skipped_nonregular": 0,
        "skipped_pseudo": 0,
        "skipped_fs": 0,
        "count_limited": False,
        "time_limited": False,
        "stop": False,
        "cancelled": False,
        "same_fs": args.same_fs,
        "cancel_file": args.cancel_file,
        "progress_every": max(1, args.progress_every),
    }


def emit_progress(ctx):
    eprint(
        f"progress: files_seen={ctx['files_seen']} hashed={ctx['hashed']} "
        f"errors={ctx['errors']} elapsed={time.monotonic() - ctx['t0']:.1f}s"
    )


def walk_files(root, ctx, deadline, limit):
    """Stream directory entries; retain at most the explicit file/directory budgets."""
    out, stack, seen = [], [root], set()
    root_dev = os.stat(root, follow_symlinks=False).st_dev
    while stack and not ctx["stop"]:
        if ctx["cancel_file"] and os.path.lexists(ctx["cancel_file"]):
            ctx["cancelled"] = ctx["stop"] = True
            break
        if time.monotonic() > deadline:
            ctx["time_limited"] = ctx["stop"] = True
            break
        directory = stack.pop()
        parent = None
        try:
            parent = _open_directory(directory)
            before = os.fstat(parent)
            identity = (before.st_dev, before.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            ctx.setdefault("directory_ids", set()).add(identity)
            if len(seen) > limit:
                ctx["count_limited"] = ctx["stop"] = True
                break
            with os.scandir(parent) as entries:
                for entry in entries:
                    if ctx["cancel_file"] and os.path.lexists(ctx["cancel_file"]):
                        ctx["cancelled"] = ctx["stop"] = True
                        break
                    if time.monotonic() > deadline:
                        ctx["time_limited"] = ctx["stop"] = True
                        break
                    path = os.path.join(directory, entry.name)
                    meta = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(meta.st_mode):
                        ctx["skipped_symlinks"] += 1
                    elif stat.S_ISDIR(meta.st_mode):
                        if is_pseudo(path):
                            ctx["skipped_pseudo"] += 1
                        elif ctx["same_fs"] and meta.st_dev != root_dev:
                            ctx["skipped_fs"] += 1
                        elif len(stack) + len(seen) >= limit:
                            ctx["count_limited"] = ctx["stop"] = True
                            break
                        else:
                            stack.append(path)
                    elif stat.S_ISREG(meta.st_mode):
                        if len(out) >= limit:
                            ctx["count_limited"] = ctx["stop"] = True
                            break
                        out.append((path, meta))
                        ctx["files_seen"] += 1
                        if ctx["files_seen"] % ctx["progress_every"] == 0:
                            emit_progress(ctx)
                    else:
                        ctx["skipped_nonregular"] += 1
            after = os.fstat(parent)
            if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                ctx["errors"] += 1
        except (OSError, ValueError):
            ctx["errors"] += 1
        finally:
            if parent is not None:
                os.close(parent)
    return out


def split_name(path):
    base = os.path.basename(path)
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    return stem, ext.lower()


def learn_profile(files, cap):
    """Bounded sample of the library: extensions, sizes, stem patterns."""
    sample = files[:cap] if cap and cap > 0 else files
    exts = Counter()
    sizes = []
    pats = Counter()
    for p, st in sample:
        stem, ext = split_name(p)
        if ext:
            exts[ext] += 1
        if st.st_size > 0:
            sizes.append(st.st_size)
        if re.search(r"\d", stem):
            pats[re.sub(r"\d+", "N", stem)] += 1
    sizes.sort()
    profile = {
        "sampled_files": len(sample),
        "truncated_sample": len(files) > len(sample),
        "extensions": dict(exts.most_common(20)),
        "size_bytes": {
            "min": sizes[0] if sizes else None,
            "max": sizes[-1] if sizes else None,
            "median": int(percentile(sizes, 0.5)) if sizes else None,
            "p5": int(percentile(sizes, 0.05)) if sizes else None,
            "p95": int(percentile(sizes, 0.95)) if sizes else None,
        },
        "top_stem_patterns": [
            {"pattern": p, "count": c} for p, c in pats.most_common(10) if c >= 2
        ],
        "exif_date": None,
    }
    learned_pats = {p for p, c in pats.items() if c >= 2}
    return profile, learned_pats


def build_archive_index(lib_files, args, ctx, deadline, cache, lib_incomplete):
    idx = {"status": "not_hashed", "files_listed": len(lib_files), "files_hashed": 0,
           "empty_files": 0, "errors": 0, "changed": 0,
           "hashes": {}, "stems": set(), "paths": set()}
    for path, meta in lib_files:
        idx["paths"].add(path)
        idx["stems"].add(split_name(path)[0].lower())
        if not args.hash_archive:
            continue
        if ctx["stop"]:
            break
        if time.monotonic() > deadline:
            ctx["time_limited"] = True
            break
        if meta.st_size == 0:
            idx["empty_files"] += 1
            continue
        try:
            digest, error = hash_verified(path, deadline, getattr(args, "cancel_file", None))
        except ScanCancelled:
            ctx["cancelled"] = ctx["stop"] = True
            break
        except TimeBudgetExceeded:
            ctx["time_limited"] = ctx["stop"] = True
            break
        except OSError:
            digest, error = None, "unreadable"
        if digest is None:
            idx["changed" if error == "changed-during-hash" else "errors"] += 1
            continue
        idx["files_hashed"] += 1
        idx["hashes"].setdefault(digest, []).append(path)
    if args.hash_archive:
        partial = (lib_incomplete or ctx["time_limited"] or ctx.get("cancelled") or
                   idx["errors"] or idx["changed"] or idx["empty_files"])
        idx["status"] = "partial" if partial else "complete"
    return idx


def base_score(rec, profile, learned_pats):
    """Heuristic camera-photo score (not proof). Returns (score, evidence)."""
    ev, sc = [], 0.0
    stem = rec.stem.lower()
    pat = re.sub(r"\d+", "N", rec.stem)
    for e in profile["top_stem_patterns"]:
        if e["pattern"] == pat:
            sc += 2.0
            ev.append(f"stem pattern '{pat}' seen {e['count']}x in library sample")
            break
    pref = next(
        (p for p in CAMERA_PREFIXES if stem.startswith(p) or re.match(rf"^{p}[0-9]", stem)),
        None,
    )
    if pref:
        sc += 1.5
        ev.append(f"generic camera-like name prefix '{pref}' (heuristic)")
    if "dcim" in [c.lower() for c in rec.path.split(os.sep)]:
        sc += 1.5
        ev.append("path contains a 'DCIM' directory component (heuristic)")
    if rec.ext and rec.ext in profile["extensions"]:
        sc += 1.0
        ev.append(f"extension .{rec.ext} present in library sample")
    pb = profile["size_bytes"]
    if (
        pb.get("p5") is not None
        and rec.size
        and pb["p5"] <= rec.size <= (pb["p95"] or float("inf"))
    ):
        sc += 1.0
        ev.append("size within library-sample p5-p95 range")
    return round(sc, 2), ev


def classify(rec, idx, lib_real):
    if rec.hash256 and rec.hash256 in idx["hashes"]:
        rec.verdict = "matches_observed_archive_content"
    elif rec.hash256 and idx["status"] == "complete":
        rec.verdict = "not_found_in_observed_index"
    elif rec.score >= CANDIDATE_THRESHOLD:
        rec.verdict = "candidate_likely"
    else:
        rec.verdict = "low_confidence"


def add_hints(records, idx):
    """Relationship hints only (variants / same stem). Never duplicate evidence."""
    by_stem = {}
    for r in records:
        by_stem.setdefault((os.path.dirname(r.path), r.stem.lower()), []).append(r)
    for group in by_stem.values():
        if len({g.ext for g in group}) > 1:
            for r in group:
                others = sorted({g.ext for g in group if g is not r and g.ext})
                if others:
                    r.hint.append(
                        "same-stem sibling with other extension(s) in the same "
                        f"directory: .{','.join(others)} (variant hint only; NOT "
                        "duplicate evidence)"
                    )
    for r in records:
        if r.stem.lower() in idx["stems"]:
            r.hint.append(
                "same stem name exists in the library (hint only; may be a "
                "renamed or edited file)"
            )


def ensure_private_dir(d):
    fd = _open_directory(d, create=True)
    try:
        st = os.fstat(fd)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise ValueError("Report directory must already be owned by this user with mode 0700")
    finally:
        os.close(fd)


def write_private(path, text):
    path = os.path.abspath(path)
    directory, name = os.path.split(path)
    ensure_private_dir(directory)
    parent = _open_directory(directory)
    temporary = ".photo-report-" + secrets.token_hex(12)
    created = False
    try:
        try:
            old = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            old = None
        if old is not None and (not stat.S_ISREG(old.st_mode) or old.st_nlink != 1 or old.st_uid != os.geteuid()):
            raise ValueError("Refusing unsafe report destination")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        created = True
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        created = False
        os.fsync(parent)
    finally:
        if created:
            os.unlink(temporary, dir_fd=parent)
        os.close(parent)


def redact_doc(doc):
    result = json.loads(json.dumps(doc))
    token = lambda value: "path_" + hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    result["library"]["path"] = token(result["library"]["path"])
    result["search"]["roots"] = [token(value) for value in result["search"]["roots"]]
    for pattern in result["library"]["profile"]["top_stem_patterns"]:
        pattern["pattern"] = token(pattern["pattern"])
    for candidate in result["candidates"]:
        candidate["path"] = token(candidate["path"])
        candidate["evidence"] = ["Matched an archive filename pattern" if item.startswith("stem pattern") else item for item in candidate["evidence"]]
        candidate["exif_date"] = None
        candidate["sha256"] = None
        candidate["archive_matches"] = [token(value) for value in candidate.get("archive_matches", [])]
    result["generated_utc"] = result["generated_utc"][:4] + "-REDACTED-DATE"
    return result


def build_parser():
    class P(argparse.ArgumentParser):
        def error(self, message):
            eprint("usage error: invalid arguments (redacted)" if "--redact" in sys.argv else f"usage error: {message}")
            sys.exit(EXIT_USAGE)

    p = P(
        prog=TOOL,
        description=(
            "Report-only discovery of camera photos that may be missing from "
            "a photo archive. Never copies, moves or deletes anything."
        ),
    )
    p.add_argument("--library", required=True, help="Explicit archive/library directory.")
    p.add_argument("--search", action="append", required=True, metavar="ROOT",
                   help="Explicit search root (repeatable).")
    p.add_argument("--out-dir", required=True,
                   help="Where report.txt / manifest.json are written (0700/0600).")
    p.add_argument("--ext", help="Comma-separated extension filter, e.g. jpg,jpeg,nef")
    p.add_argument("--name-glob", help="fnmatch glob on basename, e.g. 'IMG_*'")
    p.add_argument("--min-bytes", type=int, default=0, help="Skip files smaller than this.")
    p.add_argument("--max-bytes", type=int, default=0, help="Skip files larger than this (0=no cap).")
    p.add_argument("--hash-archive", action="store_true",
                   help="SHA-256 observations of archive contents (not a live snapshot).")
    p.add_argument("--verify-content", action="store_true",
                   help="SHA-256 the matched search files (bounded).")
    p.add_argument("--max-hash-files", type=int, default=0,
                   help="Cap on search-side hashes (0 = no cap).")
    p.add_argument("--profile-max-files", type=int, default=2000,
                   help="Bounded library sample size for the learned profile.")
    p.add_argument("--max-files", type=int, default=100000,
                   help="Max files to list in the search tree (1..1000000).")
    p.add_argument("--max-archive-files", type=int, default=100000,
                   help="Max files to list in the library (1..1000000).")
    p.add_argument("--time-budget", type=float, default=300.0,
                   help="Overall wall-clock budget in seconds.")
    p.add_argument("--progress-every", type=int, default=100,
                   help="Log progress to stderr every N files (1 = every file).")
    p.add_argument("--max-report", type=int, default=1000,
                   help="Max candidate rows written to report.txt.")
    p.add_argument("--cancel-file", help="Stop gracefully when this file appears.")
    p.add_argument("--same-fs", action="store_true",
                   help="Stay within the filesystem(s) containing the search roots.")
    p.add_argument("--redact", action="store_true",
                   help="Redact paths and specific dates in outputs and stdout.")
    p.add_argument("--json-stdout", action="store_true",
                   help="Print the full JSON document to stdout.")
    return p


def render_report(doc):
    lines = [TOOL + " — report only", "Archive index coverage: " + doc["library"]["index"]["status"],
             "Sequential observations; index absence is not proof of an unsynced photo.",
             "Library: " + json.dumps(doc["library"]["path"]),
             "Coverage: " + json.dumps(doc["coverage"], sort_keys=True)]
    for candidate in doc["candidates"]:
        lines.append(f"{candidate['verdict']} | score={candidate['score']} | {json.dumps(candidate['path'])}")
        lines.extend("  " + json.dumps(value) for value in candidate["evidence"] + candidate["hint"] + candidate["flags"])
    return "\n".join(lines) + "\n"


def run_scan(args, deadline, ctx, lib_real, out_dir, notes):
    files = walk_files(lib_real, ctx, deadline, args.max_archive_files)
    profile_files = [(path, meta) for path, meta in files if _matches_filters(path, meta, args)]
    profile, patterns = learn_profile(profile_files, args.profile_max_files)
    incomplete = bool(ctx["errors"] or ctx["time_limited"] or ctx["count_limited"] or ctx["cancelled"])
    index = build_archive_index(files, args, ctx, deadline, None, incomplete)
    notes.append("Hashes describe sequential observations, not a transactional or current live archive snapshot.")
    notes.append("Not found in an observed index does not prove a photo is unsynced or its camera origin.")
    return profile_files, profile, patterns, index, set(), args.name_glob, len(files) - len(profile_files)

def validate_and_normalize_paths(args):
    lib = os.path.abspath(args.library)
    out_dir = os.path.abspath(args.out_dir)
    roots = sorted(set(os.path.abspath(root) for root in args.search))
    for value in (lib, *roots):
        if is_pseudo(value):
            raise ValueError("Pseudo-filesystem roots are not supported")
        fd = _open_directory(value)
        os.close(fd)
    if any(out_dir == root or strictly_inside(out_dir, root) or strictly_inside(root, out_dir)
           for root in (lib, *roots)):
        raise ValueError("Report and input scopes must not overlap")
    if not roots:
        raise ValueError("At least one valid search root is required")
    merged = [root for root in roots if not any(root != other and strictly_inside(root, other) for other in roots)]
    for key in ("max_files", "max_archive_files", "profile_max_files", "max_report", "progress_every"):
        if not 1 <= getattr(args, key) <= 1_000_000:
            raise ValueError(key + " must be between 1 and 1000000")
    if not 0 <= args.max_hash_files <= 1_000_000 or args.min_bytes < 0 or args.max_bytes < 0:
        raise ValueError("Invalid file/hash bounds")
    if args.max_bytes and args.max_bytes < args.min_bytes:
        raise ValueError("max-bytes must be at least min-bytes")
    if not 0 < args.time_budget <= 86400:
        raise ValueError("time-budget must be finite and between 0 and 86400 seconds")
    return lib, out_dir, merged


def scan_search_roots(roots, args, ctx, deadline, lib_real):
    files, seen = [], set()
    initial_count = ctx["files_seen"]
    for root in roots:
        remaining = args.max_files - (ctx["files_seen"] - initial_count)
        if remaining <= 0:
            ctx["count_limited"] = ctx["stop"] = True
            break
        for path, meta in walk_files(root, ctx, deadline, remaining):
            if path not in seen and not (path == lib_real or strictly_inside(path, lib_real)):
                seen.add(path)
                if _matches_filters(path, meta, args):
                    files.append((path, meta))
                else:
                    ctx["filtered_search"] = ctx.get("filtered_search", 0) + 1
    return files


def classify_search_files(search_files, args, ctx, deadline, profile, learned_pats, idx, lib_real):
    records, hashed = [], 0
    for path, meta in search_files:
        rec = FileRec(path=path, size=meta.st_size, ext=split_name(path)[1], stem=split_name(path)[0])
        rec.score, rec.evidence = base_score(rec, profile, learned_pats)
        if args.verify_content:
            if args.max_hash_files and hashed >= args.max_hash_files:
                ctx["hash_limited"] = True
                rec.flags.append("hash-budget-exhausted")
            elif ctx["stop"]:
                rec.flags.append("not-hashed")
            else:
                hashed += 1
                try:
                    rec.hash256, error = hash_verified(path, deadline, args.cancel_file)
                    if error:
                        rec.flags.append(error)
                        ctx["errors"] += 1
                except ScanCancelled:
                    ctx["cancelled"] = ctx["stop"] = True
                except TimeBudgetExceeded:
                    ctx["time_limited"] = ctx["stop"] = True
        if meta.st_size == 0:
            rec.flags.append("empty-file")
        classify(rec, idx, lib_real)
        records.append(rec)
    return records, hashed


def build_output_document(args, lib, out_dir, search_roots, lib_files, profile, idx,
                          records, ctx, notes, filtered):
    """Build the final output document."""
    doc = {
        "schema_version": 1,
        "tool": TOOL,
        "version": VERSION,
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "redacted": args.redact,
        "library": {
            "path": lib,
            "index": {
                "status": idx["status"],
                "live_snapshot": False,
                "empty_files": idx["empty_files"],
                "files_listed": idx["files_listed"],
                "files_hashed": idx["files_hashed"],
                "errors": idx["errors"],
                "changed_during_hash": idx["changed"],
            },
            "profile": profile,
        },
        "search": {
            "roots": search_roots,
            "nested_roots_merged": [],
            "missing_roots": [],
            "pseudo_roots_rejected": [],
        },
        "coverage": {
            "files_seen": ctx["files_seen"],
            "records_after_filters": len(records),
            "skipped": {
                "symlinks": ctx["skipped_symlinks"],
                "nonregular": ctx["skipped_nonregular"],
                "pseudo-dirs": ctx["skipped_pseudo"],
                "fs-boundary": ctx["skipped_fs"],
                "filters": filtered + ctx.get("filtered_search", 0),
            },
            "errors": ctx["errors"],
            "time_limited": ctx["time_limited"],
            "count_limited": ctx["count_limited"],
            "hash_limited": ctx.get("hash_limited", False),
            "cancelled": ctx["cancelled"],
        },
        "counts_by_verdict": {},
        "candidates": [],
        "candidates_truncated": False,
        "notes": notes,
    }

    # Count by verdict.
    verdict_counts = {}
    for rec in records:
        verdict_counts[rec.verdict] = verdict_counts.get(rec.verdict, 0) + 1
    doc["counts_by_verdict"] = verdict_counts

    # Sort candidates by score and truncate.
    sorted_records = sorted(records, key=lambda r: (-r.score, r.path))
    truncated = len(sorted_records) > args.max_report
    doc["candidates_truncated"] = truncated

    for rec in sorted_records[:args.max_report]:
        doc["candidates"].append({
            "path": rec.path,
            "verdict": rec.verdict,
            "score": rec.score,
            "sha256": rec.hash256,
            "archive_matches": idx["hashes"].get(rec.hash256, [])[:5],
            "size": rec.size,
            "ext": rec.ext,
            "evidence": rec.evidence,
            "hint": rec.hint,
            "flags": rec.flags,
            "exif_date": rec.exif_date,
        })

    # Apply redaction if requested.
    if args.redact:
        doc = redact_doc(doc)

    return doc

def main():
    """Main entry point."""
    parser = build_parser()
    args = parser.parse_args()

    # Validate and normalize paths.
    try:
        lib, out_dir, search_roots = validate_and_normalize_paths(args)
    except (OSError, ValueError):
        parser.error("Invalid, inaccessible or overlapping input/report paths or bounds")

    # Setup context and deadline.
    ctx = new_ctx(args)
    deadline = time.monotonic() + args.time_budget

    notes = []

    try:
        # Scan library and search roots.
        lib_real = os.path.realpath(lib)
        lib_files, profile, learned_pats, idx, exts, glob, filtered = run_scan(
            args, deadline, ctx, lib_real, out_dir, notes
        )

        # Scan search roots.
        search_files = scan_search_roots(search_roots, args, ctx, deadline, lib_real)

        # Classify search files.
        records, hashed_count = classify_search_files(
            search_files, args, ctx, deadline, profile, learned_pats, idx, lib_real
        )

        # Add relationship hints.
        add_hints(records, idx)

        # Determine exit code based on completeness.
        incomplete = (
            ctx["time_limited"] or
            ctx["count_limited"] or
            ctx["cancelled"] or
            (args.hash_archive and idx["status"] != "complete") or
            ctx.get("hash_limited", False) or
            ctx["errors"] > 0
        )

        if ctx["cancelled"]:
            exit_code = EXIT_CANCEL
        elif incomplete:
            exit_code = EXIT_INCOMPLETE
        else:
            exit_code = EXIT_OK

        # Build output document.
        doc = build_output_document(
            args, lib, out_dir, search_roots, lib_files, profile, idx,
            records, ctx, notes, filtered
        )

        # Write outputs.
        parent = _open_directory(os.path.dirname(out_dir))
        try:
            info = os.fstat(parent)
            if (info.st_dev, info.st_ino) in ctx.get("directory_ids", set()):
                raise ValueError("Report parent aliases a scanned source directory")
        finally:
            os.close(parent)
        ensure_private_dir(out_dir)

        # Write text report.
        report_text = render_report(doc)
        write_private(os.path.join(out_dir, "report.txt"), report_text)

        # Write JSON manifest.
        manifest_text = json.dumps(doc, indent=2, sort_keys=True)
        write_private(os.path.join(out_dir, "manifest.json"), manifest_text)

        # Print summary to stdout.
        if args.json_stdout:
            print(json.dumps(doc, indent=2, sort_keys=True))
        else:
            print(f"tool={TOOL}")
            print(f"version={VERSION}")
            print("library=" + json.dumps(doc["library"]["path"]))
            print("search_roots=" + json.dumps(doc["search"]["roots"]))
            print(f"files_seen={ctx['files_seen']}")
            print(f"records={len(records)}")
            print(f"verdicts={','.join(f'{k}:{v}' for k,v in sorted(doc['counts_by_verdict'].items()))}")
            print(f"exit_code={exit_code}")

        sys.exit(exit_code)

    except KeyboardInterrupt:
        eprint("interrupted by user")
        sys.exit(130)
    except Exception as e:
        eprint("Scan failed: " + type(e).__name__ if args.redact else f"Scan failed: {e}")
        sys.exit(EXIT_FATAL)


if __name__ == "__main__":
    main()
