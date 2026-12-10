"""Synthetic telemetry fixtures only; no Docker, prompts or private machine data."""
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('monitor',Path(__file__).with_name('agent-monitor.py'))
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
NOW=dt.datetime(2026,1,1,0,0,10,tzinfo=dt.timezone.utc)
PREFIX='2026-01-01T00:00:09.123456789Z '
PROMPT=PREFIX+'slot print_timing: id 0 | task 7 | prompt eval time = 200.00 ms / 100 tokens (500 tokens per second)'
OUTPUT=PREFIX+'slot print_timing: id 0 | task 7 | eval time = 100.00 ms / 3 tokens (30 tokens per second)'

class MonitorTest(unittest.TestCase):
 def test_counts_use_independent_evaluation_durations(self):
  out=m.timings(PROMPT+'\n'+OUTPUT,NOW)
  self.assertEqual(out['inputTokensPerSecond'],500)
  self.assertEqual(out['outputTokensPerSecond'],30)
  self.assertEqual(out['outputTokens'],3)
  self.assertNotIn('occupiedContext',out)
 def test_different_requests_cannot_be_paired(self):
  self.assertEqual(m.timings(PROMPT+'\n'+OUTPUT.replace('task 7','task 8'),NOW),{})
 def test_new_runner_clears_previous_model_timings(self):
  self.assertEqual(m.timings(PROMPT+'\n'+OUTPUT+'\n'+PREFIX+'starting llama-server',NOW),{})
 def test_future_and_unbounded_or_zero_durations_are_unknown(self):
  self.assertEqual(m.timings(PROMPT.replace('00:00:09','00:01:09')+'\n'+OUTPUT,NOW),{})
  out=m.timings(PROMPT.replace('200.00','0.00')+'\n'+OUTPUT,NOW)
  self.assertIsNone(out['inputTokensPerSecond']);self.assertEqual(out['outputTokensPerSecond'],30)
 def test_occupancy_is_observed_slot_not_context_limit(self):
  line=PREFIX+'slot update_slots: id 0 | task 7 | n_past = 4096'
  self.assertEqual(m.timings(line,NOW)['occupiedContext'],4096)
  self.assertNotIn('occupiedContext',m.timings(line,NOW+dt.timedelta(seconds=45)))
 def test_malformed_timestamps_cannot_freshen_metrics(self):
  self.assertEqual(m.timings(PROMPT.replace('2026-01-01T00:00:09.123456789Z','unknown')+'\n'+OUTPUT,NOW),{})
 def test_private_policy_is_available_even_when_runtime_stopped(self):
  with tempfile.TemporaryDirectory() as state,patch.object(m,'run',return_value='false\n34359738368 8000000000'),patch.object(m,'api') as api:
   p=Path(state)/'memory-policy.json';p.write_text(json.dumps({'targetGiB':2,'stopGiB':1.5,'criticalGiB':1}));p.chmod(0o600)
   out=m.snapshot('runtime',Path(state),NOW)
   self.assertEqual(out['memoryLimits']['targetGiB'],2);self.assertEqual(out['ramLimitBytes'],34359738368);self.assertEqual(out['cpuLimit'],8);api.assert_not_called()
 def test_snapshot_stopped_does_not_read_logs_or_call_api(self):
  with tempfile.TemporaryDirectory() as state,patch.object(m,'run',return_value='false\nOLLAMA_CONTEXT_LENGTH=131072\nOLLAMA_KV_CACHE_TYPE=q4_0\n'),patch.object(m,'api') as api:
   out=m.snapshot('runtime',Path(state),NOW)
   api.assert_not_called();self.assertEqual(out['state'],'UNAVAILABLE');self.assertEqual(out['configuredContext'],131072)
 def test_loaded_snapshot_has_real_model_values_without_logs_or_env(self):
  def api(_, endpoint):
   return {'ps':{'models':[{'name':'sample:local','context_length':131072,'size':3000,'size_vram':2000}]},'tags':{'models':[{'name':'sample:local','size':3000}]},'version':{'version':'1.2.3'}}[endpoint]
  with tempfile.TemporaryDirectory() as state,patch.object(m,'run',side_effect=['true\nOLLAMA_CONTEXT_LENGTH=131072\nSECRET=must-not-appear\nOLLAMA_KV_CACHE_TYPE=q4_0\n',PROMPT+'\n'+OUTPUT+'\nraw private prompt must-not-appear']),patch.object(m,'api',side_effect=api):
   out=m.snapshot('runtime',Path(state),NOW)
   self.assertEqual(out['loadedContext'],131072);self.assertEqual(out['outputTokensPerSecond'],30)
   self.assertNotIn('must-not-appear',json.dumps(out));self.assertNotIn('SECRET',json.dumps(out))
 def test_multiple_models_do_not_get_misattributed_throughput(self):
  with tempfile.TemporaryDirectory() as state,patch.object(m,'run',return_value='true'),patch.object(m,'api',side_effect=[{'models':[{},{}]},{'version':'1.2.3'},{'models':[]}]):
   out=m.snapshot('runtime',Path(state),NOW)
   self.assertEqual(out['state'],'UNAVAILABLE');self.assertNotIn('outputTokensPerSecond',out)
 def test_future_runner_reset_cannot_erase_valid_request(self):
  logs=PROMPT+'\n'+OUTPUT+'\n2026-01-01T00:01:09Z starting llama-server'
  self.assertEqual(m.timings(logs,NOW)['outputTokensPerSecond'],30)
 def test_zero_uncached_tokens_are_not_a_generation_speed_failure(self):
  out=m.timings(PROMPT.replace('/ 100 tokens','/ 0 tokens')+'\n'+OUTPUT,NOW)
  self.assertIsNone(out['inputTokensPerSecond']);self.assertEqual(out['inputTokens'],0);self.assertEqual(out['outputTokensPerSecond'],30)
 def test_invalid_json_body_has_no_raw_response_in_error(self):
  with patch.object(m,'run',return_value='HTTP/1.0 200 OK\r\n\r\nprivate-invalid-body'):
   with self.assertRaisesRegex(ValueError,'status response is invalid') as raised:m.api('runtime','ps')
   self.assertNotIn('private-invalid-body',str(raised.exception))
 def test_read_only_endpoints_are_allowlisted(self):
  with self.assertRaises(ValueError):m.api('runtime','generate')
 def test_process_limits_and_timeout(self):
  with self.assertRaisesRegex(ValueError,'bound'):m.run([sys.executable,'-c','print("x"*10000)'],limit=100)
  with self.assertRaisesRegex(ValueError,'timed out'):m.run([sys.executable,'-c','import time;time.sleep(5)'],timeout=.05)
 def test_invalid_or_failed_runtime_does_not_leak_command_errors(self):
  with tempfile.TemporaryDirectory() as state,patch.object(m,'run',side_effect=ValueError('private path or error')):
   out=m.snapshot('runtime',Path(state),NOW)
   self.assertEqual(out['state'],'UNAVAILABLE');self.assertNotIn('private path',json.dumps(out))

if __name__=='__main__':unittest.main()
