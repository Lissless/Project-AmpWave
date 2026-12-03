"use strict";
// Thin client: sends the environment and the list of objects to the server, shows what the validator says,
// starts runs. No rules live here. Text is always inserted with textContent, never as HTML.

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const el = (tag, props = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) { if (k === "class") e.className = v; else e[k] = v; }
  for (const k of kids) e.append(k);
  return e;
};

const MATERIAL_KINDS = ["cylinder", "sphere", "foam_slab"];   // object kinds that take a material
const CENTRE_KINDS = ["cylinder", "sphere", "plate"];          // object kinds the "centre" tick applies to

let options = null;
let jsonMode = false;        // true once the user edits the manifest text by hand
let lastReport = null;
let pollTimer = null;
let currentJob = null;
let previewSeq = 0;
let formLocked = false;      // true while the manifest holds something the form cannot show
let timer = null;
const cards = [];            // one entry per object card, in run order
const sourceRows = [];       // one entry per point source row (used when the sound source type is "point")
const layerCards = [];       // one entry per layer card of the impedance tube, microphone side first

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  return r.json();
}

const fmtSecs = (s) => (s < 90 ? `${Math.round(s)} s` : `${(s / 60).toFixed(1)} min`);

// ------------------------------------------------------------------ environment (static fields in the page)

function readEnvironment() {
  const f = {};
  $$("[data-key]").forEach(i => { f[i.dataset.key] = i.value; });
  f.sources = sourceRows.map(r => r.get());
  f.tube_layers = layersText();
  return f;
}

function setEnvironment(env) {
  for (const [k, v] of Object.entries(env || {})) {
    const i = $(`[data-key="${k}"]`);
    if (i && k === "tube_mesh_material" && v && ![...i.options].some(o => o.value === v)) {
      i.append(el("option", { value: v, textContent: v }));        // a material that is gone stays visible; the validator says so
    }
    if (i) i.value = v;
  }
  if (env && Array.isArray(env.sources)) setSources(env.sources);
  if (env && typeof env.tube_layers === "string" && env.tube_layers !== layersText()) setLayers(env.tube_layers);
  applyEnvironmentType();
  applySourceMode();
  applyFrequencyMode();
}

// ------------------------------------------------------------------ point sources (environment)

function makeSourceRow(values) {
  const inputs = {};
  const field = (key, label) => {
    const i = el("input", { type: "text", autocomplete: "off", inputMode: "decimal" });
    inputs[key] = i;
    return el("label", {}, label + " ", i);
  };
  const title = el("strong", { class: "src-title" });
  const rem = el("button", { type: "button", class: "small", textContent: "Remove" });
  const root = el("div", { class: "src-row" }, title,
    el("div", { class: "row3" }, field("x", "x (m)"), field("y", "y (m)"), field("z", "z (m)")),
    el("div", { class: "row3" }, field("pressure_at_1m_pa", "Pressure at 1 m (Pa)"), field("phase_deg", "Phase (deg)"), rem));
  const row = {
    root, inputs, title, rem,
    get() { const o = {}; for (const [k, i] of Object.entries(inputs)) o[k] = i.value; return o; },
    set(o) { for (const [k, i] of Object.entries(inputs)) if (o && o[k] !== undefined) i.value = o[k]; },
    refresh() {
      for (const i of Object.values(inputs)) i.disabled = formLocked;
      rem.disabled = formLocked || sourceRows.length <= 1;
    },
  };
  row.set({ x: "0.8", y: "0.15", z: "0.35", pressure_at_1m_pa: "1.0", phase_deg: "0", ...(values || {}) });
  for (const i of Object.values(inputs)) i.addEventListener("input", onFormChange);
  rem.addEventListener("click", () => {
    if (sourceRows.length <= 1) return;
    sourceRows.splice(sourceRows.indexOf(row), 1);
    renderSources();
    onFormChange();
  });
  return row;
}

function renderSources() {
  $("#source-list").replaceChildren(...sourceRows.map(r => r.root));
  sourceRows.forEach((r, i) => { r.title.textContent = `Source ${i + 1}`; r.refresh(); });
  const max = (options && options.limits && options.limits.max_sources) || 8;
  $("#add-source").disabled = formLocked || sourceRows.length >= max;
}

function setSources(list) {
  sourceRows.length = 0;
  for (const s of list) sourceRows.push(makeSourceRow(s));
  if (!sourceRows.length) sourceRows.push(makeSourceRow({}));   // the page always shows at least one row
  renderSources();
}

function isTube() { return $('[data-key="environment_type"]').value === "impedance_tube"; }

// The fixed impedance tube hides what it fixes (box size, source type, mesh settings, objects); only the frequency range
// (always a sweep), the source pressure, the mesh size and the layers are chosen.
function isMeshTube() { return isTube() && $('[data-key="tube_source"]').value === "mesh"; }

function applyEnvironmentType() {
  const tube = isTube();
  const meshTube = isMeshTube();
  $("#tube-info").hidden = !tube;
  $("#tube-controls").hidden = !tube;
  $("#tube-builtin").hidden = meshTube;
  $("#mesh-card").hidden = !meshTube;
  for (const id of ["box-fieldset", "freq-mode-label", "source-type-label", "mesh-details", "objects-card"]) $("#" + id).hidden = tube;
  $("#layers-card").hidden = !tube || meshTube;
  $("#sweep-object-hint").hidden = tube;
  if (tube) $("#point-sources").hidden = true;
}

function applyFrequencyMode() {
  const sweep = isTube() || $('[data-key="frequency_mode"]').value === "sweep";
  $("#freq-single").hidden = sweep;
  $("#freq-sweep").hidden = !sweep;
  if (!sweep) $("#sweep-count").textContent = "";
}

function applySourceMode() {
  const point = !isTube() && $('[data-key="source_mode"]').value === "point";
  $("#plane-source").hidden = point;
  $("#point-sources").hidden = !point;
}

// ------------------------------------------------------------------ impedance tube layers (environment)
// Same pattern as the object cards: one card per layer, a title line that folds the card, Duplicate and Remove, and
// "+ Add layer". The server takes the layers as text, one "material thickness_mm" line per layer, so a hand-edited
// manifest and the cards stay in step through that text.

function layerLabel(id) {
  if (id === "air") return "Air gap";
  const m = options.materials.find(x => x.id === id);
  return m ? m.label.split(" (")[0] : id;
}

// A perforated plate is a library material (hole diameter and perforation); a layer of it only adds the thickness.
function isPlateMaterial(id) {
  const m = options && options.materials && options.materials.find(x => x.id === id);
  return !!m && m.kind === "perforated_plate";
}

function makeLayerCard(values) {
  const mat = el("select");
  const fillMats = () => {                       // air gap, then every foam, table material and perforated plate of the library
    const keep = mat.value;
    mat.replaceChildren();
    mat.append(el("option", { value: "air", textContent: "Air gap" }));
    for (const m of options.materials) if (m.kind === "delany_bazley" || m.kind === "tabulated" || m.kind === "perforated_plate") mat.append(el("option", { value: m.id, textContent: m.label }));
    if (keep && ![...mat.options].some(o => o.value === keep)) mat.append(el("option", { value: keep, textContent: keep }));   // a material that is gone stays visible; the validator says so
    if (keep) mat.value = keep;
  };
  fillMats();
  const mm = el("input", { type: "text", autocomplete: "off", inputMode: "decimal" });
  const plateHint = el("p", { class: "hint", textContent: "A perforated plate fills the tube and is modelled by the viscous loss in its holes (Crandall's solution for a circular hole plus end corrections); its hole diameter and perforation come from the materials library, the thickness is set here. The air cavity behind it is the next layer, an air gap. The model has not been checked against measurements." });
  const arrow = el("span", { class: "arrow", textContent: "▾" });
  const title = el("span", { class: "obj-title" });
  const toggle = el("button", { type: "button", class: "toggle", title: "Show or hide this layer's fields" }, arrow, " ", title);
  toggle.setAttribute("aria-expanded", "true");
  const status = el("span", { class: "obj-status" });
  const up = el("button", { type: "button", class: "small", textContent: "Up", title: "Move towards the microphones" });
  const down = el("button", { type: "button", class: "small", textContent: "Down", title: "Move towards the far end" });
  const dup = el("button", { type: "button", class: "small", textContent: "Duplicate" });
  const rem = el("button", { type: "button", class: "small", textContent: "Remove" });
  const head = el("div", { class: "obj-head" }, toggle, status, el("span", { class: "grow" }), up, down, dup, rem);
  const body = el("div", { class: "obj-body" },
    el("label", {}, "Material ", mat),
    el("label", {}, "Thickness (mm) ", mm),
    plateHint);
  const root = el("section", { class: "obj-card" }, head, body);
  const card = {
    root, mat, fillMats, mm, plateHint, title, status, up, down, dup, rem, collapsed: false,
    setCollapsed(v) {
      card.collapsed = !!v;
      body.hidden = card.collapsed;
      for (const b of [up, down, dup, rem]) b.hidden = card.collapsed;
      arrow.textContent = card.collapsed ? "▸" : "▾";
      toggle.setAttribute("aria-expanded", String(!card.collapsed));
      root.className = "obj-card" + (card.collapsed ? " collapsed" : "");
    },
    get() { return { material: mat.value, mm: mm.value }; },
    set(o) {
      if (o.material !== undefined) {
        if (![...mat.options].some(x => x.value === o.material)) mat.append(el("option", { value: o.material, textContent: o.material }));
        mat.value = o.material;               // an unknown material stays visible; the validator will say so
      }
      if (o.mm !== undefined) mm.value = o.mm;
    },
  };
  mat.addEventListener("change", () => {                       // a plate is a thin sheet: it starts at 0.5 mm, not the foam's 40
    if (isPlateMaterial(mat.value) && parseFloat(mm.value) > 5) mm.value = "0.5";
  });
  for (const [i, evt] of [[mat, "change"], [mm, "input"]]) i.addEventListener(evt, () => { refreshLayers(); onFormChange(); });
  toggle.addEventListener("click", () => card.setCollapsed(!card.collapsed));
  up.addEventListener("click", () => moveLayer(card, -1));
  down.addEventListener("click", () => moveLayer(card, 1));
  dup.addEventListener("click", () => { addLayer(card.get(), layerCards.indexOf(card) + 1); onFormChange(); });
  rem.addEventListener("click", () => {
    layerCards.splice(layerCards.indexOf(card), 1);
    renderLayers();
    onFormChange();
  });
  card.set({ material: "foam_light", mm: "40", ...(values || {}) });
  return card;
}

function layersText() {
  return layerCards.map(c => `${c.mat.value} ${c.mm.value.trim()}`).join("\n");
}

function parseLayers(text) {
  return String(text || "").split("\n").map(l => l.trim()).filter(Boolean).map(l => {
    const p = l.split(/[\s,]+/);
    return { material: p[0], mm: p[1] === undefined ? "" : p[1] };
  });
}

function setLayers(text) {
  const list = parseLayers(text);
  while (layerCards.length < list.length) {       // layers that appear from a manifest edit start folded up (all but the first)
    const c = makeLayerCard({});
    layerCards.push(c);
    if (layerCards.length > 1) c.setCollapsed(true);
  }
  layerCards.length = list.length;
  layerCards.forEach((c, i) => c.set(list[i]));
  renderLayers();
}

function addLayer(values, at) {
  layerCards.forEach(c => c.setCollapsed(true));            // the others fold up; the new one opens
  const c = makeLayerCard(values);
  layerCards.splice(at === undefined ? layerCards.length : at, 0, c);
  c.setCollapsed(false);
  renderLayers();
  return c;
}

function moveLayer(card, d) {
  const i = layerCards.indexOf(card), j = i + d;
  if (j < 0 || j >= layerCards.length) return;
  layerCards.splice(i, 1);
  layerCards.splice(j, 0, card);
  renderLayers();
  onFormChange();
}

// Text and button state only (typing in a field keeps its focus)
function refreshLayers() {
  const max = (options && options.limits && options.limits.max_layers) || 6;
  layerCards.forEach((c, i) => {
    const t = c.mm.value.trim();
    c.title.textContent = `Layer ${i + 1}: ${layerLabel(c.mat.value)}${t ? " " + t + " mm" : ""}`;
    c.plateHint.hidden = !isPlateMaterial(c.mat.value);
    for (const x of [c.mat, c.mm]) x.disabled = formLocked;
    c.up.disabled = formLocked || i === 0;
    c.down.disabled = formLocked || i === layerCards.length - 1;
    c.dup.disabled = formLocked || layerCards.length >= max;
    c.rem.disabled = formLocked;
  });
  $("#add-layer").disabled = formLocked || layerCards.length >= max;
  const plateMin = (options && options.limits && options.limits.plate_min_mm) || 2;     // a thin plate takes at least this in the model
  const total = layerCards.reduce((a, c) => {
    const t = parseFloat(c.mm.value) || 0;
    return a + (isPlateMaterial(c.mat.value) ? Math.max(t, plateMin) : t);
  }, 0);
  const limit = options && options.limits && options.limits.max_stack_mm;
  $("#layers-total").textContent = layerCards.length
    ? `${layerCards.length} layer${layerCards.length > 1 ? "s" : ""}, ${+total.toFixed(2)} mm in all${limit ? " (at most " + limit + " mm)" : ""}.`
    : "No layers: the tube is empty.";
}

function renderLayers() {
  $("#layer-list").replaceChildren(...layerCards.map(c => c.root));
  refreshLayers();
}

// Validator messages that belong to one layer go on that layer's card
function layerStatus(runs) {
  layerCards.forEach(c => { c.status.textContent = ""; c.status.className = "obj-status"; });
  for (const r of runs || []) for (const i of r.issues || []) {
    const m = /^(?:layers\[(\d+)\]|(sample))(\.|$)/.exec(i.path || "");
    if (!m || i.level === "info") continue;
    const c = layerCards[m[1] !== undefined ? Number(m[1]) : 0];
    if (!c || (c.status.textContent && i.level !== "error")) continue;
    c.status.textContent = i.message;
    c.status.className = "obj-status " + (i.level === "error" ? "err" : "warn");
  }
}

// ------------------------------------------------------------------ object cards

function makeCard(values) {
  const inputs = {};
  const sections = [];                       // [{node, kinds}] shown only for those object kinds
  const add = (node, kinds) => { sections.push({ node, kinds }); return node; };
  const text = (key, label, mode = "decimal") => {
    const i = el("input", { type: "text", autocomplete: "off", inputMode: mode });
    inputs[key] = i;
    return el("label", {}, label + " ", i);
  };

  const kind = el("select"); inputs.object_kind = kind;
  const mat = el("select"); inputs.material = mat;
  const centre = el("input", { type: "checkbox" }); inputs.center_object = centre;
  for (const k of options.object_kinds) kind.append(el("option", { value: k.id, textContent: k.label }));

  const arrow = el("span", { class: "arrow", textContent: "▾" });
  const title = el("span", { class: "obj-title" });
  const toggle = el("button", { type: "button", class: "toggle", title: "Show or hide this object's fields" },
    arrow, " ", title);
  toggle.setAttribute("aria-expanded", "true");
  const status = el("span", { class: "obj-status" });
  const dup = el("button", { type: "button", class: "small", textContent: "Duplicate" });
  const rem = el("button", { type: "button", class: "small", textContent: "Remove" });
  const head = el("div", { class: "obj-head" }, toggle, status, el("span", { class: "grow" }), dup, rem);

  const nameLabel = text("name", "Name (blank = suggested)", "text");
  const kindLabel = el("label", {}, "What it is ", kind);
  const matLabel = add(el("label", {}, "Material ", mat), MATERIAL_KINDS);
  const centreLabel = add(el("label", { class: "inline" }, centre, " Centre the object in the box"), CENTRE_KINDS);
  const posFs = add(el("fieldset", {}, el("legend", { textContent: "Position and size (metres)" }),
    el("div", { class: "row3" }, text("cx", "Centre x"), text("cy", "Centre y"), text("cz", "Centre z")),
    el("div", { class: "row2" }, text("radius", "Radius"), add(text("height", "Height"), ["cylinder"]))),
    ["cylinder", "sphere"]);
  const plateFs = add(el("fieldset", {}, el("legend", { textContent: "Perforated plate (metres)" }),
    el("div", { class: "row3" }, text("x0", "Position x0"), text("thickness", "Thickness"), text("hole_radius", "Hole radius")),
    el("div", { class: "row2" }, text("holes_nx", "Holes across (y)", "numeric"), text("holes_ny", "Holes up (z)", "numeric")),
    el("p", { class: "hint", textContent: "Holes are laid out in an even grid across the plate." })), ["plate"]);
  const absorb = el("input", { type: "checkbox" }); inputs.absorption = absorb;
  const slabFs = add(el("fieldset", {}, el("legend", { textContent: "Foam layer" }),
    text("slab_thickness", "Thickness (m)"),
    el("label", { class: "inline" }, absorb, " Measure the absorption coefficient (two microphones in front of the layer; plane-wave source only)"),
    el("p", { class: "hint", textContent: "The layer sits against the rigid end (x = 0). A narrow box such as 1 x 0.1 x 0.1 m keeps thick layers cheap." })),
    ["foam_slab"]);
  const body = el("div", { class: "obj-body" }, nameLabel, kindLabel, matLabel, centreLabel, posFs, plateFs, slabFs);
  const root = el("section", { class: "obj-card" }, head, body);

  const card = {
    root, inputs, title, status, dup, rem, sections, toggle, body, collapsed: false,
    // Collapsed: only the title line (with its arrow and status) is shown; the fields come back when expanded.
    setCollapsed(v) {
      card.collapsed = !!v;
      body.hidden = card.collapsed;
      dup.hidden = card.collapsed;
      rem.hidden = card.collapsed;
      arrow.textContent = card.collapsed ? "▸" : "▾";
      toggle.setAttribute("aria-expanded", String(!card.collapsed));
      root.className = "obj-card" + (card.collapsed ? " collapsed" : "");
    },
    get() {
      const o = {};
      for (const [k, i] of Object.entries(inputs)) o[k] = i.type === "checkbox" ? (i.checked ? "yes" : "no") : i.value;
      return o;
    },
    fillMaterials() {
      const keep = mat.value;
      mat.replaceChildren();
      for (const m of options.materials) {
        if (kind.value === "foam_slab" && m.kind === "rigid") continue;   // a foam layer needs a foam material
        mat.append(el("option", { value: m.id, textContent: m.label }));
      }
      if ([...mat.options].some(o => o.value === keep)) mat.value = keep;
    },
    refresh() {
      const k = kind.value;
      for (const s of sections) s.node.hidden = !s.kinds.includes(k);
      for (const i of Object.values(inputs)) i.disabled = formLocked;
      if (!formLocked && centre.checked && CENTRE_KINDS.includes(k)) {
        for (const key of ["cx", "cy", "cz", "x0"]) inputs[key].disabled = true;
      }
      dup.disabled = formLocked || cards.length >= options.limits.max_runs;
      rem.disabled = formLocked || cards.length <= 1;
    },
    set(o) {
      if (o.object_kind && [...kind.options].some(x => x.value === o.object_kind)) kind.value = o.object_kind;
      card.fillMaterials();
      for (const [k, v] of Object.entries(o)) {
        const i = inputs[k];
        if (!i || k === "object_kind") continue;
        if (i.type === "checkbox") i.checked = (v === "yes");
        else if (i.tagName === "SELECT") { if ([...i.options].some(x => x.value === v)) i.value = v; }
        else i.value = v;
      }
      card.refresh();
    },
  };

  for (const i of Object.values(inputs)) {
    const evt = (i.tagName === "SELECT" || i.type === "checkbox") ? "change" : "input";
    i.addEventListener(evt, () => {
      if (i === kind) card.fillMaterials();
      card.refresh();
      refreshTitles();                            // the kind or the name may have changed the title
      onFormChange();
    });
  }
  toggle.addEventListener("click", () => card.setCollapsed(!card.collapsed));
  dup.addEventListener("click", () => {
    const o = card.get();
    o.name = "";                                  // names must be unique; a blank name gets a suggested one
    addObject(o, cards.indexOf(card) + 1);
    onFormChange();
  });
  rem.addEventListener("click", () => {
    if (cards.length <= 1) return;
    cards.splice(cards.indexOf(card), 1);
    renumber();
    onFormChange();
  });
  card.set({ ...options.default_object, ...(values || {}) });
  return card;
}

function addCard(values, at) {
  const c = makeCard(values);
  cards.splice(at === undefined ? cards.length : at, 0, c);
  renumber();
  return c;
}

// The user adds an object (Add object or Duplicate): the existing cards fold up to their title line and the
// new card opens, ready to edit.
function addObject(values, at) {
  cards.forEach(c => c.setCollapsed(true));
  const c = addCard(values, at);
  c.setCollapsed(false);
  return c;
}

// "Object 2: Cylinder CYL_A": the number, the kind, and the name once one is typed
function cardTitle(c, i) {
  const k = options.object_kinds.find(x => x.id === c.inputs.object_kind.value);
  const name = c.inputs.name.value.trim();
  return `Object ${i + 1}: ${k ? k.label.split(" (")[0] : ""}${name ? " " + name : ""}`;
}

// Text only; does not touch the page structure, so typing in a name field keeps its focus.
function refreshTitles() {
  cards.forEach((c, i) => {
    c.title.textContent = cardTitle(c, i);
    c.rem.disabled = formLocked || cards.length <= 1;
  });
  $("#add-object").disabled = formLocked || cards.length >= options.limits.max_runs;
}

function renumber() {
  $("#object-list").replaceChildren(...cards.map(c => c.root));
  cards.forEach(c => c.refresh());
  refreshTitles();
}

function applyAll() {
  $$("[data-key]").forEach(i => { i.disabled = formLocked; });
  renderSources();
  renderLayers();
  applyEnvironmentType();
  applySourceMode();
  applyFrequencyMode();
  renumber();
}

function readForm() {
  return { environment: readEnvironment(), objects: cards.map(c => c.get()) };
}

// ------------------------------------------------------------------ check (validator report)

const issueKey = (i) => `${i.level}|${i.code}|${i.path}|${i.message}`;
const shownIssues = (r) => r.issues.filter(i => i.level !== "info" && i.code !== "ESTIMATE");

// The runs of a frequency sweep, grouped by object: [[runs of object 1], [runs of object 2], ...]. Null when the runs do
// not belong to a sweep (every run is then its own object).
function groupsOf(runs) {
  if (!runs.length) return null;
  const order = [], map = new Map();
  for (const r of runs) {
    if (!r.group) return null;
    if (!map.has(r.group)) { map.set(r.group, []); order.push(r.group); }
    map.get(r.group).push(r);
  }
  return order.map(g => map.get(g));
}

function renderReport(res) {
  const rep = res.report;
  lastReport = rep;
  const formErrors = res.form_errors || [];
  const runs = rep.runs || [];
  const sweepGroups = groupsOf(runs);
  const perCard = sweepGroups || runs.map(r => [r]);
  const objectOf = (r) => perCard.findIndex(gs => gs.includes(r));
  layerStatus(runs);
  const ul = $("#issues");
  ul.replaceChildren();

  let cls = "ok", text = "OK: ready to run";
  if (!rep.ok || formErrors.length) { cls = "err"; text = "Not ready: fix the problems below"; }
  else if (rep.warnings) { cls = "warn"; text = `OK with ${rep.warnings} warning${rep.warnings > 1 ? "s" : ""}: you can run, read the warnings first`; }
  $("#verdict").className = "verdict " + cls;
  $("#verdict").textContent = text;

  const line = (level, code, prefix, message) => {
    const li = el("li", { class: level });
    if (code) li.append(el("code", { textContent: code }), " ");
    li.append((prefix || "") + message);
    ul.append(li);
  };
  for (const fe of formErrors) {
    const where = fe.scope === "environment" ? "Environment: " : fe.scope === "object" ? `Object ${fe.index + 1}: ` : "";
    line("error", "", where, fe.message);
  }
  for (const t of rep.top || []) line("error", t.code, "", t.message);

  // an issue raised for every run (usually about the shared environment) is shown once
  const common = new Set();
  if (runs.length > 1) {
    const counts = new Map();
    for (const r of runs) for (const k of new Set(shownIssues(r).map(issueKey))) counts.set(k, (counts.get(k) || 0) + 1);
    for (const [k, n] of counts) if (n === runs.length) common.add(k);
  }
  const seen = new Set();
  for (const r of runs) {
    for (const i of shownIssues(r)) {
      const k = issueKey(i);
      if (common.has(k) && !seen.has(k)) { seen.add(k); line(i.level, i.code, "All objects: " + (i.path ? i.path + ": " : ""), i.message); }
    }
  }
  // the same kind of issue in four or more runs (a sweep, for example a frequency near a resonance): one line
  const rest = [];
  for (const r of runs) for (const i of shownIssues(r)) if (!common.has(issueKey(i))) rest.push({ r, i });
  const byKind = new Map();
  for (const x of rest) {
    const k = `${x.i.level}|${x.i.code}|${x.i.path}`;
    if (!byKind.has(k)) byKind.set(k, []);
    byKind.get(k).push(x);
  }
  const collapsed = new Set();
  for (const [k, xs] of byKind) {
    if (xs.length < 4) continue;
    collapsed.add(k);
    const names = xs.map(x => x.r.run), first = xs[0].i;
    line(first.level, first.code, `${xs.length} of ${runs.length} runs: ` + (first.path ? first.path + ": " : ""),
      `${first.message} (for example ${names.slice(0, 3).join(", ")}${names.length > 3 ? ", ..." : ""})`);
  }
  for (const { r, i } of rest) {
    if (collapsed.has(`${i.level}|${i.code}|${i.path}`)) continue;
    line(i.level, i.code, (runs.length > 1 ? `Object ${objectOf(r) + 1} (${r.run}): ` : "") + (i.path ? i.path + ": " : ""), i.message);
  }

  // per-object status on each card (for a sweep, over all of that object's runs), and the total estimate
  cards.forEach((c, n) => {
    const rs = perCard[n];
    if (!rs || !rs.length) { c.status.textContent = ""; c.status.className = "obj-status"; return; }
    const errs = rs.filter(r => r.errors).length, warns = rs.filter(r => r.warnings).length;
    const verdict = errs ? (rs.length > 1 ? `${errs} of ${rs.length} runs rejected` : "REJECTED") : warns ? "OK with warnings" : "OK";
    const tets = Math.max(0, ...rs.map(r => (r.estimate ? r.estimate.tets : 0)));
    const secs = rs.reduce((a, r) => a + (r.estimate ? r.estimate.seconds : 0), 0);
    let est = "";
    if (rs.some(r => r.estimate)) {
      est = rs.length > 1 ? ` · ${rs.length} runs · largest ~${tets.toLocaleString()} tets · ~${fmtSecs(secs)} in all`
        : ` · ~${tets.toLocaleString()} tets · ~${fmtSecs(secs)}`;
    }
    c.status.textContent = verdict + est;
    c.status.className = "obj-status " + (errs ? "err" : warns ? "warn" : "ok");
  });
  const secs = runs.reduce((a, r) => a + (r.estimate ? r.estimate.seconds : 0), 0);
  const nObj = perCard.length, nFreq = sweepGroups ? sweepGroups[0].length : 0;
  let estText = "";
  if (runs.length && sweepGroups) {
    const big = runs.reduce((a, r) => ((r.estimate ? r.estimate.tets : 0) > (a.estimate ? a.estimate.tets : 0) ? r : a), runs[0]);
    estText = `Frequency sweep: ${nObj} object${nObj > 1 ? "s" : ""} x ${nFreq} frequencies = ${runs.length} runs, each with its own mesh, one after another: about ${fmtSecs(secs)} in all`
      + (big.estimate ? `. Largest run: ${big.run} (~${big.estimate.tets.toLocaleString()} tets)` : "") + " (rough, up to a factor of about 2).";
  } else if (runs.length && isMeshTube()) {
    estText = `Impedance tube on your mesh: one solve for the whole frequency range, about ${fmtSecs(secs)} (rough).`;
  } else if (runs.length && isTube()) {
    estText = layerCards.length
      ? `Impedance tube with layers: each frequency is its own solve on one mesh, about ${fmtSecs(secs)} in all (rough).`
      : `Impedance tube: one solve for the whole frequency range, about ${fmtSecs(secs)} (rough).`;
  } else if (runs.length) {
    estText = `Estimated time for ${runs.length} object${runs.length > 1 ? "s" : ""}, one after another: about ${fmtSecs(secs)} (rough, up to a factor of about 2).`;
  }
  $("#estimate").textContent = estText;
  if (sweepGroups) $("#sweep-count").textContent = `${nObj} object${nObj > 1 ? "s" : ""} x ${nFreq} frequencies = ${runs.length} runs.`;

  const existing = runs.filter(r => r.issues.some(i => i.code === "RUN_FOLDER_EXISTS")).map(r => r.run);
  $("#overwrite-wrap").hidden = existing.length === 0;
  $("#overwrite-text").textContent = existing.length
    ? `Run folders already exist for: ${existing.slice(0, 6).join(", ")}${existing.length > 6 ? ` and ${existing.length - 6} more` : ""}. Overwrite them.` : "";
  if (!existing.length) $("#overwrite").checked = false;
  $("#run").textContent = sweepGroups ? `Run ${runs.length} runs` : runs.length > 1 ? `Run ${runs.length} objects` : "Run";
  updateRunButton(existing.length > 0, formErrors.length > 0);
}

let lastHadFormErrors = false;
function updateRunButton(needsOverwrite, hasFormErrors) {
  if (needsOverwrite === undefined) {
    needsOverwrite = !$("#overwrite-wrap").hidden;
    hasFormErrors = lastHadFormErrors;
  }
  lastHadFormErrors = !!hasFormErrors;
  $("#run").disabled = !!currentJob || !lastReport || !lastReport.ok || !!hasFormErrors
    || (needsOverwrite && !$("#overwrite").checked);
}

function schedulePreview() {
  clearTimeout(timer);
  timer = setTimeout(doPreview, 250);
}

async function doPreview() {
  const seq = ++previewSeq;
  if (jsonMode) {
    let manifest;
    try { manifest = JSON.parse($("#manifest").value); }
    catch (e) {
      renderReport({ report: { ok: false, warnings: 0, top: [{ code: "BAD_JSON", message: String(e.message) }], runs: [] }, form_errors: [] });
      return;
    }
    const [rep, refl] = await Promise.all([api("/api/validate", { manifest }), api("/api/reflect", { manifest })]);
    if (seq !== previewSeq) return;
    reflectIntoForm(refl);
    renderReport({ report: rep, form_errors: [] });
    return;
  }
  const res = await api("/api/preview", { form: readForm() });
  if (seq !== previewSeq) return;
  $("#manifest").value = JSON.stringify(res.manifest, null, 2);
  renderReport(res);
}

// Make the form show what the (hand-edited) manifest says. Setting values from code does not fire the form's
// change handlers, so this never rewrites the manifest text.
function reflectIntoForm(refl) {
  const objs = refl.objects || [];
  if (objs.length) {
    setEnvironment(refl.environment);
    while (cards.length < objs.length) {         // objects that appear from a manifest edit start folded up
      const c = addCard({});
      if (cards.length > 1) c.setCollapsed(true);
    }
    while (cards.length > objs.length) cards.pop();
    cards.forEach((c, i) => c.set(objs[i]));
    renumber();
  }
  formLocked = !refl.representable && (refl.unsupported || []).length > 0;
  const list = $("#form-lock-list");
  list.replaceChildren();
  for (const u of refl.unsupported || []) list.append(el("li", { textContent: u }));
  $("#form-lock").hidden = !formLocked;
  applyAll();
}

function discardAndUseForm() {
  if (!confirm("Replace the manifest text with what the form shows? The items listed in the notice will be dropped.")) return;
  formLocked = false;
  jsonMode = false;
  $("#json-mode").hidden = true;
  $("#form-lock").hidden = true;
  applyAll();
  doPreview();
}

function onFormChange() {
  applyEnvironmentType();
  applySourceMode();
  applyFrequencyMode();
  jsonMode = false;
  $("#json-mode").hidden = true;
  schedulePreview();
}

// ------------------------------------------------------------------ run and results

// Text for a result value. Most are numbers or text; some (for example faces_per_group) are objects or lists, which
// String() would show as "[object Object]".
function fmtValue(v) {
  if (v === null || v === undefined) return "";
  if (Array.isArray(v)) return v.map(fmtValue).join(", ");
  if (typeof v === "object") return Object.entries(v).map(([k, x]) => `${k}: ${fmtValue(x)}`).join(", ");
  return String(v);
}

function row(label, value) {
  return [el("dt", { textContent: label }), el("dd", { textContent: fmtValue(value) })];
}

function renderJob(j) {
  const box = $("#results");
  box.replaceChildren();
  if (!j.ok) { box.append(el("p", { textContent: j.error || "unknown job" })); return; }
  const note = $("#run-note");
  if (j.state === "running") {
    note.textContent = `Running object ${Math.min(j.done + 1, j.total)} of ${j.total}: ${j.current}. ${fmtSecs(j.elapsed_s)} elapsed (rough estimate ${fmtSecs(j.estimate_s)} in all).`;
  } else if (j.state === "done") note.textContent = `Finished all ${j.total} in ${fmtSecs(j.elapsed_s)}.`;
  else if (j.state === "partial") note.textContent = `Finished in ${fmtSecs(j.elapsed_s)}, but some objects failed or were rejected (see below).`;
  else if (j.state === "cancelled") note.textContent = `Cancelled after ${j.done} of ${j.total}. Results so far are below.`;
  else note.textContent = "The run failed or was rejected.";
  if (j.state !== "running" && j.results_folder) note.textContent += ` Results folder: ${j.results_folder}`;
  if (j.timed_out_runs && j.timed_out_runs.length) {
    note.textContent += ` Time limit reached for: ${j.timed_out_runs.join(", ")}.`;
  }
  if (j.state !== "running" && (j.sweeps || []).length) {
    const sw = el("div", { class: "result" });
    sw.append(el("h3", { textContent: "Frequency sweep results" }));
    for (const s of j.sweeps) {
      if (s.combined) sw.append(el("strong", { textContent: `All objects together: ${s.runs} runs of ${s.objects} objects in one CSV` }));
      else if (s.compare === "absorption") sw.append(el("strong", { textContent: "Absorption coefficient: all objects side by side" }));
      else if (s.compare) sw.append(el("strong", { textContent: `Probe ${s.compare}: all objects side by side` }));
      else sw.append(el("strong", { textContent: `${s.group}: ${s.ok} of ${s.runs} runs solved` }));
      const d2 = el("dl");
      d2.append(...row("CSV", s.csv));
      sw.append(d2);
      if (s.plot_url) sw.append(el("img", { class: "plot", src: s.plot_url, alt: "Probe pressure amplitude against frequency" }));
      if (s.absorption_plot_url) sw.append(el("img", { class: "plot", src: s.absorption_plot_url, alt: "Absorption coefficient against frequency" }));
    }
    box.append(sw);
  }
  const folded = j.rows.length > 12;       // many runs (a sweep): keep the page short
  const list = folded ? el("details", {}, el("summary", { textContent: `Results of each run (${j.rows.length})` })) : box;
  for (const r of j.rows) {
    const card = el("div", { class: "result" });
    card.append(el("h3", { textContent: r.headline.run || "run" }));
    const dl = el("dl");
    for (const [k, v] of Object.entries(r.headline)) if (k !== "run") dl.append(...row(k, v));
    if (r.paths.run_folder) dl.append(...row("run folder", r.paths.run_folder));
    if (r.paths.paraview_script) dl.append(...row("ParaView script", r.paths.paraview_script));
    if (r.paths.paraview_script) dl.append(...row("to animate", "In ParaView: Tools > Python Script Editor, File > Open this script, Run, then Play"));
    if (r.paths.paraview_file) dl.append(...row("open in ParaView", r.paths.paraview_file));
    if (r.paths.paraview_slice_origin) dl.append(...row("slice origin", r.paths.paraview_slice_origin));
    card.append(dl);
    if (Object.keys(r.probes).length) {
      card.append(el("strong", { textContent: "Probe values" }));
      const d2 = el("dl");
      for (const [k, v] of Object.entries(r.probes)) d2.append(...row(k, v));
      card.append(d2);
    }
    if (r.paths.plot_url) {
      card.append(el("strong", { textContent: "Pressure along the tube" }));
      card.append(el("img", { class: "plot", src: r.paths.plot_url,
        alt: "Pressure magnitude along the tube for this foam-slab run; the foam layer is shaded" }));
      card.append(el("p", { class: "hint", textContent: "Finite-element result at every node. Foam values are illustrative, not measured." }));
    }
    const det = el("details", {}, el("summary", { textContent: "All fields" }));
    const d3 = el("dl");
    for (const [k, v] of Object.entries(r.other)) d3.append(...row(k, v));
    det.append(d3);
    card.append(det);
    list.append(card);
  }
  if (folded) box.append(list);
  if (j.state !== "running" && j.stderr) {
    box.append(el("details", {}, el("summary", { textContent: "Validator and run messages" }), el("pre", { textContent: j.stderr })));
  }
}

async function poll() {
  if (!currentJob) return;
  const j = await api("/api/job?id=" + encodeURIComponent(currentJob));
  renderJob(j);
  if (j.state === "running") { pollTimer = setTimeout(poll, 1500); return; }
  currentJob = null;
  $("#cancel").hidden = true;
  loadSummary();
  schedulePreview();     // refresh warnings, for example "run folder exists"
}

async function startRun() {
  let manifest;
  try { manifest = JSON.parse($("#manifest").value); }
  catch (e) { $("#run-note").textContent = "The manifest is not valid JSON."; return; }
  $("#run").disabled = true;
  $("#run-note").textContent = "Starting...";
  const res = await api("/api/run", { manifest, confirm_overwrite: $("#overwrite").checked });
  if (!res.ok) {
    $("#run-note").textContent = res.error || "Could not start the run.";
    if (res.report) renderReport({ report: res.report, form_errors: [] });
    return;
  }
  currentJob = res.job;
  $("#cancel").hidden = false;
  $("#results").replaceChildren();
  poll();
}

async function cancelRun() {
  if (currentJob) await api("/api/cancel", { id: currentJob });
}

async function loadSummary() {
  const s = await api("/api/summary");
  const head = $("#summary thead"), body = $("#summary tbody");
  head.replaceChildren(); body.replaceChildren();
  if (!s.rows.length) { body.append(el("tr", {}, el("td", { textContent: "No runs yet." }))); return; }
  const cols = Object.keys(s.rows[0]);
  head.append(el("tr", {}, ...cols.map(c => el("th", { textContent: c }))));
  for (const r of s.rows) body.append(el("tr", {}, ...cols.map(c => el("td", { textContent: r[c] }))));
}

// ------------------------------------------------------------------ materials library (the user's own materials)

const MAT_TABLES = ["rho_real", "rho_imag", "K_real", "K_imag"];
const MAT_TILE_EMPTY = "Click to choose, or drop a file here";
const matPeek = {};          // what each chosen file looks like (rows and frequencies); only a hint, the server does the checking

// A quick look at the text of a table file: how many rows and from which frequency to which. Never rejects a file.
function peekTable(text) {
  const f = [];
  for (const line of String(text).split(/\r?\n/)) {
    const s = line.trim();
    if (!s || s[0] === "#" || s[0] === "%") continue;
    const p = s.split(/[\s,;]+/).filter(Boolean);
    if (p.length !== 2 || !isFinite(Number(p[0])) || !isFinite(Number(p[1]))) return { ok: false };
    f.push(Number(p[0]));
  }
  return f.length ? { ok: true, rows: f.length, first: f[0], last: f[f.length - 1], freqs: f } : { ok: false };
}

const fmtHz = (x) => String(Math.round(x * 100) / 100);

// One upload box: shows the chosen file (name, size, rows, frequencies) and turns green, or amber when it does not look like a table.
async function refreshMatTile(t) {
  const input = $("#mat-" + t), tile = $("#tile-" + t), label = $("#matfile-" + t), clear = $("#matclear-" + t);
  const file = input.files && input.files[0];
  if (!file) {
    tile.className = "file-tile";
    label.textContent = MAT_TILE_EMPTY;
    clear.hidden = true;
    matPeek[t] = null;
    updateMatAdd();
    return;
  }
  let p = { ok: false };
  try { p = peekTable(await file.text()); } catch (e) { /* unreadable: shown as a problem below */ }
  matPeek[t] = p;
  const kb = file.size < 1000 ? `${file.size} bytes` : `${(file.size / 1000).toFixed(1)} kB`;
  label.textContent = `${file.name} \u00b7 ${kb}` + (p.ok ? ` \u00b7 ${p.rows} rows, ${fmtHz(p.first)} to ${fmtHz(p.last)} Hz` : " \u00b7 does not look like two numeric columns (the check will say where)");
  tile.className = "file-tile " + (p.ok ? "filled" : "problem");
  clear.hidden = false;
  updateMatAdd();
}

// The Add button waits for a name and all four files; a line under the boxes points out files that do not list the same frequencies.
function updateMatAdd() {
  const chosen = MAT_TABLES.filter(t => { const i = $("#mat-" + t); return i.files && i.files[0]; });
  const named = !!($("#mat-name").value || "").trim();
  $("#mat-add").disabled = !(named && chosen.length === MAT_TABLES.length);
  const peeks = MAT_TABLES.map(t => matPeek[t]).filter(p => p && p.ok);
  let note = "";
  const odd = MAT_TABLES.filter(t => matPeek[t] && !matPeek[t].ok);
  if (odd.length) {
    note = `${odd.length === 1 ? "One file does" : odd.length + " files do"} not look like a two-column table (amber); the check will say where when you add it.`;
  } else if (peeks.length === MAT_TABLES.length && peeks.some(p => p.rows !== peeks[0].rows || p.freqs.some((v, i) => Math.abs(v - peeks[0].freqs[i]) > 1e-6 * Math.max(1, Math.abs(v))))) {
    note = "These files do not list the same frequencies; adding will be refused.";
  } else if (chosen.length < MAT_TABLES.length) {
    note = `${chosen.length} of 4 files chosen` + (named ? "." : "; give the material a name.");
  } else if (!named) {
    note = "All four files chosen; give the material a name.";
  } else {
    note = "Ready to add.";
  }
  const m = $("#mat-check");
  m.textContent = note;
  m.className = "hint" + (note.startsWith("These") || odd.length ? " warn-text" : "");
}

function clearMatForm() {
  $("#mat-name").value = "";
  for (const t of MAT_TABLES) { $("#mat-" + t).value = ""; refreshMatTile(t); }
  updateMatAdd();
}

function matMessage(text, ok) {
  const m = $("#mat-message");
  m.textContent = text;
  m.className = "obj-status " + (ok ? "ok" : "err");
}

// A new set of options (after adding or deleting a material): every material choice on the page follows it.
function applyNewOptions(opts) {
  if (!opts || !opts.materials) return;
  options = opts;
  fillMeshSelects();
  layerCards.forEach(c => c.fillMats());
  cards.forEach(c => c.fillMaterials());
  refreshLayers();
  schedulePreview();
}

function plateText(d, p) { return `holes ${Math.round(d * 1e6) / 1000} mm, ${Math.round(p * 1e5) / 1000} % open`; }

function renderMaterials(info) {
  const body = $("#mat-list tbody");
  body.replaceChildren();
  const list = (info && info.user) || [];
  if (!list.length) {
    body.append(el("tr", {}, el("td", { textContent: "None yet.", colSpan: 5 })));
  }
  for (const m of list) {
    const del = el("button", { type: "button", class: "small", textContent: "Delete" });
    del.addEventListener("click", () => deleteMaterial(m.name));
    const plate = m.kind === "perforated_plate";
    body.append(el("tr", {}, el("td", { textContent: m.name }), el("td", { textContent: plate ? "Perforated plate" : "Tables" }),
      el("td", { textContent: plate ? plateText(m.hole_diameter_m, m.perforation) : `${m.f_min} to ${m.f_max} Hz, ${m.rows} rows` }),
      el("td", { textContent: m.added || "" }), el("td", {}, del)));
  }
  renderBuiltin();
}

// The built-in part of the library (read-only), from the options the page already has.
function renderBuiltin() {
  const body = $("#mat-builtin tbody");
  body.replaceChildren();
  for (const m of (options && options.materials) || []) {
    if (m.user) continue;
    const kind = { rigid: "Rigid", delany_bazley: "Foam (Delany-Bazley)", perforated_plate: "Perforated plate" }[m.kind] || m.kind;
    const detail = m.kind === "delany_bazley" ? `flow resistivity ${m.flow_resistivity} Pa s/m2 (illustrative)`
      : m.kind === "perforated_plate" ? plateText(m.hole_diameter_m, m.perforation) + " (illustrative)" : "";
    body.append(el("tr", {}, el("td", { textContent: m.id }), el("td", { textContent: kind }), el("td", { textContent: detail })));
  }
}

function plateMessage(text, ok) {
  const m = $("#plate-message");
  m.textContent = text;
  m.className = "obj-status " + (ok ? "ok" : "err");
}

async function addPlate() {
  const name = $("#plate-name").value.trim();
  if (!name) { plateMessage("Give the plate a name.", false); return; }
  $("#plate-add").disabled = true;
  try {
    const r = await api("/api/material_add_plate", { name, hole_diameter_mm: $("#plate-hole").value, perforation_percent: $("#plate-perf").value });
    if (!r.ok) { plateMessage(r.error || "The plate was not added.", false); return; }
    plateMessage(`Added "${r.material.name}": ${plateText(r.material.hole_diameter_m, r.material.perforation)}. It is now a choice for layers in the impedance tube; set its thickness in the layer.`, true);
    $("#plate-name").value = ""; $("#plate-hole").value = ""; $("#plate-perf").value = "";
    renderMaterials(r.info);
    applyNewOptions(r.options);
  } finally {
    $("#plate-add").disabled = false;
  }
}

async function loadMaterials() {
  renderMaterials(await api("/api/materials"));
}

async function addMaterial() {
  const name = $("#mat-name").value.trim();
  const files = {}, names = {};
  const maxKb = (options && options.material_limits && options.material_limits.max_file_kb) || 150;
  for (const t of MAT_TABLES) {
    const f = $("#mat-" + t).files && $("#mat-" + t).files[0];
    if (!f) { matMessage(`Choose the file for the ${t.replace("_", " ")} table.`, false); return; }
    if (f.size > maxKb * 1000) { matMessage(`${f.name} is over ${maxKb} kB.`, false); return; }
    files[t] = await f.text();
    names[t] = f.name;
  }
  if (!name) { matMessage("Give the material a name.", false); return; }
  $("#mat-add").disabled = true;
  try {
    const r = await api("/api/material_add", { name, files, source_names: names });
    if (!r.ok) { matMessage(r.error || "The material was not added.", false); return; }
    const w = (r.material.warnings || []).length ? " Note: " + r.material.warnings.join("; ") + "." : "";
    matMessage(`Added "${r.material.name}": ${r.material.rows} frequencies, ${r.material.f_min} to ${r.material.f_max} Hz. It is now a choice for layers in the impedance tube.${w}`, true);
    clearMatForm();
    renderMaterials(r.info);
    applyNewOptions(r.options);
  } finally {
    updateMatAdd();
  }
}

async function deleteMaterial(name) {
  if (!confirm(`Delete the material "${name}"? Runs or manifests that use it will be rejected until you add it again.`)) return;
  const r = await api("/api/material_delete", { name });
  if (!r.ok) { matMessage(r.error || "Not deleted.", false); return; }
  matMessage(`Deleted "${name}".`, true);
  renderMaterials(r.info);
  applyNewOptions(r.options);
}

// ------------------------------------------------------------------ uploaded meshes (a tube with the sample in it)

const MESH_TILE_EMPTY = "Click to choose, or drop a file here";

function meshDetail(m) {
  const s = m.summary || {};
  const bits = [`${s.n_elements} hexahedra (${s.n_air} air, ${s.n_sample} sample)`, `sample ${+(s.sample_thickness_m * 1000).toFixed(2)} mm thick`,
    s.flat_face ? "flat front face" : "front face not flat (no exact value)", `longest edge ${+(Math.max(s.edge_air_max_m, s.edge_sample_max_m) * 1000).toFixed(2)} mm`];
  return bits.join(" \u00b7 ");
}

// The choice of the run: the mesh (the hidden field tube_mesh_name, set by the Use button of the list) and the material of its Sample
// (foams and table materials only).
function fillMeshSelects() {
  const matSel = $('[data-key="tube_mesh_material"]');
  const keepMat = matSel.value;
  matSel.replaceChildren(el("option", { value: "", textContent: "Choose a material" }));
  for (const m of (options && options.materials) || []) if (m.kind === "delany_bazley" || m.kind === "tabulated") matSel.append(el("option", { value: m.id, textContent: m.label }));
  if (keepMat && ![...matSel.options].some(o => o.value === keepMat)) matSel.append(el("option", { value: keepMat, textContent: keepMat }));
  if (keepMat) matSel.value = keepMat;
  renderMeshes();
}

function renderMeshes() {
  const list = (options && options.meshes) || [];
  const field = $('[data-key="tube_mesh_name"]');
  const body = $("#mesh-list tbody");
  body.replaceChildren();
  if (!list.length) body.append(el("tr", {}, el("td", { textContent: "None yet: add one above.", colSpan: 4 })));
  for (const m of list) {
    const chosen = field.value === m.name;
    const use = el("button", { type: "button", class: "small", textContent: chosen ? "In use" : "Use", disabled: chosen });
    use.addEventListener("click", () => { field.value = m.name; renderMeshes(); onFormChange(); });
    const del = el("button", { type: "button", class: "small", textContent: "Delete" });
    del.addEventListener("click", () => deleteMesh(m.name));
    body.append(el("tr", {}, el("td", { textContent: m.name }), el("td", { textContent: meshDetail(m) }), el("td", { textContent: m.added || "" }), el("td", {}, use, del)));
  }
  const chosen = list.find(m => m.name === field.value);
  $("#mesh-summary").textContent = chosen
    ? `In use: ${chosen.name} \u00b7 ` + meshDetail(chosen) + (chosen.warnings && chosen.warnings.length ? " \u00b7 Note: " + chosen.warnings.map(w => w.message).join("; ") : "")
    : (field.value ? `The mesh "${field.value}" is not in the library.` : (list.length ? "No mesh chosen: click Use on one above." : "No mesh yet: add one above."));
}

function meshMessage(text, ok) {
  const m = $("#mesh-message");
  m.textContent = text;
  m.className = "obj-status " + (ok ? "ok" : "err");
}

function updateMeshAdd() {
  const file = $("#mesh-file").files && $("#mesh-file").files[0];
  const named = !!($("#mesh-name").value || "").trim();
  $("#mesh-add").disabled = !(file && named);
  $("#mesh-check").textContent = !file ? "Choose a .cdb file." : !named ? "Give the mesh a name." : "Ready to add; the file is checked when you add it.";
}

function refreshMeshTile() {
  const input = $("#mesh-file"), tile = $("#tile-mesh"), label = $("#meshfile"), clear = $("#meshclear");
  const file = input.files && input.files[0];
  if (!file) {
    tile.className = "file-tile";
    label.textContent = MESH_TILE_EMPTY;
    clear.hidden = true;
  } else {
    const mb = file.size < 1e6 ? `${(file.size / 1000).toFixed(1)} kB` : `${(file.size / 1e6).toFixed(1)} MB`;
    label.textContent = `${file.name} \u00b7 ${mb}`;
    tile.className = "file-tile filled";
    clear.hidden = false;
    if (!($("#mesh-name").value || "").trim()) $("#mesh-name").value = file.name.replace(/\.[^.]*$/, "").replace(/[^A-Za-z0-9_-]/g, "_").slice(0, 40);
  }
  updateMeshAdd();
}

async function addMesh() {
  const file = $("#mesh-file").files && $("#mesh-file").files[0];
  const name = $("#mesh-name").value.trim();
  const maxMb = (options && options.mesh_limits && options.mesh_limits.max_file_mb) || 30;
  if (!file) { meshMessage("Choose the .cdb file.", false); return; }
  if (!name) { meshMessage("Give the mesh a name.", false); return; }
  if (file.size > maxMb * 1e6) { meshMessage(`${file.name} is over ${maxMb} MB.`, false); return; }
  $("#mesh-add").disabled = true;
  meshMessage("Reading and checking the mesh...", true);
  try {
    const r = await api("/api/mesh_add", { name, text: await file.text(), source_name: file.name });
    if (!r.ok) { meshMessage(r.error || "The mesh was not added.", false); return; }
    const w = (r.mesh.warnings || []).length ? " Note: " + r.mesh.warnings.map(x => x.message).join("; ") : "";
    meshMessage(`Added "${r.mesh.name}": ${r.mesh.summary.n_elements} hexahedra, sample ${+(r.mesh.summary.sample_thickness_m * 1000).toFixed(2)} mm thick.${w}`, true);
    $("#mesh-name").value = ""; $("#mesh-file").value = "";
    refreshMeshTile();
    applyNewOptions(r.options);
    $('[data-key="tube_mesh_name"]').value = r.mesh.name;       // the mesh just added is the one to use
    renderMeshes();
    onFormChange();
  } finally {
    updateMeshAdd();
  }
}

async function deleteMesh(name) {
  if (!confirm(`Delete the mesh "${name}"? Runs or manifests that use it will be rejected until you add it again.`)) return;
  const r = await api("/api/mesh_delete", { name });
  if (!r.ok) { meshMessage(r.error || "Not deleted.", false); return; }
  meshMessage(`Deleted "${name}".`, true);
  if ($('[data-key="tube_mesh_name"]').value === name) $('[data-key="tube_mesh_name"]').value = "";
  applyNewOptions(r.options);
  onFormChange();
}

async function init() {
  options = await api("/api/options");
  fillMeshSelects();
  setEnvironment(options.default_environment);
  addCard({});
  $$("[data-key]").forEach(i => {
    i.addEventListener("input", onFormChange);
    if (i.tagName === "SELECT") i.addEventListener("change", onFormChange);
  });
  $("#add-source").addEventListener("click", () => { sourceRows.push(makeSourceRow({})); renderSources(); onFormChange(); });
  $("#add-object").addEventListener("click", () => { addObject({}); onFormChange(); });
  $("#add-layer").addEventListener("click", () => { addLayer({}); onFormChange(); });
  $("#manifest").addEventListener("input", () => { jsonMode = true; $("#json-mode").hidden = false; schedulePreview(); });
  $("#overwrite").addEventListener("change", () => updateRunButton());
  $("#form-reset").addEventListener("click", discardAndUseForm);
  $("#run").addEventListener("click", startRun);
  $("#cancel").addEventListener("click", cancelRun);
  $("#refresh").addEventListener("click", loadSummary);
  $("#mat-add").addEventListener("click", addMaterial);
  $("#mat-clear").addEventListener("click", clearMatForm);
  $("#plate-add").addEventListener("click", addPlate);
  $("#mat-name").addEventListener("input", updateMatAdd);
  for (const t of MAT_TABLES) {
    $("#mat-" + t).addEventListener("change", () => refreshMatTile(t));
    $("#matclear-" + t).addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); $("#mat-" + t).value = ""; refreshMatTile(t); });
    const tile = $("#tile-" + t);           // the file box itself takes a dropped file (the browser does that); this only lights it up
    for (const ev of ["dragenter", "dragover"]) tile.addEventListener(ev, () => { tile.classList.add("over"); });
    for (const ev of ["dragleave", "drop"]) tile.addEventListener(ev, () => { tile.classList.remove("over"); });
  }
  updateMatAdd();
  $("#mesh-add").addEventListener("click", addMesh);
  $("#mesh-name").addEventListener("input", updateMeshAdd);
  $("#mesh-file").addEventListener("change", refreshMeshTile);
  $("#meshclear").addEventListener("click", (e) => { e.preventDefault(); e.stopPropagation(); $("#mesh-file").value = ""; refreshMeshTile(); });
  const meshTile = $("#tile-mesh");
  for (const ev of ["dragenter", "dragover"]) meshTile.addEventListener(ev, () => { meshTile.classList.add("over"); });
  for (const ev of ["dragleave", "drop"]) meshTile.addEventListener(ev, () => { meshTile.classList.remove("over"); });
  updateMeshAdd();
  loadMaterials();
  await doPreview();
  loadSummary();
}

init().catch(e => { $("#verdict").className = "verdict err"; $("#verdict").textContent = "Could not reach the local server: " + e; });
