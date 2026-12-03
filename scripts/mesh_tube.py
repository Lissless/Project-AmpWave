#!/usr/bin/env python3
"""The impedance tube run on a mesh the user supplies. Standard library only.

The user uploads a mesh of the WHOLE tube with the sample already in it (an ANSYS-style `.cdb`, as exported by Cubit). The mesh must
hold three named groups:

    Air     (elements)  every element of the air,
    Sample  (elements)  every element of the sample (spelled exactly so),
    source  (nodes)     the nodes of the inlet face, where the pressure is applied (called `source` in the solver's input).

The user then picks the material of the Sample from the materials library (a foam or a table material). The run follows the
instructions of the engineer's `sim_run.xml` (one harmonic sweep, the material read from four tables by frequency with
`sample1D`, `complexFluid="yes"` on the Sample region, the pressure at `source`, two microphone points) and afterwards produces
every output the built-in tube does: CSV and plot (two-microphone method), the solver files, the ParaView script and the summary row.

What is checked about a mesh (`inspect`): the groups, hexahedra only (8-node), every element in exactly one of Air and Sample, no
inverted or flat elements, the tube is the project's tube (axis y, radius 19.9 mm, inlet face at y = 0, in metres), the source nodes
lie on the inlet, the Sample touches the Air through shared nodes, the microphones are in the air in front of the sample, and the
size limits. The exact layer value for comparison exists only when the sample is a flat-faced disc that fills the bore and reaches
the end of the tube; for any other shape the run is made without one and says so.

The mesh is kept as a library entry under meshes_user/<name>/ (mesh.cdb and meta.json with a SHA-256, checked again before each run).
Meshes may be restricted data: they stay on this machine and are not part of the source repository.
"""
import cmath
import hashlib
import json
import math
import re
import shutil
import subprocess
import time
from pathlib import Path

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
MESH_DIR = HERE / "meshes_user"
MAX_FILE_BYTES = 30_000_000
MAX_ELEMENTS = 300_000
MAX_NODES = 400_000
MIN_ELEMENTS_PER_WAVELENGTH = 8          # below this (longest edge of a linear element) a warning is raised
MAX_ASPECT = 20.0
RADIUS_TOL = 0.02                         # relative; the microphone method and the band limits assume the project's tube
FLAT_TOL_M = 1e-6
AXIS_TOL_M = 5e-4
REGIONS = {"air": "Air", "sample": "Sample", "source": "source"}
NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
# hexahedron: the three neighbours of each corner, ordered so that a right-handed element has a positive triple product everywhere
_CORNERS = [(0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7), (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2), (7, 6, 4, 3)]
_EDGES = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]


class MeshError(ValueError):
    """A mesh that cannot be used; the message says why in plain words."""


# ------------------------------------------------------------------------------------------------ reading a .cdb

def _widths(fmt_line):
    """Field widths of a fixed-format line such as `(3i9,6e20.13)` or `(19i9)` or `(8i10)`: [(kind, count, width), ...]."""
    return [(k, int(c or 1), int(w)) for c, k, w in re.findall(r"(\d*)([ie])(\d+)", fmt_line.lower())]


def _ints(line, width):
    n = len(line.rstrip("\n")) // width
    return [int(line[i * width:(i + 1) * width]) for i in range(n) if line[i * width:(i + 1) * width].strip()]


def parse_cdb(text):
    """Read the blocks of an ANSYS-style .cdb: {"nodes": {id: (x, y, z)}, "elements": {id: (material, type, (node ids))},
    "components": {name: (kind "ELEM" or "NODE", [ids])}, "unsupported_elements": count of elements with more than 8 nodes}.
    Raises MeshError for a file that is not readable as one."""
    lines = text.split("\n")
    nodes, elements, comps, unsupported = {}, {}, {}, 0
    i, n = 0, len(lines)
    while i < n:
        head = lines[i].strip()
        up = head.upper()
        if up.startswith("NBLOCK"):
            fmt = _widths(lines[i + 1])
            iw = fmt[0][2]
            ni = fmt[0][1]
            fw = fmt[1][2] if len(fmt) > 1 else 20
            i += 2
            while i < n and lines[i].strip() and not lines[i].strip().startswith(("N,", "-1")):
                ln = lines[i]
                try:
                    nid = int(ln[:iw])
                    base = ni * iw
                    x, y, z = (float(ln[base + k * fw: base + (k + 1) * fw]) for k in range(3))
                except ValueError:
                    raise MeshError(f"line {i + 1}: a node line could not be read")
                nodes[nid] = (x, y, z)
                i += 1
            continue
        if up.startswith("EBLOCK"):
            fmt = _widths(lines[i + 1])
            w = fmt[0][2]
            i += 2
            while i < n and lines[i].strip() and not lines[i].strip().startswith("-1"):
                f = _ints(lines[i], w)
                if len(f) < 12:
                    raise MeshError(f"line {i + 1}: an element line could not be read")
                nn = f[8]
                if nn > 8 or len(f) < 11 + nn:
                    unsupported += 1
                    i += 2 if nn > 8 else 1                   # a long element continues on the next line
                    continue
                elements[f[10]] = (f[0], f[1], tuple(f[11:11 + nn]))
                i += 1
            continue
        if up.startswith("CMBLOCK"):
            parts = [p.strip() for p in head.split(",")]
            if len(parts) < 4:
                raise MeshError(f"line {i + 1}: a component header could not be read")
            name, kind, count = parts[1], parts[2].upper(), int(parts[3])
            w = _widths(lines[i + 1])[0][2]
            i += 2
            ids = []
            while len(ids) < count and i < n:
                ids += _ints(lines[i], w)
                i += 1
            comps[name] = (kind, ids[:count])
            continue
        i += 1
    if not nodes or not elements:
        raise MeshError("no nodes or no elements were found: this does not look like an ANSYS-style .cdb file")
    return {"nodes": nodes, "elements": elements, "components": comps, "unsupported_elements": unsupported}


# ------------------------------------------------------------------------------------------------ checking a mesh

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _det(a, b, c):
    return (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]))


def _dist(a, b):
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def inspect(m):
    """Check a parsed mesh. Returns (info, problems): info holds the numbers the page and the run use, problems is a list of
    {"level": "error" or "warning", "code", "message"}. A mesh is usable when there is no error."""
    import tube_env
    T = tube_env.TUBE
    P = []

    def err(code, msg):
        P.append({"level": "error", "code": code, "message": msg})

    def warn(code, msg):
        P.append({"level": "warning", "code": code, "message": msg})

    nodes, elements, comps = m["nodes"], m["elements"], m["components"]
    info = {"n_nodes": len(nodes), "n_elements": len(elements), "groups": {k: [v[0], len(v[1])] for k, v in comps.items()}}
    if len(nodes) > MAX_NODES or len(elements) > MAX_ELEMENTS:
        err("MESH_TOO_LARGE", f"{len(nodes):,} nodes and {len(elements):,} elements; the limits are {MAX_NODES:,} and {MAX_ELEMENTS:,}")
        return info, P
    if m["unsupported_elements"]:
        err("ELEMENT_TYPE", f"{m['unsupported_elements']} elements have more than 8 nodes; only 8-node hexahedra are supported")
    # the groups, spelled exactly
    ok_groups = True
    for need, kind in (("Air", "ELEM"), ("Sample", "ELEM"), ("source", "NODE")):
        got = comps.get(need)
        if got is None:
            near = [k for k in comps if k.lower() == need.lower()]
            hint = f' (found "{near[0]}": the name must be spelled exactly "{need}")' if near else f" (the file has: {', '.join(comps) or 'no groups'})"
            err("GROUP_MISSING", f'the mesh has no {"element" if kind == "ELEM" else "node"} group named "{need}"' + hint)
            ok_groups = False
        elif got[0] != kind:
            err("GROUP_KIND", f'the group "{need}" holds {got[0].lower()}s; it must hold {"elements" if kind == "ELEM" else "nodes"}')
            ok_groups = False
    if not ok_groups:
        return info, P
    air_ids, smp_ids, src_ids = set(comps["Air"][1]), set(comps["Sample"][1]), set(comps["source"][1])
    if air_ids & smp_ids:
        err("REGIONS_OVERLAP", f"{len(air_ids & smp_ids)} elements are in both Air and Sample")
    unassigned = [e for e in elements if e not in air_ids and e not in smp_ids]
    if unassigned:
        err("ELEMENT_NOT_IN_A_REGION", f"{len(unassigned)} elements are in neither Air nor Sample; every element must be in one of them")
    missing = [e for e in air_ids | smp_ids if e not in elements]
    if missing:
        err("GROUP_ELEMENT_MISSING", f"the groups name {len(missing)} elements that are not in the mesh")
    if any(len(set(v[2])) != 8 for v in elements.values()):
        err("ELEMENT_TYPE", "some elements are not 8-node hexahedra (collapsed or repeated nodes); only full hexahedra are supported")
    if any(nid not in nodes for v in elements.values() for nid in v[2]):
        err("NODE_MISSING", "some elements use nodes that are not in the file")
    if any(e["level"] == "error" for e in P):
        return info, P
    used = {nid for v in elements.values() for nid in v[2]}
    ys = [nodes[k][1] for k in used]
    ymin, ymax = min(ys), max(ys)
    rad = max(math.hypot(nodes[k][0], nodes[k][2]) for k in used)
    cx = (min(nodes[k][0] for k in used) + max(nodes[k][0] for k in used)) / 2
    cz = (min(nodes[k][2] for k in used) + max(nodes[k][2] for k in used)) / 2
    info.update({"y_min_m": ymin, "y_max_m": ymax, "radius_m": rad})
    if ymax > 5 or rad > 1:
        err("UNITS", f"the mesh is {ymax:g} long and {rad:g} wide in the file's units: this looks like millimetres; the mesh must be in metres")
        return info, P
    if abs(cx) > AXIS_TOL_M or abs(cz) > AXIS_TOL_M:
        err("AXIS", "the tube axis must be the y axis through x = 0 and z = 0 (the microphones sit on it)")
    if abs(rad - T["radius_m"]) > RADIUS_TOL * T["radius_m"]:
        err("RADIUS", f"the tube radius is {rad * 1000:.2f} mm; this tool's microphone method and frequency limits are for the project's "
                      f"tube of {T['radius_m'] * 1000:.1f} mm (within {RADIUS_TOL * 100:g}%)")
    if abs(ymin) > FLAT_TOL_M:
        err("INLET_NOT_AT_ZERO", f"the mesh must start at y = 0 (the inlet face); it starts at y = {ymin:g} m")
    inlet = {k for k in used if abs(nodes[k][1] - ymin) <= FLAT_TOL_M}
    if not src_ids <= set(nodes):
        err("SOURCE_NODES", "the source group names nodes that are not in the mesh")
    elif any(abs(nodes[k][1] - ymin) > FLAT_TOL_M for k in src_ids):
        err("SOURCE_NOT_ON_INLET", "every node of the source group must lie on the inlet face (the end at y = 0)")
    elif len(src_ids) < len(inlet):
        warn("SOURCE_PARTIAL", f"the source group holds {len(src_ids)} of the {len(inlet)} nodes on the inlet face; the rest of the inlet is a rigid wall")
    air_nodes = {k for e in air_ids for k in elements[e][2]}
    smp_nodes = {k for e in smp_ids for k in elements[e][2]}
    shared = air_nodes & smp_nodes
    if not shared:
        err("NOT_CONFORMING", "Air and Sample share no nodes; the mesh must be conforming where the sample touches the air")
        return info, P
    face = min(nodes[k][1] for k in shared)
    face_top = max(nodes[k][1] for k in shared)
    flat = face_top - face <= FLAT_TOL_M
    smp_top = max(nodes[k][1] for k in smp_nodes)
    air_top = max(nodes[k][1] for k in air_nodes)
    fills = max(math.hypot(nodes[k][0], nodes[k][2]) for k in shared) >= 0.98 * rad
    reaches = smp_top >= ymax - FLAT_TOL_M
    air_behind = air_top > face_top + FLAT_TOL_M
    reasons = []
    if not flat:
        reasons.append("the front face of the sample is not flat")
    if not fills:
        reasons.append("the sample does not fill the bore")
    if not reaches:
        reasons.append("the sample does not reach the end of the tube")
    if air_behind:
        reasons.append("there is air behind or beside the sample")
    info.update({"face_y_m": face, "face_top_y_m": face_top, "flat_face": flat, "fills_bore": fills, "reaches_end": reaches,
                 "air_behind_sample": air_behind, "sample_thickness_m": smp_top - face, "exact_available": not reasons,
                 "no_exact_reason": "; ".join(reasons), "source_nodes": len(src_ids), "n_air": len(air_ids), "n_sample": len(smp_ids)})
    if reasons:
        warn("NO_EXACT_VALUE", "no exact layer value can be given for this sample (" + "; ".join(reasons) + "); the run is made without the comparison, "
             f"and absorption is referred to the plane y = {face:.4f} m, the front-most point of the sample")
    near_mic = T["mic_near_y_m"]
    if face - near_mic < tube_env.SAMPLE_CLEARANCE_M:
        err("MICROPHONE_TOO_CLOSE", f"the front of the sample (y = {face * 1000:.1f} mm) is closer than {tube_env.SAMPLE_CLEARANCE_M * 1000:g} mm "
            f"to the nearer microphone (y = {near_mic * 1000:.1f} mm)")
    if any(not (ymin < y < face) for y in (T["mic_far_y_m"], near_mic)):
        err("MICROPHONE_OUTSIDE_AIR", "both microphone points (y = 264.64 and 296.39 mm, on the axis) must lie in the air in front of the sample")
    # element quality and size
    pos = neg = zero = 0
    edge_air = edge_smp = 0.0
    edge_min = float("inf")
    worst_aspect = 0.0
    for eid, (_, _, nn) in elements.items():
        c = [nodes[k] for k in nn]
        for (i, a, b, d) in _CORNERS:
            j = _det(_sub(c[a], c[i]), _sub(c[b], c[i]), _sub(c[d], c[i]))
            if j > 0:
                pos += 1
            elif j < 0:
                neg += 1
            else:
                zero += 1
        lens = [_dist(c[a], c[b]) for a, b in _EDGES]
        lo, hi = min(lens), max(lens)
        edge_min = min(edge_min, lo)
        worst_aspect = max(worst_aspect, hi / lo if lo > 0 else float("inf"))
        if eid in smp_ids:
            edge_smp = max(edge_smp, hi)
        else:
            edge_air = max(edge_air, hi)
    if zero or (pos and neg):
        err("BAD_ELEMENTS", "some elements are inverted or have no volume" if neg and pos else "some elements have no volume")
    if worst_aspect > MAX_ASPECT:
        warn("ELEMENT_ASPECT", f"the most stretched element has its longest edge {worst_aspect:.0f} times its shortest; accuracy may suffer")
    info.update({"edge_air_max_m": edge_air, "edge_sample_max_m": edge_smp, "edge_min_m": edge_min, "worst_aspect": round(worst_aspect, 2),
                 "left_handed": bool(neg and not pos)})
    return info, P


def read(path_or_text, is_text=False):
    """Parse and check a .cdb: (mesh, info, problems). Raises MeshError for an unreadable file."""
    text = path_or_text if is_text else Path(path_or_text).read_text(errors="replace")
    m = parse_cdb(text)
    info, problems = inspect(m)
    return m, info, problems


# ------------------------------------------------------------------------------------------------ the library of meshes

def check_name(name):
    if not isinstance(name, str) or not NAME_OK.match(name):
        raise MeshError("the mesh name must be 1 to 40 letters, digits, underscores or hyphens, starting with a letter or digit")
    if any(p.name.lower() == name.lower() for p in MESH_DIR.glob("*") if p.is_dir()):
        raise MeshError(f'a mesh named "{name}" already exists (names are not case-sensitive); delete it first or choose another name')
    return name


def _summary(info):
    keys = ("n_nodes", "n_elements", "n_air", "n_sample", "radius_m", "y_max_m", "face_y_m", "sample_thickness_m", "flat_face", "fills_bore",
            "exact_available", "no_exact_reason", "edge_air_max_m", "edge_sample_max_m", "source_nodes", "worst_aspect")
    return {k: info[k] for k in keys if k in info}


def add(name, text, source_name=""):
    """Store a mesh: parse, check, and keep it only when there is no error. Returns {"name", "summary", "warnings"}."""
    if not isinstance(text, str) or not text.strip():
        raise MeshError("send the text of the .cdb file")
    if len(text.encode("utf-8", "replace")) > MAX_FILE_BYTES:
        raise MeshError(f"the file is over {MAX_FILE_BYTES // 1_000_000} MB")
    check_name(name)
    _, info, problems = read(text, is_text=True)
    errors = [p["message"] for p in problems if p["level"] == "error"]
    if errors:
        raise MeshError("; ".join(errors))
    d = MESH_DIR / name
    d.mkdir(parents=True, exist_ok=False)
    data = text.encode("utf-8", "replace")
    (d / "mesh.cdb").write_bytes(data)
    meta = {"name": name, "source_name": str(source_name)[:120], "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data),
            "added": time.strftime("%Y-%m-%d %H:%M:%S"), "summary": _summary(info), "warnings": [p for p in problems if p["level"] == "warning"]}
    (d / "meta.json").write_text(json.dumps(meta, indent=2))
    return {"name": name, "summary": meta["summary"], "warnings": meta["warnings"]}


def delete(name):
    if not isinstance(name, str) or not NAME_OK.match(name) or not (MESH_DIR / name / "meta.json").is_file():
        raise MeshError("no such mesh")
    shutil.rmtree(MESH_DIR / name)


def meta(name):
    """The stored description of a mesh, or None."""
    if not isinstance(name, str) or not NAME_OK.match(name):
        return None
    try:
        return json.loads((MESH_DIR / name / "meta.json").read_text())
    except (OSError, ValueError):
        return None


def describe():
    """Every stored mesh, for the page."""
    out = []
    if MESH_DIR.is_dir():
        for p in sorted(MESH_DIR.iterdir()):
            mt = meta(p.name) if p.is_dir() else None
            if mt:
                out.append({k: mt[k] for k in ("name", "source_name", "added", "summary", "warnings", "bytes")})
    return out


def cdb_path(name):
    """The stored file of a mesh, after its SHA-256 has been checked again."""
    mt = meta(name)
    if mt is None:
        raise MeshError(f'no mesh named "{name}" in the mesh library')
    p = MESH_DIR / name / "mesh.cdb"
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != mt["sha256"]:
        raise MeshError(f'the stored file of mesh "{name}" has changed since it was added; delete it and add it again')
    return p


# ------------------------------------------------------------------------------------------------ materials and the solver input

def library_entry(key):
    import tube_env
    e = tube_env.foam_library().get(key) if isinstance(key, str) else None
    return e if isinstance(e, dict) and e.get("kind") in ("delany_bazley", "tabulated") else None


def properties(key, f):
    """(rho_c, K_c, in_range) of a library foam or table material at frequency f."""
    import tube_env
    pr, _ = tube_env.foam_properties({}, f, key)
    return pr["rho_c"], pr["K_c"], pr["in_range"]


def tables_text(key, freqs):
    """The four tables the solver reads by frequency: {"rho_real": text, ...}. One frequency gets a second row 1 Hz above (the
    solver's interpolation needs two) holding the same values."""
    pts = [(f,) + properties(key, f)[:2] for f in freqs]
    if len(pts) == 1:
        pts.append((pts[0][0] + 1.0, pts[0][1], pts[0][2]))
    cols = {"rho_real": lambda p: p[1].real, "rho_imag": lambda p: p[1].imag, "K_real": lambda p: p[2].real, "K_imag": lambda p: p[2].imag}
    return {k: "".join(f"{p[0]:.6f}\t{fn(p):.10e}\n" for p in pts) for k, fn in cols.items()}


def material_xml(key, air_xml):
    body = (f'<material name="{key}">\n  <acoustic>\n    <density><linear>\n      <real> sample1D(\'rho_real.txt\',f,1) </real>\n'
            f'      <imag> sample1D(\'rho_imag.txt\',f,1) </imag>\n    </linear></density>\n    <compressionModulus><linear>\n'
            f'      <real> sample1D(\'K_real.txt\',f,1) </real>\n      <imag> sample1D(\'K_imag.txt\',f,1) </imag>\n'
            f'    </linear></compressionModulus>\n  </acoustic>\n</material>\n')
    return air_xml.replace("</cfsMaterialDataBase>", "") + body + "</cfsMaterialDataBase>\n"


def sim_xml(run, stem):
    """The solver input, laid out as the engineer's sim_run.xml: the mesh, the materials file, one harmonic sweep, the pressure at
    the `source` group, complexFluid on the Sample region, two microphone points."""
    import tube_env
    T = tube_env.TUBE
    mics = "".join(f'''
          <sensorArray type="acouPressure" fileName="history/{nm}">
            <parametric>
              <list comp="x" start="0" stop="0" inc="0" />
              <list comp="y" start="{y}" stop="{y}" inc="0" />
              <list comp="z" start="0" stop="0" inc="0" />
            </parametric>
          </sensorArray>''' for nm, y in (("mic1", T["mic_far_y_m"]), ("mic2", T["mic_near_y_m"])))
    return f'''<cfsSimulation xmlns="http://www.cfs++.org/simulation"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">

  <fileFormats>
    <input>
      <!-- the user's mesh: air and sample as separate volumes, conforming at the interface -->
      <cdb fileName="{stem}.cdb"></cdb>
    </input>
    <output>
      <hdf5 />
      <text />
    </output>
    <materialData file="materials.xml" format="xml"/>
  </fileFormats>

  <domain geometryType="3d">
    <regionList>
      <!-- names must match the volume regions in the .cdb -->
      <region name="Air" material="air"></region>
      <region name="Sample" material="{run["mesh"]["material"]}"></region>
    </regionList>
  </domain>

  <sequenceStep index="1">
    <analysis>
      <harmonic>
        <numFreq>{int(run["num_freq"])}</numFreq>
        <startFreq>{float(run["freq_start"])}</startFreq>
        <stopFreq>{float(run["freq_stop"])}</stopFreq>
        <sampling>linear</sampling>
      </harmonic>
    </analysis>
    <pdeList>
      <acoustic formulation="acouPressure">
        <regionList>
          <region name="Air"/>
          <region name="Sample" complexFluid="yes"/>
        </regionList>
        <bcsAndLoads>
          <pressure name="source" value="{run.get("source_pa", tube_env.DEFAULT_SOURCE_PA)}"></pressure>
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


def estimate(run):
    """Rough cost: (nodes, hexahedra) from the stored mesh; one solve for the whole sweep. Calibrated on the engineer's 2,501-node mesh
    (100 frequencies in 1.2 s) and on the built-in tube (about 20,000 nodes, 1.5 s per frequency); orders of magnitude only."""
    mt = meta(run["mesh"]["name"]) if isinstance(run.get("mesh"), dict) else None
    s = (mt or {}).get("summary", {})
    nodes, els = s.get("n_nodes", 0), s.get("n_elements", 0)
    n = int(run.get("num_freq", 1))
    per_f = max(0.005, 1.5 * (nodes / 20000) ** 2.0)
    return {"tets": els, "nodes": nodes, "seconds": 3 + n * per_f}


# ------------------------------------------------------------------------------------------------ the run

def exact_stack(key, thickness):
    def at(f):
        rho, K, _ = properties(key, f)
        return [{"thickness": thickness, "rho_eff": rho, "K_eff": K}]
    return at


def analyse(freqs, pa, pb, face_y, exact=None):
    """Per-frequency rows (as tube_env.analyse): absorption from the two microphones referred to the plane y = face_y, and the exact
    layer value when it exists."""
    import absorption
    import tube_env
    T = tube_env.TUBE
    c = tube_env.speed_of_sound()
    x1, x2 = face_y - T["mic_far_y_m"], face_y - T["mic_near_y_m"]
    rows = []
    for f, a, b in zip(freqs, pa, pb):
        k = 2 * math.pi * f / c
        r = absorption.reflection_coefficient(a, b, x1, x2, k, 0.0)
        z = (1 + r) / (1 - r) if abs(1 - r) > 1e-12 else complex("inf")
        row = {"f_Hz": f, "alpha": 1 - abs(r) ** 2, "abs_R": abs(r), "Re_Z_norm": z.real, "Im_Z_norm": z.imag,
               "Re_p1": a.real, "Im_p1": a.imag, "Re_p2": b.real, "Im_p2": b.imag, "abs_p1": abs(a), "abs_p2": abs(b),
               "coherence": tube_env.coherence(a, b)}
        if exact is not None:
            row["alpha_exact"] = absorption.stack_absorption(f, exact(f), T["air"]["density"], c)
            row["alpha_error"] = row["alpha"] - row["alpha_exact"]
        rows.append(row)
    return rows


def run_one(run, out_root):
    """Run the tube on the user's mesh: copy the mesh, write the tables, the materials and the solver input, solve once, analyse and write
    every output of the built-in tube. Returns a summary row; never raises for a failed solve."""
    import paraview_script
    import run_box
    import tube_env
    T = tube_env.TUBE
    name = run["name"]
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    series = run.get("series") or ""
    d = out_root / "runs" / series / stem
    d.mkdir(parents=True, exist_ok=True)
    freqs = tube_env.frequencies(run)
    lo, hi, cut = tube_env.limits_hz()
    key, mname = run["mesh"]["material"], run["mesh"]["name"]
    row = {"run": name, "series": series, "group": "", "status": "implemented (not tested)",
           "frequency_hz": f"{freqs[0]:g}-{freqs[-1]:g}" if len(freqs) > 1 else f"{freqs[0]:g}", "environment": tube_env.ENV_ID,
           "num_freq": len(freqs), "c_m_s": round(tube_env.speed_of_sound(), 3), "mesh_source": f"uploaded mesh {mname}", "material": key}
    flags = []
    try:
        src = cdb_path(mname)
        _, info, problems = read(src)
    except (MeshError, OSError) as e:
        row.update(status=f"FAILED: {e}", flags="")
        return row
    if any(p["level"] == "error" for p in problems):
        row.update(status="FAILED: " + "; ".join(p["message"] for p in problems if p["level"] == "error"), flags="")
        return row
    entry = library_entry(key)
    if entry is None:
        row.update(status="FAILED: the sample material must be a foam or a table material from the library", flags="")
        return row
    t_smp, face = info["sample_thickness_m"], info["face_y_m"]
    row.update({"object": f"impedance_tube mesh {mname} + {key} {t_smp * 1000:g} mm", "layers": f"{key} {t_smp * 1000:g} mm (uploaded mesh {mname})",
                "foam_thickness_m": round(t_smp, 6), "mesh_name": mname, "mesh_sha256": meta(mname)["sha256"], "nodes": info["n_nodes"],
                "tets": info["n_elements"], "mesh_elements": f'{info["n_elements"]} hexahedra ({info["n_air"]} air, {info["n_sample"]} sample)',
                "sample_face_y_m": round(face, 6), "sample_flat_face": info["flat_face"],
                "mesh_edge_max_air_m": round(info["edge_air_max_m"], 6), "mesh_edge_max_sample_m": round(info["edge_sample_max_m"], 6)})
    row["material_source"] = ("ILLUSTRATIVE generic value, not measured" if entry["kind"] == "delany_bazley" else
                              f"user tables: {key} (the user's own values, not checked against measurements)")
    if entry["kind"] == "delany_bazley":
        row["foam_flow_resistivity"] = entry["flow_resistivity_pa_s_m2"]
    if any(not properties(key, f)[2] for f in freqs):
        flags.append("DELANY_BAZLEY_OUT_OF_RANGE")
    shutil.copyfile(src, d / f"{stem}.cdb")
    (d / "history").mkdir(exist_ok=True)
    for tname, text in tables_text(key, freqs).items():
        (d / f"{tname}.txt").write_text(text)
    air_xml = run_box.fill("materials.xml.tmpl", {"RHO": T["air"]["density"], "K": T["air"]["bulk_modulus"], "EXTRA_MATERIALS": ""})
    (d / "materials.xml").write_text(material_xml(key, air_xml))
    (d / f"{stem}.xml").write_text(sim_xml(run, stem))
    cv = subprocess.run([str(run_box.CFS), "--version"], capture_output=True, text=True)
    mv = re.search(r"v\.\s*([\d.]+)", cv.stdout + cv.stderr)
    row["cfs_version"] = mv.group(1) if mv else "unknown"
    t0 = time.time()
    cmd = [str(run_box.CFS), "-p", f"{stem}.xml", stem]
    r = subprocess.run(cmd, cwd=d, capture_output=True, text=True)
    (d / "run.log").write_text(f"### the mesh is the user's file {mname}.cdb (not remeshed)\n### solve: {' '.join(cmd)}\n{r.stdout}{r.stderr}")
    info_xml = (d / f"{stem}.info.xml").read_text() if (d / f"{stem}.info.xml").exists() else ""
    tube_env.file_away(d, [f"{stem}.xml", f"{stem}.info.xml"], tube_env.SOLVER_DIR)
    finished, ok = 'status="finished"' in info_xml and r.returncode == 0, 'solutionIsOkay="yes"' in info_xml
    row.update(solve_time_s=round(time.time() - t0, 2), cfs_finished=finished, solutionIsOkay=ok)
    if not finished:
        row.update(status="FAILED at solve", flags=";".join(flags))
        return row
    pa, pb = tube_env.read_history(d, "mic1", len(freqs)), tube_env.read_history(d, "mic2", len(freqs))
    if pa is None or pb is None:
        row.update(status="FAILED: microphone files incomplete", flags=";".join(flags))
        return row
    exact = exact_stack(key, t_smp) if info["exact_available"] else None
    rows = analyse(freqs, pa, pb, face, exact)
    (d / tube_env.RESULT_DIR).mkdir(exist_ok=True)
    csv_path, svg_path = d / tube_env.RESULT_DIR / f"{stem}_absorption.csv", d / tube_env.RESULT_DIR / f"{stem}_absorption.svg"
    tube_env.write_csv(rows, csv_path)
    svg_path.write_text(tube_env.plot_svg(rows, f"{name}: {key} sample in an uploaded mesh, two-microphone method"))
    graphs = tube_env.write_graphs(rows, d / tube_env.RESULT_DIR, stem, f"{name}: {key} sample in an uploaded mesh, two-microphone method")
    row["tube_graphs"] = "; ".join(str(g) for g in graphs)
    try:
        row["paraview_script"] = str(paraview_script.write_for_mesh_tube(run, d, freqs, info))
    except Exception as e:
        row["paraview_script_error"] = f"{type(e).__name__}: {e}"
    band = (lo, min(hi, cut))
    in_band = [x for x in rows if band[0] <= x["f_Hz"] <= band[1]]
    row.update({"tube_csv": str(csv_path), "tube_plot": str(svg_path), "cuton_hz": round(cut, 1),
                "absorption_valid_band_hz": f"{band[0]:.0f}-{band[1]:.0f}", "absorption_max_abs": round(max(abs(x["alpha"]) for x in rows), 6),
                "absorption_coefficient": round(sum(x["alpha"] for x in in_band) / len(in_band), 6) if in_band else ""})
    if any(not (band[0] <= x["f_Hz"] <= band[1]) for x in rows):
        flags.append("SOME_FREQUENCIES_OUTSIDE_VALID_BAND")
    # the element size against the wavelength in the sample at the top frequency
    f_top = max(freqs)
    rho, K, _ = properties(key, f_top)
    lam_air = tube_env.speed_of_sound() / f_top
    k_smp = 2 * math.pi * f_top * cmath.sqrt(rho / K)
    lam_smp = 2 * math.pi / abs(k_smp.real) if k_smp.real else lam_air
    per_smp, per_air = lam_smp / info["edge_sample_max_m"], lam_air / info["edge_air_max_m"]
    row["elements_per_wavelength_sample_air"] = f"{per_smp:.1f} / {per_air:.1f}"
    if min(per_smp, per_air) < MIN_ELEMENTS_PER_WAVELENGTH:
        flags.append("MESH_COARSE_FOR_FREQUENCY")
    if exact is not None:
        errs = [abs(x["alpha_error"]) for x in in_band] or [abs(x["alpha_error"]) for x in rows]
        row.update({"absorption_exact": round(sum(x["alpha_exact"] for x in in_band) / len(in_band), 6) if in_band else "",
                    "absorption_error": round(max(errs), 5), "absorption_error_median": round(sorted(errs)[len(errs) // 2], 5),
                    "absorption_error_all_frequencies_max": round(max(abs(x["alpha_error"]) for x in rows), 5)})
        if max(errs) > tube_env.SAMPLE_ABS_TOL:
            flags.append(f"ABSORPTION_OFF_FROM_EXACT({max(errs):.3f})")
        row["status"] = ("solved on the uploaded mesh; absorption checked against the exact layer value (same material values; see README)"
                         if max(errs) <= tube_env.SAMPLE_ABS_TOL else "solved on the uploaded mesh; absorption DIFFERS from the exact layer value")
    else:
        row["status"] = "solved on the uploaded mesh; no exact value for this sample (" + info["no_exact_reason"] + ")"
        flags.append("NO_EXACT_VALUE")
    row["flags"] = ";".join(flags)
    return row
