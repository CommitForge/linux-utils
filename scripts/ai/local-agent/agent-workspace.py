#!/usr/bin/env python3
"""Private Docker tmpfs project storage. Only `finish` writes changes back."""
import argparse
import contextlib
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

GIB = 1024 ** 3
LABEL = 'io.local.mint-agent.owner'
ROLE = 'io.local.mint-agent.workspace-role'
MARKER = '.mint-ram-session'


class WorkspaceError(RuntimeError):
    pass


def parse_size_gib(value):
    try:
        size = Decimal(str(value))
        count = size * GIB
        if not size.is_finite() or not Decimal('.25') <= size <= 64 or count != count.to_integral():
            raise ValueError()
        return int(count)
    except (InvalidOperation, ValueError, OverflowError):
        raise WorkspaceError('RAM capacity must be 0.25–64 GiB, in whole bytes.') from None


def plain_root(root):
    root = Path(os.path.abspath(root))
    if root.resolve() != root or not root.is_dir():
        raise WorkspaceError('Directory or one of its parents is a symbolic link or is missing.')
    return root


def relative_parts(path):
    parts = Path(path).parts
    if not parts or Path(path).is_absolute() or any(p in ('', '.', '..') for p in parts):
        raise WorkspaceError('Invalid relative path.')
    return parts


def entry(root, relative):
    """Use directory descriptors so a replaced parent cannot redirect a read/write."""
    parts = relative_parts(relative)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        meta = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        mode = stat.S_IMODE(meta.st_mode)
        if stat.S_ISDIR(meta.st_mode):
            return {'kind': 'dir', 'mode': mode}
        if stat.S_ISLNK(meta.st_mode):
            target = os.readlink(parts[-1], dir_fd=fd)
            resolved = (Path(root) / relative).resolve()
            if os.path.isabs(target) or not resolved.is_relative_to(root):
                raise WorkspaceError('External/absolute symlink: ' + relative)
            return {'kind': 'symlink', 'target': target, 'mode': mode}
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
            raise WorkspaceError('Special or hard-linked file: ' + relative)
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as data:
            current = os.fstat(data.fileno())
            if not stat.S_ISREG(current.st_mode) or current.st_nlink != 1:
                raise WorkspaceError('File changed during scan: ' + relative)
            digest = hashlib.file_digest(data, 'sha256').hexdigest()
            after = os.fstat(data.fileno())
            if (current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise WorkspaceError('File changed during scan: ' + relative)
        return {'kind': 'file', 'mode': mode, 'size': current.st_size, 'sha256': digest}
    except (OSError, RuntimeError) as error:
        raise WorkspaceError('Unsafe or changing path: ' + relative) from error
    finally:
        os.close(fd)


def snapshot(root):
    root = plain_root(root)
    result = {}
    try:
        for directory, dirs, files, _fd in os.fwalk(root, follow_symlinks=False):
            for name in dirs + files:
                relative = str((Path(directory) / name).relative_to(root))
                result[relative] = entry(root, relative)
    except (OSError, RuntimeError) as error:
        raise WorkspaceError('Project scan failed.') from error
    return result


def merge_plan(baseline, original, working):
    desired = dict(original)
    for path in set(baseline) | set(original) | set(working):
        relative_parts(path)
    changes = []
    for path in sorted(set(baseline) | set(working)):
        before, after = baseline.get(path), working.get(path)
        if after == before:
            continue
        host = original.get(path)
        if host != before and host != after:
            raise WorkspaceError('Concurrent edit conflict: ' + path)
        if after is None:
            desired.pop(path, None)
        else:
            desired[path] = after
        if host != after:
            changes.append({'path': path, 'before': host, 'after': after})
    for path in desired:
        for parent in Path(path).parents:
            if str(parent) != '.' and desired.get(str(parent), {}).get('kind') != 'dir':
                raise WorkspaceError('Directory/child conflict: ' + path)
    return changes


@contextlib.contextmanager
def parent_fd(root, path):
    parts = relative_parts(path)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        yield fd, parts[-1]
    finally:
        os.close(fd)


def put_entry(source, target, path, item):
    with parent_fd(target, path) as (dst, name):
        if item['kind'] == 'dir':
            try:
                os.mkdir(name, 0o700, dir_fd=dst)
            except FileExistsError:
                if not stat.S_ISDIR(os.stat(name, dir_fd=dst, follow_symlinks=False).st_mode):
                    raise WorkspaceError('Directory changed: ' + path)
            return
        temp = '.ram-sync-' + secrets.token_hex(12)
        try:
            if item['kind'] == 'symlink':
                os.symlink(item['target'], temp, dir_fd=dst)
            else:
                with parent_fd(source, path) as (src, src_name):
                    inp = os.open(src_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
                out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dst)
                with os.fdopen(inp, 'rb') as reader, os.fdopen(out, 'wb') as writer:
                    if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                        raise WorkspaceError('Working file changed: ' + path)
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fchmod(writer.fileno(), item['mode'])
                    os.fsync(writer.fileno())
                if entry(target, str(Path(path).with_name(temp))) != item:
                    raise WorkspaceError('Working file changed while copying: ' + path)
            os.replace(temp, name, src_dir_fd=dst, dst_dir_fd=dst)
            os.fsync(dst)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=dst)


def copy_tree(source, target, tree):
    target.mkdir(mode=0o700)
    for path in sorted(tree, key=lambda p: (len(Path(p).parts), p)):
        put_entry(source, target, path, tree[path])
    for path, item in sorted(tree.items(), key=lambda p: -len(Path(p[0]).parts)):
        if item['kind'] == 'dir':
            with parent_fd(target, path) as (fd, name):
                os.chmod(name, item['mode'], dir_fd=fd, follow_symlinks=False)


def write_json(path, value):
    if path.is_symlink() or path.parent.resolve() != path.parent.absolute():
        raise WorkspaceError('Unsafe state path.')
    fd, temp = tempfile.mkstemp(prefix='.state-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)


def apply_plan(source, working, plan, expected, recovery):
    source, working = plain_root(source), plain_root(working)
    recovery = Path(os.path.abspath(recovery))
    for op in plan:
        relative_parts(op['path'])
    if source == working or source.is_relative_to(working) or working.is_relative_to(source) or recovery.is_relative_to(source):
        raise WorkspaceError('Source, working copy and recovery storage must be separate.')
    if recovery.exists() or recovery.is_symlink() or recovery.parent.resolve() != recovery.parent:
        raise WorkspaceError('Recovery must be a new private directory.')
    if snapshot(source) != expected:
        raise WorkspaceError('Source changed after planning; no source files written.')
    recovery.mkdir(mode=0o700)
    copy_tree(source, recovery / 'original', expected)
    write_json(recovery / 'journal.json', {'state': 'prepared', 'changes': plan})
    if snapshot(source) != expected:
        raise WorkspaceError('Source changed while backing up; no source files written.')
    # Remove obsolete children before parents; replace regular files atomically below.
    for op in sorted(plan, key=lambda o: -len(Path(o['path']).parts)):
        old, new = op['before'], op['after']
        if old is not None and (new is None or old['kind'] != new['kind']):
            if entry(source, op['path']) != old:
                raise WorkspaceError('Source changed during sync: ' + op['path'])
            with parent_fd(source, op['path']) as (fd, name):
                (os.rmdir if old['kind'] == 'dir' else os.unlink)(name, dir_fd=fd)
                os.fsync(fd)
    for op in sorted(plan, key=lambda o: (len(Path(o['path']).parts), o['path'])):
        if op['after'] is not None:
            if op['before'] is not None and op['before']['kind'] == op['after']['kind'] and entry(source, op['path']) != op['before']:
                raise WorkspaceError('Source changed during sync: ' + op['path'])
            put_entry(working, source, op['path'], op['after'])
    for op in sorted(plan, key=lambda o: -len(Path(o['path']).parts)):
        if op['after'] is not None and op['after']['kind'] == 'dir':
            with parent_fd(source, op['path']) as (fd, name):
                os.chmod(name, op['after']['mode'], dir_fd=fd, follow_symlinks=False)
    write_json(recovery / 'journal.json', {'state': 'complete', 'changes': plan})


class Store:
    def __init__(self, state, base):
        self.state = plain_root(state)
        if self.state.stat().st_uid != os.getuid() or not re.fullmatch(r'mint-local-ai-' + str(os.getuid()) + r'(?:-[a-z0-9]+)*', base):
            raise WorkspaceError('Unexpected installation owner or resource prefix.')
        marker = self.state / 'owner'
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_nlink != 1:
            raise WorkspaceError('Invalid ownership marker.')
        self.owner = marker.read_text().strip()
        if not re.fullmatch('[a-f0-9]{32}', self.owner):
            raise WorkspaceError('Invalid installation ownership.')
        self.volume, self.keeper = base + '-project-ram', base + '-project-ram-keeper'
        self.folder = self.state / 'ram-workspace'
        if self.folder.is_symlink():
            raise WorkspaceError('Unsafe RAM workspace state.')
        self.folder.mkdir(mode=0o700, exist_ok=True)
        if self.folder.stat().st_uid != os.getuid():
            raise WorkspaceError('Unexpected RAM state owner.')
        self.folder.chmod(0o700)
        self.record = self.folder / 'active.json'

    def docker(self, *args, **kwargs):
        env = {k: v for k, v in os.environ.items() if k not in ('DOCKER_HOST', 'DOCKER_CONTEXT')}
        return subprocess.run(['docker', '--host', 'unix:///var/run/docker.sock', *args], env=env, check=True, timeout=300, **kwargs)

    def inspect(self, kind, name):
        return json.loads(self.docker(kind, 'inspect', name, capture_output=True, text=True).stdout)[0]

    def load(self, include_complete=False):
        if not self.record.exists():
            return None
        if self.record.is_symlink() or self.record.stat().st_nlink != 1 or self.record.stat().st_size > 64 * 1024 * 1024:
            raise WorkspaceError('Unsafe RAM workspace metadata.')
        data = json.loads(self.record.read_text())
        return data if include_complete or data.get('phase') == 'active' else None

    def verify_volume(self, data):
        volume = self.inspect('volume', self.volume)
        options = f"size={data['bytes']},uid={os.getuid()},gid={os.getgid()},mode=0700,nosuid,nodev,noswap"
        if volume.get('Labels', {}).get(LABEL) != self.owner or volume.get('Labels', {}).get(ROLE) != 'ram-project' or volume['Driver'] != 'local' or volume.get('Options') != {'type': 'tmpfs', 'device': 'tmpfs', 'o': options}:
            raise WorkspaceError('RAM volume ownership/options changed.')
        return volume

    def verify(self, data, active=True):
        self.verify_volume(data)
        keeper = self.inspect('container', self.keeper)
        h, c = keeper['HostConfig'], keeper['Config']
        if keeper['Id'] != data['keeper'] or c.get('Labels', {}).get(LABEL) != self.owner or c.get('Labels', {}).get(ROLE) != 'ram-keeper':
            raise WorkspaceError('RAM keeper stopped or changed. Do not restart it blindly; preserve/recover unsynced work.')
        mounts = keeper['Mounts']
        if len(mounts) != 1 or mounts[0]['Type'] != 'volume' or mounts[0]['Name'] != self.volume or mounts[0]['Destination'] != '/workspace' or h['NetworkMode'] != 'none' or h['Privileged'] or h.get('CapAdd') or 'ALL' not in (h.get('CapDrop') or []) or not h['ReadonlyRootfs'] or h.get('Binds') or h.get('PortBindings') or h.get('Devices') or h.get('DeviceRequests') or c['User'] != f'{os.getuid()}:{os.getgid()}' or h['Memory'] <= 0 or h['MemorySwap'] != h['Memory'] or h['NanoCpus'] <= 0 or not any(x.startswith('no-new-privileges') for x in h.get('SecurityOpt') or []):
            raise WorkspaceError('RAM keeper boundary changed.')
        if not active:
            return keeper
        if not keeper['State']['Running']:
            raise WorkspaceError('RAM keeper stopped. Unsynced memory may be lost; original source is unchanged. Use Discard to reset the session.')
        probe = "const f=require('fs'),s=f.statfsSync('/workspace'),m=f.readFileSync('/proc/self/mountinfo','utf8').split('\\n').find(x=>x.split(' ')[4]==='/workspace');if(Number(s.type)!==0x1021994||Number(s.blocks)*Number(s.bsize)!==Math.ceil(Number(process.argv[2])/4096)*4096||!m?.split(' ').some(x=>x.split(',').includes('noswap'))||f.readFileSync('/workspace/" + MARKER + "','utf8')!==process.argv[1]||(f.statSync('/workspace').mode&511)!==448)process.exit(1)"
        self.docker('exec', keeper['Id'], 'node', '-e', probe, data['nonce'], str(data['bytes']), capture_output=True)
        return keeper

    def begin(self, source, size, image, writable):
        source = plain_root(source)
        if not source.is_relative_to(Path.home()) or source == Path.home() or source == self.state or source.is_relative_to(self.state) or self.state.is_relative_to(source):
            raise WorkspaceError('Choose one project below your home, separate from private agent state.')
        old = self.load()
        if old:
            if old['source'] != str(source) or old['bytes'] != size or old['writable'] != writable:
                raise WorkspaceError('Finish and sync the existing RAM workspace before changing project, access or capacity.')
            self.verify(old)
            return old
        baseline = snapshot(source)
        if MARKER in baseline or sum(x.get('size', 0) for x in baseline.values()) + len(baseline) * 4096 > size * .85:
            raise WorkspaceError('Project exceeds 85% of RAM capacity or uses the reserved session marker; choose a larger capacity/narrower project.')
        available = int(next(line.split()[1] for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))) * 1024
        if size + GIB > available:
            raise WorkspaceError('Insufficient available host RAM for that capacity plus 1 GiB headroom.')
        if not re.fullmatch('sha256:[a-f0-9]{64}', image):
            raise WorkspaceError('Use the existing pinned local image ID.')
        reuse_volume = False
        previous = self.load(include_complete=True)
        for kind, name in [('container', self.keeper), ('volume', self.volume)]:
            probe = self.docker(kind, 'ls', '--filter', 'name=' + name, '--format', '{{.Name}}' if kind == 'volume' else '{{.Names}}', capture_output=True, text=True).stdout.splitlines()
            if name in probe:
                if kind != 'volume' or not previous or previous.get('phase') != 'complete':
                    raise WorkspaceError('Existing RAM resource has no active metadata; inspect it before reuse.')
                self.verify_volume(previous)
                running = self.docker('ps', '-q', '--filter', 'volume=' + self.volume, capture_output=True, text=True).stdout.strip()
                if running:
                    raise WorkspaceError('A client is still using the completed RAM volume.')
                if previous['bytes'] != size:
                    consumers = self.docker('ps', '-aq', '--filter', 'volume=' + self.volume, capture_output=True, text=True).stdout.strip()
                    if consumers:
                        raise WorkspaceError('Remove the completed workspace containers before changing RAM capacity.')
                    self.docker('volume', 'rm', self.volume, capture_output=True)
                else:
                    reuse_volume = True
        nonce = secrets.token_hex(32)
        options = f'size={size},uid={os.getuid()},gid={os.getgid()},mode=0700,nosuid,nodev,noswap'
        if not reuse_volume:
            self.docker('volume', 'create', '--driver', 'local', '--label', LABEL + '=' + self.owner, '--label', ROLE + '=ram-project', '--opt', 'type=tmpfs', '--opt', 'device=tmpfs', '--opt', 'o=' + options, self.volume, capture_output=True)
        keeper_id = None
        try:
            keeper_id = self.docker('run', '-d', '--pull', 'never', '--name', self.keeper, '--label', LABEL + '=' + self.owner, '--label', ROLE + '=ram-keeper', '--network', 'none', '--user', f'{os.getuid()}:{os.getgid()}', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--read-only', '--restart', 'no', '--pids-limit', '32', '--cpus', '.25', '--memory', str(size + 64 * 1024 ** 2), '--memory-swap', str(size + 64 * 1024 ** 2), '--mount', f'type=volume,source={self.volume},target=/workspace,volume-nocopy', '--entrypoint', '/bin/sh', image, '-c', 'exec sleep infinity', capture_output=True, text=True).stdout.strip()
            self.docker('cp', '--archive', str(source) + '/.', keeper_id + ':/workspace', capture_output=True)
            if snapshot(source) != baseline:
                raise WorkspaceError('Source changed during initial RAM copy; retry after saving/stopping editors.')
            self.docker('exec', keeper_id, 'node', '-e', "const f=require('fs');f.chmodSync('/workspace',0o700);f.writeFileSync('/workspace/" + MARKER + "',process.argv[1],{mode:0o400,flag:'wx'})", nonce, capture_output=True)
            data = {'phase': 'active', 'source': str(source), 'sourceIdentity': [source.stat().st_dev, source.stat().st_ino], 'bytes': size, 'writable': writable, 'baseline': baseline, 'nonce': nonce, 'keeper': keeper_id, 'started': int(time.time())}
            self.verify(data)
            write_json(self.folder / 'preferences.json', {'size_gib': str(Decimal(size) / GIB)})
            write_json(self.record, data)
            return data
        except BaseException:
            if keeper_id:
                self.docker('rm', '-f', keeper_id, capture_output=True)
            if not reuse_volume:
                self.docker('volume', 'rm', self.volume, capture_output=True)
            raise

    def export(self, data, destination):
        destination.mkdir(mode=0o700)
        # Never use extractall: the agent controls archive member names and links.
        with tempfile.TemporaryFile() as archive:
            self.docker('cp', data['keeper'] + ':/workspace/.', '-', stdout=archive, stderr=subprocess.PIPE)
            archive.seek(0)
            links, directories = [], []
            total = 0
            with tarfile.open(fileobj=archive, mode='r|*') as tar:
                for member in tar:
                    raw = member.name
                    while raw.startswith('./'):
                        raw = raw[2:]
                    if raw in ('', '.'):
                        continue
                    path = Path(raw)
                    if path.is_absolute() or '..' in path.parts or not path.parts:
                        raise WorkspaceError('Unsafe RAM archive path.')
                    target = destination / path
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if target.is_symlink() or target.exists() and not member.isdir():
                        raise WorkspaceError('Duplicate or linked RAM archive path.')
                    if member.isdir():
                        target.mkdir(mode=0o700, exist_ok=True)
                        directories.append((target, member.mode & 0o777))
                    elif member.isfile():
                        total += member.size
                        if total > data['bytes']:
                            raise WorkspaceError('RAM export exceeds configured capacity.')
                        with tar.extractfile(member) as reader, target.open('xb') as writer:
                            shutil.copyfileobj(reader, writer)
                        target.chmod(member.mode & 0o777)
                    elif member.issym():
                        if os.path.isabs(member.linkname) or not (target.parent / member.linkname).resolve().is_relative_to(destination):
                            raise WorkspaceError('External RAM archive link.')
                        links.append((target, member.linkname))
                    else:
                        raise WorkspaceError('Special/hard-linked RAM archive member.')
            for target, link in links:
                target.symlink_to(link)
            for target, mode in sorted(directories, key=lambda pair: -len(pair[0].parts)):
                target.chmod(mode)
        if (destination / MARKER).read_text() != data['nonce']:
            raise WorkspaceError('RAM session marker lost; nothing synced.')
        (destination / MARKER).unlink()
        return snapshot(destination)

    def finish(self, discard=False, expected_source=None):
        data = self.load()
        if not data:
            raise WorkspaceError('No active RAM workspace.')
        if expected_source is not None and plain_root(expected_source) != plain_root(data['source']):
            raise WorkspaceError('RAM project changed since review; nothing stopped or synced.')
        self.verify(data, active=not discard)
        ids = self.docker('ps', '-aq', '--filter', 'volume=' + self.volume, capture_output=True, text=True).stdout.splitlines()
        clients = []
        for ident in ids:
            client = self.inspect('container', ident)
            labels = client['Config'].get('Labels') or {}
            if labels.get(LABEL) != self.owner or labels.get(ROLE) not in ('editor', 'code', 'ram-keeper'):
                raise WorkspaceError('Unexpected RAM volume consumer; nothing stopped or synced.')
            if client['Id'] != data['keeper'] and client['State']['Running']:
                if labels.get(ROLE) == 'code':
                    raise WorkspaceError('Exit OpenCode first, then Finish and sync.')
                # Refuse to cut off an active Cline task. Unknown process state fails closed.
                check = "const f=require('fs'),r='/home/node/.cline/data/sessions';if(f.existsSync(r))for(const id of f.readdirSync(r)){const p=r+'/'+id+'/'+id+'.json';if(!f.existsSync(p))continue;const s=JSON.parse(f.readFileSync(p,'utf8'));if(s.status==='running'){try{process.kill(s.pid,0);process.exit(7)}catch(e){if(e.code!=='ESRCH')throw e}}}"
                try:
                    self.docker('exec', client['Id'], 'node', '-e', check, capture_output=True)
                except subprocess.CalledProcessError as error:
                    raise WorkspaceError('Finish the active Cline task first (or stop it explicitly), then retry Finish and sync.') from error
                clients.append(client['Id'])
        for ident in clients:
            self.docker('stop', '-t', '10', ident, capture_output=True)
        if not discard:
            source = plain_root(data['source'])
            if [source.stat().st_dev, source.stat().st_ino] != data['sourceIdentity']:
                raise WorkspaceError('Original source directory was replaced; nothing synced.')
            recovery = self.folder / ('recovery-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(3))
            recovery.mkdir(mode=0o700)
            working = recovery / 'working'
            try:
                work = self.export(data, working)
                host = snapshot(source)
                plan = merge_plan(data['baseline'], host, work)
                if plan and not data['writable']:
                    raise WorkspaceError('Read-only session changed unexpectedly; export retained, source unchanged.')
                if plan:
                    apply_plan(source, working, plan, host, recovery / 'sync')
            except BaseException:
                print(f'Sync did not finish. RAM and recovery retained: {recovery}', file=sys.stderr)
                raise
            data['recovery'] = str(recovery)
            print(f'Synced {len(plan)} project changes. Recovery: {recovery}')
        else:
            print('RAM changes discarded; original project was not written.')
        data['phase'] = 'complete'
        write_json(self.record, data)
        # Keep stopped editor containers: their Cline history/settings are separate from
        # the RAM project. Removing the keeper releases tmpfs; the next begin recopies source.
        self.docker('rm', '-f', data['keeper'], capture_output=True)
        consumers = self.docker('ps', '-aq', '--filter', 'volume=' + self.volume, capture_output=True, text=True).stdout.strip()
        if not consumers:
            self.docker('volume', 'rm', self.volume, capture_output=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/share/mint-local-agent-v1')
    parser.add_argument('--base', default='mint-local-ai-' + str(os.getuid()))
    sub = parser.add_subparsers(dest='command', required=True)
    begin = sub.add_parser('begin')
    begin.add_argument('source', type=Path)
    begin.add_argument('--size-gib', default='2')
    begin.add_argument('--image', required=True)
    begin.add_argument('--write', action='store_true')
    size = sub.add_parser('size')
    size.add_argument('value')
    for command in ('status', 'verify', 'source', 'volume', 'mount', 'memory', 'finish', 'discard', 'preference', 'phase', 'access'):
        item = sub.add_parser(command)
        if command in ('volume', 'source'):
            item.add_argument('--optional', action='store_true')
        if command == 'finish':
            item.add_argument('--expect-source',type=Path)
        if command == 'memory':
            item.add_argument('--base-gib', default='4')
    args = parser.parse_args()
    if args.command == 'size':
        print(parse_size_gib(args.value))
        return
    if os.getuid() == 0:
        raise WorkspaceError('Run as your ordinary user.')
    store = Store(args.state, args.base)
    manager_fd = None
    if args.command in ('begin', 'finish', 'discard'):
        manager_fd = os.open(store.state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(manager_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(manager_fd)
            raise WorkspaceError('Another manager operation is active; retry when it finishes.') from None
    lock_path = store.folder / 'lock'
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = store.load(include_complete=True)
        if args.command == 'begin':
            data = store.begin(args.source, parse_size_gib(args.size_gib), args.image, args.write)
            print(json.dumps({key: value for key, value in data.items() if key not in ('nonce', 'baseline')}))
        elif args.command == 'status':
            print(json.dumps({key: value for key, value in (data or {}).items() if key not in ('nonce', 'baseline')}))
        elif args.command == 'phase':
            print(data.get('phase', 'none') if data else 'none')
        elif args.command == 'preference':
            preference = store.folder / 'preferences.json'
            if preference.is_symlink():
                raise WorkspaceError('Unsafe RAM preferences.')
            value = json.loads(preference.read_text()).get('size_gib', '2') if preference.exists() else '2'
            parse_size_gib(value)
            print(value)
        elif args.command in ('volume', 'source') and not data and args.optional:
            print('')
        elif not data:
            raise WorkspaceError('No active RAM workspace.')
        elif args.command in ('finish', 'discard'):
            store.finish(args.command == 'discard',args.expect_source if args.command=='finish' else None)
        elif args.command == 'access':
            print('rw' if data['writable'] else 'ro')
        elif data.get('phase') == 'complete':
            if args.command == 'source':
                print(data['source'])
            elif args.command == 'volume':
                names = store.docker('volume', 'ls', '--format', '{{.Name}}', capture_output=True, text=True).stdout.splitlines()
                if store.volume in names:
                    store.verify_volume(data)
                    if store.docker('ps', '-q', '--filter', 'volume=' + store.volume, capture_output=True, text=True).stdout.strip():
                        raise WorkspaceError('Completed RAM store unexpectedly has a running consumer.')
                    print(store.volume)
                elif args.optional:
                    print('')
                else:
                    raise WorkspaceError('RAM session finished; use Resume to create its next working copy.')
            else:
                raise WorkspaceError('RAM session finished; use Resume before opening it.')
        else:
            store.verify(data)
            if args.command == 'source':
                print(data['source'])
            elif args.command == 'volume':
                print(store.volume)
            elif args.command == 'mount':
                print(f'type=volume,source={store.volume},target=/workspace,volume-nocopy' + ('' if data['writable'] else ',readonly'))
            elif args.command == 'memory':
                print(data['bytes'] + parse_size_gib(args.base_gib))
            else:
                print(f"PASS: RAM-backed tmpfs, {data['bytes']/GIB:g} GiB maximum; no swap; source {data['source']}; Finish and sync required.")
    finally:
        os.close(fd)
        if manager_fd is not None:
            os.close(manager_fd)


if __name__ == '__main__':
    try:
        main()
    except (WorkspaceError, OSError, ValueError, subprocess.SubprocessError) as error:
        print('ERROR: ' + str(error), file=sys.stderr)
        sys.exit(1)
