#!/usr/bin/env python3
"""Plot pressure magnitude along the axis of the foam-slab runs as an SVG. Standard library only.

Usage: python3 -I scripts/plot_slabs.py out.svg run_name[=label] [run_name[=label] ...]
(use series/run_name for a run that is inside a series folder)
Reads runs/[<series>/]<run>/results_gmsh/<run>_result.msh (finite-element result written by cfstool) and draws
|p| = sqrt(Re^2 + Im^2) at every node against x. Only meaningful for the 1D foam-slab runs. The foam layer is
shaded from 0 to the value given with --foam-end X (it is not read from the run).
"""
import math, sys
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
sys.path.insert(0, str(CODE))
import run_box  # noqa: E402

COLORS = ["#1b9e77", "#7570b3", "#d95f02", "#666666"]   # colour-blind-safe set, plus grey


def axis_profile(run, series=None):
    """|p| against x for every node. The slab problem is 1D (plane wave in a narrow tube), so pressure is
    uniform across each cross-section and all nodes lie on one curve; sorting by x gives the profile."""
    f = HERE / "runs" / (series or "") / run / "results_gmsh" / f"{run}_result.msh"
    nodes, _, _ = run_box.read_msh2(f)
    re_p, _ = run_box.read_nodedata(f, "real")
    im_p, _ = run_box.read_nodedata(f, "imag")
    return sorted((nodes[n][0], math.hypot(re_p[n], im_p[n])) for n in nodes)


def main(argv):
    foam_end = None
    args = []
    i = 0
    while i < len(argv):
        if argv[i] == "--foam-end":
            foam_end = float(argv[i + 1])
            i += 2
        else:
            args.append(argv[i])
            i += 1
    if len(args) < 2:
        print(__doc__)
        return 2
    out, runs = Path(args[0]), args[1:]
    series = []
    for k, spec in enumerate(runs):
        name, _, label = spec.partition("=")
        grp, _, run_name = name.rpartition("/")        # "series/run" for a run inside a series folder
        series.append((label or name, axis_profile(run_name, grp or None), COLORS[k % len(COLORS)]))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_svg(series, foam_end))
    print(f"wrote {out}")
    for label, pts, _ in series:
        print(label, "points:", len(pts), "max |p| = %.3f at x = %.3f" % max(((p[1], p[0]) for p in pts)))
    return 0


def render_svg(series, foam_end=None):
    """series: list of (label, [(x, |p|), ...], colour). foam_end: shade the foam layer from 0 to this x (m).
    Returns the SVG text. Used by the command line above and by the GUI."""
    W, H, ml, mr, mt, mb = 760, 440, 70, 20, 40, 60
    xmax = max(p[0] for _, pts, _ in series for p in pts)
    ymax = max(p[1] for _, pts, _ in series for p in pts) * 1.08

    def X(x):
        return ml + (W - ml - mr) * x / xmax

    def Y(y):
        return H - mb - (H - mt - mb) * y / ymax

    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         'font-family="Helvetica, Arial, sans-serif" font-size="12">',
         '<title>Pressure magnitude along the tube with a foam layer</title>',
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>']
    if foam_end:
        s.append(f'<rect x="{X(0):.1f}" y="{Y(ymax):.1f}" width="{X(foam_end) - X(0):.1f}" '
                 f'height="{Y(0) - Y(ymax):.1f}" fill="#f1e6c8"/>')
        s.append(f'<text x="{(X(0) + X(foam_end)) / 2:.1f}" y="{Y(ymax) + 16:.1f}" text-anchor="middle" '
                 'fill="#7a6a3a">foam layer</text>')
    for t in range(0, int(ymax * 5) + 1):
        v = t / 5
        if v > ymax:
            break
        s.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#dddddd"/>')
        s.append(f'<text x="{ml - 8}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="#444">{v:.1f}</text>')
    for v in (0, 0.2, 0.4, 0.6, 0.8, 1.0):
        if v <= xmax + 1e-9:
            s.append(f'<text x="{X(v):.1f}" y="{H - mb + 18}" text-anchor="middle" fill="#444">{v:.1f}</text>')
    s.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" stroke="#444"/>')
    s.append(f'<line x1="{ml}" x2="{ml}" y1="{Y(0):.1f}" y2="{Y(ymax):.1f}" stroke="#444"/>')
    for label, pts, col in series:
        d = " ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in pts)
        s.append(f'<polyline points="{d}" fill="none" stroke="{col}" stroke-width="2.2"/>')
    s.append(f'<text x="{(ml + W - mr) / 2:.0f}" y="{H - 14}" text-anchor="middle" fill="#222">'
             'position along the tube, x (m)  [rigid end at 0, 1 Pa source at 1 m]</text>')
    s.append(f'<text transform="translate(18,{(mt + H - mb) / 2:.0f}) rotate(-90)" text-anchor="middle" '
             'fill="#222">pressure magnitude |p| (Pa)</text>')
    for k, (label, pts, col) in enumerate(series):
        y0 = mt + 4 + 18 * k
        s.append(f'<line x1="{W - 230}" x2="{W - 205}" y1="{y0}" y2="{y0}" stroke="{col}" stroke-width="2.5"/>')
        s.append(f'<text x="{W - 198}" y="{y0 + 4}" fill="#222">{label}</text>')
    s.append("</svg>")
    return "\n".join(s)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
