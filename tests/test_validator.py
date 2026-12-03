"""Tests for validate_manifest.py. Standard library only.

Run from Project_Ampwave:   python3 -I -m unittest discover -s tests -v
Each case starts from a known-good run, changes one thing, and checks the codes the validator reports.
"""
import copy, json, sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import validate_manifest as vm  # noqa: E402

LIB = vm.load_library()
GOOD = {
    "name": "t_empty", "units": "m", "box": {"L": 1.0, "W": 0.5, "H": 0.5}, "frequency_hz": 150, "source_pa": 1.0,
    "air": {"density": 1.204, "bulk_modulus": 0.141855e6},
    "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3},
    "probes": {"behind": [0.2, 0.25, 0.25]},
}
CYL = {"type": "cylinder", "axis": "z", "center": [0.5, 0.25, 0.25], "radius": 0.1, "height": 0.3, "material": "rigid"}
SPH = {"type": "sphere", "center": [0.5, 0.25, 0.25], "radius": 0.1, "material": "rigid"}
PLATE = {"type": "plate", "x0": 0.5, "thickness": 0.02, "hole_radius": 0.04, "material": "rigid",
         "holes": [[0.125, 0.125], [0.375, 0.125], [0.125, 0.375], [0.375, 0.375]]}


def run_with(**changes):
    r = copy.deepcopy(GOOD)
    for k, v in changes.items():
        if v is None:
            r.pop(k, None)
        else:
            r[k] = v
    return r


def codes(run, level=None):
    rep = vm.validate_run(run, LIB)
    return {i["code"] for i in rep.issues if level is None or i["level"] == level}


class Valid(unittest.TestCase):
    def test_good_run_has_no_errors(self):
        self.assertEqual(codes(GOOD, "error"), set())

    def test_good_objects_have_no_errors(self):
        for o in (CYL, SPH, PLATE):
            self.assertEqual(codes(run_with(object=o), "error"), set(), o["type"])

    def test_good_foam_has_no_errors(self):
        self.assertEqual(codes(run_with(object={**CYL, "material": "foam_light"}), "error"), set())
        self.assertEqual(codes(run_with(foam_slab={"thickness": 0.1, "material": "foam_light"}), "error"), set())

    def test_every_existing_manifest_has_no_errors(self):
        for p in sorted((HERE / "manifests").glob("manifest_*.json")):
            reports, top = vm.validate_manifest(json.loads(p.read_text()), LIB)
            self.assertEqual(top, [], p.name)
            for rep in reports:
                self.assertEqual([i["code"] for i in rep.errors], [], f"{p.name}: {rep.run}")


class Errors(unittest.TestCase):
    def assertErr(self, run, code):
        self.assertIn(code, codes(run, "error"))

    def test_typo_in_key(self):
        r = run_with(object={**CYL, "radus": 0.1})
        r["object"].pop("radius")
        c = codes(r, "error")
        self.assertIn("UNKNOWN_KEY", c)
        self.assertIn("MISSING_KEY", c)
        rep = vm.validate_run(r, LIB)
        self.assertTrue(any('did you mean "radius"' in i["message"] for i in rep.issues))

    def test_missing_required_keys(self):
        for k in vm.REQUIRED_RUN_KEYS:
            self.assertErr(run_with(**{k: None}), "MISSING_KEY")

    def test_units_not_metres(self):
        self.assertErr(run_with(units="mm"), "UNITS")

    def test_numbers(self):
        self.assertErr(run_with(frequency_hz="150"), "NOT_A_NUMBER")
        self.assertErr(run_with(frequency_hz=True), "NOT_A_NUMBER")
        self.assertErr(run_with(frequency_hz=-5), "OUT_OF_RANGE")
        self.assertErr(run_with(frequency_hz=0), "OUT_OF_RANGE")
        self.assertErr(run_with(frequency_hz=float("nan")), "NOT_FINITE")
        self.assertErr(run_with(source_pa=0), "OUT_OF_RANGE")
        self.assertErr(run_with(box={"L": 1.0, "W": -0.5, "H": 0.5}), "OUT_OF_RANGE")

    def test_mesh_too_coarse(self):
        self.assertErr(run_with(mesh={"elements_per_quarter_wavelength": 2, "edge_factor": 2.3}), "MESH_TOO_COARSE")

    def test_object_outside_box(self):
        self.assertErr(run_with(object={**CYL, "radius": 10}), "OBJECT_OUTSIDE_BOX")
        self.assertErr(run_with(object={**SPH, "center": [0.95, 0.25, 0.25]}), "OBJECT_OUTSIDE_BOX")

    def test_millimetres_typed_as_metres(self):
        # a 100 mm radius typed as 100 is 100 m
        self.assertErr(run_with(object={**SPH, "radius": 100}), "OBJECT_OUTSIDE_BOX")

    def test_object_type_and_axis(self):
        self.assertErr(run_with(object={**CYL, "type": "cube"}), "UNKNOWN_OBJECT_TYPE")
        self.assertErr(run_with(object={**CYL, "axis": "x"}), "AXIS_UNSUPPORTED")

    def test_plate_problems(self):
        self.assertErr(run_with(object={**PLATE, "holes": [[0.125, 0.125], [0.13, 0.125]]}), "HOLES_OVERLAP")
        self.assertErr(run_with(object={**PLATE, "holes": [[0.01, 0.125]]}), "HOLE_OUTSIDE_PLATE")
        self.assertErr(run_with(object={**PLATE, "x0": 0.005}), "PLATE_OUTSIDE_BOX")
        self.assertErr(run_with(object={**PLATE, "holes": []}), "BAD_HOLES")
        self.assertErr(run_with(object={**PLATE, "holes": [[0.125]]}), "BAD_VECTOR")

    def test_materials(self):
        self.assertErr(run_with(object={**CYL, "material": "foam_ligth"}), "UNKNOWN_MATERIAL")
        self.assertErr(run_with(object={**PLATE, "material": "foam_light"}), "FOAM_NOT_SUPPORTED")
        self.assertErr(run_with(foam_slab={"thickness": 0.1, "material": "rigid"}), "SLAB_NOT_FOAM")

    def test_slab(self):
        self.assertErr(run_with(foam_slab={"thickness": 1.5, "material": "foam_light"}), "SLAB_TOO_THICK")
        self.assertErr(run_with(foam_slab={"thickness": 0.1, "material": "foam_light"}, object=CYL), "OBJECT_AND_SLAB")

    def test_probes(self):
        self.assertErr(run_with(probes={"p": [2.0, 0.25, 0.25]}), "PROBE_OUTSIDE_BOX")
        self.assertErr(run_with(probes={"p": [0.5, 0.25, 0.25]}, object=SPH), "PROBE_INSIDE_OBJECT")
        self.assertErr(run_with(probes={"p": [0.5, 0.25, 0.25]}, object=CYL), "PROBE_INSIDE_OBJECT")
        self.assertErr(run_with(probes={"p": [0.5, 0.01, 0.01]}, object=PLATE), "PROBE_INSIDE_OBJECT")
        self.assertErr(run_with(probes={"bad name": [0.1, 0.1, 0.1]}), "BAD_PROBE_NAME")
        self.assertErr(run_with(probes={"p": [0.1, 0.1]}), "BAD_VECTOR")

    def test_probe_in_plate_hole_is_allowed(self):
        self.assertNotIn("PROBE_INSIDE_OBJECT", codes(run_with(probes={"p": [0.5, 0.125, 0.125]}, object=PLATE)))

    def test_probe_inside_foam_is_allowed(self):
        self.assertNotIn("PROBE_INSIDE_OBJECT",
                         codes(run_with(probes={"p": [0.5, 0.25, 0.25]}, object={**SPH, "material": "foam_light"})))

    def test_too_large(self):
        big = run_with(mesh={"elements_per_quarter_wavelength": 40, "edge_factor": 2.3})
        self.assertErr(big, "TOO_LARGE")
        big["allow_large"] = True
        self.assertNotIn("TOO_LARGE", codes(big, "error"))

    def test_duplicate_names(self):
        reports, top = vm.validate_manifest({"runs": [GOOD, GOOD]}, LIB)
        self.assertIn("DUPLICATE_NAME", {i["code"] for i in reports[1].errors})

    def test_manifest_structure(self):
        self.assertEqual(vm.validate_manifest({}, LIB)[1][0]["code"], "NO_RUNS")
        self.assertEqual(vm.validate_manifest({"runs": []}, LIB)[1][0]["code"], "NO_RUNS")
        self.assertEqual(vm.validate_manifest({"runs": [GOOD], "extra": 1}, LIB)[1][0]["code"], "UNKNOWN_KEY")
        self.assertIn("RUN_NOT_OBJECT", {i["code"] for i in vm.validate_run(5, LIB).errors})


class Warnings(unittest.TestCase):
    def assertWarn(self, run, code):
        self.assertIn(code, codes(run, "warning"))

    def test_near_resonance(self):
        self.assertWarn(run_with(frequency_hz=86.0), "NEAR_RESONANCE")
        self.assertNotIn("NEAR_RESONANCE", codes(GOOD, "warning"))

    def test_above_cuton(self):
        self.assertWarn(run_with(frequency_hz=400), "ABOVE_CUTON")

    def test_name_sanitized(self):
        self.assertWarn(run_with(name="my run/1"), "NAME_SANITIZED")

    def test_box_size_unusual(self):
        self.assertWarn(run_with(box={"L": 1000.0, "W": 500.0, "H": 500.0}), "BOX_SIZE_UNUSUAL")

    def test_air_unusual(self):
        self.assertWarn(run_with(air={"density": 1204, "bulk_modulus": 0.141855e6}), "AIR_UNUSUAL")

    def test_mesh_rule(self):
        self.assertWarn(run_with(mesh={"elements_per_quarter_wavelength": 6, "edge_factor": 2.3}), "BELOW_TEAM_RULE")
        self.assertWarn(run_with(mesh={"elements_per_quarter_wavelength": 10, "edge_factor": 1.5}), "EDGE_FACTOR_CHANGED")

    def test_foam_warnings(self):
        r = run_with(object={**CYL, "material": "foam_light"})
        self.assertWarn(r, "FOAM_ILLUSTRATIVE")
        # foam_light has sigma = 6000, so X = 1.204 f / 6000: 40 Hz gives 0.008 (below 0.01), 5200 Hz gives 1.04
        for f in (40, 5200):
            self.assertWarn(run_with(object={**CYL, "material": "foam_light"}, frequency_hz=f,
                                     mesh={"elements_per_quarter_wavelength": 4, "edge_factor": 2.3}),
                            "DELANY_BAZLEY_OUT_OF_RANGE")
        self.assertNotIn("DELANY_BAZLEY_OUT_OF_RANGE", codes(r, "warning"))
        # foam_dense (sigma 30,000) is out of range at 150 Hz: X = 0.006
        dense = run_with(object={**CYL, "material": "foam_dense"})
        self.assertEqual(codes(dense, "error"), set())
        self.assertIn("DELANY_BAZLEY_OUT_OF_RANGE", codes(dense, "warning"))

    def test_unresolved_and_wall(self):
        self.assertWarn(run_with(object={**SPH, "radius": 0.02}), "FEATURE_UNRESOLVED")
        self.assertWarn(run_with(object={**SPH, "center": [0.12, 0.25, 0.25]}), "OBJECT_NEAR_WALL")

    def test_plate_warnings(self):
        self.assertWarn(run_with(object=PLATE), "RESONANCE_CHECK_EMPTY_BOX")
        wide = {**PLATE, "hole_radius": 0.12}
        self.assertWarn(run_with(object=wide), "PLATE_MOSTLY_OPEN")

    def test_large_run(self):
        self.assertWarn(run_with(mesh={"elements_per_quarter_wavelength": 20, "edge_factor": 2.3}), "LARGE_RUN")

    def test_diagnostic_flag(self):
        self.assertWarn(run_with(material_conjugate_diagnostic=True), "DIAGNOSTIC_ON")


class PointSources(unittest.TestCase):
    """"sources": point sources in the air, instead of "source_pa" (plane wave on the end face)."""
    SRC = {"type": "point", "position": [0.8, 0.15, 0.35], "pressure_at_1m_pa": 1.0, "phase_deg": 0}

    def run_src(self, sources=None, **changes):
        r = run_with(source_pa=None, sources=[copy.deepcopy(self.SRC)] if sources is None else sources, **changes)
        return r

    def issues(self, run, level=None):
        rep = vm.validate_run(run, LIB)
        return {i["code"] for i in rep.issues if level is None or i["level"] == level}

    def test_valid_point_source(self):
        self.assertEqual(self.issues(self.run_src(), "error"), set())

    def test_a_source_is_required_and_the_two_kinds_do_not_mix(self):
        self.assertIn("MISSING_KEY", self.issues(run_with(source_pa=None), "error"))
        both = run_with(sources=[copy.deepcopy(self.SRC)])      # GOOD still has source_pa
        self.assertIn("BOTH_SOURCES", self.issues(both, "error"))

    def test_plane_wave_runs_are_unchanged(self):
        self.assertEqual(self.issues(GOOD, "error"), set())

    def test_bad_source_shapes(self):
        for bad, code in (([], "BAD_SOURCES"), ("x", "BAD_SOURCES"), ([5], "BAD_TYPE"),
                          ([dict(self.SRC, type="line")], "SOURCE_TYPE"),
                          ([{"type": "point", "pressure_at_1m_pa": 1}], "MISSING_KEY"),
                          ([{"type": "point", "position": [0.5, 0.2, 0.2]}], "MISSING_KEY"),
                          ([dict(self.SRC, pressure_at_1m_pa=0)], "OUT_OF_RANGE"),
                          ([dict(self.SRC, pressure_at_1m_pa="a")], "BAD_TYPE"),
                          ([dict(self.SRC, phase_deg="x")], "BAD_TYPE"),
                          ([dict(self.SRC, position=[1, 2])], "BAD_VECTOR"),
                          ([dict(self.SRC, colour="red")], "UNKNOWN_KEY")):
            codes = self.issues(self.run_src(bad), "error")
            self.assertTrue(codes, (bad, codes))

    def test_source_must_be_inside_the_box(self):
        for pos in ([-0.1, 0.2, 0.2], [1.2, 0.2, 0.2], [0.5, 0.2, 0.6], [1.0, 0.2, 0.2], [0.0, 0.2, 0.2]):
            self.assertIn("SOURCE_OUTSIDE_BOX", self.issues(self.run_src([dict(self.SRC, position=pos)]), "error"), pos)

    def test_source_near_a_wall_is_a_warning(self):
        codes = self.issues(self.run_src([dict(self.SRC, position=[0.8, 0.01, 0.2])]))
        self.assertIn("SOURCE_NEAR_WALL", codes)
        self.assertNotIn("SOURCE_NEAR_WALL", self.issues(self.run_src(), None))

    def test_source_inside_an_object(self):
        inside = [dict(self.SRC, position=[0.5, 0.25, 0.25])]
        self.assertIn("SOURCE_INSIDE_OBJECT", self.issues(self.run_src(inside, object=CYL), "error"))
        self.assertIn("SOURCE_INSIDE_OBJECT", self.issues(self.run_src(inside, object=SPH), "error"))
        foam = dict(CYL, material="foam_light")
        self.assertIn("SOURCE_INSIDE_FOAM", self.issues(self.run_src(inside, object=foam), "error"))
        outside = self.run_src(object=CYL)
        self.assertNotIn("SOURCE_INSIDE_OBJECT", self.issues(outside, "error"))

    def test_source_inside_the_foam_layer(self):
        slab = {"thickness": 0.3, "material": "foam_light"}
        near_wall = [dict(self.SRC, position=[0.1, 0.25, 0.25])]
        self.assertIn("SOURCE_INSIDE_FOAM", self.issues(self.run_src(near_wall, foam_slab=slab), "error"))
        self.assertNotIn("SOURCE_INSIDE_FOAM", self.issues(self.run_src(foam_slab=slab), "error"))

    def test_sources_on_the_same_point_and_too_many(self):
        self.assertIn("SOURCES_COINCIDE", self.issues(self.run_src([self.SRC, dict(self.SRC)]), "error"))
        many = [dict(self.SRC, position=[0.1 + 0.05 * i, 0.15, 0.35]) for i in range(vm.MAX_SOURCES + 1)]
        self.assertIn("TOO_MANY_SOURCES", self.issues(self.run_src(many), "error"))

    def test_probe_near_a_source_is_a_warning(self):
        near = self.run_src(probes={"p": [0.8, 0.15, 0.36]})
        self.assertIn("PROBE_NEAR_SOURCE", self.issues(near, "warning"))
        far = self.run_src(probes={"p": [0.2, 0.4, 0.1]})
        self.assertNotIn("PROBE_NEAR_SOURCE", self.issues(far))

    def test_resonance_uses_the_box_modes_not_the_end_to_end_ones(self):
        c = (0.141855e6 / 1.204) ** 0.5
        mode_110 = c / 2 * ((1 / 1.0) ** 2 + (1 / 0.5) ** 2) ** 0.5      # a sideways mode the plane-wave list lacks
        self.assertIn("NEAR_RESONANCE", self.issues(self.run_src(frequency_hz=round(mode_110, 1)), "warning"))
        self.assertNotIn("NEAR_RESONANCE", self.issues(run_with(frequency_hz=round(mode_110, 1)), "warning"))

    def test_no_plane_wave_cuton_warning_for_point_sources(self):
        high = self.run_src(frequency_hz=400)
        self.assertNotIn("ABOVE_CUTON", self.issues(high))
        self.assertIn("ABOVE_CUTON", self.issues(run_with(frequency_hz=400)))


class Series(unittest.TestCase):
    """Optional "series": results go in runs/<series>/<name>/."""

    def codes(self, run, root=HERE):
        rep = vm.validate_run(run, LIB, set(), root)
        return {i["code"] for i in rep.issues if i["level"] != "info"}

    def test_valid_series(self):
        self.assertNotIn("BAD_SERIES", self.codes(run_with(series="Set_A-1.v2")))

    def test_bad_series_names(self):
        for bad in ("", "../x", "a/b", ".hidden", "-x", "x" * 65, "has space", 5, ["a"]):
            self.assertIn("BAD_SERIES", self.codes(run_with(series=bad)), repr(bad))

    def test_series_cannot_be_a_single_run_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "runs" / "old_run" / "results_hdf5").mkdir(parents=True)
            self.assertIn("SERIES_IS_RUN_FOLDER", self.codes(run_with(series="old_run"), tmp))
            (Path(tmp) / "runs" / "a_series" / "r1").mkdir(parents=True)     # an existing series is fine
            self.assertNotIn("SERIES_IS_RUN_FOLDER", self.codes(run_with(series="a_series"), tmp))

    def test_folder_exists_warning_looks_inside_the_series(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "runs" / "t_empty").mkdir(parents=True)             # same name, but not in the series
            self.assertIn("RUN_FOLDER_EXISTS", self.codes(run_with(), tmp))
            self.assertNotIn("RUN_FOLDER_EXISTS", self.codes(run_with(series="s1"), tmp))
            (Path(tmp) / "runs" / "s1" / "t_empty").mkdir(parents=True)
            self.assertIn("RUN_FOLDER_EXISTS", self.codes(run_with(series="s1"), tmp))

    def test_names_that_are_dots_are_rejected(self):
        for n in ("..", "."):
            self.assertIn("BAD_NAME", self.codes(run_with(name=n)), n)


class Absorption(unittest.TestCase):
    """"absorption": the absorption coefficient of a foam layer (two-microphone method)."""
    SLAB = {"thickness": 0.1, "material": "foam_light"}

    def tube(self, **changes):
        base = dict(box={"L": 0.3, "W": 0.035, "H": 0.035}, foam_slab=dict(self.SLAB), absorption={"method": "two_microphone"},
                    frequency_hz=500, probes=None)
        base.update(changes)
        return run_with(**base)

    def issue_codes(self, run, level=None):
        return {c for c in codes(run, level) if c.startswith("ABSORPTION") or c in ("BAD_TYPE", "UNKNOWN_KEY", "OUT_OF_RANGE")}

    def test_valid_setup(self):
        self.assertEqual(codes(self.tube(), "error"), set())
        self.assertEqual(self.issue_codes(self.tube()), set())

    def test_needs_a_foam_layer_and_the_plane_wave_source(self):
        no_layer = self.tube(foam_slab=None, object={"type": "sphere", "center": [0.15, 0.0175, 0.0175], "radius": 0.005,
                                                      "material": "rigid"})
        self.assertIn("ABSORPTION_NEEDS_FOAM_LAYER", codes(no_layer, "error"))
        points = self.tube(source_pa=None, sources=[{"type": "point", "position": [0.2, 0.01, 0.01], "pressure_at_1m_pa": 1}])
        self.assertIn("ABSORPTION_NEEDS_PLANE_WAVE", codes(points, "error"))

    def test_bad_settings(self):
        self.assertIn("ABSORPTION_METHOD", codes(self.tube(absorption={"method": "other"}), "error"))
        self.assertIn("BAD_TYPE", codes(self.tube(absorption=True), "error"))
        self.assertIn("UNKNOWN_KEY", codes(self.tube(absorption={"colour": 1}), "error"))
        self.assertTrue(codes(self.tube(absorption={"near": "x"}), "error"))
        self.assertTrue(codes(self.tube(absorption={"spacing": -1}), "error"))

    def test_the_two_points_must_fit_in_the_air_in_front_of_the_layer(self):
        self.assertIn("ABSORPTION_NO_ROOM", codes(self.tube(absorption={"near": 0.5}), "error"))
        self.assertIn("ABSORPTION_NO_ROOM", codes(self.tube(absorption={"near": 0.05, "spacing": 0.5}), "error"))

    def test_above_the_cuton_nothing_will_be_computed(self):
        self.assertIn("ABSORPTION_ABOVE_CUTON", codes(self.tube(frequency_hz=6000), "warning"))
        self.assertNotIn("ABSORPTION_ABOVE_CUTON", codes(self.tube(frequency_hz=500), "warning"))

    def test_accuracy_warnings(self):
        self.assertIn("ABSORPTION_LOW_ACCURACY", codes(self.tube(frequency_hz=80), "warning"))
        self.assertIn("ABSORPTION_POINTS_NEAR", codes(self.tube(absorption={"spacing": 0.0001}), "warning"))
        self.assertIn("ABSORPTION_SPACING_TOO_LARGE", codes(self.tube(frequency_hz=2000, absorption={"near": 0.02, "spacing": 0.09}),
                                                            "warning"))
        self.assertNotIn("ABSORPTION_LOW_ACCURACY", codes(self.tube(frequency_hz=1000), "warning"))


class Group(unittest.TestCase):
    """Optional "group": the runs of one object across a frequency sweep."""

    def test_valid_group(self):
        self.assertNotIn("BAD_GROUP", codes(run_with(group="foam_light_d0.1"), "error"))

    def test_bad_groups(self):
        for bad in ("", "../x", "a/b", ".hid", "-x", "x" * 65, "has space", 5, ["a"]):
            self.assertIn("BAD_GROUP", codes(run_with(group=bad), "error"), repr(bad))


class Estimate(unittest.TestCase):
    def test_estimate_close_for_empty_box(self):
        rep = vm.validate_run(GOOD, LIB)
        self.assertAlmostEqual(rep.estimate["tets"] / 80078, 1.0, delta=0.05)   # actual run: 80,078 tets


if __name__ == "__main__":
    unittest.main()
