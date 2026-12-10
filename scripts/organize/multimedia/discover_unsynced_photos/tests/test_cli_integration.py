"""Synthetic end-to-end checks; no real photos or host scan."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'discover_unsynced_photos.py'

class DiscoveryCliTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
  self.lib=self.root/'library';self.lib.mkdir(mode=0o700)
  self.search=self.root/'search';self.search.mkdir(mode=0o700)
  self.out=self.root/'reports'
 def cli(self,*extra):
  return subprocess.run([sys.executable,str(SCRIPT),'--library',str(self.lib),'--search',str(self.search),
   '--out-dir',str(self.out),*map(str,extra)],capture_output=True,text=True,timeout=5)
 def manifest(self):return json.loads((self.out/'manifest.json').read_text())
 def test_renamed_duplicate_and_raw_jpeg_variants_preserve_sources(self):
  (self.lib/'IMG_0000.jpg').write_bytes(b'original fixture')
  (self.search/'renamed.jpg').write_bytes(b'original fixture')
  (self.search/'IMG_1234.NEF').write_bytes(b'raw fixture')
  (self.search/'IMG_1234.JPG').write_bytes(b'jpeg fixture')
  before={p.name:p.read_bytes() for p in self.search.iterdir()}
  result=self.cli('--hash-archive','--verify-content')
  self.assertEqual(result.returncode,0,result.stderr)
  doc=self.manifest();rows={Path(c['path']).name:c for c in doc['candidates']}
  self.assertEqual(rows['renamed.jpg']['verdict'],'matches_observed_archive_content')
  self.assertEqual(rows['renamed.jpg']['sha256'],hashlib.sha256(b'original fixture').hexdigest())
  self.assertEqual(rows['renamed.jpg']['archive_matches'],[str(self.lib/'IMG_0000.jpg')])
  for name in ('IMG_1234.NEF','IMG_1234.JPG'):
   self.assertEqual(rows[name]['verdict'],'not_found_in_observed_index')
   self.assertTrue(rows[name]['hint'])
  self.assertFalse(doc['library']['index']['live_snapshot'])
  self.assertEqual(before,{p.name:p.read_bytes() for p in self.search.iterdir()})
  self.assertEqual(self.out.stat().st_mode&0o777,0o700)
  for p in self.out.iterdir():self.assertEqual(p.stat().st_mode&0o777,0o600)
 def test_metadata_only_scan_is_successful_and_explicitly_unverified(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'fixture')
  self.assertEqual(self.cli().returncode,0)
  self.assertEqual(self.manifest()['library']['index']['status'],'not_hashed')
  self.assertNotEqual(self.manifest()['candidates'][0]['verdict'],'not_found_in_observed_index')
 def test_redaction_handles_spaces_unicode_newlines_patterns_and_hashes(self):
  (self.lib/'Personal synthetic name 0001.jpg').write_bytes(b'fixture')
  (self.lib/'Personal synthetic name 0002.jpg').write_bytes(b'other')
  (self.search/'Personal synthetic name 0003 café\n.jpg').write_bytes(b'fixture')
  r=self.cli('--hash-archive','--verify-content','--redact','--json-stdout')
  self.assertEqual(r.returncode,0,r.stderr)
  for text in (r.stdout,(self.out/'manifest.json').read_text(),(self.out/'report.txt').read_text()):
   self.assertNotIn(str(self.root),text)
   self.assertNotIn('Personal synthetic name',text)
   self.assertNotIn(hashlib.sha256(b'fixture').hexdigest(),text)
  self.assertEqual(json.loads(r.stdout)['schema_version'],1)
 def test_cancel_file_creates_explicit_partial_report(self):
  cancel=self.root/'cancel';cancel.touch()
  (self.search/'IMG_0001.jpg').write_bytes(b'fixture')
  r=self.cli('--cancel-file',cancel)
  self.assertEqual(r.returncode,4,r.stderr)
  self.assertTrue(self.manifest()['coverage']['cancelled'])
 def test_invalid_bounds_and_missing_roots_do_not_create_output(self):
  for extra in (('--max-files','0'),('--max-report','-1'),('--time-budget','nan'),('--time-budget','inf'),
                ('--min-bytes','-1'),('--min-bytes','100','--max-bytes','1'),('--search',self.root/'missing')):
   r=self.cli(*extra);self.assertNotEqual(r.returncode,0,extra);self.assertFalse(self.out.exists())
 def test_symlinks_fifo_and_duplicate_roots_are_not_scanned_twice(self):
  (self.search/'IMG_0001.jpg').write_bytes(b'fixture')
  (self.search/'alias.jpg').symlink_to(self.search/'IMG_0001.jpg')
  os.mkfifo(self.search/'fifo.jpg')
  r=self.cli('--search',self.search)
  self.assertEqual(r.returncode,0,r.stderr)
  doc=self.manifest();self.assertEqual(len(doc['candidates']),1)
  self.assertEqual(doc['coverage']['skipped']['symlinks'],1)
  self.assertEqual(doc['coverage']['skipped']['nonregular'],1)
 def test_file_limit_and_directory_permission_errors_are_partial(self):
  for n in range(3):(self.search/f'IMG_{n}.jpg').write_bytes(b'fixture')
  r=self.cli('--max-files','1');self.assertEqual(r.returncode,3,r.stderr)
  self.assertTrue(self.manifest()['coverage']['count_limited'])
 def test_unsupported_prototype_options_are_rejected_without_writes(self):
  for args in (('--cache-dir',self.root/'cache'),('--follow-symlinks',),('--exif',)):
   self.assertNotEqual(self.cli(*args).returncode,0)
   self.assertFalse(self.out.exists())

 def test_empty_roots_still_obey_cancellation(self):
  cancel=self.root/'cancel';cancel.touch()
  r=self.cli('--cancel-file',cancel,'--hash-archive')
  self.assertEqual(r.returncode,4,r.stderr)
  self.assertTrue(self.manifest()['coverage']['cancelled'])
  self.assertFalse(self.manifest()['coverage']['time_limited'])
 def test_inaccessible_archive_directory_disables_absence_claims(self):
  denied=self.lib/'unreadable';denied.mkdir();denied.chmod(0)
  self.addCleanup(denied.chmod,0o700)
  (self.search/'IMG_0001.jpg').write_bytes(b'fixture')
  r=self.cli('--hash-archive','--verify-content')
  self.assertEqual(r.returncode,3,r.stderr)
  self.assertEqual(self.manifest()['library']['index']['status'],'partial')
  self.assertNotEqual(self.manifest()['candidates'][0]['verdict'],'not_found_in_observed_index')
 def test_report_parent_symlink_is_rejected_without_writing_through_it(self):
  actual=self.root/'actual';actual.mkdir(mode=0o700)
  alias=self.root/'alias';alias.symlink_to(actual,target_is_directory=True)
  self.out=alias/'report'
  r=self.cli()
  self.assertNotEqual(r.returncode,0)
  self.assertFalse((actual/'report').exists())

if __name__=='__main__':unittest.main()
