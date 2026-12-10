#!/usr/bin/env python3
"""Thin non-root adapter to an existing Open WebUI Compose deployment."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def command(argv, capture=False, timeout=60):
    env={k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}
    if argv[0] in ('docker','docker-compose'):argv=[argv[0],'--host','unix:///var/run/docker.sock',*argv[1:]]
    result=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,capture_output=capture,text=True,timeout=timeout)
    if result.returncode:
        if capture and result.stderr: print(result.stderr[:8192],file=sys.stderr)
        raise ValueError('Underlying Docker command failed; nothing is reported as successful')
    return result.stdout.strip() if capture else ''


def inspect(container):
    shape='{"image":{{json .Config.Image}},"id":{{json .Image}},"state":{{json .State.Status}}}'
    return json.loads(command(['docker','inspect','--format',shape,container],True))



def resources():
    storage=Path(command(['docker','info','--format','{{.DockerRootDir}}'],True))
    available=shutil.disk_usage(storage).free
    memory=None
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'): memory=int(line.split()[1])*1024
    if memory is None or available<2*1024**3 or memory<512*1024**2:
        raise ValueError('Need measured Docker-storage free space >=2GiB and available RAM >=512MiB; remote image size remains additional')
    return {'dockerStorageFreeBytes':available,'ramAvailableBytes':memory,'imageDownloadSizeKnown':False}


def update_check(container):
    local=inspect(container)
    details=json.loads(command(['docker','image','inspect',local['id']],True))[0]
    remote=json.loads(command(['docker','manifest','inspect','--verbose',local['image']],True,60))
    candidates=remote if isinstance(remote,list) else [remote]
    matches=[]
    for item in candidates:
        platform=item.get('Descriptor',{}).get('platform',{})
        if platform and (platform.get('os')!=details['Os'] or platform.get('architecture')!=details['Architecture']):continue
        digest=item.get('SchemaV2Manifest',{}).get('config',{}).get('digest')
        if digest:matches.append(digest)
    if len(set(matches))!=1: raise ValueError('Registry did not provide one matching platform image; update availability is unknown')
    return {**local,'availableImageId':matches[0],'updateAvailable':matches[0]!=local['id'],'resources':resources()}


def main():
    if os.getuid()==0:raise ValueError('Run the dashboard as the ordinary deployment user, not root')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose-file',required=True)
    parser.add_argument('--state-dir',default=os.environ.get('WEBUI_STATE_DIR','/opt/open-webui'))
    parser.add_argument('--service',default='open-webui')
    parser.add_argument('--container',default='open-webui')
    parser.add_argument('action',choices=['status','start','stop','check-update','update'])
    args=parser.parse_args();compose=Path(args.compose_file)
    if not compose.is_absolute() or compose.is_symlink() or not compose.is_file():raise ValueError('Configure an existing absolute Compose file')
    import re
    if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,80}',v) for v in [args.service,args.container]):raise ValueError('Invalid configured service/container')
    cli=['docker-compose'] if shutil.which('docker-compose') else ['docker','compose']
    base=[*cli,'-f',str(compose)]
    if compose.resolve()==(Path(__file__).resolve().parent.parent/'webui/compose.yml'):
        state=Path(args.state_dir)
        private_env=state/'.env'
        if not state.is_absolute() or state.is_symlink() or not private_env.is_file() or private_env.is_symlink():
            raise ValueError('Choose an absolute private runtime directory containing .env')
        if private_env.stat().st_mode & 0o077:raise ValueError('Private .env must have permissions 600')
        base += ['--project-name','open-webui','--project-directory',str(state),'--env-file',str(private_env)]
    if args.action=='status':print(json.dumps(inspect(args.container),indent=2))
    elif args.action=='check-update':print(json.dumps(update_check(args.container),indent=2))
    elif args.action=='start':command([*base,'start',args.service])
    elif args.action=='stop':command([*base,'stop',args.service])
    elif args.action=='update':
        report=update_check(args.container);print(json.dumps(report,indent=2),flush=True)
        if not report['updateAvailable']:print('Configured image is already current.');return
        # Pull first; only replace the running WebUI after a successful download.
        command([*base,'pull',args.service],timeout=600)
        pulled=command(['docker','image','inspect','--format','{{.Id}}',report['image']],True)
        if pulled!=report['availableImageId']:raise ValueError('Registry tag changed during download; review a new update before activation')
        command([*base,'up','-d','--no-deps',args.service],timeout=180)
        print(json.dumps(inspect(args.container),indent=2))


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,subprocess.TimeoutExpired) as error:
        print(str(error),file=sys.stderr);raise SystemExit(2)
