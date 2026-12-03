#!/usr/bin/env python3
"""Normal-incidence sound absorption coefficient of a foam layer on a rigid end, from a finite-element result.
Standard library only. Time convention e^{+j w t}.

The method is the two-microphone transfer-function method (as in ISO 10534-2): the complex pressures at two points on the
axis, in the air in front of the sample, are split into a wave travelling towards the sample and one travelling away
from it. Their ratio at the sample face is the reflection coefficient r, and the absorption coefficient is

    alpha = 1 - |r|^2 .

It holds only for a plane wave: below the first cross-mode (cut-on) frequency of the tube, with a source that is uniform
across the end face. It does not care about the reflection of the source end, because both waves are fitted together.

Two points go with it:
  * spacing s between the points: s / wavelength should be about 0.05 to 0.45. Smaller makes the result sensitive to small
    errors (the more so the smaller it is); near 0.5 the method breaks down. Points are placed automatically, with a spacing
    of a quarter wavelength where the tube is long enough, and shorter (less accurate) where it is not.
  * for a foam layer of thickness t on a rigid end, the exact value is also known from the layer's surface impedance
    Zs = -j Zc cot(kc t), r = (Zs - Z0) / (Zs + Z0). `layer_absorption` computes it from the Delany-Bazley properties, so
    every run can be checked against it. It uses the same foam formula as the solver, so it checks the finite-element result,
    not the formula against a real foam.
"""
import cmath
import math

LOW_RATIO, HIGH_RATIO = 0.05, 0.45        # acceptable range of spacing / wavelength
NEAR_FRACTION = 0.15                      # nearer point: this fraction of the air length in front of the layer
SPACING_WAVELENGTHS = 0.25                # automatic spacing, in wavelengths ...
SPACING_MAX_FRACTION = 0.7                # ... but at most this fraction of the air length


def cuton_hz(run, c):
    """First cross-mode frequency of a rectangular tube; the method needs frequencies below it."""
    return c / (2.0 * max(run["box"]["W"], run["box"]["H"]))


def mic_positions(run, c):
    """(x1, x2, spacing, spacing / wavelength): two points on the axis in the air in front of the layer, x1 nearer to it.
    Automatic unless run["absorption"] gives "near" (m from the layer face) and/or "spacing" (m)."""
    L, t = run["box"]["L"], run["foam_slab"]["thickness"]
    air = L - t
    wl = c / run["frequency_hz"]
    cfg = run.get("absorption") if isinstance(run.get("absorption"), dict) else {}
    near = cfg.get("near")
    s = cfg.get("spacing")
    x1 = t + (NEAR_FRACTION * air if near is None else near)
    if s is None:
        s = min(SPACING_WAVELENGTHS * wl, SPACING_MAX_FRACTION * air)
    return x1, x1 + s, s, s / wl


def reflection_coefficient(p1, p2, x1, x2, k, xs):
    """Reflection coefficient at x = xs from the complex pressures p1, p2 at x1 != x2 (wave number k, e^{+jwt}):
    p(x) = I e^{+jkx} (towards the sample, at smaller x) + R e^{-jkx} (away from it); r = R e^{-jk xs} / (I e^{+jk xs})."""
    a11, a12 = cmath.exp(1j * k * x1), cmath.exp(-1j * k * x1)
    a21, a22 = cmath.exp(1j * k * x2), cmath.exp(-1j * k * x2)
    det = a11 * a22 - a12 * a21
    inc = (p1 * a22 - a12 * p2) / det
    ref = (a11 * p2 - a21 * p1) / det
    return (ref * cmath.exp(-1j * k * xs)) / (inc * cmath.exp(1j * k * xs))


def absorption_from_pressures(p1, p2, x1, x2, k, xs):
    """(alpha, |r|) from the two complex pressures."""
    r = reflection_coefficient(p1, p2, x1, x2, k, xs)
    return 1.0 - abs(r) ** 2, abs(r)


def layer_absorption(f, thickness, sigma, rho0, c0):
    """Exact absorption coefficient of a Delany-Bazley layer of the given thickness on a rigid end (see the module note)."""
    import run_box                                       # the foam formula lives there; imported here to avoid a cycle
    pr = run_box.db_properties(sigma, f, rho0, c0)
    zs = -1j * pr["Zc"] / cmath.tan(pr["k"] * thickness)
    z0 = rho0 * c0
    r = (zs - z0) / (zs + z0)
    return 1.0 - abs(r) ** 2


def stack_absorption(f, layers, rho0, c0):
    """Exact absorption coefficient of a stack of layers on a rigid end, normal incidence, e^{+j w t}.
    layers: front (nearest the microphones) to back (rigid end), each {"thickness", "sigma"} for a Delany-Bazley foam,
    {"thickness", "sigma": None} for air, or {"thickness", "rho_eff", "K_eff"} for an equivalent fluid given directly. Each layer is an equivalent fluid with characteristic impedance Zc and wave number k;
    the input impedance of a layer of thickness t on a load Z_L is
        Zin = Zc (Z_L cos kt + j Zc sin kt) / (j Z_L sin kt + Zc cos kt),
    started from the rigid end (Z_L infinite) at the back and carried forward layer by layer. For one foam layer this
    is -j Zc cot(kc t), as in layer_absorption."""
    import run_box
    z = None                                              # None: rigid end (infinite impedance)
    for lay in reversed(layers):
        t = lay["thickness"]
        if "rho_eff" in lay:                                  # an equivalent fluid given directly (for example a perforated plate)
            rho, K = complex(lay["rho_eff"]), complex(lay["K_eff"])
            zc, k = cmath.sqrt(rho * K), 2 * math.pi * f * cmath.sqrt(rho / K)
        elif lay.get("sigma") is None:
            zc, k = complex(rho0 * c0), 2 * math.pi * f / c0
        else:
            pr = run_box.db_properties(lay["sigma"], f, rho0, c0)
            zc, k = pr["Zc"], pr["k"]
        if z is None:
            z = -1j * zc / cmath.tan(k * t)
        else:
            z = zc * (z * cmath.cos(k * t) + 1j * zc * cmath.sin(k * t)) / (1j * z * cmath.sin(k * t) + zc * cmath.cos(k * t))
    z0 = rho0 * c0
    r = (z - z0) / (z + z0)
    return 1.0 - abs(r) ** 2


def node_near(nodes, x, y, z):
    """Id of the node nearest to the point."""
    return min(nodes, key=lambda n: math.dist(nodes[n], (x, y, z)))


def from_result(run, nodes, re_p, im_p, c):
    """Absorption from a finished run's nodal pressures (the real and imaginary parts by node id).
    Returns a dict of fields for the summary row, or {"absorption_note": why not}. Never raises."""
    try:
        f = run["frequency_hz"]
        cut = cuton_hz(run, c)
        if f >= cut:
            return {"absorption_note": f"not computed: {f:g} Hz is at or above the cut-on frequency {cut:.0f} Hz, where the "
                                       "wave is no longer a plane wave"}
        x1, x2, s, ratio = mic_positions(run, c)
        y, z = run["box"]["W"] / 2, run["box"]["H"] / 2
        n1, n2 = node_near(nodes, x1, y, z), node_near(nodes, x2, y, z)
        if n1 == n2:
            return {"absorption_note": "not computed: the two points fall on the same mesh node"}
        k = 2 * math.pi * f / c
        xa, xb = nodes[n1][0], nodes[n2][0]                         # the nodes' own positions along the axis
        p1, p2 = complex(re_p[n1], im_p[n1]), complex(re_p[n2], im_p[n2])
        alpha, r = absorption_from_pressures(p1, p2, xa, xb, k, run["foam_slab"]["thickness"])
        out = {"absorption_coefficient": round(alpha, 5), "reflection_magnitude": round(r, 5),
               "absorption_mic_x1_m": round(xa, 5), "absorption_mic_x2_m": round(xb, 5),
               "absorption_spacing_over_wavelength": round(ratio, 4)}
        notes = []
        if ratio < LOW_RATIO:
            notes.append(f"points are close together for this frequency (spacing/wavelength {ratio:.3f}, below {LOW_RATIO}): "
                         "the value is sensitive to small errors; a longer tube allows wider spacing")
        elif ratio > HIGH_RATIO:
            notes.append(f"spacing/wavelength {ratio:.2f} is above {HIGH_RATIO}: the method is unreliable near 0.5")
        if notes:
            out["absorption_note"] = "; ".join(notes)
        return out
    except Exception as e:  # the absorption is an extra; it never fails a run
        return {"absorption_note": f"not computed ({type(e).__name__}: {e})"}


def exact_from_props(run, props, rho0, c0):
    """The exact absorption coefficient of this run's foam layer on the rigid end, from the layer's equivalent-fluid properties
    ({"rho_c", "K_c"}), or None. Used for a layer given by tables; for a Delany-Bazley foam exact_for_run gives the same number."""
    try:
        return stack_absorption(run["frequency_hz"], [{"thickness": run["foam_slab"]["thickness"], "rho_eff": props["rho_c"], "K_eff": props["K_c"]}], rho0, c0)
    except Exception:
        return None


def exact_for_run(run, c, rho0, sigma):
    """The exact absorption coefficient for this run's layer and frequency (Delany-Bazley), or None."""
    try:
        return layer_absorption(run["frequency_hz"], run["foam_slab"]["thickness"], sigma, rho0, c)
    except Exception:
        return None
