"""Tests for user_materials.py and its use (library, validator, tube layers, page API). Run: python3 -I tests/test_user_materials.py"""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import absorption  # noqa: E402
import gui_api as g  # noqa: E402
import run_box  # noqa: E402
import tube_env as t  # noqa: E402
import user_materials as um  # noqa: E402
import validate_manifest as vm  # noqa: E402

RHO0, C0 = 1.204, math.sqrt(141855.0 / 1.204)


def foam_tables(sigma=6000.0, f0=200.0, f1=4800.0, step=100.0, flip=False):
    """Four tables from the built-in Delany-Bazley foam formula (the same numbers a built-in foam would use)."""
    fs, out = [], {k: [] for k in um.TABLES}
    f = f0
    while f <= f1 + 1e-9:
        pr = run_box.db_properties(sigma, f, RHO0, C0)
        fs.append(f)
        sg = -1 if flip else 1
        out["rho_real"].append(pr["rho_c"].real)
        out["rho_imag"].append(sg * pr["rho_c"].imag)
        out["K_real"].append(pr["K_c"].real)
        out["K_imag"].append(sg * pr["K_c"].imag)
        f += step
    return fs, out


def as_texts(fs, cols):
    return {k: "".join(f"{a:.9g}\t{b:.12e}\n" for a, b in zip(fs, v)) for k, v in cols.items()}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = um.USER_DIR
        um.USER_DIR = Path(self._tmp.name) / "materials_user"
        um._cache.clear()
        self.fs, self.cols = foam_tables()
        self.texts = as_texts(self.fs, self.cols)

    def tearDown(self):
        um.USER_DIR = self._old
        um._cache.clear()
        self._tmp.cleanup()

    def err(self, fn, *a, **k):
        with self.assertRaises(um.MaterialError) as cm:
            fn(*a, **k)
        return str(cm.exception)


class Parsing(Base):
    def test_comments_blank_lines_and_separators(self):
        rows = um.parse_table("# header\n\n100, 1.5\n200;2.5\n% note\n300\t3.5\n", "x")
        self.assertEqual(rows, [(100.0, 1.5), (200.0, 2.5), (300.0, 3.5)])
        self.assertEqual(um.parse_table("﻿100 1\n200 2\n", "x")[0], (100.0, 1.0))

    def test_errors_name_the_line(self):
        self.assertIn("line 2", self.err(um.parse_table, "100 1\n200 x\n", "x"))
        self.assertIn("line 1 should have two numbers", self.err(um.parse_table, "100 1 5\n200 2\n", "x"))
        self.assertIn("line 2: the frequencies must rise", self.err(um.parse_table, "100 1\n100 2\n", "x"))
        self.assertIn("line 2: the frequencies must rise", self.err(um.parse_table, "200 1\n100 2\n", "x"))
        self.assertIn("above 0 Hz", self.err(um.parse_table, "0 1\n100 2\n", "x"))
        self.assertIn("not a finite number", self.err(um.parse_table, "100 nan\n200 2\n", "x"))
        self.assertIn("not a finite number", self.err(um.parse_table, "100 inf\n200 2\n", "x"))
        self.assertIn("at least two rows", self.err(um.parse_table, "100 1\n", "x"))
        self.assertIn("not a text file", self.err(um.parse_table, "100 1\x00\n200 2\n", "x"))
        self.assertIn("more than", self.err(um.parse_table, "".join(f"{i + 1} 1\n" for i in range(um.MAX_ROWS + 1)), "x"))

    def test_the_label_of_the_table_is_in_the_message(self):
        self.assertIn(um.LABELS["K_imag"], self.err(um.check_tables, {**self.texts, "K_imag": "1 2 3\n"}))


class Tables(Base):
    def test_valid_tables(self):
        tables, warnings = um.check_tables(self.texts)
        self.assertEqual(tables["f"][0], 200.0)
        self.assertEqual(len(tables["f"]), 47)
        self.assertEqual(warnings, [])

    def test_missing_table(self):
        msg = self.err(um.check_tables, {k: v for k, v in self.texts.items() if k != "K_real"})
        self.assertIn("missing table", msg)
        self.assertIn("bulk modulus, real", msg)
        self.assertIn("missing", self.err(um.check_tables, {**self.texts, "rho_imag": "  \n"}))

    def test_the_four_tables_must_share_their_frequencies(self):
        shifted = {**self.texts, "K_imag": self.texts["K_imag"].replace("300\t", "301\t", 1)}
        self.assertIn("same frequencies", self.err(um.check_tables, shifted))
        short = {**self.texts, "rho_imag": "".join(self.texts["rho_imag"].splitlines(True)[:-1])}
        self.assertIn("same frequencies", self.err(um.check_tables, short))

    def test_real_parts_must_be_positive(self):
        lines = self.texts["rho_real"].splitlines(True)
        bad = {**self.texts, "rho_real": "".join(lines[:2] + [lines[2].split()[0] + "\t-1.0\n"] + lines[3:])}
        self.assertIn("must be above 0", self.err(um.check_tables, bad))
        bad = {**self.texts, "K_real": "".join(f"{a}\t0\n" for a in self.fs)}
        self.assertIn("must be above 0", self.err(um.check_tables, bad))

    def test_loss_sign_the_other_time_convention_is_refused_with_an_explanation(self):
        fs, cols = foam_tables(flip=True)
        msg = self.err(um.check_tables, as_texts(fs, cols))
        self.assertIn("opposite sign", msg)
        self.assertIn("e^{+jwt}", msg)

    def test_loss_sign_single_violations_name_the_row(self):
        c = {k: list(v) for k, v in self.cols.items()}
        c["rho_imag"][3] = 0.01
        msg = self.err(um.check_tables, as_texts(self.fs, c))
        self.assertIn("must not be positive", msg)
        self.assertIn("row 4", msg)
        c = {k: list(v) for k, v in self.cols.items()}
        c["K_imag"][5] = -1.0
        msg = self.err(um.check_tables, as_texts(self.fs, c))
        self.assertIn("must not be negative", msg)
        self.assertIn("row 6", msg)

    def test_a_lossless_table_is_allowed_with_a_note(self):
        c = {k: list(v) for k, v in self.cols.items()}
        c["rho_imag"] = [0.0] * len(self.fs)
        c["K_imag"] = [0.0] * len(self.fs)
        _, w = um.check_tables(as_texts(self.fs, c))
        self.assertTrue(any("no loss" in x for x in w))

    def test_odd_units_are_warned(self):
        c = {k: list(v) for k, v in self.cols.items()}
        c["K_real"] = [v / 1000 for v in c["K_real"]]                     # kPa given as Pa-by-mistake: the speed is far too low
        c["K_imag"] = [v / 1000 for v in c["K_imag"]]
        _, w = um.check_tables(as_texts(self.fs, c))
        self.assertTrue(any("sound speed" in x for x in w), w)

    def test_oversize_file(self):
        big = {**self.texts, "rho_real": "# " + "x" * um.MAX_FILE_BYTES + "\n" + self.texts["rho_real"]}
        self.assertIn("kB", self.err(um.check_tables, big))


class Names(Base):
    def test_rules(self):
        for ok in ("my_foam", "Foam-2.1", "a", "x" * 40):
            self.assertEqual(um.check_name(ok), ok)
        for bad in ("", " ", "a b", "../x", "x/y", ".hidden", "-x", "x" * 41, "é", None, 5):
            self.err(um.check_name, bad)

    def test_reserved_and_built_in_names(self):
        for n in ("air", "AIR", "rigid", "perforated_plate", "plate1", "Plate12", "foam_light", "FOAM_DENSE"):
            self.err(um.check_name, n)


class Library(Base):
    def test_add_list_use_and_delete(self):
        r = um.add("my_foam", self.texts, {k: f"{k}.txt" for k in um.TABLES})
        self.assertEqual((r["name"], r["rows"], r["f_min"], r["f_max"]), ("my_foam", 47, 200.0, 4800.0))
        folder = um.USER_DIR / "my_foam"
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ["K_imag.txt", "K_real.txt", "material.xml", "meta.json", "rho_imag.txt", "rho_real.txt"])
        meta = json.loads((folder / "meta.json").read_text())
        self.assertEqual(meta["source_files"]["rho_real"], "rho_real.txt")
        self.assertEqual(set(meta["sha256"]), set(um.TABLES))
        self.assertIn("sample1D('K_imag.txt',f,1)", (folder / "material.xml").read_text())
        self.assertEqual(um.names(), ["my_foam"])
        lib = um.load_library()
        self.assertEqual(lib["my_foam"]["kind"], "tabulated")
        self.assertTrue(lib["my_foam"]["user"])
        self.assertIn("foam_light", lib)                                     # the built-in ones are still there
        self.assertEqual(um.describe()[0]["name"], "my_foam")
        um.delete("my_foam")
        self.assertEqual(um.names(), [])
        self.assertNotIn("my_foam", um.load_library())
        self.assertFalse((um.USER_DIR / "my_foam").exists())

    def test_duplicates_are_refused_even_with_another_case(self):
        um.add("my_foam", self.texts)
        self.assertIn("already exists", self.err(um.add, "my_foam", self.texts))
        self.assertIn("already exists", self.err(um.add, "MY_FOAM", self.texts))

    def test_a_bad_table_keeps_nothing(self):
        self.err(um.add, "bad", {**self.texts, "K_imag": "1 2 3\n"})
        self.assertEqual(um.names(), [])
        self.assertEqual([p.name for p in um.USER_DIR.iterdir()] if um.USER_DIR.exists() else [], [])

    def test_delete_of_something_that_is_not_there(self):
        self.assertIn("no user material", self.err(um.delete, "nothing"))
        self.assertIn("no user material", self.err(um.delete, "../materials_library.json"))
        self.assertTrue(um.LIBRARY_FILE.is_file(), "the built-in library is never touched")

    def test_interpolation(self):
        um.add("my_foam", self.texts)
        for i in (0, 10, 46):                                                  # at a row it returns the row exactly
            f = self.fs[i]
            rho, K = um.properties("my_foam", f)
            self.assertAlmostEqual(rho.real, self.cols["rho_real"][i], places=9)
            self.assertAlmostEqual(K.imag, self.cols["K_imag"][i], places=3)
        f = (self.fs[4] + self.fs[5]) / 2                                      # between two rows: linear
        rho, K = um.properties("my_foam", f)
        self.assertAlmostEqual(rho.real, (self.cols["rho_real"][4] + self.cols["rho_real"][5]) / 2, places=9)
        self.assertAlmostEqual(K.real, (self.cols["K_real"][4] + self.cols["K_real"][5]) / 2, places=3)
        self.assertIn("outside the tables", self.err(um.properties, "my_foam", 199.0))
        self.assertIn("outside the tables", self.err(um.properties, "my_foam", 4801.0))
        um.properties("my_foam", 4800.0)

    def test_the_wave_number_has_the_sign_of_a_loss(self):
        um.add("my_foam", self.texts)
        rho, K = um.properties("my_foam", 1000.0)
        k = um.wave_number(rho, K, 1000.0)
        self.assertGreater(k.real, 0)
        self.assertLess(k.imag, 0)

    def test_files_changed_on_disk_are_noticed(self):
        um.add("my_foam", self.texts)
        um._cache.clear()
        p = um.USER_DIR / "my_foam" / "rho_real.txt"
        p.write_text(p.read_text() + "# edited by hand\n")
        self.assertIn("has changed since it was added", self.err(um.properties, "my_foam", 1000.0))


class UsedInTheTube(Base):
    RUN = {"name": "x", "environment": "impedance_tube", "freq_start": 600, "freq_stop": 4800, "num_freq": 22}

    def setUp(self):
        super().setUp()
        um.add("my_foam", self.texts)

    def report(self, run):
        return vm.validate_manifest({"runs": [run]})[0][0]

    def test_a_layer_of_the_material_is_valid_with_a_warning(self):
        r = self.report({**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}]})
        self.assertEqual(r.errors, [], r.issues)
        self.assertIn("TABLE_MATERIAL_NOT_CHECKED", [i["code"] for i in r.warnings])
        r = self.report({**self.RUN, "sample": {"material": "my_foam", "thickness": 0.04}})
        self.assertEqual(r.errors, [], r.issues)

    def test_the_sweep_must_lie_inside_the_tables(self):
        for lo, hi in ((100, 4800), (600, 5000), (100, 5000)):
            r = self.report({**self.RUN, "freq_start": lo, "freq_stop": hi, "num_freq": 5, "layers": [{"material": "my_foam", "thickness": 0.04}]})
            self.assertIn("MATERIAL_FREQUENCY_RANGE", [i["code"] for i in r.errors], (lo, hi))
        r = self.report({**self.RUN, "freq_start": 200, "freq_stop": 4800, "layers": [{"material": "my_foam", "thickness": 0.04}]})
        self.assertEqual(r.errors, [], "the ends themselves are inside")

    def test_a_deleted_material_is_unknown(self):
        um.delete("my_foam")
        r = self.report({**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}]})
        self.assertIn("UNKNOWN_MATERIAL", [i["code"] for i in r.errors])

    def test_properties_match_the_built_in_foam_it_was_made_from(self):
        run = {**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}]}
        built = {**self.RUN, "layers": [{"material": "foam_light", "thickness": 0.04}]}
        for f in (600.0, 1800.0, 4800.0):
            a = t.foam_properties(run, f, "my_foam")[0]
            b = t.foam_properties(built, f, "foam_light")[0]
            self.assertLess(abs(a["rho_c"] - b["rho_c"]), 1e-8 * abs(b["rho_c"]))
            self.assertLess(abs(a["K_c"] - b["K_c"]), 1e-8 * abs(b["K_c"]))
            self.assertLess(abs(a["k"] - b["k"]), 1e-8 * abs(b["k"]))
        self.assertAlmostEqual(t.foam_mesh_size(run, "my_foam"), t.foam_mesh_size(built, "foam_light"), places=9)

    def test_the_exact_stack_equals_the_built_in_foams(self):
        run = {**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}, {"material": "air", "thickness": 0.02}]}
        built = {**self.RUN, "layers": [{"material": "foam_light", "thickness": 0.04}, {"material": "air", "thickness": 0.02}]}
        for f in (600.0, 2000.0, 4000.0):
            a = absorption.stack_absorption(f, t.stack_for_exact(run, f), RHO0, C0)
            b = absorption.stack_absorption(f, t.stack_for_exact(built, f), RHO0, C0)
            self.assertAlmostEqual(a, b, places=9)

    def test_regions_geometry_and_xml(self):
        run = {**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}]}
        self.assertTrue(t.per_frequency(run))
        self.assertEqual([(x["region"], x["material"], x["kind"]) for x in t.foam_regions(run)], [("foam1", "my_foam", "foam")])
        x = t.sim_xml(run, "tube", 1000.0, 1000.0, 1)
        self.assertIn('<region name="foam1" material="my_foam">', x)
        self.assertIn("Physical Volume(\"foam1\"", t.geo_text(run))
        self.assertIn("my_foam", t.material_source_text(t.foam_regions(run), t.foam_library()))
        self.assertIn("user tables", t.material_source_text(t.foam_regions(run), t.foam_library()))
        self.assertNotIn("ILLUSTRATIVE", t.material_source_text(t.foam_regions(run), t.foam_library()))

    def test_estimate_works_for_a_table_material(self):
        e = t.estimate({**self.RUN, "layers": [{"material": "my_foam", "thickness": 0.04}]})
        self.assertGreater(e["tets"], 50000)


class UsedInTheBox(Base):
    BASE = {"name": "b", "units": "m", "box": {"L": 1, "W": 0.1, "H": 0.1}, "frequency_hz": 300, "source_pa": 1,
            "air": {"density": 1.204, "bulk_modulus": 141855}, "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3}}

    def setUp(self):
        super().setUp()
        self.fs, self.cols = foam_tables(f0=100.0, f1=1000.0, step=100.0)       # 100 to 1000 Hz, a row every 100 Hz
        um.add("my_foam", as_texts(self.fs, self.cols))

    def report(self, **extra):
        return vm.validate_manifest({"runs": [{**self.BASE, **extra}]})[0][0]

    def test_a_slab_a_cylinder_and_a_sphere_may_be_made_of_it(self):
        for extra in ({"foam_slab": {"material": "my_foam", "thickness": 0.2}},
                      {"object": {"type": "sphere", "center": [0.5, 0.05, 0.05], "radius": 0.03, "material": "my_foam"}},
                      {"object": {"type": "cylinder", "axis": "z", "center": [0.5, 0.05, 0.05], "radius": 0.03, "height": 0.06, "material": "my_foam"}}):
            r = self.report(**extra)
            self.assertEqual(r.errors, [], r.issues)
            self.assertIn("TABLE_MATERIAL_NOT_CHECKED", [i["code"] for i in r.warnings])
            self.assertNotIn("FOAM_ILLUSTRATIVE", [i["code"] for i in r.warnings], "that warning is about the built-in foams' generic values")

    def test_a_plate_cannot_be_foam(self):
        r = self.report(object={"type": "plate", "x0": 0.5, "thickness": 0.02, "hole_radius": 0.01, "holes": [[0.05, 0.05]], "material": "my_foam"})
        self.assertIn("FOAM_NOT_SUPPORTED", [i["code"] for i in r.errors])

    def test_the_frequency_must_lie_inside_the_tables(self):
        for f in (50, 1500):
            r = self.report(frequency_hz=f, foam_slab={"material": "my_foam", "thickness": 0.2})
            self.assertIn("MATERIAL_FREQUENCY_RANGE", [i["code"] for i in r.errors], f)
        for f in (100, 450, 1000):
            self.assertNotIn("MATERIAL_FREQUENCY_RANGE", [i["code"] for i in self.report(frequency_hz=f, foam_slab={"material": "my_foam", "thickness": 0.2}).errors], f)

    def test_the_foam_mesh_follows_the_materials_wavelength(self):
        a = vm.validate_manifest({"runs": [{**self.BASE, "foam_slab": {"material": "my_foam", "thickness": 0.2}}]})[0][0].estimate
        b = vm.validate_manifest({"runs": [{**self.BASE, "foam_slab": {"material": "foam_light", "thickness": 0.2}}]})[0][0].estimate
        self.assertEqual(a["tets"], b["tets"], "the table was made from foam_light, so the estimate is the same")

    def test_properties_match_the_built_in_foam(self):
        lib = um.load_library()
        for f in (100.0, 300.0, 1000.0):
            a = run_box.foam_props("my_foam", lib, f, RHO0, C0)
            b = run_box.foam_props("foam_light", lib, f, RHO0, C0)
            for key in ("rho_c", "K_c", "k", "Zc"):
                self.assertLess(abs(a[key] - b[key]), 1e-8 * abs(b[key]), (f, key))
            self.assertIsNone(a["X"])
            self.assertTrue(a["in_range"])
        c = run_box.foam_props("my_foam", lib, 300.0, RHO0, C0, conjugate=True)
        self.assertEqual(c["rho_c"].imag, -run_box.foam_props("my_foam", lib, 300.0, RHO0, C0)["rho_c"].imag)

    def test_the_solver_material_block_says_where_it_came_from(self):
        lib = um.load_library()
        props = run_box.foam_props("my_foam", lib, 300.0, RHO0, C0)
        xml = run_box.foam_materials_xml("my_foam", lib, props)
        self.assertIn('<material name="my_foam">', xml)
        self.assertIn("user tables", xml)
        self.assertNotIn("Delany", xml)
        self.assertIn("Delany-Bazley", run_box.foam_materials_xml("foam_light", lib, run_box.foam_props("foam_light", lib, 300.0, RHO0, C0)))

    def test_the_exact_layer_value_from_properties(self):
        lib = um.load_library()
        run = {"frequency_hz": 300.0, "foam_slab": {"material": "my_foam", "thickness": 0.2}}
        for f in (100.0, 300.0, 1000.0):
            run["frequency_hz"] = f
            a = absorption.exact_from_props(run, run_box.foam_props("my_foam", lib, f, RHO0, C0), RHO0, C0)
            b = absorption.layer_absorption(f, 0.2, 6000.0, RHO0, C0)
            self.assertAlmostEqual(a, b, places=9)
        self.assertIsNone(absorption.exact_from_props({"frequency_hz": 300.0}, {"rho_c": 1, "K_c": 1}, RHO0, C0), "never raises")


class PageApi(Base):
    def test_add_and_delete_through_the_api_functions(self):
        r = g.material_add({"name": "my_foam", "files": self.texts, "source_names": {k: f"{k}.txt" for k in um.TABLES}})
        self.assertTrue(r["ok"], r)
        self.assertIn("my_foam", [m["id"] for m in r["options"]["materials"] if m["kind"] == "tabulated"])
        row = next(m for m in r["options"]["materials"] if m["id"] == "my_foam")
        self.assertEqual((row["user"], row["f_min"], row["f_max"]), (True, 200.0, 4800.0))
        self.assertEqual(r["info"]["user"][0]["name"], "my_foam")
        self.assertEqual(g.materials_info()["user"][0]["rows"], 47)
        d = g.material_delete({"name": "my_foam"})
        self.assertTrue(d["ok"])
        self.assertEqual(d["info"]["user"], [])
        self.assertFalse([m for m in d["options"]["materials"] if m["kind"] == "tabulated"])

    def test_errors_come_back_as_text_not_exceptions(self):
        self.assertFalse(g.material_add(None)["ok"])
        self.assertFalse(g.material_add({"name": "x"})["ok"])
        r = g.material_add({"name": "x", "files": {**self.texts, "K_real": "nope"}})
        self.assertFalse(r["ok"])
        self.assertIn("bulk modulus, real", r["error"])
        self.assertFalse(g.material_add({"name": "../x", "files": self.texts})["ok"])
        self.assertFalse(g.material_add({"name": "x", "files": {k: 5 for k in um.TABLES}})["ok"])
        self.assertFalse(g.material_delete({"name": "nothing"})["ok"])
        self.assertFalse(g.material_delete(None)["ok"])

    def test_the_layer_text_uses_the_new_material_end_to_end(self):
        g.material_add({"name": "my_foam", "files": self.texts})
        env = {**g.DEFAULT_ENV, "environment_type": "impedance_tube", "freq_start": "600", "freq_stop": "4800", "freq_step": "200",
               "tube_layers": "my_foam 40\nair 20"}
        p = g.preview({"environment": env, "objects": []})
        self.assertTrue(p["report"]["ok"], p["report"])
        self.assertEqual(p["manifest"]["runs"][0]["layers"][0]["material"], "my_foam")
        back = g.form_from_manifest(p["manifest"])
        self.assertTrue(back["representable"], back)

    def test_the_options_list_marks_built_in_and_user_materials(self):
        g.material_add({"name": "my_foam", "files": self.texts})
        mats = {m["id"]: m for m in g.list_options()["materials"]}
        self.assertFalse(mats["foam_light"]["user"])
        self.assertTrue(mats["my_foam"]["user"])
        self.assertEqual(g.list_options()["material_tables"][0]["id"], "rho_real")

    def test_delete_is_refused_while_a_run_is_in_progress(self):
        g.material_add({"name": "my_foam", "files": self.texts})
        old_active, old_jobs = g._active, dict(g._jobs)
        try:
            g._jobs["fake"] = {"state": "running"}
            g._active = "fake"
            r = g.material_delete({"name": "my_foam"})
            self.assertFalse(r["ok"])
            self.assertIn("in progress", r["error"])
            self.assertEqual(um.names(), ["my_foam"])
        finally:
            g._active = old_active
            g._jobs.clear()
            g._jobs.update(old_jobs)


class Plates(Base):
    def test_built_in_plates_are_in_the_library(self):
        lib = um.load_library()
        for n, d, p in (("plate_mpp_a", 0.0004, 0.01), ("plate_mpp_b", 0.0003, 0.02)):
            self.assertEqual((lib[n]["kind"], lib[n]["hole_diameter_m"], lib[n]["perforation"]), ("perforated_plate", d, p))
            self.assertIn("illustrative", lib[n]["label"])
            self.assertFalse(lib[n].get("user"))

    def test_add_use_list_and_delete_a_plate(self):
        r = um.add_plate("my_plate", 0.0005, 0.03)
        self.assertEqual((r["name"], r["kind"]), ("my_plate", "perforated_plate"))
        self.assertEqual([p.name for p in (um.USER_DIR / "my_plate").iterdir()], ["meta.json"])
        lib = um.load_library()
        self.assertEqual((lib["my_plate"]["kind"], lib["my_plate"]["user"], lib["my_plate"]["hole_diameter_m"], lib["my_plate"]["perforation"]),
                         ("perforated_plate", True, 0.0005, 0.03))
        self.assertIn("0.5 mm holes, 3% open", lib["my_plate"]["label"])
        d = um.describe()[0]
        self.assertEqual((d["name"], d["kind"], d["hole_diameter_m"], d["perforation"]), ("my_plate", "perforated_plate", 0.0005, 0.03))
        run = {"name": "x", "environment": "impedance_tube", "freq_start": 600, "freq_stop": 1200, "num_freq": 4,
               "layers": [{"material": "my_plate", "thickness": 0.0005}, {"material": "air", "thickness": 0.05}]}
        self.assertEqual(vm.validate_manifest({"runs": [run]})[0][0].errors, [])
        self.assertEqual(t.plate_entry(run["layers"][0])["perforation"], 0.03)
        um.delete("my_plate")
        self.assertNotIn("my_plate", um.load_library())
        self.assertIn("UNKNOWN_MATERIAL", [i["code"] for i in vm.validate_manifest({"runs": [run]})[0][0].errors])

    def test_the_library_is_remembered_until_something_changes(self):
        a = um.load_library()
        um.add_plate("p1", 0.0004, 0.01)
        self.assertIn("p1", um.load_library())
        um.delete("p1")
        self.assertNotIn("p1", um.load_library())
        a["foam_light"]["flow_resistivity_pa_s_m2"] = 1               # a caller changing its copy must not change the library
        self.assertEqual(um.load_library()["foam_light"]["flow_resistivity_pa_s_m2"], 6000)

    def test_ranges_and_numbers(self):
        for d, p, word in ((0.00001, 0.01, "hole diameter"), (0.01, 0.01, "hole diameter"), (0.0004, 0.0001, "perforation"),
                           (0.0004, 0.5, "perforation"), (float("nan"), 0.01, "hole diameter"), ("0.4", 0.01, "hole diameter"),
                           (True, 0.01, "hole diameter"), (0.0004, None, "perforation")):
            self.assertIn(word, self.err(um.add_plate, "bad", d, p), (d, p))
        self.assertEqual(um.names(), [], "nothing is kept")
        um.add_plate("edges", 0.0001, 0.002)
        um.add_plate("edges2", 0.003, 0.30)

    def test_names_follow_the_same_rules(self):
        for n in ("air", "rigid", "plate_mpp_a", "foam_light", "plate3", "../x", ""):
            self.err(um.add_plate, n, 0.0004, 0.01)
        um.add_plate("my_plate", 0.0004, 0.01)
        self.err(um.add_plate, "MY_PLATE", 0.0004, 0.01)
        self.err(um.add, "my_plate", {k: v for k, v in as_texts(*foam_tables()).items()})

    def test_a_plate_is_not_a_table_material(self):
        um.add_plate("my_plate", 0.0004, 0.01)
        self.assertIn("not a table material", self.err(um.tables, "my_plate"))
        self.assertIn("not a table material", self.err(um.properties, "my_plate", 1000.0))

    def test_the_box_refuses_a_plate_material_with_an_explanation(self):
        run = {"name": "b", "units": "m", "box": {"L": 1, "W": 0.1, "H": 0.1}, "frequency_hz": 300, "source_pa": 1,
               "air": {"density": 1.204, "bulk_modulus": 141855}, "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3},
               "foam_slab": {"material": "plate_mpp_a", "thickness": 0.2}}
        r = vm.validate_manifest({"runs": [run]})[0][0]
        self.assertIn("PLATE_MATERIAL_NOT_FOR_THE_BOX", [i["code"] for i in r.errors])
        self.assertNotIn("SLAB_NOT_FOAM", [i["code"] for i in r.errors], "one clear message, not a misleading second one")

    def test_page_api_add_plate(self):
        r = g.material_add_plate({"name": "my_plate", "hole_diameter_mm": "0.5", "perforation_percent": 3})
        self.assertTrue(r["ok"], r)
        row = next(m for m in r["options"]["materials"] if m["id"] == "my_plate")
        self.assertEqual((row["kind"], row["user"], row["hole_diameter_m"], row["perforation"]), ("perforated_plate", True, 0.0005, 0.03))
        self.assertEqual(r["info"]["user"][0]["kind"], "perforated_plate")
        for bad in (None, {"name": "x"}, {"name": "x", "hole_diameter_mm": "abc", "perforation_percent": 1},
                    {"name": "x", "hole_diameter_mm": 0.4, "perforation_percent": 99}, {"name": "foam_light", "hole_diameter_mm": 0.4, "perforation_percent": 1}):
            self.assertFalse(g.material_add_plate(bad)["ok"], bad)
        self.assertTrue(g.material_delete({"name": "my_plate"})["ok"])

    def test_options_carry_what_the_page_shows_for_built_in_materials(self):
        mats = {m["id"]: m for m in g.list_options()["materials"]}
        self.assertEqual(mats["foam_light"]["flow_resistivity"], 6000)
        self.assertEqual(mats["plate_mpp_a"]["hole_diameter_m"], 0.0004)
        lim = g.list_options()["material_limits"]
        self.assertEqual(lim["plate_hole_mm"], [0.1, 3.0])
        self.assertEqual(lim["plate_perforation_percent"], [0.2, 30.0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
