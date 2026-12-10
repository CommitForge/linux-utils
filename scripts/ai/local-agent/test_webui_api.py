"""Exercise update failure boundaries without changing a Docker deployment."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('webui_api', Path(__file__).with_name('webui-api.py'))
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class WebuiAdapterTest(unittest.TestCase):
    def invoke(self, action, command, report=None):
        with tempfile.TemporaryDirectory() as directory:
            compose = Path(directory) / 'compose.yml'
            compose.write_text('services: {}\n')
            args = ['webui-api.py', '--compose-file', str(compose), action]
            with patch.object(api.os, 'getuid', return_value=1000), patch.object(api.sys, 'argv', args), \
                    patch.object(api.shutil, 'which', return_value='/usr/bin/docker-compose'), \
                    patch.object(api, 'command', side_effect=command), \
                    patch.object(api, 'update_check', return_value=report), contextlib.redirect_stdout(io.StringIO()):
                api.main()

    def test_failed_pull_keeps_running_container(self):
        calls = []
        def native(argv, *args, **kwargs):
            calls.append(argv)
            if 'pull' in argv:
                raise ValueError('download failed')
        with self.assertRaisesRegex(ValueError, 'download failed'):
            self.invoke('update', native, {'updateAvailable': True, 'image': 'registry/app:stable'})
        self.assertEqual(len(calls), 1)
        self.assertIn('pull', calls[0])

    def test_changed_registry_tag_refuses_activation(self):
        calls = []
        def native(argv, *args, **kwargs):
            calls.append(argv)
            return 'sha256:changed' if 'inspect' in argv else ''
        with self.assertRaisesRegex(ValueError, 'tag changed'):
            self.invoke('update', native, {'updateAvailable': True, 'image': 'registry/app:stable', 'availableImageId': 'sha256:expected'})
        self.assertFalse(any('up' in argv for argv in calls))

    def test_verified_pull_activates_only_webui_service(self):
        calls = []
        def native(argv, *args, **kwargs):
            calls.append(argv)
            return 'sha256:expected' if 'inspect' in argv else ''
        with patch.object(api, 'inspect', return_value={'state': 'running'}):
            self.invoke('update', native, {'updateAvailable': True, 'image': 'registry/app:stable', 'availableImageId': 'sha256:expected'})
        self.assertEqual(calls[-1][-4:], ['up', '-d', '--no-deps', 'open-webui'])
        self.assertFalse(any('down' in argv for argv in calls))

    def test_current_image_does_not_restart_or_download(self):
        def forbidden(*args, **kwargs):
            self.fail('Current image must not change the deployment')
        self.invoke('update', forbidden, {'updateAvailable': False})

    def test_update_check_uses_matching_platform_config_digest(self):
        remote = [
            {'Descriptor': {'platform': {'os': 'linux', 'architecture': arch}},
             'SchemaV2Manifest': {'config': {'digest': digest}}}
            for arch, digest in [('arm64', 'sha256:other'), ('amd64', 'sha256:new')]
        ]
        def native(argv, *args, **kwargs):
            return json.dumps([{'Os': 'linux', 'Architecture': 'amd64'}] if argv[1] == 'image' else remote)
        with patch.object(api, 'inspect', return_value={'image': 'registry/app:stable', 'id': 'sha256:old'}), \
                patch.object(api, 'command', side_effect=native), patch.object(api, 'resources', return_value={}):
            self.assertEqual(api.update_check('open-webui')['availableImageId'], 'sha256:new')

    def test_ambiguous_platform_is_unknown(self):
        remote = [{'SchemaV2Manifest': {'config': {'digest': digest}}} for digest in ['one', 'two']]
        with patch.object(api, 'inspect', return_value={'image': 'registry/app:stable', 'id': 'old'}), \
                patch.object(api, 'command', side_effect=[json.dumps([{'Os': 'linux', 'Architecture': 'amd64'}]), json.dumps(remote)]):
            with self.assertRaisesRegex(ValueError, 'unknown'):
                api.update_check('open-webui')

    def test_canonical_compose_uses_private_runtime_env(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); local=root/'local-agent'; local.mkdir()
            web=root/'webui';web.mkdir();compose=web/'compose.yml';compose.write_text('services: {}')
            state=root/'runtime';state.mkdir();private=state/'.env';private.write_text('WEBUI_SECRET_KEY=synthetic-fixture');private.chmod(0o600)
            argv=['webui-api.py','--compose-file',str(compose),'--state-dir',str(state),'start']
            with patch.object(api,'__file__',str(local/'webui-api.py')), patch.object(api.os,'getuid',return_value=1000), patch.object(api.sys,'argv',argv), patch.object(api.shutil,'which',return_value='docker-compose'), patch.object(api,'command') as run:
                api.main()
                command=run.call_args.args[0]
                self.assertIn('--env-file',command)
                self.assertEqual(command[command.index('--env-file')+1],str(private))
                self.assertEqual(command[command.index('--project-directory')+1],str(state))
                private.chmod(0o644)
                run.reset_mock()
                with self.assertRaisesRegex(ValueError,'600'):api.main()
                run.assert_not_called()
                private.unlink();private.symlink_to(compose)
                with self.assertRaisesRegex(ValueError,'runtime directory'):api.main()
                run.assert_not_called()

    def test_docker_overrides_are_not_inherited(self):
        with patch.dict(api.os.environ, {'DOCKER_HOST': 'tcp://unrelated', 'DOCKER_CONTEXT': 'other'}), \
                patch.object(api.subprocess, 'run', return_value=api.subprocess.CompletedProcess([], 0, 'ok', '')) as run:
            api.command(['docker', 'info'], capture=True)
        self.assertEqual(run.call_args.args[0][:3],['docker','--host','unix:///var/run/docker.sock'])
        self.assertNotIn('DOCKER_HOST', run.call_args.kwargs['env'])
        self.assertNotIn('DOCKER_CONTEXT', run.call_args.kwargs['env'])


if __name__ == '__main__':
    unittest.main()
