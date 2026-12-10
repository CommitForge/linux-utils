#!/usr/bin/env python3
"""Preview copying photos into EXIF date folders; --apply enables verified copies."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def directory(value):
    p = Path(value).absolute()
    current = Path(p.anchor)
    for component in p.parts[1:]:
        current /= component
        if current.is_symlink(): raise ValueError('Directory paths must not contain symlinks')
    p = Path(os.path.normpath(p))
    if not p.is_dir(): raise ValueError('Choose an existing directory')
    return p


def files(root, budget=None):
    budget = [100000] if budget is None else budget
    found, pending = [], [root]
    while pending:
        parent = pending.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                budget[0] -= 1
                if budget[0] < 0: raise ValueError('Scan entry limit exceeded; increase --max-files explicitly')
                if entry.is_symlink(): continue
                if entry.is_dir(follow_symlinks=False): pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False): found.append(Path(entry.path))
    return sorted(found)


def digest(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode): raise ValueError('Photo is no longer a regular file')
        result = hashlib.sha256()
        while data := os.read(fd, 1024*1024): result.update(data)
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns): raise ValueError('Photo changed while hashing')
        return result.hexdigest()
    finally: os.close(fd)


def capture_date(path):
    result = subprocess.run(['exiftool', '-d', '%Y/%m/%d', '-DateTimeOriginal', '-s', '-s', '-s', '--', str(path)],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    if result.returncode: raise ValueError('Exiftool failed; no copy performed for this photo')
    value = result.stdout.strip()
    if not value: return None
    if not re.fullmatch(r'\d{4}/\d{2}/\d{2}', value): raise ValueError('Invalid photo date metadata')
    datetime.date.fromisoformat(value.replace('/', '-'))
    return value


def verified_copy(source, target, expected):
    # Open each destination component relative to a retained descriptor, refusing
    # symlinks and never replacing an existing file. Source bytes are re-hashed.
    root, parts = target
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    created = False
    try:
        for part in parts[:-1]:
            try: os.mkdir(part, mode=0o700, dir_fd=parent)
            except FileExistsError: pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent); parent = child
        source_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(source_fd).st_mode): raise ValueError('Source is no longer a regular file')
            output = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            created = True
            with os.fdopen(output, 'wb') as stream:
                observed = hashlib.sha256()
                while data := os.read(source_fd, 1024*1024):
                    stream.write(data); observed.update(data)
                stream.flush(); os.fsync(stream.fileno())
            if observed.hexdigest() != expected:
                raise ValueError('Source changed during copy; incomplete destination removed')
        finally: os.close(source_fd)
    except BaseException:
        if created: os.unlink(parts[-1], dir_fd=parent)
        raise
    finally: os.close(parent)


def organize(source, target, extensions, apply=False, max_files=100000):
    source, target = directory(source), directory(target)
    if source == target or source in target.parents or target in source.parents:
        raise ValueError('Source and archive directories must not overlap')
    if type(max_files) is not int or not 1 <= max_files <= 1000000: raise ValueError('Scan limit must be 1..1000000 entries')
    budget = [max_files]
    archived, incoming = files(target,budget), files(source,budget)
    known = {digest(p) for p in archived}
    photos = [p for p in incoming if p.suffix.lower().lstrip('.') in extensions]
    siblings = {}
    for p in photos: siblings.setdefault((p.parent, p.stem.lower()), []).append(p)
    report = []
    reserved = set()
    dates = {}
    for photo in photos:
        for candidate in [photo, *siblings[(photo.parent, photo.stem.lower())]]:
            if candidate not in dates: dates[candidate] = capture_date(candidate)
            when = dates[candidate]
            if when: break
        if not when:
            report.append({'source':str(photo),'status':'missing-date'}); continue
        content = digest(photo)
        if content in known:
            report.append({'source':str(photo),'status':'duplicate'}); continue
        name = photo.name
        for number in range(100000):
            name = photo.name if number == 0 else f'{photo.stem}_{number}{photo.suffix}'
            relative = (*when.split('/'), name)
            destination = target.joinpath(*relative)
            if destination not in reserved and not destination.exists() and not destination.is_symlink(): break
        else: raise ValueError('Too many conflicting filenames')
        if apply: verified_copy(photo, (target, relative), content)
        reserved.add(destination); known.add(content)
        report.append({'source':str(photo),'target':str(destination),'sha256':content,'status':'copied' if apply else 'would-copy'})
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--target', required=True)
    parser.add_argument('--extensions', default='nef,jpeg,jpg')
    parser.add_argument('--max-files', type=int, default=100000, help='Maximum total directory entries across source and archive')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    extensions = [v.lower() for v in args.extensions.split(',')]
    if not extensions or any(not re.fullmatch('[a-z0-9]{1,12}', v) for v in extensions): raise ValueError('Extensions must be a comma-separated list without dots')
    report = organize(args.source,args.target,extensions,args.apply,args.max_files)
    if args.json: print(json.dumps({'applied':args.apply,'files':report},indent=2))
    else:
        print('COPY ENABLED' if args.apply else 'PREVIEW ONLY')
        for row in report: print(f"{row['status']}: {row['source']}" + (f" -> {row['target']}" if 'target' in row else ''))


if __name__ == '__main__':
    try: main()
    except (OSError,ValueError,subprocess.TimeoutExpired) as error:
        print(str(error),file=sys.stderr);raise SystemExit(2)
