import importlib.util
from pathlib import Path
import unittest
p=Path(__file__).resolve().parents[1]/"scripts/ai/piper/server.py"
spec=importlib.util.spec_from_file_location("piper_server_fixture",p)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class PiperRequestTests(unittest.TestCase):
 def test_valid_local_and_compatible_requests_select_only_supported_formats(self):
  self.assertEqual(module.request_values({"text":"Hello"}),("Hello",1.0,.25,"wav"))
  self.assertEqual(module.request_values({"input":"Hello","voice":"default","response_format":"mp3"},True),("Hello",1.0,.25,"mp3"))
 def test_paths_urls_and_unknown_options_cannot_select_models(self):
  for data in [{"input":"Hello","voice":"/example/voice"},{"input":"Hello","voice":{}},{"input":"Hello","model":[]},{"input":"Hello","model":"https://example.invalid/model"},{"input":"Hello","command":"anything"}]:
   with self.subTest(data=data),self.assertRaises(ValueError):module.request_values(data,True)
 def test_missing_oversized_text_invalid_numeric_options_and_formats_are_rejected(self):
  for data in [{},{"text":" "},{"text":"x"*16001},{"text":"Hello","speed":True},{"text":"Hello","speed":float("nan")},{"text":"Hello","speed":.1},{"text":"Hello","sentence_silence":3},{"text":"Hello","format":{}},{"text":"Hello","format":"exe"}]:
   with self.subTest(data=data),self.assertRaises(ValueError):module.request_values(data)
