#!/usr/bin/env python3
"""Executable tests for the interrupted-build sweep.

These build a real fixture tree on disk in the exact ExternalProject shape the deps
build uses, run the real prune(), and assert on what is left. No greps, no mocks --
the rule under test is the one install.sh calls.

The fixture reproduces the actual 2026-08-24 wedge: zero-byte hevc_refs.o /
h264dsp.o in FFmpeg, a zero-byte .cxx.o in OCCT, and a libavcodec.a that has already
swallowed the empty members.
"""
import os
import shutil
import tempfile
import unittest

from prune_partial_build import (
    collateral,
    is_artifact,
    prune,
    zero_byte_artifacts,
)


def touch(path, content=b""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)
    return path


class Fixture(unittest.TestCase):
    """A deps tree laid out the way CMake's ExternalProject lays one out."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="deps-")
        self.addCleanup(shutil.rmtree, self.root, True)

        ff = os.path.join(self.root, "build", "dep_FFmpeg-prefix", "src", "dep_FFmpeg")
        self.ff_lav = os.path.join(ff, "libavcodec")
        # The nine-of-a-kind: killed mid-write, so zero bytes.
        self.empty_o = touch(os.path.join(self.ff_lav, "hevc_refs.o"))
        self.empty_o2 = touch(os.path.join(self.ff_lav, "h264dsp.o"))
        # Objects that survived the interruption and must NOT be touched.
        self.good_o = touch(os.path.join(self.ff_lav, "hevcdec.o"), b"\x7fELF" + b"x" * 512)
        # The archive that already folded the empty members in.
        self.archive = touch(os.path.join(self.ff_lav, "libavcodec.a"), b"!<arch>\n" + b"y" * 128)
        # ExternalProject's "this dep is built" assertions.
        stamp = os.path.join(self.root, "build", "dep_FFmpeg-prefix", "src", "dep_FFmpeg-stamp")
        self.stamp_build = touch(os.path.join(stamp, "dep_FFmpeg-build"))
        self.stamp_cfg = touch(os.path.join(stamp, "dep_FFmpeg-configure"))

        # A second, independent dependency, broken the same way (OCCT, ninja/CMake).
        occt = os.path.join(self.root, "build", "dep_OCCT-prefix", "src", "dep_OCCT-build")
        self.occt_empty = touch(os.path.join(occt, "src", "TKBRep", "BRep_Tool.cxx.o"))

        # A THIRD dependency that built fine. Nothing here may be removed.
        cgal = os.path.join(self.root, "build", "dep_CGAL-prefix", "src", "dep_CGAL-build")
        self.cgal_o = touch(os.path.join(cgal, "cgal.o"), b"\x7fELF" + b"z" * 64)
        self.cgal_a = touch(os.path.join(cgal, "libcgal.a"), b"!<arch>\n")
        cgal_stamp = os.path.join(self.root, "build", "dep_CGAL-prefix", "src", "dep_CGAL-stamp")
        self.cgal_stamp = touch(os.path.join(cgal_stamp, "dep_CGAL-build"))

        # Files that are LEGITIMATELY empty and are not compiler output. Deleting any
        # of these breaks a healthy build instead of repairing a broken one.
        self.ninja_log = touch(os.path.join(self.root, "build", ".ninja_log"))
        self.gen_header = touch(os.path.join(ff, "config_components.h"))
        self.cmake_check = touch(os.path.join(self.root, "build", "CMakeCache.txt"))
        # Vendored test DATA that is deliberately zero length. Assimp really ships this
        # one, and the first dry run of the sweep against the live tree proposed
        # deleting it -- `.obj` is MSVC's object extension AND Wavefront's model
        # extension, and only the second occurs in a GCC build.
        self.assimp_fixture = touch(os.path.join(
            self.root, "build", "dep_Assimp-prefix", "src", "dep_Assimp",
            "test", "models", "invalid", "empty.obj"))


class TestClassification(Fixture):
    def test_only_compiler_output_counts_as_an_artifact(self):
        self.assertTrue(is_artifact("hevc_refs.o"))
        self.assertTrue(is_artifact("libavcodec.a"))
        self.assertTrue(is_artifact("libfoo.so.58"))
        self.assertTrue(is_artifact("BRep_Tool.cxx.o"))
        # Empty-but-innocent files the sweep must leave alone.
        self.assertFalse(is_artifact("empty.obj"))   # Wavefront model, not an MSVC object
        self.assertFalse(is_artifact(".ninja_log"))
        self.assertFalse(is_artifact("config_components.h"))
        self.assertFalse(is_artifact("dep_FFmpeg-build"))
        self.assertFalse(is_artifact("CMakeCache.txt"))

    def test_finds_every_zero_byte_object_and_nothing_else(self):
        found = zero_byte_artifacts(self.root)
        self.assertEqual(
            found, sorted([self.empty_o, self.empty_o2, self.occt_empty])
        )
        self.assertNotIn(self.good_o, found)
        self.assertNotIn(self.ninja_log, found)
        self.assertNotIn(self.assimp_fixture, found)

    def test_an_empty_vendored_test_fixture_is_not_swept(self):
        # Assimp's empty.obj is upstream test data. Deleting it does not repair a
        # broken build; it damages a healthy checkout.
        self.assertTrue(os.path.exists(self.assimp_fixture))
        prune(self.root)
        self.assertTrue(os.path.exists(self.assimp_fixture))


class TestCollateral(Fixture):
    def test_contaminated_archive_and_build_stamp_are_condemned(self):
        doomed = collateral(zero_byte_artifacts(self.root), self.root)
        self.assertIn(self.archive, doomed)
        self.assertIn(self.stamp_build, doomed)

    def test_configure_stamp_survives(self):
        # Re-running configure is expensive and was not what broke; only the BUILD
        # stage has to run again.
        doomed = collateral(zero_byte_artifacts(self.root), self.root)
        self.assertNotIn(self.stamp_cfg, doomed)

    def test_a_healthy_dependency_is_left_completely_alone(self):
        doomed = collateral(zero_byte_artifacts(self.root), self.root)
        for survivor in (self.cgal_o, self.cgal_a, self.cgal_stamp):
            self.assertNotIn(survivor, doomed)


class TestPrune(Fixture):
    def test_prune_removes_the_wedge_and_spares_the_rest(self):
        bad, extra = prune(self.root)
        self.assertEqual(len(bad), 3)

        for gone in (self.empty_o, self.empty_o2, self.occt_empty,
                     self.archive, self.stamp_build):
            self.assertFalse(os.path.exists(gone), "%s should have been removed" % gone)

        for kept in (self.good_o, self.stamp_cfg, self.ninja_log, self.gen_header,
                     self.cmake_check, self.cgal_o, self.cgal_a, self.cgal_stamp,
                     self.assimp_fixture):
            self.assertTrue(os.path.exists(kept), "%s should have survived" % kept)

    def test_dry_run_changes_nothing(self):
        bad, extra = prune(self.root, dry_run=True)
        self.assertEqual(len(bad), 3)
        self.assertTrue(extra)
        for p in bad + extra:
            self.assertTrue(os.path.exists(p))

    def test_a_clean_tree_is_a_no_op(self):
        prune(self.root)                      # first sweep repairs it
        bad, extra = prune(self.root)         # second finds nothing
        self.assertEqual(bad, [])
        self.assertEqual(extra, [])

    def test_sweeping_is_what_lets_the_build_recompile(self):
        # The point of the whole exercise: after the sweep the source is newer than
        # (absent) output, which is the only state in which make/ninja rebuild it.
        self.assertTrue(os.path.exists(self.empty_o))
        prune(self.root)
        self.assertFalse(os.path.exists(self.empty_o))


if __name__ == "__main__":
    unittest.main(verbosity=2)
