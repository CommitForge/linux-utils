#!/usr/bin/env python3
"""Manage a free local CPU speech service; private settings/models stay outside Git."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

HERE=Path(__file__).resolve().parent
STATE=Path(os.environ.get("XDG_DATA_HOME",str(Path.home()/".local/share")))/"linux-utils-piper"
DOCKER=["docker","--host","unix:///var/run/docker.sock"]
ENV={k:v for k,v in os.environ.items() if k not in {"DOCKER_HOST","DOCKER_CONTEXT"}}

def configuration():
    p=STATE/"settings.json"
    value=json.loads(p.read_text()) if p.exists() else {"voice":"en_US-ljspeech-high","port":10200}
    if set(value)!={"voice","port"} or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",value["voice"]) or type(value["port"]) is not int or not 1024<=value["port"]<=65535:
        raise ValueError("Invalid private Piper settings")
    return value

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,help="Host loopback port, saved on install")
    parser.add_argument("--voice",help="Voice identifier, saved on install; check its model card before choosing another voice")
    sub=parser.add_subparsers(dest="command",required=True)
    for name in ["install","start","stop","status"]:sub.add_parser(name)
    speak=sub.add_parser("speak");speak.add_argument("--text-file",type=Path,required=True);speak.add_argument("--output",type=Path,required=True);speak.add_argument("--speed",type=float,default=1.0)
    args=parser.parse_args()
    if os.getuid()==0:raise ValueError("Run as your ordinary Docker-enabled user")
    settings=configuration()
    if (args.port is not None or args.voice is not None) and args.command!="install":raise ValueError("Change port/voice with install")
    if args.port is not None:settings["port"]=args.port
    if args.voice is not None:settings["voice"]=args.voice
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}",settings["voice"]) or not 1024<=settings["port"]<=65535:raise ValueError("Invalid voice or port")
    url="http://127.0.0.1:"+str(settings["port"])
    if args.command=="speak":
        if args.text_file.stat().st_size>65536:raise ValueError("Text file too large")
        text=args.text_file.read_text();fmt=args.output.suffix.lower().lstrip(".")
        if not text.strip() or len(text)>16000 or fmt not in {"wav","mp3"} or not .6<=args.speed<=1.6:raise ValueError("Use up to16000 characters, speed0.6–1.6, output.wav or output.mp3")
        if args.output.exists():raise ValueError("Output exists; choose a new filename")
        request=urllib.request.Request(url+"/synthesize",data=json.dumps({"text":text,"speed":args.speed,"format":fmt}).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(request,timeout=180) as response:
            if response.headers.get_content_type()!={"wav":"audio/wav","mp3":"audio/mpeg"}[fmt]:raise ValueError("Unexpected speech response")
            audio=response.read(48*1024*1024+1)
        if not audio or len(audio)>48*1024*1024:raise ValueError("Invalid audio size")
        with args.output.open("xb") as out:out.write(audio)
        print("Saved",args.output);return
    env=ENV|{"PIPER_VOICES_DIR":str(STATE/"voices"),"PIPER_UID":str(os.getuid()),"PIPER_GID":str(os.getgid()),"PIPER_PORT":str(settings["port"]),"PIPER_VOICE":settings["voice"]}
    probe=subprocess.run(DOCKER+["compose","version"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    if probe.returncode==0:compose=DOCKER+["compose"]
    elif shutil.which("docker-compose"):compose=["docker-compose","--host","unix:///var/run/docker.sock"]
    else:raise ValueError("Docker Compose is required")
    compose += ["-p","linuxutils-piper-"+str(os.getuid()),"-f",str(HERE/"compose.yml")]
    def run(*cmd):subprocess.run(list(cmd),env=env,check=True)
    if args.command=="install":
        STATE.mkdir(parents=True,exist_ok=True,mode=0o700);(STATE/"voices").mkdir(exist_ok=True)
        run(*compose,"build")
        if not all((STATE/"voices"/(settings["voice"]+suffix)).is_file() for suffix in [".onnx",".onnx.json"]):
            run(*DOCKER,"run","--rm","--user",str(os.getuid())+":"+str(os.getgid()),"--read-only","--tmpfs","/tmp:rw,noexec,nosuid,size=64m","--cap-drop","ALL","--security-opt","no-new-privileges:true","--memory","768m","--cpus","2","-v",str(STATE/"voices")+":/voices","--entrypoint","python","linuxutils/piper-local:1.9.0","-m","piper_tts.download_voices",settings["voice"],"--data-dir","/voices")
        config=STATE/"settings.json"
        with config.open("w") as f:json.dump(settings,f)
        config.chmod(0o600)
        # Speech containers are stateless; voices/settings stay outside them.
        # Explicit recreation also works with legacy Compose1 + newer Docker.
        run(*compose,"stop","piper")
        run(*compose,"rm","-f","piper")
        run(*compose,"up","-d");print("Piper starting:",url,"—",settings["voice"],"— CPU only")
    elif args.command=="start":run(*compose,"up","-d","--no-recreate")
    elif args.command=="stop":run(*compose,"stop")
    else:
        run(*compose,"ps")
        try:
            with urllib.request.urlopen(url+"/health",timeout=5) as response:print(response.read(4096).decode())
        except urllib.error.URLError:print("Speech endpoint not ready")

if __name__=="__main__":
    try:main()
    except (OSError,ValueError,subprocess.CalledProcessError) as error:print("ERROR:",error,file=sys.stderr);sys.exit(1)
