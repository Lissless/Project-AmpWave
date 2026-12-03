// Runs gui/app.js against a minimal fake page (not a real browser) and checks the environment/objects form logic:
// object cards, following the manifest, locking, the report display and job progress text.
// Run: node tests/js_form_test.js
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const root = process.argv[2] || path.resolve(__dirname, "..");
const html = fs.readFileSync(root + "/gui/index.html", "utf8");
const js = fs.readFileSync(root + "/gui/app.js", "utf8");

function mk(tag, props = {}) {
  const e = { tag, tagName: tag.toUpperCase(), children: [], value: "", checked: false, disabled: false, hidden: false,
    className: "", textContent: "", options: [], type: "text", dataset: {}, ls: {}, attrs: {} };
  e.setAttribute = (k, v) => { e.attrs[k] = String(v); };
  e.append = (...k) => { for (const c of k) { e.children.push(c); if (c && c.tag === "option") e.options.push(c); } };
  e.replaceChildren = (...k) => { e.children = []; e.options = []; e.append(...k); };
  e.addEventListener = (t, f) => { (e.ls[t] = e.ls[t] || []).push(f); };
  Object.assign(e, props);
  return e;
}
const fire = (e, t) => (e.ls[t] || []).forEach(f => f({}));
const byId = {}, byKey = {};
for (const m of html.matchAll(/<(input|select|textarea|button|div|ul|p|label|details|span)\b([^>]*)>/g)) {
  const id = (m[2].match(/\bid="([\w-]+)"/) || [])[1];
  const key = (m[2].match(/data-key="(\w+)"/) || [])[1];
  const type = (m[2].match(/type="(\w+)"/) || [])[1] || "text";
  const e = mk(m[1], { type });
  if (id) byId[id] = e;
  if (key) { e.dataset = { key }; byKey[key] = e; }
}
byId["overwrite-wrap"].hidden = true;
const doc = {
  querySelector(sel) {
    let m;
    if ((m = sel.match(/^#([\w-]+)$/))) return byId[m[1]] || (byId[m[1]] = mk("div"));
    if ((m = sel.match(/^\[data-key="(\w+)"\]$/))) return byKey[m[1]] || null;
    if (sel === "#mesh-list tbody") return byId["mesh-tbody"] || (byId["mesh-tbody"] = mk("tbody"));
    return mk("div");
  },
  querySelectorAll(sel) { return sel === "[data-key]" ? Object.values(byKey) : []; },
  createElement: (t) => mk(t),
};
const OPTIONS = {
  materials: [{ id: "rigid", label: "Rigid", kind: "rigid" }, { id: "foam_light", label: "L", kind: "delany_bazley" },
    { id: "foam_dense", label: "D", kind: "delany_bazley" }],
  object_kinds: [{ id: "none", label: "Empty box (no object)" }, { id: "cylinder", label: "Cylinder (vertical)" },
    { id: "sphere", label: "Sphere" }, { id: "plate", label: "Plate" }, { id: "foam_slab", label: "Foam layer (slab)" }],
  limits: { max_runs: 4, max_sources: 3 },
  default_environment: { source_mode: "plane", sources: [{ x: "0.8", y: "0.15", z: "0.35", pressure_at_1m_pa: "1.0", phase_deg: "0" }], series: "", L: "1.0", W: "0.5", H: "0.5", frequency_hz: "150", source_pa: "1.0", probes: "" },
  default_object: { name: "", object_kind: "cylinder", material: "rigid", center_object: "yes", absorption: "yes", cx: "0.5", cy: "0.25",
    cz: "0.25", radius: "0.1", height: "0.3", x0: "0.5", thickness: "0.02", hole_radius: "0.04", holes_nx: "2",
    holes_ny: "2", slab_thickness: "0.1" },
};
const ctx = vm.createContext({ document: doc, console, setTimeout, clearTimeout, confirm: () => true, window: {},
  fetch: (url) => Promise.resolve({ json: async () => (String(url).includes("/api/options") ? OPTIONS
    : { manifest: { runs: [] }, form_errors: [], report: { ok: false, warnings: 0, top: [], runs: [] }, rows: [] }) }) });
vm.runInContext(js, ctx);
const run = (code) => vm.runInContext(code, ctx);
ctx.OPTIONS = OPTIONS;
(async () => {
await new Promise(r => setTimeout(r, 30));      // let init() finish and register its event listeners
run("cards.length = 0");
byKey.L.value = "1";

const cards = () => run("cards");
const form = (o) => ({ name: "", object_kind: "sphere", material: "rigid", center_object: "yes", cx: "1", cy: "1", cz: "1",
  radius: "0.1", height: "0.3", x0: "0.5", thickness: "0.02", hole_radius: "0.04", holes_nx: "2", holes_ny: "2",
  slab_thickness: "0.1", ...o });
const env = (o) => ({ source_mode: "plane", sources: [{ x: "0.8", y: "0.15", z: "0.35", pressure_at_1m_pa: "1.0", phase_deg: "0" }], series: "", L: "2", W: "2", H: "2", frequency_hz: "100", source_pa: "1", probes: "", ...o });
const reflect = (r) => { ctx.__r = r; run("reflectIntoForm(__r)"); };

// 1. add objects; titles are numbered and name the kind
run("addCard({}); addCard({object_kind: 'sphere'}); addCard({object_kind: 'foam_slab', material: 'foam_light'})");
assert.equal(cards().length, 3);
assert.equal(cards()[0].title.textContent, "Object 1: Cylinder");
assert.equal(cards()[1].title.textContent, "Object 2: Sphere");
assert.equal(cards()[2].title.textContent, "Object 3: Foam layer");
assert.equal(byId["object-list"].children.length, 3);
assert.deepEqual(cards()[2].inputs.material.options.map(o => o.value), ["foam_light", "foam_dense"], "foam slab: foam materials only");
assert.equal(cards()[0].inputs.material.options.length, 3, "cylinder: rigid or foam");

// 2. readForm returns the environment once (with the run series name) and every object
byKey.L.value = "3";
byKey.series.value = "foam_study_1";
const f = run("readForm()");
assert.equal(f.environment.L, "3");
assert.equal(f.environment.series, "foam_study_1");
assert.ok(!("series" in f.objects[0]), "the series name belongs to the environment, not to an object");
byKey.series.value = "";
assert.equal(f.objects.length, 3);
assert.equal(f.objects[1].object_kind, "sphere");
assert.equal(f.objects[0].center_object, "yes");

// 3. section visibility per object kind, and the centre tick greys the position fields
const c0 = cards()[0];
assert.equal(c0.inputs.cx.disabled, true);
c0.inputs.center_object.checked = false; fire(c0.inputs.center_object, "change");
assert.equal(c0.inputs.cx.disabled, false);
const slabSection = cards()[2].sections.find(s => s.kinds.includes("foam_slab") && s.kinds.length === 1);
assert.equal(slabSection.node.hidden, false);
assert.equal(cards()[1].sections.find(s => s.kinds.includes("foam_slab") && s.kinds.length === 1).node.hidden, true);

// 4. Duplicate copies the card next to it with a blank name; Remove drops it, but never the last one
c0.inputs.name.value = "mine";
fire(c0.dup, "click");
assert.equal(cards().length, 4);
assert.equal(cards()[1].get().name, "", "a duplicate gets a blank name");
assert.equal(cards()[1].get().object_kind, "cylinder");
assert.equal(byId["add-object"].disabled, true, "limit of objects reached");
fire(cards()[1].rem, "click");
assert.equal(cards().length, 3);
assert.equal(byId["add-object"].disabled, false);

// 4b. the name goes into the card title; the kind stays; a blank name leaves just the kind
const t0 = cards()[0];
t0.inputs.name.value = "CYL_A"; fire(t0.inputs.name, "input");
assert.equal(t0.title.textContent, "Object 1: Cylinder CYL_A");
t0.inputs.name.value = "   "; fire(t0.inputs.name, "input");
assert.equal(t0.title.textContent, "Object 1: Cylinder");
t0.inputs.name.value = "CYL_A"; fire(t0.inputs.name, "input");
cards()[1].inputs.name.value = "BALL"; fire(cards()[1].inputs.name, "input");
assert.equal(cards()[1].title.textContent, "Object 2: Sphere BALL");
cards()[1].inputs.object_kind.value = "plate"; fire(cards()[1].inputs.object_kind, "change");
assert.equal(cards()[1].title.textContent, "Object 2: Plate BALL", "kind change updates the title");
cards()[1].inputs.object_kind.value = "sphere"; fire(cards()[1].inputs.object_kind, "change");

// 4c. adding an object folds up the existing cards to their title line and opens the new one
cards().forEach(c => c.setCollapsed(false));            // open them all first
assert.ok(cards().every(c => !c.collapsed && !c.body.hidden));
const nBefore = cards().length;
fire(byId["add-object"], "click");
assert.equal(cards().length, nBefore + 1);
const newest = cards()[cards().length - 1];
assert.ok(cards().slice(0, -1).every(c => c.collapsed && c.body.hidden && c.dup.hidden && c.rem.hidden),
  "existing cards are collapsed");
assert.ok(!newest.collapsed && !newest.body.hidden && !newest.dup.hidden, "the new card is open");
assert.equal(cards()[0].title.textContent, "Object 1: Cylinder CYL_A", "the title still shows when collapsed");
assert.equal(cards()[0].toggle.attrs["aria-expanded"], "false");
assert.equal(newest.toggle.attrs["aria-expanded"], "true");
assert.equal(cards()[0].root.className, "obj-card collapsed");

// 4d. the arrow button opens and folds a card again; a collapsed card keeps its values
cards()[0].inputs.radius.value = "0.33";
fire(cards()[0].toggle, "click");
assert.ok(!cards()[0].collapsed && !cards()[0].body.hidden && cards()[0].root.className === "obj-card");
assert.equal(cards()[0].inputs.radius.value, "0.33");
fire(cards()[0].toggle, "click");
assert.ok(cards()[0].collapsed);
assert.equal(run("readForm()").objects[0].radius, "0.33", "values of a collapsed card are still used");

// 4e. Duplicate also folds the others and opens the copy
fire(cards()[cards().length - 1].rem, "click");           // make room (the limit is 4 in this test)
fire(cards()[0].toggle, "click");
fire(cards()[0].dup, "click");
assert.equal(cards()[1].collapsed, false, "the copy is open");
assert.equal(cards()[1].get().radius, "0.33");
assert.ok(cards().filter((c, i) => i !== 1).every(c => c.collapsed), "all the others are collapsed");
assert.equal(cards()[1].get().name, "");
cards()[1].inputs.name.value = ""; 
fire(cards()[1].rem, "click");

// 4f. the series name is followed from the manifest text like the other environment fields
reflect({ representable: true, unsupported: [], environment: env({ series: "from_json" }), objects: [form({})] });
assert.equal(byKey.series.value, "from_json");
reflect({ representable: false, unsupported: ["object 2 has a different environment (series)"], environment: env({ series: "from_json" }), objects: [form({}), form({})] });
assert.equal(byKey.series.disabled, true, "locked with the rest of the environment");
reflect({ representable: true, unsupported: [], environment: env({}), objects: [form({}), form({}), form({})] });

// 4g. sound source: plane wave by default; "point sources" shows the source rows, which are part of the environment
assert.equal(byId["point-sources"].hidden, true);
assert.equal(byId["plane-source"].hidden, false);
assert.equal(run("sourceRows.length"), 1, "one default source row is ready");
byKey.source_mode.value = "point"; fire(byKey.source_mode, "change");
assert.equal(byId["point-sources"].hidden, false);
assert.equal(byId["plane-source"].hidden, true);
fire(byId["add-source"], "click");
fire(byId["add-source"], "click");
assert.equal(run("sourceRows.length"), 3);
assert.equal(byId["add-source"].disabled, true, "limit of sources reached");
assert.equal(byId["source-list"].children.length, 3);
assert.equal(run("sourceRows[1].title.textContent"), "Source 2");
const srcRows = run("sourceRows");
srcRows[1].inputs.x.value = "0.2"; srcRows[1].inputs.phase_deg.value = "90";
let ef = run("readForm()").environment;
assert.equal(ef.source_mode, "point");
assert.equal(ef.sources.length, 3);
assert.equal(ef.sources[1].x, "0.2");
assert.equal(ef.sources[1].phase_deg, "90");
assert.ok(run("readForm()").objects.every(o => !("sources" in o)), "sources belong to the environment, not to an object");
fire(srcRows[2].rem, "click");
assert.equal(run("sourceRows.length"), 2);
assert.equal(byId["add-source"].disabled, false);
fire(run("sourceRows")[0].rem, "click"); fire(run("sourceRows")[0].rem, "click");
assert.equal(run("sourceRows.length"), 1, "the last source cannot be removed");
assert.equal(run("sourceRows")[0].rem.disabled, true);
// following the manifest text: rows and mode come from the environment
reflect({ representable: true, unsupported: [], environment: env({ source_mode: "point", sources: [
  { x: "0.1", y: "0.2", z: "0.3", pressure_at_1m_pa: "4", phase_deg: "45" }, { x: "0.5", y: "0.4", z: "0.3", pressure_at_1m_pa: "1", phase_deg: "0" }] }),
  objects: [form({}), form({})] });
assert.equal(byKey.source_mode.value, "point");
assert.equal(run("sourceRows.length"), 2);
assert.equal(run("sourceRows")[0].inputs.pressure_at_1m_pa.value, "4");
assert.equal(byId["point-sources"].hidden, false);
// locked: the source rows are disabled too
reflect({ representable: false, unsupported: ["x"], environment: env({ source_mode: "point" }), objects: [form({})] });
assert.ok(run("sourceRows").every(r => Object.values(r.inputs).every(i => i.disabled) && r.rem.disabled));
assert.equal(byId["add-source"].disabled, true);
reflect({ representable: true, unsupported: [], environment: env({ source_mode: "plane" }), objects: [form({}), form({}), form({})] });
assert.equal(byId["plane-source"].hidden, false);
assert.equal(byId["point-sources"].hidden, true);
assert.ok(run("sourceRows").every(r => Object.values(r.inputs).every(i => !i.disabled)));
byKey.source_mode.value = "plane";

// 5. following the manifest: cards are added or removed to match, environment fields are set
reflect({ representable: true, unsupported: [], environment: env({ L: "5" }),
  objects: [form({ object_kind: "plate" }), form({ object_kind: "cylinder", radius: "0.3", name: "big" })] });
assert.equal(cards().length, 2);
assert.equal(byKey.L.value, "5");
assert.equal(cards()[0].inputs.object_kind.value, "plate");
assert.equal(cards()[1].inputs.radius.value, "0.3");
assert.equal(cards()[1].inputs.name.value, "big");
assert.equal(byId["form-lock"].hidden, true);
reflect({ representable: true, unsupported: [], environment: env({}),
  objects: [form({}), form({}), form({}), form({})] });
assert.equal(cards().length, 4);
assert.ok(cards().slice(2).every(c => c.collapsed), "objects that appear from a manifest edit start folded up");

// 6. unsupported content locks everything: environment, cards, add / duplicate / remove
reflect({ representable: false, unsupported: ["object 2: \"allow_large\" has no form field", "object 3 has a different environment (frequency_hz)"],
  environment: env({}), objects: [form({}), form({})] });
assert.equal(byId["form-lock"].hidden, false);
assert.equal(byId["form-lock-list"].children.length, 2);
assert.ok(Object.values(byKey).every(e => e.disabled), "environment fields disabled");
assert.ok(cards().every(c => Object.values(c.inputs).every(i => i.disabled) && c.dup.disabled && c.rem.disabled));
assert.equal(byId["add-object"].disabled, true);
assert.equal(cards()[0].toggle.disabled, false, "folding and opening still works while locked");
// ... and unlocks by itself when the manifest is fixed
reflect({ representable: true, unsupported: [], environment: env({}), objects: [form({}), form({})] });
assert.equal(byId["form-lock"].hidden, true);
assert.ok(cards().every(c => !c.inputs.name.disabled));
assert.equal(byKey.L.disabled, false);

// 7. nothing readable: untouched and not locked
byKey.L.value = "7";
reflect({ representable: false, unsupported: [], environment: {}, objects: [] });
assert.equal(byKey.L.value, "7");
assert.equal(cards().length, 2);

// 8. the report: shared issues once, per-object status, estimate, run button text, overwrite notice
const issue = (level, code, path, message) => ({ level, code, path, message });
const shared = issue("warning", "RESONANCE", "frequency_hz", "near a resonance");
const rep = { ok: true, warnings: 4, top: [], runs: [
  { index: 0, run: "a", errors: 0, warnings: 1, verdict: "OK with warnings", estimate: { tets: 1000, seconds: 2 },
    issues: [shared, issue("info", "ESTIMATE", "", "x")] },
  { index: 1, run: "b", errors: 0, warnings: 2, verdict: "OK with warnings", estimate: { tets: 300000, seconds: 120 },
    issues: [shared, issue("warning", "LARGE_RUN", "mesh", "big"), issue("warning", "RUN_FOLDER_EXISTS", "name", "exists")] },
] };
reflect({ representable: true, unsupported: [], environment: env({}), objects: [form({}), form({})] });
ctx.__rep = rep;
run("renderReport({report: __rep, form_errors: []})");
const lines = byId.issues.children.map(c => c.children.map(k => k.textContent || k).join(""));
assert.equal(lines.filter(l => l.includes("RESONANCE")).length, 1, "a shared issue is shown once");
assert.ok(lines.some(l => l.includes("All objects")));
assert.ok(lines.some(l => l.includes("Object 2 (b)") && l.includes("LARGE_RUN")));
assert.ok(cards()[1].status.textContent.includes("300,000"));
assert.equal(byId.run.textContent, "Run 2 objects");
assert.equal(byId["overwrite-wrap"].hidden, false);
assert.ok(byId["overwrite-text"].textContent.includes("b"));
assert.equal(byId.run.disabled, true, "needs the overwrite tick first");
byId.overwrite.checked = true; fire(byId.overwrite, "change");
assert.equal(byId.run.disabled, false);
run("renderReport({report: __rep, form_errors: [{scope: 'object', index: 1, field: 'radius', message: 'Radius is empty'}]})");
assert.equal(byId.run.disabled, true, "form errors block Run");
assert.ok(byId.issues.children.some(c => c.children.join("").includes("Object 2: Radius is empty")));

// 9. job progress text
ctx.__j = { ok: true, state: "running", done: 1, total: 3, current: "obj_b", elapsed_s: 12, estimate_s: 60, rows: [], stderr: "", timed_out_runs: [] };
run("renderJob(__j)");
assert.ok(byId["run-note"].textContent.startsWith("Running object 2 of 3: obj_b"), byId["run-note"].textContent);
ctx.__j = { ...ctx.__j, state: "partial", done: 3, rows: [], results_folder: "/x/runs/foam_study_1" };
run("renderJob(__j)");
assert.ok(byId["run-note"].textContent.includes("some objects failed"));
assert.ok(byId["run-note"].textContent.includes("Results folder: /x/runs/foam_study_1"));
ctx.__j = { ...ctx.__j, state: "running" };
run("renderJob(__j)");
assert.ok(!byId["run-note"].textContent.includes("Results folder"), "not shown while running");
ctx.__j = { ...ctx.__j, state: "partial" };
ctx.__j = { ...ctx.__j, state: "cancelled", done: 1 };
run("renderJob(__j)");
assert.ok(byId["run-note"].textContent.includes("Cancelled after 1 of 3"));

// 10. the result card shows the run's ParaView script and how to use it
ctx.__j = { ok: true, state: "done", done: 1, total: 1, current: "x", elapsed_s: 3, estimate_s: 3, stderr: "", timed_out_runs: [],
  rows: [{ headline: { run: "x" }, probes: {}, other: {}, paths: { run_folder: "/p", paraview_script: "/p/x_paraview.py" } }] };
run("renderJob(__j)");
const flat = (e) => [e.textContent || "", ...(e.children || []).map(flat)].join("|");
const card = flat(byId.results);
assert.ok(card.includes("/p/x_paraview.py") && card.includes("Python Script Editor"), card);
ctx.__j.rows[0].paths = { run_folder: "/p" };
run("renderJob(__j)");
assert.ok(!flat(byId.results).includes("Python Script Editor"), "no script, no instructions");

// 11. result values that are objects or lists are written out, never shown as "[object Object]"
assert.equal(run("fmtValue({wall: 19438, object: 11586, source: 1578})"), "wall: 19438, object: 11586, source: 1578");
assert.equal(run("fmtValue([85.8, 257.4, 429.1])"), "85.8, 257.4, 429.1");
assert.equal(run("fmtValue({a: {b: 1}, c: [1, 2]})"), "a: b: 1, c: 1, 2");
assert.equal(run("fmtValue(null)"), "");
assert.equal(run("fmtValue(undefined)"), "");
assert.equal(run("fmtValue(0)"), "0");
assert.equal(run("fmtValue(false)"), "false");
assert.equal(run("fmtValue('text')"), "text");
ctx.__j = { ok: true, state: "done", done: 1, total: 1, current: "x", elapsed_s: 3, estimate_s: 3, stderr: "", timed_out_runs: [],
  rows: [{ headline: { run: "x" }, probes: {}, other: { faces_per_group: { wall: 5862, source: 686 }, resonances_hz: [85.8, 257.4] }, paths: {} }] };
run("renderJob(__j)");
const shown = flat(byId.results);
assert.ok(!shown.includes("[object Object]"), shown);
assert.ok(shown.includes("wall: 5862, source: 686") && shown.includes("85.8, 257.4"), shown);

// 11b. the foam layer card has the absorption checkbox (on by default), and it is read and set like the other fields
run("addCard({object_kind: 'foam_slab', material: 'foam_light'})");
const slabCard = cards()[cards().length - 1];
assert.equal(slabCard.inputs.absorption.checked, true);
assert.equal(run("readForm()").objects.slice(-1)[0].absorption, "yes");
slabCard.inputs.absorption.checked = false; fire(slabCard.inputs.absorption, "change");
assert.equal(run("readForm()").objects.slice(-1)[0].absorption, "no");
reflect({ representable: true, unsupported: [], environment: env({}), objects: [form({ object_kind: "foam_slab", material: "foam_light", absorption: "yes" })] });
assert.equal(cards()[0].inputs.absorption.checked, true);
assert.ok(cards()[0].sections.some(s => s.kinds.length === 1 && s.kinds[0] === "foam_slab" && s.node.children.length > 0));

// 12. frequency sweep: the page switches between one frequency and a range; the report is read per object
reflect({ representable: true, unsupported: [], environment: env({ frequency_mode: "single" }), objects: [form({}), form({})] });
assert.equal(byId["freq-sweep"].hidden, true);
assert.equal(byId["freq-single"].hidden, false);
byKey.frequency_mode.value = "sweep"; fire(byKey.frequency_mode, "change");
assert.equal(byId["freq-sweep"].hidden, false);
assert.equal(byId["freq-single"].hidden, true);
byKey.freq_start.value = "150"; byKey.freq_stop.value = "5000"; byKey.freq_step.value = "50";
const envNow = run("readForm()").environment;
assert.deepEqual([envNow.frequency_mode, envNow.freq_start, envNow.freq_stop, envNow.freq_step], ["sweep", "150", "5000", "50"]);
byKey.frequency_mode.value = "single"; fire(byKey.frequency_mode, "change");
assert.equal(byId["freq-sweep"].hidden, true);
// following the manifest text: a sweep shows as a sweep
reflect({ representable: true, unsupported: [], environment: env({ frequency_mode: "sweep", freq_start: "200", freq_stop: "400", freq_step: "100" }), objects: [form({}), form({})] });
assert.equal(byKey.frequency_mode.value, "sweep");
assert.equal(byKey.freq_start.value, "200");
assert.equal(byId["freq-sweep"].hidden, false);
// locked with the rest of the environment
reflect({ representable: false, unsupported: ["x"], environment: env({ frequency_mode: "sweep" }), objects: [form({}), form({})] });
assert.ok(byKey.freq_start.disabled && byKey.freq_stop.disabled && byKey.freq_step.disabled && byKey.frequency_mode.disabled);
reflect({ representable: true, unsupported: [], environment: env({ frequency_mode: "sweep" }), objects: [form({}), form({})] });

const mkRun = (group, f, extra = {}) => ({ index: 0, run: `${group}_${f}Hz`, group, errors: 0, warnings: 0, verdict: "OK",
  estimate: { tets: f * 100, seconds: f / 100 }, issues: [], ...extra });
const near = (code) => ({ level: "warning", code, path: "frequency_hz", message: `a frequency near a resonance` });
const sweepRuns = [];
for (const f of [100, 200, 300, 400]) sweepRuns.push(mkRun("objA", f, { warnings: 1, verdict: "OK with warnings", issues: [near("NEAR_RESONANCE")] }));
for (const f of [100, 200, 300, 400]) sweepRuns.push(mkRun("objB", f, f === 400 ? { errors: 1, verdict: "REJECTED", issues: [{ level: "error", code: "TOO_LARGE", path: "mesh", message: "too many elements" }] } : { warnings: 1, verdict: "OK with warnings", issues: [near("NEAR_RESONANCE")] }));
ctx.__rep = { ok: false, warnings: 7, errors: 1, top: [], runs: sweepRuns };
run("renderReport({report: __rep, form_errors: []})");
const lines12 = byId.issues.children.map(c => c.children.map(k => k.textContent || k).join(""));
assert.equal(lines12.filter(l => l.includes("NEAR_RESONANCE")).length, 1, "a warning in many runs is one line: " + lines12.join(" | "));
assert.ok(lines12.some(l => l.includes("7 of 8 runs") && l.includes("objA_100Hz")), lines12.join(" | "));
assert.ok(lines12.some(l => l.includes("TOO_LARGE") && l.includes("objB_400Hz") && l.includes("Object 2")), lines12.join(" | "));
assert.ok(cards()[0].status.textContent.startsWith("OK with warnings · 4 runs · largest ~40,000 tets"), cards()[0].status.textContent);
assert.ok(cards()[1].status.textContent.startsWith("1 of 4 runs rejected"), cards()[1].status.textContent);
assert.equal(cards()[1].status.className, "obj-status err");
assert.equal(byId.run.textContent, "Run 8 runs");
assert.ok(byId.estimate.textContent.startsWith("Frequency sweep: 2 objects x 4 frequencies = 8 runs"), byId.estimate.textContent);
assert.ok(byId.estimate.textContent.includes("Largest run: objA_400Hz (~40,000 tets)"), byId.estimate.textContent);
assert.equal(byId["sweep-count"].textContent, "2 objects x 4 frequencies = 8 runs.");
assert.equal(byId.run.disabled, true, "a rejected run blocks the sweep");
// a short list of ordinary runs is still shown run by run (nothing collapsed)
ctx.__rep = { ok: true, warnings: 2, errors: 0, top: [], runs: [mkRun("", 100, { group: null, warnings: 1, issues: [near("NEAR_RESONANCE")] }), mkRun("", 200, { group: null, warnings: 1, issues: [near("NEAR_RESONANCE")] })] };
run("renderReport({report: __rep, form_errors: []})");
assert.equal(byId.run.textContent, "Run 2 objects");
// many overwrite names are shortened
ctx.__rep = { ok: true, warnings: 8, errors: 0, top: [], runs: sweepRuns.map(r => ({ ...r, errors: 0, verdict: "OK", issues: [{ level: "warning", code: "RUN_FOLDER_EXISTS", path: "name", message: "exists" }] })) };
run("renderReport({report: __rep, form_errors: []})");
assert.ok(byId["overwrite-text"].textContent.includes("and 2 more"), byId["overwrite-text"].textContent);

// the job screen: sweep results first, and a long list of run results is folded away
ctx.__j = { ok: true, state: "done", done: 13, total: 13, current: "x", elapsed_s: 3, estimate_s: 3, stderr: "", timed_out_runs: [],
  sweeps: [{ series: "s1", group: "objA", csv: "/p/objA_sweep.csv", runs: 13, ok: 12, plot_url: "/api/sweep_plot?job=J&i=0",
             absorption_plot_url: "/api/sweep_plot?job=J&i=9" },
           { series: "s1", combined: true, csv: "/p/all_objects_sweep.csv", runs: 26, objects: 2 },
           { series: "s1", compare: "front", csv: "/p/compare_front.csv", plot_url: "/api/sweep_plot?job=J&i=1" }],
  rows: Array.from({ length: 13 }, (_, i) => ({ headline: { run: "r" + i }, probes: {}, other: {}, paths: {} })) };
run("renderJob(__j)");
const first = byId.results.children[0];
assert.ok(flat(first).includes("Frequency sweep results") && flat(first).includes("objA: 12 of 13 runs solved") && flat(first).includes("/p/objA_sweep.csv"), flat(first));
assert.ok(flat(first).includes("Probe front: all objects side by side") && flat(first).includes("/p/compare_front.csv"), flat(first));
assert.ok(flat(first).includes("All objects together: 26 runs of 2 objects in one CSV") && flat(first).includes("/p/all_objects_sweep.csv"), flat(first));
assert.equal(first.children.filter(c => c.tag === "img").length, 3, "objA has a probe plot and an absorption plot; the combined CSV has none");
assert.ok(first.children.some(c => c.tag === "img" && c.src === "/api/sweep_plot?job=J&i=9"));
assert.equal(first.children.find(c => c.tag === "img").src, "/api/sweep_plot?job=J&i=0");
const foldedList = byId.results.children.find(c => c.tag === "details");
assert.ok(foldedList && flat(foldedList).includes("Results of each run (13)"), "many results are folded");
ctx.__j.rows = ctx.__j.rows.slice(0, 3);
run("renderJob(__j)");
assert.ok(!byId.results.children.some(c => c.tag === "details" && flat(c).includes("Results of each run")), "few results are not folded");
ctx.__j.state = "running";
run("renderJob(__j)");
assert.ok(!flat(byId.results).includes("Frequency sweep results"), "no sweep results while it runs");


// ---- impedance tube layers: cards that mirror the object cards ----
const layers = () => run("layerCards");
const ltext = () => run("layersText()");
assert.equal(layers().length, 0, "no layers to start with: the empty tube");
assert.equal(ltext(), "");
assert.equal(run("readEnvironment()").tube_layers, "");
fire(byId["add-layer"], "click");
assert.equal(layers().length, 1);
assert.equal(layers()[0].title.textContent, "Layer 1: L 40 mm");
assert.equal(ltext(), "foam_light 40");
// a second layer: the first folds up, the new one is open; choose air and a thickness
fire(byId["add-layer"], "click");
assert.equal(layers().length, 2);
assert.equal(layers()[0].collapsed, true);
assert.equal(layers()[1].collapsed, false);
layers()[1].mat.value = "air"; fire(layers()[1].mat, "change");
layers()[1].mm.value = "20"; fire(layers()[1].mm, "input");
assert.equal(layers()[1].title.textContent, "Layer 2: Air gap 20 mm");
assert.equal(ltext(), "foam_light 40\nair 20");
assert.equal(run("readEnvironment()").tube_layers, "foam_light 40\nair 20", "the environment carries the layers as text");
assert.ok(byId["layers-total"].textContent.includes("2 layers, 60 mm in all"), byId["layers-total"].textContent);
// Up / Down reorder; Duplicate copies next to the card; Remove may empty the list (an empty tube)
fire(layers()[1].up, "click");
assert.equal(ltext(), "air 20\nfoam_light 40");
assert.equal(layers()[0].up.disabled, true);
assert.equal(layers()[1].down.disabled, true);
fire(layers()[1].dup, "click");
assert.equal(ltext(), "air 20\nfoam_light 40\nfoam_light 40");
fire(layers()[0].rem, "click");
fire(layers()[0].rem, "click");
fire(layers()[0].rem, "click");
assert.equal(layers().length, 0, "every layer can be removed");
assert.ok(byId["layers-total"].textContent.includes("empty"));
// the limit stops Add and Duplicate
run("options.limits.max_layers = 2");
fire(byId["add-layer"], "click"); fire(byId["add-layer"], "click");
assert.equal(byId["add-layer"].disabled, true);
assert.equal(layers()[0].dup.disabled, true);
run("options.limits.max_layers = 6");
// a manifest edit comes back as text: cards follow it, the extra ones start folded, an unknown material stays visible
reflect({ environment: { ...env({ environment_type: "impedance_tube", tube_layers: "foam_dense 30\nair 10\nmystery 5" }) },
          objects: [form({})], unsupported: [], representable: true });
assert.equal(layers().length, 3);
assert.equal(ltext(), "foam_dense 30\nair 10\nmystery 5");
assert.equal(layers()[2].collapsed, true, "a card that appears from a manifest edit starts folded up");
assert.equal(layers()[2].mat.value, "mystery");
// validator messages for one layer go on that layer's card; others stay blank
run("layerStatus([{ issues: [{ level: 'error', path: 'layers[1].thickness', message: 'must be > 0' }, { level: 'info', path: 'layers[0].x', message: 'fyi' }] }])");
assert.equal(layers()[1].status.textContent, "must be > 0");
assert.equal(layers()[1].status.className, "obj-status err");
assert.equal(layers()[0].status.textContent, "");
run("layerStatus([{ issues: [{ level: 'warning', path: 'sample.thickness', message: 'thin' }] }])");
assert.equal(layers()[0].status.textContent, "thin", "a single sample is layer 1");
assert.equal(layers()[1].status.textContent, "");
// the same text again does not rebuild the cards
const before = layers()[0];
reflect({ environment: { ...env({ environment_type: "impedance_tube", tube_layers: ltext() }) }, objects: [form({})], unsupported: [], representable: true });
assert.strictEqual(layers()[0], before, "unchanged layers keep their cards");
// a perforated plate is a library material: it is a choice in the layer's list, the layer only adds the thickness
ctx.__plates = { ...OPTIONS, materials: [...OPTIONS.materials,
  { id: "plate_mpp_a", label: "Micro-perforated plate, 0.4 mm holes, 1% open (illustrative)", kind: "perforated_plate", user: false, hole_diameter_m: 0.0004, perforation: 0.01 },
  { id: "my_plate", label: "Perforated plate, 0.5 mm holes, 3% open (your plate)", kind: "perforated_plate", user: true, hole_diameter_m: 0.0005, perforation: 0.03 }] };
run("options = __plates; layerCards.length = 0; renderLayers()");
fire(byId["add-layer"], "click");
const pc = layers()[0];
assert.ok(pc.mat.options.some(o => o.value === "plate_mpp_a") && pc.mat.options.some(o => o.value === "my_plate"), "plates are in the list");
assert.ok(!pc.mat.options.some(o => o.value === "perforated_plate"), "there is no inline plate any more");
assert.equal(pc.plateHint.hidden, true, "no plate hint for a foam");
pc.mat.value = "plate_mpp_a"; fire(pc.mat, "change");
assert.equal(pc.mm.value, "0.5", "a plate does not keep the 40 mm of the foam default");
assert.equal(pc.plateHint.hidden, false);
assert.equal(ltext(), "plate_mpp_a 0.5");
assert.equal(pc.title.textContent, "Layer 1: Micro-perforated plate, 0.4 mm holes, 1% open 0.5 mm");
assert.equal(run("readEnvironment()").tube_layers, "plate_mpp_a 0.5");
fire(byId["add-layer"], "click");
layers()[1].mat.value = "air"; fire(layers()[1].mat, "change");
layers()[1].mm.value = "50"; fire(layers()[1].mm, "input");
assert.equal(ltext(), "plate_mpp_a 0.5\nair 50");
assert.equal(layers()[1].plateHint.hidden, true);
assert.ok(byId["layers-total"].textContent.includes("52 mm in all"), "the plate counts as at least 2 mm: " + byId["layers-total"].textContent);
reflect({ environment: { ...env({ environment_type: "impedance_tube", tube_layers: "air 10\nmy_plate 1" }) }, objects: [form({})], unsupported: [], representable: true });
assert.equal(ltext(), "air 10\nmy_plate 1");
assert.equal(layers()[1].plateHint.hidden, false);
assert.equal(layers()[0].plateHint.hidden, true);
run("options = OPTIONS");
// the tube's controls show only for the tube
byKey.environment_type.value = "box"; run("applyEnvironmentType()");
assert.equal(byId["tube-controls"].hidden, true);
assert.equal(byId["layers-card"].hidden, true);
byKey.environment_type.value = "impedance_tube"; run("applyEnvironmentType()");
assert.equal(byId["tube-controls"].hidden, false);
assert.equal(byId["layers-card"].hidden, false, "the layers card appears on the right");
assert.equal(run('$("#objects-card").hidden'), true, "the tube has no objects");
assert.equal(byId["mesh-card"].hidden, true, "the built-in tube has no mesh card");
assert.equal(byId["tube-builtin"].hidden, false);
// an uploaded mesh: the mesh card replaces the layers card and the mesh size
byKey.tube_source.value = "mesh"; run("applyEnvironmentType()");
assert.equal(byId["mesh-card"].hidden, false, "the mesh card appears");
assert.equal(byId["layers-card"].hidden, true, "no layers with an uploaded mesh");
assert.equal(byId["tube-builtin"].hidden, true, "no mesh size with an uploaded mesh");
assert.equal(run("isMeshTube()"), true);
// the two choices of the run: the meshes, and the foams and table materials (not plates, not rigid)
OPTIONS.meshes = [{ name: "plug", added: "2026-12-01", warnings: [], summary: { n_elements: 256, n_air: 170, n_sample: 86, sample_thickness_m: 0.04, flat_face: true, edge_air_max_m: 0.004, edge_sample_max_m: 0.004 } }];
OPTIONS.materials.push({ id: "my_plate", label: "P", kind: "perforated_plate" }, { id: "my_tab", label: "T", kind: "tabulated" });
run("options = OPTIONS; fillMeshSelects()");
assert.equal(byKey.tube_mesh_name.type, "hidden", "no mesh dropdown: the list's Use button chooses the mesh");
assert.deepEqual(byKey.tube_mesh_material.options.map(o => o.value), ["", "foam_light", "foam_dense", "my_tab"]);
run("renderMeshes()");
assert.ok(byId["mesh-summary"].textContent.includes("No mesh chosen"), byId["mesh-summary"].textContent);
const useBtn = byId["mesh-tbody"].children[0].children[3].children[0];
fire(useBtn, "click");
assert.equal(byKey.tube_mesh_name.value, "plug", "Use chooses the mesh");
assert.ok(byId["mesh-summary"].textContent.includes("256 hexahedra"), byId["mesh-summary"].textContent);
assert.ok(byId["mesh-summary"].textContent.includes("flat front face"));
// the add button waits for a file and a name
assert.equal(byId["mesh-add"].disabled, true);
byId["mesh-name"].value = "x"; run("updateMeshAdd()");
assert.equal(byId["mesh-add"].disabled, true, "a name alone is not enough");
// a mesh or material that is gone from the library stays visible after a manifest edit
run('setEnvironment({tube_source: "mesh", tube_mesh_name: "gone", tube_mesh_material: "foam_light"})');
assert.equal(byKey.tube_mesh_name.value, "gone");
run("renderMeshes()");
assert.ok(byId["mesh-summary"].textContent.includes("not in the library"));
byKey.tube_source.value = "builtin"; byKey.tube_mesh_name.value = "";
OPTIONS.materials.length = 3; delete OPTIONS.meshes;
byKey.environment_type.value = "box"; run("applyEnvironmentType()");


// ---- the materials library: a new material reaches every material choice, in the tube and in the box ----
run("layerCards.length = 0; renderLayers()");
fire(byId["add-layer"], "click");
assert.ok(!layers()[0].mat.options.some(o => o.value === "my_foam"));
layers()[0].mat.value = "foam_dense";
ctx.__o = { ...OPTIONS, materials: [...OPTIONS.materials, { id: "my_foam", label: "my_foam (your table, 200 to 4800 Hz)", kind: "tabulated", user: true, f_min: 200, f_max: 4800 }] };
run("applyNewOptions(__o)");
assert.ok(layers()[0].mat.options.some(o => o.value === "my_foam"), "a layer can use the new material");
assert.equal(layers()[0].mat.value, "foam_dense", "the choice the layer had is kept");
layers()[0].mat.value = "my_foam"; fire(layers()[0].mat, "change");
assert.equal(ltext(), "my_foam 40");
assert.equal(cards()[0].inputs.material.options.some(o => o.value === "my_foam"), true, "the box offers table materials too");
cards()[0].inputs.object_kind.value = "foam_slab"; fire(cards()[0].inputs.object_kind, "change");
assert.equal(cards()[0].inputs.material.options.some(o => o.value === "my_foam"), true, "a foam slab can be made of it");
assert.equal(cards()[0].inputs.material.options.some(o => o.value === "rigid"), false, "but not rigid");
// the material is deleted: a layer that used it keeps showing the name (the validator will say it is unknown)
ctx.__o2 = { ...OPTIONS };
run("applyNewOptions(__o2)");
assert.equal(layers()[0].mat.value, "my_foam");
assert.ok(layers()[0].mat.options.some(o => o.value === "my_foam"));
// ---- the four upload boxes ----
const pk = run('peekTable("# header\\n200 1.5\\n300 2.5\\n\\n400, 3.5\\n")');
assert.deepEqual([pk.ok, pk.rows, pk.first, pk.last, Array.from(pk.freqs)], [true, 3, 200, 400, [200, 300, 400]]);
assert.equal(run('peekTable("200 1 5\\n300 2\\n")').ok, false, "three columns do not look like a table");
assert.equal(run('peekTable("200 x\\n")').ok, false);
assert.equal(run('peekTable("")').ok, false);
const fakeFile = (name, text, size) => ({ name, size: size === undefined ? text.length : size, text: async () => text });
const setTile = async (t, f) => { byId["mat-" + t].files = f ? [f] : []; await run(`refreshMatTile("${t}")`); };
await setTile("rho_real", null);
assert.equal(byId["matfile-rho_real"].textContent, "Click to choose, or drop a file here");
assert.equal(byId["tile-rho_real"].className, "file-tile");
assert.equal(byId["matclear-rho_real"].hidden, true);
assert.equal(byId["mat-add"].disabled, true, "no files, no name: Add waits");
await setTile("rho_real", fakeFile("rho_real.txt", "200 1.2\n300 1.3\n400 1.4\n", 2982));
assert.equal(byId["tile-rho_real"].className, "file-tile filled");
assert.ok(byId["matfile-rho_real"].textContent.includes("rho_real.txt") && byId["matfile-rho_real"].textContent.includes("3.0 kB") &&
          byId["matfile-rho_real"].textContent.includes("3 rows, 200 to 400 Hz"), byId["matfile-rho_real"].textContent);
assert.equal(byId["matclear-rho_real"].hidden, false);
assert.ok(byId["mat-check"].textContent.startsWith("1 of 4 files chosen"), byId["mat-check"].textContent);
await setTile("rho_imag", fakeFile("rho_imag.txt", "200 -0.01\n300 -0.01\n400 -0.01\n"));
await setTile("K_real", fakeFile("K_real.txt", "200 141000\n300 141000\n400 141000\n"));
await setTile("K_imag", fakeFile("junk.txt", "hello\n", 6));
assert.equal(byId["tile-K_imag"].className, "file-tile problem");
assert.ok(byId["matfile-K_imag"].textContent.includes("6 bytes") && byId["matfile-K_imag"].textContent.includes("does not look like two numeric columns"));
assert.ok(byId["mat-check"].textContent.startsWith("One file does not look like a two-column table"), byId["mat-check"].textContent);
assert.ok(byId["mat-check"].className.includes("warn-text"));
await setTile("K_imag", fakeFile("K_imag.txt", "200 300\n300 300\n400 300\n"));
assert.ok(byId["mat-check"].textContent.includes("give the material a name"), byId["mat-check"].textContent);
assert.equal(run("fmtHz(4799.999954)"), "4800");
assert.equal(run("fmtHz(46.464646)"), "46.46");
assert.equal(byId["mat-add"].disabled, true, "four files but no name");
byId["mat-name"].value = "my_foam"; run("updateMatAdd()");
assert.equal(byId["mat-add"].disabled, false);
assert.equal(byId["mat-check"].textContent, "Ready to add.");
// files that do not list the same frequencies are pointed out before the click
await setTile("K_imag", fakeFile("K_imag.txt", "200 300\n350 300\n400 300\n"));
assert.ok(byId["mat-check"].textContent.startsWith("These files do not list the same frequencies"), byId["mat-check"].textContent);
assert.ok(byId["mat-check"].className.includes("warn-text"));
assert.equal(byId["mat-add"].disabled, false, "the server decides; the button stays available");
// Remove on one box, and Clear the form
await setTile("K_imag", null);
assert.equal(byId["tile-K_imag"].className, "file-tile");
assert.equal(byId["mat-add"].disabled, true);
for (const t of ["rho_real", "rho_imag", "K_real", "K_imag"]) {            // a real file input forgets its file when its value is set to ""; the fake one needs telling
  Object.defineProperty(byId["mat-" + t], "value", { configurable: true, get() { return ""; }, set(v) { if (v === "") this.files = []; } });
}
run("clearMatForm()");
await new Promise(r => setTimeout(r, 10));
assert.equal(byId["mat-name"].value, "");
assert.equal(byId["tile-rho_real"].className, "file-tile");
assert.equal(byId["matfile-K_real"].textContent, "Click to choose, or drop a file here");
assert.equal(byId["mat-add"].disabled, true);
// messages
run('matMessage("Added.", true)');
assert.equal(byId["mat-message"].textContent, "Added.");
assert.equal(byId["mat-message"].className, "obj-status ok");
run('matMessage("Bad.", false)');
assert.equal(byId["mat-message"].className, "obj-status err");

await new Promise(r => setTimeout(r, 50));
console.log("js form tests: all passed");
})().catch((e) => { console.log(e); process.exit(1); });
process.on("unhandledRejection", (e) => { console.log("unhandled rejection:", e); process.exit(1); });
