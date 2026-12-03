"""Tests for perforate.py (the perforated-plate model). Run: python3 -I tests/test_perforate.py"""
import cmath
import math
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import perforate as p  # noqa: E402

RHO0, K0 = 1.204, 141855.0
C0 = math.sqrt(K0 / RHO0)
ETA = p.AIR_VISCOSITY


class Bessel(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(p.bessel_j0(1).real, 0.7651976865579666, places=14)
        self.assertAlmostEqual(p.bessel_j1(1).real, 0.4400505857449335, places=14)
        self.assertAlmostEqual(p.bessel_j0(2.5).real, -0.0483837764681979, places=14)
        self.assertAlmostEqual(p.bessel_j1(2.5).real, 0.4970941024642741, places=14)
        self.assertAlmostEqual(p.bessel_j0(1j).real, 1.2660658777520082, places=14)       # J0(ix) = I0(x)

    def test_complex_arguments_satisfy_the_differential_equation(self):
        z, h = 1.3 - 0.9j, 1e-4
        d1 = (p.bessel_j0(z + h) - p.bessel_j0(z - h)) / (2 * h)
        d2 = (p.bessel_j0(z + h) - 2 * p.bessel_j0(z) + p.bessel_j0(z - h)) / h ** 2
        self.assertLess(abs(d2 + d1 / z + p.bessel_j0(z)), 1e-6)                          # J0'' + J0'/z + J0 = 0
        self.assertLess(abs(d1 + p.bessel_j1(z)), 1e-7)                                   # J0' = -J1

    def test_the_stable_ratio_agrees_with_the_series_and_works_for_large_arguments(self):
        for z in (0.5 - 0.5j, 1.3 - 0.9j, 7 - 7j):
            self.assertLess(abs(p.bessel_ratio_j1_j0(z) - p.bessel_j1(z) / p.bessel_j0(z)), 1e-13)
        big = p.bessel_ratio_j1_j0(40 - 40j)
        self.assertLess(abs(big - (-1j)), 0.02, "J1/J0 tends to -j in the lower half plane")


class Hole(unittest.TestCase):
    def test_low_frequency_is_poiseuille_flow(self):
        t, d = 0.001, 0.0004
        z = p.hole_impedance(1.0, t, d, RHO0)
        self.assertAlmostEqual(z.real, 8 * ETA * t / (d / 2) ** 2, delta=1e-3 * z.real)
        self.assertLess(abs(z.imag), 0.01 * z.real)

    def test_high_frequency_is_the_mass_of_the_air(self):
        t = 0.001
        for d, f in ((0.0006, 3000), (0.003, 3000), (0.003, 20000)):
            z = p.hole_impedance(f, t, d, RHO0)
            mass = 1j * 2 * math.pi * f * RHO0 * t
            self.assertLess(abs(z / mass - 1), 0.25 if d == 0.0006 else 0.1, (d, f, z / mass))
        z1 = p.hole_impedance(3000, t, 0.0006, RHO0) / (1j * 2 * math.pi * 3000 * RHO0 * t)
        z2 = p.hole_impedance(3000, t, 0.003, RHO0) / (1j * 2 * math.pi * 3000 * RHO0 * t)
        self.assertLess(abs(z2 - 1), abs(z1 - 1), "the wider the hole, the closer to pure mass")

    def test_resistance_is_positive_and_grows_with_thickness(self):
        a = p.hole_impedance(1000, 0.0005, 0.0004, RHO0)
        b = p.hole_impedance(1000, 0.001, 0.0004, RHO0)
        self.assertGreater(a.real, 0)
        self.assertAlmostEqual(b / a, 2.0, places=9)          # the hole impedance is proportional to the length

    def test_the_sign_convention_gives_a_loss(self):
        self.assertGreater(p.plate_impedance(2000, 0.0005, 0.0004, 0.01, RHO0).real, 0)
        self.assertGreater(p.plate_impedance(2000, 0.0005, 0.0004, 0.01, RHO0).imag, 0, "a mass (e^{+jwt})")


class Plate(unittest.TestCase):
    def test_perforation_divides_the_impedance(self):
        a = p.plate_impedance(1500, 0.0005, 0.0004, 0.01, RHO0)
        b = p.plate_impedance(1500, 0.0005, 0.0004, 0.02, RHO0)
        self.assertGreater(abs(a), 1.7 * abs(b))               # about half (the end corrections change a little)

    def test_fok_factor(self):
        self.assertAlmostEqual(p.fok(0.0), 1.0)
        self.assertLess(p.fok(0.3), p.fok(0.1))

    def test_a_typical_panel_has_resistance_of_order_one_rho_c(self):
        z = p.plate_impedance(1000, 0.0005, 0.0004, 0.01, RHO0) / (RHO0 * C0)
        self.assertTrue(0.2 < z.real < 3 and z.imag > 0, z)

    def test_absorption_stays_between_0_and_1_and_peaks(self):
        a = [p.absorption_on_cavity(f, 0.0005, 0.0004, 0.01, 0.05, RHO0, C0) for f in range(200, 5001, 100)]
        self.assertTrue(all(-1e-9 <= x <= 1 + 1e-9 for x in a))
        self.assertGreater(max(a), 0.5)

    def test_the_end_resistance_constant_matters_little_at_a_typical_peak(self):
        s = p.sensitivity(1200, 0.0005, 0.0004, 0.01, 0.05, RHO0, C0)
        self.assertLess(max(s.values()) - min(s.values()), 0.06)
        self.assertEqual(sorted(s), ["1 Rs", "2 Rs", "sqrt2 Rs"])


class EquivalentFluid(unittest.TestCase):
    def test_the_stand_in_layer_reproduces_the_plate(self):
        for t, d, sg in ((0.0005, 0.0004, 0.01), (0.001, 0.0005, 0.02), (0.0005, 0.0003, 0.005)):
            for f in (500, 1000, 2000, 3000, 4000, 4800):
                self.assertLess(p.layer_error(f, t, d, sg, max(t, 0.001), RHO0, K0), 0.01, (t, d, sg, f))

    def test_density_has_the_loss_sign_of_a_foam(self):
        rho, K = p.equivalent_fluid(1500, 0.0005, 0.0004, 0.01, 0.001, RHO0, K0)
        self.assertLess(rho.imag, 0)
        self.assertGreater(rho.real, 0)
        self.assertGreater(K.real, K0)                        # K0 * thickness / (sigma * t): stiffer, as only the holes are compliant
        self.assertEqual(K.imag, 0)

    def test_the_bulk_modulus_gives_the_compliance_of_the_holes(self):
        _, K = p.equivalent_fluid(1500, 0.0005, 0.0004, 0.01, 0.001, RHO0, K0)
        self.assertAlmostEqual(0.001 / K.real, 0.01 * 0.0005 / K0, places=15)


if __name__ == "__main__":
    unittest.main(verbosity=1)
