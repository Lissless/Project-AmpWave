"""Tests for gui_api.py and gui.py. Run: python3 -I tests/test_gui_api.py   (no solver is started)."""
import http.client
import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
sys.path.insert(0, str(HERE))        # gui.py sits in the repository root
import gui_api as g  # noqa: E402
import gui  # noqa: E402


class BuildManifest(unittest.TestCase):
    def test_empty_box_is_valid(self):
        p = g.preview({"object_kind": "none"})
        self.assertTrue(p["report"]["ok"], p["report"])
        self.assertNotIn("object", p["manifest"]["runs"][0])

    def test_each_object_kind_builds_and_validates(self):
        for kind in ("cylinder", "sphere", "plate"):
            p = g.preview({"object_kind": kind})
            self.assertTrue(p["report"]["ok"], (kind, p["report"]["runs"]))
            self.assertEqual(p["manifest"]["runs"][0]["object"]["type"], kind)

    def test_foam_slab(self):
        p = g.preview({"object_kind": "foam_slab", "L": "1", "W": "0.1", "H": "0.1", "material": "foam_light",
                       "slab_thickness": "0.3"})
        self.assertTrue(p["report"]["ok"], p["report"]["runs"])
        self.assertEqual(p["manifest"]["runs"][0]["foam_slab"], {"material": "foam_light", "thickness": 0.3})

    def test_bad_number_is_reported_and_blocks(self):
        p = g.preview({"object_kind": "sphere", "radius": "abc"})
        self.assertFalse(p["report"]["ok"])
        self.assertEqual(p["form_errors"][0]["field"], "radius")

    def test_blank_and_nonfinite_are_rejected(self):
        for bad in ("", "nan", "inf"):
            p = g.preview({"L": bad})
            self.assertFalse(p["report"]["ok"], bad)

    def test_validator_decides_not_the_form(self):
        p = g.preview({"object_kind": "sphere", "radius": "0.6"})   # bigger than the box
        self.assertFalse(p["report"]["ok"])
        codes = {i["code"] for r in p["report"]["runs"] for i in r["issues"]}
        self.assertIn("OBJECT_OUTSIDE_BOX", codes)

    def test_plate_grid_matches_reference_manifest(self):
        ref = json.loads((HERE / "manifests" / "manifest_plate.json").read_text())["runs"][0]["object"]["holes"]
        m, _ = g.build_manifest({"object_kind": "plate", "holes_nx": "2", "holes_ny": "2"})
        self.assertEqual(sorted(m["runs"][0]["object"]["holes"]), sorted(ref))

    def test_probe_lines(self):
        m, errs = g.build_manifest({"probes": "a 0.1 0.1 0.1\nb 0.2,0.2,0.2"})
        self.assertEqual(m["runs"][0]["probes"], {"a": [0.1, 0.1, 0.1], "b": [0.2, 0.2, 0.2]})
        self.assertFalse(errs)
        _, errs = g.build_manifest({"probes": "a 0.1 0.1"})
        self.assertTrue(errs)

    def test_unknown_form_keys_are_ignored(self):
        m, _ = g.build_manifest({"object_kind": "none", "evil": "x", "air": {"density": 5}})
        self.assertEqual(m["runs"][0]["air"], g.AIR)

    def test_name_suggested_and_sanitised_by_validator(self):
        m, _ = g.build_manifest({"object_kind": "cylinder", "material": "foam_dense"})
        self.assertEqual(m["runs"][0]["name"], "cyl_foam_dense_r0.1_150Hz")
        p = g.preview({"name": "bad name/../x"})
        codes = {i["code"] for r in p["report"]["runs"] for i in r["issues"]}
        self.assertTrue(codes & {"NAME_SANITIZED", "BAD_NAME"})


class Centred(unittest.TestCase):
    big = {"L": "2", "W": "2", "H": "2"}

    def test_centred_cylinder_and_sphere(self):
        for kind in ("cylinder", "sphere"):
            m, errs = g.build_manifest({**self.big, "object_kind": kind, "center_object": "yes",
                                        "cx": "0.5", "cy": "0.25", "cz": "0.25"})
            self.assertEqual(m["runs"][0]["object"]["center"], [1.0, 1.0, 1.0], kind)
            self.assertFalse(errs)

    def test_not_centred_uses_the_fields(self):
        m, _ = g.build_manifest({**self.big, "object_kind": "sphere", "center_object": "no",
                                 "cx": "0.5", "cy": "0.25", "cz": "0.25"})
        self.assertEqual(m["runs"][0]["object"]["center"], [0.5, 0.25, 0.25])

    def test_centred_ignores_bad_centre_fields(self):
        m, errs = g.build_manifest({"object_kind": "sphere", "center_object": "yes", "cx": "abc"})
        self.assertFalse(errs)
        self.assertEqual(m["runs"][0]["object"]["center"], [0.5, 0.25, 0.25])

    def test_centred_plate_x0(self):
        m, _ = g.build_manifest({**self.big, "object_kind": "plate", "center_object": "yes", "x0": "0.1"})
        self.assertEqual(m["runs"][0]["object"]["x0"], 1.0)

    def test_default_is_centred_and_matches_reference_box(self):
        self.assertEqual(g.DEFAULT_FORM["center_object"], "yes")
        m, _ = g.build_manifest({"object_kind": "cylinder"})
        self.assertEqual(m["runs"][0]["object"]["center"], [0.5, 0.25, 0.25])

    def test_slice_origin_hint(self):
        m, _ = g.build_manifest({**self.big, "object_kind": "cylinder", "center_object": "yes"})
        self.assertEqual(g._view_origin(m["runs"][0]), [1.0, 1.0, 1.0])
        m, _ = g.build_manifest({"object_kind": "foam_slab", "L": "1", "W": "0.1", "H": "0.1",
                                 "slab_thickness": "0.3", "material": "foam_light"})
        self.assertEqual(g._view_origin(m["runs"][0]), [0.15, 0.05, 0.05])
        self.assertIsNone(g._view_origin({"box": {"L": 1, "W": 1, "H": 1}}))
        self.assertIsNone(g._view_origin("junk"))


def flat(r):
    """Environment plus first object of a reflect result, as one flat form (the single-run shape)."""
    return {**r["environment"], **(r["objects"][0] if r["objects"] else {})}


class Reflect(unittest.TestCase):
    """manifest -> form (the form follows hand edits of the manifest text)."""
    FORMS = [
        {"object_kind": "none"},
        {"object_kind": "cylinder", "material": "foam_medium"},
        {"object_kind": "cylinder", "material": "rigid", "L": "2", "W": "2", "H": "2", "center_object": "no",
         "cx": "0.7", "cy": "0.6", "cz": "0.5", "radius": "0.15", "height": "0.2"},
        {"object_kind": "sphere", "L": "1.5", "W": "1.25", "H": "1.5", "center_object": "yes"},
        {"object_kind": "plate", "holes_nx": "3", "holes_ny": "2", "center_object": "yes"},
        {"object_kind": "plate", "holes_nx": "1", "holes_ny": "1", "center_object": "no", "x0": "0.3"},
        {"object_kind": "foam_slab", "L": "1", "W": "0.1", "H": "0.1", "material": "foam_dense",
         "slab_thickness": "0.3"},
        {"object_kind": "sphere", "probes": "a 0.1 0.1 0.1\nb 0.2 0.2 0.2"},
    ]

    def test_round_trip_form_to_manifest_to_form(self):
        for form in self.FORMS:
            m, errs = g.build_manifest(form)
            self.assertFalse(errs, form)
            r = g.form_from_manifest(m)
            self.assertTrue(r["representable"], (form, r["unsupported"]))
            m2, errs2 = g.build_manifest(flat(r))
            self.assertEqual(m2, m, form)          # the form shows exactly what the manifest says
            self.assertFalse(errs2)

    def test_reference_manifests(self):
        for f in sorted((HERE / "manifests").glob("manifest_*.json")):
            for run in json.loads(f.read_text())["runs"]:
                r = g.form_from_manifest({"runs": [run]})
                if r["representable"]:
                    back = g.build_manifest(flat(r))[0]["runs"][0]
                    if "probes" in run:
                        self.assertEqual(back, run, f.name)

    def test_centre_tick_follows_the_numbers(self):
        m, _ = g.build_manifest({"object_kind": "sphere", "L": "2", "W": "2", "H": "2", "center_object": "yes"})
        self.assertEqual(flat(g.form_from_manifest(m))["center_object"], "yes")
        m["runs"][0]["object"]["center"] = [1.0, 1.0, 0.9]
        r = g.form_from_manifest(m)
        self.assertEqual(flat(r)["center_object"], "no")
        self.assertEqual(flat(r)["cz"], "0.9")

    def test_unsupported_content_is_reported(self):
        base, _ = g.build_manifest({"object_kind": "cylinder"})

        def case(edit):
            m = json.loads(json.dumps(base))
            edit(m)
            return g.form_from_manifest(m)

        r = case(lambda m: m["runs"].append(dict(m["runs"][0], name="second")))
        self.assertTrue(r["representable"])          # a second run in the same environment is a second object
        self.assertEqual(len(r["objects"]), 2)
        r = case(lambda m: m["runs"].append(dict(m["runs"][0], name="second", frequency_hz=200)))
        self.assertFalse(r["representable"])         # a different environment cannot be shown
        self.assertIn("frequency_hz", " ".join(r["unsupported"]))
        self.assertFalse(case(lambda m: m["runs"][0].update(allow_large=True))["representable"])
        self.assertFalse(case(lambda m: m["runs"][0]["air"].update(density=1.3))["representable"])
        self.assertFalse(case(lambda m: m["runs"][0].update(units="mm"))["representable"])
        self.assertFalse(case(lambda m: m["runs"][0]["object"].update(axis="x"))["representable"])
        self.assertFalse(case(lambda m: m["runs"][0]["object"].update(material="nope"))["representable"])
        self.assertFalse(case(lambda m: m["runs"][0].update(foam_slab={"thickness": 0.1, "material": "foam_light"}))
                         ["representable"])
        self.assertFalse(case(lambda m: m["runs"][0].update(probes={"a b": [0, 0, 0]}))["representable"])
        self.assertFalse(case(lambda m: m.update(extra=1))["representable"])

    def test_plate_holes_must_be_a_grid(self):
        m, _ = g.build_manifest({"object_kind": "plate"})
        self.assertTrue(g.form_from_manifest(m)["representable"])
        m["runs"][0]["object"]["holes"][0] = [0.1, 0.1]
        self.assertFalse(g.form_from_manifest(m)["representable"])
        m["runs"][0]["object"]["local_size"] = 0.01
        self.assertFalse(g.form_from_manifest(m)["representable"])

    def test_garbage_never_raises(self):
        for bad in (None, 5, "x", [], {}, {"runs": []}, {"runs": [1]}, {"runs": [None]}, {"runs": {}},
                    {"runs": [{"object": 5}]}, {"runs": [{"object": {"type": 5}}]},
                    {"runs": [{"box": 3, "mesh": "x", "probes": 7, "object": {"type": "plate", "holes": "zz"}}]},
                    {"runs": [{"object": {"type": "plate", "holes": [[1]], "x0": "a"}, "box": {"L": "a"}}]},
                    {"runs": [{"foam_slab": 3}]}, {"runs": [{"object": {"type": "sphere", "center": "abc"}}]}):
            r = g.form_from_manifest(bad)
            self.assertIn("representable", r, bad)
            json.dumps(r)                            # must be JSON-serialisable

    def test_missing_values_show_as_blank_not_defaults(self):
        r = g.form_from_manifest({"runs": [{"name": "x", "object": {"type": "cylinder", "center": [1, 1, 1],
                                                                    "radius": 0.1}}]})
        self.assertEqual(flat(r)["height"], "")
        self.assertEqual(flat(r)["L"], "")


class Multi(unittest.TestCase):
    """Environment plus several objects: one run per object, same environment."""
    ENV = {"L": "2", "W": "2", "H": "2", "frequency_hz": "100"}
    OBJS = [{"object_kind": "sphere", "radius": "0.2"},
            {"object_kind": "cylinder", "material": "foam_medium"},
            {"object_kind": "plate", "holes_nx": "2", "holes_ny": "2"}]

    def test_one_run_per_object_sharing_the_environment(self):
        m, errs = g.build_manifest_multi(self.ENV, self.OBJS)
        self.assertFalse(errs)
        runs = m["runs"]
        self.assertEqual(len(runs), 3)
        for k in ("box", "frequency_hz", "source_pa", "air", "mesh", "probes", "units"):
            self.assertTrue(all(r[k] == runs[0][k] for r in runs), k)
        self.assertEqual([r.get("object", {}).get("type") for r in runs], ["sphere", "cylinder", "plate"])
        self.assertEqual(runs[0]["box"], {"L": 2.0, "W": 2.0, "H": 2.0})

    def test_centred_objects_follow_the_environment(self):
        m, _ = g.build_manifest_multi({"L": "3", "W": "1", "H": "1"}, [{"object_kind": "sphere", "radius": "0.1"}])
        self.assertEqual(m["runs"][0]["object"]["center"], [1.5, 0.5, 0.5])

    def test_blank_probes_get_one_shared_default_set(self):
        m, _ = g.build_manifest_multi({"L": "1", "W": "0.1", "H": "0.1"},
                                      [{"object_kind": "foam_slab", "material": "foam_light"},
                                       {"object_kind": "sphere", "radius": "0.01"}])
        self.assertEqual(m["runs"][0]["probes"], m["runs"][1]["probes"])
        self.assertEqual(set(m["runs"][0]["probes"]), {"behind", "front", "corner"})

    def test_suggested_names_are_made_unique(self):
        m, _ = g.build_manifest_multi({}, [{"object_kind": "sphere"}, {"object_kind": "sphere"},
                                           {"object_kind": "sphere"}])
        names = [r["name"] for r in m["runs"]]
        self.assertEqual(len(set(names)), 3, names)
        self.assertEqual(names[1], names[0] + "_2")
        self.assertTrue(g.preview({"environment": {}, "objects": [{"object_kind": "sphere"}] * 2})["report"]["ok"])

    def test_explicit_duplicate_names_are_left_for_the_validator(self):
        p = g.preview({"environment": {}, "objects": [{"name": "a", "object_kind": "none"},
                                                      {"name": "a", "object_kind": "none"}]})
        self.assertFalse(p["report"]["ok"])

    def test_errors_are_scoped(self):
        _, errs = g.build_manifest_multi({"L": "abc"}, [{"object_kind": "sphere", "radius": "x"},
                                                        {"object_kind": "sphere", "radius": "y"}])
        scopes = [(e["scope"], e.get("index")) for e in errs]
        self.assertEqual(scopes.count(("environment", None)), 1)      # the shared environment is reported once
        self.assertIn(("object", 0), scopes)
        self.assertIn(("object", 1), scopes)

    def test_no_objects_and_too_many(self):
        p = g.preview({"environment": {}, "objects": []})
        self.assertFalse(p["report"]["ok"])
        self.assertEqual(p["manifest"], {"runs": []})
        self.assertTrue(any(e["scope"] == "objects" for e in p["form_errors"]))
        m, errs = g.build_manifest_multi({}, [{"object_kind": "none"}] * (g.MAX_RUNS + 3))
        self.assertEqual(len(m["runs"]), g.MAX_RUNS)
        self.assertTrue(errs)

    def test_validate_reports_the_object_index(self):
        p = g.preview({"environment": self.ENV, "objects": self.OBJS})
        self.assertEqual([r["index"] for r in p["report"]["runs"]], [0, 1, 2])

    def test_flat_form_is_still_accepted(self):
        p = g.preview({"object_kind": "sphere", "radius": "0.1"})
        self.assertEqual(len(p["manifest"]["runs"]), 1)

    def test_reflect_many_objects_round_trip(self):
        m, errs = g.build_manifest_multi(self.ENV, self.OBJS)
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r["unsupported"])
        self.assertEqual([o["object_kind"] for o in r["objects"]], ["sphere", "cylinder", "plate"])
        self.assertEqual(r["environment"]["L"], "2.0")
        m2, _ = g.build_manifest_multi(r["environment"], r["objects"])
        self.assertEqual(m2, m)

    def test_reflect_environment_mismatch_names_the_object_and_field(self):
        m, _ = g.build_manifest_multi(self.ENV, self.OBJS)
        m["runs"][2]["box"]["L"] = 3.0
        m["runs"][1]["source_pa"] = 2.0
        r = g.form_from_manifest(m)
        self.assertFalse(r["representable"])
        text = " | ".join(r["unsupported"])
        self.assertIn("object 3", text)
        self.assertIn("object 2", text)
        self.assertEqual(len(r["objects"]), 3)       # all three objects are still shown

    def test_reflect_notes_name_the_object(self):
        m, _ = g.build_manifest_multi(self.ENV, self.OBJS)
        m["runs"][1]["allow_large"] = True
        r = g.form_from_manifest(m)
        self.assertFalse(r["representable"])
        self.assertTrue(any(n.startswith("object 2:") for n in r["unsupported"]), r["unsupported"])


class SeriesNames(unittest.TestCase):
    """Run series name: one folder for all the objects of a run."""

    def test_series_is_copied_to_every_run(self):
        m, _ = g.build_manifest_multi({"series": " foam_study_1 "}, [{"object_kind": "sphere"}, {"object_kind": "none"}])
        self.assertEqual([r.get("series") for r in m["runs"]], ["foam_study_1", "foam_study_1"])

    def test_blank_series_leaves_the_key_out(self):
        m, _ = g.build_manifest_multi({"series": "  "}, [{"object_kind": "sphere"}])
        self.assertNotIn("series", m["runs"][0])

    def test_bad_series_is_rejected_by_the_validator(self):
        for bad in ("../x", "a/b", ".x", "has space"):
            p = g.preview({"environment": {"series": bad}, "objects": [{"object_kind": "sphere"}]})
            self.assertFalse(p["report"]["ok"], bad)
            codes = {i["code"] for r in p["report"]["runs"] for i in r["issues"]}
            self.assertIn("BAD_SERIES", codes)

    def test_series_round_trips_and_belongs_to_the_environment(self):
        m, _ = g.build_manifest_multi({"series": "s1"}, [{"object_kind": "sphere"}, {"object_kind": "plate"}])
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r["unsupported"])
        self.assertEqual(r["environment"]["series"], "s1")
        self.assertNotIn("series", r["objects"][0])
        self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)
        m["runs"][1]["series"] = "other"
        r = g.form_from_manifest(m)
        self.assertFalse(r["representable"])
        self.assertIn("series", " ".join(r["unsupported"]))

    def test_results_paths_follow_the_series(self):
        import tempfile
        old = g.HERE
        with tempfile.TemporaryDirectory() as tmp:
            g.HERE = Path(tmp)
            try:
                (Path(tmp) / "runs" / "s1" / "r1" / "results_hdf5").mkdir(parents=True)
                (Path(tmp) / "runs" / "s1" / "r1" / "results_hdf5" / "r1.cfs").write_text("x")
                (Path(tmp) / "runs" / "r2" / "results_hdf5").mkdir(parents=True)
                (Path(tmp) / "runs" / "r2" / "results_hdf5" / "r2.cfs").write_text("x")
                a = g._present_row({"run": "r1", "series": "s1"}, {"series": "s1"}, "20261129_120000_abcd")["paths"]
                self.assertEqual(a["run_folder"], str(Path(tmp) / "runs" / "s1" / "r1"))
                self.assertTrue(a["paraview_file"].endswith("runs/s1/r1/results_hdf5/r1.cfs"))
                b = g._present_row({"run": "r2"}, {}, "20261129_120000_abcd")["paths"]
                self.assertEqual(b["run_folder"], str(Path(tmp) / "runs" / "r2"))
                # a series name that is not a valid folder name is never used as a path
                c = g._present_row({"run": "r1", "series": "../s1"}, {"series": "../s1"}, "x")["paths"]
                self.assertNotIn("paraview_file", c)
            finally:
                g.HERE = old

    def test_result_card_offers_the_runs_paraview_script(self):
        import tempfile
        old = g.HERE
        with tempfile.TemporaryDirectory() as tmp:
            g.HERE = Path(tmp)
            try:
                d = Path(tmp) / "runs" / "s1" / "r1"
                (d / "results_hdf5").mkdir(parents=True)
                (d / "results_hdf5" / "r1.cfs").write_text("x")
                self.assertNotIn("paraview_script", g._present_row({"run": "r1"}, {"series": "s1"}, "x")["paths"])
                (d / "r1_paraview.py").write_text("# script")
                paths = g._present_row({"run": "r1"}, {"series": "s1"}, "x")["paths"]
                self.assertEqual(paths["paraview_script"], str(d / "r1_paraview.py"))
            finally:
                g.HERE = old

    def test_run_folder_helper(self):
        self.assertEqual(g.run_folder("s", "r"), g.HERE / "runs" / "s" / "r")
        self.assertEqual(g.run_folder("", "r"), g.HERE / "runs" / "r")


class PointSourceForm(unittest.TestCase):
    """Environment sound source: plane wave on the end face, or a list of point sources."""
    ROW = {"x": "0.8", "y": "0.15", "z": "0.35", "pressure_at_1m_pa": "2", "phase_deg": "0"}
    ROW2 = {"x": "0.2", "y": "0.4", "z": "0.1", "pressure_at_1m_pa": "1", "phase_deg": "90"}

    def env(self, **kw):
        return {"source_mode": "point", "sources": [dict(self.ROW), dict(self.ROW2)], **kw}

    def test_default_is_the_plane_wave_source(self):
        m, errs = g.build_manifest_multi({}, [{"object_kind": "sphere"}])
        self.assertFalse(errs)
        self.assertIn("source_pa", m["runs"][0])
        self.assertNotIn("sources", m["runs"][0])

    def test_point_sources_replace_the_end_face_source(self):
        m, errs = g.build_manifest_multi(self.env(), [{"object_kind": "cylinder"}, {"object_kind": "none"}])
        self.assertFalse(errs)
        for r in m["runs"]:
            self.assertNotIn("source_pa", r)
            self.assertEqual(len(r["sources"]), 2)
        self.assertEqual(m["runs"][0]["sources"][1],
                         {"type": "point", "position": [0.2, 0.4, 0.1], "pressure_at_1m_pa": 1.0, "phase_deg": 90.0})
        self.assertEqual(m["runs"][0]["sources"], m["runs"][1]["sources"])      # shared by every object
        self.assertTrue(g.preview({"environment": self.env(), "objects": [{"object_kind": "cylinder"}]})["report"]["ok"])

    def test_source_errors_belong_to_the_environment(self):
        bad = self.env(sources=[dict(self.ROW, x="abc", pressure_at_1m_pa="")])
        _, errs = g.build_manifest_multi(bad, [{"object_kind": "sphere"}, {"object_kind": "sphere"}])
        self.assertTrue(all(e["scope"] == "environment" for e in errs if e["field"] == "sources"))
        self.assertEqual(sum(1 for e in errs if e["field"] == "sources"), 2)     # reported once, not per object
        _, errs = g.build_manifest_multi(self.env(sources=[]), [{"object_kind": "sphere"}])
        self.assertTrue(any("at least one" in e["message"] for e in errs))
        _, errs = g.build_manifest_multi({"source_mode": "nope"}, [{"object_kind": "sphere"}])
        self.assertTrue(any(e["field"] == "source_mode" for e in errs))

    def test_plane_source_pressure_is_not_needed_in_point_mode(self):
        m, errs = g.build_manifest_multi(self.env(source_pa=""), [{"object_kind": "none"}])
        self.assertFalse([e for e in errs if e["field"] == "source_pa"])

    def test_the_validator_decides_where_a_source_may_be(self):
        inside = self.env(sources=[dict(self.ROW, x="0.5", y="0.25", z="0.25")])
        p = g.preview({"environment": inside, "objects": [{"object_kind": "cylinder"}]})
        self.assertFalse(p["report"]["ok"])
        codes = {i["code"] for r in p["report"]["runs"] for i in r["issues"]}
        self.assertIn("SOURCE_INSIDE_OBJECT", codes)

    def test_round_trip_through_the_manifest(self):
        m, _ = g.build_manifest_multi(self.env(), [{"object_kind": "cylinder"}, {"object_kind": "sphere", "radius": "0.05"}])
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r["unsupported"])
        self.assertEqual(r["environment"]["source_mode"], "point")
        self.assertEqual([s["pressure_at_1m_pa"] for s in r["environment"]["sources"]], ["2.0", "1.0"])
        self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)

    def test_plane_manifest_reflects_as_plane_with_default_rows_ready(self):
        m, _ = g.build_manifest_multi({}, [{"object_kind": "sphere"}])
        r = g.form_from_manifest(m)
        self.assertEqual(r["environment"]["source_mode"], "plane")
        self.assertEqual(len(r["environment"]["sources"]), 1)
        self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)

    def test_sources_that_differ_between_runs_lock_the_form(self):
        m, _ = g.build_manifest_multi(self.env(), [{"object_kind": "sphere"}, {"object_kind": "none"}])
        m["runs"][1]["sources"][0]["pressure_at_1m_pa"] = 5.0
        r = g.form_from_manifest(m)
        self.assertFalse(r["representable"])
        self.assertIn("sources", " ".join(r["unsupported"]))

    def test_odd_source_content_is_reported(self):
        m, _ = g.build_manifest_multi(self.env(), [{"object_kind": "sphere"}])
        m["runs"][0]["sources"][0]["colour"] = "red"
        self.assertFalse(g.form_from_manifest(m)["representable"])
        m["runs"][0]["sources"] = [{"type": "line"}]
        self.assertFalse(g.form_from_manifest(m)["representable"])
        m["runs"][0]["sources"] = "x"
        self.assertFalse(g.form_from_manifest(m)["representable"])
        json.dumps(g.form_from_manifest(m))

    def test_no_foam_plot_for_point_sources(self):
        import tempfile
        old = g.JOBS_DIR
        with tempfile.TemporaryDirectory() as tmp:
            g.JOBS_DIR = Path(tmp)
            try:
                (g.JOBS_DIR / "20261129_120000_abcd").mkdir()
                run = {"name": "x", "foam_slab": {"thickness": 0.2, "material": "foam_light"},
                       "sources": [{"type": "point", "position": [0.5, 0.2, 0.2], "pressure_at_1m_pa": 1}]}
                (g.JOBS_DIR / "20261129_120000_abcd" / "manifest.json").write_text(json.dumps({"runs": [run]}))
                svg, err = g.plot_svg("20261129_120000_abcd", "x")
                self.assertIsNone(svg)
                self.assertIn("plane-wave", err)
                row = g._present_row({"run": "x"}, run, "20261129_120000_abcd")
                self.assertNotIn("plot_url", row["paths"])
            finally:
                g.JOBS_DIR = old

    def test_limits_are_offered_to_the_page(self):
        self.assertEqual(g.list_options()["limits"]["max_sources"], g.vm.MAX_SOURCES)
        self.assertIn("sources", g.list_options()["default_environment"])


class AbsorptionForm(unittest.TestCase):
    ENV = {"L": "0.3", "W": "0.035", "H": "0.035", "frequency_hz": "500"}
    SLAB = {"object_kind": "foam_slab", "material": "foam_light", "slab_thickness": "0.1"}

    def runs(self, env=None, objs=None):
        m, errs = g.build_manifest_multi({**self.ENV, **(env or {})}, objs or [self.SLAB])
        self.assertFalse(errs)
        return m["runs"]

    def test_a_foam_layer_with_the_plane_wave_source_measures_absorption_by_default(self):
        r = self.runs()[0]
        self.assertEqual(r["absorption"], {"method": "two_microphone"})
        self.assertTrue(g.preview({"environment": self.ENV, "objects": [self.SLAB]})["report"]["ok"])

    def test_it_can_be_turned_off_and_is_not_added_where_it_does_not_apply(self):
        self.assertNotIn("absorption", self.runs(objs=[{**self.SLAB, "absorption": "no"}])[0])
        self.assertNotIn("absorption", self.runs(env={"source_mode": "point"})[0])
        cyl = self.runs(env={"L": "1", "W": "0.5", "H": "0.5"}, objs=[{"object_kind": "cylinder"}])[0]
        self.assertNotIn("absorption", cyl)

    def test_sweep_runs_all_carry_it(self):
        runs = self.runs(env={"frequency_mode": "sweep", "freq_start": "300", "freq_stop": "900", "freq_step": "300"})
        self.assertEqual(len(runs), 3)
        self.assertTrue(all(r["absorption"] == {"method": "two_microphone"} for r in runs))

    def test_the_form_follows_the_manifest(self):
        for absorb in ("yes", "no"):
            m, _ = g.build_manifest_multi(self.ENV, [{**self.SLAB, "absorption": absorb}])
            r = g.form_from_manifest(m)
            self.assertTrue(r["representable"], r["unsupported"])
            self.assertEqual(r["objects"][0]["absorption"], absorb)
            self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)

    def test_settings_the_form_cannot_show_lock_it(self):
        m, _ = g.build_manifest_multi(self.ENV, [self.SLAB])
        m["runs"][0]["absorption"] = {"method": "two_microphone", "spacing": 0.04}
        self.assertFalse(g.form_from_manifest(m)["representable"])
        m["runs"][0]["absorption"] = {"method": "other"}
        self.assertFalse(g.form_from_manifest(m)["representable"])

    def test_result_card_shows_the_absorption_first(self):
        row = {"run": "x", "status": "s", "absorption_coefficient": 0.5, "absorption_exact": 0.5, "other_field": 1}
        head = g._present_row(row)["headline"]
        self.assertEqual(head["absorption_coefficient"], 0.5)
        self.assertEqual(head["absorption_exact"], 0.5)
        self.assertNotIn("other_field", head)


class SweepForm(unittest.TestCase):
    """Frequency sweep: every object is run once per frequency; the runs of an object share a group."""
    ENV = {"series": "s1", "L": "0.5", "W": "0.05", "H": "0.05", "frequency_mode": "sweep", "freq_start": "500",
           "freq_stop": "1500", "freq_step": "250"}
    OBJS = [{"object_kind": "foam_slab", "material": "foam_light", "slab_thickness": "0.1"},
            {"object_kind": "foam_slab", "material": "foam_dense", "slab_thickness": "0.1", "name": "dense_layer"}]

    def build(self, env=None, objs=None):
        return g.build_manifest_multi({**self.ENV, **(env or {})}, self.OBJS if objs is None else objs)

    def test_each_object_is_run_at_every_frequency_object_by_object(self):
        m, errs = self.build()
        self.assertFalse(errs)
        runs = m["runs"]
        self.assertEqual(len(runs), 10)
        self.assertEqual([r["frequency_hz"] for r in runs[:5]], [500.0, 750.0, 1000.0, 1250.0, 1500.0])
        self.assertEqual({r["group"] for r in runs[:5]}, {"foam_slab_foam_light_d0.1"})
        self.assertEqual({r["group"] for r in runs[5:]}, {"dense_layer"})
        self.assertEqual(runs[0]["name"], "foam_slab_foam_light_d0.1_500Hz")
        self.assertEqual(runs[9]["name"], "dense_layer_1500Hz")
        self.assertEqual(len({r["name"] for r in runs}), 10)

    def test_everything_but_frequency_name_and_group_is_shared(self):
        runs = self.build()[0]["runs"]
        for k in ("box", "source_pa", "air", "mesh", "probes", "units", "series"):
            self.assertTrue(all(r[k] == runs[0][k] for r in runs), k)
        self.assertTrue(all(r["foam_slab"]["material"] == "foam_light" for r in runs[:5]))

    def test_single_mode_is_unchanged(self):
        m, _ = g.build_manifest_multi({"frequency_mode": "single", "frequency_hz": "200", "freq_start": "1", "freq_stop": "2"},
                                      [{"object_kind": "sphere"}])
        self.assertEqual(len(m["runs"]), 1)
        self.assertNotIn("group", m["runs"][0])
        self.assertEqual(m["runs"][0]["frequency_hz"], 200.0)

    def test_decimal_frequencies_make_safe_names(self):
        m, errs = self.build({"freq_start": "100.5", "freq_stop": "101.5", "freq_step": "0.5"}, [{"object_kind": "none"}])
        self.assertFalse(errs)
        self.assertEqual([r["name"] for r in m["runs"]], ["empty_box_100p5Hz", "empty_box_101Hz", "empty_box_101p5Hz"])

    def test_same_suggested_names_get_numbers_per_object(self):
        m, _ = self.build({"freq_stop": "750"}, [{"object_kind": "sphere"}, {"object_kind": "sphere"}])
        self.assertEqual([r["group"] for r in m["runs"]], ["sph_rigid_r0.1"] * 2 + ["sph_rigid_r0.1_2"] * 2)
        self.assertEqual(len({r["name"] for r in m["runs"]}), 4)

    def test_bad_sweeps_give_errors_and_no_runs(self):
        for bad, text in (({"freq_step": "0"}, "greater than 0"), ({"freq_step": "-5"}, "greater than 0"),
                          ({"freq_stop": "100"}, "not be below"), ({"freq_start": "abc"}, "not a number"),
                          ({"freq_step": ""}, "empty"), ({"freq_step": "0.001"}, "at most")):
            m, errs = self.build(bad)
            self.assertEqual(m["runs"], [], bad)
            self.assertTrue(any(text in e["message"] for e in errs), (bad, errs))
            self.assertTrue(all(e["scope"] == "environment" for e in errs))

    def test_total_number_of_runs_is_capped(self):
        many = [{"object_kind": "none"}] * 20
        m, errs = self.build({"freq_start": "100", "freq_stop": "2000", "freq_step": "100"}, many)    # 20 x 20 = 400
        self.assertEqual(m["runs"], [])
        self.assertTrue(any("at most" in e["message"] for e in errs))
        self.assertFalse(g.start_run({"runs": [{}] * (g.MAX_TOTAL_RUNS + 1)})["ok"])

    def test_validator_report_names_each_runs_group(self):
        p = g.preview({"environment": self.ENV, "objects": self.OBJS})
        self.assertTrue(p["report"]["ok"], p["report"]["errors"])
        self.assertEqual([r["group"] for r in p["report"]["runs"]][:6], ["foam_slab_foam_light_d0.1"] * 5 + ["dense_layer"])

    def test_form_follows_a_sweep_manifest(self):
        m, _ = self.build()
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r["unsupported"])
        env = r["environment"]
        self.assertEqual((env["frequency_mode"], float(env["freq_start"]), float(env["freq_stop"]), float(env["freq_step"])),
                         ("sweep", 500.0, 1500.0, 250.0))
        self.assertEqual([o["name"] for o in r["objects"]], ["foam_slab_foam_light_d0.1", "dense_layer"])
        self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)

    def test_a_single_frequency_group_is_a_sweep_of_one(self):
        m, _ = self.build({"freq_stop": "500"}, [{"object_kind": "none"}])
        r = g.form_from_manifest(m)
        self.assertTrue(r["representable"], r["unsupported"])
        self.assertEqual(g.build_manifest_multi(r["environment"], r["objects"])[0], m)

    def test_things_the_form_cannot_show_lock_it(self):
        m, _ = self.build()
        uneven = json.loads(json.dumps(m))
        uneven["runs"][2]["frequency_hz"] = 1010.0
        uneven["runs"][2]["name"] = "foam_slab_foam_light_d0.1_1010Hz"
        self.assertFalse(g.form_from_manifest(uneven)["representable"])
        renamed = json.loads(json.dumps(m))
        renamed["runs"][0]["name"] = "something_else"
        self.assertFalse(g.form_from_manifest(renamed)["representable"])
        mixed = json.loads(json.dumps(m))
        del mixed["runs"][0]["group"]
        self.assertFalse(g.form_from_manifest(mixed)["representable"])
        different = json.loads(json.dumps(m))
        different["runs"][7]["frequency_hz"] = 777.0
        self.assertFalse(g.form_from_manifest(different)["representable"])
        other_env = json.loads(json.dumps(m))
        other_env["runs"][3]["box"]["L"] = 0.6
        self.assertFalse(g.form_from_manifest(other_env)["representable"])
        descending = json.loads(json.dumps(m))
        descending["runs"][:5] = descending["runs"][:5][::-1]
        self.assertFalse(g.form_from_manifest(descending)["representable"])

    def test_garbage_in_a_sweep_manifest_never_raises(self):
        for bad in ({"runs": [{"group": "a"}]}, {"runs": [{"group": "a", "frequency_hz": "x"}, {"group": "a"}]},
                    {"runs": [{"group": 5}]}, {"runs": [{"group": "a", "name": None, "frequency_hz": 1, "box": 3}]}):
            r = g.form_from_manifest(bad)
            self.assertIn("representable", r)
            json.dumps(r)


class SweepOutputs(unittest.TestCase):
    JOB = "20261130_120000_abcd"

    def rows(self):
        return [{"run": f"{o}_{f}Hz", "series": "s1", "group": o, "frequency_hz": f, "status": "solved", "solutionIsOkay": True,
                 "probe_front_pa": f / 100.0, "probe_front_imag_pa": 0.0} for o in ("a", "b") for f in (100, 200)]

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (g.HERE, g.JOBS_DIR)
        g.HERE, g.JOBS_DIR = Path(self.tmp.name), Path(self.tmp.name) / "gui_jobs"
        (g.JOBS_DIR / self.JOB).mkdir(parents=True)

    def tearDown(self):
        g.HERE, g.JOBS_DIR = self.old
        self.tmp.cleanup()

    def test_job_end_writes_the_sweep_files_and_serves_the_plots(self):
        job = {"rows": self.rows(), "stderr": ""}
        g._finish_sweeps(job, g.JOBS_DIR / self.JOB)
        self.assertEqual(len(job["sweeps"]), 4)       # two objects, the combined CSV, and one probe side by side
        self.assertTrue((Path(self.tmp.name) / "runs" / "s1" / "a_sweep.csv").exists())
        self.assertTrue((Path(self.tmp.name) / "runs" / "s1" / "all_objects_sweep.csv").exists())
        for i in range(3):                              # three plots: a, b and the comparison
            svg, err = g.sweep_plot_svg(self.JOB, i)
            self.assertIsNone(err)
            self.assertTrue(svg.startswith("<svg"))
        self.assertIsNone(g.sweep_plot_svg(self.JOB, 3)[0])

    def test_no_group_means_no_sweep_files(self):
        job = {"rows": [{"run": "x", "series": "s1", "frequency_hz": 1}], "stderr": ""}
        g._finish_sweeps(job, g.JOBS_DIR / self.JOB)
        self.assertEqual(job["sweeps"], [])

    def test_plot_route_refuses_bad_requests_for_sweeps(self):
        job = {"rows": self.rows(), "stderr": ""}
        g._finish_sweeps(job, g.JOBS_DIR / self.JOB)
        for jid, i in (("bad", 0), ("../../x", 0), ("20261130_120000_ffff", 0), (self.JOB, 99), (self.JOB, "x"),
                       (self.JOB, -1), (None, 0)):
            svg, err = g.sweep_plot_svg(jid, i)
            self.assertIsNone(svg, (jid, i))
            self.assertTrue(err)

    def test_plot_route_only_serves_svg_files_inside_runs(self):
        outside = Path(self.tmp.name) / "secret.svg"
        outside.write_text("<svg/>")
        (Path(self.tmp.name) / "runs").mkdir(exist_ok=True)
        notsvg = Path(self.tmp.name) / "runs" / "x.csv"
        notsvg.write_text("a,b")
        (g.JOBS_DIR / self.JOB / "sweeps.json").write_text(json.dumps({"plots": [str(outside), str(notsvg)]}))
        for i in (0, 1):
            self.assertIsNone(g.sweep_plot_svg(self.JOB, i)[0])

    def test_absorption_plots_are_numbered_in_the_order_they_were_written(self):
        rows = self.rows()
        for r in rows:
            r["absorption_coefficient"] = 0.5
            r["absorption_exact"] = 0.5
        job = {"id": self.JOB, "state": "done", "runs": ["a_100Hz"], "estimate_s": 1, "timeout_s": 900, "returncodes": [0],
               "stderr": "", "done": 1, "current": "x", "started": 0, "finished": 1, "timed_out_runs": [], "rows": rows,
               "run_defs": [{}], "manifest_path": "/nonexistent", "sweeps": []}
        g._finish_sweeps(job, g.JOBS_DIR / self.JOB)
        g._jobs[self.JOB] = job
        try:
            st = g.job_status(self.JOB)
        finally:
            del g._jobs[self.JOB]
        urls = {s.get("group") or s.get("compare") or "combined": s for s in st["sweeps"]}
        pn = lambda u: int(u.rsplit("=", 1)[1])
        self.assertEqual([pn(urls["a"]["plot_url"]), pn(urls["a"]["absorption_plot_url"])], [0, 1])
        self.assertEqual([pn(urls["b"]["plot_url"]), pn(urls["b"]["absorption_plot_url"])], [2, 3])
        self.assertNotIn("plot_url", urls["combined"])
        self.assertEqual(pn(urls["front"]["plot_url"]), 4)
        self.assertEqual(pn(urls["absorption"]["plot_url"]), 5)
        for i in range(6):                                         # every number is a plot that can be served
            self.assertIsNone(g.sweep_plot_svg(self.JOB, i)[1], i)
        self.assertIsNone(g.sweep_plot_svg(self.JOB, 6)[0])

    def test_job_status_lists_the_sweep_files(self):
        job = {"id": self.JOB, "state": "done", "runs": ["a_100Hz"], "estimate_s": 1, "timeout_s": 900,
               "returncodes": [0], "stderr": "", "done": 1, "current": "x", "started": 0, "finished": 1, "timed_out_runs": [],
               "rows": self.rows(), "run_defs": [{}], "manifest_path": "/nonexistent", "sweeps": []}
        g._finish_sweeps(job, g.JOBS_DIR / self.JOB)
        g._jobs[self.JOB] = job
        try:
            st = g.job_status(self.JOB)
        finally:
            del g._jobs[self.JOB]
        groups = [s for s in st["sweeps"] if "group" in s]
        self.assertEqual([s["group"] for s in groups], ["a", "b"])
        self.assertTrue(groups[0]["csv"].endswith("a_sweep.csv"))
        self.assertEqual(groups[0]["plot_url"], f"/api/sweep_plot?job={self.JOB}&i=0")
        self.assertEqual(groups[1]["plot_url"], f"/api/sweep_plot?job={self.JOB}&i=1")
        combined = [s for s in st["sweeps"] if s.get("combined")][0]
        self.assertTrue(combined["csv"].endswith("all_objects_sweep.csv"))
        self.assertNotIn("plot_url", combined)                 # the combined CSV has no plot, so it takes no plot number
        self.assertEqual((combined["runs"], combined["objects"]), (4, 2))
        compare = [s for s in st["sweeps"] if s.get("compare") == "front"][0]
        self.assertTrue(compare["csv"].endswith("compare_front.csv"))
        self.assertEqual(compare["plot_url"], f"/api/sweep_plot?job={self.JOB}&i=2")


class Summary(unittest.TestCase):
    def test_summary_rows_have_timestamp_first_and_newest_first(self):
        s = g.read_summary(5)
        if s["rows"]:
            self.assertEqual(list(s["rows"][0])[0], "timestamp")
            stamped = [r["timestamp"] for r in s["rows"] if r["timestamp"]]
            self.assertEqual(stamped, sorted(stamped, reverse=True))


class Plot(unittest.TestCase):
    RUN = "foam_slab_light_d0.3_150Hz"      # an existing finished run in this folder

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.old = g.JOBS_DIR
        g.JOBS_DIR = Path(self.tmp.name)

    def tearDown(self):
        g.JOBS_DIR = self.old
        self.tmp.cleanup()

    def make_job(self, runs, job="20261129_120000_abcd"):
        (g.JOBS_DIR / job).mkdir()
        (g.JOBS_DIR / job / "manifest.json").write_text(json.dumps({"runs": runs}))
        return job

    def test_plot_for_slab_run(self):
        if not (HERE / "runs" / self.RUN / "results_gmsh" / f"{self.RUN}_result.msh").exists():
            self.skipTest("reference slab run not present")
        job = self.make_job([{"name": self.RUN, "foam_slab": {"thickness": 0.3, "material": "foam_light"}}])
        svg, err = g.plot_svg(job, self.RUN)
        self.assertIsNone(err)
        self.assertTrue(svg.startswith("<svg"))
        self.assertIn(">foam layer</text>", svg)

    def test_refusals(self):
        job = self.make_job([{"name": "sph", "object": {"type": "sphere"}},
                             {"name": "slab_unfinished", "foam_slab": {"thickness": 0.1, "material": "foam_light"}}])
        for jid, run in (("../../etc", "x"), ("bad", "x"), ("20261129_120000_ffff", "x"), (job, "other"),
                         (job, "sph"), (job, "slab_unfinished"), (job, "../x"), (None, "x")):
            svg, err = g.plot_svg(jid, run)
            self.assertIsNone(svg, (jid, run))
            self.assertTrue(err)

    def test_present_row_offers_plot_only_for_slabs(self):
        job = "20261129_120000_abcd"
        if not (HERE / "runs" / self.RUN / "results_hdf5" / f"{self.RUN}.cfs").exists():
            self.skipTest("reference slab run not present")
        slab = {"foam_slab": {"thickness": 0.3, "material": "foam_light"}, "box": {"L": 1, "W": 0.1, "H": 0.1}}
        r = g._present_row({"run": self.RUN}, slab, job)
        self.assertIn("plot_url", r["paths"])
        r = g._present_row({"run": self.RUN}, {"object": {"type": "sphere", "center": [1, 1, 1]}}, job)
        self.assertNotIn("plot_url", r["paths"])

    def test_plot_script_and_function_agree(self):
        import plot_slabs
        svg = plot_slabs.render_svg([("a", [(0.0, 0.5), (1.0, 1.0)], "#000")], foam_end=0.3)
        self.assertIn(">foam layer</text>", svg)
        self.assertNotIn(">foam layer</text>", plot_slabs.render_svg([("a", [(0.0, 0.5), (1.0, 1.0)], "#000")]))


class RunGate(unittest.TestCase):
    def test_rejected_manifest_is_not_run(self):
        before = set((g.JOBS_DIR).glob("*")) if g.JOBS_DIR.exists() else set()
        r = g.start_run({"runs": [{"name": "x"}]})
        self.assertFalse(r["ok"])
        after = set((g.JOBS_DIR).glob("*")) if g.JOBS_DIR.exists() else set()
        self.assertEqual(before, after)       # nothing was written, nothing started

    def test_non_dict_and_too_many_runs(self):
        self.assertFalse(g.start_run([1, 2])["ok"])
        self.assertFalse(g.start_run({"runs": [{}] * (g.MAX_RUNS + 1)})["ok"])

    def test_existing_run_folder_needs_confirmation(self):
        m, _ = g.build_manifest({"name": "empty_box_150Hz", "object_kind": "none"})
        if (HERE / "runs" / "empty_box_150Hz").exists():
            r = g.start_run(m, confirm_overwrite=False)
            self.assertTrue(r.get("needs_overwrite_confirmation"))

    def test_parse_json_objects(self):
        text = '{\n "a": 1\n}\n{\n "b": 2\n}\n'
        self.assertEqual(g._parse_json_objects(text), [{"a": 1}, {"b": 2}])
        self.assertEqual(g._parse_json_objects("junk"), [])


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), gui.make_handler(0))
        cls.port = cls.srv.server_address[1]
        # the handler was built with port 0; rebuild with the real port
        cls.srv.RequestHandlerClass = gui.make_handler(cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        return r.status, r.read()

    def test_page_and_api(self):
        self.assertEqual(self.req("GET", "/")[0], 200)
        s, b = self.req("GET", "/api/options")
        self.assertEqual(s, 200)
        self.assertIn("materials", json.loads(b))

    def test_only_fixed_routes_are_served(self):
        for p in ("/gui_api.py", "/../gui_api.py", "/summary.csv", "/gui/app.js", "/%2e%2e/gui_api.py"):
            self.assertEqual(self.req("GET", p)[0], 404, p)

    def test_bad_host_origin_and_type(self):
        self.assertEqual(self.req("GET", "/api/options", headers={"Host": "evil.example"})[0], 403)
        j = {"Content-Type": "application/json"}
        self.assertEqual(self.req("POST", "/api/preview", "{}", {**j, "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/preview", "{}", {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.req("POST", "/api/preview", "{bad", j)[0], 400)
        self.assertEqual(self.req("POST", "/api/preview", "[1]", j)[0], 400)

    def test_reflect_route(self):
        m, _ = g.build_manifest({"object_kind": "sphere", "L": "2", "W": "2", "H": "2"})
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        c.request("POST", "/api/reflect", body=json.dumps({"manifest": m}),
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read())
        self.assertEqual(r.status, 200)
        self.assertTrue(data["representable"])
        self.assertEqual(data["objects"][0]["object_kind"], "sphere")
        self.assertEqual(data["environment"]["L"], "2.0")

    def test_plot_route_refuses_bad_requests(self):
        for q in ("", "?job=x&run=y", "?job=20261129_120000_abcd&run=../x", "?job=../../x&run=y"):
            self.assertEqual(self.req("GET", "/api/plot" + q)[0], 404, q)

    def test_sweep_plot_route_refuses_bad_requests(self):
        for q in ("", "?job=x&i=0", "?job=20261130_120000_abcd&i=0", "?job=../../x&i=0", "?job=20261130_120000_abcd&i=zzz"):
            self.assertEqual(self.req("GET", "/api/sweep_plot" + q)[0], 404, q)

    def test_oversized_body(self):
        s, _ = self.req("POST", "/api/preview", "{}", {"Content-Type": "application/json",
                                                       "Content-Length": str(gui.MAX_BODY + 1)})
        self.assertEqual(s, 413)

    def test_preview_roundtrip_and_security_headers(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        c.request("POST", "/api/preview", body=json.dumps({"form": {"object_kind": "none"}}),
                  headers={"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read())
        self.assertTrue(data["report"]["ok"])
        self.assertIn("default-src 'none'", r.getheader("Content-Security-Policy"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
