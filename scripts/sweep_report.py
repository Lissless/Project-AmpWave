#!/usr/bin/env python3
"""Put the runs of a frequency sweep together: one CSV and one plot per object, and a comparison plot of several objects.
Standard library only.

A sweep is a set of ordinary single-frequency runs that share a `group` name (the object) and a `series`. After the runs,
`write_all(rows, root)` takes their summary rows and writes, in the series folder (runs/<series>/, or runs/ with no series):

    <group>_sweep.csv      one row per frequency: status, timings, and each probe's real, imaginary and amplitude pressure
    <group>_sweep.svg      probe pressure amplitude against frequency
and, when the runs measured the absorption coefficient of a foam layer (absorption.py):
    <group>_absorption.svg absorption coefficient against frequency (the exact layer value dashed), and the absorption
                           columns in the CSVs
and, when there are two or more objects:
    all_objects_sweep.csv  every object's rows in one file (a leading `object` column), object by object, frequency rising
    compare_<probe>.csv    one probe side by side: a row per frequency, a column per object (amplitude)
    compare_<probe>.svg    the same probe for every object, as a plot (the first few probes)
    compare_absorption.csv / .svg   the absorption coefficient of every object side by side

Used by run_box.py (command line) and gui_api.py (the GUI) after the runs finish. Nothing here changes a result.
"""
import csv
import html
import math
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
COLORS = ["#1b9e77", "#d95f02", "#7570b3", "#e7298a", "#66a61e", "#e6ab02", "#666666"]   # colour-blind-safe set plus grey
_NOT_A_PROBE = ("_imag_pa", "_empty_box_theory_pa", "_empty_box_theory_imag_pa", "_slab_model_real_pa",
                "_slab_model_imag_pa", "_lumped_model_pa")
MAX_PROBES_PLOTTED = 6
MAX_COMPARE_PLOTS = 3
MAX_COMPARE_CSVS = 12


def format_freq(f):
    """150.0 -> '150', 1250.5 -> '1250p5' (a safe piece of a run name)."""
    s = f"{float(f):.6f}".rstrip("0").rstrip(".")
    return s.replace(".", "p")


def _num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def probe_names(rows):
    """Names of the probes that have a pressure in the rows, in order of first appearance."""
    names = []
    for r in rows:
        for k in r:
            if k.startswith("probe_") and k.endswith("_pa") and not k.endswith(_NOT_A_PROBE) and _num(r[k]) is not None:
                n = k[len("probe_"):-len("_pa")]
                if n not in names:
                    names.append(n)
    return names


def group_rows(rows):
    """{(series, group): [rows sorted by frequency]} for rows that belong to a sweep (they have a group)."""
    out = {}
    for r in rows:
        g = str(r.get("group") or "")
        if not g:
            continue
        out.setdefault((str(r.get("series") or ""), g), []).append(r)
    for key in out:
        out[key].sort(key=lambda r: (_num(r.get("frequency_hz")) is None, _num(r.get("frequency_hz")) or 0.0))
    return out


def amplitude(row, probe):
    re_p, im_p = _num(row.get(f"probe_{probe}_pa")), _num(row.get(f"probe_{probe}_imag_pa"))
    if re_p is None:
        return None
    return math.hypot(re_p, im_p or 0.0)


ABSORPTION_COLUMNS = ("absorption_coefficient", "absorption_exact", "absorption_error", "absorption_note")


def has_absorption(rows):
    return any(_num(r.get("absorption_coefficient")) is not None for r in rows)


def write_csv(path, rows, probes=None, with_object=False):
    """One row per run. with_object adds a leading `object` column (for the combined file of several objects)."""
    probes = probe_names(rows) if probes is None else probes
    head = ["frequency_hz", "run", "status", "solutionIsOkay", "flags", "nodes", "mesh_time_s", "solve_time_s"]
    cols = (["object"] if with_object else []) + head
    for p in probes:
        cols += [f"{p}_real_pa", f"{p}_imag_pa", f"{p}_abs_pa"]
    absorb = has_absorption(rows)
    if absorb:
        cols += list(ABSORPTION_COLUMNS)
    with Path(path).open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            line = ([r.get("group", "")] if with_object else []) + [r.get(k, "") for k in head]
            for p in probes:
                a = amplitude(r, p)
                line += [r.get(f"probe_{p}_pa", ""), r.get(f"probe_{p}_imag_pa", ""), "" if a is None else round(a, 6)]
            if absorb:
                line += [r.get(k, "") for k in ABSORPTION_COLUMNS]
            w.writerow(line)


def write_wide_csv(path, probe, groups, absorption=False):
    """One probe's amplitude (or the absorption coefficient) side by side: a row per frequency, a column per object.
    groups: {object: [rows]}."""
    freqs = sorted({_num(r.get("frequency_hz")) for rs in groups.values() for r in rs if _num(r.get("frequency_hz")) is not None})
    names = list(groups)
    value = (lambda r: _num(r.get("absorption_coefficient"))) if absorption else (lambda r: amplitude(r, probe))
    table = {g: {_num(r.get("frequency_hz")): value(r) for r in rs} for g, rs in groups.items()}
    with Path(path).open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["frequency_hz"] + [f"{g}_{'absorption' if absorption else 'abs_pa'}" for g in names])
        for f in freqs:
            w.writerow([f] + ["" if table[g].get(f) is None else round(table[g][f], 6) for g in names])


def _nice_max(v):
    """The next round number at or above v (1, 2, 2.5, 5 or 10 times a power of ten), so the y axis has tidy labels."""
    if not v or v <= 0 or not math.isfinite(v):
        return 1.0
    mag = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * mag * (1 + 1e-9):
            return m * mag
    return 10 * mag


def render_svg(curves, title, xlabel="frequency (Hz)", ylabel="pressure amplitude |p| (Pa)", y_max=None):
    """curves: [(label, [(x, y), ...])] or [(label, points, "exact")]: a third item "exact" draws a dashed grey line without
    markers (a reference value). A line plot with markers; y starts at 0, and ends at y_max if given (else a round number
    above the data). Returns the SVG text."""
    curves = [(c[0], c[1], c[2] if len(c) > 2 else "") for c in curves]
    W, H, ml, mr, mt, mb = 760, 440, 70, 20, 44, 60
    pts = [p for _, c, _s in curves for p in c if p[0] is not None and p[1] is not None]
    if not pts:
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} 80" width="{W}" height="80">'
                f'<text x="10" y="40" font-family="Helvetica, Arial, sans-serif" font-size="13">{html.escape(title)}: '
                "no results to plot</text></svg>")
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    if x1 == x0:
        x0, x1 = x0 - 1, x1 + 1
    ymax = y_max if y_max else _nice_max(max(p[1] for p in pts) * 1.02)

    def X(x):
        return ml + (W - ml - mr) * (x - x0) / (x1 - x0)

    def Y(y):
        return H - mb - (H - mt - mb) * y / ymax

    s = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         'font-family="Helvetica, Arial, sans-serif" font-size="12">',
         f"<title>{html.escape(title)}</title>", f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         f'<text x="{ml}" y="22" font-size="14" fill="#222">{html.escape(title)}</text>']
    for i in range(6):                                    # y grid
        v = ymax * i / 5
        s.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#dddddd"/>')
        s.append(f'<text x="{ml - 8}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="#444">{v:.3g}</text>')
    for i in range(6):                                    # x ticks
        v = x0 + (x1 - x0) * i / 5
        s.append(f'<text x="{X(v):.1f}" y="{H - mb + 18}" text-anchor="middle" fill="#444">{v:.5g}</text>')
    s.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" stroke="#444"/>')
    s.append(f'<line x1="{ml}" x2="{ml}" y1="{Y(0):.1f}" y2="{Y(ymax):.1f}" stroke="#444"/>')
    shown = 0
    for k, (label, c, style) in enumerate(curves):
        col = "#888888" if style == "exact" else COLORS[shown % len(COLORS)]
        shown += style != "exact"
        c = [p for p in c if p[0] is not None and p[1] is not None]
        if len(c) > 1:
            dash = ' stroke-dasharray="6 4"' if style == "exact" else ""
            s.append(f'<polyline points="{" ".join(f"{X(x):.1f},{Y(y):.1f}" for x, y in c)}" fill="none" stroke="{col}" '
                     f'stroke-width="{1.4 if style == "exact" else 1.8}"{dash}/>')
        if len(c) <= 80 and style != "exact":
            for x, y in c:
                s.append(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="2.6" fill="{col}"/>')
    s.append(f'<text x="{(ml + W - mr) / 2:.0f}" y="{H - 14}" text-anchor="middle" fill="#222">{html.escape(xlabel)}</text>')
    s.append(f'<text transform="translate(16,{(mt + H - mb) / 2:.0f}) rotate(-90)" text-anchor="middle" fill="#222">'
             f"{html.escape(ylabel)}</text>")
    shown = 0
    for k, (label, _, style) in enumerate(curves):         # legend, top right
        y = mt + 4 + 16 * k
        col = "#888888" if style == "exact" else COLORS[shown % len(COLORS)]
        shown += style != "exact"
        dash = ' stroke-dasharray="6 4"' if style == "exact" else ""
        s.append(f'<line x1="{W - 200}" x2="{W - 178}" y1="{y}" y2="{y}" stroke="{col}" stroke-width="2.5"{dash}/>')
        s.append(f'<text x="{W - 172}" y="{y + 4}" fill="#222">{html.escape(str(label)[:28])}</text>')
    s.append("</svg>")
    return "\n".join(s)


def _folder(series, root):
    return Path(root) / "runs" / series if series else Path(root) / "runs"


def write_group(series, group, rows, root=HERE):
    """CSV and plot for one object's sweep. Returns {"csv": Path, "plot": Path, "runs": n, "ok": m}."""
    folder = _folder(series, root)
    folder.mkdir(parents=True, exist_ok=True)
    csv_path, svg_path = folder / f"{group}_sweep.csv", folder / f"{group}_sweep.svg"
    write_csv(csv_path, rows)
    probes = probe_names(rows)[:MAX_PROBES_PLOTTED]
    curves = [(p, [(_num(r.get("frequency_hz")), amplitude(r, p)) for r in rows]) for p in probes]
    svg_path.write_text(render_svg(curves, f"{group}: probe pressure against frequency"))
    ok = sum(1 for r in rows if str(r.get("solutionIsOkay")) == "True")
    item = {"series": series, "group": group, "csv": csv_path, "plot": svg_path, "runs": len(rows), "ok": ok}
    if has_absorption(rows):
        fe = [(_num(r.get("frequency_hz")), _num(r.get("absorption_coefficient"))) for r in rows]
        ex = [(_num(r.get("frequency_hz")), _num(r.get("absorption_exact"))) for r in rows]
        curves = [("from the result", fe)] + ([("exact layer value", ex, "exact")] if any(y is not None for _, y in ex) else [])
        item["absorption_plot"] = folder / f"{group}_absorption.svg"
        item["absorption_plot"].write_text(render_svg(curves, f"{group}: absorption coefficient", ylabel="absorption coefficient",
                                                      y_max=1.0))
    return item


def write_all(rows, root=HERE):
    """Write the sweep files for every group in the rows. Returns a list of what was written:
    [{"series", "group", "csv", "plot", "runs", "ok"}, ...] per object, and for two or more objects in a series
    [{"series", "combined_csv"}] and [{"series", "compare": probe, "csv", "plot" (first few probes only)}, ...]."""
    out = []
    groups = group_rows(rows)
    for (series, group), rs in groups.items():
        out.append(write_group(series, group, rs, root))
    by_series = {}
    for (series, group), rs in groups.items():
        by_series.setdefault(series, {})[group] = rs
    for series, gs in by_series.items():
        if len(gs) < 2:
            continue
        folder = _folder(series, root)
        allrows = [r for rs in gs.values() for r in rs]
        probes = probe_names(allrows)
        combined = folder / "all_objects_sweep.csv"
        write_csv(combined, allrows, probes, with_object=True)
        out.append({"series": series, "combined_csv": combined, "runs": len(allrows), "objects": len(gs)})
        for k, p in enumerate(probes[:MAX_COMPARE_CSVS]):
            item = {"series": series, "compare": p, "csv": folder / f"compare_{p}.csv"}
            write_wide_csv(item["csv"], p, gs)
            if k < MAX_COMPARE_PLOTS:
                curves = [(g, [(_num(r.get("frequency_hz")), amplitude(r, p)) for r in rs]) for g, rs in gs.items()]
                item["plot"] = folder / f"compare_{p}.svg"
                item["plot"].write_text(render_svg(curves, f"probe {p}: all objects"))
            out.append(item)
        if has_absorption(allrows):
            item = {"series": series, "compare": "absorption", "csv": folder / "compare_absorption.csv",
                    "plot": folder / "compare_absorption.svg"}
            write_wide_csv(item["csv"], None, gs, absorption=True)
            curves = [(g, [(_num(r.get("frequency_hz")), _num(r.get("absorption_coefficient"))) for r in rs]) for g, rs in gs.items()]
            item["plot"].write_text(render_svg(curves, "absorption coefficient: all objects", ylabel="absorption coefficient", y_max=1.0))
            out.append(item)
    return out
