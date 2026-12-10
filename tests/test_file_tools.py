#!/usr/bin/env python3
"""Offline CLI regression checks; create and modify synthetic fixtures only."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMPARE = ROOT / 'scripts/system/filesystem/files_compare_meaningful_diff/files_compare_meaningful_diff.sh'
CAT = ROOT / 'scripts/system/filesystem/files_cat_by_round/files_cat_by_round.sh'

class FileToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.a = self.root / 'left tree'; self.a.mkdir()
        self.b = self.root / 'right tree'; self.b.mkdir()

    def tearDown(self):
        for p in self.root.rglob('*'):
            if p.is_dir() and not p.is_symlink(): p.chmod(0o700)
        self.tmp.cleanup()

    def run_tool(self, tool, *args):
        return subprocess.run(['bash', str(tool), *map(str,args)], capture_output=True, timeout=5)

    def test_compare_handles_space_newline_and_dash_names(self):
        for name in ['a and b: note.txt', 'line\nbreak.txt', '-option']:
            (self.a/name).write_text('same'); (self.b/name).write_text('same')
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,0)
        (self.b/'a and b: note.txt').write_text('different')
        result=self.run_tool(COMPARE,self.a,self.b)
        self.assertEqual(result.returncode,1); self.assertIn(b'a and b: note.txt',result.stdout)

    def test_compare_reports_empty_directories_and_type_changes(self):
        (self.a/'empty directory').mkdir()
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,1)
        (self.b/'empty directory').write_text('file')
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,1)

    def test_compare_symlinks_by_target_without_opening_them(self):
        (self.a/'link').symlink_to('missing'); (self.b/'link').symlink_to('missing')
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,0)
        (self.b/'link').unlink(); (self.b/'link').symlink_to('/proc/self/mem')
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,1)

    def test_compare_rejects_bad_arguments_and_exposes_read_errors(self):
        self.assertEqual(self.run_tool(COMPARE,self.a,self.root/'absent').returncode,2)
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b,'extra').returncode,2)
        (self.a/'unreadable').mkdir(); (self.b/'unreadable').mkdir()
        (self.a/'unreadable').chmod(0)
        self.assertEqual(self.run_tool(COMPARE,self.a,self.b).returncode,2)

    def test_cat_preserves_file_identity_and_decimal_rounds(self):
        for name in ['-first','line\nbreak.txt','space name']:
            (self.a/name).write_text('CONTENT-'+name+'\n')
        result=self.run_tool(CAT,self.a,'02','01')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn(b'CONTENT-line\nbreak.txt',result.stdout)
        self.assertNotIn(b'CONTENT--first',result.stdout)
        self.assertIn(b'Round 2/3',result.stdout)

    def test_cat_continues_after_unreadable_file_and_returns_failure(self):
        denied=self.a/'a'; denied.write_text('PRIVATE'); denied.chmod(0)
        (self.a/'b').write_text('READABLE')
        result=self.run_tool(CAT,self.a,1)
        self.assertEqual(result.returncode,1); self.assertIn(b'READABLE',result.stdout)
        self.assertNotIn(b'PRIVATE',result.stdout); self.assertIn(b'continuing',result.stderr)

    def test_cat_rejects_octal_overflow_extra_arguments_and_missing_directory(self):
        (self.a/'file').write_text('ok')
        for value in ['0','00','-1','1+1','1000000000','99999999999999999999999999999']:
            self.assertEqual(self.run_tool(CAT,self.a,value).returncode,1,value)
        self.assertEqual(self.run_tool(CAT,self.a,1,1,'extra').returncode,1)
        self.assertEqual(self.run_tool(CAT,self.root/'absent',1).returncode,1)
        self.assertEqual(self.run_tool(CAT,self.a,8,1).returncode,1)
        for i in range(8): (self.a/f'n{i}').write_text('ok')
        self.assertEqual(self.run_tool(CAT,self.a,'08','01').returncode,0)

    def test_cat_reports_folder_listing_failure(self):
        self.a.chmod(0)
        result=self.run_tool(CAT,self.a,1)
        self.assertEqual(result.returncode,1); self.assertIn(b'could not list',result.stderr)

if __name__ == '__main__':
    unittest.main()
