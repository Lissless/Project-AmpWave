"""Tests for absorption.py (absorption coefficient of a foam layer by the two-microphone method). No solver.
Run: python3 -I tests/test_absorption.py"""
import cmath
import copy
import math
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import absorption as ab  # noqa: E402
import run_box  # noqa: E402

C0, RHO0 = math.sqrt(141855.0 / 1.204), 1.204
LIB = run_box.load_library()


def run(f=500.0, t=0.1, L=0.3, W=0.035, H=0.035, mat="foam_light", **kw):
    r = {"name": "t", "units": "m", "box": {"L": L, "W": W, "H": H}, "frequency_hz": f, "source_pa": 1.0,
         "air": {"density": RHO0, "bulk_modulus": 141855.0}, "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3},
         "foam_slab": {"thickness": t, "material": mat}, "absorption": {"method": "two_microphone"}}
    r.update(kw)
    return r


def field(inc, ref, k):
    return lambda x: inc * cmath.exp(1j * k * x) + ref * cmath.exp(-1j * k * x)


class Decomposition(unittest.TestCase):
    def test_recovers_a_known_reflection_coefficient(self):
        k = 2 * math.pi * 800 / C0
        for R in (0.0, 0.3, 0.5 * cmath.exp(1j * 1.1), -0.4j, 1.0):
            p = field(1.0 + 0.2j, R, k)
            for x1, x2 in ((0.12, 0.2), (0.15, 0.27), (0.2, 0.22)):
                r = ab.reflection_coefficient(p(x1), p(x2), x1, x2, k, 0.1)
                want = (R * cmath.exp(-1j * k * 0.1)) / ((1.0 + 0.2j) * cmath.exp(1j * k * 0.1))
                self.assertAlmostEqual(abs(r - want), 0, places=9)

    def test_rigid_wall_absorbs_nothing_and_a_pure_incident_wave_is_all_absorbed(self):
        k = 2 * math.pi * 500 / C0
        a, r = ab.absorption_from_pressures(math.cos(k * 0.15), math.cos(k * 0.25), 0.15, 0.25, k, 0.0)
        self.assertAlmostEqual(a, 0.0, places=9)
        self.assertAlmostEqual(r, 1.0, places=9)
        p = field(1.0, 0.0, k)
        a, r = ab.absorption_from_pressures(p(0.15), p(0.25), 0.15, 0.25, k, 0.1)
        self.assertAlmostEqual(a, 1.0, places=9)

    def test_a_passive_sample_has_alpha_between_0_and_1_for_any_such_field(self):
        k = 2 * math.pi * 300 / C0
        for mag in (0.0, 0.2, 0.7, 1.0):
            p = field(1.0, mag * cmath.exp(0.4j), k)
            a, _ = ab.absorption_from_pressures(p(0.1), p(0.2), 0.1, 0.2, k, 0.05)
            self.assertGreaterEqual(a, -1e-12)
            self.assertLessEqual(a, 1 + 1e-12)


class Layer(unittest.TestCase):
    def test_alpha_is_between_0_and_1_where_the_foam_formula_is_valid(self):
        n_valid = 0
        for sigma in (3000, 6000, 15000, 30000, 80000):
            for t in (0.01, 0.05, 0.1, 0.3):
                for f in (100, 300, 1000, 3000, 5000):
                    a = ab.layer_absorption(f, t, sigma, RHO0, C0)
                    if 0.01 <= RHO0 * f / sigma <= 1.0:                 # the Delany-Bazley range
                        n_valid += 1
                        self.assertGreaterEqual(a, -1e-9, (sigma, t, f))
                        self.assertLessEqual(a, 1 + 1e-9, (sigma, t, f))
                    else:                                              # outside it the formula can give a slightly negative value
                        self.assertGreater(a, -0.1, (sigma, t, f))
                        self.assertLess(a, 1 + 1e-9, (sigma, t, f))
        self.assertGreater(n_valid, 30)

    def test_a_vanishing_layer_absorbs_nothing(self):
        self.assertLess(ab.layer_absorption(500, 1e-6, 6000, RHO0, C0), 1e-3)

    def test_matches_the_known_values_of_the_exact_solution(self):
        # the exact 1D solution decomposed by the same two-microphone method (earlier check, three foams, 0.3 m layer, 150 Hz)
        for mat, want in (("foam_light", 0.8502), ("foam_medium", 0.5865), ("foam_dense", 0.4148)):
            self.assertAlmostEqual(ab.layer_absorption(150, 0.3, LIB[mat]["flow_resistivity_pa_s_m2"], RHO0, C0), want, places=4)

    def test_surface_impedance_formula_agrees_with_the_exact_slab_model_decomposition(self):
        for mat in ("foam_light", "foam_dense"):
            for f in (200.0, 700.0, 1500.0):
                r = run(f=f, mat=mat)
                props = run_box.db_properties(LIB[mat]["flow_resistivity_pa_s_m2"], f, RHO0, C0)
                model = run_box.foam_slab_model(r, C0, RHO0, props)
                x1, x2, s, ratio = ab.mic_positions(r, C0)
                a, _ = ab.absorption_from_pressures(model(x1), model(x2), x1, x2, 2 * math.pi * f / C0, 0.1)
                self.assertAlmostEqual(a, ab.exact_for_run(r, C0, RHO0, LIB[mat]["flow_resistivity_pa_s_m2"]), places=6, msg=(mat, f))


class Positions(unittest.TestCase):
    def test_points_are_in_the_air_in_front_of_the_layer(self):
        for f in (100, 300, 1000, 4000):
            r = run(f=f)
            x1, x2, s, ratio = ab.mic_positions(r, C0)
            self.assertGreater(x1, 0.1)
            self.assertLess(x2, 0.3)
            self.assertLess(x1, x2)
            self.assertAlmostEqual(s, x2 - x1)

    def test_spacing_is_a_quarter_wavelength_where_the_tube_allows(self):
        x1, x2, s, ratio = ab.mic_positions(run(f=1500), C0)
        self.assertAlmostEqual(ratio, 0.25, places=6)
        x1, x2, s, ratio = ab.mic_positions(run(f=100), C0)               # a short tube at a low frequency
        self.assertLess(ratio, ab.LOW_RATIO + 0.02)
        self.assertAlmostEqual(s, 0.7 * (0.3 - 0.1), places=9)

    def test_settings_in_the_manifest_override_the_automatic_points(self):
        r = run(f=1000, absorption={"method": "two_microphone", "near": 0.05, "spacing": 0.04})
        x1, x2, s, ratio = ab.mic_positions(r, C0)
        self.assertAlmostEqual(x1, 0.15)
        self.assertAlmostEqual(s, 0.04)

    def test_cuton_of_a_rectangular_tube(self):
        self.assertAlmostEqual(ab.cuton_hz(run(W=0.035, H=0.03), C0), C0 / 0.07)


class FromResult(unittest.TestCase):
    def synthetic(self, r, n=600):
        """Nodes along the axis (and a few off it) with the exact 1D pressure of the layer problem."""
        f = r["frequency_hz"]
        mat = r["foam_slab"]["material"]
        props = run_box.db_properties(LIB[mat]["flow_resistivity_pa_s_m2"], f, RHO0, C0)
        model = run_box.foam_slab_model(r, C0, RHO0, props)
        L = r["box"]["L"]
        nodes, re_p, im_p = {}, {}, {}
        for i in range(n + 1):
            x = L * i / n
            nodes[i] = (x, r["box"]["W"] / 2, r["box"]["H"] / 2)
            p = model(x)
            re_p[i], im_p[i] = p.real, p.imag
        return nodes, re_p, im_p

    def test_reproduces_the_exact_layer_value_from_nodal_pressures(self):
        for mat in ("foam_light", "foam_dense"):
            for f in (300.0, 900.0, 1500.0):
                r = run(f=f, mat=mat)
                nodes, re_p, im_p = self.synthetic(r)
                out = ab.from_result(r, nodes, re_p, im_p, C0)
                exact = ab.exact_for_run(r, C0, RHO0, LIB[mat]["flow_resistivity_pa_s_m2"])
                self.assertAlmostEqual(out["absorption_coefficient"], exact, delta=2e-3, msg=(mat, f))
                self.assertIn("absorption_spacing_over_wavelength", out)

    def test_above_the_cuton_nothing_is_computed(self):
        r = run(f=6000.0)
        nodes, re_p, im_p = self.synthetic(run(f=300.0))
        out = ab.from_result(r, nodes, re_p, im_p, C0)
        self.assertNotIn("absorption_coefficient", out)
        self.assertIn("cut-on", out["absorption_note"])

    def test_two_points_on_one_node_give_a_note_not_an_error(self):
        r = run(f=300.0, absorption={"method": "two_microphone", "spacing": 1e-9})
        nodes, re_p, im_p = self.synthetic(run(f=300.0), n=50)
        out = ab.from_result(r, nodes, re_p, im_p, C0)
        self.assertNotIn("absorption_coefficient", out)
        self.assertIn("same mesh node", out["absorption_note"])

    def test_a_note_for_points_too_close_for_the_wavelength(self):
        r = run(f=100.0)
        nodes, re_p, im_p = self.synthetic(r)
        out = ab.from_result(r, nodes, re_p, im_p, C0)
        self.assertIn("absorption_coefficient", out)
        self.assertIn("close together", out["absorption_note"])

    def test_bad_input_never_raises(self):
        self.assertIn("absorption_note", ab.from_result({}, {}, {}, {}, C0))
        self.assertIn("absorption_note", ab.from_result(run(), {}, {}, {}, C0))
        self.assertIsNone(ab.exact_for_run({}, C0, RHO0, 6000))


if __name__ == "__main__":
    unittest.main()
