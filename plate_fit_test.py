#!/usr/bin/env python3
"""Regression tests for the BUILD PLATE guard behind "this will not fit".

_too_big is the mirror of _too_small: both refuse a model with a structured 422 that
the calling app passes through and the Store turns into a choice. The bugs these guard:

  * a model larger than the plate slipping through to CrealityPrint, which grinds for
    minutes and hands back a clipped print (the whole reason this check exists);
  * comparing axis-for-axis instead of sorted-against-sorted, which would refuse a part
    that fits perfectly well once laid on its side -- the arranger rotates freely;
  * the margin being forgotten, so a 219 mm part is accepted onto a 220 mm plate with
    nowhere for the brim to go;
  * scale_to_fit coming back the wrong way round, which would offer the customer a
    "scale to fit" button that makes the part bigger.

Pure-Python: no CrealityPrint engine needed. Run with:  python3 -m pytest plate_fit_test.py
or plain:  python3 plate_fit_test.py
"""

import importlib.util
import os
import unittest

# slice-api.py is hyphenated -> load it as a module by file path.
_SPEC = importlib.util.spec_from_file_location(
    "slice_api", os.path.join(os.path.dirname(__file__), "slice-api.py"))
slice_api = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(slice_api)

USABLE = 210.0  # the shipped default: 220 mm plate less 5 mm of margin on each side


class UsablePlateTests(unittest.TestCase):
    def test_margin_is_taken_off_both_sides(self):
        self.assertEqual(slice_api._usable_plate(), (USABLE, USABLE, USABLE))


class TooBigTests(unittest.TestCase):
    def test_a_part_well_inside_the_plate_is_accepted(self):
        self.assertIsNone(slice_api._too_big((100.0, 80.0, 50.0)))

    def test_a_part_exactly_on_the_usable_limit_is_accepted(self):
        self.assertIsNone(slice_api._too_big((USABLE, USABLE, USABLE)))

    def test_the_margin_is_actually_enforced(self):
        """219 mm fits the 220 mm plate and NOT the usable area. Accepting it is how you
        get a part with its brim hanging over the edge."""
        self.assertIsNotNone(slice_api._too_big((219.0, 50.0, 50.0)))

    def test_an_oversized_part_is_refused_with_the_numbers(self):
        hint = slice_api._too_big((300.0, 150.0, 90.0))
        self.assertIsNotNone(hint)
        self.assertEqual(hint["error"], "model_too_large")
        self.assertEqual(hint["size_mm"], [300.0, 150.0, 90.0])
        self.assertEqual(hint["plate_mm"], [USABLE, USABLE, USABLE])
        self.assertEqual(hint["max_mm"], 300.0)
        self.assertIn("300.0", hint["detail"])

    def test_a_part_that_only_needs_turning_over_is_NOT_refused(self):
        """90 x 50 x 200 is taller than it is wide. Compared axis-for-axis against a
        210 cube it passes anyway, but 50 x 200 x 90 is the same part in a different
        export orientation, and an axis-for-axis check would wrongly refuse THIS one."""
        self.assertIsNone(slice_api._too_big((50.0, 200.0, 90.0)))
        self.assertIsNone(slice_api._too_big((200.0, 90.0, 50.0)))
        self.assertIsNone(slice_api._too_big((90.0, 50.0, 200.0)))

    def test_a_part_too_long_in_one_axis_is_refused_however_it_is_turned(self):
        for size in ((300.0, 50.0, 50.0), (50.0, 300.0, 50.0), (50.0, 50.0, 300.0)):
            self.assertIsNotNone(slice_api._too_big(size), size)

    def test_over_mm_says_how_far_over_and_never_goes_negative(self):
        hint = slice_api._too_big((300.0, 150.0, 90.0))
        # sorted sizes (90,150,300) against sorted plate (210,210,210)
        self.assertEqual(hint["over_mm"], [0.0, 0.0, 90.0])

    def test_scale_to_fit_shrinks_and_lands_inside_the_plate(self):
        size = (300.0, 150.0, 90.0)
        k = slice_api._too_big(size)["scale_to_fit"]
        self.assertLess(k, 1.0)
        scaled = tuple(s * k for s in size)
        self.assertIsNone(slice_api._too_big(scaled),
                          "scale_to_fit must actually make the part fit")

    def test_split_pieces_is_a_usable_guess(self):
        self.assertEqual(slice_api._too_big((300.0, 150.0, 90.0))["split_pieces"], 2)
        self.assertEqual(slice_api._too_big((300.0, 300.0, 90.0))["split_pieces"], 4)

    def test_empty_size_is_not_treated_as_oversized(self):
        self.assertIsNone(slice_api._too_big(None))
        self.assertIsNone(slice_api._too_big(()))


class TooSmallStillWorksTests(unittest.TestCase):
    """The two guards share a code path now; neither may swallow the other. A 2 mm model
    is a units mistake, not an oversized one, and must still say so."""

    def test_a_tiny_model_is_still_a_units_mistake(self):
        hint = slice_api._too_small((2.0, 1.0, 0.5))
        self.assertIsNotNone(hint)
        self.assertEqual(hint["error"], "model_too_small")
        self.assertIsNone(slice_api._too_big((2.0, 1.0, 0.5)))

    def test_a_model_between_the_two_limits_trips_neither(self):
        self.assertIsNone(slice_api._too_small((100.0, 80.0, 50.0)))
        self.assertIsNone(slice_api._too_big((100.0, 80.0, 50.0)))


if __name__ == "__main__":
    unittest.main()
