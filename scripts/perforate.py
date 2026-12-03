#!/usr/bin/env python3
"""Acoustic model of a thin perforated plate (circular holes) with viscous loss. Standard library only. Time convention e^{+j w t}.

What it gives: the specific transfer impedance Z_p (Pa s / m, pressure difference across the plate divided by the velocity
in the air just outside the plate) of a plate of thickness t with circular holes of diameter d and perforation ratio sigma (hole
area / plate area), at frequency f.

    Z_p = ( Z_hole + Z_end ) / sigma

  * Z_hole: the viscous flow in one hole (Crandall / Rayleigh, an exact solution for a circular tube with rigid walls):
        Z_hole = j w rho0 t / [ 1 - 2 J1(z) / ( z J0(z) ) ],   z = s e^{-j pi/4},   s = a sqrt(w rho0 / eta),  a = d / 2.
    Limits (both are tests): at low frequency Z_hole -> 8 eta t / a^2 (Poiseuille flow), at high frequency -> j w rho0 t (the
    mass of the air in the hole).
  * Z_end: end corrections for the air that moves in and out of the hole openings,
        j w rho0 * 0.85 d * psi(sqrt(sigma))   (mass; 0.85 d for both ends of the plate, psi the Fok factor for the interaction of
                                                 neighbouring holes)
        + END_RESISTANCE_FACTOR * Rs            (viscous resistance of the flow over the plate faces; Rs = sqrt(w rho0 eta / 2))
    The sources do not agree on the resistive end correction (the factor is 1, sqrt(2) or 2 times Rs in the papers read for this
    project), and the coefficients of Maa's simplified formula could not be confirmed from the pages that could be read. The
    default is 2 Rs (Ingard); `sensitivity` shows how much the choice moves a result.

What it leaves out (so it is a model of a rigid plate with an infinite array of identical holes, no more): vibration of the plate,
heat conduction at the hole walls (small for short holes), nonlinearity at high sound level, a discharge coefficient, holes that
are not circular or not evenly spread, and the plate's own diameter (a plate of the tube's cross-section is assumed).
Valid when the hole is small against the wavelength and the plate thin against the wavelength.

References (the project could read only some pages; see the README for what was and was not confirmed): Crandall, Theory of Vibrating
Systems and Sound (1926) for the hole; Ingard (1953) and Fok / Melling (1973) for the end corrections; Maa (1998) for the
micro-perforated panel built from them. Cobo, Acoustics 3 (2021) 665 reproduces them (Eq. 5 to 14).
"""
import cmath
import math

AIR_VISCOSITY = 1.81e-5          # Pa s at about 20 C (dynamic viscosity of air)
END_RESISTANCE_FACTOR = 2.0      # times Rs; 1, sqrt(2) and 2 all appear in the literature
MASS_END_CORRECTION = 0.85       # times the hole diameter, both ends together
HOLE_DIAMETER_RANGE_M = (0.0001, 0.003)
PERFORATION_RANGE = (0.002, 0.30)


def bessel_j0(z):
    """J0 of a complex argument by its power series (adequate for |z| up to about 12)."""
    q = (z * z) / 4
    term, total, k = 1 + 0j, 1 + 0j, 0
    while True:
        k += 1
        term *= -q / (k * k)
        total += term
        if abs(term) < 1e-17 * abs(total) and k > 3:
            return total


def bessel_j1(z):
    """J1 of a complex argument by its power series."""
    q = (z * z) / 4
    term = 0.5 * z
    total, k = term, 0
    while True:
        k += 1
        term *= -q / (k * (k + 1))
        total += term
        if abs(term) < 1e-17 * abs(total) and k > 3:
            return total


def bessel_ratio_j1_j0(z):
    """J1(z) / J0(z) for a complex z by backward recurrence of the ratios r_n = J_{n+1} / J_n = 1 / (2 (n + 1) / z - r_{n+1}).
    The recurrence is stable in this direction for any |z| (the power series above loses digits when |z| is large)."""
    n_top = int(abs(z)) + 60
    r = 0j
    for n in range(n_top, -1, -1):
        r = 1 / (2 * (n + 1) / z - r)
    return r


def reduced_frequency(f, d, rho0, eta=AIR_VISCOSITY):
    """s = a sqrt(w rho0 / eta): the hole radius against the thickness of the viscous boundary layer."""
    return (d / 2) * math.sqrt(2 * math.pi * f * rho0 / eta)


def hole_impedance(f, t, d, rho0, eta=AIR_VISCOSITY):
    """Specific impedance of the air in one hole (Pa s / m, based on the mean velocity in the hole)."""
    w = 2 * math.pi * f
    z = reduced_frequency(f, d, rho0, eta) * cmath.exp(-1j * math.pi / 4)
    return 1j * w * rho0 * t / (1 - 2 * bessel_ratio_j1_j0(z) / z)


def fok(eps):
    """Fok's factor for the interaction of neighbouring holes in the mass end correction, eps = sqrt(perforation ratio)."""
    return (1 - 1.4092 * eps + 0.33818 * eps ** 3 + 0.06793 * eps ** 5 - 0.02287 * eps ** 6
            + 0.03015 * eps ** 7 - 0.01641 * eps ** 8)


def plate_impedance(f, t, d, sigma, rho0, eta=AIR_VISCOSITY, end_resistance_factor=END_RESISTANCE_FACTOR):
    """Specific transfer impedance of the perforated plate (Pa s / m); see the module note."""
    w = 2 * math.pi * f
    rs = math.sqrt(w * rho0 * eta / 2)
    z_end = 1j * w * rho0 * MASS_END_CORRECTION * d * fok(math.sqrt(sigma)) + end_resistance_factor * rs
    return (hole_impedance(f, t, d, rho0, eta) + z_end) / sigma


def equivalent_fluid(f, t, d, sigma, thickness, rho0, K0, eta=AIR_VISCOSITY, end_resistance_factor=END_RESISTANCE_FACTOR):
    """The plate as a layer of an equivalent fluid of the given model thickness, for a finite-element region.
    The layer has the plate's transfer impedance when its wave number times its thickness is small:
        Z_p = j w rho_eff * thickness,
    and the compliance of the air in the holes (volume fraction sigma, length t) when
        K_eff = K0 * thickness / (sigma * t).
    Returns (rho_eff, K_eff). The error of this stand-in is `layer_error`."""
    zp = plate_impedance(f, t, d, sigma, rho0, eta, end_resistance_factor)
    return zp / (1j * 2 * math.pi * f * thickness), complex(K0 * thickness / (sigma * t))


def layer_error(f, t, d, sigma, thickness, rho0, K0, eta=AIR_VISCOSITY):
    """Relative difference between the input impedance of the equivalent-fluid layer on a rigid end behind a 50 mm air
    cavity and the ideal series model Z_p + (-j rho0 c0 cot(k0 D)): the model error of replacing the plate by a layer."""
    c0 = math.sqrt(K0 / rho0)
    k0 = 2 * math.pi * f / c0
    D = 0.05
    cav = -1j * rho0 * c0 / math.tan(k0 * D)
    ideal = plate_impedance(f, t, d, sigma, rho0, eta) + cav
    rho, K = equivalent_fluid(f, t, d, sigma, thickness, rho0, K0, eta)
    zc, k = cmath.sqrt(rho * K), 2 * math.pi * f * cmath.sqrt(rho / K)
    z_load = cav
    z_in = zc * (z_load * cmath.cos(k * thickness) + 1j * zc * cmath.sin(k * thickness)) / (
        1j * z_load * cmath.sin(k * thickness) + zc * cmath.cos(k * thickness))
    return abs(z_in - ideal) / abs(ideal)


def absorption_on_cavity(f, t, d, sigma, depth, rho0, c0, **kw):
    """Normal-incidence absorption of the plate with an air cavity of the given depth behind it (rigid back): the ideal series
    model. Used to look at the model (peak position, sensitivity), not by the finite-element runs."""
    zp = plate_impedance(f, t, d, sigma, rho0, **kw)
    k0 = 2 * math.pi * f / c0
    z = zp - 1j * rho0 * c0 / math.tan(k0 * depth)
    r = (z - rho0 * c0) / (z + rho0 * c0)
    return 1 - abs(r) ** 2


def sensitivity(f, t, d, sigma, depth, rho0, c0):
    """Absorption with the resistive end correction at 1, sqrt(2) and 2 times Rs: how much the uncertain constant matters."""
    return {name: absorption_on_cavity(f, t, d, sigma, depth, rho0, c0, end_resistance_factor=v)
            for name, v in (("1 Rs", 1.0), ("sqrt2 Rs", math.sqrt(2)), ("2 Rs", 2.0))}
