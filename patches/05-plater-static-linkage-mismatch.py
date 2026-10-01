#!/usr/bin/env python3
# CrealityPrint headless-slicing patch 5/N.
#
# Plater.cpp forward-declares three MixedFilament helpers inside an anonymous namespace
# WITHOUT `static` (line ~1178), then defines them ~3400 lines later WITH `static`:
#
#     namespace {
#     MixedFilamentResult build_result_from_mixed(const MixedFilament& mf);   // extern
#     ...
#     static MixedFilamentResult build_result_from_mixed(const MixedFilament& mf) { ... }
#
# GCC calls that "was declared 'extern' and later 'static'" and errors out; the
# diagnostic is gated on -fpermissive, so MSVC and a permissive build let it through.
# Both sites are already in the anonymous namespace, so the linkage they actually get is
# identical either way -- this is purely a declaration/definition consistency fix. Add
# `static` to the three declarations so they match the definitions the author wrote.
import sys

import os

# The tree to patch. Defaults to the real checkout; overridable so the patch series can
# be RUN against fixtures in CI (see patches_test.py) instead of only being discovered
# broken, months later, on a build box.
CP_SRC = os.environ.get("CP_SRC", "/opt/slicer/CrealityPrint")

f = CP_SRC + "/src/slic3r/GUI/Plater.cpp"

# ISO-8859 bytes live in this tree's comments; latin-1 round-trips them untouched.
src = open(f, encoding="latin-1").read()

old = (
    "MixedFilamentResult build_result_from_mixed(const MixedFilament& mf);\n"
    "void apply_result_to_mixed(const MixedFilamentResult& r, MixedFilament& mf);\n"
    "void apply_result_append_to_manager(const MixedFilamentResult& r,\n"
    "                                    MixedFilamentManager& mgr,\n"
    "                                    const std::vector<std::string>& colors);\n"
)
new = (
    "static MixedFilamentResult build_result_from_mixed(const MixedFilament& mf);\n"
    "static void apply_result_to_mixed(const MixedFilamentResult& r, MixedFilament& mf);\n"
    "static void apply_result_append_to_manager(const MixedFilamentResult& r,\n"
    "                                    MixedFilamentManager& mgr,\n"
    "                                    const std::vector<std::string>& colors);\n"
)

if new in src:
    print("  already patched, skipping")
    sys.exit(0)
if src.count(old) != 1:
    print("  !! PATCH FAILED: expected 1 forward-declaration block, found %d" % src.count(old))
    sys.exit(1)

open(f, "w", encoding="latin-1").write(src.replace(old, new, 1))
print("  matched build_result_from_mixed forward declarations to their static definitions")
