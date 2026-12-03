#!/usr/bin/env bash
# Real tests, run by the shared pipeline's `validate` stage on the CI runner.
#
# Every suite here is pure Python by design: they exercise the scale maths and the
# build-plate guard by importing slice-api.py directly, and the build-recovery rules
# against fixture trees, with no CrealityPrint engine and no xvfb. That is what makes
# them runnable on the runner at all, and it is worth keeping that way -- the moment a
# test needs the real slicer it stops running in CI.
#
# patches_test and prune_partial_build_test guard the BUILD, not the API, and they are
# here because the two things that wedged this service for two weeks were both invisible
# until an hour into a deploy: three patches quietly missing their anchors after upstream
# moved, and zero-byte objects left by an interrupted build that no later build would
# ever recompile. Both are now two-second checks that run before anything is deployed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

if python3 -c "import pytest" 2>/dev/null; then
  exec python3 -m pytest -q pack_scale_test.py plate_fit_test.py prune_partial_build_test.py patches_test.py
fi

# No pytest on the runner: all four suites are unittest, so fall back rather than skip.
echo "(pytest not installed; running under unittest)"
exec python3 -m unittest -v pack_scale_test plate_fit_test prune_partial_build_test patches_test
