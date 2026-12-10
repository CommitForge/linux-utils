#!/usr/bin/env python3
"""Read-only, bounded Ollama telemetry. Never emits prompts, environment dumps or raw logs."""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import time

DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']
KEYS = ('OLLAMA_CONTEXT_LENGTH', 'OLLAMA_KV_CACHE_TYPE', 'OLLAMA_FLASH_ATTENTION')
INSPECT = '{{.State.Running}}{{println}}{{.HostConfig.Memory}} {{.HostConfig.NanoCpus}}{{println}}{{range .Config.Env}}{{if or '+ ' '.join('(eq (index (split . "=") 0) "'+k+'")' for k in KEYS)+'}}{{println .}}{{end}}{{end}}'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,80}')
TIMING = re.compile(r'slot print_timing: id\s+(\d+)\s*\| task\s+(\d+)\s*\|\s*(prompt eval time|eval time)\s*=\s*([0-9.]+) ms\s*/\s*(\d+) tokens')
OCCUPANCY = re.compile(r'(?:n_past|n_tokens)\s*=\s*(\d+)')


def run(args, timeout=3, limit=1048576):
    env = {k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}
    child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env=env, start_new_session=True)
    data = bytearray(); deadline = time.monotonic()+timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline-time.monotonic()
                if remaining <= 0: raise ValueError('Telemetry command timed out')
                for key, _ in selector.select(min(remaining, .2)):
                    block = os.read(key.fileobj.fileno(), min(8192, limit-len(data)+1))
                    if not block: selector.unregister(key.fileobj); continue
                    data.extend(block)
                    if len(data)>limit: raise ValueError('Telemetry output exceeded its bound')
        child.wait(timeout=max(.01,deadline-time.monotonic()))
        if child.returncode: raise ValueError('Telemetry command unavailable')
        return data.decode('utf-8',errors='replace')
    finally:
        if child.poll() is None:
            os.killpg(child.pid,signal.SIGKILL); child.wait()
        child.stdout.close()


def api(container, endpoint):
    if endpoint not in ('ps','tags','version'): raise ValueError('Unsupported telemetry endpoint')
    # Fixed local GET; no inference, exposed host port, shell interpolation or agent privileges.
    script='exec 3<>/dev/tcp/127.0.0.1/11434; printf "GET /api/'+endpoint+' HTTP/1.0\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n" >&3; cat <&3'
    raw=run([*DOCKER,'exec',container,'bash','-c',script])
    header, separator, body=raw.partition('\r\n\r\n')
    if not separator or not re.match(r'HTTP/1\.[01] 200(?: |\r|$)',header): raise ValueError('Ollama status endpoint unavailable')
    try: value=json.loads(body)
    except (ValueError,TypeError) as error: raise ValueError('Ollama status response is invalid') from None
    if not isinstance(value,dict): raise ValueError('Invalid Ollama status response')
    return value


def timestamp(line):
    try:
        value=line.split(' ',1)[0]
        # Docker nanoseconds -> Python microseconds, preserving UTC identity.
        value=re.sub(r'(\.\d{6})\d+(?=Z$)',r'\1',value)
        return dt.datetime.fromisoformat(value.replace('Z','+00:00')).astimezone(dt.timezone.utc)
    except (ValueError,TypeError):return None


def timings(logs, now):
    """Only paired slot/task evaluation counters; a runner replacement resets association."""
    result={}; pending={}; occupied=None; occupied_at=None
    for line in logs.splitlines():
        at=timestamp(line)
        if at is None or at>now+dt.timedelta(seconds=5):continue
        if 'starting llama-server' in line or 'starting llama server' in line:
            result={}; pending={}; occupied=None; occupied_at=None
        match=TIMING.search(line)
        if match:
            slot,task,kind,millis,count=match.groups(); millis=float(millis);count=int(count)
            if not math.isfinite(millis) or millis<0 or count>2**53:continue
            key=(slot,task)
            if kind=='prompt eval time':
                pending[key]=(millis,count,at)
                if len(pending)>64:pending.pop(next(iter(pending)))
            elif key in pending and millis>0:
                prompt_ms,input_count,prompt_at=pending.pop(key)
                if at<prompt_at or at-prompt_at>dt.timedelta(minutes=5):continue
                result={'inputTokensPerSecond':input_count*1000/prompt_ms if prompt_ms>0 and input_count>0 else None,
                        'outputTokensPerSecond':count*1000/millis,
                        'inputTokens':input_count,'outputTokens':count,
                        'promptMillis':prompt_ms,'generationMillis':millis,
                        'throughputObservedAt':at.isoformat(),'requestObservedAt':at.isoformat()}
        # This is slot/KV cache occupancy, not the configured limit or uncached input count.
        if ('slot ' in line or 'slot_' in line) and 'task' in line:
            match=OCCUPANCY.search(line)
            if match:
                value=int(match.group(1))
                if value<=1048576:occupied=value;occupied_at=at
    if occupied_at is not None and dt.timedelta(0)<=now-occupied_at<=dt.timedelta(seconds=30):
        result.update(occupiedContext=occupied,occupiedContextObservedAt=occupied_at.isoformat())
    return result


def safe_model(value):
    return value if isinstance(value,str) and 0<len(value)<=120 and not any(ord(c)<32 for c in value) else None


def integer(value):
    return value if type(value) is int and 0<=value<=2**53 else None



def private_limits(state_dir):
    out={}
    for filename,key,fields in [('memory-policy.json','memoryLimits',('targetGiB','stopGiB','criticalGiB'))]:
        path=state_dir/filename
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                st=os.fstat(fd)
                import stat
                if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_nlink!=1 or st.st_size>4096:continue
                data=json.loads(os.read(fd,4097))
                vals={k:data[k] for k in fields if type(data.get(k)) in (int,float) and math.isfinite(data[k]) and 0<data[k]<=16}
                if len(vals)==len(fields):out[key]=vals
            finally:os.close(fd)
        except (OSError,ValueError,TypeError):pass
    return out

def snapshot(container, state_dir, now=None):
    now=now or dt.datetime.now(dt.timezone.utc)
    out={'observedAt':now.isoformat(),'runtime':'Ollama','state':'UNAVAILABLE',
         'source':'Ollama local status API and numeric runner timings',
         'reason':'Runtime telemetry unavailable','models':[]}
    out.update(private_limits(state_dir))
    try:
        lines=run([*DOCKER,'inspect','--format',INSPECT,container],limit=8192).splitlines()
        running=lines[0].strip()=='true';env={k:v for line in lines[1:] if '=' in line for k,v in [line.split('=',1)] if k in KEYS}
        out['running']=running
        if len(lines)>1 and re.fullmatch(r'[0-9]+ [0-9]+',lines[1].strip()):
            cap,cpu=(int(x) for x in lines[1].split())
            out['ramLimitBytes']=integer(cap)
            out['cpuLimit']=cpu/1e9 if cpu<=2**53 else None
        out['configuredContext']=integer(int(env['OLLAMA_CONTEXT_LENGTH'])) if env.get('OLLAMA_CONTEXT_LENGTH','').isdigit() else None
        out['cacheType']=env.get('OLLAMA_KV_CACHE_TYPE') if env.get('OLLAMA_KV_CACHE_TYPE') in ('f16','q8_0','q4_0') else None
        out['flashAttention']=env.get('OLLAMA_FLASH_ATTENTION') in ('1','true') if 'OLLAMA_FLASH_ATTENTION' in env else None
        if not running:out['reason']='Ollama is stopped';return out
        loaded=api(container,'ps').get('models',[])
        if not isinstance(loaded,list) or len(loaded)>32:raise ValueError('Invalid model status')
        version=api(container,'version').get('version')
        out['version']=version if isinstance(version,str) and re.fullmatch(r'[A-Za-z0-9.+_-]{1,60}',version) else None
        installed=api(container,'tags').get('models',[])
        if isinstance(installed,list):
            out['models']=[{'model':safe_model(m.get('name')),'sizeBytes':integer(m.get('size'))}
                           for m in installed[:32] if isinstance(m,dict) and safe_model(m.get('name'))]
        if not loaded:out['reason']='No model is currently loaded';return out
        if len(loaded)!=1:out['reason']='Multiple loaded models; request timings cannot be attributed safely';return out
        model=loaded[0]
        out.update(model=safe_model(model.get('name')),loadedContext=integer(model.get('context_length')),
                   modelBytes=integer(model.get('size')),vramBytes=integer(model.get('size_vram')),
                   state='AVAILABLE',quantization=model.get('details',{}).get('quantization_level'),
                   residency='GPU + system RAM' if type(model.get('size_vram')) is int and type(model.get('size')) is int and 0<model['size_vram']<model['size'] else 'GPU' if model.get('size_vram') else 'CPU',
                   reason='Latest completed request; throughput is generation time, not wall time')
        try:
            logs=run([*DOCKER,'logs','--since','15m','--tail','1500','--timestamps',container])
            out.update(timings(logs,now))
        except (ValueError,OSError,subprocess.TimeoutExpired):out['reason']='Model loaded; runner timings unavailable'
        if out.get('occupiedContext') is not None and out.get('loadedContext') is not None and out['occupiedContext']>out['loadedContext']:
            out.pop('occupiedContext');out.pop('occupiedContextObservedAt',None)

    except (ValueError,OSError,subprocess.TimeoutExpired,json.JSONDecodeError):pass
    return out


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['snapshot'])
    parser.add_argument('--container',default=f'mint-local-ai-{os.getuid()}-ollama')
    parser.add_argument('--state-dir',type=Path,default=Path.home()/'.local/share/mint-local-agent-v1')
    args=parser.parse_args()
    if not NAME.fullmatch(args.container):parser.error('Invalid container name')
    print(json.dumps(snapshot(args.container,args.state_dir),allow_nan=False))


if __name__=='__main__':main()
