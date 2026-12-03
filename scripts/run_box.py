#!/usr/bin/env python3
"""Steps 1-2 driver: rigid box, optional rigid cylinder, plane-wave check (empty box only). Standard library only.

Usage: python3 -I scripts/run_box.py manifests/manifest_box.json [--check-only]
(every manifest is checked by validate_manifest.py first; runs with errors are not run)

For each run in the manifest: pre-run checks, write .geo/.xml/materials.xml from templates,
mesh with Gmsh, mesh checks, solve with cfs, convert with cfstool, compare to
p(x) = cos(kx)/cos(kL) (rigid end at x = 0, pressure source at x = L), append to summary.csv.
With an "object" in the manifest the plane-wave formula no longer applies: the run is checked for tagging,
volume and a clean solve, and probe pressures are reported (no theory check).
Flags are reported, never silently fixed. Status labels come from this code.
"""
import cmath, csv, json, math, re, subprocess, sys, time
from pathlib import Path
from string import Template

CODE = Path(__file__).resolve().parent     # the scripts folder
HERE = CODE.parent                          # the repository root: templates, runs, meshes, materials live here
if str(CODE) not in sys.path:   # python3 -I does not add the script folder, and validate_manifest lives here
    sys.path.insert(0, str(CODE))
import tools          # where openCFS, Gmsh and ParaView are: environment variable, PATH, then usual places (see tools.py)
GMSH = tools.find("gmsh")
CFS = Path(tools.find("cfs"))
CFSTOOL = Path(tools.find("cfstool"))
RESONANCE_TOL = 0.02  # flag within 2 percent of a resonance


def fill(tmpl_name, values):
    return Template((HERE / "templates" / tmpl_name).read_text()).substitute(values)


def prerun_checks(run, c):
    """Return (flags, info). Does not change any input."""
    f = run["frequency_hz"]
    L, W, H = (run["box"][k] for k in ("L", "W", "H"))
    flags = []
    if run.get("sources"):
        # point sources in a closed rigid box: modes f = c/2 * sqrt((i/L)^2 + (j/W)^2 + (k/H)^2)
        res = sorted(c / 2 * math.sqrt((i / L) ** 2 + (j / W) ** 2 + (k / H) ** 2)
                     for i in range(0, 8) for j in range(0, 8) for k in range(0, 8) if (i, j, k) != (0, 0, 0))
        nearest = min(res, key=lambda r: abs(f - r) / r)
        if abs(f - nearest) / nearest <= RESONANCE_TOL:
            flags.append(f"NEAR_RESONANCE({nearest:.1f}Hz)")
        return flags, {"resonances_hz": [round(r, 1) for r in res[:3]], "cuton_hz": None}
    # Rigid end at x=0, pressure source at x=L: f_n = (2n-1) c / (4L)
    res = [(2 * n - 1) * c / (4 * L) for n in range(1, 6)]
    nearest = min(res, key=lambda r: abs(f - r) / r)
    if abs(f - nearest) / nearest <= RESONANCE_TOL:
        flags.append(f"NEAR_RESONANCE({nearest:.1f}Hz)")
    # First transverse mode of a rigid rectangular duct: c / (2 * larger cross-section side)
    cuton = c / (2 * max(W, H))
    if f >= cuton:
        flags.append(f"ABOVE_CUTON({cuton:.1f}Hz)")
    return flags, {"resonances_hz": [round(r, 1) for r in res[:3]], "cuton_hz": round(cuton, 1)}


def point_sources(run):
    """[(position, pressure at 1 m in Pa, phase in degrees), ...] for point sources, or None when the run uses the
    plane-wave source on the end face (source_pa)."""
    s = run.get("sources")
    if not s:
        return None
    return [(tuple(float(v) for v in x["position"]), float(x["pressure_at_1m_pa"]), float(x.get("phase_deg", 0.0)))
            for x in s]


def loads_xml(run):
    """Solver loads. Plane-wave: a pressure on the end face. Point sources: one nodal source each.
    The nodal value is 4*pi*p1*(1 m), which equals omega*rho*Q for a volume velocity Q whose free-field pressure at
    1 m is p1; the phase is 90 degrees plus the source phase. Calibrated against the exact closed-box solution
    (README, point sources)."""
    srcs = point_sources(run)
    if srcs is None:
        return f'          <pressure name="source" value="{run["source_pa"]}"></pressure>'
    return "\n".join(
        f'          <rhsValues name="src{i + 1}" value="{4 * math.pi * p1:.9g}" phase="{90 + ph:.9g}"></rhsValues>'
        for i, (_, p1, ph) in enumerate(srcs))


def source_geo(run, air_expr):
    """Gmsh lines that embed each point source in the air volume so that it becomes a mesh node."""
    lines = ["//+", "// Point sources: each is a mesh node embedded in the air (added by run_box.py)."]
    for i, (pos, _, _) in enumerate(point_sources(run)):
        n = i + 1
        lines += [f"sp{n} = newp;", f"Point(sp{n}) = {{{pos[0]:.9g}, {pos[1]:.9g}, {pos[2]:.9g}}};",
                  f"Point{{sp{n}}} In Volume{{{air_expr}}};", f'Physical Point("src{n}", {20 + i}) = {{sp{n}}};']
    return "\n".join(lines) + "\n"


def modal_pressure(run, pt, n_modes=40):
    """Exact complex pressure (e^{+j w t}) at pt in an EMPTY closed rigid box driven by the run's point sources:
    p = j * 4 pi p1 e^{j phase} * sum_n psi_n(pt) psi_n(source) / (V eps_n (k_n^2 - k^2)).
    Matches the finite-element result to about 0.1 to 0.3 percent away from the sources (README)."""
    L, W, H = (run["box"][k] for k in ("L", "W", "H"))
    c = math.sqrt(run["air"]["bulk_modulus"] / run["air"]["density"])
    k2 = (2 * math.pi * run["frequency_hz"] / c) ** 2
    V = L * W * H
    total = 0j
    for pos, p1, ph in point_sources(run):
        tabs = []
        for coord, size in zip((pt, pos), ((L, W, H), (L, W, H))):
            tabs.append([[math.cos(a * math.pi * coord[ax] / size[ax]) for a in range(n_modes + 1)] for ax in range(3)])
        (rx, ry, rz), (sx, sy, sz) = tabs
        s = 0.0
        for a in range(n_modes + 1):
            ea = 1.0 if a == 0 else 0.5
            ka = (a / L) ** 2
            for b in range(n_modes + 1):
                eb = ea * (1.0 if b == 0 else 0.5)
                kb = ka + (b / W) ** 2
                pab = rx[a] * sx[a] * ry[b] * sy[b]
                for d in range(n_modes + 1):
                    den = math.pi ** 2 * (kb + (d / H) ** 2) - k2
                    if abs(den) < 1e-9:
                        continue
                    s += pab * rz[d] * sz[d] / (V * eb * (1.0 if d == 0 else 0.5) * den)
        total += 1j * 4 * math.pi * p1 * complex(math.cos(math.radians(ph)), math.sin(math.radians(ph))) * s
    return total


def read_msh2(path):
    """Return nodes {id: (x,y,z)}, tets [(n1..n4)], tri_count, line/point counts ignored."""
    lines = Path(path).read_text().splitlines()
    nodes, tets, tris = {}, [], 0
    i = 0
    while i < len(lines):
        if lines[i] == "$Nodes":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                p = ln.split()
                nodes[int(p[0])] = (float(p[1]), float(p[2]), float(p[3]))
            i += 2 + n
        elif lines[i] == "$Elements":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                p = ln.split()
                t, ntags = int(p[1]), int(p[2])
                conn = [int(v) for v in p[3 + ntags:]]
                if t == 4:
                    tets.append(tuple(conn))
                elif t == 2:
                    tris += 1
            i += 2 + n
        else:
            i += 1
    return nodes, tets, tris


def mesh_checks(msh, run, target_edge):
    nodes, tets, tris = read_msh2(msh)
    longest, vol = 0.0, 0.0
    for t in tets:
        pts = [nodes[v] for v in t]
        for a in range(4):
            for b in range(a + 1, 4):
                longest = max(longest, math.dist(pts[a], pts[b]))
        a, b, c, d = pts
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        w = [d[k] - a[k] for k in range(3)]
        det = (u[0] * (v[1] * w[2] - v[2] * w[1]) - u[1] * (v[0] * w[2] - v[2] * w[0])
               + u[2] * (v[0] * w[1] - v[1] * w[0]))
        vol += abs(det) / 6
    exact = run["box"]["L"] * run["box"]["W"] * run["box"]["H"]
    obj = run.get("object")
    if obj and obj.get("material", "rigid") == "rigid":
        exact -= object_volume(run)   # a foam object stays in the domain, so the total is the full box
    return {
        "nodes": len(nodes), "tets": len(tets), "tris": tris,
        "longest_edge": longest, "target_edge": target_edge,
        "edges_within_target": longest <= target_edge,
        "volume": vol, "volume_exact": exact, "volume_error_pct": 100 * (vol - exact) / exact,
    }, nodes


def object_volume(run):
    """Volume removed from the air by the object (m3)."""
    o, B = run["object"], run["box"]
    if o["type"] == "cylinder":
        return math.pi * o["radius"] ** 2 * o["height"]
    if o["type"] == "sphere":
        return 4.0 / 3.0 * math.pi * o["radius"] ** 3
    if o["type"] == "plate":
        return B["W"] * B["H"] * o["thickness"] - len(o["holes"]) * math.pi * o["hole_radius"] ** 2 * o["thickness"]
    raise ValueError("unknown object type")


def _air_expr(run):
    """How the template refers to the air volume (for embedding point sources)."""
    if run.get("foam_slab"):
        return "air[0]"
    o = run.get("object")
    if not o:
        return "1"
    return "air[0]" if o.get("material", "rigid") != "rigid" else "vol[0]"


def build_geo(run, size, foam_size=None):
    """Return (geo_text, extra_info). Raises ValueError for objects that do not fit the box."""
    geo, info = _build_geo_base(run, size, foam_size)
    if point_sources(run):
        geo += source_geo(run, _air_expr(run))
    return geo, info


def _build_geo_base(run, size, foam_size=None):
    B = run["box"]
    L, W, H = B["L"], B["W"], B["H"]
    o = run.get("object")
    if run.get("foam_slab"):
        d = run["foam_slab"]["thickness"]
        if not (0 < d < L):
            raise ValueError("foam slab thickness must be between 0 and L")
        return fill("box_foam_slab.geo.tmpl", {"L": L, "W": W, "H": H, "MESH_SIZE": size, "T": d,
                                                "FOAM_SIZE": foam_size}), {}
    if not o:
        return fill("box_acoustic.geo.tmpl", {"L": L, "W": W, "H": H, "MESH_SIZE": size}), {}
    t = o["type"]
    foam_obj = o.get("material", "rigid") != "rigid"
    if foam_obj and t == "plate":
        raise ValueError("foam is supported for the cylinder and sphere only, not the plate")
    if t == "cylinder":
        if o.get("axis") != "z":
            raise ValueError("cylinder: only axis z is supported")
        cx, cy, cz = o["center"]
        r, h = o["radius"], o["height"]
        if not (r < cx < L - r and r < cy < W - r and h / 2 < cz < H - h / 2):
            raise ValueError("object must lie fully inside the box")
        return fill("box_cylinder_foam.geo.tmpl" if foam_obj else "box_cylinder.geo.tmpl", {
            "L": L, "W": W, "H": H, "MESH_SIZE": size, "FOAM_SIZE": foam_size,
            "CX": cx, "CY": cy, "CZ0": cz - h / 2, "CZ": cz, "CH": h, "CR": r}), {}
    if t == "sphere":
        cx, cy, cz = o["center"]
        r = o["radius"]
        if not (r < cx < L - r and r < cy < W - r and r < cz < H - r):
            raise ValueError("object must lie fully inside the box")
        return fill("box_sphere_foam.geo.tmpl" if foam_obj else "box_sphere.geo.tmpl", {
            "L": L, "W": W, "H": H, "MESH_SIZE": size, "FOAM_SIZE": foam_size,
            "CX": cx, "CY": cy, "CZ": cz, "CR": r}), {}
    if t == "plate":
        x0, th, a, holes = o["x0"], o["thickness"], o["hole_radius"], o["holes"]
        if not (th / 2 + 1e-3 < x0 < L - th / 2 - 1e-3):
            raise ValueError("plate must lie inside the box and clear of both ends")
        for (hy, hz) in holes:
            if not (a < hy < W - a and a < hz < H - a):
                raise ValueError("holes must lie fully inside the plate")
        for i in range(len(holes)):
            for j in range(i + 1, len(holes)):
                if math.dist(holes[i], holes[j]) <= 2 * a:
                    raise ValueError("holes overlap")
        e = 0.01
        lines, ids = [], []
        for i, (hy, hz) in enumerate(holes):
            hid = 10 + i
            ids.append(str(hid))
            lines.append("Cylinder(%d) = {%.9g, %.9g, %.9g, %.9g, 0, 0, %.9g};"
                         % (hid, x0 - th / 2 - e, hy, hz, th + 2 * e, a))
        local = o.get("local_size", min(th / 2, a / 3))
        return fill("box_plate.geo.tmpl", {
            "L": L, "W": W, "H": H, "MESH_SIZE": size, "X0": x0, "T": th,
            "HOLES": "\n".join(lines), "HOLE_IDS": ", ".join(ids),
            "LOCAL_SIZE": local, "LOCAL_DIST": o.get("local_dist", 0.05)}), {"local_size": local}
    raise ValueError("unknown object type: " + t)


def load_library():
    import user_materials
    return user_materials.load_library()


def db_properties(sigma, f, rho0, c0, conjugate=False):
    """Delany-Bazley equivalent-fluid properties of a rigid-frame porous material, e^{+j w t} convention.

    Zc = rho0 c0 [1 + 0.0571 X^-0.754 - j 0.087 X^-0.732]; k = (w/c0) [1 + 0.0978 X^-0.700 - j 0.189 X^-0.595],
    X = rho0 f / sigma. Equivalent fluid: rho_c = Zc k / w, K_c = w Zc / k. Coefficients: Delany and Bazley
    (1970), as listed in the acoustipy documentation (secondary source). Empirical; stated validity about
    0.01 < X < 1. conjugate=True flips the sign of the imaginary parts (diagnostic only).
    """
    X = rho0 * f / sigma
    w = 2 * math.pi * f
    k0 = w / c0
    Zc = rho0 * c0 * complex(1 + 0.0571 * X ** -0.754, -0.087 * X ** -0.732)
    k = k0 * complex(1 + 0.0978 * X ** -0.700, -0.189 * X ** -0.595)
    rho_c, K_c = Zc * k / w, w * Zc / k
    if conjugate:
        Zc, k, rho_c, K_c = (v.conjugate() for v in (Zc, k, rho_c, K_c))
    return {"X": X, "Zc": Zc, "k": k, "rho_c": rho_c, "K_c": K_c, "in_range": 0.01 <= X <= 1.0}


def foam_props(name, lib, f, rho0, c0, conjugate=False):
    """Equivalent-fluid properties of a library foam at frequency f: Delany-Bazley for a built-in foam, the user's tables
    (interpolated; user_materials.py) for a material the user added."""
    if lib[name].get("kind") == "tabulated":
        import user_materials
        return user_materials.box_properties(name, f, conjugate)
    return db_properties(lib[name]["flow_resistivity_pa_s_m2"], f, rho0, c0, conjugate=conjugate)


def foam_of(run):
    """Return (foam material name or None, where) for the run. where is 'slab' or 'object'."""
    if run.get("foam_slab"):
        return run["foam_slab"]["material"], "slab"
    o = run.get("object")
    if o and o.get("material", "rigid") != "rigid":
        return o["material"], "object"
    return None, None


def foam_slab_model(run, c0, rho0, props):
    """Exact 1D solution: rigid end x=0, foam layer 0<x<d, air d<x<L, pressure source P at x=L.

    Foam: p = A cos(kf x); air: p = B cos(k0 x) + C sin(k0 x); p and velocity continuous at x=d,
    u = (j/(w rho)) dp/dx. Returns complex p(x). Uses the same Delany-Bazley formula as the FE input,
    so it tests the FE implementation of the equivalent fluid, not the formula against reality.
    """
    d, L, P = run["foam_slab"]["thickness"], run["box"]["L"], run["source_pa"]
    f = run["frequency_hz"]
    k0 = 2 * math.pi * f / c0
    kf, rc = props["k"], props["rho_c"]
    M = [[cmath.cos(kf * d), -cmath.cos(k0 * d), -cmath.sin(k0 * d)],
         [-(kf / rc) * cmath.sin(kf * d), (k0 / rho0) * cmath.sin(k0 * d), -(k0 / rho0) * cmath.cos(k0 * d)],
         [0, cmath.cos(k0 * L), cmath.sin(k0 * L)]]
    rhs = [0, 0, P]

    def det3(m):
        return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
                - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    D = det3(M)
    sol = []
    for col in range(3):
        m2 = [row[:] for row in M]
        for i in range(3):
            m2[i][col] = rhs[i]
        sol.append(det3(m2) / D)
    A, B, C = sol
    return lambda x: A * cmath.cos(kf * x) if x < d else B * cmath.cos(k0 * x) + C * cmath.sin(k0 * x)


def foam_materials_xml(name, lib, props):
    """Material block in the 26.10 schema: complex values go in density / compressionModulus (real + imag).

    The older documentation example (densityComplex / compressionModulusComplex) is rejected by this
    build's schema: "no declaration found for element 'densityComplex'".
    """
    if lib[name].get("kind") == "tabulated":
        comment = f"{name}: user tables, interpolated at the run frequency (the user's own values)"
    else:
        comment = f"{name}: Delany-Bazley, sigma = {lib[name]['flow_resistivity_pa_s_m2']} Pa.s/m2 (illustrative)"
    return (
        f'<material name="{name}">\n  <acoustic>\n'
        f'    <density><linear><real>{props["rho_c"].real:.9g}</real>'
        f'<imag>{props["rho_c"].imag:.9g}</imag></linear></density>\n'
        f'    <compressionModulus><linear><real>{props["K_c"].real:.9g}</real>'
        f'<imag>{props["K_c"].imag:.9g}</imag></linear></compressionModulus>\n'
        f'  </acoustic>\n</material>\n<!-- {comment} -->\n')


def plate_model(run, c, rho):
    """Lumped (acoustic mass) model of a perforated plate in a 1D tube. Returns (p_of_x, info).

    Tube 0 < x < L, rigid end at x = 0, pressure source P at x = L, thin plate at x0 acting as an
    inertance: p(x0-) - p(x0+) = j w rho Leff (S/Sh) u. Leff = t + 1.7 a psi, psi = max(0, 1 - 1.41 sqrt(phi))
    (Fok-type end correction; approximate, empirical). Lossless. A plausibility check, not validation.
    """
    B, o = run["box"], run["object"]
    L, S = B["L"], B["W"] * B["H"]
    f, P = run["frequency_hz"], run["source_pa"]
    k = 2 * math.pi * f / c
    a, th, x0 = o["hole_radius"], o["thickness"], o["x0"]
    Sh = len(o["holes"]) * math.pi * a * a
    phi = Sh / S
    psi = max(0.0, 1 - 1.41 * math.sqrt(phi))
    leff = th + 1.7 * a * psi
    r = S / Sh
    s0, c0 = math.sin(k * x0), math.cos(k * x0)
    # unknowns A (left cos amplitude), C, D (right cos/sin amplitudes)
    M = [[0, math.cos(k * L), math.sin(k * L)],
         [s0, -s0, c0],
         [-(c0 - k * leff * r * s0), c0, s0]]
    rhs = [P, 0.0, 0.0]

    def det3(m):
        return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
                - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    d = det3(M)
    sol = []
    for col in range(3):
        m2 = [row[:] for row in M]
        for i in range(3):
            m2[i][col] = rhs[i]
        sol.append(det3(m2) / d)
    A, C, D = sol

    def p_of_x(x):
        return A * math.cos(k * x) if x < x0 else C * math.cos(k * x) + D * math.sin(k * x)
    return p_of_x, {"open_area_ratio": round(phi, 4), "leff_m": round(leff, 5), "psi": round(psi, 3)}


def foam_edge_longest(msh, foam_tag):
    """Longest tet edge among tets in the physical volume group `foam_tag`."""
    lines = Path(msh).read_text().splitlines()
    nodes, longest, i = {}, 0.0, 0
    while i < len(lines):
        if lines[i] == "$Nodes":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                q = ln.split()
                nodes[int(q[0])] = (float(q[1]), float(q[2]), float(q[3]))
            i += 2 + n
        elif lines[i] == "$Elements":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                q = ln.split()
                if int(q[1]) == 4 and int(q[3]) == foam_tag:
                    conn = [int(v) for v in q[3 + int(q[2]):]]
                    pts = [nodes[v] for v in conn]
                    for a in range(4):
                        for b in range(a + 1, 4):
                            longest = max(longest, math.dist(pts[a], pts[b]))
            i += 2 + n
        else:
            i += 1
    return longest


def tag_check(msh):
    """Every boundary face of the tet mesh must be a tagged triangle, and vice versa.

    Boundary face = a triangle face used by exactly one tet. Returns counts per physical group
    and the number of untagged boundary faces / tagged triangles that are not boundary faces.
    """
    lines = Path(msh).read_text().splitlines()
    names = {}
    tets, tagged, i = [], {}, 0
    while i < len(lines):
        if lines[i] == "$PhysicalNames":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                dim, tag, nm = ln.split(None, 2)
                names[(int(dim), int(tag))] = nm.strip('"')
            i += 2 + n
        elif lines[i] == "$Elements":
            n = int(lines[i + 1])
            for ln in lines[i + 2:i + 2 + n]:
                p = ln.split()
                t, ntags = int(p[1]), int(p[2])
                conn = [int(v) for v in p[3 + ntags:]]
                if t == 4:
                    tets.append(conn)
                elif t == 2:
                    tagged[frozenset(conn)] = int(p[3])
            i += 2 + n
        else:
            i += 1
    count = {}
    for t in tets:
        for f in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3)):
            key = frozenset(t[k] for k in f)
            count[key] = count.get(key, 0) + 1
    boundary = {k for k, v in count.items() if v == 1}
    per_group = {}
    for k, tag in tagged.items():
        nm = names.get((2, tag), str(tag))
        per_group[nm] = per_group.get(nm, 0) + 1
    return {
        "untagged_boundary_faces": len(boundary - set(tagged)),
        "tagged_not_boundary": len(set(tagged) - boundary),
        "faces_per_group": per_group,
    }


def read_nodedata(path, name_part):
    """Parse NodeData blocks (Gmsh msh2.1 layout written by cfstool). Returns ({id: value}, title).

    Layout: $NodeData, nStr, strings, nReal, reals, nInt, ints (step, components, nNodes), then data.
    """
    lines = Path(path).read_text().splitlines()
    i = 0
    while i < len(lines):
        if lines[i] == "$NodeData":
            ns = int(lines[i + 1])
            title = lines[i + 2].strip('"')
            p = i + 2 + ns
            nr = int(lines[p])
            p += 1 + nr
            ni = int(lines[p])
            ints = [int(v) for v in lines[p + 1:p + 1 + ni]]
            nn = ints[-1]
            start = p + 1 + ni
            if name_part in title:
                out = {}
                for ln in lines[start:start + nn]:
                    q = ln.split()
                    out[int(q[0])] = float(q[1])
                return out, title
            i = start + nn
        else:
            i += 1
    return None, None


def run_one(run, out_root):
    if run.get("environment"):          # fixed-geometry environment (the impedance tube): its own runner
        import tube_env
        return tube_env.run_one(run, out_root)
    name = run["name"]
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", name)      # files and the run folder use the sanitized name
    series = run.get("series") or ""                 # optional: group results in runs/<series>/<stem>/
    d = out_root / "runs" / series / stem
    d.mkdir(parents=True, exist_ok=True)
    f = run["frequency_hz"]
    rho, K = run["air"]["density"], run["air"]["bulk_modulus"]
    c = math.sqrt(K / rho)
    wl = c / f
    n_q = run["mesh"]["elements_per_quarter_wavelength"]
    target = wl / (4 * n_q)
    size = target / run["mesh"]["edge_factor"]
    L, W, H = (run["box"][k] for k in ("L", "W", "H"))
    k_wave = 2 * math.pi * f / c

    flags, info = prerun_checks(run, c)
    row = {"run": name, "series": series, "group": run.get("group") or "", "status": "implemented (not tested)", "frequency_hz": f}

    obj = run.get("object")
    srcs = point_sources(run)            # None: plane-wave source on the end face
    foam_name, foam_where = foam_of(run)
    props = lib = foam_size = None
    if foam_name:
        lib = load_library()
        if foam_name not in lib or lib[foam_name].get("kind") not in ("delany_bazley", "tabulated"):
            raise ValueError(f"unknown foam material: {foam_name}")
        props = foam_props(foam_name, lib, f, rho, c, conjugate=run.get("material_conjugate_diagnostic", False))
        if not props["in_range"]:
            flags.append("DELANY_BAZLEY_OUT_OF_RANGE(X=%.4f)" % props["X"])
        # wavelength in the foam is 2 pi / Re(k); keep 10 elements per quarter wavelength there too
        foam_target = (2 * math.pi / props["k"].real) / (4 * n_q)
        foam_size = foam_target / run["mesh"]["edge_factor"]
    geo, geo_info = build_geo(run, size, foam_size)
    # Files are named after the run (for example <name>.cfs), not a fixed "box".
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    (d / f"{stem}.geo").write_text(geo)
    dom_foam = pde_foam = extra = ""
    if foam_name:
        dom_foam = f'      <region name="foam" material="{foam_name}"></region>\n'
        pde_foam = '          <region name="foam" complexFluid="yes" />\n'
        extra = foam_materials_xml(foam_name, lib, props)
    (d / f"{stem}.xml").write_text(fill("acoustic.xml.tmpl", {
        "MESH_FILE": f"{stem}.msh", "FREQ": f, "LOADS": loads_xml(run),
        "DOMAIN_FOAM": dom_foam, "PDE_FOAM": pde_foam}))
    (d / "materials.xml").write_text(fill("materials.xml.tmpl", {"RHO": rho, "K": K, "EXTRA_MATERIALS": extra}))

    g = subprocess.run([GMSH, "-version"], capture_output=True, text=True)
    cv = subprocess.run([str(CFS), "--version"], capture_output=True, text=True)
    mv = re.search(r"v\.\s*([\d.]+)", cv.stdout + cv.stderr)
    versions = {"gmsh": (g.stdout + g.stderr).strip(), "cfs": mv.group(1) if mv else "unknown"}

    cmds = {
        "mesh": [GMSH, f"{stem}.geo", "-3", "-format", "msh2", "-o", f"{stem}.msh", "-nopopup"],
        "solve": [str(CFS), "-p", f"{stem}.xml", stem],
        "convert": [str(CFSTOOL), "-m", "convert", "--file1", f"results_hdf5/{stem}.cfs", "--file2", f"{stem}_result.msh"],
    }
    log = []
    t0 = time.time()
    r = subprocess.run(cmds["mesh"], cwd=d, capture_output=True, text=True)
    log.append(("mesh", cmds["mesh"], r.stdout + r.stderr))
    if r.returncode != 0 or not (d / f"{stem}.msh").exists():
        row.update(status="FAILED at meshing", flags=";".join(flags))
        (d / "run.log").write_text(_fmt(log))
        return row
    mc, nodes = mesh_checks(d / f"{stem}.msh", run, target)
    tc = tag_check(d / f"{stem}.msh")
    mesh_time = time.time() - t0
    if not mc["edges_within_target"]:
        flags.append("EDGE_ABOVE_TARGET")
    if foam_name:
        fe_long = foam_edge_longest(d / f"{stem}.msh", 8)
        row["foam_longest_edge_m"] = round(fe_long, 6)
        row["foam_target_edge_m"] = round(foam_target, 6)
        if fe_long > foam_target:
            flags.append("FOAM_EDGE_ABOVE_TARGET")
    if tc["untagged_boundary_faces"] or tc["tagged_not_boundary"]:
        flags.append("TAGGING_MISMATCH")
    if abs(mc["volume_error_pct"]) > 0.5:
        flags.append("VOLUME_OFF_BY_%.2fPCT" % mc["volume_error_pct"])

    t1 = time.time()
    r = subprocess.run(cmds["solve"], cwd=d, capture_output=True, text=True)
    log.append(("solve", cmds["solve"], r.stdout + r.stderr))
    solve_time = time.time() - t1
    info_xml = (d / f"{stem}.info.xml").read_text() if (d / f"{stem}.info.xml").exists() else ""
    finished = 'status="finished"' in info_xml
    ok = 'solutionIsOkay="yes"' in info_xml
    m = re.search(r"(\d+)\s+elements?[^\n]*orient", r.stdout + r.stderr, re.I) or \
        re.search(r"orient[^\n]*?(\d+)", r.stdout + r.stderr, re.I)
    orient = int(m.group(1)) if m else None
    if not finished or r.returncode != 0:
        row.update(status="FAILED at solve", flags=";".join(flags))
        (d / "run.log").write_text(_fmt(log))
        return row

    r = subprocess.run(cmds["convert"], cwd=d, capture_output=True, text=True)
    log.append(("convert", cmds["convert"], r.stdout + r.stderr))
    (d / "run.log").write_text(_fmt(log))
    # cfstool writes into results_gmsh/ and renumbers nodes, so read coordinates from that file
    res_file = d / "results_gmsh" / f"{stem}_result.msh"
    re_p = im_p = None
    if res_file.exists():
        nodes, _, _ = read_msh2(res_file)
        titles = re.findall(r'\$NodeData\n\d+\n"([^"]+)"', res_file.read_text())
        row["nodedata_titles"] = "|".join(titles)
        re_p, _ = read_nodedata(res_file, "real")
        im_p, _ = read_nodedata(res_file, "imag")

    err_max = err_rms = max_imag = None
    far_p = far_theory = None
    slab_fn = foam_slab_model(run, c, rho, props) if (foam_where == "slab" and srcs is None) else None   # 1D model: plane wave only
    slab_err = None
    if slab_fn and re_p and im_p:
        e1, e2 = [], []
        for nid in re_p:
            pf = complex(re_p[nid], im_p[nid])
            pm = slab_fn(nodes[nid][0])
            e1.append(abs(pf - pm))
            e2.append(abs(pf - pm.conjugate()))
        slab_err = {"max": max(e1), "rms": math.sqrt(sum(e * e for e in e1) / len(e1)),
                    "max_vs_conjugate": max(e2)}
    probe_vals = {}
    if re_p:
        if im_p:
            max_imag = max(abs(v) for v in im_p.values())
        far_node = min(re_p, key=lambda n: nodes[n][0])
        far_p = re_p[far_node]
        if not obj and not foam_name and srcs is None:
            errs = []
            for nid, p in re_p.items():
                x = nodes[nid][0]
                errs.append(abs(p - math.cos(k_wave * x) / math.cos(k_wave * L) * run["source_pa"]))
            err_max = max(errs)
            err_rms = math.sqrt(sum(e * e for e in errs) / len(errs))
            far_theory = run["source_pa"] / math.cos(k_wave * L)
        for pname, (px, py, pz) in run.get("probes", {}).items():
            nid = min(nodes, key=lambda n: math.dist(nodes[n], (px, py, pz)))
            probe_vals[pname] = round(re_p[nid], 6)
            row[f"probe_{pname}_pa"] = round(re_p[nid], 6)
            if srcs is None:
                row[f"probe_{pname}_empty_box_theory_pa"] = round(
                    run["source_pa"] * math.cos(k_wave * nodes[nid][0]) / math.cos(k_wave * L), 6)
            else:      # exact closed-box solution for the same sources (the empty-box reference)
                ex = modal_pressure(run, nodes[nid])
                row[f"probe_{pname}_empty_box_theory_pa"] = round(ex.real, 6)
                row[f"probe_{pname}_empty_box_theory_imag_pa"] = round(ex.imag, 6)
            if im_p:
                row[f"probe_{pname}_imag_pa"] = round(im_p[nid], 6)
            if obj and obj["type"] == "plate" and srcs is None:     # lumped model assumes a plane wave
                pm, _ = plate_model(run, c, rho)
                row[f"probe_{pname}_lumped_model_pa"] = round(pm(nodes[nid][0]), 6)
            if slab_fn is not None:
                mv = slab_fn(nodes[nid][0])
                row[f"probe_{pname}_slab_model_real_pa"] = round(mv.real, 6)
                row[f"probe_{pname}_slab_model_imag_pa"] = round(mv.imag, 6)

    # absorption coefficient of a foam layer (two-microphone method), checked against the exact layer value
    if run.get("absorption") and run.get("foam_slab") and srcs is None and re_p and im_p:
        import absorption
        ab = absorption.from_result(run, nodes, re_p, im_p, c)
        row.update(ab)
        if "absorption_coefficient" in ab and foam_name:
            ex = (absorption.exact_from_props(run, props, rho, c) if lib[foam_name].get("kind") == "tabulated"
                  else absorption.exact_for_run(run, c, rho, lib[foam_name]["flow_resistivity_pa_s_m2"]))
            if ex is not None:
                row["absorption_exact"] = round(ex, 5)
                row["absorption_error"] = round(ab["absorption_coefficient"] - ex, 5)
        if "absorption_coefficient" in ab and props and not props["in_range"]:
            row["absorption_note"] = (ab.get("absorption_note", "") + "; " if ab.get("absorption_note") else "") + (
                "the foam is outside the Delany-Bazley range at this frequency, so the value comes from an extrapolated "
                "formula and can be slightly below 0")
    # a ParaView script for this run, next to its results (never fails the run)
    pv_script = None
    if re_p and im_p:
        try:
            import paraview_script
            pv_script = paraview_script.write_for_run(run, out_root, nodes, re_p, im_p, size)
        except Exception as e:
            row["paraview_script_error"] = f"{type(e).__name__}: {e}"
    if pv_script:
        row["paraview_script"] = str(pv_script)
    src_err = None
    if srcs is not None and re_p and im_p and not obj and not foam_name:
        # empty box: compare with the exact modal solution at up to 30 nodes, away from every source
        keep = max(0.1, 8 * size)
        ids = [n for n in sorted(nodes) if n in re_p and all(math.dist(nodes[n], s[0]) > keep for s in srcs)]
        pick = ids[::max(1, len(ids) // 30)][:30]
        diffs, mags = [], []
        for n in pick:
            ex = modal_pressure(run, nodes[n])
            diffs.append(abs(complex(re_p[n], im_p[n]) - ex))
            mags.append(abs(ex))
        if diffs:
            rms_ex = math.sqrt(sum(m * m for m in mags) / len(mags))
            src_err = {"max": max(diffs), "rms": math.sqrt(sum(e * e for e in diffs) / len(diffs)),
                       "pct_of_rms_field": 100 * max(diffs) / rms_ex if rms_ex else None, "nodes": len(diffs)}
    if srcs is not None:
        row["n_sources"] = len(srcs)
        row["sources"] = "; ".join(f"({s[0][0]:g},{s[0][1]:g},{s[0][2]:g}) {s[1]:g} Pa@1m {s[2]:g}deg" for s in srcs)
    row.update({
        "c_m_s": round(c, 3), "target_edge_m": round(target, 5), "mesh_size_setting_m": round(size, 5),
        **{k: (round(v, 6) if isinstance(v, float) else v) for k, v in mc.items()},
        "untagged_boundary_faces": tc["untagged_boundary_faces"],
        "tagged_not_boundary": tc["tagged_not_boundary"],
        "faces_per_group": tc["faces_per_group"],
        "object": obj["type"] if obj else ("foam_slab" if run.get("foam_slab") else "none"),
        "material": foam_name or "rigid/none",
        "foam_flow_resistivity": (lib[foam_name]["flow_resistivity_pa_s_m2"] if foam_name and lib[foam_name].get("kind") == "delany_bazley" else None),
        "foam_X": round(props["X"], 5) if props and props.get("X") is not None else None,       # a table material has no X
        "foam_k_complex": f'{props["k"].real:.4f}{props["k"].imag:+.4f}j' if props else None,
        "material_source": (None if not foam_name else
                            f"user tables: {foam_name} (the user's own values, not checked against measurements)" if lib[foam_name].get("kind") == "tabulated"
                            else "ILLUSTRATIVE generic value, not measured"),
        "mesh_time_s": round(mesh_time, 2), "solve_time_s": round(solve_time, 2),
        "cfs_finished": finished, "solutionIsOkay": ok, "orientation_warning_count": orient,
        "far_end_p_fe_pa": far_p, "far_end_p_theory_pa": far_theory,
        "max_abs_err_pa": err_max, "rms_err_pa": err_rms, "max_abs_imag_pa": max_imag,
        "flags": ";".join(flags), "gmsh_version": versions["gmsh"], "cfs_version": versions["cfs"],
        "resonances_hz": info["resonances_hz"], "cuton_hz": info["cuton_hz"],
    })
    if src_err is not None:
        row.update({"max_abs_err_pa": src_err["max"], "rms_err_pa": src_err["rms"],
                    "point_source_err_pct_of_rms_field": src_err["pct_of_rms_field"],
                    "point_source_err_nodes": src_err["nodes"]})
        row["status"] = "tested against exact closed-box point-source solution (modal sum; see README)"
    elif err_max is not None:
        row["status"] = "tested against plane-wave theory (see error)"
    elif slab_err is not None:
        row.update({"slab_model_max_err_pa": slab_err["max"], "slab_model_rms_err_pa": slab_err["rms"],
                    "slab_model_max_err_vs_conjugate_pa": slab_err["max_vs_conjugate"]})
        row["status"] = ("tested against exact 1D foam-layer solution (the same tables; checks the finite-element result, not the tables; see README)"
                         if lib[foam_name].get("kind") == "tabulated"
                         else "tested against exact 1D foam-layer solution (same Delany-Bazley formula; see README)")
    elif re_p and foam_name:
        row["status"] = "solved; NO theory check (foam object)"
    elif re_p and obj and obj["type"] == "plate" and srcs is None:
        _, pinfo = plate_model(run, c, rho)
        row.update({f"plate_model_{k}": v for k, v in pinfo.items()})
        row["status"] = "solved; compared with APPROXIMATE lumped plate model (not validation)"
    elif re_p and obj:
        row["status"] = "solved; NO theory check (object present)"
    return row


def _fmt(log):
    return "\n".join(f"### {n}: {' '.join(map(str, c))}\n{o}" for n, c, o in log)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check_only = "--check-only" in sys.argv
    if not args:
        print("usage: python3 -I scripts/run_box.py manifests/manifest.json [--check-only]")
        return 2
    manifest = json.loads(Path(args[0]).read_text())
    import validate_manifest as vm
    reports, top = vm.validate_manifest(manifest, run_root=HERE)
    text, n_err = vm.format_report(args[0], reports, top)
    print(text, file=sys.stderr)
    if check_only:
        return 1 if n_err else 0
    if top:   # structural problem: nothing can be run
        print("Manifest rejected by the validator; nothing was run.", file=sys.stderr)
        return 1
    rows = []
    for run, rep in zip(manifest["runs"], reports):
        if rep.errors:
            rows.append({"run": run.get("name", "<unnamed>") if isinstance(run, dict) else "<unnamed>",
                         "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),   # local time
                         "series": (run.get("series") if isinstance(run, dict) and isinstance(run.get("series"), str) else ""),
                         "group": (run.get("group") if isinstance(run, dict) and isinstance(run.get("group"), str) else ""),
                         "frequency_hz": (run.get("frequency_hz") if isinstance(run, dict) else ""),
                         "status": "REJECTED by validator (not run)",
                         "flags": ";".join(sorted({i["code"] for i in rep.errors})),
                         "validator_errors": " | ".join(f'{i["code"]} {i["path"]}: {i["message"]}' for i in rep.errors)[:900]})
            continue
        row = run_one(run, HERE)
        # validator warnings are recorded; codes already raised by the run's own checks are not repeated
        have = {x.split("(")[0] for x in str(row.get("flags", "")).split(";") if x}
        extra = [i["code"] for i in rep.warnings if i["code"] not in have and i["code"] != "RUN_FOLDER_EXISTS"]
        row["validator_warnings"] = ";".join(sorted(set(extra)))
        if hasattr(rep, "estimate"):
            row["estimated_tets"] = rep.estimate["tets"]
            row["estimated_solve_s"] = round(rep.estimate["seconds"])
        row["timestamp"] = time.strftime("%Y-%m-%d %H:%M:%S")   # local time the run finished
        rows.append(row)
    summary = HERE / "summary.csv"
    old_rows = list(csv.DictReader(summary.open())) if summary.exists() else []
    all_rows = old_rows + rows
    first = ["run", "timestamp", "series", "group", "status", "object", "absorption_coefficient", "frequency_hz", "max_abs_err_pa", "far_end_p_fe_pa",
             "far_end_p_theory_pa", "flags"]
    fields = first + sorted({k for r in all_rows for k in r} - set(first))
    with summary.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)
    for r in rows:
        print(json.dumps(r, indent=2, default=str))
    if any(r.get("group") for r in rows):          # frequency sweep: one CSV and plot per object (sweep_report.py)
        try:
            import sweep_report
            for w in sweep_report.write_all(rows, HERE):
                print("sweep file:", w.get("csv") or w.get("plot"), file=sys.stderr)
        except Exception as e:                       # the sweep files are extras; they never fail the runs
            print(f"could not write the sweep files ({type(e).__name__}: {e})", file=sys.stderr)
    # non-zero exit if any run was rejected or failed, so scripts and the future GUI can tell
    bad = [r for r in rows if str(r.get("status", "")).startswith(("REJECTED", "FAILED"))]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
