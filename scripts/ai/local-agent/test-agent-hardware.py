#!/usr/bin/env python3
"""Synthetic backend discovery and GPU migration access boundaries."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import agent_hardware as hardware


class BackendTests(unittest.TestCase):
    def test_legacy_backend_and_private_selected_file(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(hardware.backend(root),'amd')
            target=Path(root)/'backend.json'
            target.write_text('{"version":1,"backend":"cpu"}');target.chmod(0o600)
            self.assertEqual(hardware.backend(root),'cpu')
            target.chmod(0o644)
            with self.assertRaises(ValueError):hardware.backend(root)
            target.unlink();target.symlink_to('outside')
            with self.assertRaises(OSError):hardware.backend(root)

    def test_invalid_profiles_are_not_defaulted(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/'backend.json'
            for profile in ({'version':True,'backend':'amd'},{'version':2,'backend':'cpu'},{'version':1,'backend':'arbitrary'},{'version':1,'backend':'cpu','extra':1}):
                p.write_text(json.dumps(profile));p.chmod(0o600)
                with self.subTest(profile=profile), self.assertRaises(ValueError):hardware.backend(root)

    def test_nvidia_whole_system_free_counters_and_malformed_rejection(self):
        self.assertEqual(hardware.nvidia_vram('GPU-12345678, 24576, 1024\n'),[('GPU-12345678',23*hardware.GIB)])
        for data in ('','GPU-12345678, 24, 25','GPU-12345678, unknown, 2','GPU-12345678, 0, 0','GPU-12345678, 24, -2','GPU-12345678, 24, 2, extra','GPU-12345678, 24, 2\nGPU-12345678, 24, 2'):
            with self.subTest(data=data),self.assertRaises(ValueError):hardware.nvidia_vram(data)

    def test_gpu_access_shapes_are_strict_and_cpu_has_no_access(self):
        amd={'Devices':[{'PathOnHost':d,'PathInContainer':d,'CgroupPermissions':'rwm'} for d in ['/dev/kfd','/dev/dri']], 'GroupAdd':['100']}
        self.assertIn('/dev/kfd:/dev/kfd:rwm',hardware.gpu_args(amd,'amd'))
        request={'Driver':'nvidia','Count':-1,'DeviceIDs':None,'Capabilities':[['gpu']],'Options':{}}
        self.assertEqual(hardware.gpu_args({'DeviceRequests':[request]},'nvidia'),['--gpus','all'])
        self.assertEqual(hardware.gpu_args({},'cpu'),[])
        for selected,host in [('cpu',amd),('cpu',{'DeviceRequests':[request]}),('nvidia',amd),('amd',{}),('nvidia',{'DeviceRequests':[{**request,'Capabilities':[['gpu','compute']]}]}),('nvidia',{'DeviceRequests':[request], 'Devices':[{}]}),('cpu',{'DeviceCgroupRules':['c *:* rwm']})]:
            with self.subTest(selected=selected,host=host),self.assertRaises(ValueError):hardware.gpu_args(host,selected)

    def test_nvidia_requires_container_runtime_without_creating_containers(self):
        import subprocess
        with patch.object(hardware,'detect',return_value={'nvidiaAvailable':True}),patch.object(hardware.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'{"runc":{}}','')) as run:
            with self.assertRaisesRegex(ValueError,'Container Toolkit'):hardware.check('nvidia')
            self.assertEqual(run.call_args.args[0][-3:],['info','--format','{{json .Runtimes}}'])
        with patch.object(hardware,'detect',return_value={'nvidiaAvailable':True}),patch.object(hardware.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'{"nvidia":{}}','')):
            self.assertEqual(hardware.check('nvidia'),'nvidia')

    def test_cpu_guard_keeps_ram_telemetry_without_gpu_counters(self):
        spec=importlib.util.spec_from_file_location('portable_guard',Path(__file__).with_name('agent-protection.py'))
        guard=importlib.util.module_from_spec(spec);spec.loader.exec_module(guard)
        with patch.object(guard,'backend',return_value='cpu'),patch.object(guard.pathlib.Path,'read_text',return_value='MemAvailable: 10000000 kB\nMemTotal: 20000000 kB\n'):
            ram,gpus=guard.readings()
        self.assertEqual(ram,10000000*1024);self.assertEqual(gpus,[])
        self.assertTrue(any(row[0]=='ram-target' for row in guard.conditions(5*guard.GIB,[],16*guard.GIB)))


class CatalogEntrypointTests(unittest.TestCase):
    def test_manager_uses_shared_catalog_from_any_working_directory(self):
        import os,re,subprocess
        root=Path(__file__).parent
        source=(root/'manage-agent.sh').read_text()
        function=re.search(r'model_spec\(\) \{\n.*?\n\}',source,re.S)[0]
        env={**os.environ,'HERE':str(root)}
        with tempfile.TemporaryDirectory() as work:
            result=subprocess.run(['bash','-c',function+'\nmodel_spec "$1"','test','qwen4:35b-a3b-q4_K_M'],cwd=work,env=env,capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout.strip(),'2590105c1e3f 37 28')

    def test_installer_help_does_not_access_docker(self):
        import os,subprocess
        root=Path(__file__).parent
        result=subprocess.run(['bash',str(root/'install-agent.sh'),'--help'],capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('--backend auto|amd|nvidia|cpu',result.stdout)

if __name__=='__main__':unittest.main()
