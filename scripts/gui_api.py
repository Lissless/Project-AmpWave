#!/usr/bin/env python3
"""GUI actions for Project Ampwave as plain Python functions. Standard library only. No web code in here.

The local web page (gui.py) is a thin layer over these functions. Keeping them separate means a later front end
(for example a framework app, "Option C") can call the same functions without changing any rule.

    list_options()                         what the form offers (materials, object kinds, defaults, limits)
    preview(form)                          {"environment": {...}, "objects": [...]} -> manifest + validator report
    build_manifest_multi(env, objects)     one run per object, all sharing the environment
    form_from_manifest(manifest)           reverse: environment + objects the form should show, or why it cannot
    validate(manifest)                     validator report for a manifest dict
    start_run(manifest, confirm_overwrite) run each run in turn (one run_box.py subprocess each)
    job_status(job_id) / cancel(job_id)    progress (object n of m), results; shutdown() stops the active solver
    read_summary(limit)                    last rows of summary.csv

Rules (limits, warnings, cost estimates) live in validate_manifest.py only. This module maps form fields to a
manifest and never decides whether a run is acceptable.
"""
import csv
import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
sys.path.insert(0, str(CODE))
import validate_manifest as vm  # noqa: E402
import sweep_report  # noqa: E402
import user_materials as um  # noqa: E402
import mesh_tube as mt  # noqa: E402

MAX_RUNS = 20                 # objects in the form
MAX_TOTAL_RUNS = 300          # runs in one manifest (objects x frequencies of a sweep)
MAX_FREQUENCIES = 200         # frequencies in one sweep
MAX_TIMEOUT_S = 7200
JOBS_DIR = HERE / "gui_jobs"
AIR = {"density": 1.204, "bulk_modulus": 141855.0}

OBJECT_KINDS = [
    {"id": "none", "label": "Empty box (no object)"},
    {"id": "cylinder", "label": "Cylinder (vertical, axis z)"},
    {"id": "sphere", "label": "Sphere"},
    {"id": "plate", "label": "Perforated plate (rigid)"},
    {"id": "foam_slab", "label": "Foam layer (slab at the closed end)"},
]

DEFAULT_FORM = {
    "name": "", "series": "", "environment_type": "box", "tube_mesh_mm": "3", "tube_layers": "", "tube_source": "builtin", "tube_mesh_name": "", "tube_mesh_material": "", "L": "1.0", "W": "0.5", "H": "0.5", "frequency_hz": "150", "source_pa": "1.0",
    "object_kind": "cylinder", "material": "rigid", "center_object": "yes",
    "cx": "0.5", "cy": "0.25", "cz": "0.25", "radius": "0.1", "height": "0.3",
    "x0": "0.5", "thickness": "0.02", "hole_radius": "0.04", "holes_nx": "2", "holes_ny": "2",
    "slab_thickness": "0.1", "absorption": "yes",
    "elements_per_quarter_wavelength": "10", "edge_factor": "2.3",
    "probes": "",
    # sound source: "plane" = plane wave from the end face (source_pa); "point" = the list of point sources below
    "source_mode": "plane",
    "sources": [{"x": "0.8", "y": "0.15", "z": "0.35", "pressure_at_1m_pa": "1.0", "phase_deg": "0"}],
    # frequency: "single" = the one frequency_hz; "sweep" = start to stop in steps, one run per frequency and object
    "frequency_mode": "single", "freq_start": "100", "freq_stop": "300", "freq_step": "50",
}

# The form has two parts. The ENVIRONMENT is shared by every object (box, frequency, source, mesh, probes).
# Each OBJECT is one entry in a list; running the list runs the same environment once per object.
ENV_KEYS = ["series", "environment_type", "tube_mesh_mm", "tube_layers", "tube_source", "tube_mesh_name", "tube_mesh_material", "L", "W", "H", "frequency_hz", "frequency_mode", "freq_start", "freq_stop", "freq_step",
            "source_mode", "source_pa", "sources",
            "elements_per_quarter_wavelength", "edge_factor", "probes"]
OBJECT_FORM_KEYS = ["name", "object_kind", "material", "center_object", "cx", "cy", "cz", "radius", "height",
                    "x0", "thickness", "hole_radius", "holes_nx", "holes_ny", "slab_thickness", "absorption"]
DEFAULT_ENV = {k: DEFAULT_FORM[k] for k in ENV_KEYS}
# What the page shows when it opens: the impedance tube on an uploaded mesh, with a sweep over the tube's valid band. (DEFAULT_ENV, the box
# defaults, is what the manifest builder and the tests start from and is not changed.)
PAGE_DEFAULT_ENV = {**DEFAULT_ENV, "environment_type": "impedance_tube", "tube_source": "mesh", "freq_start": "600", "freq_stop": "4300", "freq_step": "100"}
DEFAULT_OBJECT = {k: DEFAULT_FORM[k] for k in OBJECT_FORM_KEYS}


def list_options():
    lib = vm.load_library()
    mats = [{"id": k, "label": v.get("label", k), "kind": v.get("kind"), "user": bool(v.get("user")),
             **({"f_min": v["f_min"], "f_max": v["f_max"]} if v.get("kind") == "tabulated" else {}),
             **({"hole_diameter_m": v["hole_diameter_m"], "perforation": v["perforation"]} if v.get("kind") == "perforated_plate" else {}),
             **({"flow_resistivity": v["flow_resistivity_pa_s_m2"]} if v.get("kind") == "delany_bazley" else {})}
            for k, v in lib.items() if not k.startswith("_") and isinstance(v, dict)]
    return {
        "materials": mats, "object_kinds": OBJECT_KINDS, "defaults": DEFAULT_FORM, "air": AIR,
        "default_environment": PAGE_DEFAULT_ENV, "default_object": DEFAULT_OBJECT,
        "limits": {"warn_tets": vm.WARN_TETS, "error_tets": vm.ERROR_TETS, "max_runs": MAX_RUNS,
                   "max_total_runs": MAX_TOTAL_RUNS, "max_frequencies": MAX_FREQUENCIES,
                   "max_sources": vm.MAX_SOURCES, "max_layers": __import__("tube_env").MAX_LAYERS,
                   "max_stack_mm": round(__import__("tube_env").max_sample_thickness() * 1000),
                   "plate_min_mm": __import__("tube_env").PLATE_MIN_REGION_M * 1000},
        "meshes": mt.describe(),
        "mesh_limits": {"max_file_mb": mt.MAX_FILE_BYTES // 1_000_000, "max_elements": mt.MAX_ELEMENTS, "groups": ["Air", "Sample", "source"]},
        "material_tables": [{"id": t, "label": um.LABELS[t]} for t in um.TABLES],
        "material_limits": {"max_file_kb": um.MAX_FILE_BYTES // 1000, "max_rows": um.MAX_ROWS,
                            "plate_hole_mm": [__import__("perforate").HOLE_DIAMETER_RANGE_M[0] * 1000, __import__("perforate").HOLE_DIAMETER_RANGE_M[1] * 1000],
                            "plate_perforation_percent": [__import__("perforate").PERFORATION_RANGE[0] * 100, __import__("perforate").PERFORATION_RANGE[1] * 100]},
        "notes": ["Foam values are illustrative, not measured.",
                  "Estimates of size and time are rough (about a factor of 2).",
                  "The validator decides whether a run is allowed; this form only fills in the manifest."],
    }


# ---------------------------------------------------------------- the user's own materials

def materials_info():
    """The user's materials as plain data."""
    return {"user": um.describe(), "tables": [{"id": t, "label": um.LABELS[t]} for t in um.TABLES],
            "limits": {"max_file_kb": um.MAX_FILE_BYTES // 1000, "max_rows": um.MAX_ROWS}}


def material_add(body):
    """Add a material from a name and the text of its four tables: {"name", "files": {"rho_real": text, ...}, "source_names": {...}}.
    Returns {"ok": True, "material": {...}, "options": ...} or {"ok": False, "error": why}. Nothing is kept when anything is wrong."""
    if not isinstance(body, dict) or not isinstance(body.get("files"), dict):
        return {"ok": False, "error": "send a name and the four tables"}
    names_in = body.get("source_names") if isinstance(body.get("source_names"), dict) else {}
    try:
        result = um.add(body.get("name"), {t: body["files"].get(t) for t in um.TABLES}, names_in)
    except um.MaterialError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "material": result, "options": list_options(), "info": materials_info()}


def material_add_plate(body):
    """Add a perforated plate to the library: {"name", "hole_diameter_mm", "perforation_percent"}. Returns {"ok": True, "material": ..., "options": ...,
    "info": ...} or {"ok": False, "error": why}."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "send a name, a hole diameter and a perforation"}
    def num(key, label):
        v = body.get(key)
        if isinstance(v, str):
            try:
                v = float(v.strip())
            except ValueError:
                raise um.MaterialError(f"the {label} is not a number: {v!r}")
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise um.MaterialError(f"the {label} must be a number")
        return float(v)
    try:
        d = num("hole_diameter_mm", "hole diameter") / 1000
        p = num("perforation_percent", "perforation") / 100
        result = um.add_plate(body.get("name"), d, p)
    except um.MaterialError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "material": result, "options": list_options(), "info": materials_info()}


def material_delete(body):
    """Remove one of the user's materials (not while a run is in progress, which may be using it)."""
    if _active and _jobs.get(_active, {}).get("state") == "running":
        return {"ok": False, "error": "a run is in progress; wait for it to finish before deleting a material"}
    try:
        um.delete(body.get("name") if isinstance(body, dict) else None)
    except um.MaterialError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "options": list_options(), "info": materials_info()}


# ---------------------------------------------------------------- the user's own meshes (tube with the sample in it)

def meshes_info():
    return {"meshes": mt.describe(), "limits": {"max_file_mb": mt.MAX_FILE_BYTES // 1_000_000, "max_elements": mt.MAX_ELEMENTS,
                                                 "groups": ["Air", "Sample", "source"]}}


def mesh_add(body):
    """Add a mesh to the mesh library: {"name", "text" (the .cdb file's text), "source_name"}. Returns {"ok": True, "mesh": ..., "options": ...}
    or {"ok": False, "error": why}; nothing is kept when the mesh has an error."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "send a name and the text of the .cdb file"}
    try:
        result = mt.add(body.get("name"), body.get("text"), body.get("source_name", ""))
    except (mt.MeshError, OSError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "mesh": result, "options": list_options(), "info": meshes_info()}


def mesh_delete(body):
    if _active and _jobs.get(_active, {}).get("state") == "running":
        return {"ok": False, "error": "a run is in progress; wait for it to finish before deleting a mesh"}
    try:
        mt.delete(body.get("name") if isinstance(body, dict) else None)
    except mt.MeshError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "options": list_options(), "info": meshes_info()}


# ---------------------------------------------------------------- form -> manifest

class _Form:
    def __init__(self, form):
        self.f, self.errors = form, []

    def num(self, key, label, lo=None, integer=False):
        s = str(self.f.get(key, "")).strip()
        if s == "":
            self.errors.append({"field": key, "message": f"{label} is empty"})
            return None
        try:
            v = float(s)
        except ValueError:
            self.errors.append({"field": key, "message": f"{label} is not a number: {s!r}"})
            return None
        if not math.isfinite(v):
            self.errors.append({"field": key, "message": f"{label} must be a finite number"})
            return None
        if integer:
            if v != int(v):
                self.errors.append({"field": key, "message": f"{label} must be a whole number"})
                return None
            return int(v)
        return v


def _short(v):
    return f"{v:g}"


def suggest_name(form, with_freq=True):
    """A readable run name from the form. In a frequency sweep the name has no frequency (it is the group name; each run
    adds its own frequency)."""
    k = form.get("object_kind", "none")
    try:
        f = _short(float(form.get("frequency_hz")))
    except (TypeError, ValueError):
        f = "x"
    tail = f"_{f}Hz" if with_freq else ""
    mat = form.get("material", "rigid")
    if k == "none":
        return f"empty_box{tail}"
    if k == "foam_slab":
        try:
            return f"foam_slab_{mat}_d{_short(float(form.get('slab_thickness')))}{tail}"
        except (TypeError, ValueError):
            return f"foam_slab_{mat}{tail}"
    if k == "plate":
        try:
            return f"plate_a{_short(float(form.get('hole_radius')))}{tail}"
        except (TypeError, ValueError):
            return f"plate{tail}"
    short = "cyl" if k == "cylinder" else "sph"
    try:
        r = f"_r{_short(float(form.get('radius')))}"
    except (TypeError, ValueError):
        r = ""
    return f"{short}_{mat}{r}{tail}"


def _sweep_frequencies(env, errors):
    """The frequencies of a sweep (start to stop in steps), or None with the reasons added to errors."""
    fm = _Form(env)
    a = fm.num("freq_start", "Sweep start")
    b = fm.num("freq_stop", "Sweep stop")
    s = fm.num("freq_step", "Sweep step")
    errors += [{**e, "scope": "environment"} for e in fm.errors]
    if None in (a, b, s):
        return None
    if s <= 0:
        errors.append({"scope": "environment", "field": "freq_step", "message": "Sweep step must be greater than 0"})
        return None
    if b < a:
        errors.append({"scope": "environment", "field": "freq_stop", "message": "Sweep stop must not be below the start"})
        return None
    n = int(math.floor((b - a) / s + 1e-9)) + 1
    if n > MAX_FREQUENCIES:
        errors.append({"scope": "environment", "field": "freq_step",
                       "message": f"{n} frequencies; at most {MAX_FREQUENCIES} in one sweep (raise the step)"})
        return None
    return [round(a + k * s, 6) for k in range(n)]


def _parse_sources(rows, fm):
    """Point sources from the form: [{x, y, z, pressure_at_1m_pa, phase_deg}, ...] -> manifest sources."""
    if not isinstance(rows, list) or not rows:
        fm.errors.append({"field": "sources", "message": "add at least one point source"})
        return []
    out = []
    for n, r in enumerate(rows, 1):
        r = r if isinstance(r, dict) else {}
        vals = {}
        for key, label in (("x", "x"), ("y", "y"), ("z", "z"), ("pressure_at_1m_pa", "pressure at 1 m"),
                           ("phase_deg", "phase")):
            s = str(r.get(key, "0" if key == "phase_deg" else "")).strip()
            try:
                v = float(s)
                if not math.isfinite(v):
                    raise ValueError
            except ValueError:
                fm.errors.append({"field": "sources", "message": f"Source {n}: {label} is not a number ({s!r})"
                                  if s else f"Source {n}: {label} is empty"})
                v = None
            vals[key] = v
        if None not in vals.values():
            out.append({"type": "point", "position": [vals["x"], vals["y"], vals["z"]],
                        "pressure_at_1m_pa": vals["pressure_at_1m_pa"], "phase_deg": vals["phase_deg"]})
    return out


def _parse_probes(text, fm):
    """Lines of 'name x y z'. Returns dict or None when blank (defaults are then used)."""
    probes = {}
    for n, line in enumerate(str(text).splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"[\s,;]+", line)
        if len(parts) != 4:
            fm.errors.append({"field": "probes", "message": f"probe line {n} must be: name x y z"})
            continue
        try:
            xyz = [float(p) for p in parts[1:]]
        except ValueError:
            fm.errors.append({"field": "probes", "message": f"probe line {n}: x, y, z must be numbers"})
            continue
        if not all(math.isfinite(v) for v in xyz):
            fm.errors.append({"field": "probes", "message": f"probe line {n}: x, y, z must be finite"})
            continue
        if parts[0] in probes:
            fm.errors.append({"field": "probes", "message": f'probe name "{parts[0]}" is used twice'})
            continue
        probes[parts[0]] = xyz
    return probes or None


def build_manifest(form):
    """Map form fields to a one-run manifest. Returns (manifest, form_errors). Unparseable fields are left out so
    the validator also reports them as missing."""
    if not isinstance(form, dict):
        return {"runs": []}, [{"field": "", "message": "form must be an object"}]
    form = {**DEFAULT_FORM, **{k: v for k, v in form.items() if k in DEFAULT_FORM}}
    fm = _Form(form)
    L, W, H = (fm.num(k, k) for k in ("L", "W", "H"))
    freq = fm.num("frequency_hz", "Frequency")
    mode = str(form.get("source_mode", "plane"))
    if mode not in ("plane", "point"):
        fm.errors.append({"field": "source_mode", "message": f"unknown sound source type {mode!r}"})
        mode = "plane"
    src = fm.num("source_pa", "Source pressure") if mode == "plane" else None
    sources = _parse_sources(form.get("sources"), fm) if mode == "point" else None
    nq = fm.num("elements_per_quarter_wavelength", "Elements per quarter wavelength", integer=True)
    ef = fm.num("edge_factor", "Edge factor")
    kind = form["object_kind"]
    name = str(form["name"]).strip() or suggest_name(form)
    run = {"name": name, "units": "m"}
    series = str(form.get("series", "")).strip()
    if series:                       # results go in runs/<series>/<name>/ (the validator checks the name)
        run["series"] = series
    run["box"] = {k: v for k, v in zip(("L", "W", "H"), (L, W, H)) if v is not None}
    if freq is not None:
        run["frequency_hz"] = freq
    if src is not None:
        run["source_pa"] = src
    if sources is not None:
        run["sources"] = sources
    run["air"] = dict(AIR)
    mesh = {}
    if nq is not None:
        mesh["elements_per_quarter_wavelength"] = nq
    if ef is not None:
        mesh["edge_factor"] = ef
    run["mesh"] = mesh
    material = form["material"]
    if kind not in {k["id"] for k in OBJECT_KINDS}:
        fm.errors.append({"field": "object_kind", "message": f"unknown object kind {kind!r}"})
        kind = "none"
    centred = str(form.get("center_object", "")).lower() in ("yes", "true", "on", "1")
    if kind in ("cylinder", "sphere"):
        obj = {"type": kind, "material": material}
        if centred and None not in (L, W, H):
            c = [L / 2, W / 2, H / 2]      # middle of the box; the cx, cy, cz fields are ignored
        else:
            c = [fm.num(k, k) for k in ("cx", "cy", "cz")]
        r = fm.num("radius", "Radius")
        if None not in c:
            obj["center"] = c
        if r is not None:
            obj["radius"] = r
        if kind == "cylinder":
            obj["axis"] = "z"
            h = fm.num("height", "Height")
            if h is not None:
                obj["height"] = h
        run["object"] = obj
    elif kind == "plate":
        obj = {"type": "plate", "material": "rigid"}
        x0 = L / 2 if (centred and L is not None) else fm.num("x0", "Plate position x0")
        th = fm.num("thickness", "Plate thickness")
        a = fm.num("hole_radius", "Hole radius")
        nx = fm.num("holes_nx", "Holes across (y)", integer=True)
        ny = fm.num("holes_ny", "Holes up (z)", integer=True)
        for k, v in (("x0", x0), ("thickness", th), ("hole_radius", a)):
            if v is not None:
                obj[k] = v
        if None not in (nx, ny, W, H):
            if nx < 1 or ny < 1:
                fm.errors.append({"field": "holes_nx", "message": "hole counts must be at least 1"})
            elif nx * ny > 400:
                fm.errors.append({"field": "holes_nx", "message": "at most 400 holes in the form"})
            else:
                obj["holes"] = [[round((i + 0.5) * W / nx, 6), round((j + 0.5) * H / ny, 6)]
                                for j in range(ny) for i in range(nx)]
        run["object"] = obj
    elif kind == "foam_slab":
        slab = {"material": material}
        t = fm.num("slab_thickness", "Foam thickness")
        if t is not None:
            slab["thickness"] = t
        run["foam_slab"] = slab
        if mode == "plane" and str(form.get("absorption", "")).lower() in ("yes", "true", "on", "1"):
            run["absorption"] = {"method": "two_microphone"}      # needs the plane-wave source (validator checks)
    # probes: user lines, else sensible defaults spread along the box
    probes = _parse_probes(form["probes"], fm)
    if probes is None and None not in (L, W, H):
        if kind == "foam_slab":
            t = fm.f.get("slab_thickness")
            try:
                t = float(t)
            except (TypeError, ValueError):
                t = 0.1
            xs = {"in_foam": t / 2, "just_outside": min(t + 0.15, 0.9 * L), "far": 0.8 * L}
            probes = {k: [round(x, 6), W / 2, H / 2] for k, x in xs.items()}
        else:
            probes = {"behind": [0.2 * L, W / 2, H / 2], "front": [0.8 * L, W / 2, H / 2],
                      "corner": [0.1 * L, 0.1 * W, 0.1 * H]}
    if probes:
        run["probes"] = probes
    return {"runs": [run]}, fm.errors


# ---------------------------------------------------------------- manifest -> form (reverse mapping)

_RUN_KEYS_IN_FORM = {"name", "series", "group", "absorption", "units", "box", "frequency_hz", "source_pa", "sources", "air", "mesh", "probes", "object",
                     "foam_slab"}
_OBJECT_KEYS_IN_FORM = {"cylinder": {"type", "axis", "center", "radius", "height", "material"},
                        "sphere": {"type", "center", "radius", "material"},
                        "plate": {"type", "x0", "thickness", "hole_radius", "holes", "material"}}


def _s(v):
    """Value as form-field text. Non-numbers pass through as text; the form then reports them."""
    return str(v)


def _g(d, k):
    return _s(d[k]) if isinstance(d, dict) and k in d else ""


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def form_from_manifest(manifest):
    """Reverse of build_manifest_multi: what the form should show for a manifest.
    Returns {"environment": {...}, "objects": [{...}, ...], "unsupported": [text, ...], "representable": bool}.
    One run becomes one object, except that runs sharing a `group` and differing only in frequency show as one object
    swept over a frequency range. All runs must share one environment; if they do not, or a run holds something the
    form cannot show, representable is False and the notes say what building from the form would drop.
    Never raises."""
    empty = {"environment": {}, "objects": [], "representable": False}
    try:
        if not isinstance(manifest, dict) or not isinstance(manifest.get("runs"), list) or not manifest["runs"]:
            return {**empty, "unsupported": ['the manifest has no "runs" list']}
        runs = manifest["runs"]
        if all(isinstance(r, dict) and "environment" in r for r in runs):
            return _reflect_tube(manifest)
        notes = [f'top-level key "{k}" has no form field' for k in sorted(set(manifest) - {"runs"})]
        if len(runs) > MAX_TOTAL_RUNS:
            notes.append(f"{len(runs)} runs; the form shows the first {MAX_TOTAL_RUNS} only")
            runs = runs[:MAX_TOTAL_RUNS]
        grouped = [isinstance(r, dict) and isinstance(r.get("group"), str) and r.get("group") != "" for r in runs]
        sweep = all(grouped)
        if any(grouped) and not sweep:
            notes.append("some runs belong to a frequency sweep (they have a group) and some do not")
        envs, objs = [], []
        for i, run in enumerate(runs):
            r = _flat_from_run({"runs": [run]})
            pre = f"object {i + 1}: " if len(runs) > 1 else ""
            if sweep:
                pre = f"run {i + 1}: "
            notes += [pre + n for n in r["unsupported"]]
            flat = r["form"]
            if flat:
                envs.append({k: flat[k] for k in ENV_KEYS})
                objs.append({k: flat[k] for k in OBJECT_FORM_KEYS})
            else:
                envs.append(None)
                objs.append(dict(DEFAULT_OBJECT))
        if sweep:
            return _reflect_sweep(runs, envs, objs, notes)
        if len(objs) > MAX_RUNS:
            notes.append(f"{len(objs)} runs; the form shows the first {MAX_RUNS} objects only")
            objs, envs = objs[:MAX_RUNS], envs[:MAX_RUNS]
        env0 = next((e for e in envs if e), dict(DEFAULT_ENV))
        for i, e in enumerate(envs):
            if e:
                diff = [k for k in ENV_KEYS if not _same_text(e[k], env0[k])]
                if diff:
                    notes.append(f"object {i + 1} has a different environment ({', '.join(diff)}); the form has "
                                 "one environment shared by all objects")
        return {"environment": env0, "objects": objs, "unsupported": notes, "representable": not notes}
    except Exception as e:  # a malformed manifest must never break the page
        return {**empty, "unsupported": [f"could not read the manifest ({type(e).__name__})"]}


def _reflect_tube(manifest):
    """A manifest of the fixed impedance-tube environment, as form fields. The form shows one tube run; the objects of the form
    are not used in the tube, so one default card stands in for them."""
    runs = manifest["runs"]
    notes = [f'top-level key "{k}" has no form field' for k in sorted(set(manifest) - {"runs"})]
    run = runs[0]
    shared = {"environment", "series", "freq_start", "freq_stop", "num_freq", "source_pa", "mesh_size_m", "sample", "layers", "mesh"}
    allowed = shared | {"name"}
    notes += [f'"{k}" has no form field' for k in sorted(set(run) - allowed)]
    if len(runs) > 1:
        notes.append(f"{len(runs) - 1} more run{'s' if len(runs) > 2 else ''} not shown (the form shows one tube run)")
    env = dict(DEFAULT_ENV)
    env.update({"environment_type": "impedance_tube" if run.get("environment") == "impedance_tube" else "box",
                "series": _g(run, "series"), "source_pa": _g(run, "source_pa") or "1.0", "frequency_mode": "sweep"})
    items = [run["sample"]] if "sample" in run else run.get("layers")
    if "mesh" in run:
        mo = run["mesh"]
        if isinstance(mo, dict) and set(mo) <= {"name", "material"} and isinstance(mo.get("name"), str) and isinstance(mo.get("material"), str):
            env.update({"tube_source": "mesh", "tube_mesh_name": mo["name"], "tube_mesh_material": mo["material"]})
        else:
            notes.append('"mesh" has settings the form does not show')
        if any(k in run for k in ("sample", "layers")):
            notes.append('"mesh" cannot be combined with "sample" or "layers"')
        items = None
    elif "sample" in run and "layers" in run:
        notes.append('both "sample" and "layers" are given; the form shows neither')
    elif items is not None:
        lines = []
        for x in items if isinstance(items, list) else [None]:
            if isinstance(x, dict) and set(x) <= {"material", "thickness"} and _is_num(x.get("thickness")) \
                    and isinstance(x.get("material"), str) and not re.search(r"\s", x["material"]):
                lines.append(f'{x["material"]} {x["thickness"] * 1000:g}')
            else:
                notes.append("a layer has settings the form does not show")
                break
        else:
            env["tube_layers"] = "\n".join(lines)
    if _is_num(run.get("mesh_size_m")):
        env["tube_mesh_mm"] = f'{run["mesh_size_m"] * 1000:g}'
    if run.get("environment") != "impedance_tube":
        notes.append(f'environment {run.get("environment")!r} is not known to the form')
    try:
        a, b, n = float(run["freq_start"]), float(run["freq_stop"]), int(run["num_freq"])
        env.update({"freq_start": _s(run["freq_start"]), "freq_stop": _s(run["freq_stop"]),
                    "freq_step": f"{(b - a) / (n - 1):g}" if n > 1 else "1"})
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        notes.append("the frequency range could not be read")
    objs = [dict(DEFAULT_OBJECT, object_kind="none")]
    return {"environment": env, "objects": objs, "unsupported": notes, "representable": not notes}


def _reflect_sweep(runs, envs, objs, notes):
    """Runs that all have a group: show each group as one object and the shared frequencies as a sweep."""
    order, idx = [], {}
    for i, r in enumerate(runs):
        g = r["group"]
        if g not in idx:
            idx[g] = []
            order.append(g)
        idx[g].append(i)
    env0 = next((e for e in envs if e), dict(DEFAULT_ENV))
    ignore = ("frequency_hz",)
    freq_lists = {}
    for g in order:
        fl = []
        for i in idx[g]:
            e, o = envs[i], objs[i]
            if not e:
                continue
            try:
                fl.append(float(e["frequency_hz"]))
            except (TypeError, ValueError):
                notes.append(f'group "{g}": a run has no readable frequency')
                continue
            if [k for k in ENV_KEYS if k not in ignore and not _same_text(e[k], env0[k])]:
                diff = [k for k in ENV_KEYS if k not in ignore and not _same_text(e[k], env0[k])]
                notes.append(f'group "{g}" has a different environment ({", ".join(diff)}) from the other runs; the form '
                             "has one environment shared by all objects")
            first = objs[idx[g][0]]
            if any(not _same_text(o[k], first[k]) for k in OBJECT_FORM_KEYS if k != "name"):
                notes.append(f'the runs of group "{g}" differ in more than the frequency')
            if str(runs[i].get("name")) != f"{g}_{sweep_report.format_freq(fl[-1])}Hz":
                notes.append(f'run "{runs[i].get("name")}" is not named "{g}_<frequency>Hz", which the form would use')
        if fl != sorted(set(fl)):
            notes.append(f'group "{g}": the frequencies are not in rising order, or repeat')
        freq_lists[g] = fl
    first_fl = freq_lists[order[0]] if order else []
    for g in order[1:]:
        if freq_lists[g] != first_fl:
            notes.append(f'group "{g}" has different frequencies from group "{order[0]}"; the form has one sweep for all objects')
    step = 1.0
    if len(first_fl) > 1:
        step = first_fl[1] - first_fl[0]
        if any(abs((b - a) - step) > 1e-6 * max(1.0, abs(step)) for a, b in zip(first_fl, first_fl[1:])):
            notes.append("the frequencies are not an even range (the form sweeps from a start to a stop in equal steps)")
    env = dict(env0)
    if first_fl:
        env.update({"frequency_mode": "sweep", "frequency_hz": str(first_fl[0]), "freq_start": str(first_fl[0]),
                    "freq_stop": str(first_fl[-1]), "freq_step": str(step)})
    out_objs = []
    for g in order:
        o = dict(objs[idx[g][0]])
        o["name"] = g
        out_objs.append(o)
    if len(out_objs) > MAX_RUNS:
        notes.append(f"{len(out_objs)} objects; the form shows the first {MAX_RUNS} only")
        out_objs = out_objs[:MAX_RUNS]
    return {"environment": env, "objects": out_objs, "unsupported": notes, "representable": not notes}


def _same_text(a, b):
    if a == b:
        return True
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def _flat_from_run(manifest):
    """Form fields (environment and object together) for the first run of a manifest, plus notes. Never raises."""
    try:
        return _form_from_manifest(manifest)
    except Exception as e:
        return {"form": {}, "unsupported": [f"could not read the run ({type(e).__name__})"], "extra_runs": 0,
                "representable": False}


def _form_from_manifest(manifest):
    bad = {"form": {}, "extra_runs": 0, "representable": False}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("runs"), list) or not manifest["runs"]:
        return {**bad, "unsupported": ['the manifest has no "runs" list']}
    run = manifest["runs"][0]
    if not isinstance(run, dict):
        return {**bad, "unsupported": ["the first run is not an object"]}
    notes = []
    for k in sorted(set(manifest) - {"runs"}):
        notes.append(f'top-level key "{k}" has no form field')
    n_extra = len(manifest["runs"]) - 1
    if n_extra:
        notes.append(f"{n_extra} more run{'s' if n_extra > 1 else ''} not shown (the form shows run 1 only)")
    for k in sorted(set(run) - _RUN_KEYS_IN_FORM):
        notes.append(f'"{k}" has no form field')
    if "units" in run and run["units"] != "m":
        notes.append(f'units "{run["units"]}" (the form uses metres)')
    if "air" in run and run["air"] != AIR:
        notes.append("air properties differ from the standard values the form uses")

    form = dict(DEFAULT_FORM)
    form["environment_type"] = "box"
    form["name"] = _g(run, "name")
    form["series"] = _g(run, "series")
    box, mesh = run.get("box"), run.get("mesh")
    for dst, src in (("L", "L"), ("W", "W"), ("H", "H")):
        form[dst] = _g(box, src)
    if "box" in run and (not isinstance(box, dict) or set(box) - {"L", "W", "H"}):
        notes.append("box has keys the form does not show")
    form["frequency_hz"], form["source_pa"] = _g(run, "frequency_hz"), _g(run, "source_pa")
    form["sources"] = [dict(r) for r in DEFAULT_FORM["sources"]]
    if "sources" in run:
        form["source_mode"] = "point"
        rows = []
        if isinstance(run["sources"], list):
            for s in run["sources"]:
                pos = s.get("position") if isinstance(s, dict) else None
                if not (isinstance(s, dict) and s.get("type") == "point" and isinstance(pos, list) and len(pos) == 3):
                    notes.append("a source is not a point source with a position of three numbers")
                    continue
                for k in sorted(set(s) - {"type", "position", "pressure_at_1m_pa", "phase_deg"}):
                    notes.append(f'source key "{k}" has no form field')
                rows.append({"x": _s(pos[0]), "y": _s(pos[1]), "z": _s(pos[2]),
                             "pressure_at_1m_pa": _g(s, "pressure_at_1m_pa"), "phase_deg": _g(s, "phase_deg") or "0"})
        else:
            notes.append('"sources" is not a list')
        form["sources"] = rows
    form["elements_per_quarter_wavelength"] = _g(mesh, "elements_per_quarter_wavelength")
    form["edge_factor"] = _g(mesh, "edge_factor")
    if "mesh" in run and (not isinstance(mesh, dict)
                          or set(mesh) - {"elements_per_quarter_wavelength", "edge_factor"}):
        notes.append("mesh has keys the form does not show")

    lib = set(vm.load_library())
    L = box.get("L") if isinstance(box, dict) else None
    W = box.get("W") if isinstance(box, dict) else None
    H = box.get("H") if isinstance(box, dict) else None
    obj, slab = run.get("object"), run.get("foam_slab")
    if obj is not None and slab is not None:
        notes.append("the run has both an object and a foam layer (the form has one or the other)")
    form["object_kind"] = "none"
    if obj is not None:
        t = obj.get("type") if isinstance(obj, dict) else None
        if t not in _OBJECT_KEYS_IN_FORM:
            notes.append(f"object type {t!r} is not in the form")
        else:
            form["object_kind"] = t
            for k in sorted(set(obj) - _OBJECT_KEYS_IN_FORM[t]):
                notes.append(f'object key "{k}" has no form field')
            mat = obj.get("material", "rigid")
            if t == "plate":
                if mat != "rigid":
                    notes.append("the form makes plates rigid")
            elif mat in lib:
                form["material"] = mat
            else:
                notes.append(f'material "{mat}" is not in the materials library')
            if t in ("cylinder", "sphere"):
                if t == "cylinder" and obj.get("axis", "z") != "z":
                    notes.append("the form supports vertical (z-axis) cylinders only")
                form["radius"] = _g(obj, "radius")
                if t == "cylinder":
                    form["height"] = _g(obj, "height")
                c = obj.get("center")
                if isinstance(c, list) and len(c) == 3:
                    form["cx"], form["cy"], form["cz"] = (_s(v) for v in c)
                    mid = [v / 2 for v in (L, W, H)] if all(_is_num(v) for v in (L, W, H)) else None
                    form["center_object"] = "yes" if (mid and all(_is_num(a) and abs(a - b) < 1e-9
                                                                  for a, b in zip(c, mid))) else "no"
                else:
                    form["center_object"] = "no"
                    notes.append("object centre is missing or not three numbers")
            else:  # plate
                form["x0"], form["thickness"] = _g(obj, "x0"), _g(obj, "thickness")
                form["hole_radius"] = _g(obj, "hole_radius")
                x0 = obj.get("x0")
                form["center_object"] = "yes" if (_is_num(x0) and _is_num(L) and abs(x0 - L / 2) < 1e-9) else "no"
                _plate_grid(obj.get("holes"), W, H, form, notes)
    if slab is not None:
        if not isinstance(slab, dict):
            notes.append("foam_slab is not an object")
        else:
            form["object_kind"] = "foam_slab" if obj is None else form["object_kind"]
            for k in sorted(set(slab) - {"thickness", "material"}):
                notes.append(f'foam_slab key "{k}" has no form field')
            form["slab_thickness"] = _g(slab, "thickness")
            if slab.get("material") in lib:
                form["material"] = slab["material"]
            else:
                notes.append(f'material "{slab.get("material")}" is not in the materials library')

    form["absorption"] = "no"
    if "absorption" in run:
        ab = run["absorption"]
        if isinstance(ab, dict) and set(ab) <= {"method"} and ab.get("method", "two_microphone") == "two_microphone" \
                and slab is not None and "sources" not in run:
            form["absorption"] = "yes"
        else:
            notes.append('"absorption" has settings the form does not show (the form offers only the default two-microphone '
                         "measurement of a foam layer with the plane-wave source)")

    probes = run.get("probes")
    if probes is None:
        form["probes"] = ""
    elif isinstance(probes, dict) and all(
            isinstance(k, str) and k and not re.search(r"[\s,;]", k) and isinstance(v, list) and len(v) == 3
            and all(_is_num(x) for x in v) for k, v in probes.items()):
        form["probes"] = "\n".join(" ".join([k] + [_s(x) for x in v]) for k, v in probes.items())
    else:
        form["probes"] = ""
        notes.append("probes are not in the form's name x y z format")
    return {"form": form, "unsupported": notes, "extra_runs": n_extra, "representable": not notes}


def _plate_grid(holes, W, H, form, notes):
    """Holes are representable only as the even nx by ny grid the form generates."""
    try:
        ys = sorted({round(float(h[0]), 6) for h in holes})
        zs = sorted({round(float(h[1]), 6) for h in holes})
        nx, ny = len(ys), len(zs)
        want = sorted([round((i + 0.5) * W / nx, 6), round((j + 0.5) * H / ny, 6)]
                      for j in range(ny) for i in range(nx))
        have = sorted([round(float(h[0]), 6), round(float(h[1]), 6)] for h in holes)
        if want == have and len(holes) == nx * ny:
            form["holes_nx"], form["holes_ny"] = str(nx), str(ny)
            return
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        pass
    notes.append("the holes are not an even grid across the plate (the form lays holes out in a grid)")


# ---------------------------------------------------------------- validation

def validate(manifest):
    """Validator report as plain data. ok is True when nothing was rejected (warnings allowed)."""
    reports, top = vm.validate_manifest(manifest, run_root=HERE)
    runs = []
    for idx, rep in enumerate(reports):
        e, w = len(rep.errors), len(rep.warnings)
        est = getattr(rep, "estimate", None)
        runs.append({
            "index": idx, "run": rep.run, "errors": e, "warnings": w,
            "group": (manifest["runs"][idx].get("group") if isinstance(manifest, dict) and idx < len(manifest.get("runs", []))
                      and isinstance(manifest["runs"][idx], dict) and isinstance(manifest["runs"][idx].get("group"), str) else None),
            "verdict": "REJECTED" if e else ("OK with warnings" if w else "OK"),
            "issues": rep.issues,
            "estimate": {"tets": est["tets"], "seconds": round(est["seconds"], 1)} if est else None,
        })
    n_err = len(top) + sum(r["errors"] for r in runs)
    return {"ok": n_err == 0 and bool(runs), "top": top, "runs": runs, "errors": n_err,
            "warnings": sum(r["warnings"] for r in runs)}


def _split_flat(form):
    """A flat one-object form (the older shape) as (environment, [object])."""
    form = form if isinstance(form, dict) else {}
    return ({k: form[k] for k in ENV_KEYS if k in form},
            [{k: form[k] for k in OBJECT_FORM_KEYS if k in form}])


def _parse_layers(text, errors):
    """Lines of "material thickness_mm", front (microphone side) to back (far end): a name from the materials library (a foam, a table
    material or a perforated plate) or "air" for a gap. Returns a list of {"material", "thickness"} in metres; problems go to errors."""
    out = []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = line.replace(",", " ").split()
        try:
            if len(parts) != 2:
                raise ValueError
            mm = float(parts[1])
            if not math.isfinite(mm):
                raise ValueError
        except ValueError:
            errors.append({"scope": "environment", "field": "tube_layers",
                           "message": f'layer line {n} should be "material thickness_mm", for example "foam_light 40", "plate_mpp_a 0.5" or "air 20": {line!r}'})
            continue
        out.append({"material": parts[0], "thickness": mm / 1000})
    return out


def _tube_manifest(env):
    """The fixed impedance-tube environment: one run (a sweep of frequencies, with the layers if there are any). The form's
    sweep start, stop and step give the number of frequencies. The form's objects are not used in the tube."""
    import tube_env
    errors = []
    fm = _Form(env)
    a = fm.num("freq_start", "Sweep start")
    b = fm.num("freq_stop", "Sweep stop")
    st = fm.num("freq_step", "Sweep step")
    src = fm.num("source_pa", "Source pressure")
    mm = fm.num("tube_mesh_mm", "Mesh size (mm)")
    from_mesh = str(env.get("tube_source", "builtin")) == "mesh"
    layers = [] if from_mesh else _parse_layers(env.get("tube_layers", ""), errors)
    errors += [{**e, "scope": "environment"} for e in fm.errors if not (from_mesh and e.get("field") == "tube_mesh_mm")]
    base = {"environment": tube_env.ENV_ID}
    series = str(env.get("series", "")).strip()
    n = None
    if None not in (a, b, st):
        if st <= 0:
            errors.append({"scope": "environment", "field": "freq_step", "message": "Sweep step must be above 0"})
        elif b < a:
            errors.append({"scope": "environment", "field": "freq_stop", "message": "Sweep stop must not be below the start"})
        else:
            q = (b - a) / st
            n = int(round(q)) + 1
            if abs(q - round(q)) > 1e-6 * max(1.0, q):
                errors.append({"scope": "environment", "field": "freq_step",
                               "message": f"the range {a:g} to {b:g} Hz is not a whole number of {st:g} Hz steps"})
                n = None
    if a is not None and b is not None and n is not None:
        base["freq_start"], base["freq_stop"], base["num_freq"] = a, b, n
    if src is not None:
        base["source_pa"] = src
    if mm is not None and not from_mesh:
        base["mesh_size_m"] = mm / 1000
    if from_mesh:
        mname, mmat = str(env.get("tube_mesh_name", "")).strip(), str(env.get("tube_mesh_material", "")).strip()
        if not mname:
            errors.append({"scope": "environment", "field": "tube_mesh_name", "message": "choose an uploaded mesh (or add one)"})
        if not mmat:
            errors.append({"scope": "environment", "field": "tube_mesh_material", "message": "choose the material of the sample"})
        if mname and mmat:
            base["mesh"] = {"name": mname, "material": mmat}
    if layers:
        lib = vm.load_library()
        if len(layers) == 1 and layers[0]["material"] != "air" and lib.get(layers[0]["material"], {}).get("kind") != "perforated_plate":
            base["sample"] = layers[0]                        # one foam layer: the simple form
        else:
            base["layers"] = layers
    if series:
        base["series"] = series
    if "num_freq" not in base:
        return {"runs": []}, errors
    ltag = "".join(f"{x['material']}_{x['thickness'] * 1000:g}mm_" for x in layers)
    if from_mesh and "mesh" in base:
        ltag = f"mesh_{base['mesh']['name']}_{base['mesh']['material']}_"
    run = {"name": f"impedance_tube_{ltag}{a:g}-{b:g}Hz_{n}pts", **base}
    return {"runs": [run]}, errors


def build_manifest_multi(environment, objects):
    """Environment plus a list of objects -> manifest with one run per object (or, in a frequency sweep, one run per
    object and frequency, object by object, frequency rising). Returns (manifest, form_errors).
    Each form error has a scope: "environment", "object" (with index) or "objects" (the list itself)."""
    env = dict(DEFAULT_ENV)
    if isinstance(environment, dict):
        env.update({k: v for k, v in environment.items() if k in ENV_KEYS})
    errors, runs, used = [], [], {}
    if str(env.get("environment_type", "box")) == "impedance_tube":
        return _tube_manifest(env)
    if not isinstance(objects, list):
        objects = []
    if not str(env.get("probes", "")).strip():
        # one shared probe set for every object, so results are comparable and the environment stays identical
        try:
            L, W, H = (float(env[k]) for k in ("L", "W", "H"))
            if all(math.isfinite(v) for v in (L, W, H)):
                env["probes"] = (f"behind {0.2 * L:g} {W / 2:g} {H / 2:g}\nfront {0.8 * L:g} {W / 2:g} {H / 2:g}\n"
                                 f"corner {0.1 * L:g} {0.1 * W:g} {0.1 * H:g}")
        except (TypeError, ValueError):
            pass
    sweep = str(env.get("frequency_mode", "single")) == "sweep"
    freqs = [None]
    if sweep:
        freqs = _sweep_frequencies(env, errors)
        if freqs is None:
            return {"runs": []}, errors
    if not objects:
        _, errs = build_manifest({**env, "frequency_hz": str(freqs[0]) if sweep else env.get("frequency_hz", "")})
        errors += [{**e, "scope": "environment"} for e in errs if e["field"] in ENV_KEYS]
        errors.append({"scope": "objects", "field": "", "message": "add at least one object"})
        return {"runs": []}, errors
    if len(objects) > MAX_RUNS:
        errors.append({"scope": "objects", "field": "", "message": f"at most {MAX_RUNS} objects in the form"})
        objects = objects[:MAX_RUNS]
    if len(objects) * len(freqs) > MAX_TOTAL_RUNS:
        errors.append({"scope": "environment", "field": "freq_step",
                       "message": f"{len(objects)} objects x {len(freqs)} frequencies = {len(objects) * len(freqs)} runs; "
                                  f"at most {MAX_TOTAL_RUNS} (use fewer objects or a larger step)"})
        return {"runs": []}, errors
    for i, o in enumerate(objects):
        o = o if isinstance(o, dict) else {}
        ofields = {k: v for k, v in o.items() if k in OBJECT_FORM_KEYS}
        explicit = str(o.get("name", "")).strip()
        base = None
        for fi, f in enumerate(freqs):
            flat = {**env, **ofields}
            if sweep:
                flat["frequency_hz"] = str(f)
                if base is None:                          # the object's name, without a frequency
                    base = explicit
                    if not explicit:                      # suggested names must be unique within the list
                        base = suggest_name({**DEFAULT_FORM, **flat}, with_freq=False)
                        used[base] = used.get(base, 0) + 1
                        if used[base] > 1:
                            base = f"{base}_{used[base]}"
                flat["name"] = f"{base}_{sweep_report.format_freq(f)}Hz"
            m, errs = build_manifest(flat)
            run = m["runs"][0]
            if sweep:
                run["group"] = base
            elif not explicit:
                name0 = run["name"]
                used[name0] = used.get(name0, 0) + 1
                if used[name0] > 1:
                    run["name"] = f"{name0}_{used[name0]}"
            if fi == 0:                                   # the same errors would repeat for every frequency
                for e in errs:
                    if e["field"] in ENV_KEYS:
                        if i == 0:                        # the environment is shared: report its errors once
                            errors.append({**e, "scope": "environment"})
                    else:
                        errors.append({**e, "scope": "object", "index": i})
            runs.append(run)
    return {"runs": runs}, errors


def preview(form):
    """form is {"environment": {...}, "objects": [{...}, ...]}. A flat one-object form is also accepted."""
    if isinstance(form, dict) and "objects" in form:
        env, objs = form.get("environment"), form.get("objects")
    else:
        env, objs = _split_flat(form)
    manifest, form_errors = build_manifest_multi(env, objs)
    if manifest["runs"]:
        report = validate(manifest)
    else:
        report = {"ok": False, "top": [], "runs": [], "errors": 0, "warnings": 0}
    if form_errors:
        report["ok"] = False
    return {"manifest": manifest, "form_errors": form_errors, "report": report}


# ---------------------------------------------------------------- running

_lock = threading.Lock()
_jobs = {}          # job_id -> dict
_active = None      # job_id currently running


def _stem(name):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


def _series_of(run):
    """The run's series name if it is a valid folder name, else ''. Checked again here because it becomes a path."""
    s = run.get("series") if isinstance(run, dict) else None
    return s if isinstance(s, str) and vm.SERIES_OK.match(s) else ""


def run_folder(series, stem):
    """Where a run's files live: runs/<series>/<stem>/ for a series, runs/<stem>/ otherwise."""
    return HERE / "runs" / series / stem if series else HERE / "runs" / stem


def _parse_json_objects(text):
    dec, i, out = json.JSONDecoder(), 0, []
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        try:
            obj, i = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            break
        out.append(obj)
    return out


def start_run(manifest, confirm_overwrite=False):
    """Run every run of the manifest, one after another (one subprocess each). With the GUI's environment plus
    objects form, that is one run per object in the same environment."""
    global _active
    if not isinstance(manifest, dict) or not isinstance(manifest.get("runs"), list):
        return {"ok": False, "error": 'manifest must be an object with a "runs" list'}
    if len(manifest["runs"]) > MAX_TOTAL_RUNS:
        return {"ok": False, "error": f"at most {MAX_TOTAL_RUNS} runs per manifest in the GUI"}
    report = validate(manifest)
    if not report["ok"]:
        return {"ok": False, "error": "the validator rejected the manifest; nothing was run", "report": report}
    exists = [r["run"] for r in report["runs"] if any(i["code"] == "RUN_FOLDER_EXISTS" for i in r["issues"])]
    if exists and not confirm_overwrite:
        return {"ok": False, "needs_overwrite_confirmation": True, "existing": exists, "report": report,
                "error": "a run folder with this name already exists; confirm to overwrite it"}
    with _lock:
        if _active and _jobs[_active]["state"] == "running":
            return {"ok": False, "error": "another run is in progress", "busy": _active}
        job_id = time.strftime("%Y%m%d_%H%M%S") + "_" + secrets.token_hex(2)
        d = JOBS_DIR / job_id
        d.mkdir(parents=True, exist_ok=False)
        mpath = d / "manifest.json"
        mpath.write_text(json.dumps(manifest, indent=2))
        series_names = {_series_of(r) for r in manifest["runs"]}
        if len(series_names) == 1 and next(iter(series_names)):        # one series: keep the manifest with its results
            sdir = HERE / "runs" / next(iter(series_names))
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "series_manifest.json").write_text(json.dumps(manifest, indent=2))
        ests = [(r["estimate"] or {"seconds": 60})["seconds"] for r in report["runs"]]
        limits = [int(min(MAX_TIMEOUT_S, max(900, 4 * e + 600))) for e in ests]   # a limit for each object's run
        job = {"id": job_id, "state": "running", "started": time.time(), "timeout_s": max(limits),
               "limits": limits, "runs": [r["run"] for r in report["runs"]], "run_defs": manifest["runs"],
               "estimate_s": round(sum(ests)), "manifest_path": str(mpath), "rows": [], "stderr": "",
               "returncodes": [], "done": 0, "current": report["runs"][0]["run"], "proc": None,
               "cancelled": False, "timed_out_runs": []}
        _jobs[job_id] = job
        _active = job_id
    threading.Thread(target=_run_job, args=(job, d), daemon=True).start()
    return {"ok": True, "job": job_id, "timeout_s": job["timeout_s"], "estimate_s": job["estimate_s"],
            "total": len(job["runs"])}


def _run_job(job, d):
    """Run the manifest's runs in order. Each run is its own run_box.py subprocess, so the page can show which
    object is running, results appear as each one finishes, and a failure in one does not stop the others."""
    try:
        for i, run in enumerate(job["run_defs"]):
            if job["cancelled"]:
                break
            name = job["runs"][i]
            job["current"] = name
            mpath = d / f"run_{i + 1}.json"
            mpath.write_text(json.dumps({"runs": [run]}, indent=2))
            out, err = d / f"stdout_{i + 1}.txt", d / f"stderr_{i + 1}.txt"
            timed_out = False
            with open(out, "w") as so, open(err, "w") as se:
                proc = subprocess.Popen([sys.executable, "-I", str(CODE / "run_box.py"), str(mpath)], cwd=HERE,
                                        stdin=subprocess.DEVNULL, stdout=so, stderr=se)
                job["proc"] = proc
                try:
                    proc.wait(timeout=job["limits"][i])
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    timed_out = True
            job["proc"] = None
            job["returncodes"].append(proc.returncode)
            rows = _parse_json_objects(out.read_text())
            if timed_out:
                job["timed_out_runs"].append(name)
            if not rows and not job["cancelled"]:      # nothing came back: still show the object as failed
                rows = [{"run": name, "status": "FAILED: no result" + (" (time limit reached)" if timed_out else "")}]
            job["rows"].extend(rows)
            job["stderr"] = (job["stderr"] + f"\n##### {name}\n" + err.read_text())[-8000:]
            if rows or not job["cancelled"]:        # an object cancelled part-way does not count as done
                job["done"] = i + 1
        _finish_sweeps(job, d)
        _finish_sweeps(job, d)
        ok = [rc == 0 for rc in job["returncodes"]]
        if job["cancelled"]:
            job["state"] = "cancelled"
        elif ok and all(ok):
            job["state"] = "done"
        elif any(ok):
            job["state"] = "partial"
        else:
            job["state"] = "failed"
    except Exception as e:  # keep the server alive whatever happens in a job
        job["state"], job["stderr"] = "failed", job["stderr"] + f"\n{type(e).__name__}: {e}"
    finally:
        job["finished"] = time.time()
        job["proc"] = None


def _finish_sweeps(job, d):
    """After the runs (also after a cancel): one CSV and plot per object for a frequency sweep. Never fails the job."""
    job["sweeps"] = []
    try:
        tube = [{"series": r.get("series") or "", "group": r["run"], "csv": Path(r["tube_csv"]), "plot": Path(r["tube_plot"]),
                 "runs": r.get("num_freq", 1), "ok": r.get("num_freq", 1)} for r in job["rows"] if r.get("tube_csv") and r.get("tube_plot")]
        if tube or any(r.get("group") for r in job["rows"]):
            written = tube + (sweep_report.write_all(job["rows"], HERE) if any(r.get("group") for r in job["rows"]) else [])
            job["sweeps"] = written
            plots = []
            for w in written:                                  # numbered in this order; job_status uses the same order
                for key in ("plot", "absorption_plot"):
                    if key in w:
                        plots.append(str(w[key]))
            (d / "sweeps.json").write_text(json.dumps({"plots": plots}))
    except Exception as e:
        job["stderr"] = job["stderr"] + f"\n##### sweep files\ncould not write them ({type(e).__name__}: {e})"


def sweep_plot_svg(job_id, i):
    """The i-th sweep plot of a job (see job_status "sweeps"). Returns (svg_text, None) or (None, error). Only files this
    job wrote, inside runs/, are served."""
    if not isinstance(job_id, str) or not JOB_ID_OK.match(job_id):
        return None, "bad job id"
    try:
        plots = json.loads((JOBS_DIR / job_id / "sweeps.json").read_text())["plots"]
        n = int(i)
        if n < 0:
            return None, "no such sweep plot"
        path = Path(plots[n]).resolve()
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None, "no such sweep plot"
    runs_root = (HERE / "runs").resolve()
    if path.suffix != ".svg" or runs_root not in path.parents or not path.is_file():
        return None, "no such sweep plot"
    return path.read_text(), None


def job_status(job_id):
    job = _jobs.get(job_id)
    if not job:
        return {"ok": False, "error": "unknown job"}
    now = job.get("finished") or time.time()
    out = {k: job[k] for k in ("id", "state", "runs", "estimate_s", "timeout_s", "returncodes", "stderr", "done",
                               "current")}
    out["total"] = len(job["runs"])
    sers = {_series_of(r) for r in job["run_defs"]}
    out["series"] = next(iter(sers)) if len(sers) == 1 else ""
    out["results_folder"] = str(HERE / "runs" / out["series"]) if out["series"] else str(HERE / "runs")
    out.update({"ok": True, "elapsed_s": round(now - job["started"], 1),
                "timed_out_runs": list(job["timed_out_runs"])})
    runs = {}
    try:
        for r in json.loads(Path(job["manifest_path"]).read_text())["runs"]:
            runs[r.get("name")] = r
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass
    out["rows"] = [_present_row(r, runs.get(r.get("run")), job["id"]) for r in job["rows"]]
    out["sweeps"] = []
    n_plot = 0                                            # plots are numbered in the order they were written
    for w in job.get("sweeps") or []:
        item = {"series": w.get("series", "")}
        for key in ("plot", "absorption_plot"):
            if key in w:
                item[key + "_url"] = f"/api/sweep_plot?job={quote(job['id'])}&i={n_plot}"
                n_plot += 1
        if "combined_csv" in w:
            item.update({"combined": True, "csv": str(w["combined_csv"]), "runs": w["runs"], "objects": w["objects"]})
        elif "compare" in w:
            item.update({"compare": w["compare"], "csv": str(w["csv"])})
        else:
            item.update({"group": w["group"], "csv": str(w["csv"]), "runs": w["runs"], "ok": w["ok"]})
        out["sweeps"].append(item)
    return out


def _view_origin(run):
    """Point at the middle of the object, for a ParaView slice origin. None if there is no object."""
    if not isinstance(run, dict):
        return None
    box, obj, slab = run.get("box", {}), run.get("object"), run.get("foam_slab")
    try:
        if obj and obj.get("type") in ("cylinder", "sphere"):
            return [float(v) for v in obj["center"]]
        if obj and obj.get("type") == "plate":
            return [float(obj["x0"]), box["W"] / 2, box["H"] / 2]
        if slab:
            return [float(slab["thickness"]) / 2, box["W"] / 2, box["H"] / 2]
    except (KeyError, TypeError, ValueError):
        return None
    return None


JOB_ID_OK = re.compile(r"^\d{8}_\d{6}_[0-9a-f]{4}$")


def plot_svg(job_id, run_name):
    """Pressure-magnitude plot for one foam-slab run of one GUI job. Returns (svg_text, None) or (None, error).
    Only runs named in that job's saved manifest are served, and only foam-slab runs (the pressure then depends on
    x alone, so every node lies on one curve; for other objects this plot would be meaningless)."""
    if not isinstance(job_id, str) or not JOB_ID_OK.match(job_id):
        return None, "bad job id"
    try:
        runs = json.loads((JOBS_DIR / job_id / "manifest.json").read_text())["runs"]
    except (OSError, ValueError, KeyError, TypeError):
        return None, "unknown job"
    run = next((r for r in runs if isinstance(r, dict) and r.get("name") == run_name), None)
    if run is None:
        return None, "run is not part of that job"
    slab = run.get("foam_slab")
    if not isinstance(slab, dict) or not isinstance(slab.get("thickness"), (int, float)):
        return None, "the plot is only available for foam-slab runs"
    if run.get("sources"):
        return None, "the plot is only valid for the plane-wave source (with point sources the pressure varies across the box)"
    stem, series = _stem(run_name), _series_of(run)
    if not (run_folder(series, stem) / "results_gmsh" / f"{stem}_result.msh").exists():
        return None, "no result file for this run (did it finish?)"
    import plot_slabs
    try:
        pts = plot_slabs.axis_profile(stem, series)
    except Exception as e:   # unreadable or incomplete result
        return None, f"could not read the result: {type(e).__name__}"
    if not pts:
        return None, "the result file has no data"
    return plot_slabs.render_svg([(run_name, pts, plot_slabs.COLORS[0])], foam_end=float(slab["thickness"])), None


def _present_row(row, run=None, job_id=None):
    """Headline fields plus every other field; paths for ParaView."""
    keep_first = ["run", "status", "solutionIsOkay", "max_abs_err_pa", "absorption_coefficient", "absorption_exact",
                  "absorption_error", "absorption_note", "tube_note", "flags", "validator_warnings",
                  "estimated_tets", "solve_time_s", "mesh_time_s"]
    head = {k: row[k] for k in keep_first if k in row}
    probes = {k: v for k, v in row.items() if k.startswith("probe_")}
    other = {k: v for k, v in row.items() if k not in head and k not in probes}
    stem = _stem(str(row.get("run", "")))
    series = _series_of(run) or (row.get("series") if isinstance(row.get("series"), str)
                                  and vm.SERIES_OK.match(row["series"]) else "")
    paths = {}
    folder = run_folder(series, stem)
    cfs = folder / "results_hdf5" / f"{stem}.cfs"
    if not cfs.exists() and (folder / "results_hdf5" / f"{stem}_f001.cfs").exists():
        cfs = folder / "results_hdf5" / f"{stem}_f001.cfs"        # impedance tube with layers: one file per frequency
    if cfs.exists():
        paths["run_folder"] = str(folder)
        paths["paraview_file"] = str(cfs)
        script = folder / f"{stem}_paraview.py"
        if script.exists():
            paths["paraview_script"] = str(script)
    if (cfs.exists() and job_id and isinstance(run, dict) and isinstance(run.get("foam_slab"), dict)
            and not run.get("sources")):     # the 1D plot is only valid for the plane-wave end-face source
        paths["plot_url"] = f"/api/plot?job={quote(job_id)}&run={quote(str(row.get('run', '')))}"
    origin = _view_origin(run)
    if origin:
        paths["paraview_slice_origin"] = (", ".join(f"{v:g}" for v in origin)
                                          + "  (a slice with Normal 0, 0, 1 cuts through the object)")
    return {"headline": head, "probes": probes, "other": other, "paths": paths}


def shutdown():
    """Called when the server stops: cancel the active run so no solver is left running with nobody watching."""
    job = _jobs.get(_active) if _active else None
    if job and job["state"] == "running":
        job["cancelled"] = True
        proc = job.get("proc")
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def cancel(job_id):
    job = _jobs.get(job_id)
    if not job or job["state"] != "running":
        return {"ok": False, "error": "no such running job"}
    job["cancelled"] = True
    proc = job.get("proc")
    if proc:
        proc.terminate()
    return {"ok": True}


def read_summary(limit=30):
    f = HERE / "summary.csv"
    if not f.exists():
        return {"rows": []}
    with f.open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    cols = ["timestamp", "series", "run", "status", "frequency_hz", "max_abs_err_pa", "solutionIsOkay", "flags"]
    # newest first; rows written before timestamps existed have a blank timestamp
    return {"rows": [{c: r.get(c, "") for c in cols} for r in rows[-limit:]][::-1], "total": len(rows)}
