// The face tuner: sliders per mood that preview on the avatar (in the desktop
// window or the full page) and save to data/avatar-faces.yaml. All the work is
// on the server (secretary/server.py, /api/faces); this page only draws.

const $ = (id) => document.getElementById(id);
const MOODS = ["happy", "surprised", "sad", "relaxed"]; // neutral is the resting face
const api = (path, opts = {}) =>
  fetch(`/api/faces${path}`, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body && JSON.stringify(opts.body),
  }).then(async (r) => {
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    return r.json();
  });

let presets = [];
let has = null; // the model's expression names, or null if unknown
let talking = false;
let active = null; // the mood being previewed
const cards = {}; // mood -> { el, mix, talk_scale, saved }

async function init() {
  const data = await api("");
  presets = data.presets;
  has = data.model_expressions && new Set(data.model_expressions);
  $("file").textContent = data.file;
  showModel(data.model_expressions);
  mouthCard(data.lip_sync, data.mouth_shapes);
  for (const mood of MOODS) $("cards").append(card(mood, data.moods[mood]));
  // The avatar may still be loading: check again until it reports in.
  if (!has) setTimeout(refreshModel, 2000);
}

async function refreshModel() {
  const data = await api("");
  if (!data.model_expressions) return setTimeout(refreshModel, 2000);
  has = new Set(data.model_expressions);
  showModel(data.model_expressions);
  for (const c of Object.values(cards)) markMissing(c);
}

function showModel(names) {
  const el = $("model");
  if (!names) {
    el.textContent = "Waiting for the avatar… (open her window or the full page)";
    return;
  }
  const missing = presets.filter((p) => !names.includes(p));
  const extra = names.filter((n) => !isPresetOrMotion(n));
  el.textContent = `This model has: ${presets.filter((p) => names.includes(p)).join(", ") || "none of the moods"}.`;
  if (missing.length) {
    const w = document.createElement("span");
    w.className = "warn";
    w.textContent = ` Missing: ${missing.join(", ")} (those sliders do nothing).`;
    el.append(w);
  }
  if (extra.length) el.append(` Extra (not usable in moods yet): ${extra.join(", ")}.`);
}

// Lip sync, blinking and gaze are driven by the app, not by moods.
function isPresetOrMotion(n) {
  return presets.includes(n) || n === "neutral" ||
    ["aa", "ih", "ou", "ee", "oh", "blink", "blinkLeft", "blinkRight",
     "lookUp", "lookDown", "lookLeft", "lookRight"].includes(n);
}

function card(mood, view) {
  const el = document.createElement("section");
  el.className = "card";
  el.innerHTML = `<header><h2></h2><span class="badge"></span></header>`;
  el.querySelector("h2").textContent = mood;
  const c = { el, mood, mix: { ...view.faces }, talk_scale: view.talk_scale, tuned: view.tuned, rows: {} };
  cards[mood] = c;

  for (const p of presets) {
    c.rows[p] = slider(el, p, c.mix[p] ?? 0, (v) => { c.mix[p] = v; changed(c); });
  }
  const talkRow = slider(el, "while talking ×", c.talk_scale, (v) => { c.talk_scale = v; changed(c); });
  talkRow.row.classList.add("talk");
  talkRow.row.title = "How strong the face is while she speaks, as a share of the above. Smiles that open the mouth fight lip sync.";

  const actions = document.createElement("div");
  actions.className = "actions";
  actions.innerHTML = `<button class="primary save">Save</button><button class="reset">Back to default</button><code class="yaml"></code>`;
  el.append(actions);
  c.save = actions.querySelector(".save");
  c.reset = actions.querySelector(".reset");
  c.yaml = actions.querySelector(".yaml");
  c.save.onclick = () => save(c);
  c.reset.onclick = () => reset(c);
  el.addEventListener("pointerdown", () => preview(c));
  el.addEventListener("focusin", () => preview(c));

  c.saved = snapshot(c);
  c.yaml.textContent = `${mood}: ${view.yaml}`;
  markMissing(c);
  refresh(c);
  return el;
}

function slider(parent, label, value, onInput) {
  const row = document.createElement("label");
  row.className = "row";
  row.innerHTML = `<span></span><input type="range" min="0" max="1" step="0.01"><output></output>`;
  row.querySelector("span").textContent = label;
  const input = row.querySelector("input");
  const out = row.querySelector("output");
  const set = (v) => { input.value = v; out.textContent = Number(v).toFixed(2); };
  set(value);
  input.addEventListener("input", () => { out.textContent = Number(input.value).toFixed(2); onInput(Number(input.value)); });
  parent.append(row);
  return { row, set };
}

function markMissing(c) {
  for (const [p, r] of Object.entries(c.rows)) {
    const off = has && !has.has(p);
    r.row.classList.toggle("off", !!off);
    r.row.title = off ? `This model has no "${p}" expression.` : "";
  }
}

const snapshot = (c) => JSON.stringify([presets.map((p) => +(c.mix[p] ?? 0).toFixed(2)), +c.talk_scale.toFixed(2)]);

function refresh(c) {
  const dirty = snapshot(c) !== c.saved;
  const badge = c.el.querySelector(".badge");
  badge.textContent = dirty ? "unsaved changes" : c.tuned ? "tuned for this model" : "persona default";
  badge.classList.toggle("dirty", dirty);
  c.save.disabled = !dirty;
  c.reset.disabled = !c.tuned && !dirty;
}

function changed(c) {
  refresh(c);
  preview(c);
}

let pending = null;
function preview(c) {
  if (active !== c) {
    active?.el.classList.remove("active");
    active = c;
    c.el.classList.add("active");
  }
  // At most one request in flight; the latest slider value wins.
  if (pending) { pending.again = true; return; }
  pending = { again: false };
  api("/preview", { method: "POST", body: body(c, { talking }) })
    .catch((e) => console.warn(e))
    .finally(() => {
      const again = pending.again;
      pending = null;
      if (again) preview(active);
    });
}

const body = (c, extra = {}) => ({ mix: c.mix, talk_scale: c.talk_scale, ...extra });

async function save(c) {
  try {
    const view = await api(`/${c.mood}`, { method: "PUT", body: body(c) });
    apply(c, view);
  } catch (e) {
    alertIn(c, `Not saved: ${e.message}`);
  }
}

async function reset(c) {
  const view = await api(`/${c.mood}`, { method: "DELETE" });
  apply(c, view);
  preview(c);
}

function apply(c, view) {
  c.mix = { ...view.faces };
  c.talk_scale = view.talk_scale;
  c.tuned = view.tuned;
  for (const p of presets) c.rows[p].set(c.mix[p] ?? 0);
  c.el.querySelectorAll(".row.talk input")[0].value = c.talk_scale;
  c.el.querySelector(".row.talk output").textContent = c.talk_scale.toFixed(2);
  c.saved = snapshot(c);
  c.yaml.textContent = `${c.mood}: ${view.yaml}`;
  refresh(c);
}

function alertIn(c, text) {
  c.yaml.textContent = text;
}

for (const b of $("mode").querySelectorAll("button")) {
  b.onclick = () => {
    talking = b.dataset.talking === "1";
    for (const o of $("mode").querySelectorAll("button")) o.classList.toggle("on", o === b);
    if (active) preview(active);
  };
}

// Lip sync: how wide her mouth opens, how much it changes shape per vowel, and
// how firmly her lips close at rest. Moving a slider switches the preview to
// Talking or Quiet, whichever it shows in.
const LIP_DEFAULT = { strength: 1, shapes: 1, closed: 0, closed_talking: 0, closed_moods: 0.5 };
function mouthCard(saved, shapesAvailable) {
  const el = $("mouth");
  const m = { saved: { ...saved }, now: { ...saved } };
  $("mouth-note").textContent = shapesAvailable
    ? "Her mouth shape follows each sound (a, i, u, e, o, and closed lips for m/b/p)."
    : "Her voice model doesn't report sound timings, so she only uses the open \"a\" shape. " +
      "Switch to the timestamped Kokoro model to get the other shapes (docs/lip-sync.md).";
  const actions = el.querySelector(".actions");
  const rows = {
    strength: slider(el, "opening", m.now.strength, (v) => set("strength", v)),
    shapes: slider(el, "vowel shapes", m.now.shapes, (v) => set("shapes", v)),
    closed: slider(el, "lips closed", m.now.closed, (v) => set("closed", v, false)),
    closed_talking: slider(el, "closed between words", m.now.closed_talking, (v) => set("closed_talking", v)),
    closed_moods: slider(el, "closed under moods", m.now.closed_moods, (v) => set("closed_moods", v, false)),
  };
  rows.strength.row.querySelector("input").max = 2;
  rows.strength.row.title = "How wide her mouth opens for a given loudness (1 = as before).";
  rows.shapes.row.title = "0 = the open \"a\" for every sound (the old look); 1 = full vowel shapes.";
  rows.closed.row.title = "Holds the model's \"neutral\" face while she's quiet, which closes parted lips on VRoid models (0 = off).";
  rows.closed_talking.row.title = "The same while she talks: it closes her lips between words and lets go as her mouth opens.";
  rows.closed_moods.row.title = "How much of it stays while a mood is showing (0 = the mood's own mouth, 1 = all of it). Pick a mood above to check.";
  el.append(actions);
  const save = actions.querySelector(".save"), reset = actions.querySelector(".reset");
  const badge = el.querySelector(".badge");
  const refreshMouth = () => {
    const dirty = JSON.stringify(m.now) !== JSON.stringify(m.saved);
    const isDefault = JSON.stringify(m.saved) === JSON.stringify(LIP_DEFAULT);
    badge.textContent = dirty ? "unsaved changes" : isDefault ? "default" : "tuned for this model";
    badge.classList.toggle("dirty", dirty);
    save.disabled = !dirty;
    reset.disabled = !dirty && isDefault;
  };
  const lipPreview = (talk) => {
    talkingMode(talk);
    fetch("/api/lip-sync/preview", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(m.now) });
  };
  function set(key, v, talk = true) { m.now[key] = v; refreshMouth(); lipPreview(talk); }
  save.onclick = async () => {
    const r = await fetch("/api/lip-sync", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(m.now) });
    if (r.ok) { m.saved = await r.json(); m.now = { ...m.saved }; refreshMouth(); }
  };
  reset.onclick = () => {
    m.now = { ...LIP_DEFAULT };
    for (const [k, v] of Object.entries(LIP_DEFAULT)) rows[k].set(v);
    save.onclick();
  };
  refreshMouth();
}

// Switch the Quiet/Talking toggle from code, previewing the active mood's face
// (or, with no mood picked yet, a plain face) with the mouth moving.
function talkingMode(on) {
  if (talking === on && active) return;
  talking = on;
  for (const o of $("mode").querySelectorAll("button")) o.classList.toggle("on", (o.dataset.talking === "1") === on);
  if (active) preview(active);
  else api("/preview", { method: "POST", body: { mix: {}, talk_scale: 0.5, talking } });
}

// Closing the tuner puts her face back.
addEventListener("pagehide", () => navigator.sendBeacon("/api/faces/preview/end"));

init().catch((e) => { $("model").textContent = `Couldn't reach the app: ${e.message}`; });
