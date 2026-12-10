#!/usr/bin/env python3
"""Bounded local accelerator discovery; no package installation or container changes."""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

BACKENDS = ('amd', 'nvidia', 'cpu')
GIB = 1 << 30
DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']


def backend(state):
    """Existing installations predate backend metadata and use AMD ROCm."""
    try:
        fd = os.open(Path(state)/'backend.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return 'amd'
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1 or meta.st_size > 1024 or meta.st_mode & 0o077:
            raise ValueError('Unsafe accelerator settings')
        value = json.loads(os.read(fd, 1025))
        if not isinstance(value, dict) or set(value) != {'version', 'backend'} or type(value['version']) is not int or value['version'] != 1 or value['backend'] not in BACKENDS:
            raise ValueError('Invalid accelerator settings')
        return value['backend']
    finally:
        os.close(fd)


def nvidia_vram(text):
    """nvidia-smi CSV units are MiB. Any malformed/duplicate reading fails closed."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or len(rows) > 64:
        raise ValueError('Missing or excessive NVIDIA GPU readings')
    found = []
    seen = set()
    for row in rows:
        if len(row) != 3:
            raise ValueError('Invalid NVIDIA VRAM reading')
        key, total, used = (v.strip() for v in row)
        if not re.fullmatch(r'GPU-[0-9a-fA-F-]{8,80}', key) or key in seen or not total.isdecimal() or not used.isdecimal():
            raise ValueError('Invalid NVIDIA VRAM reading')
        total, used = int(total)*1048576, int(used)*1048576
        if total <= 0 or used > total or total > 1024*GIB:
            raise ValueError('Out-of-range NVIDIA VRAM reading')
        seen.add(key)
        found.append((key, total-used))
    return found


def nvidia_readings():
    result = subprocess.run(['nvidia-smi', '--query-gpu=uuid,memory.total,memory.used', '--format=csv,noheader,nounits'],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
    if result.returncode or len(result.stdout) > 16384:
        raise ValueError('NVIDIA dedicated VRAM counters unavailable')
    return nvidia_vram(result.stdout)


def detect():
    amd = Path('/dev/kfd').is_char_device() and bool(list(Path('/dev/dri').glob('renderD*')))
    nvidia = bool(shutil.which('nvidia-smi'))
    if nvidia:
        try: nvidia_readings()
        except (OSError, ValueError, subprocess.TimeoutExpired): nvidia = False
    return {'amdAvailable': amd, 'nvidiaAvailable': nvidia, 'cpuAvailable': True,
            'suggestedBackend': 'amd' if amd else 'nvidia' if nvidia else 'cpu'}


def gpu_args(host_config, selected):
    """Only installer-owned GPU access shapes survive a container migration."""
    devices = host_config.get('Devices') or []
    requests = host_config.get('DeviceRequests') or []
    groups = host_config.get('GroupAdd') or []
    if host_config.get('DeviceCgroupRules'):
        raise ValueError('Unexpected device cgroup rules')
    if selected == 'amd':
        if requests or {d.get('PathOnHost') for d in devices} != {'/dev/kfd', '/dev/dri'} or len(devices) != 2 or any(d.get('PathOnHost') != d.get('PathInContainer') or d.get('CgroupPermissions') != 'rwm' for d in devices):
            raise ValueError('Unexpected AMD GPU mapping')
        args = []
        for d in devices: args += ['--device', d['PathOnHost']+':'+d['PathInContainer']+':rwm']
        for group in groups:
            if not str(group).isdecimal(): raise ValueError('Unexpected GPU group')
            args += ['--group-add', str(group)]
        return args
    if selected == 'cpu':
        if devices or requests or groups: raise ValueError('CPU mode has unexpected GPU access')
        return []
    if selected != 'nvidia' or devices or groups or len(requests) != 1:
        raise ValueError('Unexpected NVIDIA GPU mapping')
    request = requests[0]
    if request.get('Driver') not in ('', 'nvidia') or request.get('Count') != -1 or request.get('DeviceIDs') or request.get('Capabilities') != [['gpu']] or request.get('Options') or set(request)-{'Driver','Count','DeviceIDs','Capabilities','Options'}:
        raise ValueError('Only installer-created NVIDIA --gpus all is supported')
    return ['--gpus', 'all']


def check(selected):
    info = detect()
    if selected == 'amd' and not info['amdAvailable']:
        raise ValueError('AMD ROCm requires an existing compatible /dev/kfd and DRM render device')
    if selected == 'nvidia':
        if not info['nvidiaAvailable']: raise ValueError('NVIDIA mode requires working nvidia-smi counters')
        env = {k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}
        result = subprocess.run([*DOCKER, 'info', '--format', '{{json .Runtimes}}'], env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        if result.returncode or len(result.stdout) > 16384 or 'nvidia' not in json.loads(result.stdout):
            raise ValueError('Install/configure NVIDIA Container Toolkit first; Docker does not report its nvidia runtime')
    if selected not in BACKENDS: raise ValueError('Unsupported accelerator backend')
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('detect', 'check'))
    parser.add_argument('backend', choices=BACKENDS, nargs='?')
    args = parser.parse_args()
    if args.action == 'detect': print(json.dumps(detect()))
    else:
        if not args.backend: parser.error('check requires a backend')
        print(check(args.backend))


if __name__ == '__main__':
    try: main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error))
