"""Synthetic organizer preview, collision, EXIF and copy safety regressions."""
import importlib.util
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
path=ROOT/'scripts/organize/multimedia/organize_photos_by_date/organize_photos.py'
spec=importlib.util.spec_from_file_location('organizer',path)
organizer=importlib.util.module_from_spec(spec);spec.loader.exec_module(organizer)

class OrganizerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.source=self.root/'source';self.source.mkdir()
        self.target=self.root/'target';self.target.mkdir()
        self.photo=self.source/'sample.jpg';self.photo.write_bytes(b'photo')

    def test_default_preview_has_no_filesystem_mutation(self):
        with patch.object(organizer,'capture_date',return_value='2026/01/02'):
            report=organizer.organize(self.source,self.target,['jpg'])
        self.assertEqual(report[0]['status'],'would-copy');self.assertEqual(list(self.target.iterdir()),[])

    def test_apply_is_verified_deduplicated_and_never_overwrites(self):
        folder=self.target/'2026/01/02';folder.mkdir(parents=True)
        existing=folder/'sample.jpg';existing.write_bytes(b'old')
        with patch.object(organizer,'capture_date',return_value='2026/01/02'):
            report=organizer.organize(self.source,self.target,['jpg'],True)
            repeated=organizer.organize(self.source,self.target,['jpg'],True)
        self.assertEqual(existing.read_bytes(),b'old');self.assertEqual((folder/'sample_1.jpg').read_bytes(),b'photo')
        self.assertEqual(report[0]['status'],'copied');self.assertEqual(repeated[0]['status'],'duplicate')

    def test_changed_source_copy_is_removed(self):
        with self.assertRaisesRegex(ValueError,'Source changed'):
            organizer.verified_copy(self.photo,(self.target,('2026','01','02','sample.jpg')),hashlib.sha256(b'before').hexdigest())
        self.assertFalse((self.target/'2026/01/02/sample.jpg').exists())

    def test_destination_symlink_is_not_followed(self):
        outside=self.root/'outside';outside.mkdir();(self.target/'2026').symlink_to(outside,target_is_directory=True)
        with self.assertRaises(OSError):organizer.verified_copy(self.photo,(self.target,('2026','01','02','sample.jpg')),hashlib.sha256(b'photo').hexdigest())
        self.assertEqual(list(outside.iterdir()),[])

    def test_overlapping_and_symlink_paths_are_refused(self):
        inside=self.source/'archive';inside.mkdir()
        with self.assertRaisesRegex(ValueError,'overlap'):organizer.organize(self.source,inside,['jpg'])
        link=self.root/'linked';link.symlink_to(self.target,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'symlink'):organizer.organize(self.source,link,['jpg'])

    def test_missing_metadata_falls_back_to_same_folder_stem(self):
        raw=self.source/'sample.nef';raw.write_bytes(b'raw')
        with patch.object(organizer,'capture_date',side_effect=lambda p:'2026/01/02' if p.suffix=='.nef' else None):
            report=organizer.organize(self.source,self.target,['jpg','nef'])
        self.assertEqual([x['status'] for x in report],['would-copy','would-copy'])

    def test_dotdot_cannot_bypass_overlap_detection(self):
        child=self.source/'child';child.mkdir()
        with self.assertRaisesRegex(ValueError,'overlap'):
            organizer.organize(self.source,child/'..',['jpg'])

    def test_scan_entry_cap_fails_before_any_copies(self):
        (self.source/'second.jpg').write_bytes(b'second')
        with self.assertRaisesRegex(ValueError,'limit exceeded'):
            organizer.organize(self.source,self.target,['jpg'],True,max_files=1)
        self.assertEqual(list(self.target.iterdir()),[])

    def test_invalid_exif_date_cannot_escape_archive(self):
        import subprocess
        with patch.object(organizer.subprocess,'run',return_value=subprocess.CompletedProcess([],0,'../../outside','')):
            with self.assertRaisesRegex(ValueError,'metadata'):organizer.capture_date(self.photo)

if __name__=='__main__':unittest.main()
