#!/usr/bin/env python3
"""Shared, model-specific context choices for the local AI launchers. No inference on discovery."""
import argparse
import copy
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

STATE = Path.home()/'.local/share/mint-local-agent-v1'
BASE = f'mint-local-ai-{os.getuid()}'
DEFAULT_MODEL = 'qwen3.6:27b-q4_K_M'
LEGACY_CONTEXT = 8192
MAXIMUM_CONTEXT = 1048576
PRESETS = (4096, 8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576)
# Recommended maximum context per catalog model.
# Used as the default when Ollama cannot auto-discover the limit.
from agent_models import CATALOG
MODEL_REC_MAX = {model: profile[3] for model,profile in CATALOG.items()}

DOCKER = ['docker', '--host', 'unix:///var/run/docker.sock']
ENV = {k:v for k,v in os.environ.items() if k not in ('DOCKER_HOST','DOCKER_CONTEXT')}


def integer(value):
    if isinstance(value, bool) or not re.fullmatch(r'[1-9][0-9]{0,6}', str(value)):
        raise ValueError('Enter a whole number of tokens.')
    result = int(value)
    if not 1024 <= result <= MAXIMUM_CONTEXT:
        raise ValueError(f'Context must be between 1024 and {MAXIMUM_CONTEXT} tokens.')
    return result


def ask(prompt, *, input_fn=input, output=sys.stderr):
    # Callers redirect stdout to capture only the numeric selection.
    print(prompt, end='', file=output, flush=True)
    return input_fn('')


def model_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}', value):
        raise ValueError('Invalid local model name.')
    return value


def finite_read(path, maximum=1048576):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.getuid() or meta.st_size > maximum:
            raise ValueError('Unsafe or oversized local AI settings file.')
        data = os.read(fd, maximum + 1)
        if len(data) > maximum:
            raise ValueError('Local AI settings file is too large.')
        return data.decode('utf-8')
    finally:
        os.close(fd)


def safe_parent(path):
    current = Path(path.anchor)
    for part in path.parent.parts[1:]:
        current /= part
        meta = current.lstat()
        if not stat.S_ISDIR(meta.st_mode) or stat.S_ISLNK(meta.st_mode):
            raise ValueError('Settings path contains an unsafe parent.')
    if path.parent.stat().st_uid != os.getuid():
        raise ValueError('Settings parent is not owned by this user.')


def write_json(path, value):
    safe_parent(path)
    if path.exists() or path.is_symlink():
        finite_read(path)
    fd, temporary = tempfile.mkstemp(prefix='.context-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def settings():
    try:
        data = json.loads(finite_read(STATE/'context.json'))
    except FileNotFoundError:
        return {'version': 1, 'models': {}}
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('models'), dict):
        raise ValueError('Invalid context settings; inspect context.json.')
    if len(data['models']) > 128:
        raise ValueError('Too many context profiles.')
    for name, profile in data['models'].items():
        model_name(name)
        if not isinstance(profile, dict): raise ValueError('Invalid context profile.')
        tokens, maximum = integer(profile.get('tokens')), integer(profile.get('maximum'))
        if tokens > maximum: raise ValueError('Saved context exceeds its recorded model limit.')
    if 'selectedModel' in data: model_name(data['selectedModel'])
    return data


def selected_model(data=None):
    data = settings() if data is None else data
    if data.get('selectedModel'): return model_name(data['selectedModel'])
    try:
        values = finite_read(STATE/'model.tsv', 4096).strip().split('\t')
        return model_name(values[2] if len(values) > 2 and values[2] else values[0])
    except FileNotFoundError:
        return DEFAULT_MODEL


def context_for(model=None):
    data = settings(); model = model_name(model or selected_model(data))
    return model, data['models'].get(model, {}).get('tokens', LEGACY_CONTEXT)


def docker(*args, timeout=30, input=None):
    result = subprocess.run(DOCKER + list(args), env=ENV, text=True, input=input,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if result.returncode: raise RuntimeError(f'Docker {args[0]} failed: {result.stderr.strip()[:500]}')
    return result.stdout.strip()


def owned_container(name):
    owner = finite_read(STATE/'owner', 64).strip()
    if not re.fullmatch(r'[0-9a-f]{32}', owner): raise ValueError('Invalid installation ownership.')
    obj = json.loads(docker('container', 'inspect', name))[0]
    if (obj.get('Config', {}).get('Labels') or {}).get('io.local.mint-agent.owner') != owner:
        raise ValueError('Container ownership mismatch.')
    return obj


def reported_limit(payload):
    info = payload.get('model_info') or {}
    architecture = info.get('general.architecture')
    value = info.get(str(architecture) + '.context_length') if isinstance(architecture, str) else None
    if value is None:
        candidates = [v for k,v in info.items() if k.endswith('.context_length')]
        if len(candidates) == 1: value = candidates[0]
    try: return integer(value)
    except ValueError: return None


def discover(model):
    obj = owned_container(BASE+'-ollama')
    if not obj['State']['Running']: return None
    # Ollama's native show is metadata-only and never loads model weights.
    output = docker('exec', obj['Id'], 'ollama', 'show', model)
    match = re.search(r'^\s*context length\s+(\d+)\s*$', output, re.M)
    return integer(match[1]) if match else None


def choose(model, requested=None, manual_maximum=None, *, input_fn=input, output=sys.stderr, discovered=None):
    model = model_name(model)
    maximum = discovered
    source = 'ollama-model-metadata'
    print(f'Model: {model}', file=output)
    if maximum is None:
        # Try catalog recommendation before falling through to user input
        catalog_max = MODEL_REC_MAX.get(model)
        if catalog_max is not None and manual_maximum is None:
            print(f'Using catalog-recommended maximum: {catalog_max:,} tokens.', file=output)
            print(f'(Ollama discovery unavailable; you can override with --max-context.)', file=output)
            maximum = catalog_max
            source = 'catalog-recommendation'
        elif catalog_max is not None:
            # User provided manual_maximum — validate against catalog recommendation
            if integer(manual_maximum) > catalog_max:
                print(f'WARNING: {manual_maximum:,} exceeds catalog recommendation of {catalog_max:,}.', file=output)
            maximum = integer(manual_maximum)
            source = 'user-verified-limit'
        else:
            print(f'Model context limit is UNKNOWN.', file=output)
            print(f'Look up this exact model name or ask an AI for its supported context:', file=output)
            print(f'  → "{model}"', file=output)
            if manual_maximum is None:
                if not sys.stdin.isatty():
                    raise ValueError(f'Unknown model limit for {model}. Supply --max-context TOKENS after verifying the model documentation.')
                manual_maximum = ask('Verified maximum context (tokens), or q to cancel: ', input_fn=input_fn, output=output)
            if str(manual_maximum).lower() == 'q': raise ValueError('Cancelled; no context changed.')
            maximum = integer(manual_maximum); source = 'user-verified-limit'
    else:
        maximum = integer(maximum)
        if manual_maximum is not None and integer(manual_maximum) > maximum:
            raise ValueError('Manual limit cannot exceed the model-reported maximum.')
    options = sorted(set([n for n in PRESETS if n <= maximum] + [maximum]))
    print(f'Maximum: {maximum:,} tokens ({source}). RAM/VRAM may limit what actually fits.', file=output)
    print('Context choices:', file=output)
    for i,n in enumerate(options,1): print(f'  {i}  {n:,} tokens',file=output)
    data = settings()
    previous = data['models'].get(model, {}).get('tokens')
    default = previous if previous and previous <= maximum else min(65536, maximum)
    if requested is None:
        if not sys.stdin.isatty(): raise ValueError('Choose a context explicitly: context TOKENS [--model MODEL].')
        raw = ask(f'Context [option number or tokens; Enter = {default}; q = cancel]: ', input_fn=input_fn, output=output).strip()
        if raw.lower() == 'q': raise ValueError('Cancelled; no context changed.')
        requested = options[int(raw)-1] if raw.isdigit() and 1 <= int(raw) <= len(options) else raw or default
    tokens = integer(requested)
    if tokens > maximum: raise ValueError(f'{tokens:,} exceeds {model}\'s maximum of {maximum:,}.')
    data['selectedModel'] = model
    data['models'][model] = {'tokens': tokens, 'maximum': maximum, 'limitSource': source}
    write_json(STATE/'context.json', data)
    print(f'Saved: {model} — {tokens:,} tokens. Actual residency must still be verified.', file=output)
    return tokens


def patch_opencode(config, model, tokens):
    config = copy.deepcopy(config)
    config['model'] = 'ollama/' + model
    provider = config.setdefault('providers', {}).setdefault('ollama', {})
    provider.setdefault('settings', {})['baseURL'] = 'http://ollama:11434/v1'
    definition = provider.setdefault('models', {}).setdefault(model, {'modelID': model, 'name': model})
    definition.setdefault('limit', {}).update(context=tokens, output=min(4096, tokens//2))
    return config


def sync_clients(model, tokens):
    path = STATE/'opencode/opencode.json'
    if path.exists(): write_json(path, patch_opencode(json.loads(finite_read(path)), model, tokens))
    obj = owned_container(BASE+'-claw')
    if not obj['State']['Running']:
        raise RuntimeError('OpenClaw is stopped; start AI before synchronizing its context.')
    script = r"""
const fs=require('node:fs');const file='/home/node/.openclaw/openclaw.json';
const fd=fs.openSync(file,fs.constants.O_RDONLY|fs.constants.O_NOFOLLOW|fs.constants.O_NONBLOCK);
let config;try{const st=fs.fstatSync(fd);if(!st.isFile()||st.nlink!==1||st.size>1048576)throw Error('Unsafe OpenClaw config');config=JSON.parse(fs.readFileSync(fd,'utf8'));}finally{fs.closeSync(fd);}
const original=JSON.stringify(config);const model=process.argv[1],ctx=Number(process.argv[2]);
const provider=config.models?.providers?.ollama;if(!provider||!Array.isArray(provider.models))throw Error('Missing local Ollama provider');
let definition=provider.models.find(m=>m.id===model);if(!definition){definition={id:model,name:model,reasoning:true,input:['text'],cost:{input:0,output:0,cacheRead:0,cacheWrite:0}};provider.models.push(definition);}
Object.assign(definition,{contextWindow:ctx,contextTokens:ctx,maxTokens:Math.min(4096,Math.floor(ctx/2)),params:{...definition.params,num_ctx:ctx}});
config.agents.defaults.model.primary='ollama/'+model;
if(JSON.stringify(config)===original){console.log('OPENCLAW_CONTEXT_CHANGED=0');process.exit(0);}
const temp=file+'.context-'+process.pid;const out=fs.openSync(temp,fs.constants.O_WRONLY|fs.constants.O_CREAT|fs.constants.O_EXCL|fs.constants.O_NOFOLLOW,0o600);
try{fs.writeFileSync(out,JSON.stringify(config,null,2)+'\n');fs.fsyncSync(out);}finally{fs.closeSync(out);}fs.renameSync(temp,file);
console.log('OPENCLAW_CONTEXT_CHANGED=1');
"""
    print(docker('exec', '-u', 'node', obj['Id'], 'node', '-e', script, model, str(tokens)))
    print(f'OpenCode context saved: {tokens:,}. Cline is applied by restrict-agent.sh context.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['get','choose','sync','limits'])
    parser.add_argument('tokens', nargs='?')
    parser.add_argument('--model'); parser.add_argument('--max-context')
    parser.add_argument('--field', choices=['model','tokens','json'], default='tokens')
    args = parser.parse_args()
    model, tokens = context_for(args.model)
    if args.command == 'choose':
        if args.model is None and sys.stdin.isatty():
            try:
                obj=owned_container(BASE+'-ollama')
                lines=docker('exec',obj['Id'],'ollama','list').splitlines()[1:]
                names=[line.split()[0] for line in lines if line.split()][:128]
            except (RuntimeError, ValueError, subprocess.TimeoutExpired): names=[]
            if names:
                print('Installed local models:',file=sys.stderr)
                for i,name in enumerate(names,1): print(f'  {i}  {name}',file=sys.stderr)
                chosen=ask(f'Model [Enter = {model}; number or exact name; q = cancel]: ').strip()
                if chosen.lower()=='q': raise ValueError('Cancelled; no context changed.')
                if chosen.isdigit() and 1 <= int(chosen) <= len(names): model=names[int(chosen)-1]
                elif chosen: model=model_name(chosen)
        try: maximum = discover(model)
        except (RuntimeError, ValueError, subprocess.TimeoutExpired): maximum = None
        tokens = choose(model, args.tokens, args.max_context, discovered=maximum)
        print(tokens)
    elif args.command == 'get':
        print(model if args.field=='model' else json.dumps({'model':model,'tokens':tokens}) if args.field=='json' else tokens)
    elif args.command == 'limits':
        data=settings(); print(json.dumps({name:profile['tokens'] for name,profile in data['models'].items()},separators=(',',':')))
    elif args.command == 'sync': sync_clients(model, tokens)

if __name__ == '__main__':
    try: main()
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
        print('ERROR: '+str(exc), file=sys.stderr); sys.exit(1)
