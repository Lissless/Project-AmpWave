#!/usr/bin/env python3
"""The "Impedance tube" environment: a fixed tube geometry that Ampwave builds itself (a Gmsh cylinder) with the dimensions and
microphone positions of the engineer-supplied tube project. Standard library only. Time convention e^{+j w t}.

What is fixed (taken from the supplied project, see environments/impedance_tube/README.md):
  * a circular air tube, axis along y, from y = 0 (inlet) to y = 0.4638 m (termination), radius 19.9 mm (diameter 39.8 mm);
  * the inlet is a pressure boundary (default 1 Pa), the wall and the termination stay rigid (hard);
  * two microphones on the axis at y = 0.26464 m and y = 0.29639 m (spacing 31.75 mm); the sample position is the
    termination, so the nearer microphone to the sample is the one at y = 0.29639 m;
  * the tube is EMPTY for now (nothing at the termination), so the absorption of a sample cannot be measured yet. With the
    empty tube the result must be alpha = 0 (a rigid end reflects everything), and the field should follow the exact standing
    wave p(y) = P cos(k(L - y)) / cos(kL).
What the person chooses: the frequency range (start, stop, number of frequencies), the inlet pressure and the mesh size. The sweep is a
native openCFS harmonic sweep on one mesh (one solve for all frequencies), so the mesh size must suit the highest frequency.
"""
import cmath
import csv
import json
import math
import re
import subprocess
import time
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
ENV_DIR = HERE / "environments" / "impedance_tube"
RESULT_DIR = "Result Data"           # in a run folder: the CSV and the SVG plot
SOLVER_DIR = "Solver Files"          # in a run folder: each solve's input .xml and its .info.xml
ENV_ID = "impedance_tube"

TUBE = {
    "length_m": 0.4638, "radius_m": 0.0199, "diameter_m": 0.0398,
    "mic_far_y_m": 0.26464, "mic_near_y_m": 0.29639,          # far / near, as seen from the sample at y = length
    "sample_y_m": 0.4638,
    "air": {"density": 1.204, "bulk_modulus": 141855.0},
}
DEFAULT_MESH_SIZE_M = 0.003                                  # element size setting; the longest edges are about twice this
MESH_SIZE_RANGE_M = (0.001, 0.010)
TETS_PER_SIZE3 = 0.203                                       # same fit as validate_manifest: tets ~ volume / (0.203 size^3)
MAX_FREQUENCIES = 1000
DEFAULT_SOURCE_PA = 1.0
SPACING_LOW, SPACING_HIGH = 0.05, 0.45                      # acceptable spacing / wavelength (same rule as absorption.py)
CUTON_FACTOR = 0.58                                          # plane-wave limit of a circular tube: 0.58 c / d
ALPHA_TOL = 1e-3                                             # an empty rigid tube must give alpha below this
KEYS = {"name", "environment", "series", "freq_start", "freq_stop", "num_freq", "source_pa", "mesh_size_m", "sample", "layers", "mesh"}
MAX_LAYERS = 6
SAMPLE_KEYS = {"material", "thickness"}
PLATE_MIN_REGION_M = 0.002         # a plate thinner than this is modelled as a layer of this thickness (same transfer impedance)
PLATE_TETS_PER_AREA_OVER_SIZE2 = 75.0   # extra elements of a thin plate region: 75 x area / (its element size)^2 (fitted to two meshes)
PLATE_TRANSITION_M = 0.004         # over this distance the mesh grows from the plate's fine size to the tube's
PLATE_THICKNESS_RANGE_M = (0.0002, 0.005)
SAMPLE_CLEARANCE_M = 0.02          # the sample's front face stays at least this far from the nearer microphone
MAX_SAMPLE_FREQUENCIES = 300       # a sample means one solve per frequency (the foam depends on frequency)
SAMPLE_ABS_TOL = 0.05              # flag a run whose absorption differs from the exact layer value by more than this


def speed_of_sound():
    a = TUBE["air"]
    return math.sqrt(a["bulk_modulus"] / a["density"])


def spacing_m():
    return TUBE["mic_near_y_m"] - TUBE["mic_far_y_m"]


def limits_hz():
    """(lowest frequency with spacing/wavelength >= 0.05, highest with <= 0.45, plane-wave limit of the tube)."""
    c, s = speed_of_sound(), spacing_m()
    return SPACING_LOW * c / s, SPACING_HIGH * c / s, CUTON_FACTOR * c / TUBE["diameter_m"]


def frequencies(run):
    n, a, b = int(run["num_freq"]), float(run["freq_start"]), float(run["freq_stop"])
    return [a] if n == 1 else [a + (b - a) * i / (n - 1) for i in range(n)]


def mesh_size(run):
    return float(run.get("mesh_size_m", DEFAULT_MESH_SIZE_M))


def layers_of(run):
    """The stack in the tube, front (nearest the microphones) to back (the rigid far end): [{"material", "thickness"}, ...].
    From "layers", or the single "sample". A material is a foam from the library or "air" (a gap)."""
    ls = run.get("layers")
    if isinstance(ls, list):
        return [x for x in ls if isinstance(x, dict)]
    s = run.get("sample")
    return [s] if isinstance(s, dict) else []


def sample_of(run):
    """Kept for callers that only ask whether there is anything in the tube: the stack, or None."""
    return layers_of(run) or None


def plate_entry(x):
    """The library entry of a perforated-plate layer, or None when the layer is not a plate. A plate is a library material of kind
    "perforated_plate" (hole diameter and perforation ratio); the layer gives its thickness."""
    m = x.get("material") if isinstance(x, dict) else None
    if not isinstance(m, str):
        return None
    e = foam_library().get(m)
    return e if isinstance(e, dict) and e.get("kind") == "perforated_plate" else None


def is_plate(x):
    return plate_entry(x) is not None


def layer_thickness(x):
    """The thickness a layer takes up in the model: its own, or for a thin perforated plate at least PLATE_MIN_REGION_M."""
    t = float(x["thickness"])
    return max(t, PLATE_MIN_REGION_M) if is_plate(x) else t


def total_thickness(run):
    return sum(layer_thickness(x) for x in layers_of(run))


def max_sample_thickness():
    return TUBE["length_m"] - TUBE["mic_near_y_m"] - SAMPLE_CLEARANCE_M


def sample_face_y(run):
    """y of the front face of the stack (the face the microphones see); the termination when the tube is empty."""
    return TUBE["length_m"] - total_thickness(run)


def foam_layers(run):
    """The layers that are solved as a region of their own (foams and perforated plates), with their position:
    [{"k": 1-based place in the stack, "material": the solver's material name, "key": library name or None, "kind": "foam" or "plate",
      "layer": the layer as given, "thickness": thickness in the model, "y0", "y1"}, ...]."""
    out, y = [], sample_face_y(run)
    for k, x in enumerate(layers_of(run), 1):
        t = layer_thickness(x)
        if x["material"] != "air":
            plate = is_plate(x)
            out.append({"k": k, "material": f"plate{k}" if plate else x["material"], "key": None if plate else x["material"],
                        "kind": "plate" if plate else "foam", "layer": x, "thickness": t, "y0": round(y, 9), "y1": round(y + t, 9)})
        y += t
    return out


def foam_regions(run):
    """Every region solved with its own properties at each frequency: the foam layers and the perforated-plate layers (region
    foam<k>, k the layer's place in the stack), as [{"region", "material" (the solver's name), "key", "kind", "layer", "thickness"}, ...]."""
    return [{"region": f"foam{x['k']}", "material": x["material"], "key": x["key"], "kind": x["kind"], "layer": x["layer"], "thickness": x["thickness"]}
            for x in foam_layers(run)]


def per_frequency(run):
    """True when a foam or a perforated plate makes each frequency its own solve."""
    return bool(foam_regions(run))


def foam_library():
    """The materials library: built-in foams plus the user's own tables (user_materials.py)."""
    import user_materials
    return user_materials.load_library()


def foam_properties(run, f, material=None):
    """Properties of a foam at frequency f: Delany-Bazley (see run_box.db_properties) for a built-in foam, or the user's tables
    interpolated for a table material; the first foam layer by default. Returns (properties, flow resistivity or None); the
    properties hold "rho_c", "K_c", "k" and "in_range"."""
    import run_box
    a = TUBE["air"]
    material = material or next(x["key"] for x in foam_regions(run) if x["key"])
    entry = foam_library()[material]
    if entry.get("kind") == "tabulated":
        import user_materials
        rho, K = user_materials.properties(material, f)
        return {"rho_c": rho, "K_c": K, "k": user_materials.wave_number(rho, K, f), "Zc": cmath.sqrt(rho * K), "X": None, "in_range": True}, None
    sigma = entry["flow_resistivity_pa_s_m2"]
    return run_box.db_properties(sigma, f, a["density"], speed_of_sound()), sigma


def foam_mesh_size(run, material=None):
    """Element size in a foam: the air size scaled by the foam's shorter wavelength at the stop frequency."""
    f = float(run["freq_stop"])
    pr, _ = foam_properties(run, f, material)
    return mesh_size(run) * min(1.0, (2 * math.pi / pr["k"].real) / (speed_of_sound() / f))


def plate_fluid(layer, f):
    """(rho_eff, K_eff) of a perforated-plate layer at frequency f (see perforate.equivalent_fluid)."""
    import perforate
    a = TUBE["air"]
    e = plate_entry(layer)
    return perforate.equivalent_fluid(f, float(layer["thickness"]), float(e["hole_diameter_m"]), float(e["perforation"]),
                                      layer_thickness(layer), a["density"], a["bulk_modulus"])


def region_fluid(run, region, f):
    """(rho_c, K_c, in_range) of a foam region (Delany-Bazley) or a plate region at frequency f."""
    if region["kind"] == "plate":
        rho, K = plate_fluid(region["layer"], f)
        return rho, K, True
    pr, _ = foam_properties(run, f, region["key"])
    return pr["rho_c"], pr["K_c"], pr["in_range"]


def region_mesh_size(run, region):
    """Element size in a foam (shorter wavelength) or across a thin plate region (at least two elements through it)."""
    if region["kind"] == "plate":
        return min(mesh_size(run), region["thickness"] / 2)
    return foam_mesh_size(run, region["key"])


def eq_material_xml(name, rho_c, K_c, comment):
    """A solver material block for an equivalent fluid with complex density and bulk modulus (as the foam blocks)."""
    return (f'<material name="{name}">\n  <acoustic>\n'
            f'    <density><linear><real>{rho_c.real:.9g}</real><imag>{rho_c.imag:.9g}</imag></linear></density>\n'
            f'    <compressionModulus><linear><real>{K_c.real:.9g}</real><imag>{K_c.imag:.9g}</imag></linear></compressionModulus>\n'
            f'  </acoustic>\n</material>\n<!-- {comment} -->\n')


def stack_for_exact(run, f):
    """The stack as absorption.stack_absorption wants it."""
    lib = foam_library()
    out = []
    for x in layers_of(run):
        if is_plate(x):
            rho, K = plate_fluid(x, f)
            out.append({"thickness": layer_thickness(x), "rho_eff": rho, "K_eff": K})
        elif x["material"] != "air" and lib[x["material"]].get("kind") == "tabulated":
            pr = foam_properties(run, f, x["material"])[0]
            out.append({"thickness": float(x["thickness"]), "rho_eff": pr["rho_c"], "K_eff": pr["K_c"]})
        else:
            out.append({"thickness": float(x["thickness"]),
                        "sigma": None if x["material"] == "air" else lib[x["material"]]["flow_resistivity_pa_s_m2"]})
    return out


def estimate(run):
    if isinstance(run.get("mesh"), dict):                 # the user's own mesh (mesh_tube.py)
        import mesh_tube
        return mesh_tube.estimate(run)
    """Rough cost from the runs of 2026-11-30 on this tube: 3 mm = 116k elements, 100 frequencies in 56 s; 2 mm = 366k, 567 s."""
    h = mesh_size(run)
    area = math.pi * TUBE["radius_m"] ** 2
    n = int(run.get("num_freq", 1))
    try:
        foams = foam_layers(run)
        tf = sum(x["thickness"] for x in foams)
        tets = (TUBE["length_m"] - tf) * area / (TETS_PER_SIZE3 * h ** 3)
        for x in foams:
            try:
                hf = region_mesh_size(run, x)
            except Exception:
                hf = h
            tets += x["thickness"] * area / (TETS_PER_SIZE3 * hf ** 3)
            if x["kind"] == "plate":                    # a thin region with fine elements costs far more than its volume (measured, see README)
                tets += PLATE_TETS_PER_AREA_OVER_SIZE2 * area / hf ** 2
    except (KeyError, TypeError, ValueError):
        foams = []
        tets = TUBE["length_m"] * area / (TETS_PER_SIZE3 * h ** 3)
    if per_frequency(run):             # measured 2026-12-01: 107k elements 1.5 s, 209k elements 5.7 s for each frequency
        return {"tets": round(tets), "seconds": 8 + n * (0.5 + 1.4 * (tets / 107000) ** 1.9)}
    return {"tets": round(tets), "seconds": 8 + n * 0.56 * (tets / 116000) ** 1.9}


def geo_text(run):
    L, R, h = TUBE["length_m"], TUBE["radius_m"], mesh_size(run)
    foams = foam_layers(run)
    what = ["empty"] if not layers_of(run) else ["layers against the termination: " + ", ".join(
        f"{x['material']} {float(x['thickness']) * 1000:g} mm" for x in layers_of(run))]
    out = [f"""// Impedance tube: circular cylinder, axis along y, {'; '.join(what)}. Generated by tube_env.py. Units: metres.
SetFactory("OpenCASCADE");
Cylinder(1) = {{0, 0, 0, 0, {L}, 0, {R}}};
"""]
    # Each foam or plate layer is a cylinder of its own; fragmenting makes the layers and the air around them (in front, between
    # layers, behind) share their interfaces. An air gap is simply the air left over, so it needs no volume of its own.
    for i, x in enumerate(foams):
        out.append(f"Cylinder({2 + i}) = {{0, {x['y0']}, 0, 0, {x['thickness']}, 0, {R}}};\n")
    if foams:
        ids = ", ".join(str(2 + i) for i in range(len(foams)))
        out.append(f"BooleanFragments{{ Volume{{1}}; Delete; }}{{ Volume{{{ids}}}; Delete; }}\n")
    out.append("eps = 1e-6;\n")
    out.append(f"inl[] = Surface In BoundingBox{{-1, -eps, -1, 1, eps, 1}};\n")
    out.append(f"ter[] = Surface In BoundingBox{{-1, {L} - eps, -1, 1, {L} + eps, 1}};\n")
    out.append(f"all[] = Surface In BoundingBox{{-1, -eps, -1, 1, {L} + eps, 1}};\nwall[] = all[];\nwall[] -= inl[];\nwall[] -= ter[];\n")
    ys = sorted({round(y, 9) for x in foams for y in (x["y0"], x["y1"]) if abs(y - L) > 1e-9})
    for j, y in enumerate(ys):
        out.append(f"itf{j}[] = Surface In BoundingBox{{-1, {y} - eps, -1, 1, {y} + eps, 1}};\nwall[] -= itf{j}[];\n")
    out.append(f"vol[] = Volume In BoundingBox{{-1, -eps, -1, 1, {L} + eps, 1}};\nair[] = vol[];\n")
    for i, x in enumerate(foams):
        out.append(f"foam{i + 1}[] = Volume In BoundingBox{{-1, {x['y0']} - eps, -1, 1, {x['y1']} + eps, 1}};\nair[] -= foam{i + 1}[];\n")
    out.append('Physical Surface("inlet", 1) = inl[];\nPhysical Surface("termination", 2) = ter[];\nPhysical Surface("wall", 3) = wall[];\n')
    out.append('Physical Volume("air", 4) = air[];\n')
    for i, x in enumerate(foams):
        out.append(f'Physical Volume("foam{x["k"]}", {5 + i}) = foam{i + 1}[];\n')
    if foams:
        for i, x in enumerate(foams):                           # finer mesh inside each foam or plate
            trans = PLATE_TRANSITION_M if x["kind"] == "plate" else 0.01
            out.append(f"Field[{i + 1}] = Box;\nField[{i + 1}].VIn = {region_mesh_size(run, x)};\nField[{i + 1}].VOut = {h};\n"
                       f"Field[{i + 1}].XMin = -1;\nField[{i + 1}].XMax = 1;\nField[{i + 1}].YMin = {x['y0']};\nField[{i + 1}].YMax = {x['y1']};\n"
                       f"Field[{i + 1}].ZMin = -1;\nField[{i + 1}].ZMax = 1;\nField[{i + 1}].Thickness = {trans};\n")
        n = len(foams)
        out.append(f"Field[{n + 1}] = Min;\nField[{n + 1}].FieldsList = {{{', '.join(str(i + 1) for i in range(n))}}};\nBackground Field = {n + 1};\n")
    out.append(f"Mesh.CharacteristicLengthMax = {h};\nMesh.ElementOrder = 1;\nMesh.RecombineAll = 0;\nMesh.Recombine3DAll = 0;\nMesh.MshFileVersion = 2.2;\n")
    return "".join(out)


def mesh_problems(msh, run):
    """Checks on the generated mesh. Returns (list of problems, stats)."""
    import run_box
    nodes, tets, tris = run_box.read_msh2(msh)
    vol = 0.0
    for t in tets:
        a, b, c, d = (nodes[v] for v in t)
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        w = [d[k] - a[k] for k in range(3)]
        vol += abs(u[0] * (v[1] * w[2] - v[2] * w[1]) - u[1] * (v[0] * w[2] - v[2] * w[0]) + u[2] * (v[0] * w[1] - v[1] * w[0])) / 6
    exact = math.pi * TUBE["radius_m"] ** 2 * TUBE["length_m"]
    err = 100 * (vol - exact) / exact
    tc = run_box.tag_check(msh)
    problems = []
    if abs(err) > 1.0:
        problems.append(f"MESH_VOLUME_OFF_BY_{err:.2f}PCT")
    if tc["untagged_boundary_faces"] or tc["tagged_not_boundary"]:
        problems.append("TAGGING_MISMATCH")
    ys = [p[1] for p in nodes.values()]
    if min(ys) < -1e-9 or max(ys) > TUBE["length_m"] + 1e-9:
        problems.append("MESH_OUTSIDE_TUBE_LENGTH")
    return problems, {"tets": len(tets), "nodes": len(nodes), "volume_error_pct": round(err, 3),
                      "faces_per_group": tc["faces_per_group"]}


def exact_pressure(y, f, p_in):
    """Empty tube, pressure p_in at y = 0, rigid end at y = L: p(y) = p_in cos(k(L - y)) / cos(kL)."""
    k = 2 * math.pi * f / speed_of_sound()
    L = TUBE["length_m"]
    return p_in * math.cos(k * (L - y)) / math.cos(k * L)


def sim_xml(run, stem, f0=None, f1=None, n=None, prefix=""):
    """openCFS input. Without a sample: the whole sweep. With a sample: one frequency (f0 = f1, n = 1), because the foam's
    properties depend on frequency; mic files are then history/<prefix>mic1-1."""
    a = float(run["freq_start"]) if f0 is None else f0
    b = float(run["freq_stop"]) if f1 is None else f1
    n = int(run["num_freq"]) if n is None else n
    foams = foam_regions(run)
    mics = "".join(
        f'''
          <sensorArray type="acouPressure" fileName="history/{prefix}{nm}">
            <parametric>
              <list comp="x" start="0" stop="0" inc="0" />
              <list comp="y" start="{y}" stop="{y}" inc="0" />
              <list comp="z" start="0" stop="0" inc="0" />
            </parametric>
          </sensorArray>'''
        for nm, y in (("mic1", TUBE["mic_far_y_m"]), ("mic2", TUBE["mic_near_y_m"])))
    dom_foam = "".join(f'\n      <region name="{x["region"]}" material="{x["material"]}"></region>' for x in foams)
    pde_foam = "".join(f'\n          <region name="{x["region"]}" complexFluid="yes" />' for x in foams)
    return f'''<cfsSimulation xmlns="http://www.cfs++.org/simulation"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <fileFormats>
    <input>
      <gmsh fileName="{stem}.msh"/>
    </input>
    <output>
      <hdf5 />
      <text />
    </output>
    <materialData file="materials.xml" format="xml"/>
  </fileFormats>
  <domain geometryType="3d">
    <regionList>
      <region name="air" material="air"></region>{dom_foam}
    </regionList>
  </domain>
  <sequenceStep index="1">
    <analysis>
      <harmonic>
        <numFreq>{n}</numFreq>
        <startFreq>{a}</startFreq>
        <stopFreq>{b}</stopFreq>
        <sampling>linear</sampling>
      </harmonic>
    </analysis>
    <pdeList>
      <acoustic formulation="acouPressure">
        <regionList>
          <region name="air" />{pde_foam}
        </regionList>
        <bcsAndLoads>
          <pressure name="inlet" value="{run.get("source_pa", DEFAULT_SOURCE_PA)}"></pressure>
        </bcsAndLoads>
        <storeResults>
          <nodeResult type="acouPressure">
            <allRegions />
          </nodeResult>{mics}
        </storeResults>
      </acoustic>
    </pdeList>
  </sequenceStep>
</cfsSimulation>
'''


def read_history(folder, prefix, n):
    """Complex pressure at each step 1..n from history/<prefix>-<step> (columns: elem x y z Re Im ...). None if incomplete."""
    out = []
    for i in range(1, n + 1):
        p = Path(folder) / "history" / f"{prefix}-{i}"
        if not p.is_file():
            return None
        for line in p.read_text(errors="ignore").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                c = line.replace(",", " ").split()
                out.append(complex(float(c[4]), float(c[5])))
                break
        else:
            return None
    return out


def coherence(p1, p2):
    """Magnitude-squared coherence of the two microphones, gamma^2 = |G12|^2 / (G11 G22), from the cross- and auto-spectra of the
    complex pressures at one frequency. One deterministic harmonic solution has no noise and no averaging, so this is 1 at every
    frequency by construction (as in the engineer's own plot): it shows that the two microphones see the same single wave, and cannot
    be below 1 unless spectra were averaged over several records, as in a measurement."""
    g12, g11, g22 = p1.conjugate() * p2, abs(p1) ** 2, abs(p2) ** 2
    return min(1.0, abs(g12) ** 2 / (g11 * g22)) if g11 > 0 and g22 > 0 else float("nan")      # rounding can give 1 + 1e-16


def analyse(freqs, p_far, p_near, p_in, run=None):
    """Per-frequency table: alpha and reflection from the two microphones, with the sample face (the termination when there
    is no sample) as reference. With a sample, also the exact absorption of the layer (Delany-Bazley, rigid end); without
    one, the difference of each microphone from the exact empty-tube pressure. Distances are measured from the sample face,
    as absorption.py expects."""
    import absorption
    c = speed_of_sound()
    face = sample_face_y(run) if run else TUBE["sample_y_m"]
    x1, x2 = face - TUBE["mic_far_y_m"], face - TUBE["mic_near_y_m"]     # distances from the sample face; x1 is the far one
    smp = layers_of(run) if run else []
    rows = []
    for f, a, b in zip(freqs, p_far, p_near):
        k = 2 * math.pi * f / c
        # absorption.py's waves are written e^{+jkx}, x from the sample, so the x of a microphone is its distance
        r = absorption.reflection_coefficient(a, b, x1, x2, k, 0.0)
        z = (1 + r) / (1 - r) if abs(1 - r) > 1e-12 else complex("inf")
        row = {"f_Hz": f, "alpha": 1 - abs(r) ** 2, "abs_R": abs(r), "Re_Z_norm": z.real, "Im_Z_norm": z.imag,
               "Re_p1": a.real, "Im_p1": a.imag, "Re_p2": b.real, "Im_p2": b.imag, "abs_p1": abs(a), "abs_p2": abs(b),
               "coherence": coherence(a, b)}
        if smp:
            row["alpha_exact"] = absorption.stack_absorption(f, stack_for_exact(run, f), TUBE["air"]["density"], c)
            row["alpha_error"] = row["alpha"] - row["alpha_exact"]
        else:
            ex1, ex2 = exact_pressure(TUBE["mic_far_y_m"], f, p_in), exact_pressure(TUBE["mic_near_y_m"], f, p_in)
            row.update({"err_p1_pa": abs(a - ex1), "err_p2_pa": abs(b - ex2), "exact_abs_p1": abs(ex1), "exact_abs_p2": abs(ex2)})
        rows.append(row)
    return rows


CSV_COLUMNS = ["f_Hz", "alpha", "abs_R", "Re_Z_norm", "Im_Z_norm", "Re_p1", "Im_p1", "Re_p2", "Im_p2", "coherence"]


def write_csv(rows, path):
    cols = CSV_COLUMNS + (["alpha_exact", "alpha_error"] if rows and "alpha_exact" in rows[0] else [])
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([f"{r[k]:.9g}" for k in cols])


def rows_from_csv(path):
    """The rows of a results CSV written by write_csv (an older file without the coherence column gets it computed from the pressures),
    with the microphone pressure magnitudes, so that the graphs can be drawn again without solving."""
    out = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            row = {k: float(v) for k, v in r.items() if v not in ("", None)}
            a, b = complex(row["Re_p1"], row["Im_p1"]), complex(row["Re_p2"], row["Im_p2"])
            row["abs_p1"], row["abs_p2"] = abs(a), abs(b)
            row.setdefault("coherence", coherence(a, b))
            out.append(row)
    return out


def _nice_step(span, target):
    """A round step (1, 2, 2.5, 5 times a power of ten) that gives about `target` intervals over `span`."""
    raw = span / target
    mag = 10 ** math.floor(math.log10(raw))
    return next(m * mag for m in (1, 2, 2.5, 5, 10) if raw <= m * mag * (1 + 1e-9))


def frequency_ticks(f0, f1, target=20):
    """Round frequencies in [f0, f1] for the x axis (for example every 250 Hz over 600 to 4300 Hz)."""
    if f1 <= f0:
        return [f0]
    step = _nice_step(f1 - f0, target)
    first = math.ceil(f0 / step - 1e-9)
    return [round(i * step, 6) for i in range(first, int(math.floor(f1 / step + 1e-9)) + 1)]


GRAPHS = {"absorption": "absorption", "coherence": "coherence", "mic_pressure": "mic_pressure"}


def graph_svg(rows, title, kind):
    """One graph on its own, as an SVG: kind is "absorption", "coherence" or "mic_pressure" (microphone pressure, log scale). The
    validity limits of the two-microphone method are marked as in the combined plot."""
    W, Hh, ml, mr, top, bot = 760, 340, 62, 20, 34, 270
    f = [r["f_Hz"] for r in rows]
    f0, f1 = min(f), max(f)
    span = (f1 - f0) or 1.0
    lo, hi, cut = limits_hz()
    X = lambda v: ml + (v - f0) / span * (W - ml - mr)
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if kind == "absorption":
        ymin, ymax, ylabel, ticks, log = -0.05, 1.05, "absorption coefficient", [i / 10 for i in range(11)], False
        series = [([r["alpha"] for r in rows], "#1f77b4", "alpha")]
        if rows and "alpha_exact" in rows[0]:
            series.append(([r["alpha_exact"] for r in rows], "#2a9d4b", "exact"))
        note = "dashed green: exact layer value" if len(series) > 1 else ""
        sub = "Normal-incidence absorption (two-microphone method)"
    elif kind == "coherence":
        ymin, ymax, ylabel, ticks, log = -0.05, 1.05, "coherence (gamma squared)", [i / 10 for i in range(11)], False
        series = [([r["coherence"] for r in rows], "#2ca02c", "coherence")]
        note = "1 at every frequency by construction: one solution per frequency, no noise, no averaging"
        sub = "Mic 1 / Mic 2 coherence"
    elif kind == "mic_pressure":
        lg = [math.log10(max(v, 1e-12)) for r in rows for v in (r["abs_p1"], r["abs_p2"])]
        ymin, ymax = math.floor(min(lg)), math.ceil(max(lg))
        if ymax == ymin:
            ymax += 1
        ylabel, ticks, log = "|p| (Pa)", [10.0 ** e for e in range(ymin, ymax + 1)], True
        series = [([r["abs_p1"] for r in rows], "#1f77b4", "mic1"), ([r["abs_p2"] for r in rows], "#ff7f0e", "mic2")]
        note = "blue: mic 1 (far)   orange: mic 2 (near)"
        sub = "Microphone pressure"
    else:
        raise ValueError(f"unknown graph {kind!r}")

    def Y(v):
        if log:
            v = math.log10(max(v, 1e-12))
        return bot - (v - ymin) / ((ymax - ymin) or 1.0) * (bot - top)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {Hh}" font-family="sans-serif" font-size="11">',
             f'<rect width="{W}" height="{Hh}" fill="white"/>',
             f'<text x="{W / 2}" y="14" text-anchor="middle" font-size="13">{esc(sub)}</text>',
             f'<text x="{W / 2}" y="27" text-anchor="middle" font-size="10" fill="#555">{esc(title)}</text>',
             f'<rect x="{ml}" y="{top}" width="{W - ml - mr}" height="{bot - top}" fill="none" stroke="#888"/>',
             f'<text x="14" y="{(top + bot) / 2}" transform="rotate(-90 14 {(top + bot) / 2})" text-anchor="middle">{esc(ylabel)}</text>']
    if log:                                           # minor lines at 2 to 9 times each power of ten
        for e in range(ymin, ymax):
            for m in range(2, 10):
                y = Y(m * 10.0 ** e)
                parts.append(f'<line x1="{ml}" x2="{W - mr}" y1="{y:.1f}" y2="{y:.1f}" stroke="#f0f0f0"/>')
                if m in (2, 5):
                    parts.append(f'<text x="{ml - 6}" y="{y + 3:.1f}" text-anchor="end" font-size="8" fill="#777">{m}e{e}</text>')
    for fv in frequency_ticks(f0, f1):               # vertical grid lines and tick marks on the frequency axis
        parts.append(f'<line x1="{X(fv):.1f}" x2="{X(fv):.1f}" y1="{top}" y2="{bot}" stroke="#e6e6e6"/>')
        parts.append(f'<line x1="{X(fv):.1f}" x2="{X(fv):.1f}" y1="{bot}" y2="{bot + 4}" stroke="#666"/>')
    for v in ticks:
        y = Y(v)
        parts.append(f'<line x1="{ml}" x2="{W - mr}" y1="{y:.1f}" y2="{y:.1f}" stroke="#d4d4d4"/>')
        parts.append(f'<line x1="{ml - 4}" x2="{ml}" y1="{y:.1f}" y2="{y:.1f}" stroke="#666"/>')
        parts.append(f'<text x="{ml - 6}" y="{y + 4:.1f}" text-anchor="end">{f"1e{round(math.log10(v))}" if log else f"{v:g}"}</text>')
    for fl, txt in ((lo, "s/wavelength 0.05"), (hi, "s/wavelength 0.45"), (cut, "plane-wave limit")):
        if f0 <= fl <= f1:
            parts.append(f'<line x1="{X(fl):.1f}" x2="{X(fl):.1f}" y1="{top}" y2="{bot}" stroke="#c33" stroke-dasharray="4 3"/>')
            parts.append(f'<text x="{X(fl) + 3:.1f}" y="{top + 11}" fill="#c33" font-size="9">{txt}</text>')
    for vals, colour, name in series:
        pts = " ".join(f"{X(a):.1f},{Y(v):.1f}" for a, v in zip(f, vals))
        dash = ' stroke-dasharray="6 3"' if name == "exact" else ""
        parts.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="1.6"{dash}/>')
        if kind == "coherence":
            parts += [f'<circle cx="{X(a):.1f}" cy="{Y(v):.1f}" r="2.2" fill="{colour}"/>' for a, v in zip(f, vals)]
    for v in frequency_ticks(f0, f1):
        parts.append(f'<text x="{X(v):.1f}" y="{bot + 16}" text-anchor="middle" font-size="10">{v:g}</text>')
    parts.append(f'<text x="{W / 2}" y="{bot + 32}" text-anchor="middle">frequency (Hz)</text>')
    if note:
        parts.append(f'<text x="{ml + 6}" y="{Hh - 6}" fill="#444">{esc(note)}</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def write_graphs(rows, folder, stem, title):
    """Each graph as its own SVG next to the combined plot: <stem>_plot_absorption.svg, _plot_coherence.svg, _plot_mic_pressure.svg.
    Returns the paths."""
    out = []
    for kind in GRAPHS:
        p = Path(folder) / f"{stem}_plot_{kind}.svg"
        p.write_text(graph_svg(rows, title, kind))
        out.append(p)
    return out


def plot_svg(rows, title):
    """Two panels: absorption coefficient, and microphone pressure (log), with the validity limits marked."""
    W, Hh, ml, mr = 760, 520, 62, 20
    f = [r["f_Hz"] for r in rows]
    f0, f1 = min(f), max(f)
    span = (f1 - f0) or 1.0
    lo, hi, cut = limits_hz()

    def X(v):
        return ml + (v - f0) / span * (W - ml - mr)

    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {Hh}" font-family="sans-serif" font-size="11">',
             f'<rect width="{W}" height="{Hh}" fill="white"/>',
             f'<text x="{W / 2}" y="16" text-anchor="middle" font-size="13">{esc(title)}</text>']

    def panel(top, bot, ymin, ymax, series, label, log=False):
        def Y(v):
            if log:
                v = math.log10(max(v, 1e-12))
            return bot - (v - ymin) / ((ymax - ymin) or 1.0) * (bot - top)
        for fv in frequency_ticks(f0, f1):
            parts.append(f'<line x1="{X(fv):.1f}" x2="{X(fv):.1f}" y1="{top}" y2="{bot}" stroke="#e6e6e6"/>')
            parts.append(f'<line x1="{X(fv):.1f}" x2="{X(fv):.1f}" y1="{bot}" y2="{bot + 4}" stroke="#666"/>')
        if log:
            for e in range(math.floor(ymin), math.ceil(ymax)):
                for m in range(2, 10):
                    parts.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(m * 10.0 ** e):.1f}" y2="{Y(m * 10.0 ** e):.1f}" stroke="#f0f0f0"/>')
        else:
            for k in range(11):
                parts.append(f'<line x1="{ml}" x2="{W - mr}" y1="{Y(k / 10):.1f}" y2="{Y(k / 10):.1f}" stroke="#e6e6e6"/>')
                parts.append(f'<line x1="{ml - 4}" x2="{ml}" y1="{Y(k / 10):.1f}" y2="{Y(k / 10):.1f}" stroke="#666"/>')
        parts.append(f'<rect x="{ml}" y="{top}" width="{W - ml - mr}" height="{bot - top}" fill="none" stroke="#888"/>')
        parts.append(f'<text x="14" y="{(top + bot) / 2}" transform="rotate(-90 14 {(top + bot) / 2})" text-anchor="middle">{esc(label)}</text>')
        for fl, txt in ((lo, "s/wavelength 0.05"), (hi, "s/wavelength 0.45"), (cut, "plane-wave limit")):
            if f0 <= fl <= f1:
                parts.append(f'<line x1="{X(fl):.1f}" x2="{X(fl):.1f}" y1="{top}" y2="{bot}" stroke="#c33" stroke-dasharray="4 3"/>')
                parts.append(f'<text x="{X(fl) + 3:.1f}" y="{top + 11}" fill="#c33" font-size="9">{txt}</text>')
        for vals, colour, name in series:
            pts = " ".join(f"{X(a):.1f},{Y(v):.1f}" for a, v in zip(f, vals))
            dash = ' stroke-dasharray="6 3"' if name == "exact" else ""
            parts.append(f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="1.6"{dash}/>')
        return Y

    alpha = [r["alpha"] for r in rows]
    ser = [(alpha, "#1f77b4", "alpha")]
    if rows and "alpha_exact" in rows[0]:
        ser.append(([r["alpha_exact"] for r in rows], "#2a9d4b", "exact"))
    Ya = panel(30, 225, -0.05, 1.05, ser, "absorption coefficient")
    for k in range(11):
        parts.append(f'<text x="{ml - 6}" y="{Ya(k / 10) + 4:.1f}" text-anchor="end" font-size="10">{k / 10:g}</text>')
    lg = [math.log10(max(v, 1e-12)) for r in rows for v in (r["abs_p1"], r["abs_p2"])]
    ymin, ymax = math.floor(min(lg)), math.ceil(max(lg))
    Yp = panel(265, 465, ymin, ymax, [([r["abs_p1"] for r in rows], "#1f77b4", "mic1 far"),
                                       ([r["abs_p2"] for r in rows], "#ff7f0e", "mic2 near")], "|p| (Pa)", log=True)
    for e in range(ymin, ymax + 1):
        parts.append(f'<text x="{ml - 6}" y="{Yp(10 ** e) + 4:.1f}" text-anchor="end">1e{e}</text>')
        for m in (2, 5):
            if e < ymax:
                parts.append(f'<text x="{ml - 6}" y="{Yp(m * 10 ** e) + 3:.1f}" text-anchor="end" font-size="8" fill="#777">{m}e{e}</text>')
    if rows and "alpha_exact" in rows[0]:
        parts.append(f'<text x="{ml + 6}" y="{Ya(0.1) + 4:.1f}" fill="#2a9d4b">dashed green: exact layer value</text>')
    parts.append(f'<text x="{ml + 6}" y="478" fill="#1f77b4">blue: mic 1 (far)</text>'
                 f'<text x="{ml + 120}" y="478" fill="#ff7f0e">orange: mic 2 (near)</text>')
    for v in frequency_ticks(f0, f1):
        parts.append(f'<text x="{X(v):.1f}" y="494" text-anchor="middle" font-size="10">{v:g}</text>')
    parts.append(f'<text x="{W / 2}" y="512" text-anchor="middle">frequency (Hz)</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def file_away(folder, names, subdir):
    """Move the named files of a run folder into its subfolder (made if needed; an older file of the same name is replaced).
    Only called after the solve that used them has finished, because the solver reads and writes them in the run folder."""
    import os
    target = Path(folder) / subdir
    target.mkdir(exist_ok=True)
    for n in names:
        src = Path(folder) / n
        if src.is_file():
            os.replace(src, target / n)


def material_source_text(foams, lib):
    """Where the numbers of the foam regions come from, for the summary row."""
    foam = [x for x in foams if x["kind"] == "foam"]
    built = any(lib[x["key"]].get("kind") == "delany_bazley" for x in foam)
    tables = sorted({x["key"] for x in foam if lib[x["key"]].get("kind") == "tabulated"})
    parts = []
    if built:
        parts.append("ILLUSTRATIVE generic value, not measured")
    if tables:
        parts.append("user tables: " + ", ".join(tables) + " (the user's own values, not checked against measurements)")
    return "; ".join(parts)


def layer_text(x):
    """A layer for the summary row: "foam_light 40 mm", "air 20 mm" or "plate_mpp_a 0.5 mm (holes 0.4 mm, 1%)"."""
    t = f"{x['material']} {float(x['thickness']) * 1000:g} mm"
    e = plate_entry(x)
    if e:
        t += f" (holes {float(e['hole_diameter_m']) * 1000:g} mm, {float(e['perforation']) * 100:g}%)"
    return t


def run_one(run, out_root, gmsh_unused=None):
    """Run the tube: mesh the cylinder with Gmsh, write the input, solve with openCFS (one harmonic sweep), then analyse.
    Returns a summary row like run_box.run_one. Never raises for a failed solve."""
    import run_box
    if isinstance(run.get("mesh"), dict):                 # the user's own mesh: mesh_tube.py runs it
        import mesh_tube
        return mesh_tube.run_one(run, out_root)
    name = run["name"]
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    series = run.get("series") or ""
    d = out_root / "runs" / series / stem
    d.mkdir(parents=True, exist_ok=True)
    freqs = frequencies(run)
    p_in = float(run.get("source_pa", DEFAULT_SOURCE_PA))
    lo, hi, cut = limits_hz()
    row = {"run": name, "series": series, "group": "", "status": "implemented (not tested)",
           "frequency_hz": f"{freqs[0]:g}-{freqs[-1]:g}" if len(freqs) > 1 else f"{freqs[0]:g}",
           "object": " + ".join(["impedance_tube"] + [layer_text(x) for x in layers_of(run)]) if layers_of(run) else "impedance_tube (empty)",
           "environment": ENV_ID, "num_freq": len(freqs),
           "c_m_s": round(speed_of_sound(), 3), "mesh_size_setting_m": mesh_size(run)}
    flags = []
    (d / f"{stem}.geo").write_text(geo_text(run))
    t0 = time.time()
    mcmd = [run_box.GMSH, f"{stem}.geo", "-3", "-format", "msh2", "-o", f"{stem}.msh", "-nopopup"]
    mr = subprocess.run(mcmd, cwd=d, capture_output=True, text=True)
    (d / "run.log").write_text(f"### mesh: {' '.join(mcmd)}\n{mr.stdout}{mr.stderr}")
    if mr.returncode != 0 or not (d / f"{stem}.msh").exists():
        row.update(status="FAILED at meshing", flags="")
        return row
    problems, ms = mesh_problems(d / f"{stem}.msh", run)
    row.update({"tets": ms["tets"], "nodes": ms["nodes"], "volume_error_pct": ms["volume_error_pct"],
                "faces_per_group": ms["faces_per_group"], "mesh_time_s": round(time.time() - t0, 2)})
    flags += problems
    smp = layers_of(run)
    foams = foam_regions(run)                                   # foam and plate layers
    if smp or foams:
        lib = foam_library()
        ok_kinds = ("delany_bazley", "tabulated")
        bad = [x["key"] for x in foams if x["kind"] == "foam" and (x["key"] not in lib or lib[x["key"]].get("kind") not in ok_kinds)]
        bad += [x["material"] for x in smp if x["material"] != "air" and (x["material"] not in lib or lib[x["material"]].get("kind") not in ok_kinds + ("perforated_plate",))]
        if bad or not foams:
            row.update(status="FAILED: unknown foam material", flags=";".join(flags))
            return row
        row.update({"material": "; ".join(x["material"] for x in smp),
                    "foam_flow_resistivity": "; ".join(str(lib[x["key"]]["flow_resistivity_pa_s_m2"]) for x in foams
                                                       if x["kind"] == "foam" and lib[x["key"]].get("kind") == "delany_bazley"),
                    "material_source": material_source_text(foams, lib),
                    "layers": " | ".join(layer_text(x) for x in smp),
                    "foam_thickness_m": round(total_thickness(run), 6),
                    "foam_mesh_size_m": "; ".join(f"{region_mesh_size(run, x):.5f}" for x in foams)})
        if any(not region_fluid(run, x, f)[2] for f in freqs for x in foams):
            flags.append("DELANY_BAZLEY_OUT_OF_RANGE")
        if any(x["kind"] == "plate" for x in foams):
            row["plate_model"] = ("Crandall hole + end corrections (perforate.py), equivalent-fluid layer; NOT checked against measurements; "
                                  "end resistance factor %g Rs" % __import__("perforate").END_RESISTANCE_FACTOR)
    (d / "history").mkdir(exist_ok=True)
    cv = subprocess.run([str(run_box.CFS), "--version"], capture_output=True, text=True)
    mv = re.search(r"v\.\s*([\d.]+)", cv.stdout + cv.stderr)
    row["cfs_version"] = mv.group(1) if mv else "unknown"
    air_xml = run_box.fill("materials.xml.tmpl", {
        "RHO": TUBE["air"]["density"], "K": TUBE["air"]["bulk_modulus"], "EXTRA_MATERIALS": ""})
    t0 = time.time()
    pa, pb, solved = [], [], 0
    if not per_frequency(run):
        # no foam: the whole sweep is one solve
        (d / "materials.xml").write_text(air_xml)
        (d / f"{stem}.xml").write_text(sim_xml(run, stem))
        cmd = [str(run_box.CFS), "-p", f"{stem}.xml", stem]
        r = subprocess.run(cmd, cwd=d, capture_output=True, text=True)
        with open(d / "run.log", "a") as lf:
            lf.write(f"\n### solve: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
        info = (d / f"{stem}.info.xml").read_text() if (d / f"{stem}.info.xml").exists() else ""
        file_away(d, [f"{stem}.xml", f"{stem}.info.xml"], SOLVER_DIR)
        finished, ok = 'status="finished"' in info, 'solutionIsOkay="yes"' in info
        if finished and r.returncode == 0:
            pa, pb = read_history(d, "mic1", len(freqs)), read_history(d, "mic2", len(freqs))
    else:
        # sample: one solve per frequency on the same mesh (the foam's properties change with frequency)
        finished = ok = True
        for i, f in enumerate(freqs, 1):
            lib = foam_library()
            blocks_by_name = {}
            for x in foams:                                                           # each distinct material once
                if x["material"] in blocks_by_name:
                    continue
                if x["kind"] == "plate":
                    rho, K, _ = region_fluid(run, x, f)
                    blocks_by_name[x["material"]] = eq_material_xml(x["material"], rho, K, f"{x['material']}: perforated plate, equivalent fluid at {f:g} Hz")
                elif lib[x["key"]].get("kind") == "tabulated":
                    pr = foam_properties(run, f, x["key"])[0]
                    blocks_by_name[x["material"]] = eq_material_xml(x["material"], pr["rho_c"], pr["K_c"], f"{x['material']}: user tables, interpolated at {f:g} Hz")
                else:
                    blocks_by_name[x["material"]] = run_box.foam_materials_xml(x["key"], lib, foam_properties(run, f, x["key"])[0])
            blocks = "".join(blocks_by_name.values())
            (d / "materials.xml").write_text(air_xml.replace("</cfsMaterialDataBase>", "") + blocks + "</cfsMaterialDataBase>\n")
            prob = f"{stem}_f{i:03d}"
            (d / f"{prob}.xml").write_text(sim_xml(run, stem, f, f, 1, prefix=f"{i:03d}_"))
            cmd = [str(run_box.CFS), "-p", f"{prob}.xml", prob]
            r = subprocess.run(cmd, cwd=d, capture_output=True, text=True)
            info = (d / f"{prob}.info.xml").read_text() if (d / f"{prob}.info.xml").exists() else ""
            file_away(d, [f"{prob}.xml", f"{prob}.info.xml"], SOLVER_DIR)
            with open(d / "run.log", "a") as lf:
                lf.write(f"\n### solve {i} ({f:g} Hz): {' '.join(cmd)}\n{r.stdout[-400:]}{r.stderr[-400:]}")
            if 'status="finished"' not in info or r.returncode != 0:
                finished = False
                break
            ok = ok and 'solutionIsOkay="yes"' in info
            a1, b1 = read_history(d, f"{i:03d}_mic1", 1), read_history(d, f"{i:03d}_mic2", 1)
            if a1 is None or b1 is None:
                pa = pb = None
                break
            pa += a1
            pb += b1
            solved = i
    solve_time = time.time() - t0
    row.update(solve_time_s=round(solve_time, 2), cfs_finished=finished, solutionIsOkay=ok)
    if not finished:
        row.update(status="FAILED at solve" + (f" (frequency {solved + 1} of {len(freqs)})" if per_frequency(run) else ""), flags=";".join(flags))
        return row
    if pa is None or pb is None or len(pa) != len(freqs):
        row.update(status="FAILED: microphone files incomplete", flags=";".join(flags))
        return row
    rows = analyse(freqs, pa, pb, p_in, run)
    (d / RESULT_DIR).mkdir(exist_ok=True)
    csv_path, svg_path = d / RESULT_DIR / f"{stem}_absorption.csv", d / RESULT_DIR / f"{stem}_absorption.svg"
    write_csv(rows, csv_path)
    svg_path.write_text(plot_svg(rows, f"{name}: {'layered sample' if len(smp) > 1 else 'foam sample' if smp else 'empty'} impedance tube, two-microphone method"))
    graphs = write_graphs(rows, d / RESULT_DIR, stem, f"{name}: impedance tube, two-microphone method")
    a_max = max(abs(x["alpha"]) for x in rows)
    try:                                              # a ParaView script next to the results; never fails the run
        import paraview_script
        row["paraview_script"] = str(paraview_script.write_for_tube(run, d, freqs))
    except Exception as e:
        row["paraview_script_error"] = f"{type(e).__name__}: {e}"
    band = (lo, min(hi, cut))
    in_band = [x for x in rows if band[0] <= x["f_Hz"] <= band[1]]
    row.update({
        "tube_csv": str(csv_path), "tube_plot": str(svg_path), "tube_graphs": "; ".join(str(g) for g in graphs),
        "absorption_coefficient": round(sum(x["alpha"] for x in in_band) / len(in_band), 6) if in_band else "",
        "absorption_max_abs": round(a_max, 6),
        "cuton_hz": round(cut, 1), "absorption_valid_band_hz": f"{band[0]:.0f}-{band[1]:.0f}"})
    if smp:
        errs = [abs(x["alpha_error"]) for x in in_band] or [abs(x["alpha_error"]) for x in rows]
        row.update({"absorption_exact": round(sum(x["alpha_exact"] for x in in_band) / len(in_band), 6) if in_band else "",
                    "absorption_error": round(max(errs), 5), "absorption_error_median": round(sorted(errs)[len(errs) // 2], 5),
                    "absorption_error_all_frequencies_max": round(max(abs(x["alpha_error"]) for x in rows), 5)})
        if max(errs) > SAMPLE_ABS_TOL:
            flags.append(f"ABSORPTION_OFF_FROM_EXACT({max(errs):.3f})")
        if any(not (band[0] <= x["f_Hz"] <= band[1]) for x in rows):
            flags.append("SOME_FREQUENCIES_OUTSIDE_VALID_BAND")
        row["flags"] = ";".join(flags)
        plated = any(is_plate(x) for x in smp)
        row["status"] = (("solved; absorption checked against the exact stack value (the plate as its equivalent fluid, same Delany-Bazley formula for foams; "
                          "this checks the finite-element result, not the plate model against measurements; see README)" if plated else
                          "solved; absorption checked against the exact layer value (same Delany-Bazley formula; see README)")
                         if max(errs) <= SAMPLE_ABS_TOL else "solved; absorption DIFFERS from the exact layer value")
        return row
    rels = sorted(max(x["err_p1_pa"] / x["exact_abs_p1"], x["err_p2_pa"] / x["exact_abs_p2"]) for x in rows
                  if x["exact_abs_p1"] > 1e-9 and x["exact_abs_p2"] > 1e-9)
    row.update({"mic_error_median_pct": round(100 * rels[len(rels) // 2], 2) if rels else "",
                "mic_error_max_pct": round(100 * rels[-1], 1) if rels else ""})
    if rels and rels[-1] > 0.2:
        row["tube_note"] = (f"Near the tube's resonances the microphone pressures differ from the ideal standing wave by up to "
                            f"{100 * rels[-1]:.0f}% (median {100 * rels[len(rels) // 2]:.1f}%). The tube has no loss, so a small shift of "
                            f"a resonance frequency caused by the mesh ({mesh_size(run) * 1000:g} mm size setting) changes the pressure a lot there. A smaller mesh size reduces it. "
                            "The absorption of the empty tube is still 0.")
    if a_max > ALPHA_TOL:
        flags.append(f"EMPTY_TUBE_ALPHA_NOT_ZERO({a_max:.4g})")
    if any(not (lo <= x["f_Hz"] <= min(hi, cut)) for x in rows):
        flags.append("SOME_FREQUENCIES_OUTSIDE_VALID_BAND")
    row["flags"] = ";".join(flags)
    row["status"] = ("solved; absorption is 0, as it must be for a lossless tube (true by construction); the microphone pressures are compared with the exact standing wave" if a_max <= ALPHA_TOL
                     else "solved; absorption is NOT 0 for a lossless tube: something is wrong (loss in the model or a complex source)")
    return row
