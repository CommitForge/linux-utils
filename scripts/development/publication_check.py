#!/usr/bin/env python3
"""Scan publishable Git files for common private paths/artifacts, without printing values."""
import argparse
from pathlib import Path
import re
import subprocess
import sys

# Container account paths and synthetic test identities are intentionally generic.
HOME_PATH=re.compile(r'/(?:home|Users)/([^/\s\"\x27<>$(){}]+)')
ALLOWED_IDENTITIES={'node','user','example','runner'}
PATTERNS=[
    ('private-key',re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE' + r' KEY-----')),
    ('credential-value',re.compile(r'(?i)(?:api[_-]?key|password|access[_-]?token|client[_-]?secret|webui[_-]?secret[_-]?key)\s*[:=]\s*[\"\x27]([A-Za-z0-9_+/=-]{24,})[\"\x27]')),
    ('cloud-access-key',re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b')),
]
FORBIDDEN_SUFFIX={'.pem','.key','.p12','.pfx','.jks','.kdbx','.zip','.pdf','.dump','.sql','.log'}
FORBIDDEN_NAMES={'.env','credentials.json','providers.json','globalState.json','runtime.json','application-local.properties'}


def findings(path,data):
    result=[]
    if path.suffix.lower() in FORBIDDEN_SUFFIX or path.name in FORBIDDEN_NAMES:
        result.append('private-or-generated-artifact')
    try:text=data.decode('utf-8')
    except UnicodeDecodeError:return [*result,'binary-artifact-needs-review']
    for match in HOME_PATH.finditer(text):
        if match[1] not in ALLOWED_IDENTITIES:result.append('personal-home-path')
    for name,pattern in PATTERNS:
        if pattern.search(text):result.append(name)
    return sorted(set(result))


def scan(root):
    files=subprocess.check_output(['git','-C',str(root),'ls-files','-z','--cached','--others','--exclude-standard']).split(b'\0')
    found=[]
    for raw in dict.fromkeys(files):
        if not raw:continue
        relative=Path(raw.decode('utf-8'))
        path=root/relative
        if path.is_symlink():
            found.append((relative,'symlink-needs-review'));continue
        if not path.exists():continue
        if path.stat().st_size>8*1024*1024:
            found.append((relative,'oversized-artifact-needs-review'));continue
        for reason in findings(relative,path.read_bytes()):found.append((relative,reason))
    return found


def scan_history(root, reference):
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}',reference) or '..' in reference:
        raise ValueError('Choose an explicit branch or commit reference')
    objects=subprocess.check_output(['git','-C',str(root),'rev-list','--objects',reference,'--'],text=True).splitlines()
    found=[]
    for line in objects:
        parts=line.split(' ',1)
        if len(parts)!=2:continue
        object_id,name=parts
        if subprocess.check_output(['git','-C',str(root),'cat-file','-t',object_id],text=True).strip()!='blob':continue
        size=int(subprocess.check_output(['git','-C',str(root),'cat-file','-s',object_id],text=True))
        if size>8*1024*1024:found.append((Path(name),'historical-oversized-artifact-needs-review'));continue
        data=subprocess.check_output(['git','-C',str(root),'cat-file','blob',object_id])
        for reason in findings(Path(name),data):found.append((Path(name),'historical-'+reason))
    return sorted(set(found))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2])
    parser.add_argument('--history-ref',help='Also inspect all file blobs reachable from this exact branch/commit')
    args=parser.parse_args()
    found=scan(args.root)
    if args.history_ref:found += scan_history(args.root,args.history_ref)
    for path,reason in found:print(f'{path}: {reason}')
    if found:return 1
    print('No common private-path/credential/artifact patterns found in publishable Git files.' + (' Selected history was also scanned.' if args.history_ref else ' Review Git history separately.'))
    return 0


if __name__=='__main__':raise SystemExit(main())
