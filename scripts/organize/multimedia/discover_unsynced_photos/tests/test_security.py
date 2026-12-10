#!/usr/bin/env python3
"""Focused security tests for hash_verified, ensure_private_dir, write_private."""

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

# Add parent directory to path to import the module under test.
sys.path.insert(0, str(Path(__file__).parent.parent))

import discover_unsynced_photos as dup


class TestHashVerified(unittest.TestCase):
    """Test hash_verified security properties."""

    def test_regular_file_hashes_correctly(self):
        """Regular files should hash successfully."""
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"test content for hashing")
            f.flush()
            path = f.name

        try:
            deadline = time.monotonic() + 5.0
            h, err = dup.hash_verified(path, deadline)
            self.assertIsNone(err)
            self.assertIsNotNone(h)
            self.assertEqual(len(h), 64)  # SHA-256 hex length
        finally:
            os.unlink(path)

    def test_rejects_symlink(self):
        """Symlinks should be rejected (not followed)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create target file.
            target = os.path.join(tmpdir, "target")
            with open(target, "wb") as f:
                f.write(b"target content")

            # Create symlink.
            link = os.path.join(tmpdir, "link")
            os.symlink(target, link)

            deadline = time.monotonic() + 5.0
            h, err = dup.hash_verified(link, deadline)
            self.assertIsNone(h)
            self.assertIn(err, ("is-link", "stat-failed"))

    def test_rejects_fifo(self):
        """FIFOs should be rejected (nonblocking open prevents hang)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            fifo = os.path.join(tmpdir, "fifo")
            os.mkfifo(fifo)

            deadline = time.monotonic() + 5.0
            h, err = dup.hash_verified(fifo, deadline)
            self.assertIsNone(h)
            self.assertEqual(err, "not-regular")

    def test_time_budget_exceeded_raises(self):
        """Time budget exhaustion should raise TimeBudgetExceeded."""
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"x" * 1000000)  # 1MB file
            f.flush()
            path = f.name

        try:
            # Use expired deadline to force immediate timeout.
            deadline = time.monotonic() - 1.0
            with self.assertRaises(dup.TimeBudgetExceeded):
                dup.hash_verified(path, deadline)
        finally:
            os.unlink(path)


class TestEnsurePrivateDir(unittest.TestCase):
    """Test ensure_private_dir security properties."""

    def test_creates_directory_with_0700_perms(self):
        """New directory should have 0700 permissions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            new_dir = os.path.join(tmpdir, "private")
            dup.ensure_private_dir(new_dir)

            self.assertTrue(os.path.isdir(new_dir))
            mode = os.stat(new_dir).st_mode & 0o777
            self.assertEqual(mode, 0o700)

    def test_idempotent_on_existing_directory(self):
        """Calling on existing directory should not fail."""
        with tempfile.TemporaryDirectory() as tmpdir:
            existing = os.path.join(tmpdir, "existing")
            os.makedirs(existing, mode=0o700)

            # Should not raise.
            dup.ensure_private_dir(existing)
            self.assertTrue(os.path.isdir(existing))

    def test_rejects_symlink_path(self):
        """Symlink paths should be rejected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create target directory.
            target = os.path.join(tmpdir, "target")
            os.makedirs(target)

            # Create symlink.
            link = os.path.join(tmpdir, "link")
            os.symlink(target, link)

            with self.assertRaises(ValueError):
                dup.ensure_private_dir(link)


class TestWritePrivate(unittest.TestCase):
    """Test write_private security properties."""

    def test_creates_file_with_0600_perms(self):
        """New file should have 0600 permissions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "private.txt")
            dup.write_private(path, "test content")

            self.assertTrue(os.path.isfile(path))
            mode = os.stat(path).st_mode & 0o777
            self.assertEqual(mode, 0o600)

            with open(path, "r") as f:
                self.assertEqual(f.read(), "test content")

    def test_atomic_write_replaces_existing(self):
        """Existing file should be atomically replaced."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "file.txt")

            # Write initial content.
            dup.write_private(path, "initial")

            # Replace with new content.
            dup.write_private(path, "replacement")

            with open(path, "r") as f:
                self.assertEqual(f.read(), "replacement")

    def test_rejects_symlink_target(self):
        """Symlink targets should be rejected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create target file.
            target = os.path.join(tmpdir, "target")
            with open(target, "w") as f:
                f.write("original")

            # Create symlink.
            link = os.path.join(tmpdir, "link")
            os.symlink(target, link)

            with self.assertRaises(ValueError):
                dup.write_private(link, "new content")

    def test_rejects_hardlink_target(self):
        """Hardlinked files should be rejected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create file with hardlink.
            path1 = os.path.join(tmpdir, "file1")
            path2 = os.path.join(tmpdir, "file2")

            with open(path1, "w") as f:
                f.write("content")

            os.link(path1, path2)

            with self.assertRaises(ValueError):
                dup.write_private(path1, "new content")

    def test_creates_parent_directories(self):
        """Parent directories should be created if missing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "nested", "dir", "file.txt")
            dup.write_private(path, "nested content")

            self.assertTrue(os.path.isfile(path))
            mode = os.stat(os.path.dirname(path)).st_mode & 0o777
            self.assertEqual(mode, 0o700)


if __name__ == "__main__":
    unittest.main()
