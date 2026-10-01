#!/usr/bin/env python3
# CrealityPrint headless-slicing patch 3/5.
# ProfileLoader::_LoadModelImpl did `ifs >> model_data;` with no error handling; an
# empty/missing model JSON threw nlohmann::parse_error and aborted the whole (parallel)
# profile load during startup. Skip bad model files instead.
#
# UPSTREAM HAS SINCE FIXED THIS ITSELF. As of v7.2.1 _LoadModelImpl wraps the read in
# its own try/catch that logs and returns false -- the same shape, better message. So
# the honest outcome here is "nothing to do", not "failed": this patch reports the
# upstream guard and exits clean. Kept in the series because the pin can move
# backwards, and because a build that silently loses this guard hangs at startup
# instead of failing.
import re
import sys

import os

# The tree to patch. Defaults to the real checkout; overridable so the patch series can
# be RUN against fixtures in CI (see patches_test.py) instead of only being discovered
# broken, months later, on a build box.
CP_SRC = os.environ.get("CP_SRC", "/opt/slicer/CrealityPrint")

f = CP_SRC + "/src/libslic3r/AppConfig.cpp"
s = open(f, encoding="latin-1").read()

if "PRINTQUE: skipping unreadable model json" in s:
    print("03 already applied")
    sys.exit(0)

# Any try/catch around the read satisfies the requirement, whoever wrote it.
if re.search(r"try\s*\{\s*\n\s*ifs\s*>>\s*model_data;", s):
    print("03 not needed: upstream already guards the model-json read")
    sys.exit(0)

old = (
    "    boost::nowide::ifstream ifs(model_path.string());\n"
    "    json model_data;\n"
    "    ifs >> model_data;\n"
)
new = (
    "    boost::nowide::ifstream ifs(model_path.string());\n"
    "    json model_data;\n"
    "    try {\n"
    "        ifs >> model_data;\n"
    "    } catch (const std::exception &e) {\n"
    "        BOOST_LOG_TRIVIAL(warning) << \"PRINTQUE: skipping unreadable model json \" << model_path.string() << \": \" << e.what();\n"
    "        return false;\n"
    "    }\n"
)
if old not in s:
    print("03 ANCHOR NOT FOUND")
    sys.exit(1)
open(f, "w", encoding="latin-1").write(s.replace(old, new, 1))
print("03 applied")
