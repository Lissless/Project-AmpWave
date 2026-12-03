#!/usr/bin/env python3
"""Manifest validator for Project Ampwave. Standard library only.

Usage:  python3 -I scripts/validate_manifest.py manifests/manifest.json [more.json ...]
Exit code 0 = no errors (warnings allowed), 1 = at least one error, 2 = file could not be read.

Reads a manifest and reports problems BEFORE anything is meshed or solved:
  ERROR   the run cannot be built or would mean something other than intended; run_box.py refuses it.
  WARNING the run can be built but a result may be misleading; it is shown and recorded, never hidden.
  INFO    extra facts (estimates) for the person setting the run up.
The validator never changes a manifest. The same checks are used by run_box.py before every run.
"""
import difflib, json, math, re, sys
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
NAME_OK = re.compile(r"^[A-Za-z0-9_.-]+$")
GROUP_OK = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")   # runs of one object across a frequency sweep share a group name
SERIES_OK = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")   # a folder name: no leading dot, at most 64 characters

# --- allowed keys (anything else is reported as a probable typo) ---
RUN_KEYS = {"name", "units", "box", "object", "foam_slab", "frequency_hz", "source_pa", "air", "mesh",
            "probes", "allow_large", "material_conjugate_diagnostic", "series", "sources", "group", "absorption"}
REQUIRED_RUN_KEYS = ["name", "units", "box", "frequency_hz", "air", "mesh"]   # plus source_pa or sources
SOURCE_KEYS = {"type", "position", "pressure_at_1m_pa", "phase_deg"}
MAX_SOURCES = 8
BOX_KEYS = {"L", "W", "H"}
AIR_KEYS = {"density", "bulk_modulus"}
MESH_KEYS = {"elements_per_quarter_wavelength", "edge_factor"}
OBJECT_KEYS = {
    "cylinder": ({"type", "axis", "center", "radius", "height", "material"},
                 ["type", "axis", "center", "radius", "height"]),
    "sphere": ({"type", "center", "radius", "material"}, ["type", "center", "radius"]),
    "plate": ({"type", "x0", "thickness", "hole_radius", "holes", "material", "local_size", "local_dist"},
              ["type", "x0", "thickness", "hole_radius", "holes"]),
}
FOAM_SLAB_KEYS = {"thickness", "material"}

# --- rough cost model, fitted to the runs in summary.csv (see README); orders of magnitude only ---
TETS_PER_SIZE3 = 0.203        # tets ~ volume / (0.203 * size^3)
SOLVE_S_AT_80K, SOLVE_EXP = 1.5, 1.8
WARN_TETS, ERROR_TETS = 300_000, 2_000_000


class Report:
    def __init__(self, run):
        self.run, self.issues = run, []

    def add(self, level, code, path, msg):
        self.issues.append({"level": level, "code": code, "path": path, "message": msg})

    def error(self, code, path, msg):
        self.add("error", code, path, msg)

    def warn(self, code, path, msg):
        self.add("warning", code, path, msg)

    def info(self, code, path, msg):
        self.add("info", code, path, msg)

    @property
    def errors(self):
        return [i for i in self.issues if i["level"] == "error"]

    @property
    def warnings(self):
        return [i for i in self.issues if i["level"] == "warning"]


def _suggest(key, allowed):
    m = difflib.get_close_matches(key, sorted(allowed), n=1, cutoff=0.6)
    return f' (did you mean "{m[0]}"?)' if m else ""


def _unknown_keys(rep, obj, allowed, path):
    for k in obj:
        if k not in allowed:
            rep.error("UNKNOWN_KEY", f"{path}.{k}".lstrip("."),
                      f'unknown key "{k}"{_suggest(k, allowed)}. Allowed: {", ".join(sorted(allowed))}')


def _num(rep, v, path, lo=None, hi=None, lo_incl=False):
    """Return float if v is a finite number in range, else report an error and return None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        rep.error("NOT_A_NUMBER", path, f"must be a number, got {type(v).__name__} ({v!r})")
        return None
    if not math.isfinite(v):
        rep.error("NOT_FINITE", path, f"must be finite, got {v!r}")
        return None
    if lo is not None and (v < lo if lo_incl else v <= lo):
        rep.error("OUT_OF_RANGE", path, f"must be {'>=' if lo_incl else '>'} {lo}, got {v}")
        return None
    if hi is not None and v > hi:
        rep.error("OUT_OF_RANGE", path, f"must be <= {hi}, got {v}")
        return None
    return float(v)


def _vec3(rep, v, path):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        rep.error("BAD_VECTOR", path, f"must be a list of 3 numbers [x, y, z], got {v!r}")
        return None
    out = [_num(rep, x, f"{path}[{i}]") for i, x in enumerate(v)]
    return None if None in out else out


def _vec2(rep, v, path):
    if not isinstance(v, (list, tuple)) or len(v) != 2:
        rep.error("BAD_VECTOR", path, f"must be a list of 2 numbers [y, z], got {v!r}")
        return None
    out = [_num(rep, x, f"{path}[{i}]") for i, x in enumerate(v)]
    return None if None in out else out


def load_library():
    """The built-in materials and the user's own (user_materials.py)."""
    import user_materials
    return user_materials.load_library()


def validate_run(run, lib, seen_names=None, run_root=None):
    """Validate one run dict. Returns a Report."""
    name = run.get("name", "<unnamed>") if isinstance(run, dict) else "<not an object>"
    rep = Report(name)
    if not isinstance(run, dict):
        rep.error("RUN_NOT_OBJECT", "", "each run must be a JSON object")
        return rep

    tube = "environment" in run
    if tube:
        import tube_env
        _unknown_keys(rep, run, tube_env.KEYS, "")
        for k in ("name", "environment", "freq_start", "freq_stop", "num_freq"):
            if k not in run:
                rep.error("MISSING_KEY", k, f'required key "{k}" is missing')
    else:
        _unknown_keys(rep, run, RUN_KEYS, "")
        for k in REQUIRED_RUN_KEYS:
            if k not in run:
                rep.error("MISSING_KEY", k, f'required key "{k}" is missing')

    # ---- series (optional): results go in runs/<series>/<name>/ instead of runs/<name>/ ----
    series = None
    if "series" in run:
        s = run["series"]
        if not isinstance(s, str) or not SERIES_OK.match(s):
            rep.error("BAD_SERIES", "series", "series must be 1 to 64 characters from A-Z a-z 0-9 _ . - and must "
                      f"not start with a dot or hyphen; got {s!r}")
        elif run_root is not None and (Path(run_root) / "runs" / s / "results_hdf5").exists():
            rep.error("SERIES_IS_RUN_FOLDER", "series",
                      f'runs/{s}/ is already the folder of a single run, not a series; choose another series name')
        else:
            series = s

    # ---- group (optional): the runs of one object across a frequency sweep ----
    if "group" in run and (not isinstance(run["group"], str) or not GROUP_OK.match(run["group"])):
        rep.error("BAD_GROUP", "group", "group must be 1 to 64 characters from A-Z a-z 0-9 _ . - and must not start "
                  f"with a dot or hyphen; got {run['group']!r}")

    # ---- name ----
    if "name" in run:
        n = run["name"]
        if not isinstance(n, str) or not n:
            rep.error("BAD_NAME", "name", "name must be a non-empty string")
        else:
            if not NAME_OK.match(n):
                rep.warn("NAME_SANITIZED", "name",
                         f'name "{n}" has characters outside A-Z a-z 0-9 _ . - ; files will use the sanitized name')
            if seen_names is not None:
                if n in seen_names:
                    rep.error("DUPLICATE_NAME", "name", f'name "{n}" is used by more than one run in this file')
                seen_names.add(n)
            stem = re.sub(r"[^A-Za-z0-9_.-]", "_", n)
            if stem in (".", ".."):
                rep.error("BAD_NAME", "name", f'name "{n}" would name a folder "{stem}"; choose a real name')
            elif run_root is not None and (Path(run_root) / "runs" / (series or "") / stem).exists():
                where = f"runs/{series}/{stem}/" if series else f"runs/{stem}/"
                rep.warn("RUN_FOLDER_EXISTS", "name",
                         f"{where} already exists and will be overwritten (the old summary.csv row is kept)")

    if tube:
        _validate_tube(rep, run)
        return rep

    # ---- units ----
    if "units" in run and run["units"] != "m":
        rep.error("UNITS", "units", f'units must be "m" (the solver is SI and nothing is converted), got {run["units"]!r}. '
                  "Convert every length to metres first (for example 40 mm = 0.04).")

    # ---- box ----
    box = run.get("box")
    L = W = H = None
    if isinstance(box, dict):
        _unknown_keys(rep, box, BOX_KEYS, "box")
        vals = {}
        for k in ("L", "W", "H"):
            if k not in box:
                rep.error("MISSING_KEY", f"box.{k}", f'box needs "{k}" (metres)')
            else:
                vals[k] = _num(rep, box[k], f"box.{k}", lo=0)
        L, W, H = vals.get("L"), vals.get("W"), vals.get("H")
        for k, v in vals.items():
            if v is not None and not (0.02 <= v <= 20):
                rep.warn("BOX_SIZE_UNUSUAL", f"box.{k}",
                         f"{v} m is outside 0.02 to 20 m; check the units (did you type millimetres or centimetres?)")
    elif "box" in run:
        rep.error("BAD_TYPE", "box", "box must be an object with L, W and H")

    # ---- air ----
    rho = K = None
    air = run.get("air")
    if isinstance(air, dict):
        _unknown_keys(rep, air, AIR_KEYS, "air")
        for k in AIR_KEYS:
            if k not in air:
                rep.error("MISSING_KEY", f"air.{k}", f'air needs "{k}"')
        rho = _num(rep, air["density"], "air.density", lo=0) if "density" in air else None
        K = _num(rep, air["bulk_modulus"], "air.bulk_modulus", lo=0) if "bulk_modulus" in air else None
        if rho is not None and not (0.5 <= rho <= 2.0):
            rep.warn("AIR_UNUSUAL", "air.density", f"{rho} kg/m3 is outside 0.5 to 2.0; expected about 1.2 for air")
        if K is not None and not (1.0e5 <= K <= 2.0e5):
            rep.warn("AIR_UNUSUAL", "air.bulk_modulus", f"{K} Pa is outside 1e5 to 2e5; expected about 1.4e5 for air")
    elif "air" in run:
        rep.error("BAD_TYPE", "air", "air must be an object with density and bulk_modulus")

    # ---- frequency, source ----
    f = _num(rep, run["frequency_hz"], "frequency_hz", lo=0) if "frequency_hz" in run else None
    # Two kinds of source: "source_pa" (plane wave from the end face x = L) or "sources" (point sources in the air).
    if "source_pa" in run and "sources" in run:
        rep.error("BOTH_SOURCES", "sources", 'use either "source_pa" (end-face source) or "sources" (point sources), '
                  "not both")
    elif "source_pa" not in run and "sources" not in run:
        rep.error("MISSING_KEY", "source_pa", 'a source is required: "source_pa" (end-face source) or "sources"')
    src = _num(rep, run["source_pa"], "source_pa", lo=0) if "source_pa" in run else None
    point_sources = "sources" in run

    # ---- mesh ----
    n_q = edge = None
    mesh = run.get("mesh")
    if isinstance(mesh, dict):
        _unknown_keys(rep, mesh, MESH_KEYS, "mesh")
        for k in MESH_KEYS:
            if k not in mesh:
                rep.error("MISSING_KEY", f"mesh.{k}", f'mesh needs "{k}"')
        n_q = _num(rep, mesh["elements_per_quarter_wavelength"], "mesh.elements_per_quarter_wavelength", lo=0) \
            if "elements_per_quarter_wavelength" in mesh else None
        edge = _num(rep, mesh["edge_factor"], "mesh.edge_factor", lo=0) if "edge_factor" in mesh else None
        if n_q is not None:
            if n_q < 4:
                rep.error("MESH_TOO_COARSE", "mesh.elements_per_quarter_wavelength",
                          f"{n_q} elements per quarter wavelength is too coarse to mean anything (minimum 4)")
            elif n_q < 10:
                rep.warn("BELOW_TEAM_RULE", "mesh.elements_per_quarter_wavelength",
                         f"{n_q} is below the team rule of 10 per quarter wavelength")
            elif n_q > 25:
                rep.warn("MESH_VERY_FINE", "mesh.elements_per_quarter_wavelength",
                         f"{n_q} per quarter wavelength is very fine and will be slow")
        if edge is not None and edge != 2.3:
            rep.warn("EDGE_FACTOR_CHANGED", "mesh.edge_factor",
                     f"{edge} differs from 2.3, the empirical value found on earlier geometries; "
                     "the longest-edge check after meshing still applies")
    elif "mesh" in run:
        rep.error("BAD_TYPE", "mesh", "mesh must be an object with elements_per_quarter_wavelength and edge_factor")

    # ---- derived physics (only if the basics are valid) ----
    c = size = target = None
    if None not in (rho, K, f, n_q, edge):
        c = math.sqrt(K / rho)
        target = c / f / (4 * n_q)
        size = target / edge
        if None not in (L, W, H):
            if point_sources:
                # closed rigid box (a room with hard walls): modes f = c/2 * sqrt((i/L)^2 + (j/W)^2 + (k/H)^2)
                res = sorted(c / 2 * math.sqrt((i / L) ** 2 + (j / W) ** 2 + (k / H) ** 2)
                             for i in range(0, 8) for j in range(0, 8) for k in range(0, 8) if (i, j, k) != (0, 0, 0))
            else:
                # rigid end at x = 0, pressure source at x = L: f_n = (2n-1) c / (4 L)
                res = [(2 * n - 1) * c / (4 * L) for n in range(1, 8)]
            near = min(res, key=lambda r: abs(f - r) / r)
            if abs(f - near) / near <= 0.02:
                rep.warn("NEAR_RESONANCE", "frequency_hz",
                         f"{f} Hz is within 2% of the empty-box resonance {near:.1f} Hz; results are very sensitive "
                         "to the mesh there (the manual study's 2579 Hz gave about 2x the theory value)"
                         + ("; the box has hard walls and no loss, so the response there is exaggerated"
                            if point_sources else ""))
            cuton = c / (2 * max(W, H))
            if f >= cuton and not point_sources:
                rep.warn("ABOVE_CUTON", "frequency_hz",
                         f"{f} Hz is at or above the cross-wise mode cut-on {cuton:.1f} Hz; the plane-wave "
                         "theory used for checks no longer holds")
            rep.info("DERIVED", "", f"c = {c:.2f} m/s, wavelength = {c / f:.3f} m, target edge = {target:.4f} m, "
                     f"mesh size setting = {size:.4f} m; empty-box resonances {', '.join(f'{r:.0f}' for r in res[:3])} Hz"
                     + ("" if point_sources else f"; cut-on {cuton:.0f} Hz"))

    # ---- object / foam slab ----
    obj, slab = run.get("object"), run.get("foam_slab")
    if obj is not None and slab is not None:
        rep.error("OBJECT_AND_SLAB", "object", 'use either "object" or "foam_slab" in one run, not both')
    foam_name, foam_vol, local_zone = None, 0.0, None
    foam_size = None
    if obj is not None and None not in (L, W, H):
        foam_name, foam_vol, local_zone = _validate_object(rep, obj, lib, L, W, H, size, run)
    if slab is not None and None not in (L, W, H):
        foam_name, foam_vol = _validate_slab(rep, slab, lib, L, W, H)

    # ---- foam range and foam mesh size ----
    if foam_name and f is not None and rho is not None and foam_name in lib and \
            lib[foam_name].get("kind") == "delany_bazley":
        sigma = lib[foam_name]["flow_resistivity_pa_s_m2"]
        X = rho * f / sigma
        if not (0.01 <= X <= 1.0):
            rep.warn("DELANY_BAZLEY_OUT_OF_RANGE", "frequency_hz",
                     f"X = rho0 f / sigma = {X:.4f} is outside the stated Delany-Bazley validity 0.01 to 1.0 for "
                     f"{foam_name} at {f} Hz; the foam model is unreliable here")
        rep.warn("FOAM_ILLUSTRATIVE", "object.material" if obj else "foam_slab.material",
                 f'{foam_name} uses an illustrative generic flow resistivity ({sigma} Pa.s/m2), not a measured '
                 "value; do not draw foam conclusions from it")
        if None not in (c, n_q, edge):
            try:
                if str(CODE) not in sys.path:
                    sys.path.insert(0, str(CODE))
                import run_box  # lazy: avoids a circular import
                props = run_box.db_properties(sigma, f, rho, c)
                foam_size = (2 * math.pi / props["k"].real) / (4 * n_q) / edge
            except Exception as e:  # pragma: no cover
                rep.warn("FOAM_SIZE_UNKNOWN", "", f"could not estimate foam mesh size: {e}")
    elif foam_name and f is not None and foam_name in lib and lib[foam_name].get("kind") == "tabulated":
        where = "object.material" if obj else "foam_slab.material"
        lo_f, hi_f = lib[foam_name]["f_min"], lib[foam_name]["f_max"]
        if isinstance(f, (int, float)) and not isinstance(f, bool) and not lo_f * (1 - 1e-9) <= f <= hi_f * (1 + 1e-9):
            rep.error("MATERIAL_FREQUENCY_RANGE", where,
                      f'the tables of "{foam_name}" cover {lo_f:g} to {hi_f:g} Hz but this run is at {f:g} Hz; nothing is extrapolated. '
                      "Change the frequency or add the material again with tables that cover it")
        else:
            rep.warn("TABLE_MATERIAL_NOT_CHECKED", where, f'"{foam_name}" comes from your own tables; Ampwave checks their form and the sign of the loss, '
                     "not that they describe a real material")
            if None not in (n_q, edge) and isinstance(f, (int, float)):
                try:
                    import user_materials
                    k = user_materials.box_properties(foam_name, f)["k"]
                    foam_size = (2 * math.pi / k.real) / (4 * n_q) / edge
                except Exception as e:  # pragma: no cover
                    rep.warn("FOAM_SIZE_UNKNOWN", "", f"could not estimate foam mesh size: {e}")

    # ---- probes ----
    _validate_probes(rep, run.get("probes"), obj, slab, L, W, H)
    if point_sources:
        _validate_sources(rep, run["sources"], run.get("probes"), obj, slab, L, W, H, size)
    if "absorption" in run:
        _validate_absorption(rep, run, L, W, H, f, c, size)

    # ---- cost estimate ----
    if None not in (L, W, H, size):
        V = L * W * H
        tets = (V - foam_vol) / (TETS_PER_SIZE3 * size ** 3)
        if foam_vol and foam_size:
            tets += foam_vol / (TETS_PER_SIZE3 * foam_size ** 3)
        if local_zone:
            zone_v, loc = local_zone
            tets += zone_v / (TETS_PER_SIZE3 * loc ** 3) - zone_v / (TETS_PER_SIZE3 * size ** 3)
        tets = int(tets)
        secs = SOLVE_S_AT_80K * (tets / 80_000) ** SOLVE_EXP
        if foam_name:
            secs *= 1.5   # complex-valued foam region solves slower per tet (about 1.0 to 1.9x seen)
        rep.info("ESTIMATE", "", f"estimated about {tets:,} tetrahedra and about {secs:.0f} s to solve "
                 "(rough: fitted to earlier runs on this machine, expect up to a factor of about 2)")
        if tets > ERROR_TETS and not run.get("allow_large"):
            rep.error("TOO_LARGE", "mesh", f"estimated {tets:,} tetrahedra (over {ERROR_TETS:,}); coarsen the mesh, "
                      'or set "allow_large": true if this is intended')
        elif tets > WARN_TETS:
            rep.warn("LARGE_RUN", "mesh", f"estimated {tets:,} tetrahedra, about {secs:.0f} s or more to solve")
        rep.estimate = {"tets": tets, "seconds": secs}

    if run.get("material_conjugate_diagnostic"):
        rep.warn("DIAGNOSTIC_ON", "material_conjugate_diagnostic",
                 "this flips the sign of the foam's imaginary parts; results are wrong on purpose (test use only)")
    return rep


def _validate_stack(rep, items, key, run):
    """The layers in the impedance tube ("sample" is a list of one). Returns True when every layer is usable. Every material of a
    layer except air is a name from the materials library: a foam, a table material or a perforated plate."""
    import tube_env
    if key == "layers" and (not isinstance(items, list) or not 1 <= len(items) <= tube_env.MAX_LAYERS):
        rep.error("BAD_LAYERS", "layers", f'"layers" must be a list of 1 to {tube_env.MAX_LAYERS} layers, front (microphone side) to back (far end)')
        return False
    lib = load_library()
    foam_kinds = ("delany_bazley", "tabulated")
    names_ok = sorted(k for k, v in lib.items() if isinstance(v, dict) and (v.get("kind") in foam_kinds or (key == "layers" and v.get("kind") == "perforated_plate")))
    ok, total, n_foam = True, 0.0, 0
    for i, sm in enumerate(items):
        path = key if key == "sample" else f"layers[{i}]"
        if not isinstance(sm, dict):
            rep.error("BAD_TYPE", path, 'a layer must be an object with "material" and "thickness"')
            ok = False
            continue
        _unknown_keys(rep, sm, tube_env.SAMPLE_KEYS, path)
        for k in ("material", "thickness"):
            if k not in sm:
                rep.error("MISSING_KEY", f"{path}.{k}", f'a layer needs "{k}"')
                ok = False
        m = sm.get("material")
        entry = lib.get(m) if isinstance(m, str) else None
        plate = key == "layers" and isinstance(entry, dict) and entry.get("kind") == "perforated_plate"
        if plate:
            n_foam += 1
            if "thickness" in sm:
                lo_t, hi_t = tube_env.PLATE_THICKNESS_RANGE_M
                if _num(rep, sm["thickness"], f"{path}.thickness", lo=lo_t, hi=hi_t, lo_incl=True) is None:
                    ok = False
                elif sm["thickness"] < tube_env.PLATE_MIN_REGION_M:
                    rep.warn("PLATE_MODELLED_THICKER", f"{path}.thickness",
                             f"a plate thinner than {tube_env.PLATE_MIN_REGION_M * 1000:g} mm is modelled as a {tube_env.PLATE_MIN_REGION_M * 1000:g} mm layer "
                             "with the same transfer impedance (the model error is small; see the README)")
            rep.warn("PLATE_NOT_CHECKED", path, "the perforated-plate loss model has not been checked against measurements; the end-correction constants "
                     "differ between sources (see perforate.py)")
        elif "material" in sm:
            if key == "layers" and m == "air":
                pass
            elif m == "perforated_plate":
                rep.error("UNKNOWN_MATERIAL", f"{path}.material",
                          'a perforated plate is a material of the materials library now: add one in the Materials library panel (hole diameter and perforation) '
                          "and use its name here; the thickness stays in the layer")
                ok = False
            elif not isinstance(m, str) or m not in lib or lib[m].get("kind") not in foam_kinds:
                rep.error("UNKNOWN_MATERIAL", f"{path}.material",
                          f"layer material must be a name from the materials library ({', '.join(names_ok)})" + (' or "air" (a gap)' if key == "layers" else ""))
                ok = False
            else:
                n_foam += 1
                if lib[m].get("kind") == "tabulated":                    # the tables must cover every frequency of the run
                    f0, f1 = run.get("freq_start"), run.get("freq_stop")
                    if isinstance(f0, (int, float)) and isinstance(f1, (int, float)) and not isinstance(f0, bool) and not isinstance(f1, bool):
                        lo_f, hi_f = lib[m]["f_min"], lib[m]["f_max"]
                        if f0 < lo_f * (1 - 1e-9) or f1 > hi_f * (1 + 1e-9):
                            rep.error("MATERIAL_FREQUENCY_RANGE", f"{path}.material",
                                      f'the tables of "{m}" cover {lo_f:g} to {hi_f:g} Hz but the sweep is {f0:g} to {f1:g} Hz; nothing is extrapolated. '
                                      "Narrow the sweep or add the material again with tables that cover it")
                            ok = False
                    rep.warn("TABLE_MATERIAL_NOT_CHECKED", path, f'"{m}" comes from your own tables; Ampwave checks their form and the sign of the loss, '
                             "not that they describe a real material")
        if "thickness" in sm:
            tt = _num(rep, sm["thickness"], f"{path}.thickness", lo=0)
            if tt is None:
                ok = False
            else:
                total += max(tt, tube_env.PLATE_MIN_REGION_M) if plate else tt
                if sm.get("material") != "air" and not plate and tt < 3 * tube_env.mesh_size(run):
                    rep.warn("SAMPLE_THIN_FOR_MESH", f"{path}.thickness",
                             f"the layer is under 3 mesh sizes thick ({tt * 1000:g} mm against {tube_env.mesh_size(run) * 1000:g} mm); use a smaller mesh size")
    tmax = tube_env.max_sample_thickness()
    if ok and total > tmax:
        rep.error("SAMPLE_TOO_THICK", "layers" if key == "layers" else "sample.thickness",
                  f"{total * 1000:g} mm in all leaves less than {tube_env.SAMPLE_CLEARANCE_M * 1000:g} mm of air in front of the nearer microphone; "
                  f"the most this tube takes is {tmax * 1000:.0f} mm")
        ok = False
    if ok and key == "layers" and n_foam == 0:
        rep.error("NO_FOAM_LAYER", "layers", "the layers hold only air; add a foam layer, or leave the tube empty")
        ok = False
    if ok and isinstance(run.get("num_freq"), int) and run["num_freq"] > tube_env.MAX_SAMPLE_FREQUENCIES:
        rep.error("BAD_NUM_FREQ", "num_freq", f"with a sample each frequency is its own solve; at most {tube_env.MAX_SAMPLE_FREQUENCIES} frequencies")
        ok = False
    return ok


def _validate_tube(rep, run):
    """The fixed impedance-tube environment: only the frequency range and the inlet pressure can be chosen."""
    import tube_env
    if run.get("environment") != tube_env.ENV_ID:
        rep.error("UNKNOWN_ENVIRONMENT", "environment",
                  f'unknown environment {run.get("environment")!r}; the only fixed environment is "{tube_env.ENV_ID}"')
        return
    a = _num(rep, run.get("freq_start"), "freq_start", lo=0) if "freq_start" in run else None
    b = _num(rep, run.get("freq_stop"), "freq_stop", lo=0) if "freq_stop" in run else None
    n = None
    if "num_freq" in run:
        v = run["num_freq"]
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= tube_env.MAX_FREQUENCIES:
            rep.error("BAD_NUM_FREQ", "num_freq", f"num_freq must be a whole number from 1 to {tube_env.MAX_FREQUENCIES}, got {v!r}")
        else:
            n = v
    if "source_pa" in run:
        _num(rep, run["source_pa"], "source_pa", lo=0)
    if "mesh_size_m" in run:
        lo_h, hi_h = tube_env.MESH_SIZE_RANGE_M
        _num(rep, run["mesh_size_m"], "mesh_size_m", lo=lo_h, hi=hi_h, lo_incl=True)
    sample_ok = False
    mesh_ok = False
    if "mesh" in run:                                   # the user's own mesh of the tube with the sample in it (mesh_tube.py)
        if any(k in run for k in ("sample", "layers", "mesh_size_m")):
            rep.error("MESH_WITH_BUILT_IN", "mesh",
                      'a run on an uploaded mesh has no "sample", "layers" or "mesh_size_m": the mesh holds the sample and the element size')
        else:
            mesh_ok = _validate_mesh(rep, run)
    elif "sample" in run and "layers" in run:
        rep.error("SAMPLE_AND_LAYERS", "layers", 'use either "sample" (one foam layer) or "layers" (a list), not both')
    elif "sample" in run or "layers" in run:
        key = "sample" if "sample" in run else "layers"
        items = [run["sample"]] if key == "sample" else run["layers"]
        sample_ok = _validate_stack(rep, items, key, run)
    if a is not None and b is not None:
        if b < a:
            rep.error("OUT_OF_RANGE", "freq_stop", f"freq_stop ({b:g}) must not be below freq_start ({a:g})")
        elif n is not None:
            if n == 1 and b != a:
                rep.error("BAD_NUM_FREQ", "num_freq", "one frequency needs freq_start equal to freq_stop")
            if n > 1 and b == a:
                rep.error("BAD_NUM_FREQ", "num_freq", "several frequencies need freq_stop above freq_start")
        lo, hi, cut = tube_env.limits_hz()
        top = min(hi, cut)
        if a < lo:
            rep.warn("BELOW_VALID_BAND", "freq_start",
                     f"below {lo:.0f} Hz the microphone spacing is under 0.05 wavelengths: absorption values are sensitive to small errors")
        if b > top:
            why = "the tube is no longer a plane-wave tube (cut-on)" if cut <= hi else "microphone spacing exceeds 0.45 wavelengths"
            rep.warn("ABOVE_VALID_BAND", "freq_stop", f"above {top:.0f} Hz {why}: absorption values are not reliable")
    if n is not None and not rep.errors and "mesh" in run and mesh_ok:
        est = tube_env.estimate(run)
        rep.estimate = est
        rep.info("TUBE_MESH_INFO", "mesh", f"the uploaded mesh has {est['nodes']:,} nodes and {est['tets']:,} hexahedra; the whole sweep of {n} frequencies is one solve "
                 f"(about {est['seconds']:.0f} s)")
    elif n is not None and not rep.errors and "mesh" not in run and ("sample" not in run and "layers" not in run or sample_ok):
        est = tube_env.estimate(run)
        rep.estimate = est
        if est["tets"] > ERROR_TETS and not run.get("allow_large"):
            rep.error("TOO_MANY_ELEMENTS", "mesh_size_m", f"about {est['tets']:,} elements; the limit is {ERROR_TETS:,}. Use a larger mesh size")
        elif est["tets"] > WARN_TETS:
            rep.warn("LARGE_MESH", "mesh_size_m", f"about {est['tets']:,} elements; the run will be slow (about {est['seconds'] / 60:.0f} min)")
        if b is not None and (tube_env.speed_of_sound() / b) / tube_env.mesh_size(run) < 20:
            rep.warn("MESH_COARSE_FOR_FREQUENCY", "mesh_size_m",
                     f"at {b:g} Hz the wavelength is only {tube_env.speed_of_sound() / b / tube_env.mesh_size(run):.0f} mesh sizes; "
                     "pressures near resonances will be inaccurate (an empty tube has no loss). Use a smaller mesh size")
        rep.info("TUBE_MESH_INFO", "environment",
                 f"about {est['tets']:,} elements from a mesh size of {tube_env.mesh_size(run) * 1000:g} mm; "
                 + (f"with a sample each of the {n} frequencies is its own solve on this mesh" if sample_ok
                    else f"the sweep is one openCFS solve for all {n} frequencies"))
    if "mesh" in run:
        pass
    elif "sample" not in run and "layers" not in run:
        rep.info("TUBE_EMPTY", "environment", "the tube is EMPTY: the absorption comes out 0 (true for any lossless tube, so it is not a test); "
                 "the microphone pressures are compared with the exact standing wave")
    elif sample_ok:
        rep.info("TUBE_SAMPLE", "sample", "foam values are illustrative, not measured; the absorption is compared with the exact "
                 "value for the same Delany-Bazley layer on a rigid end (a check of the finite-element result, not of the foam)")


MESH_KEYS_TUBE = {"name", "material"}


def _validate_mesh(rep, run):
    """A run on an uploaded mesh: {"mesh": {"name": a mesh of the mesh library, "material": a foam or a table material of the materials
    library}}. Returns True when the mesh and the material are usable for this sweep."""
    import mesh_tube
    mo = run["mesh"]
    if not isinstance(mo, dict):
        rep.error("BAD_TYPE", "mesh", 'must be an object with "name" (a mesh from the mesh library) and "material"')
        return False
    _unknown_keys(rep, mo, MESH_KEYS_TUBE, "mesh")
    ok = True
    for k in ("name", "material"):
        if k not in mo:
            rep.error("MISSING_KEY", f"mesh.{k}", f'"mesh" needs "{k}"')
            ok = False
    if not ok:
        return False
    mt = mesh_tube.meta(mo["name"]) if isinstance(mo["name"], str) else None
    if mt is None:
        names = [m["name"] for m in mesh_tube.describe()]
        rep.error("UNKNOWN_MESH", "mesh.name", f'no mesh named {mo["name"]!r} in the mesh library' + (f" (there is: {', '.join(names)})" if names else "; add one first"))
        ok = False
    lib = load_library()
    m = mo["material"]
    entry = lib.get(m) if isinstance(m, str) else None
    names_ok = sorted(k for k, v in lib.items() if isinstance(v, dict) and v.get("kind") in ("delany_bazley", "tabulated"))
    if not isinstance(entry, dict) or entry.get("kind") not in ("delany_bazley", "tabulated"):
        why = " (a perforated plate is a thin layer, not a volume)" if isinstance(entry, dict) and entry.get("kind") == "perforated_plate" else ""
        rep.error("UNKNOWN_MATERIAL", "mesh.material", f"the sample material must be a foam or a table material of the materials library ({', '.join(names_ok)}){why}")
        ok = False
    elif entry.get("kind") == "tabulated":
        f0, f1 = run.get("freq_start"), run.get("freq_stop")
        if isinstance(f0, (int, float)) and isinstance(f1, (int, float)) and not isinstance(f0, bool) and not isinstance(f1, bool):
            if f0 < entry["f_min"] * (1 - 1e-9) or f1 > entry["f_max"] * (1 + 1e-9):
                rep.error("MATERIAL_FREQUENCY_RANGE", "mesh.material",
                          f'the tables of "{m}" cover {entry["f_min"]:g} to {entry["f_max"]:g} Hz but the sweep is {f0:g} to {f1:g} Hz; nothing is extrapolated. '
                          "Narrow the sweep or add the material again with tables that cover it")
                ok = False
        rep.warn("TABLE_MATERIAL_NOT_CHECKED", "mesh.material", f'"{m}" comes from your own tables; Ampwave checks their form and the sign of the loss, '
                 "not that they describe a real material")
    elif entry.get("kind") == "delany_bazley":
        rep.info("TUBE_SAMPLE", "mesh.material", "foam values are illustrative, not measured")
    if mt is None:
        return False
    try:
        mesh_tube.cdb_path(mo["name"])
    except mesh_tube.MeshError as e:
        rep.error("MESH_CHANGED", "mesh.name", str(e))
        return False
    s = mt["summary"]
    for w in mt.get("warnings", []):
        rep.warn(w["code"], "mesh.name", w["message"])
    f1 = run.get("freq_stop")
    if ok and isinstance(f1, (int, float)) and not isinstance(f1, bool) and f1 > 0 and entry:
        try:
            rho, K, _ = mesh_tube.properties(m, min(f1, entry.get("f_max", f1)))
            import cmath
            k = 2 * math.pi * f1 * cmath.sqrt(rho / K)
            import tube_env
            lam_s = 2 * math.pi / abs(k.real) if k.real else float("inf")
            per_s, per_a = lam_s / s["edge_sample_max_m"], (tube_env.speed_of_sound() / f1) / s["edge_air_max_m"]
            if min(per_s, per_a) < mesh_tube.MIN_ELEMENTS_PER_WAVELENGTH:
                rep.warn("MESH_COARSE_FOR_FREQUENCY", "mesh.name",
                         f"at {f1:g} Hz the longest element edge is {per_s:.1f} wavelengths of the sample and {per_a:.1f} of the air per element "
                         f"(below {mesh_tube.MIN_ELEMENTS_PER_WAVELENGTH} the result near that frequency is less accurate); the mesh is the user's, so only a finer mesh or a lower top frequency helps")
        except Exception:
            pass
    if not s.get("exact_available"):
        rep.info("MESH_NO_EXACT", "mesh.name", "no exact layer value for this sample: " + s.get("no_exact_reason", ""))
    else:
        rep.info("TUBE_SAMPLE", "mesh.name", f'sample {s["sample_thickness_m"] * 1000:g} mm thick, flat-faced; the absorption is compared with the exact layer value')
    return ok


def _material(rep, m, lib, path, allow_foam=True):
    m = "rigid" if m is None else m
    if not isinstance(m, str):
        rep.error("BAD_MATERIAL", path, "material must be a string")
        return None
    if m not in lib:
        rep.error("UNKNOWN_MATERIAL", path, f'material "{m}" is not in materials_library.json'
                  f'{_suggest(m, [k for k in lib if not k.startswith("_")])}. Available: '
                  f'{", ".join(k for k in lib if not k.startswith("_"))}')
        return None
    kind = lib[m].get("kind")
    if kind == "perforated_plate":
        rep.error("PLATE_MATERIAL_NOT_FOR_THE_BOX", path,
                  f'"{m}" is a perforated-plate material, which is a layer of the impedance tube; the box has its own perforated-plate object (type "plate", rigid)')
        return None
    is_foam = kind in ("delany_bazley", "tabulated")     # a built-in foam or a material the user added from tables
    if is_foam and not allow_foam:
        rep.error("FOAM_NOT_SUPPORTED", path, "foam is supported for the cylinder, sphere and foam slab only")
        return None
    return m if is_foam else None   # returns the foam name, or None for rigid


def _validate_object(rep, obj, lib, L, W, H, size, run):
    """Returns (foam_name or None, foam_volume, local_zone or None)."""
    if not isinstance(obj, dict):
        rep.error("BAD_TYPE", "object", "object must be a JSON object")
        return None, 0.0, None
    t = obj.get("type")
    if t not in OBJECT_KEYS:
        rep.error("UNKNOWN_OBJECT_TYPE", "object.type", f'type must be one of cylinder, sphere, plate; got {t!r}'
                  f'{_suggest(str(t), OBJECT_KEYS)}')
        return None, 0.0, None
    allowed, required = OBJECT_KEYS[t]
    _unknown_keys(rep, obj, allowed, "object")
    for k in required:
        if k not in obj:
            rep.error("MISSING_KEY", f"object.{k}", f'a {t} needs "{k}"')
    foam = _material(rep, obj.get("material"), lib, "object.material", allow_foam=(t != "plate"))
    foam_vol, zone = 0.0, None
    margin = 2 * size if size else 0.0

    def unresolved(dim, what):
        if size and dim < 2 * size:
            rep.warn("FEATURE_UNRESOLVED", "object",
                     f"{what} {dim:.4f} m is less than 2 mesh sizes ({2 * size:.4f} m): only a coarse shape is "
                     "meshed. Fine as a negligible-object control, not for a real result")

    if t in ("cylinder", "sphere"):
        r = _num(rep, obj["radius"], "object.radius", lo=0) if "radius" in obj else None
        ctr = _vec3(rep, obj["center"], "object.center") if "center" in obj else None
        h = None
        if t == "cylinder":
            if obj.get("axis") != "z":
                rep.error("AXIS_UNSUPPORTED", "object.axis", f'only axis "z" is supported, got {obj.get("axis")!r}')
            h = _num(rep, obj["height"], "object.height", lo=0) if "height" in obj else None
        if r is not None and ctr is not None and (t == "sphere" or h is not None):
            hz = (h / 2) if t == "cylinder" else r
            lo = [ctr[0] - r, ctr[1] - r, ctr[2] - hz]
            hi = [ctr[0] + r, ctr[1] + r, ctr[2] + hz]
            if min(lo) <= 0 or hi[0] >= L or hi[1] >= W or hi[2] >= H:
                rep.error("OBJECT_OUTSIDE_BOX", "object",
                          f"the {t} (extent x {lo[0]:.3f} to {hi[0]:.3f}, y {lo[1]:.3f} to {hi[1]:.3f}, "
                          f"z {lo[2]:.3f} to {hi[2]:.3f} m) is not fully inside the box ({L} x {W} x {H} m)")
            else:
                gaps = [lo[0], L - hi[0], lo[1], W - hi[1], lo[2], H - hi[2]]
                if size and min(gaps) < margin:
                    rep.warn("OBJECT_NEAR_WALL", "object",
                             f"the {t} is {min(gaps):.3f} m from a wall, less than 2 mesh sizes ({margin:.3f} m)")
            unresolved(2 * r, "diameter")
            if t == "cylinder":
                unresolved(h, "height")
            # the foam mesh-size field is a box around the object plus a 0.03 m transition (see templates)
            foam_vol = ((2 * r + 0.06) * (2 * r + 0.06) * ((h if t == "cylinder" else 2 * r) + 0.06)) if foam else 0.0
    else:  # plate
        x0 = _num(rep, obj["x0"], "object.x0", lo=0) if "x0" in obj else None
        th = _num(rep, obj["thickness"], "object.thickness", lo=0) if "thickness" in obj else None
        a = _num(rep, obj["hole_radius"], "object.hole_radius", lo=0) if "hole_radius" in obj else None
        holes = obj.get("holes")
        hl = []
        if holes is not None:
            if not isinstance(holes, list) or not holes:
                rep.error("BAD_HOLES", "object.holes", "holes must be a non-empty list of [y, z] positions")
            else:
                for i, hpos in enumerate(holes):
                    v = _vec2(rep, hpos, f"object.holes[{i}]")
                    if v:
                        hl.append(v)
        if x0 is not None and th is not None and not (th / 2 + 1e-3 < x0 < L - th / 2 - 1e-3):
            rep.error("PLATE_OUTSIDE_BOX", "object.x0",
                      f"the plate (x {x0 - th / 2:.3f} to {x0 + th / 2:.3f} m) must lie inside 0 to {L} m "
                      "and clear of both ends")
        if a is not None and W and H:
            for i, (hy, hz) in enumerate(hl):
                if not (a < hy < W - a and a < hz < H - a):
                    rep.error("HOLE_OUTSIDE_PLATE", f"object.holes[{i}]",
                              f"hole at y={hy}, z={hz} with radius {a} is not fully inside the plate ({W} x {H} m)")
            for i in range(len(hl)):
                for j in range(i + 1, len(hl)):
                    if math.dist(hl[i], hl[j]) <= 2 * a:
                        rep.error("HOLES_OVERLAP", "object.holes", f"holes {i} and {j} overlap")
        for k in ("local_size", "local_dist"):
            if k in obj:
                _num(rep, obj[k], f"object.{k}", lo=0)
        if a is not None and th is not None and hl and W and H:
            phi = len(hl) * math.pi * a * a / (W * H)
            rep.info("PLATE", "object", f"open area ratio {100 * phi:.1f}%")
            if phi >= 1:
                rep.error("PLATE_NO_SOLID", "object", "the holes remove the whole plate")
            elif phi > 0.5:
                rep.warn("PLATE_MOSTLY_OPEN", "object",
                         f"open area {100 * phi:.0f}% is above 50%; the lumped plate model's end correction "
                         "is set to zero there and the plate has little effect")
            loc = obj.get("local_size", min(th / 2, a / 3))
            dist = obj.get("local_dist", 0.05)
            if isinstance(loc, (int, float)) and loc > 0:
                # the plate has its own local refinement, so judge its features against that size
                if th < 2 * loc:
                    rep.warn("FEATURE_UNRESOLVED", "object", f"plate thickness {th:.4f} m is less than 2 local "
                             f"mesh sizes ({2 * loc:.4f} m): fewer than 2 elements through the plate")
                if 2 * a < 4 * loc:
                    rep.warn("FEATURE_UNRESOLVED", "object", f"hole diameter {2 * a:.4f} m is less than 4 local "
                             f"mesh sizes ({4 * loc:.4f} m): holes are only coarsely meshed")
            if isinstance(loc, (int, float)) and isinstance(dist, (int, float)) and loc > 0:
                zone = (W * H * (th + 2 * dist), float(loc))
            rep.warn("RESONANCE_CHECK_EMPTY_BOX", "frequency_hz",
                     "a plate shifts the resonances a lot; the resonance and cut-on checks use the empty box "
                     "and are not reliable for plate runs")
    return foam, foam_vol, zone


def _validate_slab(rep, slab, lib, L, W, H):
    if not isinstance(slab, dict):
        rep.error("BAD_TYPE", "foam_slab", "foam_slab must be an object with thickness and material")
        return None, 0.0
    _unknown_keys(rep, slab, FOAM_SLAB_KEYS, "foam_slab")
    for k in FOAM_SLAB_KEYS:
        if k not in slab:
            rep.error("MISSING_KEY", f"foam_slab.{k}", f'foam_slab needs "{k}"')
    d = _num(rep, slab["thickness"], "foam_slab.thickness", lo=0) if "thickness" in slab else None
    if d is not None and d >= L:
        rep.error("SLAB_TOO_THICK", "foam_slab.thickness", f"thickness {d} m must be less than the box length {L} m")
        d = None
    name = _material(rep, slab.get("material"), lib, "foam_slab.material")
    if "material" in slab and slab["material"] in lib and name is None and \
            lib[slab["material"]].get("kind") not in ("delany_bazley", "tabulated", "perforated_plate"):
        rep.error("SLAB_NOT_FOAM", "foam_slab.material", "a foam_slab needs a foam material, not rigid")
    return name, (min(d + 0.03, L) * W * H if d else 0.0)   # slab plus the 0.03 m field transition


def _validate_probes(rep, probes, obj, slab, L, W, H):
    if probes is None:
        return
    if not isinstance(probes, dict):
        rep.error("BAD_TYPE", "probes", 'probes must be an object: {"name": [x, y, z], ...}')
        return
    if len(probes) > 20:
        rep.error("TOO_MANY_PROBES", "probes", f"{len(probes)} probes (maximum 20)")
    for pname, pos in probes.items():
        if not re.match(r"^[A-Za-z0-9_]+$", str(pname)):
            rep.error("BAD_PROBE_NAME", f"probes.{pname}", "probe names may use only letters, digits and _")
        v = _vec3(rep, pos, f"probes.{pname}")
        if not v or None in (L, W, H):
            continue
        x, y, z = v
        if not (0 <= x <= L and 0 <= y <= W and 0 <= z <= H):
            rep.error("PROBE_OUTSIDE_BOX", f"probes.{pname}", f"[{x}, {y}, {z}] is outside the box ({L} x {W} x {H} m)")
            continue
        if isinstance(obj, dict) and _is_solid(obj) and _inside_object(obj, v):
            rep.error("PROBE_INSIDE_OBJECT", f"probes.{pname}",
                      f"[{x}, {y}, {z}] is inside the rigid object, where there is no air; "
                      "the probe would snap to the object's surface")


def _validate_sources(rep, sources, probes, obj, slab, L, W, H, size):
    """Point sources in the air. Only the checks that stop a run failing: inside the box, not inside an object or
    foam, not on top of each other. A closed rigid box (hard walls, no loss) is accepted as the room."""
    if not isinstance(sources, list) or not sources:
        rep.error("BAD_SOURCES", "sources", '"sources" must be a non-empty list of point sources')
        return
    if len(sources) > MAX_SOURCES:
        rep.error("TOO_MANY_SOURCES", "sources", f"{len(sources)} sources (maximum {MAX_SOURCES})")
    pos_ok = []
    for i, s in enumerate(sources):
        path = f"sources[{i}]"
        if not isinstance(s, dict):
            rep.error("BAD_TYPE", path, "each source must be an object")
            continue
        _unknown_keys(rep, s, SOURCE_KEYS, path)
        if s.get("type") != "point":
            rep.error("SOURCE_TYPE", f"{path}.type", f'source type must be "point", got {s.get("type")!r}')
        for k in ("position", "pressure_at_1m_pa"):
            if k not in s:
                rep.error("MISSING_KEY", f"{path}.{k}", f'a point source needs "{k}"')
        _num(rep, s["pressure_at_1m_pa"], f"{path}.pressure_at_1m_pa", lo=0) if "pressure_at_1m_pa" in s else None
        if "phase_deg" in s:
            _num(rep, s["phase_deg"], f"{path}.phase_deg")
        v = _vec3(rep, s["position"], f"{path}.position") if "position" in s else None
        if not v or None in (L, W, H):
            continue
        x, y, z = v
        if not (0 < x < L and 0 < y < W and 0 < z < H):
            rep.error("SOURCE_OUTSIDE_BOX", f"{path}.position",
                      f"[{x}, {y}, {z}] is not inside the box ({L} x {W} x {H} m); a source must be in the air, "
                      "not on or outside a wall")
            continue
        if size and min(x, L - x, y, W - y, z, H - z) < 2 * size:
            rep.warn("SOURCE_NEAR_WALL", f"{path}.position",
                     f"the source is within 2 mesh sizes ({2 * size:.3f} m) of a wall")
        if isinstance(obj, dict) and _inside_object(obj, v):
            rep.error("SOURCE_INSIDE_OBJECT" if _is_solid(obj) else "SOURCE_INSIDE_FOAM", f"{path}.position",
                      "the source is inside the object; a source must be in the air")
        if isinstance(slab, dict) and isinstance(slab.get("thickness"), (int, float)) and x < slab["thickness"]:
            rep.error("SOURCE_INSIDE_FOAM", f"{path}.position", "the source is inside the foam layer; a source must be "
                      "in the air")
        for j, w in pos_ok:
            if math.dist(v, w) < 1e-6:
                rep.error("SOURCES_COINCIDE", f"{path}.position", f"sources[{j}] and sources[{i}] are at the same point; "
                          "give one source the combined strength")
        pos_ok.append((i, v))
        # the field is singular at a point source: a probe right next to one reads a meaningless value
        if size and isinstance(probes, dict):
            for pname, pp in probes.items():
                if isinstance(pp, list) and len(pp) == 3 and all(isinstance(q, (int, float)) for q in pp) \
                        and math.dist(v, pp) < 3 * size:
                    rep.warn("PROBE_NEAR_SOURCE", f"probes.{pname}",
                             f"the probe is within 3 mesh sizes ({3 * size:.3f} m) of sources[{i}], where the field "
                             "is singular; its value will not mean much")


ABSORPTION_KEYS = {"method", "near", "spacing"}


def _validate_absorption(rep, cfg, L, W, H, f, c, size):
    """Absorption coefficient of a foam layer by the two-microphone method (absorption.py). It needs a foam layer on the
    rigid end and the plane-wave source, and is only meaningful below the tube's cut-on frequency."""
    run = cfg
    cfg = run["absorption"]
    if not isinstance(cfg, dict):
        rep.error("BAD_TYPE", "absorption", 'absorption must be an object, for example {"method": "two_microphone"}')
        return
    _unknown_keys(rep, cfg, ABSORPTION_KEYS, "absorption")
    if "method" in cfg and cfg["method"] != "two_microphone":
        rep.error("ABSORPTION_METHOD", "absorption.method", f'method must be "two_microphone", got {cfg["method"]!r}')
    near = _num(rep, cfg["near"], "absorption.near", lo=0) if "near" in cfg else None
    spacing = _num(rep, cfg["spacing"], "absorption.spacing", lo=0) if "spacing" in cfg else None
    slab = run.get("foam_slab")
    if not isinstance(slab, dict) or not isinstance(slab.get("thickness"), (int, float)):
        rep.error("ABSORPTION_NEEDS_FOAM_LAYER", "absorption", 'absorption needs a "foam_slab": the layer whose absorption is '
                  "measured, on the rigid end of the tube")
        return
    if "sources" in run:
        rep.error("ABSORPTION_NEEDS_PLANE_WAVE", "absorption", "absorption needs the plane-wave source (source_pa), not point "
                  "sources: the method assumes a plane wave along the tube")
        return
    if None in (L, W, H, f, c):
        return
    t = slab["thickness"]
    if not (0 < t < L):
        return                                              # the foam layer's own check reports this
    try:
        import absorption
        x1, x2, s, ratio = absorption.mic_positions(run, c)
        cut = absorption.cuton_hz(run, c)
    except Exception:
        return
    if x1 <= t or x2 >= L:
        rep.error("ABSORPTION_NO_ROOM", "absorption", f"the two points (x = {x1:.4f} and {x2:.4f} m) are not both in the air between "
                  f"the layer ({t} m) and the source end ({L} m); lengthen the box or reduce near and spacing")
        return
    if f >= cut:
        rep.warn("ABSORPTION_ABOVE_CUTON", "frequency_hz", f"{f:g} Hz is at or above the cut-on frequency {cut:.0f} Hz of this "
                 "cross-section: the wave is no longer a plane wave, so the absorption coefficient is not computed")
        return
    if size and s < 2 * size:
        rep.warn("ABSORPTION_POINTS_NEAR", "absorption", f"the two points are {s:.4f} m apart, under 2 mesh sizes ({2 * size:.4f} m): "
                 "they may fall on the same mesh node and no absorption is computed")
    elif ratio < absorption.LOW_RATIO:
        rep.warn("ABSORPTION_LOW_ACCURACY", "absorption", f"spacing / wavelength is {ratio:.3f} (below {absorption.LOW_RATIO}): the "
                 "value is sensitive to small errors; a longer tube allows wider spacing")
    elif ratio > absorption.HIGH_RATIO:
        rep.warn("ABSORPTION_SPACING_TOO_LARGE", "absorption", f"spacing / wavelength is {ratio:.2f} (above {absorption.HIGH_RATIO}): "
                 "the method is unreliable near 0.5")


def _is_solid(obj):
    return obj.get("material", "rigid") in (None, "rigid")


def _inside_object(obj, v):
    x, y, z = v
    try:
        t = obj["type"]
        if t == "sphere":
            return math.dist(obj["center"], v) < obj["radius"]
        if t == "cylinder":
            cx, cy, cz = obj["center"]
            return math.hypot(x - cx, y - cy) < obj["radius"] and abs(z - cz) < obj["height"] / 2
        if t == "plate":
            if abs(x - obj["x0"]) >= obj["thickness"] / 2:
                return False
            return not any(math.hypot(y - hy, z - hz) < obj["hole_radius"] for hy, hz in obj["holes"])
    except (KeyError, TypeError):
        return False
    return False


def validate_manifest(data, lib=None, run_root=None):
    """Validate a whole manifest. Returns (list of Reports, top-level issue list)."""
    lib = lib or load_library()
    top = []
    reports = []
    if not isinstance(data, dict) or "runs" not in data:
        top.append({"level": "error", "code": "NO_RUNS", "path": "runs",
                    "message": 'the manifest must be a JSON object with a "runs" list'})
        return reports, top
    extra = set(data) - {"runs"}
    for k in extra:
        top.append({"level": "error", "code": "UNKNOWN_KEY", "path": k,
                    "message": f'unknown top-level key "{k}"{_suggest(k, ["runs"])}'})
    if not isinstance(data["runs"], list) or not data["runs"]:
        top.append({"level": "error", "code": "NO_RUNS", "path": "runs", "message": '"runs" must be a non-empty list'})
        return reports, top
    seen = set()
    for r in data["runs"]:
        reports.append(validate_run(r, lib, seen, run_root))
    return reports, top


def format_report(path, reports, top):
    out, n_err, n_warn = [], 0, 0
    out.append(f"== {path}")
    for t in top:
        out.append(f"  ERROR   [{t['code']}] {t['path']}: {t['message']}")
        n_err += 1
    for rep in reports:
        e, w = len(rep.errors), len(rep.warnings)
        n_err += e
        n_warn += w
        verdict = "REJECTED" if e else ("OK with warnings" if w else "OK")
        out.append(f"-- run \"{rep.run}\": {verdict} ({e} errors, {w} warnings)")
        for i in rep.issues:
            tag = {"error": "ERROR  ", "warning": "WARNING", "info": "info   "}[i["level"]]
            where = f" {i['path']}:" if i["path"] else ""
            out.append(f"   {tag} [{i['code']}]{where} {i['message']}")
    out.append(f"== {n_err} errors, {n_warn} warnings")
    return "\n".join(out), n_err


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    total_err = 0
    for p in argv:
        try:
            data = json.loads(Path(p).read_text())
        except (OSError, json.JSONDecodeError) as e:
            print(f"== {p}\n  ERROR   [UNREADABLE] could not read the manifest as JSON: {e}")
            return 2
        reports, top = validate_manifest(data, run_root=HERE)
        text, n = format_report(p, reports, top)
        print(text)
        total_err += n
    return 1 if total_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
