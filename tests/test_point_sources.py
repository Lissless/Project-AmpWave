"""Tests for the point-source parts of run_box.py that need no solver: source terms, geometry lines, and the exact
closed-box (modal sum) solution. Run: python3 -I tests/test_point_sources.py"""
import copy
import math
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import run_box  # noqa: E402

RUN = {
    "name": "t", "units": "m", "box": {"L": 1.0, "W": 0.5, "H": 0.5}, "frequency_hz": 120, "series": "x",
    "air": {"density": 1.204, "bulk_modulus": 141855.0}, "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3},
    "sources": [{"type": "point", "position": [0.3, 0.2, 0.15], "pressure_at_1m_pa": 2.0, "phase_deg": 30}],
}


def with_sources(*srcs):
    r = copy.deepcopy(RUN)
    r["sources"] = [{"type": "point", "position": list(pos), "pressure_at_1m_pa": p, "phase_deg": ph} for pos, p, ph in srcs]
    return r


class Terms(unittest.TestCase):
    def test_no_sources_means_the_end_face_source(self):
        r = copy.deepcopy(RUN)
        r.pop("sources")
        r["source_pa"] = 1.5
        self.assertIsNone(run_box.point_sources(r))
        self.assertIn('<pressure name="source" value="1.5">', run_box.loads_xml(r))

    def test_source_value_is_4_pi_p1_and_phase_is_90_plus_the_source_phase(self):
        x = run_box.loads_xml(RUN)
        self.assertIn('name="src1"', x)
        self.assertIn(f'value="{4 * math.pi * 2.0:.9g}"', x)
        self.assertIn('phase="120"', x)
        self.assertNotIn("<pressure", x)

    def test_one_term_per_source_with_numbered_names(self):
        x = run_box.loads_xml(with_sources(((0.2, 0.2, 0.2), 1, 0), ((0.7, 0.3, 0.3), 3, -90)))
        self.assertEqual(x.count("<rhsValues"), 2)
        self.assertIn('name="src2"', x)
        self.assertIn('phase="0"', x)           # 90 + (-90)

    def test_geometry_embeds_each_point_in_the_air(self):
        for r, air in ((RUN, "1"), (dict(RUN, object={"type": "sphere", "center": [0.5, 0.25, 0.25], "radius": 0.1,
                                                      "material": "rigid"}), "vol[0]"),
                       (dict(RUN, object={"type": "sphere", "center": [0.5, 0.25, 0.25], "radius": 0.1,
                                          "material": "foam_light"}), "air[0]"),
                       (dict(RUN, foam_slab={"thickness": 0.1, "material": "foam_light"}), "air[0]")):
            self.assertEqual(run_box._air_expr(r), air)
            geo, _ = run_box.build_geo(r, 0.03, 0.02)
            self.assertIn("Point(sp1) = {0.3, 0.2, 0.15};", geo)
            self.assertIn(f"Point{{sp1}} In Volume{{{air}}};", geo)
            self.assertIn('Physical Point("src1", 20) = {sp1};', geo)
            self.assertNotIn("Synchronize", geo)     # a syntax error in this Gmsh version

    def test_plane_wave_geometry_is_unchanged(self):
        r = copy.deepcopy(RUN)
        r.pop("sources")
        r["source_pa"] = 1
        self.assertNotIn("Physical Point", run_box.build_geo(r, 0.03)[0])


class Modal(unittest.TestCase):
    A, B = (0.3, 0.2, 0.15), (0.75, 0.35, 0.3)

    def test_reciprocity(self):
        # pressure at B from a source at A equals pressure at A from the same source at B
        ab = run_box.modal_pressure(with_sources((self.A, 1, 0)), self.B, 20)
        ba = run_box.modal_pressure(with_sources((self.B, 1, 0)), self.A, 20)
        self.assertAlmostEqual(abs(ab - ba) / abs(ab), 0, places=9)

    def test_superposition(self):
        pt = (0.5, 0.4, 0.1)
        both = run_box.modal_pressure(with_sources((self.A, 2, 30), (self.B, 1, 0)), pt, 20)
        one = run_box.modal_pressure(with_sources((self.A, 2, 30)), pt, 20)
        two = run_box.modal_pressure(with_sources((self.B, 1, 0)), pt, 20)
        self.assertAlmostEqual(abs(both - (one + two)), 0, places=9)

    def test_strength_scales_linearly_and_phase_rotates(self):
        pt = (0.5, 0.4, 0.1)
        base = run_box.modal_pressure(with_sources((self.A, 1, 0)), pt, 20)
        self.assertAlmostEqual(abs(run_box.modal_pressure(with_sources((self.A, 3, 0)), pt, 20) - 3 * base), 0, places=9)
        rot = run_box.modal_pressure(with_sources((self.A, 1, 90)), pt, 20)
        self.assertAlmostEqual(abs(rot - 1j * base), 0, places=9)

    def test_hard_walls_make_the_normal_gradient_zero(self):
        # rigid walls: pressure just inside a wall equals pressure at the wall (cosine modes)
        r = with_sources((self.A, 1, 0))
        a = run_box.modal_pressure(r, (0.0, 0.3, 0.2), 20)
        b = run_box.modal_pressure(r, (1e-4, 0.3, 0.2), 20)
        self.assertLess(abs(a - b) / abs(a), 1e-4)

    def test_low_frequency_limit_is_the_compression_of_a_closed_volume(self):
        # Very low frequency: the box just compresses. Injecting volume velocity Q into a closed volume V gives a
        # uniform pressure rho c^2 Q / (omega V). With Q = 4 pi p1 / (omega rho) (p1 = free-field pressure at 1 m)
        # that is 4 pi p1 c^2 / (omega^2 V), independent of the source position. This ties p1 to physics.
        r = copy.deepcopy(RUN)
        r["frequency_hz"] = 1.0
        r["sources"][0].update(pressure_at_1m_pa=1.0, phase_deg=0)
        c = math.sqrt(141855.0 / 1.204)
        w = 2 * math.pi * 1.0
        V = 1.0 * 0.5 * 0.5
        expected = 4 * math.pi * 1.0 * c * c / (w * w * V)
        for pt in ((0.9, 0.4, 0.4), (0.1, 0.1, 0.45), (0.6, 0.3, 0.05)):
            p = run_box.modal_pressure(r, pt, 20)
            self.assertAlmostEqual(abs(p) / expected, 1.0, delta=0.01, msg=str(pt))

    def test_a_mode_exactly_at_the_frequency_does_not_divide_by_zero(self):
        c = math.sqrt(141855.0 / 1.204)
        r = copy.deepcopy(RUN)
        r["frequency_hz"] = c / 2 / 1.0           # the (1,0,0) mode of the 1 m box
        p = run_box.modal_pressure(r, (0.6, 0.3, 0.3), 10)
        self.assertTrue(math.isfinite(abs(p)))


class Resonances(unittest.TestCase):
    def test_prerun_flags_a_box_mode_for_point_sources(self):
        c = math.sqrt(141855.0 / 1.204)
        r = copy.deepcopy(RUN)
        r["frequency_hz"] = round(c / 2 * math.sqrt(1 + 4), 1)     # the (1,1,0) mode, not an end-to-end mode
        flags, info = run_box.prerun_checks(r, c)
        self.assertTrue(any(f.startswith("NEAR_RESONANCE") for f in flags), flags)
        self.assertIsNone(info["cuton_hz"])


if __name__ == "__main__":
    unittest.main()
