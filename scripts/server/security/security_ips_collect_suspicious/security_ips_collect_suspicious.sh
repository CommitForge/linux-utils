#!/usr/bin/env bash
# Python's standard library handles IPv4/IPv6/CIDR and atomic output safely.
exec python3 - "$@" <<'PY'
import argparse
import bisect
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

parser = argparse.ArgumentParser(description='Review Apache 4xx/5xx client addresses. Preview by default; never changes the firewall.')
parser.add_argument('--log', type=Path, help='Common/combined access log; otherwise detect standard Apache path')
parser.add_argument('--output', type=Path, default=Path('/opt/security/error_ips.txt'))
parser.add_argument('--whitelist', type=Path, help='Trusted IP/CIDR list, one entry per line; # comments allowed')
parser.add_argument('--blocked', type=Path, action='append', default=[], help='Reviewed blocked IP/CIDR list; repeatable')
parser.add_argument('--apply', action='store_true', help='Atomically save the reviewed collection; default only previews')
parser.add_argument('--json', action='store_true', help='Print structured result instead of address lines')
parser.add_argument('--max-lines', type=int, default=2000000)
parser.add_argument('--max-addresses', type=int, default=1000000)
args = parser.parse_args()
if not 1 <= args.max_lines <= 10000000 or not 1 <= args.max_addresses <= 5000000:
    parser.error('Invalid scan limits')
log = args.log or next((p for p in (Path('/var/log/apache2/access.log'), Path('/var/log/httpd/access_log')) if p.is_file()), None)
if log is None:
    parser.error('No access log found; provide --log')
output = args.output.absolute()
request = re.compile(r'^([0-9A-Fa-f:.]+)\s+\S+\s+\S+\s+\[[^\]\r\n]+\]\s+"(?:[^"\\]|\\.)*"\s+([1-5][0-9]{2})(?:\s|$)')


def lines(path, missing=False):
    """Reject symlinks, special files, oversized records and changing inputs."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if missing: return
        raise
    with os.fdopen(fd, 'r', encoding='utf-8', errors='strict') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode): raise ValueError('Input must be a regular file')
        n = 0
        while line := stream.readline(65537):
            n += 1
            if len(line) > 65536 or n > args.max_lines: raise ValueError('Input exceeds scan limits; no output saved')
            yield n, line.strip()
        after = os.fstat(stream.fileno())
        current = path.stat(follow_symlinks=False)
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if signature(before) != signature(after) or signature(after) != signature(current):
            raise ValueError('Input changed during scan; retry on a stable log snapshot')


def exclusion_ranges():
    ranges = {4: [], 6: []}
    for path in ([args.whitelist] if args.whitelist else []) + args.blocked:
        for number, line in lines(path):
            token = line.split('#', 1)[0].strip()
            if not token: continue
            try: net = ipaddress.ip_network(token, strict=False)
            except ValueError: raise ValueError(f'Invalid IP/CIDR entry on line {number}') from None
            ranges[net.version].append((int(net.network_address), int(net.broadcast_address)))
            if sum(map(len, ranges.values())) > args.max_addresses: raise ValueError('Exclusion list exceeds address limit')
    result = {}
    for version, intervals in ranges.items():
        merged = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1] + 1: merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else: merged.append((start, end))
        result[version] = ([x[0] for x in merged], [x[1] for x in merged])
    return result


def collect():
    excluded = exclusion_ranges()
    addresses = set()
    for _, line in lines(output, missing=True):
        if '%' in line: raise ValueError('Scoped IP addresses are not supported')
        if line: addresses.add(ipaddress.ip_address(line))
        if len(addresses) > args.max_addresses: raise ValueError('Existing list exceeds address limit')
    scanned = matched = 0
    for number, line in lines(log):
        scanned += 1
        if not line: continue
        match = request.match(line)
        if not match: raise ValueError(f'Unsupported/malformed log record on line {number}; use standard common/combined format with numeric client IPs')
        address = ipaddress.ip_address(match[1])
        if match[2][0] not in '45': continue
        matched += 1
        addresses.add(address)
        if len(addresses) > args.max_addresses: raise ValueError('Collection exceeds address limit')
    kept = []
    for address in sorted(addresses, key=lambda a: (a.version, int(a))):
        starts, ends = excluded[address.version]
        index = bisect.bisect_right(starts, int(address)) - 1
        if index < 0 or int(address) > ends[index]: kept.append(str(address))
    return kept, scanned, matched


def save(addresses):
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix='.' + output.name + '-', dir=output.parent)
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(''.join(ip + '\n' for ip in addresses)); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, output)
        directory = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if temporary and os.path.exists(temporary): os.unlink(temporary)


lock = None
try:
    # Never overwrite the log or exclusion lists, including hardlink aliases.
    inputs = [log] + ([args.whitelist] if args.whitelist else []) + args.blocked
    for path in inputs:
        if path.absolute() == output or (output.exists() and path.exists() and os.path.samefile(output, path)):
            raise ValueError('Output overlaps an input file')
    if args.apply:
        parent = output.parent.stat()
        if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
            raise ValueError('Output directory must belong to this user and must not be group/world writable')
        fd = os.open(str(output) + '.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        lock = os.fdopen(fd, 'w')
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError('Unsafe output lock')
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    addresses, scanned, matched = collect()
    if args.apply: save(addresses)
    result = {'mode': 'saved' if args.apply else 'preview', 'complete': True, 'scannedLines': scanned,
              'errorResponses': matched, 'addresses': addresses, 'count': len(addresses), 'firewallChanged': False}
    if args.json: print(json.dumps(result))
    else:
        print(f"{result['mode']}: {len(addresses)} unique addresses ({matched} error responses / {scanned} lines)", file=sys.stderr)
        for address in addresses: print(address)
except (OSError, ValueError, UnicodeError) as error:
    print(f'Error: {error}', file=sys.stderr)
    sys.exit(2)
finally:
    if lock: lock.close()
PY
