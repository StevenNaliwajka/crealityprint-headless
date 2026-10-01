#!/usr/bin/env python3
"""Regression tests for the SCALE math behind "Pack onto plate(s)".

The slicer is where a part's customer-chosen scale (units / resize chosen in the quoting UI) is
physically applied: /pack calls _scale_stl(path, factor) on every model BEFORE arranging them
onto the build plate. The bug these guard: the plate coming out at the raw mm size instead of
the re-sized size — i.e. _scale_stl not actually resizing, or _parse_scale swallowing the value.

Pure-Python: no CrealityPrint engine needed. Run with:  python3 -m pytest pack_scale_test.py
or plain:  python3 pack_scale_test.py
"""

import importlib.util
import os
import struct
import tempfile
import unittest

# slice-api.py is hyphenated -> load it as a module by file path.
_SPEC = importlib.util.spec_from_file_location(
    "slice_api", os.path.join(os.path.dirname(__file__), "slice-api.py"))
slice_api = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(slice_api)


def _write_ascii_stl(path, sx, sy, sz):
    """One axis-aligned triangle whose bounding box is (sx, sy, sz)."""
    with open(path, "w") as f:
        f.write("solid t\n facet normal 0 0 1\n  outer loop\n")
        f.write("   vertex 0 0 0\n")
        f.write("   vertex %f 0 0\n" % sx)
        f.write("   vertex 0 %f %f\n" % (sy, sz))
        f.write("  endloop\n endfacet\nendsolid t\n")


def _write_binary_stl(path, sx, sy, sz):
    with open(path, "wb") as f:
        f.write(b"\0" * 80)              # header
        f.write(struct.pack("<I", 1))    # 1 triangle
        verts = (0, 0, 0, sx, 0, 0, 0, sy, sz)
        f.write(struct.pack("<12f", 0, 0, 1, *verts))
        f.write(b"\0\0")                 # attr byte count


class ScaleMathTest(unittest.TestCase):
    def test_ascii_scale_resizes_bbox(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.stl")
            _write_ascii_stl(p, 10, 20, 5)
            slice_api._scale_stl(p, 2.0)
            sx, sy, sz = slice_api._stl_size(p)
            self.assertAlmostEqual(sx, 20, places=3)
            self.assertAlmostEqual(sy, 40, places=3)
            self.assertAlmostEqual(sz, 10, places=3)

    def test_binary_scale_resizes_bbox(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.stl")
            _write_binary_stl(p, 10, 20, 5)
            slice_api._scale_stl(p, 0.5)
            sx, sy, sz = slice_api._stl_size(p)
            self.assertAlmostEqual(sx, 5, places=3)
            self.assertAlmostEqual(sy, 10, places=3)
            self.assertAlmostEqual(sz, 2.5, places=3)

    def test_inch_scale_is_25_4(self):
        # a 1-unit model exported in inches must land at 25.4 mm, not 1 mm.
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.stl")
            _write_ascii_stl(p, 1, 1, 1)
            slice_api._scale_stl(p, 25.4)
            self.assertAlmostEqual(max(slice_api._stl_size(p)), 25.4, places=3)

    def test_scale_one_is_noop(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.stl")
            _write_ascii_stl(p, 7, 3, 9)
            before = open(p).read()
            slice_api._scale_stl(p, 1.0)
            self.assertEqual(open(p).read(), before)


class ParseScaleTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(slice_api._parse_scale("25.4"), 25.4)
        self.assertEqual(slice_api._parse_scale(2), 2.0)

    def test_bad_or_nonpositive_falls_back_to_one(self):
        # a missing / garbage / zero / negative scale must NOT silently shrink the model to nothing.
        for bad in (None, "", "abc", 0, -3, "0"):
            self.assertEqual(slice_api._parse_scale(bad), 1.0, "scale %r should fall back to 1.0" % (bad,))


class TooSmallGuardTest(unittest.TestCase):
    def test_tiny_model_flagged_then_cleared_by_scale(self):
        # a 1 mm model trips the units guard; applying the inch scale clears it — proving the
        # guard reasons about the SCALED size, which is exactly what the pack path relies on.
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "m.stl")
            _write_ascii_stl(p, 1, 1, 1)
            self.assertIsNotNone(slice_api._too_small(slice_api._stl_size(p)))
            slice_api._scale_stl(p, 25.4)
            self.assertIsNone(slice_api._too_small(slice_api._stl_size(p)))


if __name__ == "__main__":
    unittest.main()
