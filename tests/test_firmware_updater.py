"""Package-manager fixtures only: never invoke real APT, firmware or root actions."""
import contextlib
import io
from pathlib import Path
import subprocess
import types
import unittest
from unittest.mock import patch, mock_open

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/server/hardware/hardware_amdgpu_firmware_update/hardware_amdgpu_firmware_update.sh'


class FirmwareUpdaterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
        cls.module = types.ModuleType('firmware_fixture')
        exec(compile(source, str(SCRIPT), 'exec'), cls.module.__dict__)

    def setUp(self):
        self.installed = {'linux-firmware': '1.0-1'}
        self.candidate = '1.1-1'
        self.held = ''
        self.calls = []
        self.failed = None
        self.mock_run = patch.object(self.module.subprocess, 'run', side_effect=self.fake_run).start()
        self.addCleanup(patch.stopall)

    def fake_run(self, command, **kwargs):
        self.calls.append(tuple(command))
        self.assertEqual(kwargs['env']['LC_ALL'], 'C')
        if command[0] == self.failed:
            return subprocess.CompletedProcess(command, 1, '', 'synthetic error')
        if command[0] == 'dpkg-query':
            v = self.installed.get(command[-1])
            return subprocess.CompletedProcess(command, 0 if v else 1, 'installed\t'+v if v else '', '')
        if command[0] == 'apt-cache':
            out = '  Installed: 1.0-1\n  Candidate: '+self.candidate+'\n'
        elif command[0] == 'apt-mark':
            out = self.held
        elif command[0] == 'dpkg':
            return subprocess.CompletedProcess(command, 1 if self.candidate == self.installed.get('linux-firmware') else 0, '', '')
        elif command[0] == 'apt-get':
            self.assertIn('--simulate', command, 'No real package operation may run in fixtures')
            out = '1 upgraded, 0 newly installed, 0 to remove\n'
        else:
            self.fail('Unexpected tool: '+repr(command))
        return subprocess.CompletedProcess(command, 0, out, '')

    def main(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            result = self.module.main(list(args))
        return result, out.getvalue(), err.getvalue()

    def test_default_is_readonly_simulation_with_pinned_version(self):
        result = self.module.plan()
        self.assertEqual(result['status'], 'update_available')
        self.assertEqual(result['indexFreshness'], 'unknown')
        self.assertEqual(result['command'][-1], 'linux-firmware=1.1-1')
        self.assertIn('--no-remove', result['command'])
        self.assertNotIn('-y', result['command'])

    def test_current_or_newer_package_has_no_install_simulation(self):
        self.candidate = '1.0-1'
        self.assertEqual(self.module.plan()['status'], 'current_or_newer')
        self.assertFalse(any(c[0] == 'apt-get' for c in self.calls))

    def test_held_package_is_not_eligible(self):
        self.held = 'linux-firmware\n'
        self.assertEqual(self.module.plan()['status'], 'held')
        self.assertFalse(any(c[0] == 'apt-get' for c in self.calls))

    def test_ambiguous_installed_packages_require_explicit_selection(self):
        self.installed['firmware-amd-graphics'] = '1.0-1'
        with self.assertRaises(ValueError):
            self.module.plan()
        self.assertEqual(self.module.plan('firmware-amd-graphics')['package'], 'firmware-amd-graphics')

    def test_missing_package_or_invalid_candidate_fails_closed(self):
        self.installed = {}
        self.assertEqual(self.main('--json')[0], 2)
        self.installed = {'linux-firmware': '1.0-1'}
        for candidate in ('(none)', '-option', '1.0;command', '1.0\n  Candidate: 2.0'):
            self.candidate = candidate
            self.assertEqual(self.main('--json')[0], 2, candidate)

    def test_failed_or_timedout_package_tools_propagate(self):
        self.failed = 'apt-get'
        self.assertEqual(self.main('--json')[0], 2)
        self.mock_run.side_effect = subprocess.TimeoutExpired('fixture', 60)
        self.assertEqual(self.main('--json')[0], 2)

    def test_apply_refuses_candidate_drift_and_nonroot(self):
        with patch.object(self.module.os, 'geteuid', return_value=0):
            self.assertEqual(self.main('--apply', '--package', 'linux-firmware', '--expected-version', '1.0-1')[0], 2)
        with patch.object(self.module.os, 'geteuid', return_value=1000):
            self.assertEqual(self.main('--apply', '--package', 'linux-firmware', '--expected-version', '1.1-1')[0], 2)

    def test_apply_requires_terminal_and_explicit_reviewed_arguments(self):
        with patch.object(self.module.os, 'geteuid', return_value=0):
            self.assertEqual(self.main('--apply', '--package', 'linux-firmware', '--expected-version', '1.1-1')[0], 2)
        for args in (('--apply',), ('--apply', '--json', '--package', 'linux-firmware', '--expected-version', '1.1-1'),
                     ('--package', '--option'), ('--expected-version', '1.1-1')):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                self.module.main(list(args))

    def test_json_is_parseable_and_does_not_run_mutating_commands(self):
        import json
        code, out, err = self.main('--json')
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)['schemaVersion'], 1)
        self.assertFalse(any(c[0] in ('git', 'cp', 'sudo', 'update-initramfs') for c in self.calls))

    def test_apply_preserves_apt_confirmation_and_attaches_controlling_terminal(self):
        terminal = mock_open()
        terminal.return_value.fileno.return_value = 99
        with patch.object(self.module.os, 'geteuid', return_value=0), \
             patch.object(self.module.sys.stdout, 'isatty', return_value=True), \
             patch('builtins.open', terminal), patch.object(self.module.os, 'dup2') as dup, \
             patch.object(self.module.os, 'execvpe', side_effect=SystemExit(0)) as execute, \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                self.module.main(['--apply', '--package', 'linux-firmware', '--expected-version', '1.1-1'])
        dup.assert_called_once_with(99, 0)
        command = execute.call_args.args[1]
        self.assertNotIn('--assume-yes', command)
        self.assertNotIn('--allow-unauthenticated', command)
        self.assertNotIn('--allow-downgrades', command)
        self.assertEqual(command[-1], 'linux-firmware=1.1-1')


if __name__ == '__main__':
    unittest.main()
