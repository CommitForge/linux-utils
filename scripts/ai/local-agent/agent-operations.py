#!/usr/bin/env python3
"""Read-only update evidence for the configured local AI images; no activation."""
import argparse
import datetime
import urllib.request
import json
import os
from pathlib import Path
import re
import subprocess
import sys

DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']
UPSTREAM = {'ollama':'ollama/ollama','openclaw':'openclaw/openclaw','opencode':'anomalyco/opencode'}
IMAGES = {'ollama': 'docker.io/ollama/ollama:', 'openclaw': 'ghcr.io/openclaw/openclaw:', 'opencode': 'ghcr.io/anomalyco/opencode:'}


def command(*args):
    env = {k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}
    result = subprocess.run([*DOCKER,*args],stdin=subprocess.DEVNULL,env=env,capture_output=True,text=True,timeout=60)
    if result.returncode or len(result.stdout) > 1024*1024: raise ValueError('Docker/registry evidence is unavailable')
    return result.stdout.strip()


def private_file(path):
    import stat
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1 or meta.st_mode & 0o077 or meta.st_size > 32768:
            raise ValueError('Unsafe local image settings')
        data = os.read(fd,32769)
        if len(data)>32768: raise ValueError('Oversized image settings')
        return data.decode()
    finally: os.close(fd)


def configured(component, state):
    for line in private_file(state/'images.tsv').splitlines():
        fields = line.split('\t')
        if len(fields) >= 2 and fields[0].startswith(IMAGES[component]):
            tag, image_id = fields[:2]
            if not re.fullmatch(re.escape(IMAGES[component])+r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}',tag) or not re.fullmatch('sha256:[0-9a-f]{64}',image_id):
                raise ValueError('Invalid configured image identity')
            return tag,image_id
    raise ValueError('Component is not recorded in this installation')


def check(component, state):
    tag, image_id = configured(component,state)
    local = json.loads(command('image','inspect','--format','{"os":{{json .Os}},"architecture":{{json .Architecture}}}',image_id))
    remote = json.loads(command('manifest','inspect','--verbose',tag))
    candidates = remote if isinstance(remote,list) else [remote]
    matches = set()
    for item in candidates:
        platform = item.get('Descriptor',{}).get('platform',{})
        if platform and (platform.get('os') != local['os'] or platform.get('architecture') != local['architecture']): continue
        value = item.get('SchemaV2Manifest',{}).get('config',{}).get('digest')
        if isinstance(value,str) and re.fullmatch('sha256:[0-9a-f]{64}',value): matches.add(value)
    if len(matches) != 1: raise ValueError('Registry did not provide one matching platform image')
    available = matches.pop()
    return {'component':component,'scope':'configured-tag','image':tag,'installedImageId':image_id,
            'availableImageId':available,'updateAvailable':available!=image_id,
            'latestVersionKnown':False,'activationSupported':False,
            'note':'Checks the configured tag only. New release tags and software upgrades need a reviewed installer/catalog change; no service or download was changed.'}


def release_version(value):
    match=re.fullmatch(r'v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})(?:-rocm)?',value)
    return tuple(int(part) for part in match.groups()) if match else None


def fetch_release(component):
    url='https://api.github.com/repos/'+UPSTREAM[component]+'/releases/latest'
    request=urllib.request.Request(url,headers={'Accept':'application/vnd.github+json','User-Agent':'LinuxUtils-release-check'})
    with urllib.request.urlopen(request,timeout=10) as response:
        data=response.read(1024*1024+1)
    if len(data)>1024*1024:raise ValueError('Upstream release response exceeds limit')
    return json.loads(data)


def latest_release(component,state):
    tag,image_id=configured(component,state)
    release=fetch_release(component)
    if not isinstance(release,dict) or release.get('draft') is not False or release.get('prerelease') is not False:
        raise ValueError('Upstream did not identify one published stable release')
    available=release.get('tag_name')
    if not isinstance(available,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,80}',available):
        raise ValueError('Invalid upstream release tag')
    published=release.get('published_at')
    if not isinstance(published,str) or len(published)>40:raise ValueError('Upstream release has no publication time')
    datetime.datetime.fromisoformat(published.replace('Z','+00:00'))
    url=release.get('html_url')
    if not isinstance(url,str) or not url.startswith('https://github.com/'+UPSTREAM[component]+'/releases/tag/'):
        raise ValueError('Upstream release URL is not the expected project')
    current=tag.removeprefix(IMAGES[component])
    local_version,remote_version=release_version(current),release_version(available)
    comparable=local_version is not None and remote_version is not None
    return {'component':component,'scope':'upstream-stable-release','installedVersion':current,'availableVersion':available,
            'latestVersionKnown':True,'versionComparable':comparable,'updateAvailable':remote_version>local_version if comparable else None,
            'releaseUrl':url,'source':'https://api.github.com/repos/'+UPSTREAM[component]+'/releases/latest',
            'publishedAt':published,'checkedAt':datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'activationSupported':False,'imageCompatibilityVerified':False,
            'note':'Read-only upstream release evidence. New versions require a reviewed image/compatibility migration; native protection upgrade retains the existing image. No download or restart occurred.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['check-update','latest-release'])
    parser.add_argument('component',choices=tuple(IMAGES))
    args = parser.parse_args()
    if os.getuid()==0: raise ValueError('Run as the ordinary installation user')
    state = Path.home()/'.local/share/mint-local-agent-v1'
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        raise ValueError('Installation state must be a private owned directory')
    report=latest_release(args.component,state) if args.action=='latest-release' else check(args.component,state)
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    try: main()
    except (ValueError,OSError,subprocess.TimeoutExpired) as error:
        print(json.dumps({'available':False,'reason':str(error)}));raise SystemExit(2)
