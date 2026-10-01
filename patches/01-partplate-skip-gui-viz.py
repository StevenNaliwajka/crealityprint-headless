#!/usr/bin/env python3
# CrealityPrint headless-slicing patch 1/5.
# Drop the GUI-only plate-visualization block in PartPlate::set_shape (icons / index
# number / plate-name texture). These do GL/texture work that crashes in a headless
# CLI slice and aren't needed for slicing.
#
# ANCHORED BY REGEX, NOT BY A LITERAL. The original literal carried the exact leading
# tabs of the 2026-06 tree; by v7.2.1 upstream had wrapped the same four statements in
# `if (m_plater && wxGetApp().preset_bundle) {`, which re-indented every line by one
# tab and nothing else. The patch then "failed" on a file it could still have patched
# perfectly, and -- because install.sh only warned -- the build carried on and produced
# a binary that segfaults the first time it slices headless. Match the STATEMENTS and
# let the whitespace be whatever upstream's brace nesting makes it.
import re
import sys

import os

# The tree to patch. Defaults to the real checkout; overridable so the patch series can
# be RUN against fixtures in CI (see patches_test.py) instead of only being discovered
# broken, months later, on a build box.
CP_SRC = os.environ.get("CP_SRC", "/opt/slicer/CrealityPrint")

f = CP_SRC + "/src/slic3r/GUI/PartPlate.cpp"
s = open(f, encoding="latin-1").read()

MARKER = "PRINTQUE: skip GUI-only"
if MARKER in s:
    print("01 already applied")
    sys.exit(0)

# From the first GUI-only statement through the last one, inclusive. `[^;]*` between
# the fixed statements keeps the span from running away over unrelated code if upstream
# ever moves one of them: it can only cross statements this block is made of.
block = re.compile(
    r"[ \t]*bool machine_is_belt = wxGetApp\(\)\.preset_bundle->machine_is_belt\(\);"
    r".{0,600}?"
    r"generate_plate_name_texture\(\);[ \t]*\n",
    re.DOTALL,
)

new = (
    "\t\t// PRINTQUE: skip GUI-only plate visualization (icons / index number / name\n"
    "\t\t// texture) -- not needed for headless slicing and crashes without a GL/GUI ctx.\n"
)

s2, n = block.subn(new, s, count=1)
if n != 1:
    print("01 ANCHOR NOT FOUND")
    sys.exit(1)

# Sanity: every GUI-only call the block existed to remove is actually gone from it.
# (A regex that matched a shorter span would still report success otherwise.)
for gone in ("calc_vertex_for_icons", "calc_vertex_for_number", "generate_plate_name_texture"):
    if s2.count(gone) >= s.count(gone):
        print("01 ANCHOR MATCHED BUT %s SURVIVED -- refusing a half-applied patch" % gone)
        sys.exit(1)

open(f, "w", encoding="latin-1").write(s2)
print("01 applied")
