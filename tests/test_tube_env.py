"""Tests for the fixed impedance-tube environment (tube_env.py, its validator rules and its form mapping).
Run: python3 -I tests/test_tube_env.py   (no solver is started; the solver run itself is checked by hand, see README)."""
import math
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import gui_api as g  # noqa: E402
import tube_env as t  # noqa: E402
import validate_manifest as vm  # noqa: E402

RUN = {"name": "tube", "environment": "impedance_tube", "freq_start": 600, "freq_stop": 4000, "num_freq": 35}


def report(run):
    return vm.validate_manifest({"runs": [run]})[0][0]


class Definition(unittest.TestCase):
    def test_geometry_script(self):
        geo = t.geo_text({**RUN, "mesh_size_m": 0.004})
        self.assertIn("Cylinder(1) = {0, 0, 0, 0, 0.4638, 0, 0.0199}", geo)
        for name in ('"inlet"', '"termination"', '"wall"', '"air"'):
            self.assertIn(name, geo)
        self.assertIn("CharacteristicLengthMax = 0.004", geo)
        self.assertEqual(t.mesh_size(RUN), 0.003)

    def test_estimate_follows_the_measured_runs(self):
        e3, e2 = t.estimate({**RUN, "num_freq": 100}), t.estimate({**RUN, "num_freq": 100, "mesh_size_m": 0.002})
        self.assertAlmostEqual(e3["tets"], 105000, delta=15000)        # measured 116k elements including the surface
        self.assertAlmostEqual(e3["seconds"], 64, delta=15)            # measured 56 s + meshing
        self.assertGreater(e2["seconds"], 5 * e3["seconds"])           # measured 567 s against 56 s

    def test_limits_match_the_plotter_formulas(self):
        lo, hi, cut = t.limits_hz()
        c = math.sqrt(141855 / 1.204)
        self.assertAlmostEqual(hi, 0.45 * c / 0.03175, delta=0.5)
        self.assertAlmostEqual(cut, 0.58 * c / 0.0398, delta=0.5)
        self.assertAlmostEqual(lo, 0.05 * c / 0.03175, delta=0.5)

    def test_sim_xml_is_well_formed_and_has_the_tube_settings(self):
        x = t.sim_xml({**RUN, "source_pa": 2}, "tube")
        root = ET.fromstring(x)
        text = x
        self.assertIn('<gmsh fileName="tube.msh"/>', text)
        self.assertIn('<region name="air" material="air">', text)
        self.assertIn('<pressure name="inlet" value="2">', text)
        self.assertIn("<numFreq>35</numFreq>", text)
        self.assertIn('start="0.26464"', text)
        self.assertIn('start="0.29639"', text)
        self.assertEqual(root.tag.split("}")[-1], "cfsSimulation")

    def test_frequencies(self):
        self.assertEqual(t.frequencies({"freq_start": 100, "freq_stop": 300, "num_freq": 3}), [100, 200, 300])
        self.assertEqual(t.frequencies({"freq_start": 100, "freq_stop": 100, "num_freq": 1}), [100])


class Analysis(unittest.TestCase):
    def test_exact_empty_tube_gives_alpha_zero(self):
        fs = [600.0, 1234.5, 2500.0, 4000.0]
        pa = [complex(t.exact_pressure(t.TUBE["mic_far_y_m"], f, 1.0)) for f in fs]
        pb = [complex(t.exact_pressure(t.TUBE["mic_near_y_m"], f, 1.0)) for f in fs]
        for r in t.analyse(fs, pa, pb, 1.0):
            self.assertLess(abs(r["alpha"]), 1e-9)
            self.assertAlmostEqual(r["abs_R"], 1.0, places=9)

    def test_a_known_reflection_is_recovered(self):
        # waves written as in absorption.py: x from the sample, p = I e^{+jkx} + R e^{-jkx}, with r = R/I
        import cmath
        c = t.speed_of_sound()
        L = t.TUBE["length_m"]
        x1, x2 = L - t.TUBE["mic_far_y_m"], L - t.TUBE["mic_near_y_m"]
        f, rr = 1500.0, 0.5 * cmath.exp(0.7j)
        k = 2 * math.pi * f / c
        pa = cmath.exp(1j * k * x1) + rr * cmath.exp(-1j * k * x1)
        pb = cmath.exp(1j * k * x2) + rr * cmath.exp(-1j * k * x2)
        out = t.analyse([f], [pa], [pb], 1.0)[0]
        self.assertAlmostEqual(out["abs_R"], 0.5, places=9)
        self.assertAlmostEqual(out["alpha"], 0.75, places=9)

    def test_plot_is_valid_xml(self):
        fs = [600.0 + 100 * i for i in range(10)]
        pa = [complex(t.exact_pressure(t.TUBE["mic_far_y_m"], f, 1.0)) for f in fs]
        pb = [complex(t.exact_pressure(t.TUBE["mic_near_y_m"], f, 1.0)) for f in fs]
        ET.fromstring(t.plot_svg(t.analyse(fs, pa, pb, 1.0), "a < b & c"))


class Validator(unittest.TestCase):
    def test_valid_run(self):
        r = report(RUN)
        self.assertEqual(r.errors, [], r.issues)
        self.assertGreater(r.estimate["tets"], 50000)

    def test_unknown_environment_and_keys(self):
        self.assertIn("UNKNOWN_ENVIRONMENT", [i["code"] for i in report({**RUN, "environment": "box"}).errors])
        self.assertIn("UNKNOWN_KEY", [i["code"] for i in report({**RUN, "box": {"L": 1}}).errors])
        self.assertIn("UNKNOWN_KEY", [i["code"] for i in report({**RUN, "objects": []}).errors])
        self.assertIn("UNKNOWN_KEY", [i["code"] for i in report({**RUN, "foam_slab": {}}).errors])

    def test_missing_and_bad_values(self):
        run = {k: v for k, v in RUN.items() if k != "num_freq"}
        self.assertIn("MISSING_KEY", [i["code"] for i in report(run).errors])
        for bad in (0, -3, 1.5, True, 5000, "10"):
            self.assertIn("BAD_NUM_FREQ", [i["code"] for i in report({**RUN, "num_freq": bad}).errors], bad)
        self.assertIn("OUT_OF_RANGE", [i["code"] for i in report({**RUN, "freq_stop": 100}).errors])
        self.assertTrue(report({**RUN, "freq_start": 700, "freq_stop": 700, "num_freq": 3}).errors)
        self.assertEqual(report({**RUN, "freq_stop": 600, "freq_start": 600, "num_freq": 1}).errors, [])
        self.assertIn("NOT_A_NUMBER", [i["code"] for i in report({**RUN, "source_pa": "1"}).errors])

    def test_mesh_size_rules(self):
        for bad in (0.0005, 0.02, "3", True):
            self.assertIn("OUT_OF_RANGE" if isinstance(bad, float) else "NOT_A_NUMBER",
                          [i["code"] for i in report({**RUN, "mesh_size_m": bad}).errors], bad)
        self.assertEqual(report({**RUN, "mesh_size_m": 0.002}).errors, [])
        self.assertIn("LARGE_MESH", [i["code"] for i in report({**RUN, "mesh_size_m": 0.0015}).warnings])
        self.assertIn("TOO_MANY_ELEMENTS", [i["code"] for i in report({**RUN, "mesh_size_m": 0.001}).errors])
        self.assertIn("MESH_COARSE_FOR_FREQUENCY", [i["code"] for i in report({**RUN, "mesh_size_m": 0.006}).warnings])
        self.assertNotIn("MESH_COARSE_FOR_FREQUENCY", [i["code"] for i in report(RUN).warnings])

    def test_band_warnings(self):
        codes = [i["code"] for i in report({**RUN, "freq_start": 200, "freq_stop": 4800, "num_freq": 100}).warnings]
        self.assertIn("BELOW_VALID_BAND", codes)
        self.assertNotIn("ABOVE_VALID_BAND", codes)
        self.assertIn("ABOVE_VALID_BAND", [i["code"] for i in report({**RUN, "freq_stop": 6000}).warnings])
        self.assertEqual(report(RUN).warnings, [])

    def test_series_and_name_rules_still_apply(self):
        self.assertIn("BAD_SERIES", [i["code"] for i in report({**RUN, "series": "../x"}).errors])
        self.assertIn("BAD_NAME", [i["code"] for i in report({**RUN, "name": ""}).errors])

    def test_ordinary_runs_are_unaffected(self):
        run = g.build_manifest({"object_kind": "none"})[0]["runs"][0]
        self.assertEqual(report(run).errors, [])


class Form(unittest.TestCase):
    ENV = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4000",
           "freq_step": "100", "source_pa": "2", "series": "s1"}

    def test_builds_one_tube_run(self):
        p = g.preview({"environment": self.ENV, "objects": []})
        self.assertTrue(p["report"]["ok"], p)
        run = p["manifest"]["runs"][0]
        self.assertEqual((run["num_freq"], run["freq_start"], run["freq_stop"], run["source_pa"], run["series"]),
                         (35, 600.0, 4000.0, 2.0, "s1"))
        self.assertEqual(run["mesh_size_m"], 0.003)
        self.assertEqual(len(p["manifest"]["runs"]), 1)

    def test_objects_and_box_fields_are_ignored(self):
        a = g.preview({"environment": {**self.ENV, "L": "abc"}, "objects": [{"object_kind": "none", "radius": "x"}]})
        self.assertTrue(a["report"]["ok"], a)
        self.assertEqual(len(a["manifest"]["runs"]), 1)
        self.assertNotIn("object", a["manifest"]["runs"][0])

    def test_step_must_fit_the_range(self):
        p = g.preview({"environment": {**self.ENV, "freq_step": "70"}, "objects": []})
        self.assertFalse(p["report"]["ok"])
        self.assertEqual(p["form_errors"][0]["field"], "freq_step")
        for bad in ("0", "-5"):
            self.assertFalse(g.preview({"environment": {**self.ENV, "freq_step": bad}, "objects": []})["report"]["ok"])

    def test_round_trip_through_the_manifest(self):
        m = g.preview({"environment": self.ENV, "objects": []})["manifest"]
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r)
        self.assertEqual(r["environment"]["environment_type"], "impedance_tube")
        again = g.preview({"environment": r["environment"], "objects": r["objects"]})["manifest"]
        self.assertEqual(again, m)

    def test_extra_keys_lock_the_form(self):
        m = {"runs": [{**RUN, "series": "s"}]}
        self.assertTrue(g.form_from_manifest(m)["representable"])
        m = {"runs": [{**RUN, "bogus": 1}]}
        self.assertFalse(g.form_from_manifest(m)["representable"])

    def test_default_form_is_still_the_box(self):
        self.assertEqual(g.DEFAULT_ENV["environment_type"], "box")
        self.assertIn("box", g.preview({"object_kind": "none"})["manifest"]["runs"][0])


SAMPLE = {"material": "foam_light", "thickness": 0.05}


class Sample(unittest.TestCase):
    RUN = {**RUN, "sample": SAMPLE}

    def test_geometry_has_a_foam_volume_against_the_termination(self):
        geo = t.geo_text(self.RUN)
        self.assertIn("Cylinder(2) = {0, 0.4138, 0, 0, 0.05, 0, 0.0199}", geo)
        self.assertIn("BooleanFragments", geo)
        self.assertIn('Physical Volume("foam1"', geo)
        self.assertIn("Field[1].VIn", geo)
        self.assertNotIn("Cylinder(2)", t.geo_text(RUN))
        self.assertEqual(t.layers_of(self.RUN), [SAMPLE])

    def test_foam_mesh_is_not_coarser_than_air(self):
        self.assertLessEqual(t.foam_mesh_size(self.RUN), t.mesh_size(self.RUN))

    def test_xml_has_the_foam_region_and_one_frequency(self):
        x = t.sim_xml(self.RUN, "tube", 1000.0, 1000.0, 1, prefix="007_")
        ET.fromstring(x)
        self.assertIn('<region name="foam1" material="foam_light">', x)
        self.assertIn('<region name="foam1" complexFluid="yes" />', x)
        self.assertIn("<numFreq>1</numFreq>", x)
        self.assertIn("history/007_mic1", x)
        self.assertNotIn("foam", t.sim_xml(RUN, "tube"))

    def test_face_moves_with_the_sample(self):
        self.assertAlmostEqual(t.sample_face_y(self.RUN), 0.4138)
        self.assertAlmostEqual(t.sample_face_y(RUN), 0.4638)

    def test_a_known_layer_is_recovered(self):
        # pressures built from the exact reflection coefficient of the layer, microphones relative to the sample face
        import absorption
        import cmath
        c = t.speed_of_sound()
        face = t.sample_face_y(self.RUN)
        x1, x2 = face - t.TUBE["mic_far_y_m"], face - t.TUBE["mic_near_y_m"]
        f = 1500.0
        pr, sigma = t.foam_properties(self.RUN, f)
        z0 = 1.204 * c
        zs = -1j * pr["Zc"] / cmath.tan(pr["k"] * 0.05)
        rr = (zs - z0) / (zs + z0)
        k = 2 * math.pi * f / c
        pa = cmath.exp(1j * k * x1) + rr * cmath.exp(-1j * k * x1)
        pb = cmath.exp(1j * k * x2) + rr * cmath.exp(-1j * k * x2)
        out = t.analyse([f], [pa], [pb], 1.0, self.RUN)[0]
        self.assertAlmostEqual(out["alpha"], out["alpha_exact"], places=9)
        self.assertAlmostEqual(out["alpha"], absorption.layer_absorption(f, 0.05, sigma, 1.204, c), places=9)

    def test_estimate_grows_with_a_sample(self):
        self.assertGreater(t.estimate(self.RUN)["seconds"], t.estimate(RUN)["seconds"])

    def test_validator(self):
        self.assertEqual(report(self.RUN).errors, [], report(self.RUN).issues)
        bad = lambda smp: [i["code"] for i in report({**RUN, "sample": smp}).errors]
        self.assertIn("UNKNOWN_MATERIAL", bad({"material": "rigid", "thickness": 0.05}))
        self.assertIn("UNKNOWN_MATERIAL", bad({"material": "nope", "thickness": 0.05}))
        self.assertIn("SAMPLE_TOO_THICK", bad({"material": "foam_light", "thickness": 0.2}))
        self.assertIn("OUT_OF_RANGE", bad({"material": "foam_light", "thickness": 0}))
        self.assertIn("MISSING_KEY", bad({"material": "foam_light"}))
        self.assertIn("UNKNOWN_KEY", bad({"material": "foam_light", "thickness": 0.05, "x": 1}))
        self.assertIn("BAD_TYPE", bad("foam"))
        self.assertIn("BAD_NUM_FREQ", [i["code"] for i in report({**self.RUN, "num_freq": 400}).errors])
        self.assertEqual(report({**RUN, "sample": {"material": "foam_light", "thickness": 0.147}}).errors, [])
        self.assertIn("SAMPLE_THIN_FOR_MESH", [i["code"] for i in report({**RUN, "sample": {"material": "foam_light", "thickness": 0.005}}).warnings])

    def test_form_round_trip(self):
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4000",
               "freq_step": "100", "tube_layers": "foam_medium 30"}
        m = g.preview({"environment": env, "objects": []})["manifest"]
        self.assertEqual(m["runs"][0]["sample"], {"material": "foam_medium", "thickness": 0.03})
        self.assertIn("foam_medium", m["runs"][0]["name"])
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r)
        self.assertEqual(g.preview({"environment": r["environment"], "objects": r["objects"]})["manifest"], m)
        none = g.preview({"environment": {**env, "tube_layers": ""}, "objects": []})["manifest"]
        self.assertNotIn("sample", none["runs"][0])
        self.assertNotIn("layers", none["runs"][0])


STACK = [{"material": "foam_light", "thickness": 0.03}, {"material": "air", "thickness": 0.02},
         {"material": "foam_dense", "thickness": 0.04}, {"material": "air", "thickness": 0.01}]


class Layers(unittest.TestCase):
    RUN = {**RUN, "layers": STACK}

    def test_positions_run_from_the_front_to_the_termination(self):
        self.assertAlmostEqual(t.total_thickness(self.RUN), 0.10)
        self.assertAlmostEqual(t.sample_face_y(self.RUN), 0.3638)
        f = t.foam_layers(self.RUN)
        self.assertEqual([x["k"] for x in f], [1, 3])
        self.assertEqual((f[0]["y0"], f[0]["y1"]), (0.3638, 0.3938))
        self.assertEqual((f[1]["y0"], f[1]["y1"]), (0.4138, 0.4538))      # 10 mm of air behind it, against the termination

    def test_geometry_fragments_every_foam_and_keeps_air_gaps_as_air(self):
        geo = t.geo_text(self.RUN)
        self.assertIn("Volume{2, 3}", geo)
        self.assertIn('Physical Volume("foam1"', geo)
        self.assertIn('Physical Volume("foam3"', geo)
        self.assertNotIn('"foam2"', geo)
        self.assertIn("Background Field = 3", geo)
        self.assertEqual(geo.count("= Box;"), 2)

    def test_xml_has_a_region_for_each_foam(self):
        x = t.sim_xml(self.RUN, "tube", 1000.0, 1000.0, 1)
        ET.fromstring(x)
        self.assertIn('<region name="foam1" material="foam_light">', x)
        self.assertIn('<region name="foam3" material="foam_dense">', x)
        self.assertNotIn('"foam2"', x)

    def test_exact_stack_matches_known_cases(self):
        import absorption as a
        c, rho = t.speed_of_sound(), 1.204
        one = [{"thickness": 0.05, "sigma": 6000}]
        for f in (300.0, 1500.0, 4000.0):
            self.assertAlmostEqual(a.stack_absorption(f, one, rho, c), a.layer_absorption(f, 0.05, 6000, rho, c), places=12)
            self.assertAlmostEqual(a.stack_absorption(f, [{"thickness": 0.03, "sigma": None}], rho, c), 0.0, places=12)
            # a foam split into two touching layers of the same material is the same as one layer
            split = [{"thickness": 0.02, "sigma": 6000}, {"thickness": 0.03, "sigma": 6000}]
            self.assertAlmostEqual(a.stack_absorption(f, split, rho, c), a.stack_absorption(f, one, rho, c), places=12)
        # an air gap behind the foam changes the result
        gap = [{"thickness": 0.03, "sigma": 6000}, {"thickness": 0.02, "sigma": None}]
        self.assertNotAlmostEqual(a.stack_absorption(1500.0, gap, rho, c), a.stack_absorption(1500.0, one, rho, c), places=2)

    def test_analyse_recovers_the_stack(self):
        import absorption
        import cmath
        c = t.speed_of_sound()
        face = t.sample_face_y(self.RUN)
        x1, x2 = face - t.TUBE["mic_far_y_m"], face - t.TUBE["mic_near_y_m"]
        f = 2200.0
        a = absorption.stack_absorption(f, t.stack_for_exact(self.RUN, f), 1.204, c)
        rr = cmath.sqrt(1 - a)                          # a reflection with the right magnitude; the method returns |r|
        k = 2 * math.pi * f / c
        pa = cmath.exp(1j * k * x1) + rr * cmath.exp(-1j * k * x1)
        pb = cmath.exp(1j * k * x2) + rr * cmath.exp(-1j * k * x2)
        out = t.analyse([f], [pa], [pb], 1.0, self.RUN)[0]
        self.assertAlmostEqual(out["alpha"], a, places=9)
        self.assertAlmostEqual(out["alpha_exact"], a, places=12)

    def test_validator(self):
        self.assertEqual(report(self.RUN).errors, [], report(self.RUN).issues)
        bad = lambda layers, **kw: [i["code"] for i in report({**RUN, "layers": layers, **kw}).errors]
        self.assertIn("BAD_LAYERS", bad([]))
        self.assertIn("BAD_LAYERS", bad("foam_light"))
        self.assertIn("BAD_LAYERS", bad([{"material": "foam_light", "thickness": 0.01}] * 7))
        self.assertIn("NO_FOAM_LAYER", bad([{"material": "air", "thickness": 0.05}]))
        self.assertIn("UNKNOWN_MATERIAL", bad([{"material": "rigid", "thickness": 0.05}]))
        self.assertIn("SAMPLE_TOO_THICK", bad([{"material": "foam_light", "thickness": 0.1}, {"material": "air", "thickness": 0.06}]))
        self.assertIn("OUT_OF_RANGE", bad([{"material": "foam_light", "thickness": -1}]))
        self.assertIn("SAMPLE_AND_LAYERS", bad(STACK, sample=STACK[0]))
        self.assertEqual(bad([{"material": "foam_light", "thickness": 0.05}, {"material": "air", "thickness": 0.097}]), [])
        # "air" is only a layer in a list, not a single sample
        self.assertIn("UNKNOWN_MATERIAL", [i["code"] for i in report({**RUN, "sample": {"material": "air", "thickness": 0.02}}).errors])

    def test_form_text_round_trip(self):
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4000", "freq_step": "100",
               "tube_layers": "foam_light 30\nair 20\nfoam_dense 40\nair 10"}
        p = g.preview({"environment": env, "objects": []})
        self.assertTrue(p["report"]["ok"], p)
        run = p["manifest"]["runs"][0]
        self.assertNotIn("sample", run)
        self.assertEqual([x["material"] for x in run["layers"]], ["foam_light", "air", "foam_dense", "air"])
        self.assertAlmostEqual(run["layers"][0]["thickness"], 0.03)
        r = g.form_from_manifest(p["manifest"])
        self.assertTrue(r["representable"], r)
        self.assertEqual(g.preview({"environment": r["environment"], "objects": r["objects"]})["manifest"], p["manifest"])

    def test_form_text_errors(self):
        for bad in ("foam_light", "foam_light abc", "foam_light 30 40", "foam_light nan"):
            env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4000",
                   "freq_step": "100", "tube_layers": bad}
            p = g.preview({"environment": env, "objects": []})
            self.assertFalse(p["report"]["ok"], bad)
            self.assertEqual(p["form_errors"][0]["field"], "tube_layers", bad)
        self.assertEqual(g.preview({"environment": {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600",
                                    "freq_stop": "4000", "freq_step": "100", "tube_layers": "air 20"}, "objects": []})["report"]["ok"], False)


class ParaViewScript(unittest.TestCase):
    def _write(self, run, freqs):
        import ast
        import tempfile
        import paraview_script as ps
        with tempfile.TemporaryDirectory() as d:
            path = ps.write_for_tube(run, d, freqs)
            text = path.read_text()
            self.assertEqual(path.name, f"{run['name']}_paraview.py")
        ast.parse(text)                                     # the written file is valid Python
        self.assertNotIn("@@CONFIG@@", text)
        ns = {}
        cfg_text = text[text.index("CONFIG = {"):text.index("\n}\n") + 3]
        exec(cfg_text, ns)
        return ns["CONFIG"]

    def test_empty_tube_is_one_multi_frequency_file(self):
        c = self._write(RUN, t.frequencies(RUN))
        self.assertEqual(c["mode"], "frequency")
        self.assertEqual(len(c["files"]), 1)
        self.assertTrue(c["files"][0][1].endswith("/results_hdf5/tube.cfs"))
        self.assertEqual(c["slice_regions"], ["air"])
        self.assertEqual(c["foam_regions"], [])
        self.assertEqual((c["mic_far_y"], c["mic_near_y"]), (0.26464, 0.29639))

    def test_layers_have_one_file_per_frequency_and_a_region_per_foam(self):
        run = {**RUN, "layers": STACK, "num_freq": 5, "freq_start": 600, "freq_stop": 1000}
        freqs = t.frequencies(run)
        c = self._write(run, freqs)
        self.assertEqual(c["mode"], "phase")
        self.assertEqual([f for f, _ in c["files"]], freqs)
        self.assertTrue(c["files"][2][1].endswith("/results_hdf5/tube_f003.cfs"))
        self.assertEqual(c["foam_regions"], ["foam1", "foam3"])           # the air gaps are air, not regions
        self.assertEqual(c["slice_regions"], ["air", "foam1", "foam3"])
        self.assertEqual(c["frequency_hz"], 800.0)                        # the middle frequency

    def test_one_foam_sample_names_its_region_foam1(self):
        c = self._write({**RUN, "sample": SAMPLE}, t.frequencies(RUN))
        self.assertEqual(c["foam_regions"], ["foam1"])










PLATE = {"material": "plate_mpp_a", "thickness": 0.0005}          # a perforated plate of the materials library: 0.4 mm holes, 1% open
CAVITY = {"material": "air", "thickness": 0.05}


class PerforatedPlate(unittest.TestCase):
    RUN = {**RUN, "layers": [PLATE, CAVITY]}

    def codes(self, layers, level="errors", **kw):
        return [i["code"] for i in getattr(report({**RUN, "layers": layers, **kw}), level)]

    def test_a_thin_plate_takes_a_one_millimetre_region(self):
        self.assertEqual(t.layer_thickness(PLATE), 0.002)
        self.assertEqual(t.layer_thickness({**PLATE, "thickness": 0.003}), 0.003)
        self.assertEqual(t.layer_thickness(CAVITY), 0.05)
        self.assertAlmostEqual(t.total_thickness(self.RUN), 0.052)
        self.assertAlmostEqual(t.sample_face_y(self.RUN), 0.4638 - 0.052)

    def test_regions_and_materials(self):
        f = t.foam_layers(self.RUN)
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["k"], f[0]["material"], f[0]["key"], f[0]["kind"]), (1, "plate1", None, "plate"))
        self.assertAlmostEqual(f[0]["y0"], 0.4118)
        self.assertAlmostEqual(f[0]["y1"], 0.4138)
        r = t.foam_regions(self.RUN)
        self.assertEqual([(x["region"], x["material"], x["kind"]) for x in r], [("foam1", "plate1", "plate")])
        self.assertTrue(t.per_frequency(self.RUN))

    def test_geometry_refines_the_plate_region(self):
        geo = t.geo_text(self.RUN)
        self.assertIn("Cylinder(2) = {0, 0.4118, 0, 0, 0.002, 0, 0.0199};", geo)
        self.assertIn("Field[1].VIn = 0.001;", geo)                    # at least two elements through the plate
        self.assertIn("Field[1].Thickness = 0.004;", geo)

    def test_xml_names_the_plate_material(self):
        x = t.sim_xml(self.RUN, "tube", 1000.0, 1000.0, 1)
        ET.fromstring(x)
        self.assertIn('<region name="foam1" material="plate1">', x)
        self.assertIn('<region name="foam1" complexFluid="yes" />', x)

    def test_material_block(self):
        rho, K, ok = t.region_fluid(self.RUN, t.foam_regions(self.RUN)[0], 1500.0)
        xml = t.eq_material_xml("plate1", rho, K, "test")
        ET.fromstring("<root>" + xml.replace("<!-- test -->", "") + "</root>")
        self.assertIn('<material name="plate1">', xml)
        self.assertLess(rho.imag, 0)
        self.assertTrue(ok)

    def test_the_exact_stack_includes_the_plate_as_an_equivalent_fluid(self):
        st = t.stack_for_exact(self.RUN, 1500.0)
        self.assertEqual(len(st), 2)
        self.assertIn("rho_eff", st[0])
        self.assertAlmostEqual(st[0]["thickness"], 0.002)
        self.assertEqual(st[1], {"thickness": 0.05, "sigma": None})
        import absorption, perforate
        a = absorption.stack_absorption(1500.0, st, 1.204, t.speed_of_sound())
        ideal = perforate.absorption_on_cavity(1500.0, 0.0005, 0.0004, 0.01, 0.05, 1.204, t.speed_of_sound())
        self.assertAlmostEqual(a, ideal, delta=0.01, msg="the 2 mm stand-in layer and the ideal plate agree")

    def test_a_plate_has_no_foam_flow_resistivity_but_counts_as_a_layer_that_absorbs(self):
        self.assertEqual(report(self.RUN).errors, [], report(self.RUN).issues)
        self.assertNotIn("NO_FOAM_LAYER", self.codes([PLATE, CAVITY]))
        self.assertEqual(self.codes([PLATE]), [], "a plate alone is allowed (no cavity)")

    def test_warnings_say_it_is_not_checked_and_is_modelled_thicker(self):
        w = self.codes([PLATE, CAVITY], "warnings")
        self.assertIn("PLATE_NOT_CHECKED", w)
        self.assertIn("PLATE_MODELLED_THICKER", w)
        self.assertNotIn("PLATE_MODELLED_THICKER", self.codes([{**PLATE, "thickness": 0.002}, CAVITY], "warnings"))

    def test_the_plate_is_a_library_material_and_its_parameters_come_from_it(self):
        e = t.plate_entry(PLATE)
        self.assertEqual((e["kind"], e["hole_diameter_m"], e["perforation"]), ("perforated_plate", 0.0004, 0.01))
        self.assertIsNone(t.plate_entry(CAVITY))
        self.assertIsNone(t.plate_entry({"material": "foam_light", "thickness": 0.03}))
        self.assertIsNone(t.plate_entry({"material": "nothing_like_it", "thickness": 0.03}))
        self.assertTrue(t.is_plate({"material": "plate_mpp_b", "thickness": 0.001}))
        a = t.plate_fluid(PLATE, 1500.0)
        b = t.plate_fluid({"material": "plate_mpp_b", "thickness": 0.0005}, 1500.0)
        self.assertNotEqual(a, b, "a different plate in the library gives a different fluid")

    def test_the_layer_needs_only_a_material_and_a_thickness(self):
        self.assertIn("MISSING_KEY", self.codes([{"material": "plate_mpp_a"}]))
        self.assertIn("UNKNOWN_KEY", self.codes([{**PLATE, "hole_diameter": 0.0004}]), "the holes belong to the library entry, not the layer")
        self.assertIn("UNKNOWN_KEY", self.codes([{**PLATE, "perforation": 0.01}]))
        self.assertIn("OUT_OF_RANGE", self.codes([{**PLATE, "thickness": 0.00005}, CAVITY]))
        self.assertIn("OUT_OF_RANGE", self.codes([{**PLATE, "thickness": 0.01}, CAVITY]))
        self.assertIn("NOT_A_NUMBER", self.codes([{**PLATE, "thickness": "0.5"}]))
        self.assertIn("UNKNOWN_MATERIAL", [i["code"] for i in report({**RUN, "sample": PLATE}).errors], "the single-sample key is for foams")

    def test_an_inline_plate_definition_is_refused_with_the_way_forward(self):
        r = report({**RUN, "layers": [{"material": "perforated_plate", "thickness": 0.0005, "hole_diameter": 0.0004, "perforation": 0.01}, CAVITY]})
        msgs = " ".join(i["message"] for i in r.errors)
        self.assertIn("UNKNOWN_MATERIAL", [i["code"] for i in r.errors])
        self.assertIn("materials library", msgs)

    def test_an_unknown_plate_name_lists_the_library(self):
        r = report({**RUN, "layers": [{"material": "plate_zzz", "thickness": 0.0005}]})
        self.assertIn("plate_mpp_a", " ".join(i["message"] for i in r.errors))

    def test_the_stack_limit_counts_the_plate_region(self):
        self.assertIn("SAMPLE_TOO_THICK", self.codes([PLATE, {"material": "air", "thickness": 0.1455}]))      # 145.5 + 2 mm > 147.4
        self.assertEqual(self.codes([PLATE, {"material": "air", "thickness": 0.1445}]), [])

    def test_text_format_round_trip_through_the_form(self):
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4000", "freq_step": "100",
               "tube_layers": "plate_mpp_a 0.5\nair 50"}
        p = g.preview({"environment": env, "objects": []})
        self.assertTrue(p["report"]["ok"], p)
        run = p["manifest"]["runs"][0]
        self.assertEqual(run["layers"][0], {"material": "plate_mpp_a", "thickness": 0.0005})
        self.assertNotIn("sample", run, "a plate alone must not become the foam-only sample key")
        self.assertIn("plate_mpp_a_0.5mm_air_50mm", run["name"])
        r = g.form_from_manifest(p["manifest"])
        self.assertTrue(r["representable"], r)
        self.assertEqual(r["environment"]["tube_layers"], "plate_mpp_a 0.5\nair 50")
        self.assertEqual(g.preview({"environment": r["environment"], "objects": r["objects"]})["manifest"], p["manifest"])

    def test_a_single_plate_layer_is_written_as_layers(self):
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "1000", "freq_step": "100", "tube_layers": "plate_mpp_a 0.5"}
        run = g.preview({"environment": env, "objects": []})["manifest"]["runs"][0]
        self.assertIn("layers", run)
        self.assertNotIn("sample", run)
        env["tube_layers"] = "foam_light 30"
        self.assertIn("sample", g.preview({"environment": env, "objects": []})["manifest"]["runs"][0])

    def test_text_format_errors(self):
        for bad in ("plate_mpp_a", "plate_mpp_a 0.5 d=0.4", "plate_mpp_a 0.5 d=0.4 p=1", "foam_light x", "foam_light nan"):
            env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "1000", "freq_step": "100",
                   "tube_layers": bad}
            p = g.preview({"environment": env, "objects": []})
            self.assertFalse(p["report"]["ok"], bad)
            self.assertEqual(p["form_errors"][0]["field"], "tube_layers", bad)

    def test_paraview_shows_the_plate_as_a_foam_region(self):
        import paraview_script as ps
        c = ps.tube_config(self.RUN, [600.0, 800.0], "/tmp/x")
        self.assertEqual(c["foam_regions"], ["foam1"])
        self.assertEqual(c["mode"], "phase")

    def test_the_summary_text_names_the_plate(self):
        self.assertEqual(t.layer_text(PLATE), "plate_mpp_a 0.5 mm (holes 0.4 mm, 1%)")
        self.assertEqual(t.layer_text(CAVITY), "air 50 mm")


class Packaging(unittest.TestCase):
    def test_folder_names(self):
        self.assertEqual((t.RESULT_DIR, t.SOLVER_DIR), ("Result Data", "Solver Files"))

    def test_file_away_moves_only_the_named_files_and_replaces_older_ones(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for n in ("a.xml", "a.info.xml", "materials.xml", "a.msh"):
                (d / n).write_text(n)
            (d / "Solver Files").mkdir()
            (d / "Solver Files" / "a.xml").write_text("old")
            t.file_away(d, ["a.xml", "a.info.xml", "missing.xml"], "Solver Files")
            self.assertEqual(sorted(p.name for p in (d / "Solver Files").iterdir()), ["a.info.xml", "a.xml"])
            self.assertEqual((d / "Solver Files" / "a.xml").read_text(), "a.xml", "the older file was replaced")
            self.assertTrue((d / "materials.xml").is_file() and (d / "a.msh").is_file(), "nothing else moves")
            self.assertFalse((d / "a.xml").exists())


class NoObjects(unittest.TestCase):
    """Objects in the tube were removed on 2026-12-01 at the engineer's request; only layers remain."""
    OBJ = {"type": "sphere", "center": [0, 0.40, 0], "radius": 0.01}

    def test_the_manifest_refuses_an_object(self):
        r = report({**RUN, "object": self.OBJ})
        self.assertIn("UNKNOWN_KEY", [i["code"] for i in r.errors])
        self.assertTrue(any('"object"' in i["message"] for i in r.errors))

    def test_nothing_of_the_feature_is_left_in_the_module(self):
        for name in ("tube_object", "object_foam", "object_extent", "object_volume", "object_problems", "OBJECT_KEYS"):
            self.assertFalse(hasattr(t, name), name)
        self.assertNotIn("object", t.KEYS)
        self.assertNotIn("Sphere(", t.geo_text(RUN))
        self.assertNotIn("objfoam", t.geo_text({**RUN, "layers": [{"material": "foam_light", "thickness": 0.03}]}))

    def test_the_form_ignores_object_cards_in_the_tube(self):
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "1000", "freq_step": "100"}
        cards = [{**g.DEFAULT_OBJECT, "object_kind": "sphere", "radius": "0.01"}, {**g.DEFAULT_OBJECT, "object_kind": "cylinder"}]
        p = g.preview({"environment": env, "objects": cards})
        self.assertTrue(p["report"]["ok"], p)
        self.assertEqual(len(p["manifest"]["runs"]), 1, "one tube run, whatever the object cards hold")
        self.assertNotIn("object", p["manifest"]["runs"][0])

    def test_a_manifest_with_an_object_is_not_shown_by_the_form(self):
        m = {"runs": [{**RUN, "object": self.OBJ}]}
        r = g.form_from_manifest(m)
        self.assertFalse(r["representable"])
        self.assertTrue(any('"object"' in n for n in r["unsupported"]))
        self.assertEqual(len(r["objects"]), 1)
        self.assertNotIn("tube_axis", g.DEFAULT_FORM)

    def test_layers_still_work_with_foam_and_plate(self):
        run = {**RUN, "layers": [PLATE, CAVITY, {"material": "foam_light", "thickness": 0.03}]}
        self.assertEqual(report(run).errors, [], report(run).issues)
        self.assertEqual([x["region"] for x in t.foam_regions(run)], ["foam1", "foam3"])
        self.assertTrue(t.per_frequency(run))
        self.assertFalse(t.per_frequency(RUN))


if __name__ == "__main__":
    unittest.main(verbosity=1)
