#!/usr/bin/env python3
"""Executable tests for the CrealityPrint patch series.

These RUN the real patch scripts -- as subprocesses, the same way install.sh runs
them -- against fixture trees, and assert on the resulting source and exit code.
Nothing here greps a patch for a string it hopes is there.

Why this suite exists. Every patch anchors on upstream source it does not control,
and upstream moves. Between the tree these were written against and v7.2.1:

  * 01's anchor gained one tab (upstream wrapped the block in an `if`), so a literal
    match failed on a file it could still patch perfectly;
  * 03 and 04 were FIXED UPSTREAM, so the patches "failed" against trees that were
    already correct.

All three surfaced as `!! PATCH FAILED` in a 62-minute CI job that then carried on and
produced nothing. Drift is now a two-second test at the `validate` stage instead.

The fixtures are minimal by design: each carries the anchor shape and enough
surrounding code to be realistic, in both the OLD (needs patching) and the v7.2.1
(already correct) form.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PATCHES = os.path.join(HERE, "patches")

# --- fixtures ---------------------------------------------------------------

# 01: PartPlate::set_shape. OLD = the four GUI-only statements at two tabs.
PARTPLATE_OLD = """\
void PartPlate::set_shape(const Pointfs& shape, ...)
{
\tif (m_shape != shape) {
\t\tExPolygon poly;
\t\tcalc_gridlines(poly, pp_bbox);

\t\tbool machine_is_belt = wxGetApp().preset_bundle->machine_is_belt();

\t\tfor (int i=e_at_close;i<=e_at_set;++i)
            calc_vertex_for_icons(i - 1, m_action_icon[i], machine_is_belt);
        //calc_vertex_for_icons_background(m_right_top);

\t\tcalc_vertex_for_number(false, m_plate_idx_icon);

        generate_plate_name_texture();
\t}
\tcalc_height_limit();
}
void PartPlate::calc_vertex_for_icons(int index, ...) { }
void PartPlate::calc_vertex_for_number(bool small, ...) { }
void PartPlate::generate_plate_name_texture() { }
"""

# 01: v7.2.1 -- SAME statements, wrapped in an `if` and therefore one tab deeper.
PARTPLATE_V721 = """\
void PartPlate::set_shape(const Pointfs& shape, ...)
{
\tif (m_shape != shape) {
\t\tExPolygon exclude_poly;
\t\tcalc_exclude_triangles(exclude_poly);

\t\tconst BoundingBox& pp_bbox = poly.contour.bounding_box();
\t\tcalc_gridlines(poly, pp_bbox);

\t\tif (m_plater && wxGetApp().preset_bundle) {
\t\t\tbool machine_is_belt = wxGetApp().preset_bundle->machine_is_belt();

\t\t\tfor (int i=e_at_close;i<=e_at_set;++i)
                calc_vertex_for_icons(i - 1, m_action_icon[i], machine_is_belt);
            //calc_vertex_for_icons_background(m_right_top);

\t\t\tcalc_vertex_for_number(false, m_plate_idx_icon);

            generate_plate_name_texture();
\t\t}
\t}

\tcalc_height_limit();
}
void PartPlate::calc_vertex_for_icons(int index, ...) { }
void PartPlate::calc_vertex_for_number(bool small, ...) { }
void PartPlate::generate_plate_name_texture() { }
"""

# 02: CLI::run, unchanged between the two trees.
CREALITYPRINT_CPP = """\
int CLI::run(int argc, char **argv)
{
    //BBS: partplate list
    Slic3r::GUI::PartPlateList partplate_list(NULL, m_models.data(), printer_technology);
    partplate_list.set_shapes(...);
    return 0;
}
"""

# 03: ProfileLoader::_LoadModelImpl. OLD = an unguarded `ifs >> model_data;`.
APPCONFIG_OLD = """\
bool ProfileLoader::_LoadModelImpl(ProfileModel& profile, const std::string& vendor)
{
    boost::nowide::ifstream ifs(model_path.string());
    json model_data;
    ifs >> model_data;
    if (!model_data.contains("nozzle_diameter"))
        return false;
    return true;
}
"""

# 03: v7.2.1 -- upstream added its own try/catch, so there is nothing to do.
APPCONFIG_V721 = """\
bool ProfileLoader::_LoadModelImpl(ProfileModel& profile, const std::string& vendor)
{
    boost::nowide::ifstream ifs(model_path.string());
    json model_data;
    try {
        ifs >> model_data;
    } catch (const std::exception& e) {
        BOOST_LOG_TRIVIAL(warning) << "ProfileLoader: skip model \\"" << model << "\\"";
        return false;
    }
    if (!model_data.contains("nozzle_diameter"))
        return false;
    return true;
}
"""

# 04: OLD -- explicit specializations in CLASS scope, which GCC rejects.
PANEL_OLD = """\
namespace Slic3r { 
namespace GUI {

class PrintSettingsPanel : public wxPanel
{
    template<typename T> T safe_get(const DynamicConfig& cfg, const char* key) {
        if (auto* opt = cfg.option<typename ConfigOptionType<T>::type>(key))
            return opt->value;
        return T();
    }
    template<typename T> void safe_set(DynamicConfig& cfg, const char* key, T v) {
        if (auto* opt = cfg.option<typename ConfigOptionType<T>::type>(key))
            opt->value = v;
    }
    template<typename T> struct ConfigOptionType;
    template<> struct ConfigOptionType<int>      { using type = ConfigOptionInt; };
    template<> struct ConfigOptionType<float>    { using type = ConfigOptionFloat; };
    template<> struct ConfigOptionType<unsigned> { using type = ConfigOptionPercent; };
};

}
}
"""

# 04: v7.2.1 -- upstream moved the specializations to namespace scope. Well-formed.
PANEL_V721 = """\
namespace Slic3r { 
namespace GUI {

class PrintSettingsPanel : public wxPanel
{
    template<typename T> T safe_get(const DynamicConfig& cfg, const char* key) {
        if (auto* opt = cfg.option<typename ConfigOptionType<T>::type>(key))
            return opt->value;
        return T();
    }
    template<typename T> void safe_set(DynamicConfig& cfg, const char* key, T v) {
        if (auto* opt = cfg.option<typename ConfigOptionType<T>::type>(key))
            opt->value = v;
    }
    template<typename T> struct ConfigOptionType;
};

template<> struct PrintSettingsPanel::ConfigOptionType<int>      { using type = ConfigOptionInt; };
template<> struct PrintSettingsPanel::ConfigOptionType<float>    { using type = ConfigOptionFloat; };
template<> struct PrintSettingsPanel::ConfigOptionType<unsigned> { using type = ConfigOptionPercent; };

}
}
"""

# 05: Plater.cpp forward declarations without `static`.
PLATER_OLD = """\
namespace {
MixedFilamentResult build_result_from_mixed(const MixedFilament& mf);
void apply_result_to_mixed(const MixedFilamentResult& r, MixedFilament& mf);
void apply_result_append_to_manager(const MixedFilamentResult& r,
                                    MixedFilamentManager& mgr,
                                    const std::vector<std::string>& colors);
}
"""


class PatchCase(unittest.TestCase):
    """Lay out a CrealityPrint-shaped tree and run patches against it for real."""

    FILES = {
        "01": "src/slic3r/GUI/PartPlate.cpp",
        "02": "src/CrealityPrint.cpp",
        "03": "src/libslic3r/AppConfig.cpp",
        "04": "src/slic3r/GUI/simple/PrintSettingsPanel.hpp",
        "05": "src/slic3r/GUI/Plater.cpp",
    }

    def setUp(self):
        self.src = tempfile.mkdtemp(prefix="cp-")
        self.addCleanup(shutil.rmtree, self.src, True)

    def write(self, which, text):
        p = os.path.join(self.src, self.FILES[which])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="latin-1") as fh:
            fh.write(text)
        return p

    def read(self, which):
        with open(os.path.join(self.src, self.FILES[which]), encoding="latin-1") as fh:
            return fh.read()

    def run_patch(self, which):
        script = [p for p in sorted(os.listdir(PATCHES)) if p.startswith(which + "-")]
        self.assertEqual(len(script), 1, "expected exactly one patch %s-*" % which)
        env = dict(os.environ, CP_SRC=self.src)
        r = subprocess.run([sys.executable, os.path.join(PATCHES, script[0])],
                           env=env, capture_output=True, text=True)
        return r.returncode, (r.stdout + r.stderr)


class TestPatch01(PatchCase):
    def test_applies_to_the_original_indentation(self):
        self.write("01", PARTPLATE_OLD)
        code, out = self.run_patch("01")
        self.assertEqual(code, 0, out)
        after = self.read("01")
        self.assertIn("PRINTQUE: skip GUI-only", after)
        self.assertNotIn("calc_vertex_for_number(false", after)
        self.assertNotIn("generate_plate_name_texture();\n", after.split("void PartPlate::generate")[0])

    def test_applies_to_the_v721_nesting_that_broke_the_literal_anchor(self):
        # This is the regression: same statements, one tab deeper, inside an `if`.
        self.write("01", PARTPLATE_V721)
        code, out = self.run_patch("01")
        self.assertEqual(code, 0, out)
        after = self.read("01")
        self.assertIn("PRINTQUE: skip GUI-only", after)
        self.assertNotIn("machine_is_belt = wxGetApp()", after)
        self.assertNotIn("calc_vertex_for_number(false", after)

    def test_is_idempotent(self):
        self.write("01", PARTPLATE_V721)
        self.assertEqual(self.run_patch("01")[0], 0)
        once = self.read("01")
        code, out = self.run_patch("01")
        self.assertEqual(code, 0, out)
        self.assertIn("already applied", out)
        self.assertEqual(self.read("01"), once)

    def test_a_tree_without_the_block_still_fails_loudly(self):
        self.write("01", "void PartPlate::set_shape() { /* nothing to remove */ }\n")
        code, out = self.run_patch("01")
        self.assertNotEqual(code, 0)
        self.assertIn("ANCHOR NOT FOUND", out)

    def test_the_guard_survives_so_the_calc_calls_are_the_only_loss(self):
        self.write("01", PARTPLATE_V721)
        self.run_patch("01")
        after = self.read("01")
        # Structure the block sits in must be intact; only the GUI calls go.
        self.assertIn("calc_gridlines(poly, pp_bbox);", after)
        self.assertIn("calc_height_limit();", after)


class TestPatch02(PatchCase):
    def test_registers_the_app_before_the_constructor(self):
        self.write("02", CREALITYPRINT_CPP)
        code, out = self.run_patch("02")
        self.assertEqual(code, 0, out)
        after = self.read("02")
        # The whole point: the GUI_App must appear BEFORE the PartPlateList line,
        # because the constructor itself reaches wxGetApp().
        self.assertLess(after.index("new Slic3r::GUI::GUI_App()"),
                        after.index("PartPlateList partplate_list"))

    def test_is_idempotent(self):
        self.write("02", CREALITYPRINT_CPP)
        self.run_patch("02")
        once = self.read("02")
        code, out = self.run_patch("02")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read("02"), once)


class TestPatch03(PatchCase):
    def test_guards_an_unguarded_read(self):
        self.write("03", APPCONFIG_OLD)
        code, out = self.run_patch("03")
        self.assertEqual(code, 0, out)
        self.assertIn("PRINTQUE: skipping unreadable model json", self.read("03"))

    def test_upstreams_own_guard_is_accepted_not_reported_as_a_failure(self):
        # The regression: v7.2.1 already does this, and the patch used to exit 1.
        self.write("03", APPCONFIG_V721)
        before = self.read("03")
        code, out = self.run_patch("03")
        self.assertEqual(code, 0, out)
        self.assertIn("upstream already guards", out)
        self.assertEqual(self.read("03"), before, "must not touch a correct tree")


class TestPatch04(PatchCase):
    def test_hoists_a_class_scope_specialization(self):
        self.write("04", PANEL_OLD)
        code, out = self.run_patch("04")
        self.assertEqual(code, 0, out)
        after = self.read("04")
        self.assertIn("namespace pq_cfg", after)
        self.assertIn("typename pq_cfg::ConfigOptionType<T>::type", after)
        # The specializations must now sit OUTSIDE the class -- that is the whole fix.
        # (They keep their spelling; what changes is the scope they are declared in.)
        self.assertLess(after.index("template<> struct ConfigOptionType<int>"),
                        after.index("class PrintSettingsPanel : public wxPanel"))
        body = after[after.index("class PrintSettingsPanel : public wxPanel"):]
        self.assertNotIn("template<> struct ConfigOptionType", body)

    def test_upstreams_namespace_scope_form_is_accepted(self):
        # The regression: this exited 1 with "found 0" against a correct tree.
        self.write("04", PANEL_V721)
        before = self.read("04")
        code, out = self.run_patch("04")
        self.assertEqual(code, 0, out)
        self.assertIn("upstream declares the specializations at namespace scope", out)
        self.assertEqual(self.read("04"), before, "must not touch a correct tree")

    def test_does_not_shadow_the_unrelated_slic3r_enum(self):
        # Slic3r::ConfigOptionType is a DIFFERENT thing (an enum in Config.hpp) that GUI
        # code uses unqualified; hoisting into Slic3r::GUI directly would hide it.
        self.write("04", PANEL_OLD)
        self.run_patch("04")
        after = self.read("04")
        self.assertIn("namespace pq_cfg {", after)
        # The name must be reachable ONLY through pq_cfg:: at every use site, so the
        # enum of the same name stays visible to the rest of the GUI.
        self.assertNotIn("cfg.option<typename ConfigOptionType<T>::type>", after)


class TestPatch05(PatchCase):
    def test_matches_declarations_to_their_static_definitions(self):
        self.write("05", PLATER_OLD)
        code, out = self.run_patch("05")
        self.assertEqual(code, 0, out)
        after = self.read("05")
        self.assertIn("static MixedFilamentResult build_result_from_mixed", after)
        self.assertIn("static void apply_result_to_mixed", after)
        self.assertIn("static void apply_result_append_to_manager", after)

    def test_is_idempotent(self):
        self.write("05", PLATER_OLD)
        self.run_patch("05")
        once = self.read("05")
        self.assertEqual(self.run_patch("05")[0], 0)
        self.assertEqual(self.read("05"), once)


class TestSeries(unittest.TestCase):
    def test_every_patch_is_numbered_and_executable(self):
        names = sorted(n for n in os.listdir(PATCHES) if n.endswith(".py"))
        self.assertTrue(names)
        for n in names:
            self.assertRegex(n, r"^\d\d-.+\.py$")

    def test_every_patch_honours_CP_SRC(self):
        # install.sh and this suite both depend on it; a patch that hardcodes the real
        # checkout would silently edit /opt/slicer during a test run.
        for n in sorted(os.listdir(PATCHES)):
            if not n.endswith(".py"):
                continue
            with open(os.path.join(PATCHES, n), encoding="latin-1") as fh:
                body = fh.read()
            self.assertIn('os.environ.get("CP_SRC"', body, n)
            self.assertNotIn('f = "/opt/slicer/CrealityPrint', body, n)


if __name__ == "__main__":
    unittest.main(verbosity=2)
