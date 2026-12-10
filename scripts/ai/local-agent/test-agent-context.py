#!/usr/bin/env python3
"""Offline context selection, persistence, relay, and protective migration tests."""
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).parent

def module(name, filename):
    spec=importlib.util.spec_from_file_location(name, ROOT/filename)
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result);return result

ctx=module('context','agent-context.py')
guard=module('guard','agent-protection.py')

class ContextTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.state=Path(temporary.name);self.output=io.StringIO()
        p=patch.object(guard,'STATE',self.state);p.start();self.addCleanup(p.stop)
        p=patch.object(ctx,'STATE',self.state);p.start();self.addCleanup(p.stop)

    def choose(self, model='test:local', requested=65536, maximum=262144, manual=None):
        return ctx.choose(model,requested,manual,output=self.output,discovered=maximum)

    def test_numeric_validation(self):
        for value in (True,False,None,'0','-1','1.5','65536; touch /tmp/x','9'*100,1048577):
            with self.subTest(value=value),self.assertRaises(ValueError):ctx.integer(value)
        self.assertEqual(ctx.integer('65536'),65536)

    def test_metadata_uses_exact_architecture_limit(self):
        self.assertEqual(ctx.reported_limit({'model_info':{'general.architecture':'qwen35','qwen35.context_length':262144,'vision.context_length':4096}}),262144)
        self.assertIsNone(ctx.reported_limit({'model_info':{'one.context_length':65536,'two.context_length':4096}}))
        self.assertIsNone(ctx.reported_limit({'model_info':{'one.context_length':'unknown'}}))

    def test_per_model_choices_survive_and_do_not_mix(self):
        self.choose('first:local',32768,65536);self.choose('second:local',65536)
        self.assertEqual(ctx.context_for('first:local'),('first:local',32768))
        self.assertEqual(ctx.context_for(),('second:local',65536))
        self.assertEqual((self.state/'context.json').stat().st_mode&0o777,0o600)
        self.assertEqual(ctx.settings()['models']['first:local']['maximum'],65536)

    def test_choices_are_filtered_to_reported_limit(self):
        self.choose(requested=32768,maximum=32768)
        self.assertNotIn('65,536',self.output.getvalue())
        with self.assertRaises(ValueError):self.choose(requested=65536,maximum=32768)
        self.assertEqual(ctx.context_for()[1],32768)

    def test_unknown_model_requires_manual_verified_limit(self):
        with patch('sys.stdin.isatty',return_value=False),self.assertRaisesRegex(ValueError,'--max-context'):
            self.choose(maximum=None)
        self.assertIn('test:local',self.output.getvalue())
        self.assertIn('UNKNOWN',self.output.getvalue())
        self.choose(maximum=None,manual=131072)
        self.assertEqual(ctx.settings()['models']['test:local']['limitSource'],'user-verified-limit')

    def test_unknown_model_can_enter_limit_then_context_interactively(self):
        answers=iter(['65536','32768'])
        with patch('sys.stdin.isatty',return_value=True):
            n=ctx.choose('unknown:local',output=self.output,discovered=None,input_fn=lambda _:next(answers))
        self.assertEqual(n,32768)

    def test_interactive_prompt_survives_stdout_redirection(self):
        stdout=io.StringIO(); prompts=[]
        with patch('sys.stdin.isatty',return_value=True), patch('sys.stdout',stdout):
            result=ctx.choose('test:local',output=self.output,discovered=262144,
                input_fn=lambda prompt: prompts.append(prompt) or '65536')
        self.assertEqual(result,65536)
        self.assertEqual(prompts,[''])
        self.assertEqual(stdout.getvalue(),'')
        self.assertIn('Context [option number or tokens;',self.output.getvalue())

    def test_known_metadata_cannot_be_overridden_upwards(self):
        with self.assertRaises(ValueError):self.choose(maximum=32768,manual=65536)
        self.assertFalse((self.state/'context.json').exists())

    def test_cancel_does_not_change_previous_choice(self):
        self.choose(requested=32768)
        before=(self.state/'context.json').read_bytes()
        with patch('sys.stdin.isatty',return_value=True),self.assertRaises(ValueError):
            ctx.choose('test:local',output=self.output,discovered=262144,input_fn=lambda _:'q')
        self.assertEqual((self.state/'context.json').read_bytes(),before)

    def test_config_symlink_and_hardlink_rejected(self):
        outside=self.state/'outside';outside.write_text('{}')
        target=self.state/'context.json';target.symlink_to(outside)
        with self.assertRaises(OSError):ctx.settings()
        target.unlink();target.hardlink_to(outside)
        with self.assertRaises(ValueError):ctx.settings()
        self.assertEqual(outside.read_text(),'{}')

    def test_settings_parent_symlink_rejected_on_write(self):
        other=self.state/'other';other.mkdir();link=self.state/'link';link.symlink_to(other,target_is_directory=True)
        with self.assertRaises(ValueError):ctx.write_json(link/'context.json',{})
        self.assertFalse((other/'context.json').exists())

    def test_invalid_profiles_rejected(self):
        for value in ({'version':2,'models':{}},{'version':1,'models':{'test':{'tokens':65536,'maximum':32768}}}):
            (self.state/'context.json').write_text(json.dumps(value))
            with self.assertRaises(ValueError):ctx.settings()

    def test_opencode_updates_only_model_context_preserving_permissions(self):
        config={'model':'ollama/old','providers':{'ollama':{'models':{'old':{'limit':{'context':8192}}}}},'permissions':[{'effect':'ask'}],'unrelated':{'keep':True}}
        result=ctx.patch_opencode(config,'new:local',65536)
        self.assertEqual(result['providers']['ollama']['models']['new:local']['limit']['context'],65536)
        self.assertEqual(result['permissions'],config['permissions']);self.assertEqual(result['unrelated'],config['unrelated'])
        self.assertEqual(config['model'],'ollama/old')

    def test_protection_context_variable_keeps_other_guards_fixed(self):
        env=dict(guard.SETTINGS);env['OLLAMA_CONTEXT_LENGTH']='65536'
        obj={'Config':{'Env':[f'{k}={v}' for k,v in env.items()]}}
        self.assertTrue(guard.config_ok(obj))
        env['OLLAMA_GPU_OVERHEAD']='0';obj['Config']['Env']=[f'{k}={v}' for k,v in env.items()]
        self.assertFalse(guard.config_ok(obj))
        env['OLLAMA_GPU_OVERHEAD']=guard.SETTINGS['OLLAMA_GPU_OVERHEAD'];env['OLLAMA_CONTEXT_LENGTH']='unlimited'
        obj['Config']['Env']=[f'{k}={v}' for k,v in env.items()];self.assertFalse(guard.config_ok(obj))

class RelayTests(unittest.TestCase):
    def request(self,path,payload=None,method='POST',contexts=None):
        script=(ROOT/'inference-relay.js').read_text()
        # Execute the real relay code with mocked HTTP streams; no sockets or Docker.
        runner=r'''
const fs=require('node:fs'),vm=require('node:vm');const input=JSON.parse(fs.readFileSync(0,'utf8'));
let handler,upstream=null;const callbacks={};
const http={createServer(h){handler=h;return{listen(){}};},request(options){upstream={options};return{setTimeout(){},on(){},end(body){upstream.body=JSON.parse(body.toString());},destroy(){}};}};
vm.runInNewContext(input.script,{require(n){if(n==='node:http')return http;throw Error(n);},process:{env:{MINT_AI_CONTEXT_LIMITS:JSON.stringify(input.contexts)}},Buffer,console});
const result={};const req={method:input.method,url:input.path,resume(){},on(event,fn){callbacks[event]=fn;}};
const res={headersSent:false,destroyed:false,writableFinished:false,once(){},writeHead(status){result.status=status;this.headersSent=true;},end(body){result.error=JSON.parse(body).error;},destroy(){}};
handler(req,res);if(callbacks.data)callbacks.data(Buffer.from(JSON.stringify(input.payload)));if(callbacks.end)callbacks.end();result.upstream=upstream;console.log(JSON.stringify(result));
'''
        result=subprocess.run(['node','-e',runner],input=json.dumps({'script':script,'path':path,'payload':payload,'method':method,'contexts':contexts or {'test:local':65536}}),text=True,capture_output=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr);return json.loads(result.stdout)

    def test_native_inference_has_selected_context_without_silent_old_cap(self):
        for endpoint in ('/api/chat','/api/generate'):
            result=self.request(endpoint,{'model':'test:local'})
            self.assertEqual(result['upstream']['body']['options']['num_ctx'],65536)
            result=self.request(endpoint,{'model':'test:local','options':{'num_ctx':32768}})
            self.assertEqual(result['upstream']['body']['options']['num_ctx'],32768)

    def test_over_limit_and_malformed_requests_rejected_not_silently_clamped(self):
        for value in (131072,'65536',-1,None):
            result=self.request('/api/chat',{'model':'test:local','options':{'num_ctx':value}})
            self.assertEqual(result['status'],400);self.assertIsNone(result['upstream'])

    def test_other_model_needs_explicit_context_configuration(self):
        result=self.request('/api/chat',{'model':'unknown:local'})
        self.assertEqual(result['status'],409);self.assertIn('unknown:local',result['error']);self.assertIsNone(result['upstream'])

    def test_limits_are_model_specific(self):
        result=self.request('/api/chat',{'model':'small:local'},contexts={'small:local':4096,'test:local':65536})
        self.assertEqual(result['upstream']['body']['options']['num_ctx'],4096)

    def test_openai_compatibility_requires_configured_model(self):
        self.assertIsNotNone(self.request('/v1/chat/completions',{'model':'test:local'})['upstream'])
        self.assertEqual(self.request('/v1/chat/completions',{'model':'unknown:local'})['status'],409)

    def test_metadata_allowed_but_management_still_denied(self):
        self.assertIsNotNone(self.request('/api/show',{'model':'unknown:local'})['upstream'])
        for path in ('/api/pull','/api/create','/api/delete','/v1/models/unsafe'):
            self.assertEqual(self.request(path,{})['status'],403)

class MigrationTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        p=patch.object(guard,'STATE',Path(temporary.name));p.start();self.addCleanup(p.stop)

    def scenario(self, *, reject_new=False, current_context=8192, selected_context=65536, current_allocator=7, target=2, accelerator="amd"):
        import copy
        (guard.STATE/'memory-policy.json').write_text(json.dumps({**guard.DEFAULT_MEMORY,'targetGiB':target}))
        owner='a'*32; old_id='1'*64; claw_id='2'*64; new_id='3'*64
        base=guard.BASE; net=base+'-private'; volume=base+'-models'
        env={'OLLAMA_HOST':'0.0.0.0:11434','OLLAMA_NO_CLOUD':'1','OLLAMA_KEEP_ALIVE':'5m',**guard.SETTINGS,'OLLAMA_CONTEXT_LENGTH':str(current_context),'OLLAMA_GPU_OVERHEAD':str(current_allocator*guard.GIB),'LLAMA_ARG_FIT_TARGET':str(current_allocator*1024)}
        old={'Id':old_id,'Name':'/'+base+'-ollama','Image':'sha256:'+'f'*64,
             'Config':{'Labels':{guard.LABEL:owner},'Env':[k+'='+v for k,v in env.items()],'Entrypoint':['/bin/ollama'],'Cmd':['serve']},
             'State':{'Running':False},'Mounts':[{'Type':'volume','Name':volume,'Destination':'/root/.ollama'}],
             'NetworkSettings':{'Networks':{net:{}}},'HostConfig':{'Privileged':False,'Binds':None,'PortBindings':{},'RestartPolicy':{'Name':'no'},
             'Devices':[{'PathOnHost':d,'PathInContainer':d,'CgroupPermissions':'rwm'} for d in ['/dev/kfd','/dev/dri']], 'GroupAdd':['100'],'NanoCpus':8000000000,'Memory':32*guard.GIB,'MemorySwap':32*guard.GIB}}
        if accelerator != 'amd':
            profile=guard.STATE/'backend.json';profile.write_text(json.dumps({'version':1,'backend':accelerator}));profile.chmod(0o600)
            old['HostConfig']['Devices']=[];old['HostConfig']['GroupAdd']=[]
            if accelerator=='nvidia':old['HostConfig']['DeviceRequests']=[{'Driver':'nvidia','Count':-1,'DeviceIDs':None,'Capabilities':[['gpu']],'Options':{}}]
        claw={'Id':claw_id,'Name':'/'+base+'-claw','Config':{'Labels':{guard.LABEL:owner}},'State':{'Running':False}}
        objects={old_id:old,claw_id:claw};calls=[]
        def pair(_):
            target=next(o for o in objects.values() if o['Name']=='/'+base+'-ollama')
            return [target,claw]
        def docker(*args,**kw):
            calls.append(args)
            if args[:2]==('volume','inspect'):return json.dumps([{'Labels':{guard.LABEL:owner}}])
            if args[:2]==('network','inspect'):return json.dumps([{'Labels':{guard.LABEL:owner},'Internal':True,'Options':{'com.docker.network.bridge.gateway_mode_ipv4':'isolated'}}])
            if args[:2]==('image','inspect'):return json.dumps([{'Config':{'Entrypoint':['/bin/ollama'],'Cmd':['serve'],'Env':[]}}])
            if args[:2]==('ps','-a'):return base+'-ollama\n'+base+'-claw'
            if args[0]=='create':
                new=copy.deepcopy(old);new.update(Id=new_id,Name='/'+args[args.index('--name')+1]);new['Config']['Env']=[args[j+1] for j,v in enumerate(args) if v=='-e']
                if reject_new:new['Config']['Env']=[v for v in new['Config']['Env'] if not v.startswith('OLLAMA_GPU_OVERHEAD=')]
                objects[new_id]=new;return new_id
            if args[:2]==('container','inspect'):
                key=args[2];o=objects.get(key) or next((o for o in objects.values() if o['Name']=='/'+key),None)
                if o is None:raise RuntimeError('not found')
                return json.dumps([o])
            if args[0]=='rename':objects[args[1]]['Name']='/'+args[2];return ''
            if args[0]=='rm':
                o=objects.get(args[1]) or next(o for o in objects.values() if o['Name']=='/'+args[1]);objects.pop(o['Id']);return ''
            raise AssertionError(args)
        with patch.object(guard,'inspect_pair',side_effect=pair),patch.object(guard,'docker',side_effect=docker),patch.object(guard.signal,'signal'),patch('sys.stdout',new=io.StringIO()):
            if reject_new:
                with self.assertRaises(RuntimeError):guard.upgrade(owner,32768,8,selected_context)
            else:guard.upgrade(owner,32768,8,selected_context)
        return objects,calls,old_id,new_id

    def test_nvidia_and_cpu_migration_keep_only_the_selected_accelerator_access(self):
        for accelerator in ('nvidia','cpu'):
            with self.subTest(accelerator=accelerator):
                objects,calls,old,new=self.scenario(accelerator=accelerator)
                create=next(call for call in calls if call[0]=='create')
                self.assertNotIn('--device',create);self.assertNotIn('--group-add',create)
                self.assertEqual('--gpus' in create,accelerator=='nvidia')
                if accelerator=='nvidia':self.assertEqual(create[create.index('--gpus')+1],'all')
                self.assertNotIn(old,objects);self.assertIn(new,objects)
                (guard.STATE/'backend.json').unlink()

    def test_context_migration_keeps_caps_network_devices_and_model_volume(self):
        objects,calls,old,new=self.scenario()
        self.assertNotIn(old,objects);self.assertIn(new,objects)
        self.assertEqual(dict(x.split('=',1) for x in objects[new]['Config']['Env'])['OLLAMA_CONTEXT_LENGTH'],'65536')
        create=next(c for c in calls if c[0]=='create')
        self.assertEqual(create[create.index('--memory')+1],'32768m')
        self.assertEqual(create[create.index('--memory-swap')+1],'32768m')
        self.assertIn('type=volume,src='+guard.BASE+'-models,dst=/root/.ollama',create)
        self.assertIn('no-new-privileges',create);self.assertNotIn('--publish',create)

    def test_allocator_migration_preserves_large_context_and_security(self):
        objects,calls,old,new=self.scenario(current_context=262144,selected_context=262144,current_allocator=8)
        env=dict(x.split('=',1) for x in objects[new]['Config']['Env'])
        self.assertEqual(env['OLLAMA_CONTEXT_LENGTH'],'262144')
        self.assertEqual(env['OLLAMA_GPU_OVERHEAD'],str(7*guard.GIB))
        self.assertEqual(env['LLAMA_ARG_FIT_TARGET'],'7168')
        create=next(c for c in calls if c[0]=='create')
        self.assertEqual(create[create.index('--cpus')+1],'8')
        self.assertEqual(create[create.index('--memory')+1],'32768m')
        self.assertEqual(create[create.index('--network')+1],guard.BASE+'-private')
        self.assertIn('no-new-privileges',create)
        self.assertIn('ALL',create);self.assertNotIn('--privileged',create)
        self.assertNotIn('--publish',create);self.assertNotIn('--volume',create)

    def test_custom_allocator_transitions_are_migratable(self):
        for target, allocator in ((4,9),(2,7)):
            with self.subTest(target=target):
                objects,calls,old,new=self.scenario(current_context=262144,selected_context=262144,current_allocator=6,target=target)
                self.assertNotIn(old,objects);self.assertIn(new,objects)
                env=dict(x.split('=',1) for x in objects[new]['Config']['Env'])
                self.assertEqual(env['OLLAMA_GPU_OVERHEAD'],str(allocator*guard.GIB))
                self.assertEqual(env['LLAMA_ARG_FIT_TARGET'],str(allocator*1024))
                self.assertEqual(env['OLLAMA_CONTEXT_LENGTH'],'262144')
                self.assertTrue(guard.desired_config(objects[new]))

    def test_rejected_new_container_rolls_back_without_removing_original(self):
        objects,calls,old,new=self.scenario(reject_new=True)
        self.assertIn(old,objects);self.assertNotIn(new,objects)
        self.assertEqual(objects[old]['Name'],'/'+guard.BASE+'-ollama')

    def test_same_context_is_idempotent(self):
        objects,calls,old,new=self.scenario(current_context=65536)
        self.assertIn(old,objects);self.assertFalse(any(c[0]=='create' for c in calls))

if __name__=='__main__':unittest.main(verbosity=2)
