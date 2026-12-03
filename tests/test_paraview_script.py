"""Tests for paraview_script.py (the per-run ParaView script). No ParaView needed: the scripts are checked as text and
compiled as Python. Run: python3 -I tests/test_paraview_script.py"""
import ast
import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import paraview_script as ps  # noqa: E402

BASE = {"name": "r1", "units": "m", "box": {"L": 1.0, "W": 0.5, "H": 0.5}, "frequency_hz": 120,
        "air": {"density": 1.204, "bulk_modulus": 141855.0}, "mesh": {"elements_per_quarter_wavelength": 10, "edge_factor": 2.3}}
PLANE = dict(BASE, source_pa=1.0)
POINT = dict(BASE, sources=[{"type": "point", "position": [0.8, 0.15, 0.35], "pressure_at_1m_pa": 2.0, "phase_deg": 0},
                            {"type": "point", "position": [0.2, 0.4, 0.1], "pressure_at_1m_pa": 1.0, "phase_deg": 90}])
CYL = {"type": "cylinder", "axis": "z", "center": [0.5, 0.25, 0.25], "radius": 0.1, "height": 0.3, "material": "rigid"}
SPH = {"type": "sphere", "center": [0.5, 0.25, 0.25], "radius": 0.08, "material": "rigid"}
PLATE = {"type": "plate", "x0": 0.5, "thickness": 0.02, "hole_radius": 0.04, "material": "rigid",
         "holes": [[0.125, 0.125], [0.375, 0.125], [0.125, 0.375], [0.375, 0.375]]}


def cfg(run, rng=30.0):
    return ps.run_config(run, "/x/r1.cfs", rng)


def config_of(text):
    """Read the CONFIG dict back out of a generated script (as Python would)."""
    mod = ast.parse(text)
    for node in mod.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "CONFIG":
            return ast.literal_eval(node.value)
    raise AssertionError("no CONFIG")


class Config(unittest.TestCase):
    def test_plane_wave_empty_box_slices_along_the_box_and_shows_the_source_face(self):
        c = cfg(PLANE)
        self.assertEqual(c["slice_normal"], [0, 1, 0])
        self.assertEqual(c["slice_origin"], [0.5, 0.25, 0.25])
        self.assertTrue(c["source_face"])
        self.assertEqual(c["source_groups"], [])
        self.assertIsNone(c["object_region"])
        self.assertEqual(c["slice_opacity"], 1.0)

    def test_point_sources_get_red_points_and_no_source_face(self):
        c = cfg(POINT)
        self.assertEqual(c["source_groups"], ["src1", "src2"])
        self.assertFalse(c["source_face"])
        self.assertEqual(c["slice_normal"], [0, 0, 1])
        self.assertEqual(c["slice_origin"][2], 0.35)       # through source 1

    def test_slice_moves_to_the_object_when_source_1_misses_it(self):
        c = cfg(dict(POINT, object=SPH))                   # sphere spans z 0.17 to 0.33; source 1 is at 0.35
        self.assertEqual(c["slice_origin"][2], 0.25)
        c = cfg(dict(POINT, object=CYL))                   # cylinder spans z 0.1 to 0.4: source 1 cuts it
        self.assertEqual(c["slice_origin"][2], 0.35)

    def test_rigid_object_is_a_grey_surface_foam_object_is_a_volume_in_the_slice(self):
        c = cfg(dict(PLANE, object=CYL))
        self.assertEqual((c["object_region"], c["foam_region"], c["slice_regions"]), ("object", None, ["air"]))
        self.assertEqual(c["slice_normal"], [0, 0, 1])
        c = cfg(dict(PLANE, object=dict(CYL, material="foam_light")))
        self.assertEqual((c["object_region"], c["foam_region"], c["slice_regions"]), (None, "foam", ["air", "foam"]))
        c = cfg(dict(PLANE, foam_slab={"thickness": 0.2, "material": "foam_light"}))
        self.assertEqual((c["object_region"], c["foam_region"]), (None, "foam"))
        self.assertEqual(c["slice_normal"], [0, 1, 0])

    def test_plate_is_sliced_through_its_middle(self):
        c = cfg(dict(PLANE, object=PLATE))
        self.assertEqual(c["object_region"], "object")
        self.assertEqual(c["slice_origin"], [0.5, 0.25, 0.25])

    def test_odd_input_does_not_raise(self):
        run = copy.deepcopy(POINT)
        run["object"] = {"type": "cylinder"}                # missing keys
        self.assertIn("slice_origin", cfg(run))


class Text(unittest.TestCase):
    def test_every_kind_compiles_and_round_trips_its_config(self):
        for run in (PLANE, POINT, dict(POINT, object=CYL), dict(PLANE, object=PLATE), dict(POINT, object=SPH),
                    dict(PLANE, object=dict(SPH, material="foam_medium")),
                    dict(POINT, foam_slab={"thickness": 0.1, "material": "foam_light"})):
            text = ps.script_text(run, "/x/r1.cfs", 12.0)
            ast.parse(text)
            got = config_of(text)
            self.assertEqual(got, cfg(run, 12.0))
            self.assertNotIn("@@CONFIG@@", text)
            self.assertNotIn(": null", text)        # Python literals (None), not JSON

    def test_names_with_odd_characters_are_safe_in_the_text(self):
        run = dict(PLANE, name='we"ird\\name\n')
        got = config_of(ps.script_text(run, "/x/a b.cfs", 1.0))
        self.assertEqual(got["run_name"], 'we"ird\\name\n')

    def test_the_script_tells_the_user_what_to_do_and_uses_the_phase_array(self):
        text = ps.script_text(PLANE, "/x/r1.cfs", 5.0)
        for needle in ("Python Script Editor", "AnimateHarmonicModalResults = 1", '"acouPressure"', 'PlayMode = "Sequence"',
                       "--frames", "--png", "CFSReader"):
            self.assertIn(needle, text)


class Range(unittest.TestCase):
    def test_round_up_to_two_figures(self):
        self.assertEqual(ps._round_up_2sf(23.17), 24)
        self.assertEqual(ps._round_up_2sf(0.0412), 0.042)
        self.assertEqual(ps._round_up_2sf(1.0), 1.0)
        self.assertEqual(ps._round_up_2sf(999.9), 1000)

    def test_nodes_next_to_a_source_are_ignored(self):
        nodes = {i: (0.5 + 0.01 * i, 0.25, 0.25) for i in range(1, 101)}
        nodes[1000] = (0.8, 0.15, 0.35)                     # at the source
        re_p = {i: 5.0 for i in range(1, 101)}
        re_p[1000] = 1e6
        im_p = {n: 0.0 for n in re_p}
        run = dict(POINT)
        r = ps.amplitude_range(nodes, re_p, im_p, run, 0.03)
        self.assertEqual(r, 5.0)
        # without the filter the singular node would be the answer only if it were above the 98th percentile
        self.assertLess(r, 100)

    def test_uses_real_and_imaginary_parts(self):
        nodes = {i: (0.1 * i, 0.1, 0.1) for i in range(1, 51)}
        r = ps.amplitude_range(nodes, {i: 3.0 for i in nodes}, {i: 4.0 for i in nodes}, PLANE, 0.03)
        self.assertEqual(r, 5.0)

    def test_empty_or_bad_data_gives_a_usable_range(self):
        self.assertEqual(ps.amplitude_range({}, {}, {}, PLANE, 0.03), 1.0)
        self.assertEqual(ps.amplitude_range({1: (0, 0, 0)}, {1: 0.0}, {1: 0.0}, PLANE, 0.03), 1.0)


class Writing(unittest.TestCase):
    def test_writes_next_to_the_results_and_only_when_there_are_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = dict(PLANE, name="r 1", series="s1")
            self.assertIsNone(ps.write_for_run(run, tmp))                       # no results yet
            folder = Path(tmp) / "runs" / "s1" / "r_1"
            (folder / "results_hdf5").mkdir(parents=True)
            (folder / "results_hdf5" / "r_1.cfs").write_text("x")
            nodes = {i: (0.1 * i, 0.1, 0.1) for i in range(1, 11)}
            path = ps.write_for_run(run, tmp, nodes, {i: 2.0 for i in nodes}, {i: 0.0 for i in nodes}, 0.03)
            self.assertEqual(path, folder / "r_1_paraview.py")
            got = config_of(path.read_text())
            self.assertEqual(got["range_pa"], 2.0)
            self.assertEqual(got["stem"], "r_1")
            self.assertTrue(got["cfs_file"].endswith("runs/s1/r_1/results_hdf5/r_1.cfs"))

    def test_no_series_means_the_flat_folder(self):
        self.assertEqual(ps.run_folder({"name": "a"}, "/root"), Path("/root/runs/a"))
        self.assertEqual(ps.run_folder({"name": "a", "series": "s"}, "/root"), Path("/root/runs/s/a"))


if __name__ == "__main__":
    unittest.main()
