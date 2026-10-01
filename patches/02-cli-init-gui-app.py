#!/usr/bin/env python3
# CrealityPrint headless-slicing patch 2/5.
#
# CLI::run drives GUI PartPlate code but never creates a GUI app, so wxGetApp() (and
# wxGetApp().preset_bundle) segfault. Register a minimal GUI_App with a non-null
# PresetBundle so that code is safe headless.
#
# WHERE this goes matters, and it moved. This patch used to inject right before
# partplate_list.set_shapes(). That was enough on the CrealityPrint this recipe was
# first written against, but on release-260630 the PartPlateList CONSTRUCTOR itself now
# reaches GUI_App, ~66 lines earlier:
#
#     PartPlateList::PartPlateList() -> init() -> select_plate(0)
#       -> NotifyAIChatSceneChanged() -> GUI_App::easy_mode()   <-- SIGSEGV
#
# So the app has to exist before the constructor runs, not before set_shapes. Anchoring
# on the construction line covers both, since the guard is idempotent.
#
# The failure this fixes is nastier than a plain crash: google_breakpad catches the
# SIGSEGV and then throws while moving its minidump into /log, and the CLI HANGS instead
# of dying -- so the slice API just times out with no diagnostic at all.
import sys

import os

# The tree to patch. Defaults to the real checkout; overridable so the patch series can
# be RUN against fixtures in CI (see patches_test.py) instead of only being discovered
# broken, months later, on a build box.
CP_SRC = os.environ.get("CP_SRC", "/opt/slicer/CrealityPrint")

f = CP_SRC + "/src/CrealityPrint.cpp"
s = open(f).read()

marker = "PRINTQUE: the CLI never created a GUI app"
anchor = (
    "    //BBS: partplate list\n"
    "    Slic3r::GUI::PartPlateList partplate_list(NULL, m_models.data(), printer_technology);"
)
inject = (
    "    // PRINTQUE: the CLI never created a GUI app, so wxGetApp()/preset_bundle\n"
    "    // segfault in the GUI PartPlate code below -- including inside the\n"
    "    // PartPlateList constructor itself (init -> select_plate ->\n"
    "    // NotifyAIChatSceneChanged -> GUI_App::easy_mode). Register a minimal one\n"
    "    // BEFORE the list is constructed.\n"
    "    if (wxApp::GetInstance() == nullptr) {\n"
    "        auto* pq_gapp = new Slic3r::GUI::GUI_App();\n"
    "        wxApp::SetInstance(pq_gapp);\n"
    "        if (pq_gapp->preset_bundle == nullptr)\n"
    "            pq_gapp->preset_bundle = new Slic3r::PresetBundle();\n"
    "    }\n"
    + anchor
)

if marker in s:
    print("02 already applied")
    sys.exit(0)
if s.count(anchor) != 1:
    print("02 ANCHOR NOT FOUND (expected 1 PartPlateList construction, found %d)" % s.count(anchor))
    sys.exit(1)

open(f, "w").write(s.replace(anchor, inject, 1))
print("02 applied (GUI_App registered before the PartPlateList constructor)")
