import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('photo_candidate',Path(__file__).resolve().parents[1] / 'discover_unsynced_photos.py')
m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m)

class AdversarialTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
 def test_parent_symlink_is_not_a_private_output_location(self):
  outside=self.root/'outside';outside.mkdir(mode=0o700)
  link=self.root/'alias';link.symlink_to(outside,target_is_directory=True)
  with self.assertRaises((ValueError,OSError)):
   m.write_private(str(link/'report.json'),'PRIVATE')
  self.assertFalse((outside/'report.json').exists())
 def test_existing_public_directory_is_not_mislabeled_private(self):
  target=self.root/'public';target.mkdir();target.chmod(0o755)
  with self.assertRaises((ValueError,OSError)):
   m.ensure_private_dir(str(target))
  self.assertEqual(target.stat().st_mode&0o777,0o755)
 def test_mutation_after_descriptor_check_is_not_verified(self):
  target=self.root/'photo.jpg';target.write_bytes(b'old')
  original=m.os.stat
  def changed(path,*args,**kw):
   if os.fspath(path)==str(target) and kw.get('follow_symlinks') is False:
    target.write_bytes(b'changed-size')
   return original(path,*args,**kw)
  with patch.object(m.os,'stat',side_effect=changed):
   digest,error=m.hash_verified(str(target),time.monotonic()+3)
  self.assertIsNone(digest);self.assertIsNotNone(error)
 def test_vanished_path_is_not_verified(self):
  target=self.root/'photo.jpg';target.write_bytes(b'old')
  original=m.os.stat
  def vanished(path,*args,**kw):
   if os.fspath(path)==str(target) and kw.get('follow_symlinks') is False:
    target.unlink()
   return original(path,*args,**kw)
  with patch.object(m.os,'stat',side_effect=vanished):
   digest,error=m.hash_verified(str(target),time.monotonic()+3)
  self.assertIsNone(digest);self.assertIsNotNone(error)


class CliContractTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.lib=self.root/'library';self.lib.mkdir(mode=0o700)
  self.search=self.root/'search';self.search.mkdir(mode=0o700)
  self.out=self.root/'report'
 def cli(self,*extra,out=None):
  import subprocess
  return subprocess.run([sys.executable,m.__file__,'--library',str(self.lib),'--search',str(self.search),
   '--out-dir',str(out or self.out),*map(str,extra)],capture_output=True,text=True,timeout=5)
 def manifest(self):
  import json
  return json.loads((self.out/'manifest.json').read_text())
 def test_output_must_not_equal_an_input_directory(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'synthetic')
  r=self.cli(out=self.lib)
  self.assertNotEqual(r.returncode,0)
  self.assertFalse((self.lib/'manifest.json').exists())
  self.assertFalse((self.lib/'report.txt').exists())
 def test_search_filters_are_applied_not_just_library_profile_filters(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'synthetic-jpg')
  (self.search/'notes.txt').write_bytes(b'synthetic-not-photo')
  self.cli('--ext','jpg')
  self.assertTrue(all(c['ext']=='jpg' for c in self.manifest()['candidates']))
 def test_minimum_size_filter_applies_to_search_results(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'tiny')
  self.cli('--min-bytes','100')
  self.assertEqual(self.manifest()['candidates'],[])
 def test_redacted_stdout_does_not_disclose_runtime_input_paths(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'synthetic')
  r=self.cli('--redact')
  self.assertNotIn(str(self.lib),r.stdout)
  self.assertNotIn(str(self.search),r.stdout)
 def test_hash_budget_limit_is_explicit_partial_coverage(self):
  (self.lib/'IMG_0000.jpg').write_bytes(b'archive')
  for n in range(2):(self.search/f'IMG_{n:04}.jpg').write_bytes(bytes([n+1]))
  r=self.cli('--hash-archive','--verify-content','--max-hash-files','1')
  self.assertEqual(r.returncode,m.EXIT_INCOMPLETE)
  self.assertTrue(self.manifest()['coverage']['hash_limited'])
 def test_archive_time_budget_does_not_reference_an_unset_error(self):
  import types
  p=self.lib/'IMG_0001.jpg';p.write_bytes(b'archive')
  args=types.SimpleNamespace(hash_archive=True)
  ctx={'stop':False,'time_limited':False}
  with patch.object(m,'hash_verified',side_effect=m.TimeBudgetExceeded()):
   idx=m.build_archive_index([(str(p),p.stat())],args,ctx,time.monotonic()+3,None,False)
  self.assertEqual(idx['status'],'partial')
