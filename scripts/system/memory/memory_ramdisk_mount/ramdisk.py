#!/usr/bin/env python3
"""Preview a private tmpfs mount; --apply is explicit and requires root."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SOURCE='linux-utils-ramdisk'
PROTECTED={'/','/home','/root','/tmp','/etc','/usr','/var','/opt','/dev','/proc','/sys','/boot','/run','/mnt','/media'}


def size_bytes(value):
    if not re.fullmatch(r'[1-9][0-9]{0,4}[MG]',value):raise ValueError('Size must be a positive whole number ending in M or G')
    return int(value[:-1])*(1024**2 if value[-1]=='M' else 1024**3)


def checked_path(value):
    path=Path(value)
    if not path.is_absolute() or '..' in path.parts or str(path) in PROTECTED:raise ValueError('Choose an explicit absolute, dedicated mount directory')
    current=Path(path.anchor)
    for component in path.parts[1:]:
        current/=component
        if current.is_symlink():raise ValueError('Mount directory paths must not contain symlinks')
    if not path.is_dir():raise ValueError('Create the empty dedicated directory yourself before mounting')
    return path


def mounted(path):
    result=subprocess.run(['findmnt','--json','--mountpoint',str(path),'--output','SOURCE,FSTYPE,TARGET'],stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=5)
    if result.returncode==1 and not result.stdout.strip():return None
    if result.returncode:raise ValueError('Cannot establish current mount identity')
    found=json.loads(result.stdout).get('filesystems',[])
    if len(found)!=1 or Path(found[0]['target'])!=path:raise ValueError('Unexpected mount table result')
    return found[0]


def plan(action,path,size='2G'):
    path=checked_path(path);existing=mounted(path)
    if action=='create':
        if existing:raise ValueError('Directory is already mounted; nothing replaced')
        if any(path.iterdir()):raise ValueError('Refusing to hide files under a mount; use an empty directory')
        amount=size_bytes(size)
        available=next(int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:'))
        if amount>available//2:raise ValueError('RAM limit must not exceed half of measured available system RAM')
        owner=path.stat()
        return ['mount','--no-canonicalize','-t','tmpfs','-o',f'size={size},mode=0700,nosuid,nodev,noexec,uid={owner.st_uid},gid={owner.st_gid}',SOURCE,str(path)]
    if not existing or existing.get('source')!=SOURCE or existing.get('fstype')!='tmpfs':raise ValueError('Refusing to unmount a filesystem not identified as this utility tmpfs')
    return ['umount','--',str(path)]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['create','remove','umount'])
    parser.add_argument('mountpoint')
    parser.add_argument('size',nargs='?',default='2G')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    command=plan(args.action,args.mountpoint,args.size)
    print(json.dumps({'applied':args.apply,'command':command,'volatile':True,'warning':'Unmounting discards RAM contents. Copy needed files out first.'}),flush=True)
    if args.apply:
        if os.getuid()!=0:raise ValueError('Only explicit --apply needs root; review preview first')
        # Re-evaluate the exact mount and empty-directory/resource checks immediately
        # before the privileged command. No force/lazy unmount or persistent fstab.
        if plan(args.action,args.mountpoint,args.size)!=command:raise ValueError('Mount state changed; request a new preview')
        subprocess.run(command,check=True,stdin=subprocess.DEVNULL,timeout=30)


if __name__=='__main__':
    try:main()
    except (OSError,ValueError,subprocess.SubprocessError,StopIteration) as error:
        print(str(error),file=sys.stderr);raise SystemExit(2)
