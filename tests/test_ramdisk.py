"""RAM-mount planning only; no real mount, root access or OS changes."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('ramdisk',Path(__file__).resolve().parents[1]/'scripts/system/memory/memory_ramdisk_mount/ramdisk.py')
ramdisk=importlib.util.module_from_spec(spec);spec.loader.exec_module(ramdisk)

class RamdiskTests(unittest.TestCase):
    def test_create_requires_empty_directory_and_safe_size(self):
        with tempfile.TemporaryDirectory() as root,patch.object(ramdisk,'mounted',return_value=None):
            plan=ramdisk.plan('create',root,'1M')
            self.assertTrue(any(value.startswith('size=1M,mode=0700,nosuid,nodev,noexec,uid=') for value in plan))
            (Path(root)/'saved').write_text('keep')
            with self.assertRaisesRegex(ValueError,'hide files'):ramdisk.plan('create',root,'1M')

    def test_does_not_unmount_an_unrelated_tmpfs_or_disk(self):
        with tempfile.TemporaryDirectory() as root:
            for current in (None,{'source':'other','fstype':'tmpfs'},{'source':ramdisk.SOURCE,'fstype':'ext4'}):
                with patch.object(ramdisk,'mounted',return_value=current),self.assertRaisesRegex(ValueError,'Refusing'):ramdisk.plan('remove',root)
            with patch.object(ramdisk,'mounted',return_value={'source':ramdisk.SOURCE,'fstype':'tmpfs'}):
                self.assertEqual(ramdisk.plan('remove',root),['umount','--',root])

    def test_paths_and_sizes_cannot_inject_mount_options(self):
        for size in ('0G','-1G','2G,exec','2T','NaN','9999999G'):
            with self.subTest(size=size),self.assertRaises(ValueError):ramdisk.size_bytes(size)
        for path in ('/','/home','/etc','relative','/tmp/../etc'):
            with self.subTest(path=path),self.assertRaises(ValueError):ramdisk.checked_path(path)
        with tempfile.TemporaryDirectory() as root:
            link=Path(root)/'link';link.symlink_to(root,target_is_directory=True)
            with self.assertRaises(ValueError):ramdisk.checked_path(str(link))

if __name__=='__main__':unittest.main()
