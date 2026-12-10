#!/usr/bin/env python3
"""Offline shared VRAM policy, sampling, and launcher regression tests."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location('memory_guard', ROOT/'agent-protection.py')
guard = importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)


class MemoryPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='agent-memory-test-')
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        state = patch.object(guard, 'STATE', self.state)
        state.start(); self.addCleanup(state.stop)
        self.path = self.state/'memory-policy.json'

    def test_defaults_match_requested_budget_and_leave_ram_unchanged(self):
        self.assertEqual(guard.memory_policy(), {'version': 1, 'targetGiB': 2, 'stopGiB': 1.5, 'criticalGiB': 1})
        self.assertEqual(guard.desired_settings()['OLLAMA_GPU_OVERHEAD'], str(7*guard.GIB))
        self.assertEqual(guard.desired_settings()['LLAMA_ARG_FIT_TARGET'], '7168')
        self.assertEqual(guard.RAM_CRITICAL, 4*guard.GIB)
        self.assertFalse(self.path.exists())

    def test_target_drives_allocator_fitting_reserve(self):
        for target, allocator in ((1, 6), (2, 7), (3.25, 9), (4, 9), (12, 17)):
            policy = {**guard.DEFAULT_MEMORY, 'targetGiB': target, 'stopGiB': .75, 'criticalGiB': .5}
            settings = guard.desired_settings(policy)
            self.assertEqual(settings['OLLAMA_GPU_OVERHEAD'], str(allocator*guard.GIB))
            self.assertEqual(settings['LLAMA_ARG_FIT_TARGET'], str(allocator*1024))

    def test_observed_warmup_shortfall_still_trips_without_weakening_limits(self):
        found = guard.conditions(39*guard.GIB, [('card1', 1.49*guard.GIB)], 16*guard.GIB)
        prior, stop = guard.sample_decision(found, {})
        self.assertFalse(stop)
        self.assertTrue(guard.sample_decision(found, prior)[1])
        self.assertFalse(guard.conditions(39*guard.GIB, [('card1', 2.4*guard.GIB)], 16*guard.GIB))
        self.assertEqual(guard.memory_policy()['stopGiB'], 1.5)
        self.assertEqual(guard.memory_policy()['criticalGiB'], 1)

    def test_saves_private_shared_policy_and_preserves_unrelated_state(self):
        context = self.state/'context.json'; context.write_text('{"tokens":262144}')
        model = self.state/'model.tsv'; model.write_text('qwen3.6:27b-q4_K_M\tauto\t16\n')
        before = (context.read_bytes(), model.read_bytes())
        with patch.object(guard, 'inspect_pair', return_value=[{'State': {'Running': False}}]*2), patch('sys.stdout', new=io.StringIO()):
            guard.set_memory_policy('owner', '3', '2', '1.25')
        self.assertEqual(guard.memory_policy()['stopGiB'], 2)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((context.read_bytes(), model.read_bytes()), before)
        self.assertEqual(list(self.state.glob('.memory-policy-*')), [])

    def test_refuses_changes_during_active_inference_without_docker_mutation(self):
        self.path.write_text(json.dumps(guard.DEFAULT_MEMORY)); before = self.path.read_bytes()
        for running in ((True, False), (False, True)):
            with self.subTest(running=running), patch.object(guard, 'inspect_pair', return_value=[{'State': {'Running': x}} for x in running]), patch.object(guard, 'docker') as docker, self.assertRaisesRegex(RuntimeError, 'Finish the current task'):
                guard.set_memory_policy('owner', 3, 2, 1)
            docker.assert_not_called()
            self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_numbers_ordering_and_schema_leave_policy_unchanged(self):
        for value in (True, False, None, 'NaN', 'Infinity', '-1', 0, '1.1', '1e100', '9'*50, 16.25):
            with self.subTest(value=value), self.assertRaises(ValueError):
                guard.gib_value(value)
        for target, stop, critical in ((2, 2, 1), (2, 1, 1), (1, 2, .5), (12.25, 2, 1)):
            with self.subTest(limits=(target, stop, critical)), self.assertRaises(ValueError):
                guard.set_memory_policy('owner', target, stop, critical)
        self.assertFalse(self.path.exists())
        for policy in ({**guard.DEFAULT_MEMORY, 'version': True}, {**guard.DEFAULT_MEMORY, 'version': 2}, {**guard.DEFAULT_MEMORY, 'extra': 1}, {**guard.DEFAULT_MEMORY, 'targetGiB': True}):
            self.path.write_text(json.dumps(policy))
            with self.subTest(policy=policy), self.assertRaises(ValueError): guard.memory_policy()

    def test_unsafe_policy_files_and_symlinked_state_cannot_be_written(self):
        outside = self.state/'outside'; outside.write_text('{}')
        self.path.symlink_to(outside)
        with self.assertRaises(OSError): guard.memory_policy()
        self.path.unlink(); self.path.hardlink_to(outside)
        with self.assertRaises(ValueError): guard.memory_policy()
        self.path.unlink(); os.mkfifo(self.path)
        with self.assertRaises(ValueError): guard.memory_policy()
        self.path.unlink()
        link = self.state/'link'; link.symlink_to(self.state, target_is_directory=True)
        with patch.object(guard, 'STATE', link), patch.object(guard, 'inspect_pair', return_value=[{'State': {'Running': False}}]*2), self.assertRaisesRegex(RuntimeError, 'private owned'):
            guard.set_memory_policy('owner', 3, 2, 1)
        self.assertEqual(outside.read_text(), '{}')
        self.assertFalse(self.path.exists())

    def test_known_prior_and_desired_allocator_configs_are_accepted(self):
        for n in range(4,18):
            settings = {**guard.SETTINGS, 'OLLAMA_GPU_OVERHEAD': str(n*guard.GIB), 'LLAMA_ARG_FIT_TARGET': str(n*1024), 'OLLAMA_CONTEXT_LENGTH': '262144'}
            self.assertTrue(guard.config_ok({'Config': {'Env': [k+'='+v for k, v in settings.items()]}}))
        settings['LLAMA_ARG_FIT_TARGET'] = '4096'
        self.assertFalse(guard.config_ok({'Config': {'Env': [k+'='+v for k, v in settings.items()]}}))

    def test_historical_allocator_is_inspectable_but_cannot_start_until_migrated(self):
        settings = {**guard.SETTINGS, 'OLLAMA_GPU_OVERHEAD': str(6*guard.GIB), 'LLAMA_ARG_FIT_TARGET': '6144', 'OLLAMA_CONTEXT_LENGTH': '262144'}
        obj = {'Config': {'Env': [k+'='+v for k,v in settings.items()]}}
        for target in (4, 2):
            with self.subTest(target=target):
                self.path.write_text(json.dumps({**guard.DEFAULT_MEMORY, 'targetGiB': target}))
                self.assertTrue(guard.config_ok(obj))
                self.assertFalse(guard.desired_config(obj))
                with patch.object(guard, 'EXIT_MARKER', self.state/'exit'), patch.object(guard, 'inspect_pair', return_value=[obj]), self.assertRaisesRegex(RuntimeError, 'Old Ollama settings'):
                    guard.arm('owner')
        for allocator, fit in ((7,8192),(3,3072),(18,18432)):
            invalid={**settings,'OLLAMA_GPU_OVERHEAD':str(allocator*guard.GIB),'LLAMA_ARG_FIT_TARGET':str(fit)}
            self.assertFalse(guard.config_ok({'Config':{'Env':[k+'='+v for k,v in invalid.items()]}}))

    def test_dynamic_policy_controls_all_three_thresholds(self):
        self.path.write_text(json.dumps({**guard.DEFAULT_MEMORY, 'targetGiB': 3, 'stopGiB': 2, 'criticalGiB': 1.25}))
        found = guard.conditions(20*guard.GIB, [('card0', 1.1*guard.GIB)], 16*guard.GIB)
        self.assertEqual([x[1] for x in found], [0, 1, 2])
        self.assertIn('target 1.25 GiB', found[-1][2])

    def test_boundary_and_sample_behavior(self):
        def conditions(n): return guard.conditions(20*guard.GIB, [('card0', n*guard.GIB)], 16*guard.GIB)
        self.assertEqual(conditions(2), [])
        warning = conditions(1.75)
        self.assertEqual([x[1] for x in warning], [0])
        self.assertEqual(guard.sample_decision(warning, {})[1], False)
        sustained = conditions(1.25)
        first, stop = guard.sample_decision(sustained, {})
        self.assertFalse(stop)
        self.assertTrue(guard.sample_decision(sustained, first)[1])
        recovered, stop = guard.sample_decision(conditions(1.5), first)
        self.assertFalse(stop)
        self.assertFalse(guard.sample_decision(sustained, recovered)[1])
        self.assertEqual([x[1] for x in conditions(1)], [0, 1])
        self.assertTrue(guard.sample_decision(conditions(.75), {})[1])

    def test_multi_gpu_and_ram_breaches_keep_their_own_sample_counters(self):
        found = guard.conditions(3*guard.GIB, [('card0', 1.25*guard.GIB), ('card1', .75*guard.GIB)], 16*guard.GIB)
        codes = {x[0] for x in found}
        self.assertIn('ram-target', codes); self.assertIn('ram-critical', codes)
        self.assertIn('card0-vram-stop', codes); self.assertIn('card1-vram-critical', codes)
        self.assertTrue(guard.sample_decision(found, {})[1])

    def check_scenario(self, samples):
        with patch.object(guard, 'inspect_pair', return_value=[]), patch.object(guard, 'readings', side_effect=[(20*guard.GIB, [('card0', x*guard.GIB)]) for x in samples]), patch.object(guard, 'reserve', return_value=16*guard.GIB), patch.object(guard, 'BLOCK', self.state/'block'), patch.object(guard, 'REPORT', self.state/'report'), patch.object(guard.time, 'sleep') as sleep, patch.object(guard, 'trip') as trip, patch('sys.stdout', new=io.StringIO()):
            try: guard.check('owner')
            except RuntimeError as exc:
                if 'Memory threshold failed' not in str(exc): raise
            return trip.call_count, sleep.call_count

    def test_manual_check_honors_sustained_grace_and_immediate_critical(self):
        self.assertEqual(self.check_scenario([1.25, 1.75]), (0, 1))
        self.assertEqual(self.check_scenario([1.25, 1.25]), (1, 1))
        self.assertEqual(self.check_scenario([.75]), (1, 0))

    def test_launchers_offer_shared_gpu_advanced_controls(self):
        manager = (ROOT/'manage-agent.sh').read_text(); restrict = (ROOT/'restrict-agent.sh').read_text()
        self.assertIn('9  GPU memory limits (target / sustained stop / critical)', manager)
        self.assertIn('6  GPU memory limits (target / sustained stop / critical)', restrict)
        self.assertIn('memory) exec bash "$HERE/manage-agent.sh" memory "$@"', restrict)
        prefix = manager.split('cmd=${1:-menu}', 1)[0]
        harness = self.state/'harness.sh'
        harness.write_text(prefix + '\nprotection(){ printf "%s\\n" "$*"; }\nstop_stack(){ exit 99; }\nconfigure_memory 2 1.5 1\n')
        result = subprocess.run(['bash', str(harness)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'memory 2 1.5 1')

    def test_manager_upgrade_preserves_inspected_caps_and_context(self):
        manager = (ROOT/'manage-agent.sh').read_text()
        prefix = manager.split('cmd=${1:-menu}', 1)[0]
        harness = self.state/'migration-harness.sh'
        harness.write_text(prefix + r"""
OLLAMA=owned-ollama
no_downloader(){ :; }
ensure_no_active_sessions(){ :; }
stop_stack(){ printf "stop %s\n" "$*"; }
budget_target(){ exit 98; }
D(){
  case "$*" in
    *HostConfig.MemorySwap*) printf "21474836480 21474836480 3500000000\n";;
    *OLLAMA_CONTEXT_LENGTH*|*Config.Env*) printf "OLLAMA_CONTEXT_LENGTH=262144\n";;
    *) exit 97;;
  esac
}
protection(){ printf "protection %s\n" "$*"; }
upgrade_protection
""")
        result = subprocess.run(['bash', str(harness)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('protection upgrade 20480 3.500000000 262144', result.stdout)
        self.assertIn('stop --no-remember', result.stdout)


if __name__ == '__main__': unittest.main(verbosity=2)
