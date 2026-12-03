"""Tests for sweep_report.py (CSV and plots for a frequency sweep). No solver. Run: python3 -I tests/test_sweep_report.py"""
import csv
import sys
import tempfile
import unittest
import xml.dom.minidom
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
import sweep_report as sr  # noqa: E402


def row(group, f, re_a=1.0, im_a=0.0, series="s1", ok=True, **extra):
    r = {"run": f"{group}_{sr.format_freq(f)}Hz", "series": series, "group": group, "frequency_hz": f, "status": "solved",
         "solutionIsOkay": ok, "flags": "", "nodes": 100, "mesh_time_s": 0.1, "solve_time_s": 0.2,
         "probe_front_pa": re_a, "probe_front_imag_pa": im_a, "probe_front_empty_box_theory_pa": 9.9,
         "probe_back_pa": re_a / 2, "probe_back_imag_pa": 0.0, "probe_back_slab_model_real_pa": 7.7}
    r.update(extra)
    return r


class Helpers(unittest.TestCase):
    def test_nice_axis_maximum(self):
        for v, want in ((0.86, 1.0), (1.01, 2.0), (2.1, 2.5), (3.7, 5.0), (7.2, 10.0), (0.043, 0.05), (160, 200), (0, 1.0)):
            self.assertAlmostEqual(sr._nice_max(v), want, msg=str(v))

    def test_format_freq(self):
        self.assertEqual(sr.format_freq(150), "150")
        self.assertEqual(sr.format_freq(150.0), "150")
        self.assertEqual(sr.format_freq(1250.5), "1250p5")
        self.assertEqual(sr.format_freq(0.5), "0p5")
        self.assertEqual(sr.format_freq(2000.0000001), "2000")

    def test_probe_names_skip_reference_columns(self):
        names = sr.probe_names([row("a", 100)])
        self.assertEqual(names, ["front", "back"])

    def test_probe_names_with_underscores(self):
        r = {"probe_in_foam_pa": 1, "probe_in_foam_imag_pa": 0, "probe_in_foam_empty_box_theory_pa": 2,
             "probe_in_foam_slab_model_imag_pa": 3, "probe_model_pa": 5}
        self.assertEqual(sr.probe_names([r]), ["in_foam", "model"])

    def test_probes_with_no_values_are_not_columns(self):
        # rows read back from summary.csv carry every column, empty where a run has no such probe
        r1 = {"probe_a_pa": "1.5", "probe_a_imag_pa": "0", "probe_zzz_pa": "", "probe_zzz_imag_pa": ""}
        r2 = {"probe_a_pa": "2", "probe_zzz_pa": None, "probe_b_pa": ""}
        self.assertEqual(sr.probe_names([r1, r2]), ["a"])

    def test_group_rows_sorts_by_frequency_and_ignores_rows_without_a_group(self):
        rows = [row("a", 300), row("a", 100), row("b", 200), {"run": "x", "series": "s1", "frequency_hz": 1}]
        g = sr.group_rows(rows)
        self.assertEqual(sorted(g), [("s1", "a"), ("s1", "b")])
        self.assertEqual([r["frequency_hz"] for r in g[("s1", "a")]], [100, 300])

    def test_amplitude_is_the_modulus(self):
        self.assertAlmostEqual(sr.amplitude(row("a", 1, 3.0, 4.0), "front"), 5.0)
        self.assertIsNone(sr.amplitude({"run": "x"}, "front"))
        self.assertAlmostEqual(sr.amplitude({"probe_p_pa": "3", "probe_p_imag_pa": "4"}, "p"), 5.0)   # from a CSV: strings


def absorbing(row_, alpha, exact=None, note=""):
    row_["absorption_coefficient"] = alpha
    if exact is not None:
        row_["absorption_exact"] = exact
        row_["absorption_error"] = round(alpha - exact, 5)
    if note:
        row_["absorption_note"] = note
    return row_


class Absorption(unittest.TestCase):
    def rows(self):
        return ([absorbing(row("a", f), f / 2000.0, f / 2000.0 + 0.001) for f in (100, 200, 300)]
                + [absorbing(row("b", f), 0.9 - f / 4000.0, None) for f in (100, 200, 300)])

    def test_columns_in_the_csvs_only_when_absorption_was_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            sr.write_all(self.rows(), tmp)
            folder = Path(tmp) / "runs" / "s1"
            data = list(csv.DictReader((folder / "a_sweep.csv").open()))
            self.assertEqual(data[1]["absorption_coefficient"], "0.1")
            self.assertEqual(data[1]["absorption_exact"], "0.101")
            self.assertIn("absorption_error", data[0])
            combined = list(csv.DictReader((folder / "all_objects_sweep.csv").open()))
            self.assertEqual([d["absorption_coefficient"] for d in combined][:2], ["0.05", "0.1"])
        with tempfile.TemporaryDirectory() as tmp:
            sr.write_all([row("a", 100), row("a", 200)], tmp)
            self.assertNotIn("absorption_coefficient", (Path(tmp) / "runs" / "s1" / "a_sweep.csv").read_text())
            self.assertFalse(list((Path(tmp) / "runs" / "s1").glob("*absorption*")))

    def test_absorption_plots_with_the_exact_value_dashed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(self.rows(), tmp)
            folder = Path(tmp) / "runs" / "s1"
            a_svg = (folder / "a_absorption.svg").read_text()
            xml.dom.minidom.parseString(a_svg)
            self.assertIn("stroke-dasharray", a_svg)               # object a has an exact value
            self.assertIn("absorption coefficient", a_svg)
            b_svg = (folder / "b_absorption.svg").read_text()
            xml.dom.minidom.parseString(b_svg)
            self.assertNotIn("stroke-dasharray", b_svg)               # object b has no exact value
            item = [w for w in out if w.get("group") == "a"][0]
            self.assertEqual(Path(item["absorption_plot"]).name, "a_absorption.svg")

    def test_absorption_side_by_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(self.rows(), tmp)
            folder = Path(tmp) / "runs" / "s1"
            data = list(csv.DictReader((folder / "compare_absorption.csv").open()))
            self.assertEqual(list(data[0]), ["frequency_hz", "a_absorption", "b_absorption"])
            self.assertEqual(data[0]["b_absorption"], "0.875")
            xml.dom.minidom.parseString((folder / "compare_absorption.svg").read_text())
            self.assertTrue(any(w.get("compare") == "absorption" for w in out))

    def test_the_absorption_axis_is_zero_to_one(self):
        svg = sr.render_svg([("p", [(1.0, 0.2), (2.0, 0.4)])], "t", y_max=1.0)
        self.assertIn(">1<", svg)
        self.assertIn(">0<", svg)

    def test_a_run_without_a_value_leaves_a_gap_not_a_failure(self):
        rows = self.rows()
        rows[1].pop("absorption_coefficient")
        rows[1]["absorption_note"] = "not computed: above the cut-on"
        with tempfile.TemporaryDirectory() as tmp:
            sr.write_all(rows, tmp)
            data = list(csv.DictReader((Path(tmp) / "runs" / "s1" / "a_sweep.csv").open()))
            self.assertEqual(data[1]["absorption_coefficient"], "")
            self.assertIn("cut-on", data[1]["absorption_note"])
            xml.dom.minidom.parseString((Path(tmp) / "runs" / "s1" / "a_absorption.svg").read_text())


class Files(unittest.TestCase):
    def test_write_all_writes_csv_plot_and_comparison(self):
        rows = [row("a", f, re_a=f / 100) for f in (100, 200, 300)] + [row("b", f, re_a=2) for f in (100, 200, 300)]
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(rows, tmp)
            folder = Path(tmp) / "runs" / "s1"
            for name in ("a_sweep.csv", "a_sweep.svg", "b_sweep.csv", "b_sweep.svg", "compare_front.svg", "compare_back.svg",
                         "all_objects_sweep.csv", "compare_front.csv", "compare_back.csv"):
                self.assertTrue((folder / name).exists(), name)
                if name.endswith(".svg"):
                    xml.dom.minidom.parseString((folder / name).read_text())          # valid SVG/XML
            self.assertEqual(len(out), 2 + 1 + 2)           # two objects, the combined CSV, two probes
            data = list(csv.DictReader((folder / "a_sweep.csv").open()))
            self.assertEqual([d["frequency_hz"] for d in data], ["100", "200", "300"])
            self.assertEqual(data[0]["front_abs_pa"], "1.0")
            self.assertEqual(data[2]["front_abs_pa"], "3.0")
            self.assertIn("back_real_pa", data[0])
            self.assertNotIn("front_empty_box_theory_pa", data[0])

    def test_combined_csv_has_every_object_in_one_file(self):
        rows = ([row("a", f, re_a=f / 100) for f in (300, 100, 200)] + [row("b", f, re_a=2) for f in (100, 200)]
                + [{"run": "b_300Hz", "series": "s1", "group": "b", "frequency_hz": 300, "status": "FAILED at solve"}])
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(rows, tmp)
            data = list(csv.DictReader((Path(tmp) / "runs" / "s1" / "all_objects_sweep.csv").open()))
            self.assertEqual([(d["object"], d["frequency_hz"]) for d in data],
                             [("a", "100"), ("a", "200"), ("a", "300"), ("b", "100"), ("b", "200"), ("b", "300")])
            self.assertEqual(data[0]["front_abs_pa"], "1.0")
            self.assertEqual(data[5]["status"], "FAILED at solve")
            self.assertEqual(data[5]["front_abs_pa"], "")
            comb = [w for w in out if "combined_csv" in w][0]
            self.assertEqual((comb["runs"], comb["objects"]), (6, 2))

    def test_side_by_side_csv_has_a_column_per_object_and_blanks_for_missing_frequencies(self):
        rows = [row("a", f, re_a=f / 100) for f in (100, 200, 300)] + [row("b", f, re_a=2) for f in (100, 300)]
        with tempfile.TemporaryDirectory() as tmp:
            sr.write_all(rows, tmp)
            data = list(csv.DictReader((Path(tmp) / "runs" / "s1" / "compare_front.csv").open()))
            self.assertEqual(list(data[0]), ["frequency_hz", "a_abs_pa", "b_abs_pa"])
            self.assertEqual([d["frequency_hz"] for d in data], ["100.0", "200.0", "300.0"])
            self.assertEqual([d["a_abs_pa"] for d in data], ["1.0", "2.0", "3.0"])
            self.assertEqual([d["b_abs_pa"] for d in data], ["2.0", "", "2.0"])

    def test_more_probes_than_plots_still_get_a_side_by_side_csv(self):
        extra = {f"probe_p{i}_pa": 1.0 for i in range(6)}
        rows = [row("a", f, **extra) for f in (100, 200)] + [row("b", f, **extra) for f in (100, 200)]
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(rows, tmp)
            compares = [w for w in out if "compare" in w]
            self.assertEqual(len(compares), 8)                          # front, back and p0..p5
            self.assertEqual(sum(1 for w in compares if "plot" in w), sr.MAX_COMPARE_PLOTS)
            self.assertTrue(all(Path(w["csv"]).exists() for w in compares))

    def test_no_series_goes_in_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sr.write_all([row("a", 100, series=""), row("a", 200, series="")], tmp)
            self.assertTrue((Path(tmp) / "runs" / "a_sweep.csv").exists())

    def test_one_object_has_no_comparison_plot(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all([row("a", 100), row("a", 200)], tmp)
            self.assertEqual(len(out), 1)
            self.assertFalse(list((Path(tmp) / "runs" / "s1").glob("compare_*")))
            self.assertFalse((Path(tmp) / "runs" / "s1" / "all_objects_sweep.csv").exists())

    def test_failed_runs_stay_in_the_csv_without_probe_values(self):
        rows = [row("a", 100), {"run": "a_200Hz", "series": "s1", "group": "a", "frequency_hz": 200, "status": "FAILED at solve"},
                row("a", 300)]
        with tempfile.TemporaryDirectory() as tmp:
            out = sr.write_all(rows, tmp)
            data = list(csv.DictReader(Path(out[0]["csv"]).open()))
            self.assertEqual(len(data), 3)
            self.assertEqual(data[1]["front_abs_pa"], "")
            self.assertEqual(out[0]["ok"], 2)
            xml.dom.minidom.parseString(Path(out[0]["plot"]).read_text())

    def test_nothing_to_plot_and_single_point_still_give_valid_svg(self):
        xml.dom.minidom.parseString(sr.render_svg([], "t"))
        xml.dom.minidom.parseString(sr.render_svg([("p", [(100.0, 2.0)])], "t"))
        xml.dom.minidom.parseString(sr.render_svg([("p", [(None, None), (100.0, 0.0)])], "t"))

    def test_text_in_labels_is_escaped(self):
        svg = sr.render_svg([("<script>x</script>", [(1.0, 1.0), (2.0, 2.0)])], 'a & "b" <i>')
        xml.dom.minidom.parseString(svg)
        self.assertNotIn("<script>", svg)


if __name__ == "__main__":
    unittest.main()
