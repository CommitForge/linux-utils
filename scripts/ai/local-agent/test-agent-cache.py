#!/usr/bin/env python3
"""Offline cache policy and restart validation; no real Docker operations."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location('cache_guard', ROOT/'agent-protection.py')
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


class CacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='agent-cache-test-')
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        state = patch.object(guard, 'STATE', self.state)
        state.start(); self.addCleanup(state.stop)
        self.path = self.state/'cache-policy.json'

    def save(self, value):
        with patch.object(guard, 'inspect_pair', return_value=[{'State': {'Running': False}}]*2), patch('sys.stdout', new=io.StringIO()):
            guard.set_cache_type('owner', value)

    def config(self, cache):
        settings = {**guard.desired_settings(), 'OLLAMA_CONTEXT_LENGTH': '131072', 'OLLAMA_KV_CACHE_TYPE': cache}
        return {'Config': {'Env': [k+'='+v for k, v in settings.items()]}}

    def test_absent_policy_retains_default(self):
        self.assertEqual(guard.cache_type(), 'q8_0')
        self.assertFalse(self.path.exists())

    def test_choices_are_saved_privately_and_survive_reload(self):
        unrelated = self.state/'context.json'
        unrelated.write_text('{"tokens":131072}')
        for choice in guard.CACHE_TYPES:
            self.save(choice)
            self.assertEqual(guard.cache_type(), choice)
            self.assertEqual(guard.desired_settings()['OLLAMA_KV_CACHE_TYPE'], choice)
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(self.state.glob('.cache-policy-*')), [])
        self.assertEqual(unrelated.read_text(), '{"tokens":131072}')

    def test_rejects_unsupported_and_malformed_choices(self):
        self.save('q4_0'); before = self.path.read_bytes()
        for choice in ('q4_K_M', 'q4', 'q4_0;echo unsafe', None, True):
            with self.subTest(choice=choice), self.assertRaises(ValueError):
                self.save(choice)
            self.assertEqual(self.path.read_bytes(), before)
        for value in ({'version': True, 'type': 'q4_0'}, {'version': 2, 'type': 'q4_0'},
                      {'version': 1, 'type': 'q4'}, {'version': 1, 'type': 'q4_0', 'extra': 1}, []):
            self.path.write_text(json.dumps(value))
            with self.subTest(value=value), self.assertRaises(ValueError):
                guard.cache_type()

    def test_active_services_prevent_changes(self):
        self.save('q8_0'); before = self.path.read_bytes()
        for running in ((True, False), (False, True)):
            with self.subTest(running=running), patch.object(guard, 'inspect_pair', return_value=[{'State': {'Running': x}} for x in running]), patch.object(guard, 'docker') as docker, self.assertRaisesRegex(RuntimeError, 'Stop AI services'):
                guard.set_cache_type('owner', 'q4_0')
            docker.assert_not_called()
            self.assertEqual(self.path.read_bytes(), before)

    def test_unsafe_policy_files_are_rejected(self):
        other = self.state/'other'; other.write_text('{}')
        self.path.symlink_to(other)
        with self.assertRaises(OSError): guard.cache_type()
        self.path.unlink(); self.path.hardlink_to(other)
        with self.assertRaises(ValueError): guard.cache_type()
        self.path.unlink(); os.mkfifo(self.path)
        with self.assertRaises(ValueError): guard.cache_type()
        self.path.unlink(); self.path.write_text('{}'); self.path.chmod(0o644)
        with self.assertRaises(ValueError): guard.cache_type()
        self.path.chmod(0o600); self.path.write_text('x'*1025)
        with self.assertRaises(ValueError): guard.cache_type()

    def test_saved_choice_requires_migration_of_previous_precision(self):
        previous = self.config('q8_0')
        self.save('q4_0')
        self.assertTrue(guard.config_ok(previous))
        self.assertFalse(guard.desired_config(previous))
        self.assertTrue(guard.desired_config(self.config('q4_0')))
        self.assertFalse(guard.config_ok(self.config('q4_K_M')))

    def test_cache_choice_preserves_flash_attention_and_memory_safeguards(self):
        self.save('q4_0')
        settings = guard.desired_settings()
        self.assertEqual(settings['OLLAMA_FLASH_ATTENTION'], '1')
        self.assertEqual(settings['OLLAMA_NUM_PARALLEL'], '1')
        self.assertEqual(settings['OLLAMA_GPU_OVERHEAD'], str(7*guard.GIB))
        self.assertEqual(guard.memory_policy(), guard.DEFAULT_MEMORY)
        self.assertEqual(guard.RAM_CRITICAL, 4*guard.GIB)


if __name__ == '__main__':
    unittest.main()
