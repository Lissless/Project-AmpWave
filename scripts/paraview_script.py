#!/usr/bin/env python3
"""Write a ParaView script next to a run's results, so the run can be shown and animated in ParaView. Standard library.

    from paraview_script import write_for_run           # used by run_box.py after every finished run
    python3 -I scripts/paraview_script.py manifests/manifest.json         # (re)write the scripts for runs that already have results

The script is <run folder>/<run name>_paraview.py. It is built from templates/paraview_run.py.tmpl plus a CONFIG block
taken from the run's own settings (sources, object, box) and result (colour range). It is not a result: it can be
deleted and written again from the manifest.
"""
import json
import math
import re
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
TEMPLATE = HERE / "templates" / "paraview_run.py.tmpl"
N_FRAMES = 60


def _stem(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def run_folder(run, root=HERE):
    series = run.get("series") or ""
    return Path(root) / "runs" / series / _stem(run["name"])


def amplitude_range(nodes, re_p, im_p, run, size):
    """A colour range (Pa) for this run: the 98th percentile of the pressure amplitude over the nodes that are not
    right next to a point source (the field is singular there), rounded up to 2 significant figures."""
    srcs = [tuple(s["position"]) for s in (run.get("sources") or []) if isinstance(s, dict)]
    keep = max(0.1, 8 * size) if size else 0.1
    amps = []
    for n, p in re_p.items():
        if n not in nodes:
            continue
        if srcs and any(math.dist(nodes[n], s) <= keep for s in srcs):
            continue
        amps.append(math.hypot(p, im_p.get(n, 0.0)))
    if not amps:
        amps = [math.hypot(p, im_p.get(n, 0.0)) for n, p in re_p.items()] or [1.0]
    amps.sort()
    v = amps[min(len(amps) - 1, int(0.98 * len(amps)))]
    if not math.isfinite(v) or v <= 0:
        return 1.0
    return _round_up_2sf(v)


def _round_up_2sf(v):
    mag = 10 ** (math.floor(math.log10(v)) - 1)
    return round(math.ceil(v / mag) * mag, 12)


def _object_geometry(run):
    """(centre, z_extent) of a cylinder, sphere or plate, else (None, None)."""
    o, B = run.get("object"), run.get("box", {})
    try:
        if o and o["type"] == "cylinder":
            cx, cy, cz = o["center"]
            return [cx, cy, cz], (cz - o["height"] / 2, cz + o["height"] / 2)
        if o and o["type"] == "sphere":
            cx, cy, cz = o["center"]
            return [cx, cy, cz], (cz - o["radius"], cz + o["radius"])
        if o and o["type"] == "plate":
            return [o["x0"], B["W"] / 2, B["H"] / 2], (0.0, B["H"])
    except (KeyError, TypeError, ValueError):
        pass
    return None, None


def run_config(run, cfs_path, range_pa):
    """The CONFIG dict written at the top of the script."""
    B = run["box"]
    L, W, H = B["L"], B["W"], B["H"]
    obj, slab, srcs = run.get("object"), run.get("foam_slab"), run.get("sources")
    foam = bool(slab) or bool(obj and obj.get("material", "rigid") != "rigid")
    rigid = bool(obj) and not foam
    centre, zext = _object_geometry(run)
    # Slice: through the first point source if that also cuts the object; otherwise through the object's middle.
    # A run with no object gets a slice along the box (the sound varies along x).
    if srcs:
        z = float(srcs[0]["position"][2])
        if zext and not (zext[0] <= z <= zext[1]):
            z = centre[2]
        origin, normal = [L / 2, W / 2, z], [0, 0, 1]
    elif centre:
        origin, normal = [L / 2, W / 2, centre[2]], [0, 0, 1]
    else:
        origin, normal = [L / 2, W / 2, H / 2], [0, 1, 0]
    return {
        "run_name": run["name"],
        "stem": _stem(run["name"]),
        "frequency_hz": float(run["frequency_hz"]),
        "cfs_file": str(Path(cfs_path).resolve()),
        "plugin": None,                      # None: look in the usual ParaView places, or AMPWAVE_CFSREADER
        "range_pa": float(range_pa),
        "slice_origin": [round(float(v), 6) for v in origin],
        "slice_normal": normal,
        "slice_regions": ["air", "foam"] if foam else ["air"],
        "slice_opacity": 0.55 if (srcs or obj) else 1.0,
        "object_region": "object" if rigid else None,
        "foam_region": "foam" if foam else None,
        "source_groups": [f"src{i + 1}" for i in range(len(srcs))] if srcs else [],
        "source_face": not srcs,
        "box": [L, W, H],
        "n_frames": N_FRAMES,
    }


def script_text(run, cfs_path, range_pa):
    cfg = run_config(run, cfs_path, range_pa)
    lines = ["CONFIG = {"] + [f"    {json.dumps(k)}: {_py(v)}," for k, v in cfg.items()] + ["}"]
    return TEMPLATE.read_text().replace("@@CONFIG@@", "\n".join(lines))


def _py(v):
    """A Python literal for a JSON-like value (json.dumps gives null/true/false, which Python does not read)."""
    if v is None:
        return "None"
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_py(x) for x in v) + "]"
    return json.dumps(v)


def write_for_run(run, root=HERE, nodes=None, re_p=None, im_p=None, size=None):
    """Write <run folder>/<run name>_paraview.py. Returns the path, or None if the run has no result file.
    The colour range comes from the nodes/pressures if they are given, otherwise from the run's result file."""
    folder = run_folder(run, root)
    stem = _stem(run["name"])
    cfs = folder / "results_hdf5" / f"{stem}.cfs"
    if not cfs.exists():
        return None
    if nodes is None or re_p is None:
        sys.path.insert(0, str(CODE))
        import run_box
        res = folder / "results_gmsh" / f"{stem}_result.msh"
        if res.exists():
            nodes, _, _ = run_box.read_msh2(res)
            re_p, _ = run_box.read_nodedata(res, "real")
            im_p, _ = run_box.read_nodedata(res, "imag")
    rng = amplitude_range(nodes, re_p or {}, im_p or {}, run, size) if nodes and re_p else 1.0
    path = folder / f"{stem}_paraview.py"
    path.write_text(script_text(run, cfs, rng))
    return path


TUBE_TEMPLATE = HERE / "templates" / "paraview_tube.py.tmpl"


def tube_config(run, freqs, folder):
    """CONFIG for an impedance-tube run. Without layers the tube is one result file holding every frequency; with layers
    each frequency has its own file (tube_env solves them one by one because the foam depends on frequency)."""
    import tube_env
    stem = _stem(run["name"])
    foams = tube_env.foam_layers(run)
    if tube_env.per_frequency(run):
        files = [[float(f), str(Path(folder).resolve() / "results_hdf5" / f"{stem}_f{i:03d}.cfs")] for i, f in enumerate(freqs, 1)]
        mode = "phase"
        mid = sorted(freqs)[len(freqs) // 2]
    else:
        files = [[float(freqs[0]), str(Path(folder).resolve() / "results_hdf5" / f"{stem}.cfs")]]
        mode = "frequency"
        mid = float(freqs[0])
    L = tube_env.TUBE["length_m"]
    return {
        "run_name": run["name"], "mode": mode, "frequency_hz": float(mid), "files": files,
        "plugin": None,
        "slice_regions": ["air"] + [x["region"] for x in tube_env.foam_regions(run)], "foam_regions": [x["region"] for x in tube_env.foam_regions(run)],
        "slice_origin": [0.0, round(L / 2, 6), 0.0], "slice_normal": [0, 0, 1],
        "mic_far_y": tube_env.TUBE["mic_far_y_m"], "mic_near_y": tube_env.TUBE["mic_near_y_m"],
        "length": L, "n_frames": N_FRAMES,
    }


def write_for_tube(run, folder, freqs):
    """Write <run folder>/<run name>_paraview.py for an impedance-tube run. Returns the path. Never needs the solver."""
    cfg = tube_config(run, freqs, folder)
    lines = ["CONFIG = {"] + [f"    {json.dumps(k)}: {_py(v)}," for k, v in cfg.items()] + ["}"]
    path = Path(folder) / f"{_stem(run['name'])}_paraview.py"
    path.write_text(TUBE_TEMPLATE.read_text().replace("@@CONFIG@@", "\n".join(lines)))
    return path


def write_for_mesh_tube(run, folder, freqs, info):
    """Write <run folder>/<run name>_paraview.py for a tube run on the user's mesh: one result file holding every frequency, regions
    Air and Sample (the sample shown translucent), the slice through the axis, the inlet and the microphones."""
    import tube_env
    stem = _stem(run["name"])
    L = float(info["y_max_m"])
    cfg = {"run_name": run["name"], "mode": "frequency", "frequency_hz": float(freqs[0]),
           "files": [[float(freqs[0]), str(Path(folder).resolve() / "results_hdf5" / f"{stem}.cfs")]], "plugin": None,
           "slice_regions": ["Air", "Sample"], "foam_regions": ["Sample"], "slice_origin": [0.0, round(L / 2, 6), 0.0], "slice_normal": [0, 0, 1],
           "mic_far_y": tube_env.TUBE["mic_far_y_m"], "mic_near_y": tube_env.TUBE["mic_near_y_m"], "length": L, "n_frames": N_FRAMES}
    lines = ["CONFIG = {"] + [f"    {json.dumps(k)}: {_py(v)}," for k, v in cfg.items()] + ["}"]
    path = Path(folder) / f"{stem}_paraview.py"
    path.write_text(TUBE_TEMPLATE.read_text().replace("@@CONFIG@@", "\n".join(lines)))
    return path


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    manifest = json.loads(Path(argv[0]).read_text())
    n = 0
    for run in manifest.get("runs", []):
        try:
            p = write_for_run(run)
        except Exception as e:      # one bad run must not stop the others
            print(f'{run.get("name")}: could not write the script ({type(e).__name__}: {e})')
            continue
        print(f'{run.get("name")}: ' + (str(p) if p else "no result file, nothing written"))
        n += bool(p)
    print(f"{n} script(s) written")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
