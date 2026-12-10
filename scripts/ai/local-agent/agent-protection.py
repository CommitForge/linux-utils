#!/usr/bin/env python3
"""Local AI guard and one-time container migration. Standard library only.
No system services, package installs, network publishing or privileged commands.
All Docker operations are scoped to installation-owned immutable container IDs.
"""
import datetime
from agent_hardware import backend, nvidia_readings, gpu_args
import fcntl
import json
import math
import os
import pathlib
import re
import select
import signal
import stat
import tempfile
from decimal import Decimal, InvalidOperation
import subprocess
import sys
import time

GIB = 1 << 30
LABEL = 'io.local.mint-agent.owner'
BASE = f'mint-local-ai-{os.getuid()}'
STATE = pathlib.Path.home()/'.local/share/mint-local-agent-v1'
LOCK = STATE/'protection.lock'
REPORT = STATE/'protection-report.txt'
BLOCK = STATE/'protection-block'
EXIT_MARKER = STATE/'protection-exit'
EVENT_LOCK = STATE/'protection-event.lock'
DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']
ENV = {k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}
SETTINGS = {
    'OLLAMA_GPU_OVERHEAD': '7516192768', 'LLAMA_ARG_FIT_TARGET': '7168',
    'OLLAMA_CONTEXT_LENGTH': '8192', 'OLLAMA_MAX_LOADED_MODELS': '1',
    'OLLAMA_NUM_PARALLEL': '1', 'OLLAMA_FLASH_ATTENTION': '1',
    'OLLAMA_KV_CACHE_TYPE': 'q8_0',
}
CACHE_TYPES = ('f16', 'q8_0', 'q4_0')
DEFAULT_MEMORY = {'version': 1, 'targetGiB': 2, 'stopGiB': 1.5, 'criticalGiB': 1}
# Legacy reserves plus ceil(target + 5), allowing runtime buffers after warmup.
ALLOCATOR_PAIRS = {(str(n*GIB), str(n*1024)) for n in range(4, 18)}
RAM_CRITICAL = 4*GIB


def gib_value(value):
    """Finite quarter-GiB increments; reject booleans and unbounded input."""
    if isinstance(value, bool) or len(str(value)) > 8:
        raise ValueError('VRAM limits must use quarter-GiB increments between 0.25 and 16.')
    try:
        n = Decimal(str(value))
        if not n.is_finite() or not Decimal('0.25') <= n <= 16 or n*4 != (n*4).to_integral_value():
            raise ValueError('VRAM limits must use quarter-GiB increments between 0.25 and 16.')
    except InvalidOperation as exc:
        raise ValueError('Invalid VRAM limit.') from exc
    return int(n) if n == n.to_integral_value() else float(n)


def validate_memory_policy(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_MEMORY) or type(value['version']) is not int or value['version'] != 1:
        raise ValueError('Invalid VRAM policy format.')
    result = {'version': 1, **{k: gib_value(value[k]) for k in DEFAULT_MEMORY if k != 'version'}}
    if not result['targetGiB'] > result['stopGiB'] > result['criticalGiB']:
        raise ValueError('VRAM limits must satisfy target > sustained stop > critical.')
    if result['targetGiB'] > 12:
        raise ValueError('VRAM target must be at most 12 GiB (derived allocator reserve at most 17 GiB).')
    return result


def memory_policy():
    path = STATE/'memory-policy.json'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return dict(DEFAULT_MEMORY)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_size > 4096:
            raise ValueError('Unsafe VRAM policy file.')
        data = os.read(fd, 4097)
        if len(data) > 4096:
            raise ValueError('Oversized VRAM policy file.')
        return validate_memory_policy(json.loads(data))
    finally:
        os.close(fd)


def cache_type():
    """Saved cache precision; absent profiles retain the original q8_0 default."""
    try:
        fd = os.open(STATE/'cache-policy.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return 'q8_0'
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_nlink != 1 or meta.st_size > 1024 or meta.st_mode & 0o077:
            raise ValueError('Unsafe cache policy file.')
        value = json.loads(os.read(fd, 1025))
        if not isinstance(value, dict) or set(value) != {'version', 'type'} or type(value['version']) is not int or value['version'] != 1 or value['type'] not in CACHE_TYPES:
            raise ValueError('Invalid cache policy.')
        return value['type']
    finally:
        os.close(fd)


def set_cache_type(owner, selected):
    if selected not in CACHE_TYPES:
        raise ValueError('KV cache must be f16, q8_0 or q4_0.')
    cache_type()  # Refuse to overwrite unsafe or malformed existing state.
    if any(o['State']['Running'] for o in inspect_pair(owner)):
        raise RuntimeError('Stop AI services before changing the KV cache.')
    if STATE.is_symlink() or not STATE.is_dir() or STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077:
        raise RuntimeError('Installation state must be a private owned directory.')
    fd, temporary = tempfile.mkstemp(prefix='.cache-policy-', dir=STATE)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump({'version': 1, 'type': selected}, stream)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, STATE/'cache-policy.json')
    finally:
        if os.path.exists(temporary): os.unlink(temporary)
    print('KV cache saved: '+selected+'. Apply with manage-agent.sh upgrade before starting AI.')


def desired_settings(policy=None):
    policy = memory_policy() if policy is None else validate_memory_policy(policy)
    # ROCm/Qwen warmup consumed another GiB beyond the earlier four-GiB
    # allowance. Leave five GiB for runtime buffers, then round conservatively.
    n = math.ceil(policy['targetGiB'] + 5)
    return {**SETTINGS, 'OLLAMA_KV_CACHE_TYPE': cache_type(), 'OLLAMA_GPU_OVERHEAD': str(n*GIB), 'LLAMA_ARG_FIT_TARGET': str(n*1024)}


def show_memory_policy(policy=None):
    policy = memory_policy() if policy is None else validate_memory_policy(policy)
    print(f"VRAM target: {policy['targetGiB']:g} GiB free (warning below target).")
    print(f"Sustained stop: below {policy['stopGiB']:g} GiB free on two consecutive samples.")
    print(f"Critical stop: below {policy['criticalGiB']:g} GiB free on the first sample.")
    print(f"Derived Ollama / llama.cpp allocator reserve: {math.ceil(policy['targetGiB']+5)} GiB (target + 5 GiB runtime allowance, rounded up).")


def set_memory_policy(owner, target, stop, critical):
    """Save only while AI is stopped. Model/context/client settings are untouched."""
    current = memory_policy()
    value = validate_memory_policy({**current, 'targetGiB': gib_value(target), 'stopGiB': gib_value(stop), 'criticalGiB': gib_value(critical)})
    if any(o['State']['Running'] for o in inspect_pair(owner)):
        raise RuntimeError('Finish the current task and stop AI services before changing VRAM limits.')
    if STATE.is_symlink() or not STATE.is_dir() or STATE.stat().st_uid != os.getuid() or STATE.stat().st_mode & 0o077:
        raise RuntimeError('Installation state must be a private owned directory.')
    fd, temporary = tempfile.mkstemp(prefix='.memory-policy-', dir=STATE)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, STATE/'memory-policy.json')
    finally:
        if os.path.exists(temporary): os.unlink(temporary)
    show_memory_policy(value)
    print('VRAM policy saved. Run manage-agent.sh upgrade if the allocator reserve is not applied; AI remains stopped.')


def sample_decision(found, prior):
    consecutive = {code: prior.get(code, 0)+1 for code, severity, _ in found if severity}
    stop = any(severity == 2 or (severity == 1 and consecutive.get(code, 0) >= 2)
               for code, severity, _ in found)
    return consecutive, stop


def docker(*args, timeout=8):
    p = subprocess.run(DOCKER + list(args), env=ENV, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f'Docker {args[0]} failed: {p.stderr.strip()}')
    return p.stdout.strip()


def validate_state():
    if os.getuid() == 0:
        raise RuntimeError('Run as your ordinary user, not root.')
    for p in (STATE, STATE/'owner', STATE/'model.tsv'):
        if p.is_symlink() or p.stat().st_uid != os.getuid():
            raise RuntimeError('Invalid installation ownership.')
    if not STATE.is_dir() or STATE.stat().st_mode & 0o077:
        raise RuntimeError('Installation state must be a private directory.')
    owner = (STATE/'owner').read_text().strip()
    if not re.fullmatch(r'[0-9a-f]{32}', owner):
        raise RuntimeError('Invalid installation marker.')
    return owner


def owned(obj, owner):
    return (re.fullmatch(r'[0-9a-f]{64}', obj.get('Id','')) and
            (obj.get('Config',{}).get('Labels') or {}).get(LABEL) == owner)


def inspect_pair(owner):
    objs = json.loads(docker('container','inspect',BASE+'-ollama',BASE+'-claw'))
    if len(objs) != 2 or not all(owned(o, owner) for o in objs):
        raise RuntimeError('AI container ownership mismatch.')
    if [o.get('Name') for o in objs] != ['/'+BASE+'-ollama','/'+BASE+'-claw']:
        raise RuntimeError('Unexpected AI container names.')
    return objs


def config_ok(o):
    env = dict(s.split('=',1) for s in o['Config']['Env'] if '=' in s)
    context = env.get('OLLAMA_CONTEXT_LENGTH', '')
    return (re.fullmatch(r'[1-9][0-9]{3,6}', context) is not None
            and 1024 <= int(context) <= 1048576
            and (env.get('OLLAMA_GPU_OVERHEAD'),env.get('LLAMA_ARG_FIT_TARGET')) in ALLOCATOR_PAIRS
            and env.get('OLLAMA_KV_CACHE_TYPE') in CACHE_TYPES
            and all(env.get(k)==v for k,v in SETTINGS.items() if k not in ('OLLAMA_CONTEXT_LENGTH','OLLAMA_GPU_OVERHEAD','LLAMA_ARG_FIT_TARGET','OLLAMA_KV_CACHE_TYPE')))


def desired_config(o):
    """Historical reserves are migratable; starting requires today's selected reserve."""
    env = dict(s.split('=',1) for s in o['Config']['Env'] if '=' in s)
    return config_ok(o) and all(env.get(k) == v for k,v in desired_settings().items() if k != 'OLLAMA_CONTEXT_LENGTH')


def reserve():
    values = (STATE/'model.tsv').read_text().rstrip('\n').split('\t')
    n = int(values[5]) if len(values)>5 and values[5] else 16
    if not 8 <= n <= 24:
        raise RuntimeError('Invalid saved RAM reserve.')
    return n*GIB


def readings():
    # Whole-system counters, not a claim that all GPU usage belongs to Ollama.
    mem = dict((line.split(':',1)[0], int(line.split()[1])*1024)
               for line in pathlib.Path('/proc/meminfo').read_text().splitlines()
               if line.startswith(('MemAvailable:', 'MemTotal:')))
    selected = backend(STATE)
    if selected == 'cpu': return mem['MemAvailable'], []
    if selected == 'nvidia': return mem['MemAvailable'], nvidia_readings()
    gpus = []
    for p in sorted(pathlib.Path('/sys/class/drm').glob('card[0-9]*/device')):
        try:
            if not re.fullmatch(r'card[0-9]+',p.parent.name): continue
            if (p/'vendor').read_text().strip() != '0x1002':
                continue
            total = int((p/'mem_info_vram_total').read_text())
            if total < 8*GIB:
                continue
            used = int((p/'mem_info_vram_used').read_text())
            if used < 0 or used > total:
                raise ValueError('invalid VRAM reading')
            gpus.append((p.parent.name,total-used))
        except FileNotFoundError:
            continue
    if not gpus:
        raise RuntimeError('No readable AMD dedicated VRAM counter (>=8 GiB).')
    return mem['MemAvailable'], gpus


def conditions(ram, gpus, target, policy=None):
    """List all simultaneous breaches, including nonfatal warning thresholds."""
    policy = memory_policy() if policy is None else validate_memory_policy(policy)
    found = []
    def add(code, name, actual, limit, severity):
        if actual < limit:
            found.append((code, severity, f'{name}: {actual/GIB:.2f} GiB free/available; '
                          f'target {limit/GIB:.2f} GiB; shortfall {(limit-actual)/GIB:.2f} GiB'))
    for card, free in gpus:
        add(card+'-vram-target', f'{card} VRAM reservation target missed', free, policy['targetGiB']*GIB, 0)
        add(card+'-vram-stop', f'{card} VRAM shutdown threshold', free, policy['stopGiB']*GIB, 1)
        add(card+'-vram-critical', f'{card} VRAM critical threshold', free, policy['criticalGiB']*GIB, 2)
    add('ram-target','Host available RAM threshold',ram,target,1)
    add('ram-critical','Host RAM critical threshold',ram,RAM_CRITICAL,2)
    return found


def cgroup_oom(o):
    """Optional cgroup v2 runner OOM counter; None if unavailable."""
    try:
        pid = o['State']['Pid']
        if pid <= 0:
            return None
        path = next(x.split(':',2)[2] for x in pathlib.Path(f'/proc/{pid}/cgroup').read_text().splitlines() if x.startswith('0::'))
        p = pathlib.Path('/sys/fs/cgroup')/path.lstrip('/')/'memory.events'
        return int(dict(x.split() for x in p.read_text().splitlines())['oom_kill'])
    except (OSError, ValueError, KeyError, StopIteration):
        return None


def atomic_text(path, value):
    # Private files; no symlink following. One guard writer under flock.
    temp = path.with_name(path.name+'.tmp')
    fd = os.open(temp, os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp,path)


def lock_fd():
    fd = os.open(LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise RuntimeError('Unexpected protection lock.')
    return fd


def trip(owner, objs, reasons, ram, gpus, target):
    try: fd=os.open(EVENT_LOCK,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    except OSError: return _trip(owner,objs,reasons,ram,gpus,target)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX)
        try: current=inspect_pair(owner)
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError): current=objs
        if block_state()=='stopped' and not any(o['State']['Running'] for o in current):
            return True
        return _trip(owner,current,reasons,ram,gpus,target)
    finally: os.close(fd)

def _trip(owner, objs, reasons, ram, gpus, target):
    lines = ['PROTECTIVE SHUTDOWN — '+datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
             'Triggered conditions (whole-system measurements):']
    lines.extend('  - '+r[2] for r in reasons)
    if block_state()=='stopping' and REPORT.is_file():
        try:
            for line in REPORT.read_text().splitlines():
                if line.startswith('  - ') and line not in lines: lines.append(line)
        except OSError: pass
    if ram is not None:
        lines.append(f'Available system RAM: {ram/GIB:.2f} GiB (target {target/GIB:.2f} GiB)')
    lines.extend(f'{card} free VRAM: {free/GIB:.2f} GiB' for card,free in gpus)
    h=objs[0]['HostConfig']
    lines.append(f'Ollama container RAM cap: {h.get("Memory",0)/GIB:.2f} GiB; CPU quota: {h.get("NanoCpus",0)/1e9:.1f}')
    lines.append('Requested action: stop Ollama first, then OpenClaw. Active inference will be interrupted.')
    # Set the interlock BEFORE shutdown. Even report-write failure must not prevent stopping.
    try:
        atomic_text(BLOCK,'stopping\n')
        atomic_text(REPORT,'\n'.join(lines)+'\n')
    except OSError as exc:
        lines.append('WARNING: cannot write protection state: '+str(exc))
    stopped=True
    for o in objs:  # Ollama first, releases GPU; no unrelated container is touched.
        try:
            current=json.loads(docker('container','inspect',o['Id']))[0]
            if not owned(current,owner):
                raise RuntimeError('Container ownership changed.')
            if current['State']['Running']:
                docker('stop','-t','1' if o is objs[0] else '3',o['Id'],timeout=12)
            if json.loads(docker('container','inspect',o['Id']))[0]['State']['Running']:
                raise RuntimeError('Container remains running.')
            lines.append(o['Name'].rsplit('-',1)[-1]+': STOPPED')
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            stopped=False
            lines.append(o['Name'].rsplit('-',1)[-1]+': STOP FAILED — '+str(exc))
    lines.append('Automatic restart blocked. Use AI mode ON / Load only when safe; choose a smaller model.')
    try:
        atomic_text(REPORT,'\n'.join(lines)+'\n')
        if stopped: atomic_text(BLOCK,'stopped\n')
    except OSError:
        pass
    return stopped


def manager_lock():
    # Watcher can exit only while holding the same directory lock as manager.
    # This prevents an arm/start operation from racing an idle watcher exit.
    fd=os.open(STATE,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd); return None

def block_state():
    try: return BLOCK.read_text().strip()
    except FileNotFoundError: return ''


def watch(owner, fd, ready, maintenance):
    # Lock inherited from arm, so two simultaneous watchers cannot exist.
    # No terminal output, no manager-operation lock, no system service.
    consecutive={}; prior_oom=None; prior_pid=None
    last_objs=None; failures=0; last_ram=None; last_gpus=[]; target=16*GIB
    idle_fd=None
    try:
        last_objs=inspect_pair(owner)
        os.write(ready,b'1'); os.close(ready)
        while True:
            if EXIT_MARKER.exists(): return
            try:
                objs=inspect_pair(owner); last_objs=objs
                a,b=objs
                active=a['State']['Running']; gateway=b['State']['Running']
                blocked=block_state()
                if not active and not gateway:
                    if prior_pid is not None and a['State'].get('OOMKilled') and not blocked:
                        trip(owner,objs,[('oom',2,'Docker reports Ollama OOMKilled')],last_ram,last_gpus,target)
                    prior_oom=None; prior_pid=None; consecutive.clear()
                    idle_fd=manager_lock()
                    if idle_fd is not None: return
                    time.sleep(.5); continue
                if not active:
                    if a['State'].get('OOMKilled') and not blocked:
                        trip(owner,objs,[('oom',2,'Docker reports Ollama OOMKilled')],last_ram,last_gpus,target)
                    elif blocked:
                        trip(owner,objs,[('interlock',2,'OpenClaw still running after protective shutdown')],last_ram,last_gpus,target)
                    elif prior_pid is not None:
                        test_fd=manager_lock()
                        if test_fd is not None:
                            os.close(test_fd)
                            trip(owner,objs,[('service-stop',2,'Ollama stopped unexpectedly while OpenClaw was running')],last_ram,last_gpus,target)
                    time.sleep(.5); continue
                ram,gpus=readings(); target=reserve(); last_ram,last_gpus=ram,gpus
                found=conditions(ram,gpus,target)
                pid=a['State']['Pid']
                n=cgroup_oom(a)
                if pid!=prior_pid: prior_oom=0; prior_pid=pid
                if n is not None and prior_oom is not None and n>prior_oom:
                    found.append(('oom',2,f'Container cgroup OOM kills increased: {prior_oom} -> {n}'))
                if n is not None: prior_oom=n
                failures=0
                # Allow temporary maintenance of the model store after a completed
                # trip ONLY while manager holds its lock and the gateway is stopped.
                if blocked:
                    test_fd=manager_lock()
                    if test_fd is not None: os.close(test_fd)
                    if blocked!='stopped' or gateway or test_fd is not None:
                        found.append(('interlock',2,'Protection interlock: unexpected active service'))
                consecutive, should_stop = sample_decision(found, consecutive)
                if should_stop:
                    trip(owner,objs,found,ram,gpus,target)
                    consecutive.clear(); prior_oom=None; prior_pid=None
                time.sleep(.5)
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                if not STATE.is_dir() or not (STATE/'owner').exists(): return
                failures+=1
                if failures>=3:
                    if last_objs and last_objs[0]['State']['Running']:
                        trip(owner,last_objs,[('telemetry',2,'Protection telemetry unavailable: '+str(exc))],last_ram,last_gpus,target)
                    else:
                        # Failure before first sample: use the IDs validated by arm
                        # when possible, but never stop unverified containers.
                        try:
                            now=inspect_pair(owner)
                            if now[0]['State']['Running']:
                                trip(owner,now,[('telemetry',2,'Protection telemetry unavailable: '+str(exc))],last_ram,last_gpus,target)
                        except Exception: pass
                    failures=0
                time.sleep(.5)
    finally:
        os.close(fd)
        if idle_fd is not None: os.close(idle_fd)


def arm(owner, maintenance=False):
    if EXIT_MARKER.exists(): raise RuntimeError('Uninstall is incomplete; finish uninstall before starting AI.')
    objs=inspect_pair(owner)
    if not desired_config(objs[0]):
        raise RuntimeError('Old Ollama settings. Run: bash manage-agent.sh upgrade')
    h=objs[0]['HostConfig']
    if h.get('Privileged') or h.get('PortBindings') or h.get('RestartPolicy',{}).get('Name')!='no' or not h.get('Memory') or h.get('MemorySwap')!=h.get('Memory'):
        raise RuntimeError('Ollama security or RAM/swap settings are not protective; inspect configuration before starting.')
    if BLOCK.exists() and not maintenance:
        raise RuntimeError('Protection interlock active. Explicit AI mode ON or Load is required.')
    if maintenance and objs[1]['State']['Running'] and BLOCK.exists():
        raise RuntimeError('Stop OpenClaw before maintenance after a protective shutdown.')
    if not objs[0]['State']['Running']:
        ram,gpus=readings(); found=conditions(ram,gpus,reserve())
        if found:
            raise RuntimeError('Start blocked by memory headroom:\n'+'\n'.join('  - '+r[2] for r in found))
    fd=lock_fd()
    try:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            # Existing guard keeps sampling across short maintenance restarts.
            return
        r,w=os.pipe()
        try:
            p=subprocess.Popen([sys.executable,str(pathlib.Path(__file__).resolve()),'_watch',str(fd),str(w),str(int(maintenance and BLOCK.exists()))],
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                               pass_fds=(fd,w),start_new_session=True,env=ENV)
            os.close(w); w=-1
            readable,_,_=select.select([r],[],[],5)
            if not readable or os.read(r,1)!=b'1':
                p.terminate(); raise RuntimeError('Protection watchdog failed to initialize.')
        finally:
            os.close(r)
            if w>=0: os.close(w)
    finally:
        os.close(fd)


def acknowledge(owner):
    if not BLOCK.exists(): return
    objs=inspect_pair(owner)
    if any(o['State']['Running'] for o in objs):
        raise RuntimeError('Protective shutdown still active or incomplete. Use Gaming mode first.')
    if block_state()!='stopped':
        # A failed stop may be repaired explicitly through Gaming mode. A completed
        # manual stop is safe to acknowledge once both containers are verified off.
        raise RuntimeError('Protection shutdown has not completed; run Gaming mode ON to verify cleanup.')
    ram,gpus=readings(); found=conditions(ram,gpus,reserve())
    if found:
        raise RuntimeError('Cannot resume yet:\n'+'\n'.join('  - '+r[2] for r in found))
    if REPORT.is_file(): print(REPORT.read_text(),end='')
    BLOCK.unlink()
    print('Protection interlock acknowledged. Last report retained.')


def check(owner):
    objs=inspect_pair(owner)
    ram,gpus=readings(); target=reserve(); found=conditions(ram,gpus,target)
    print(f'Available system RAM: {ram/GIB:.2f} GiB / target {target/GIB:.2f} GiB')
    for card,free in gpus: print(f"{card} free VRAM: {free/GIB:.2f} GiB / allocation target {memory_policy()['targetGiB']:g} GiB")
    for _,_,msg in found: print('  - '+msg)
    if BLOCK.exists():
        if REPORT.is_file(): print(REPORT.read_text(),end='')
        raise RuntimeError('Protective shutdown active.')
    consecutive, should_stop = sample_decision(found, {})
    if not should_stop and any(severity == 1 for _, severity, _ in found):
        # Match the watchdog grace interval instead of tripping on one low sample.
        time.sleep(.5)
        ram, gpus = readings(); found = conditions(ram, gpus, target)
        _, should_stop = sample_decision(found, consecutive)
    if should_stop:
        trip(owner,objs,found,ram,gpus,target)
        if REPORT.is_file(): print(REPORT.read_text(),end='')
        raise RuntimeError('Memory threshold failed; AI stopped if Docker confirmed shutdown.')
    if found: print('WARNING: memory target missed; watchdog remains active and sustained thresholds require two samples.')
    else: print('Memory headroom check passed.')


def require_active(owner):
    o=inspect_pair(owner)[0]
    if not desired_config(o) or BLOCK.exists() or not LOCK.exists():
        raise RuntimeError('Protection not active. Start AI via manage-agent.sh.')
    fd=lock_fd()
    try:
        try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return
        raise RuntimeError('Protection watchdog is not running. Use manage-agent.sh ai on.')
    finally: os.close(fd)


def status(owner):
    pair=inspect_pair(owner); o=pair[0]
    if not config_ok(o): print('Protection: NOT configured. Run manage-agent.sh upgrade before AI use.'); return
    active=False
    if LOCK.exists():
        fd=lock_fd()
        try:
            try: fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: active=True
        finally: os.close(fd)
    print('Protection: '+('INTERLOCK ACTIVE' if BLOCK.exists() else 'watchdog active' if active else 'standby (not monitoring)'))
    print('  Current services: '+', '.join(o['Name'].split('-')[-1]+('='+'running' if o['State']['Running'] else '=stopped') for o in pair))
    show_memory_policy()
    applied = dict(x.split('=',1) for x in o['Config']['Env'] if '=' in x)
    print(f"  Current container allocator reserve: {int(applied['OLLAMA_GPU_OVERHEAD'])/GIB:g} GiB.")
    if applied.get('OLLAMA_GPU_OVERHEAD') != desired_settings()['OLLAMA_GPU_OVERHEAD']:
        print('  Allocator change pending: run manage-agent.sh upgrade while AI is stopped.')
    print(f'  Host available RAM target: {reserve()/GIB:.0f} GiB; critical: 4 GiB.')
    try:
        ram,gpus=readings()
        for _,_,msg in conditions(ram,gpus,reserve()): print('  Current threshold: '+msg)
    except (OSError, RuntimeError, ValueError) as exc: print('  Protection telemetry unavailable: '+str(exc))
    if REPORT.is_file() and not REPORT.is_symlink():
        print('Historical protection event (not current service status):')
        print(REPORT.read_text(),end='')


def upgrade(owner, cap_mb, cpu, context=8192):
    """Recreate ONLY the stopped Ollama container, using existing image/volume.
    Keep the old container until the new configuration has been checked.
    """
    if isinstance(context, bool) or not 1024 <= context <= 1048576:
        raise RuntimeError('Invalid context token count.')
    objs=inspect_pair(owner); old,claw=objs
    if any(o['State']['Running'] for o in objs): raise RuntimeError('Stop AI services before migration.')
    current_env=dict(x.split('=',1) for x in old['Config']['Env'] if '=' in x)
    settings = desired_settings()
    if config_ok(old) and current_env.get('OLLAMA_CONTEXT_LENGTH') == str(context) and all(current_env.get(k)==v for k,v in settings.items() if k!='OLLAMA_CONTEXT_LENGTH'):
        print('Ollama already has protective settings and the selected context.'); return
    h=old['HostConfig']; c=old['Config']; net=BASE+'-private'; vol=BASE+'-models'
    if h.get('Privileged') or h.get('Binds') or h.get('PortBindings') or h.get('RestartPolicy',{}).get('Name')!='no':
        raise RuntimeError('Unexpected original Ollama security configuration; refusing migration.')
    if set(old['NetworkSettings']['Networks'])!={net}:
        raise RuntimeError('Unexpected Ollama network; refusing migration.')
    mounts=old['Mounts']
    if len(mounts)!=1 or mounts[0]['Type']!='volume' or mounts[0]['Name']!=vol or mounts[0]['Destination']!='/root/.ollama':
        raise RuntimeError('Unexpected Ollama mounts; refusing migration.')
    v=json.loads(docker('volume','inspect',vol))[0]
    n=json.loads(docker('network','inspect',net))[0]
    if (v.get('Labels') or {}).get(LABEL)!=owner or (n.get('Labels') or {}).get(LABEL)!=owner or not n.get('Internal') or n.get('Options',{}).get('com.docker.network.bridge.gateway_mode_ipv4')!='isolated':
        raise RuntimeError('Wrong model volume or private network ownership/isolation.')
    image=old['Image']
    if not re.fullmatch(r'sha256:[0-9a-f]{64}',image): raise RuntimeError('Invalid image ID.')
    defaults=json.loads(docker('image','inspect',image))[0]['Config']
    if c.get('Entrypoint')!=defaults.get('Entrypoint') or c.get('Cmd')!=defaults.get('Cmd'):
        raise RuntimeError('Custom Ollama entrypoint/command detected; refusing migration.')
    old_env=dict(x.split('=',1) for x in c['Env'] if '=' in x)
    base_env={'OLLAMA_HOST':'0.0.0.0:11434','OLLAMA_NO_CLOUD':'1','OLLAMA_KEEP_ALIVE':'5m'}
    for k,v in base_env.items():
        if old_env.get(k)!=v: raise RuntimeError('Unexpected Ollama environment: '+k)
    # Preserve user-supplied environment variables only if already in original image
    # or standard installer keys. Refuse an unknown custom override rather than lose it.
    default_env=dict(x.split('=',1) for x in defaults.get('Env',[]) if '=' in x)
    for k,v in old_env.items():
        if k not in SETTINGS and k not in base_env and default_env.get(k)!=v:
            raise RuntimeError('Custom Ollama environment detected: '+k)
    accelerator_args = gpu_args(h, backend(STATE))
    tmp=BASE+'-ollama-upgrade-new'; backup=BASE+'-ollama-upgrade-old'; name=BASE+'-ollama'
    existing=set(docker('ps','-a','--format','{{.Names}}').splitlines())
    if tmp in existing or backup in existing: raise RuntimeError('Interrupted upgrade containers exist. Do not start AI; inspect them and recover before retry.')
    args=['create','--pull','never','--name',tmp,'--label',LABEL+'='+owner,'--network',net,'--network-alias','ollama',
          '--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','512','--log-opt','max-size=10m','--log-opt','max-file=2','--restart','no',
          '--cpus',str(cpu),'--memory',f'{cap_mb}m','--memory-swap',f'{cap_mb}m']
    args += accelerator_args
    for k,v in {**base_env,**settings,'OLLAMA_CONTEXT_LENGTH':str(context)}.items(): args+=['-e',k+'='+v]
    args+=['--mount',f'type=volume,src={vol},dst=/root/.ollama',image]
    new=None; renamed=False; committed=False
    def cancel(signum,frame): raise KeyboardInterrupt('Migration interrupted')
    signal.signal(signal.SIGTERM,cancel)
    try:
        new=docker(*args,timeout=30)
        if not re.fullmatch(r'[0-9a-f]{64}',new): raise RuntimeError('Invalid new container ID.')
        check=json.loads(docker('container','inspect',new))[0]
        nh=check['HostConfig']
        if not owned(check,owner) or not config_ok(check) or any(dict(x.split('=',1) for x in check['Config']['Env'] if '=' in x).get(k) != v for k,v in {**settings, 'OLLAMA_CONTEXT_LENGTH': str(context)}.items()) or check['State']['Running'] or check['Image']!=image or set(check['NetworkSettings']['Networks'])!={net} or check['Mounts'][0]['Name']!=vol or nh.get('NanoCpus')!=round(cpu*1000000000) or nh.get('Memory')!=cap_mb*1048576 or nh.get('MemorySwap')!=nh.get('Memory') or nh.get('Privileged') or nh.get('PortBindings') or gpu_args(nh, backend(STATE)) != accelerator_args:
            raise RuntimeError('Replacement validation failed.')
        docker('rename',old['Id'],backup); renamed=True
        docker('rename',new,name)
        # Commit only after name and ownership checks. Removing old does not remove its named volume.
        if inspect_pair(owner)[0]['Id']!=new: raise RuntimeError('Replacement name verification failed.')
        committed=True
        docker('rm',old['Id'],timeout=20)
    except BaseException:
        if not committed:
            # Handle Docker create/rename that succeeded just before an interrupt.
            for candidate in (new,tmp,name if renamed else None):
                if not candidate: continue
                try:
                    obj=json.loads(docker('container','inspect',candidate))[0]
                    if owned(obj,owner) and obj['Id']!=old['Id'] and not obj['State']['Running']:
                        docker('rm',obj['Id'])
                except Exception: pass
            try:
                orig=json.loads(docker('container','inspect',old['Id']))[0]
                if orig['Name']=='/'+backup: docker('rename',old['Id'],name)
            except Exception as exc: print('Rollback incomplete: '+str(exc),file=sys.stderr)
        else:
            print('Replacement installed but old stopped backup may remain; inspect owned upgrade-old container.',file=sys.stderr)
        raise
    print('Protected Ollama container created from existing image. Models and OpenClaw data retained. AI remains stopped.')


def main():
    owner=validate_state(); cmd=sys.argv[1]
    if cmd=='arm': arm(owner, '--maintenance' in sys.argv[2:])
    elif cmd=='ack': acknowledge(owner)
    elif cmd=='status': status(owner)
    elif cmd=='check': check(owner)
    elif cmd=='require-active': require_active(owner)
    elif cmd=='confirm-stopped':
        if BLOCK.exists() and not any(o['State']['Running'] for o in inspect_pair(owner)):
            atomic_text(BLOCK,'stopped\n')
    elif cmd=='memory-values':
        policy = memory_policy()
        print(*(policy[k] for k in ('targetGiB', 'stopGiB', 'criticalGiB')))
    elif cmd=='memory':
        if len(sys.argv) == 2: show_memory_policy()
        elif len(sys.argv) == 5: set_memory_policy(owner, *sys.argv[2:])
        else: raise RuntimeError('Usage: memory [TARGET_GiB STOP_GiB CRITICAL_GiB]')
    elif cmd=='configured':
        obj=inspect_pair(owner)[0]
        print('yes' if desired_config(obj) else 'no')
    elif cmd=='cache':
        if len(sys.argv)==2: print(cache_type())
        elif len(sys.argv)==3: set_cache_type(owner,sys.argv[2])
        else: raise ValueError('Usage: cache [f16|q8_0|q4_0]')
    elif cmd=='upgrade': upgrade(owner,int(sys.argv[2]),float(sys.argv[3]),int(sys.argv[4]) if len(sys.argv)>4 else 8192)
    elif cmd=='_watch': watch(owner,int(sys.argv[2]),int(sys.argv[3]),bool(int(sys.argv[4])))
    else: raise RuntimeError('Unknown protection command.')

if __name__=='__main__':
    try: main()
    except (Exception,KeyboardInterrupt) as exc:
        print('Protection: '+str(exc),file=sys.stderr); sys.exit(1)
