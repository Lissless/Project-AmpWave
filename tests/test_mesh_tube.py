"""Tests for mesh_tube.py (the impedance tube on an uploaded mesh) and its use in the validator, the page API and the runner.
Run: python3 -I tests/test_mesh_tube.py

The meshes used here are generated (a square-section hexahedral tube whose corners lie on the project's radius, so the plane-wave
answer is exact). The engineer's own file is used for an end-to-end check only when it is present next to the project."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import gui_api as g  # noqa: E402
import mesh_tube as mt  # noqa: E402
import tube_env as t  # noqa: E402
import user_materials as um  # noqa: E402
import validate_manifest as vm  # noqa: E402

import os
# optional: a real mesh to try (set AMPWAVE_TEST_CDB); the tests that use it are skipped when it is not set
ENGINEER_FILE = Path(os.environ.get("AMPWAVE_TEST_CDB", "/nonexistent/FlatFace_mesh.cdb"))
R = t.TUBE["radius_m"]
S = R / math.sqrt(2)                 # half-width of a square section whose corners lie on the tube radius


def make_cdb(face=0.4238, end=0.4638, nx=4, dy_air=None, dy_smp=0.0025, scale=1.0, shift=0.0, groups=("Air", "Sample", "source"),
             step=False, air_last=False, flip=False, drop_source=False, radius=S, y_start=0.0):
    """A .cdb text: a square-section hexahedral tube from y = y_start to `end`; Air up to `face`, Sample from `face` to `end`."""
    n_air = max(1, round((face - y_start) / (dy_air or 0.0025)))
    ys = [y_start + (face - y_start) * j / n_air for j in range(n_air + 1)]
    n_smp = max(1, round((end - face) / dy_smp))
    ys += [face + (end - face) * j / n_smp for j in range(1, n_smp + 1)]
    xs = [-radius + 2 * radius * i / nx for i in range(nx + 1)]
    nid = lambda i, j, k: 1 + i + (nx + 1) * (k + (nx + 1) * j)
    nodes = [(nid(i, j, k), xs[i] * scale + shift, ys[j] * scale, xs[k] * scale) for j in range(len(ys)) for k in range(nx + 1) for i in range(nx + 1)]
    air, smp, rows, e = [], [], [], 0
    for j in range(len(ys) - 1):
        for i in range(nx):
            for k in range(nx):
                e += 1
                is_smp = j >= n_air and not (air_last and j == len(ys) - 2) and not (step and j == n_air and i >= nx // 2)
                (smp if is_smp else air).append(e)
                n = [nid(i, j, k), nid(i, j, k + 1), nid(i + 1, j, k + 1), nid(i + 1, j, k),
                     nid(i, j + 1, k), nid(i, j + 1, k + 1), nid(i + 1, j + 1, k + 1), nid(i + 1, j + 1, k)]
                if flip:
                    n = [n[0], n[3], n[2], n[1], n[4], n[7], n[6], n[5]]
                rows.append((1 if not is_smp else 2, e, n))
    out = ["/COM,ANSYS RELEASE 15.0", "/PREP7", "ET,       1,185", f"NBLOCK,6,SOLID,{len(nodes):9d},{len(nodes):9d}", "(3i9,6e20.13)"]
    out += [f"{a:9d}{0:9d}{0:9d}{x:20.13e}{y:20.13e}{z:20.13e}" for a, x, y, z in nodes]
    out += ["N,R5.3,LOC, -1", f"EBLOCK, 19, SOLID,{len(rows):9d},{len(rows):9d}", "(19i9)"]
    out += ["".join(f"{v:9d}" for v in [m, 1, 1, 1, 0, 0, 0, 0, 8, 0, eid] + n) for m, eid, n in rows]
    out.append("       -1")

    def cm(name, kind, ids):
        o = [f"CMBLOCK,{name:<8},{kind},{len(ids):9d}", "(8i10)"]
        o += ["".join(f"{v:10d}" for v in ids[i:i + 8]) for i in range(0, len(ids), 8)]
        return o
    a_name, s_name, src_name = groups
    out += cm(a_name, "ELEM", air) + cm(s_name, "ELEM", smp)
    src = [nid(i, 0, k) for k in range(nx + 1) for i in range(nx + 1)]
    if not drop_source:
        out += cm(src_name, "NODE", src)
    return "\n".join(out) + "\n"


def tables(f0=300.0, f1=5000.0, step=100.0):
    import run_box
    c0 = math.sqrt(141855.0 / 1.204)
    fs, cols, f = [], {k: [] for k in um.TABLES}, f0
    while f <= f1 + 1e-9:
        pr = run_box.db_properties(6000.0, f, 1.204, c0)
        fs.append(f)
        cols["rho_real"].append(pr["rho_c"].real); cols["rho_imag"].append(pr["rho_c"].imag)
        cols["K_real"].append(pr["K_c"].real); cols["K_imag"].append(pr["K_c"].imag)
        f += step
    return {k: "".join(f"{a:.9g}\t{b:.12e}\n" for a, b in zip(fs, v)) for k, v in cols.items()}


def problems(text):
    m = mt.parse_cdb(text)
    info, pr = mt.inspect(m)
    return info, pr, {p["code"] for p in pr if p["level"] == "error"}, {p["code"] for p in pr if p["level"] == "warning"}


class Reader(unittest.TestCase):
    def test_good_mesh(self):
        info, pr, errs, warns = problems(make_cdb())
        self.assertEqual(errs, set(), pr)
        self.assertTrue(info["exact_available"])
        self.assertAlmostEqual(info["face_y_m"], 0.4238, 9)
        self.assertAlmostEqual(info["sample_thickness_m"], 0.04, 9)
        self.assertEqual(info["source_nodes"], 25)
        self.assertEqual(info["n_air"] + info["n_sample"], info["n_elements"])

    def test_not_a_cdb(self):
        with self.assertRaises(mt.MeshError):
            mt.parse_cdb("hello\nworld\n")

    def test_wrong_group_names(self):
        for names, code in ((("air", "Sample", "source"), "GROUP_MISSING"), (("Air", "sample", "source"), "GROUP_MISSING"),
                            (("Air", "Sample", "Source"), "GROUP_MISSING")):
            _, pr, errs, _ = problems(make_cdb(groups=names))
            self.assertIn(code, errs, names)
        _, pr, _, _ = problems(make_cdb(groups=("Air", "sample", "source")))
        self.assertIn('spelled exactly "Sample"', " ".join(p["message"] for p in pr))

    def test_missing_source(self):
        _, _, errs, _ = problems(make_cdb(drop_source=True))
        self.assertIn("GROUP_MISSING", errs)

    def test_units_millimetres(self):
        _, _, errs, _ = problems(make_cdb(scale=1000.0))
        self.assertIn("UNITS", errs)

    def test_radius_not_the_projects(self):
        _, _, errs, _ = problems(make_cdb(radius=S * 0.8))
        self.assertIn("RADIUS", errs)

    def test_axis_off_centre(self):
        _, _, errs, _ = problems(make_cdb(shift=0.003))
        self.assertIn("AXIS", errs)

    def test_inlet_not_at_zero(self):
        _, _, errs, _ = problems(make_cdb(y_start=0.01))
        self.assertIn("INLET_NOT_AT_ZERO", errs)

    def test_inverted_elements(self):
        _, _, errs, _ = problems(make_cdb(flip=True))
        self.assertEqual(errs, set(), "a consistently mirrored mesh (all elements left-handed) is accepted, as the engineer's solver run does")
        text = make_cdb()
        lines = text.split("\n")
        i = next(k for k, l in enumerate(lines) if l.startswith("EBLOCK")) + 2
        f = [int(lines[i][k * 9:(k + 1) * 9]) for k in range(19)]
        f[11:19] = [f[11], f[14], f[13], f[12], f[15], f[18], f[17], f[16]]
        lines[i] = "".join(f"{v:9d}" for v in f)
        _, _, errs, _ = problems("\n".join(lines))
        self.assertIn("BAD_ELEMENTS", errs, "one mirrored element among right-handed ones is inverted")

    def test_microphone_too_close(self):
        _, _, errs, _ = problems(make_cdb(face=0.30, end=0.4638))
        self.assertIn("MICROPHONE_TOO_CLOSE", errs)

    def test_stepped_face_has_no_exact_value(self):
        info, pr, errs, warns = problems(make_cdb(step=True))
        self.assertEqual(errs, set())
        self.assertFalse(info["exact_available"])
        self.assertFalse(info["flat_face"])
        self.assertIn("NO_EXACT_VALUE", warns)

    def test_air_behind_sample_has_no_exact_value(self):
        info, _, errs, warns = problems(make_cdb(air_last=True))
        self.assertEqual(errs, set())
        self.assertFalse(info["exact_available"])
        self.assertTrue(info["air_behind_sample"])

    def test_element_in_no_region(self):
        lines = make_cdb().split("\n")
        i = next(k for k, l in enumerate(lines) if l.startswith("CMBLOCK,Sample"))
        head, count = lines[i].rsplit(",", 1)
        lines[i] = f"{head},{int(count) - 1:9d}"                       # the group now leaves out its last element
        _, _, errs, _ = problems("\n".join(lines))
        self.assertIn("ELEMENT_NOT_IN_A_REGION", errs)

    def test_degenerate_element(self):
        text = make_cdb().split("\n")
        i = next(k for k, l in enumerate(text) if l.startswith("EBLOCK")) + 2
        f = [int(text[i][k * 9:(k + 1) * 9]) for k in range(19)]
        f[18] = f[17]
        text[i] = "".join(f"{v:9d}" for v in f)
        _, _, errs, _ = problems("\n".join(text))
        self.assertIn("ELEMENT_TYPE", errs)


class Library(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (mt.MESH_DIR, um.USER_DIR)
        mt.MESH_DIR, um.USER_DIR = Path(self.tmp.name) / "meshes", Path(self.tmp.name) / "mats"
        mt.MESH_DIR.mkdir()
        um.USER_DIR.mkdir()

    def tearDown(self):
        mt.MESH_DIR, um.USER_DIR = self._old
        self.tmp.cleanup()

    def test_add_list_delete(self):
        r = mt.add("plug40", make_cdb(), "plug.cdb")
        self.assertEqual(r["summary"]["n_elements"], mt.meta("plug40")["summary"]["n_elements"])
        self.assertEqual([m["name"] for m in mt.describe()], ["plug40"])
        mt.cdb_path("plug40")
        mt.delete("plug40")
        self.assertEqual(mt.describe(), [])
        with self.assertRaises(mt.MeshError):
            mt.delete("plug40")

    def test_names(self):
        for bad in ("", "a b", "../x", "x" * 41, None, ".hidden"):
            with self.assertRaises(mt.MeshError, msg=repr(bad)):
                mt.add(bad, make_cdb())
        mt.add("Plug", make_cdb())
        with self.assertRaises(mt.MeshError):
            mt.add("plug", make_cdb())                       # names are not case-sensitive

    def test_bad_mesh_is_not_kept(self):
        with self.assertRaises(mt.MeshError) as cm:
            mt.add("bad", make_cdb(groups=("Air", "sample", "source")))
        self.assertIn("Sample", str(cm.exception))
        self.assertEqual(mt.describe(), [])
        self.assertFalse((mt.MESH_DIR / "bad").exists())

    def test_changed_file_is_refused(self):
        mt.add("plug40", make_cdb())
        with open(mt.MESH_DIR / "plug40" / "mesh.cdb", "a") as fh:
            fh.write("! tampered\n")
        with self.assertRaises(mt.MeshError):
            mt.cdb_path("plug40")

    def test_size_cap(self):
        old = mt.MAX_FILE_BYTES
        mt.MAX_FILE_BYTES = 1000
        try:
            with self.assertRaises(mt.MeshError):
                mt.add("big", make_cdb())
        finally:
            mt.MAX_FILE_BYTES = old


class SolverInput(unittest.TestCase):
    def test_sim_xml_follows_sim_run(self):
        run = {"name": "x", "freq_start": 540.0, "freq_stop": 4300.0, "num_freq": 100, "source_pa": 2,
               "mesh": {"name": "m", "material": "foam_light"}}
        x = mt.sim_xml(run, "stem")
        for must in ('<cdb fileName="stem.cdb">', '<region name="Air" material="air">', '<region name="Sample" material="foam_light">',
                     '<region name="Sample" complexFluid="yes"/>', '<pressure name="source" value="2">', "<numFreq>100</numFreq>",
                     "<startFreq>540.0</startFreq>", "<stopFreq>4300.0</stopFreq>", 'fileName="history/mic1"', 'fileName="history/mic2"',
                     'start="0.26464"', 'start="0.29639"'):
            self.assertIn(must, x)

    def test_tables(self):
        tb = mt.tables_text("foam_light", [600.0, 700.0, 800.0])
        self.assertEqual(set(tb), set(um.TABLES))
        rows = tb["rho_real"].strip().split("\n")
        self.assertEqual(len(rows), 3)
        f, v = rows[1].split("\t")
        self.assertAlmostEqual(float(f), 700.0)
        self.assertAlmostEqual(float(v), mt.properties("foam_light", 700.0)[0].real, delta=1e-6 * abs(float(v)))
        one = mt.tables_text("foam_light", [1000.0])["K_real"].strip().split("\n")
        self.assertEqual(len(one), 2, "one frequency gets a second row so the solver can interpolate")
        self.assertEqual(one[0].split("\t")[1], one[1].split("\t")[1])

    def test_material_xml_reads_the_tables(self):
        x = mt.material_xml("foam_light", "<cfsMaterialDataBase>\n</cfsMaterialDataBase>\n")
        for f in ("rho_real", "rho_imag", "K_real", "K_imag"):
            self.assertIn(f"sample1D('{f}.txt',f,1)", x)

    def test_loss_signs_of_tables(self):
        for name in ("foam_light", "foam_dense"):
            rho, K, _ = mt.properties(name, 2000.0)
            self.assertLessEqual(rho.imag, 0)
            self.assertGreaterEqual(K.imag, 0)


class WithLibrary(unittest.TestCase):
    """Validator and page API with a stored mesh and a user table material."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (mt.MESH_DIR, um.USER_DIR)
        mt.MESH_DIR, um.USER_DIR = Path(self.tmp.name) / "meshes", Path(self.tmp.name) / "mats"
        mt.MESH_DIR.mkdir()
        um.USER_DIR.mkdir()
        mt.add("plug40", make_cdb(), "plug.cdb")
        um.add("tab_foam", tables(), {})

    def tearDown(self):
        mt.MESH_DIR, um.USER_DIR = self._old
        self.tmp.cleanup()

    def run_def(self, **kw):
        run = {"name": "r", "environment": "impedance_tube", "freq_start": 600.0, "freq_stop": 4000.0, "num_freq": 35,
               "mesh": {"name": "plug40", "material": "foam_light"}}
        run.update(kw)
        return run

    def check(self, run):
        reports, top = vm.validate_manifest({"runs": [run]}, run_root=Path(self.tmp.name))
        return reports[0]

    def codes(self, run, level):
        return {i["code"] for i in self.check(run).issues if i["level"] == level}

    def test_valid_run(self):
        rep = self.check(self.run_def())
        self.assertEqual(rep.errors, [], rep.issues)
        self.assertEqual(rep.estimate["tets"], mt.meta("plug40")["summary"]["n_elements"])

    def test_table_material_and_its_range(self):
        self.assertEqual(self.codes(self.run_def(mesh={"name": "plug40", "material": "tab_foam"}), "error"), set())
        self.assertIn("MATERIAL_FREQUENCY_RANGE", self.codes(self.run_def(mesh={"name": "plug40", "material": "tab_foam"}, freq_start=100.0), "error"))
        self.assertIn("TABLE_MATERIAL_NOT_CHECKED", self.codes(self.run_def(mesh={"name": "plug40", "material": "tab_foam"}), "warning"))

    def test_material_limits(self):
        for m in ("plate_mpp_a", "rigid", "air", "nope"):
            self.assertIn("UNKNOWN_MATERIAL", self.codes(self.run_def(mesh={"name": "plug40", "material": m}), "error"), m)

    def test_unknown_mesh_and_keys(self):
        self.assertIn("UNKNOWN_MESH", self.codes(self.run_def(mesh={"name": "nope", "material": "foam_light"}), "error"))
        self.assertIn("UNKNOWN_KEY", self.codes(self.run_def(mesh={"name": "plug40", "material": "foam_light", "x": 1}), "error"))
        self.assertIn("MISSING_KEY", self.codes(self.run_def(mesh={"name": "plug40"}), "error"))
        self.assertIn("BAD_TYPE", self.codes(self.run_def(mesh="plug40"), "error"))

    def test_not_with_built_in_stack(self):
        for extra in ({"sample": {"material": "foam_light", "thickness": 0.02}}, {"layers": [{"material": "air", "thickness": 0.01}]}, {"mesh_size_m": 0.003}):
            self.assertIn("MESH_WITH_BUILT_IN", self.codes(self.run_def(**extra), "error"), extra)

    def test_changed_mesh_is_an_error(self):
        with open(mt.MESH_DIR / "plug40" / "mesh.cdb", "a") as fh:
            fh.write("! x\n")
        self.assertIn("MESH_CHANGED", self.codes(self.run_def(), "error"))

    def test_no_exact_value_is_said(self):
        mt.add("stepped", make_cdb(step=True), "s.cdb")
        rep = self.check(self.run_def(mesh={"name": "stepped", "material": "foam_light"}))
        self.assertEqual(rep.errors, [])
        self.assertIn("MESH_NO_EXACT", {i["code"] for i in rep.issues})

    def test_coarse_mesh_warning(self):
        self.assertNotIn("MESH_COARSE_FOR_FREQUENCY", self.codes(self.run_def(freq_stop=4300.0), "warning"))
        mt.add("coarse", make_cdb(dy_air=0.012, dy_smp=0.01), "c.cdb")
        self.assertIn("MESH_COARSE_FOR_FREQUENCY", self.codes(self.run_def(freq_stop=4300.0, mesh={"name": "coarse", "material": "foam_light"}), "warning"))

    def test_form_to_manifest_and_back(self):
        env = dict(g.DEFAULT_ENV, environment_type="impedance_tube", tube_source="mesh", tube_mesh_name="plug40", tube_mesh_material="foam_light",
                   freq_start="600", freq_stop="4000", freq_step="100")
        manifest, errs = g._tube_manifest(env)
        self.assertEqual(errs, [])
        run = manifest["runs"][0]
        self.assertEqual(run["mesh"], {"name": "plug40", "material": "foam_light"})
        for k in ("mesh_size_m", "sample", "layers"):
            self.assertNotIn(k, run)
        back = g.form_from_manifest(manifest)
        self.assertTrue(back["representable"], back["unsupported"])
        self.assertEqual((back["environment"]["tube_source"], back["environment"]["tube_mesh_name"], back["environment"]["tube_mesh_material"]),
                         ("mesh", "plug40", "foam_light"))

    def test_form_needs_mesh_and_material(self):
        env = dict(g.DEFAULT_ENV, environment_type="impedance_tube", tube_source="mesh", freq_start="600", freq_stop="4000", freq_step="100")
        _, errs = g._tube_manifest(env)
        self.assertEqual({e["field"] for e in errs}, {"tube_mesh_name", "tube_mesh_material"})

    def test_page_opens_on_the_tube_with_an_uploaded_mesh(self):
        d = g.list_options()["default_environment"]
        self.assertEqual((d["environment_type"], d["tube_source"]), ("impedance_tube", "mesh"))
        self.assertEqual((d["freq_start"], d["freq_stop"]), ("600", "4300"))
        self.assertEqual(g.DEFAULT_ENV["environment_type"], "box", "the box defaults used by the manifest builder are unchanged")
        # with no mesh chosen yet the form says what is missing; once a mesh and a material are chosen it is a valid run
        _, errs = g._tube_manifest(dict(d))
        self.assertEqual({e["field"] for e in errs}, {"tube_mesh_name", "tube_mesh_material"})
        manifest, errs = g._tube_manifest(dict(d, tube_mesh_name="plug40", tube_mesh_material="foam_light"))
        self.assertEqual(errs, [])
        self.assertTrue(g.validate(manifest)["ok"])

    def test_builtin_form_is_unchanged(self):
        env = dict(g.DEFAULT_ENV, environment_type="impedance_tube", tube_layers="foam_light 40", freq_start="600", freq_stop="4000", freq_step="100")
        run = g._tube_manifest(env)[0]["runs"][0]
        self.assertIn("sample", run)
        self.assertNotIn("mesh", run)

    def test_api_add_and_delete(self):
        r = g.mesh_add({"name": "api_plug", "text": make_cdb(), "source_name": "x.cdb"})
        self.assertTrue(r["ok"], r)
        self.assertIn("api_plug", [m["name"] for m in r["options"]["meshes"]])
        bad = g.mesh_add({"name": "api_bad", "text": make_cdb(groups=("Air", "Sample", "Source"))})
        self.assertFalse(bad["ok"])
        self.assertIn("source", bad["error"])
        self.assertTrue(g.mesh_delete({"name": "api_plug"})["ok"])
        self.assertFalse(g.mesh_delete({"name": "api_plug"})["ok"])


class Graphs(unittest.TestCase):
    """The separate graphs (absorption, coherence, microphone pressure) and the coherence."""
    def rows(self):
        a, b = complex(1.5, -2.0), complex(-0.5, 0.7)
        return [{"f_Hz": f, "alpha": 0.1 + f / 10000, "alpha_exact": 0.12 + f / 10000, "alpha_error": -0.02, "abs_R": 0.9, "Re_Z_norm": 1, "Im_Z_norm": 0,
                 "Re_p1": a.real, "Im_p1": a.imag, "Re_p2": b.real, "Im_p2": b.imag, "abs_p1": abs(a), "abs_p2": abs(b),
                 "coherence": t.coherence(a, b)} for f in (600.0, 1200.0, 2400.0, 4300.0)]

    def test_coherence_is_one_for_a_single_solution(self):
        import random
        rnd = random.Random(1)
        for _ in range(50):
            a, b = complex(rnd.uniform(-9, 9), rnd.uniform(-9, 9)), complex(rnd.uniform(-9, 9), rnd.uniform(-9, 9))
            self.assertAlmostEqual(t.coherence(a, b), 1.0, places=12)
            self.assertLessEqual(t.coherence(a, b), 1.0)
        self.assertTrue(math.isnan(t.coherence(0j, 1 + 0j)))

    def test_frequency_ticks_are_round_and_plentiful(self):
        tk = t.frequency_ticks(600, 4300)
        self.assertEqual(tk[0], 600)
        self.assertGreaterEqual(len(tk), 15)
        self.assertTrue(all(600 <= v <= 4300 and v % 100 == 0 for v in tk))
        self.assertEqual(t.frequency_ticks(2000, 2000), [2000])
        self.assertGreaterEqual(len(t.frequency_ticks(540, 4300)), 12)
        svg = t.graph_svg(self.rows(), "r", "coherence")
        self.assertGreaterEqual(svg.count('stroke="#666"'), 15 + 11, "tick marks on both axes")

    def test_each_graph_is_its_own_valid_svg(self):
        import xml.dom.minidom as md
        for kind in t.GRAPHS:
            svg = t.graph_svg(self.rows(), "run_x", kind)
            md.parseString(svg)
            self.assertEqual(svg.count("<svg"), 1)
            self.assertIn("run_x", svg)
        self.assertIn("Mic 1 / Mic 2 coherence", t.graph_svg(self.rows(), "r", "coherence"))
        self.assertIn("exact layer value", t.graph_svg(self.rows(), "r", "absorption"))
        self.assertNotIn("exact layer value", t.graph_svg([{k: v for k, v in r.items() if k != "alpha_exact"} for r in self.rows()], "r", "absorption"))
        with self.assertRaises(ValueError):
            t.graph_svg(self.rows(), "r", "nope")

    def test_write_graphs_and_csv_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            paths = t.write_graphs(self.rows(), d, "stem", "title")
            self.assertEqual(sorted(p.name for p in paths), ["stem_plot_absorption.svg", "stem_plot_coherence.svg", "stem_plot_mic_pressure.svg"])
            t.write_csv(self.rows(), Path(d) / "x.csv")
            back = t.rows_from_csv(Path(d) / "x.csv")
            self.assertEqual(len(back), 4)
            self.assertAlmostEqual(back[1]["coherence"], 1.0, places=6)
            self.assertAlmostEqual(back[1]["abs_p1"], abs(complex(1.5, -2.0)), places=6)
            self.assertIn("coherence", (Path(d) / "x.csv").read_text().splitlines()[0])


class Run(unittest.TestCase):
    """The solver and the outputs (needs the openCFS build; skipped when it is not there)."""
    @classmethod
    def setUpClass(cls):
        import run_box
        if not Path(str(run_box.CFS)).exists():
            raise unittest.SkipTest("openCFS is not built here")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old = (mt.MESH_DIR, um.USER_DIR)
        mt.MESH_DIR, um.USER_DIR = Path(self.tmp.name) / "meshes", Path(self.tmp.name) / "mats"
        mt.MESH_DIR.mkdir()
        um.USER_DIR.mkdir()

    def tearDown(self):
        mt.MESH_DIR, um.USER_DIR = self._old
        self.tmp.cleanup()

    def go(self, mesh_text, material, f0=600.0, f1=4000.0, n=35, name="mesh_run"):
        mt.add("m1", mesh_text, "m.cdb")
        run = {"name": name, "environment": "impedance_tube", "series": "s", "freq_start": f0, "freq_stop": f1, "num_freq": n,
               "mesh": {"name": "m1", "material": material}}
        return run, t.run_one(run, Path(self.tmp.name) / "out")

    def test_flat_plug_matches_the_exact_layer(self):
        run, row = self.go(make_cdb(), "foam_light")
        self.assertTrue(row["status"].startswith("solved on the uploaded mesh; absorption checked"), row)
        self.assertLess(float(row["absorption_error"]), 0.02)
        self.assertGreater(float(row["absorption_coefficient"]), 0.1)
        d = Path(self.tmp.name) / "out" / "runs" / "s" / "mesh_run"
        for p in ("Result Data/mesh_run_absorption.csv", "Result Data/mesh_run_absorption.svg", "Solver Files/mesh_run.xml", "Solver Files/mesh_run.info.xml",
                  "Result Data/mesh_run_plot_absorption.svg", "Result Data/mesh_run_plot_coherence.svg", "Result Data/mesh_run_plot_mic_pressure.svg",
                  "results_hdf5/mesh_run.cfs", "mesh_run_paraview.py", "run.log", "materials.xml", "mesh_run.cdb", "rho_real.txt"):
            self.assertTrue((d / p).exists(), p)
        self.assertEqual(row["mesh_name"], "m1")
        self.assertEqual(len(row["mesh_sha256"]), 64)

    def test_table_material_gives_the_same_answer_as_the_built_in_one(self):
        um.add("tab_foam", tables(), {})
        _, a = self.go(make_cdb(), "foam_light", name="a")
        mt.delete("m1")
        _, b = self.go(make_cdb(), "tab_foam", name="b")
        self.assertAlmostEqual(float(a["absorption_coefficient"]), float(b["absorption_coefficient"]), delta=0.002)
        self.assertIn("user tables", b["material_source"])

    def test_stepped_face_runs_without_an_exact_value(self):
        _, row = self.go(make_cdb(step=True), "foam_light", n=8, name="stepped")
        self.assertIn("no exact value", row["status"])
        self.assertIn("NO_EXACT_VALUE", row["flags"])
        self.assertNotIn("absorption_exact", row)

    def test_one_frequency(self):
        _, row = self.go(make_cdb(), "foam_light", f0=2000.0, f1=2000.0, n=1, name="one")
        self.assertTrue(row["status"].startswith("solved on the uploaded mesh"), row)

    def test_engineer_file(self):
        if not ENGINEER_FILE.exists():
            self.skipTest("the engineer's FlatFace_mesh.cdb is not next to the project")
        mt.add("flatface", ENGINEER_FILE.read_text(), "FlatFace_mesh.cdb")
        run = {"name": "eng", "environment": "impedance_tube", "series": "s", "freq_start": 540.0, "freq_stop": 4300.0, "num_freq": 100,
               "mesh": {"name": "flatface", "material": "foam_light"}}
        row = t.run_one(run, Path(self.tmp.name) / "out")
        self.assertTrue(row["status"].startswith("solved on the uploaded mesh; absorption checked"), row)
        self.assertLess(float(row["absorption_error"]), 0.05, "the engineer's mesh is coarse (about 8 mm); a few percent is expected")


if __name__ == "__main__":
    unittest.main(verbosity=1)
