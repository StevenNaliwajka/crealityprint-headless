#!/usr/bin/env python3
# CrealityPrint headless-slicing patch 4/5.
#
# PrintSettingsPanel.hpp used to declare an explicit template specialization INSIDE the
# class:
#
#     class PrintSettingsPanel {
#         template<typename T> struct ConfigOptionType;
#         template<> struct ConfigOptionType<int> { using type = ConfigOptionInt; };
#         ...
#
# That is ill-formed C++ ([temp.expl.spec]/2: an explicit specialization must be declared
# in a namespace enclosing the specialized template). MSVC accepts it, which is why it
# shipped; GCC 12 on Debian 12 rejects it and libslic3r_gui fails to compile, taking the
# whole slicer build with it -- "explicit specialization in non-namespace scope", then a
# cascade of "invalid use of incomplete type ConfigOptionType<float>" from safe_get/set.
#
# UPSTREAM HAS SINCE FIXED THIS ITSELF, differently and better. As of v7.2.1 the primary
# template stays declared in the class and the three specializations sit at namespace
# scope as `template<> struct PrintSettingsPanel::ConfigOptionType<int> { ... };`, which
# is well-formed and needs no hoisting and no renaming. Detect that and do nothing --
# the old patch reported "expected 1 ConfigOptionType block in the class, found 0" and
# exited non-zero against a tree that was already correct.
import re
import sys

import os

# The tree to patch. Defaults to the real checkout; overridable so the patch series can
# be RUN against fixtures in CI (see patches_test.py) instead of only being discovered
# broken, months later, on a build box.
CP_SRC = os.environ.get("CP_SRC", "/opt/slicer/CrealityPrint")

f = CP_SRC + "/src/slic3r/GUI/simple/PrintSettingsPanel.hpp"

# The file is ISO-8859 (GBK-ish comment bytes), not UTF-8. latin-1 round-trips every byte,
# so read/write through it or the Chinese comments get mangled into a diff we didn't intend.
src = open(f, encoding="latin-1").read()

if "pq_cfg::ConfigOptionType" in src:
    print("  already patched, skipping")
    sys.exit(0)

# Upstream's own fix: the specializations qualified out to namespace scope.
if re.search(r"template<>\s*struct\s+PrintSettingsPanel::ConfigOptionType<", src):
    print("  not needed: upstream declares the specializations at namespace scope")
    sys.exit(0)

# 1. Lift the primary template + its three specializations out of the class body.
block = re.compile(
    r"[ \t]*template<typename T> struct ConfigOptionType;.*?"
    r"template<> struct ConfigOptionType<unsigned>[^\n]*\n",
    re.DOTALL,
)
src, n = block.subn("", src)
if n != 1:
    print("  !! PATCH FAILED: expected 1 ConfigOptionType block in the class, found %d" % n)
    sys.exit(1)

# 2. Re-declare it at namespace scope, before the class that uses it.
anchor = "namespace Slic3r { \nnamespace GUI {\n"
hoisted = anchor + """
// PRINTQUE: hoisted out of class PrintSettingsPanel -- an explicit specialization is not
// allowed in class scope, so GCC rejects what MSVC lets through. Kept in its own namespace
// because Slic3r::ConfigOptionType is a DIFFERENT thing (the enum in libslic3r/Config.hpp),
// and declaring this name directly in Slic3r::GUI would shadow it for the rest of the GUI.
namespace pq_cfg {
template<typename T> struct ConfigOptionType;
template<> struct ConfigOptionType<int>      { using type = ConfigOptionInt; };
template<> struct ConfigOptionType<float>    { using type = ConfigOptionFloat; };
template<> struct ConfigOptionType<unsigned> { using type = ConfigOptionPercent; };
} // namespace pq_cfg
"""
if anchor not in src:
    print("  !! PATCH FAILED: namespace anchor moved (check the CrealityPrint version)")
    sys.exit(1)
src = src.replace(anchor, hoisted, 1)

# 3. Point safe_get/safe_set at the hoisted name.
src, n = re.subn(r"typename ConfigOptionType<T>::type", "typename pq_cfg::ConfigOptionType<T>::type", src)
if n != 2:
    print("  !! PATCH FAILED: expected 2 ConfigOptionType<T> use sites, found %d" % n)
    sys.exit(1)

open(f, "w", encoding="latin-1").write(src)
print("  hoisted ConfigOptionType to namespace scope (%d use sites requalified)" % n)
