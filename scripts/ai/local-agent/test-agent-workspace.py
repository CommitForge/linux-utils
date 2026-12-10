"""Behavioral regression tests for the RAM-workspace sync helper.

Derived from INTEGRATION-INPUT/ram-workspace/SYNC-API.txt only. Exercises the
public API (parse_size_gib, snapshot, merge_plan, apply_plan, WorkspaceError)
through observable temporary-tree state; opaque metadata/plan values are only
compared for equality or passed through, never inspected.

Stdlib only (unittest, tempfile, pathlib, importlib, os, stat). No Docker,
services, network, or writes outside a fresh temporary directory.

Run: python test-agent-workspace.py [--module PATH]
     (default helper: agent-workspace.py adjacent to this file)
"""
import argparse
import importlib.util
import os
import socket as _socket
import stat
import sys
import tempfile
import unittest
from pathlib import Path

DEFAULT_MODULE = Path(__file__).resolve().with_name("agent-workspace.py")
AW = None  # loaded below for both CLI and unittest discovery


def load_helper(path):
    spec = importlib.util.spec_from_file_location("ram_ws_helper", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AW = load_helper(DEFAULT_MODULE)


class RamWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(AW, "helper module must be loaded")
        self._td = tempfile.TemporaryDirectory(prefix="ramws-test-")
        self.dir = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def mkfile(self, path, data=b"", mode=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        if mode is not None:
            path.chmod(mode)

    def tree(self, spec, base):
        for rel, data, mode in spec:
            self.mkfile(base / rel, data, mode)

    @staticmethod
    def keys(snap):
        return {k.replace(os.sep, "/") for k in snap}

    @staticmethod
    def dump(tree):
        out = {}
        for p in sorted(tree.rglob("*")):
            out[p.relative_to(tree).as_posix()] = (
                p.read_bytes() if p.is_file() else stat.S_IMODE(p.lstat().st_mode)
            )
        return out

    def expect_snapshot_reject(self, label, path):
        with self.subTest(label), self.assertRaises(AW.WorkspaceError):
            AW.snapshot(path)

    def scenario(self):
        """Identical source (host) and working (RAM) trees plus the baseline."""
        source, working = self.dir / "source", self.dir / "working"
        spec = [("a.txt", b"base", None), ("docs/keep.txt", b"keep", None)]
        self.tree(spec, source)
        self.tree(spec, working)
        return source, working, AW.snapshot(source)

    def sync(self, source, working, baseline):
        plan = AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        recovery = self.dir / "recovery"
        AW.apply_plan(source, working, plan, AW.snapshot(source), recovery)
        return plan, recovery

    # -- parse_size_gib ------------------------------------------------------
    def test_parse_size_gib(self):
        p = AW.parse_size_gib
        self.assertEqual(p("2"), 2147483648)
        self.assertEqual(p("1.5"), 1610612736)
        self.assertEqual(p("0.25"), 268435456)
        self.assertEqual(p("64"), 68719476736)
        for bad in ("0", "0.24", "-1", "64.5", "nan", "inf", "-inf",
                    "", "1.5g", "0.1", "12.125625"):
            with self.subTest(value=bad), self.assertRaises(AW.WorkspaceError):
                p(bad)

    # -- snapshot ------------------------------------------------------------
    def test_snapshot_keys_and_comparable(self):
        a, b = self.dir / "snapA", self.dir / "snapB"
        spec = [("a.txt", b"alpha", None), ("sub/b.txt", b"beta", None)]
        self.tree(spec, a)
        self.tree(spec, b)
        snap = AW.snapshot(a)
        self.assertEqual(self.keys(snap), {"a.txt", "sub", "sub/b.txt"})
        self.assertNotIn("", self.keys(snap))
        self.assertEqual(snap, AW.snapshot(b))  # comparable; times irrelevant
        (a / "a.txt").write_bytes(b"changed")
        self.assertNotEqual(AW.snapshot(a), AW.snapshot(b))
        (a / "a.txt").chmod(0o755)  # mode change must be observable too
        c = self.dir / "snapC"
        self.tree([("a.txt", b"changed", None), ("sub/b.txt", b"beta", None)], c)
        self.assertNotEqual(AW.snapshot(a), AW.snapshot(c))

    def test_snapshot_symlink_and_rejections(self):
        ok = self.dir / "ok"
        self.mkfile(ok / "target.txt", b"data")
        (ok / "link").symlink_to("target.txt")  # contained relative link: allowed
        self.assertIn("link", self.keys(AW.snapshot(ok)))

        outside = self.dir / "outside"
        self.mkfile(outside / "ext.txt", b"ext")

        t1 = self.dir / "abs"
        self.mkfile(t1 / "a", b"a")
        (t1 / "link").symlink_to(outside / "ext.txt")
        self.expect_snapshot_reject("absolute target", t1)

        t2 = self.dir / "escape"
        self.mkfile(t2 / "a", b"a")
        (t2 / "link").symlink_to("../../outside/ext.txt")
        self.expect_snapshot_reject("escaping relative target", t2)

        real = self.dir / "realroot"
        self.mkfile(real / "a", b"a")
        linkroot = self.dir / "linkroot"
        linkroot.symlink_to(real)
        self.expect_snapshot_reject("root is symlink", linkroot)

        t3 = self.dir / "hl"
        first = t3 / "f1"
        self.mkfile(first, b"data")
        os.link(first, t3 / "f2")  # regular hardlink
        self.expect_snapshot_reject("hardlink", t3)

        t4 = self.dir / "fifo"
        t4.mkdir()
        os.mkfifo(t4 / "pipe")  # must be rejected without blocking
        self.expect_snapshot_reject("fifo", t4)

        t5 = self.dir / "sock"
        t5.mkdir()
        sock = _socket.socket(_socket.AF_UNIX)
        try:
            sock.bind(str(t5 / "s.sock"))
        finally:
            sock.close()
        self.expect_snapshot_reject("socket", t5)

        t6 = self.dir / "dev"
        t6.mkdir()
        try:
            os.mknod(t6 / "dev0", stat.S_IFCHR,
                     getattr(os, "makedev", lambda m, n: (m << 8) | n)(1, 3))
        except OSError:
            pass  # privilege-dependent; skip silently
        else:
            self.expect_snapshot_reject("device", t6)

    # -- merge_plan / apply_plan ---------------------------------------------
    def test_add_edit_delete_apply(self):
        source, working, baseline = self.scenario()
        self.mkfile(working / "new.txt", b"added")
        (working / "a.txt").write_bytes(b"ram-edit")
        (working / "docs/keep.txt").unlink()
        self.sync(source, working, baseline)
        self.assertEqual((source / "new.txt").read_bytes(), b"added")
        self.assertEqual((source / "a.txt").read_bytes(), b"ram-edit")
        self.assertFalse((source / "docs/keep.txt").exists())
        final = sorted(p.relative_to(source).as_posix()
                       for p in source.rglob("*") if p.is_file())
        self.assertEqual(final, ["a.txt", "new.txt"])  # no stray files

    def test_host_only_edit_survives(self):
        source, working, baseline = self.scenario()
        (source / "a.txt").write_bytes(b"host-edit")
        self.sync(source, working, baseline)
        self.assertEqual((source / "a.txt").read_bytes(), b"host-edit")

    def test_ram_only_mode_change_applies(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").chmod(0o755)  # RAM-only chmod must be preserved
        self.sync(source, working, baseline)
        self.assertEqual(stat.S_IMODE((source / "a.txt").stat().st_mode), 0o755)
        self.assertEqual((source / "a.txt").read_bytes(), b"base")

    def test_executable_bit_new_file(self):
        source, working, baseline = self.scenario()
        self.mkfile(working / "tool.sh", b"#!/bin/sh\necho hi\n", 0o755)
        self.sync(source, working, baseline)
        self.assertEqual(stat.S_IMODE((source / "tool.sh").stat().st_mode), 0o755)
        self.assertEqual((source / "tool.sh").read_bytes(), b"#!/bin/sh\necho hi\n")

    def test_matching_concurrent_edits_allowed(self):
        source, working, baseline = self.scenario()
        (source / "a.txt").write_bytes(b"both")
        (working / "a.txt").write_bytes(b"both")
        self.sync(source, working, baseline)
        self.assertEqual((source / "a.txt").read_bytes(), b"both")

    def test_conflicting_edits_blocked(self):
        source, working, baseline = self.scenario()
        (source / "a.txt").write_bytes(b"host-wins?")
        (working / "a.txt").write_bytes(b"ram-wins?")
        with self.assertRaises(AW.WorkspaceError):
            AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        self.assertEqual((source / "a.txt").read_bytes(), b"host-wins?")

    def test_ram_delete_vs_host_edit_blocked(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").unlink()
        (source / "a.txt").write_bytes(b"host-edit")
        with self.assertRaises(AW.WorkspaceError):
            AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        self.assertEqual((source / "a.txt").read_bytes(), b"host-edit")

    def test_ram_dir_delete_vs_host_child_add_blocked(self):
        source, working, baseline = self.scenario()
        (working / "docs/keep.txt").unlink()
        (working / "docs").rmdir()
        (source / "docs/new-child.txt").write_bytes(b"host-new")
        with self.assertRaises(AW.WorkspaceError):
            AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        self.assertEqual((source / "docs/new-child.txt").read_bytes(), b"host-new")

    def test_file_to_directory_change_preserves_new_children(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").unlink()
        (working / "a.txt").mkdir()
        (working / "a.txt/inner.txt").write_bytes(b"inner")
        self.sync(source, working, baseline)
        self.assertEqual((source / "a.txt/inner.txt").read_bytes(), b"inner")

    def test_directory_to_file_change_is_applied(self):
        source, working, baseline = self.scenario()
        (working / "docs/keep.txt").unlink()
        (working / "docs").rmdir()
        (working / "docs").write_bytes(b"replacement")
        self.sync(source, working, baseline)
        self.assertEqual((source / "docs").read_bytes(), b"replacement")

    def test_plan_rejects_parent_escape(self):
        source, working, baseline = self.scenario()
        value = next(iter(AW.snapshot(working).values()))
        with self.assertRaises(AW.WorkspaceError):
            AW.merge_plan({}, {}, {"../outside": value})

    def test_plan_creation_does_not_modify_trees(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").write_bytes(b"ram-edit")
        before = (self.dump(source), self.dump(working))
        AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        self.assertEqual((self.dump(source), self.dump(working)), before)

    def test_empty_project(self):
        source, working = self.dir / "esrc", self.dir / "ework"
        source.mkdir()
        working.mkdir()
        plan = AW.merge_plan({}, {}, {})
        self.assertEqual(plan, [])
        AW.apply_plan(source, working, plan, AW.snapshot(source), self.dir / "recovery")
        self.assertEqual(sorted(p.name for p in source.iterdir()), [])

    def test_recovery_backup_and_journal(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").write_bytes(b"ram-edit")
        _, recovery = self.sync(source, working, baseline)
        self.assertTrue(recovery.is_dir())
        self.assertEqual(stat.S_IMODE(recovery.stat().st_mode), 0o700)
        self.assertEqual((recovery / "original" / "a.txt").read_bytes(), b"base")
        self.assertEqual((recovery / "original" / "docs/keep.txt").read_bytes(), b"keep")
        self.assertTrue((recovery / "journal.json").is_file())

    def test_source_drift_after_planning_rejected(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").write_bytes(b"ram-edit")
        plan = AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        expected = AW.snapshot(source)
        (source / "a.txt").write_bytes(b"late-host-edit")  # drift after planning
        with self.assertRaises(AW.WorkspaceError):
            AW.apply_plan(source, working, plan, expected, self.dir / "recovery")
        self.assertEqual((source / "a.txt").read_bytes(), b"late-host-edit")

    def test_recovery_must_not_preexist(self):
        source, working, baseline = self.scenario()
        (working / "a.txt").write_bytes(b"ram-edit")
        plan = AW.merge_plan(baseline, AW.snapshot(source), AW.snapshot(working))
        recovery = self.dir / "recovery"
        recovery.mkdir()
        with self.assertRaises(AW.WorkspaceError):
            AW.apply_plan(source, working, plan, AW.snapshot(source), recovery)
        self.assertEqual((source / "a.txt").read_bytes(), b"base")

    def test_relative_symlink_added_and_preserved(self):
        source, working, baseline = self.scenario()
        (working / "link").symlink_to("a.txt")
        self.sync(source, working, baseline)
        self.assertTrue((source / "link").is_symlink())
        self.assertEqual(os.readlink(source / "link"), "a.txt")
        self.assertEqual((source / "link").read_bytes(), b"base")


def main(argv=None):
    global AW
    parser = argparse.ArgumentParser(
        description="Behavioral regression tests for agent-workspace.py")
    parser.add_argument("--module", metavar="PATH", default=str(DEFAULT_MODULE),
                        help="helper snapshot to test (default: agent-workspace.py "
                             "adjacent to this file)")
    args = parser.parse_args(argv)
    module_path = Path(args.module).resolve()
    if module_path.is_file():
        AW = load_helper(module_path)
    else:
        parser.error(f"helper module missing: {module_path}")
    result = unittest.main(exit=False, argv=[sys.argv[0], "-v"]).result
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
