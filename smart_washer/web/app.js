"use strict";

const $ = id => document.getElementById(id);
const state = {
  status: null, sessions: [], device: "", washer: null, session: "", detail: null,
  view: null, discoveryAttempted: false, discovering: false, selecting: false,
  selectionEpoch: 0, recordEpoch: 0, detailEpoch: 0, recordListKey: null,
  samples: null, editor: null, latestKey: null, starting: false, refreshing: false,
};

function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}
function notice(text, error = false) {
  $("notice").textContent = text;
  $("notice").className = error ? "error" : "";
  $("notice").hidden = !text;
}
async function api(path, method = "GET", body) {
  const options = {method, headers: {"X-Washer-Action": "1"}, cache: "no-store"};
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || (typeof data.detail === "string" ? data.detail : "Request failed."));
    error.status = response.status;
    throw error;
  }
  return data;
}
async function run(fn) {
  try { await fn(); }
  catch (error) { notice(error.message, true); }
}
const recordingPath = id => "/api/recordings/" + encodeURIComponent(id);
const isRecording = s => s?.origin === "manual" && s.status === "recording";
const isManual = s => s?.origin === "manual";
const canEdit = s => isManual(s);
function activeId() {
  if (state.status?.monitor && Object.hasOwn(state.status.monitor, "activeRecordingId")) {
    return state.status.monitor.activeRecordingId || "";
  }
  return state.sessions.find(isRecording)?.id || "";
}
function recordActive(id) {
  if (state.status?.monitor) state.status.monitor.activeRecordingId = id || null;
}

function dateTime(value) {
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) ? new Date(timestamp).toLocaleString() : "Unknown time";
}
function duration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  seconds = Math.floor(seconds);
  const h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
  if (h) return h + "h " + m + "m";
  return m ? m + "m " + s + "s" : s + "s";
}
function durationBetween(start, end) {
  return duration((Date.parse(end) - Date.parse(start)) / 1000);
}
function enumLabel(value) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value !== "string") return String(value);
  const suffix = value.split(".").pop();
  const names = {
    selfclean: "Self Clean", rinseandspin: "Rinse & Spin", rinseandspinonly: "Rinse & Spin",
    bulkybedding: "Bulky Bedding", quickwash: "Quick Wash", coldwash: "Cold Wash",
    extraheavy: "Extra heavy", extrahigh: "Extra high", extralight: "Extra light",
    extralow: "Extra low", endofcycle: "End of cycle", na: "Not applicable",
  };
  return names[suffix] || suffix.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
}
function runTitle(s) {
  if (isManual(s)) return s.name || "Laundry session";
  if (s.origin === "automatic") return enumLabel(s.cycle) || "Earlier machine cycle";
  return s.name || "Earlier discovery session";
}
function statusText(s, cycle = false) {
  if (s.origin === "legacy" && s.status === "completed") return "Recorded";
  const labels = {recording: cycle ? "In progress" : "Recording", active: "In progress",
    finished: "Finished", completed: "Completed", timed_out: "Timed out", failed: "Failed",
    interrupted: "Interrupted", uncertain: "Uncertain", partial: "Partial observation"};
  return labels[s.status] || enumLabel(s.status) || "Unknown";
}
function badgeClass(s) {
  if (s.status === "recording" || s.status === "active") return "status-recording";
  if (["finished", "completed"].includes(s.status)) return "status-completed";
  return "status-attention";
}
function originText(s) {
  if (isManual(s)) return "";
  return s.origin === "automatic" ? "Earlier automatic recording" : "Earlier discovery recording";
}
function sampleCount(s) { return Number(s.sample_count) || 0; }
function gapCount(s) { return Number(s.error_count) || 0; }

function washerLabel(washer) {
  return [washer.name || "Washer", washer.model].filter(Boolean).join(" · ");
}
function applyWasher(washer) {
  const next = washer && state.status?.connected.connected ? washer.deviceId : "";
  state.device = next;
  state.washer = washer;
  const select = $("device");
  if (next && !Array.from(select.options).some(o => o.value === next)) {
    const option = node("option", washerLabel(washer)); option.value = next; select.append(option);
  }
  select.value = next;
  $("washer-model").textContent = washer ? (washer.model || washer.name) : state.status?.targetModel || "GFW510SCN2WW";
  $("source").textContent = state.status?.source === "mock" ? "Simulated" : next ? "Washer selected" : state.status?.connected.connected ? "Select washer" : "Not authorized";
  $("source").className = "pill " + (next ? "status-completed" : "status-attention");
  renderOverview();
}
function renderOverview() {
  const active = activeId();
  $("start-session").hidden = Boolean(active);
  $("start-session").disabled = !state.device || state.starting;
  $("start-session").replaceChildren(icon("record"), document.createTextNode(state.starting ? "Starting session…" : "Record laundry session"));
  $("open-active").hidden = !active;
  $("history-settings").hidden = Boolean(state.device);
  $("history-settings").textContent = state.status?.connected.connected ? "Select washer" : "Connect washer";
  const monitor = state.status?.monitor;
  $("capture-info").textContent = active ? (monitor?.message || "A session is recording in the background.") : "No washer polling until you start a recording.";
  $("settings-active").hidden = !active;
  $("disconnect").disabled = Boolean(active) || state.selecting;
  $("device").disabled = Boolean(active) || state.selecting;
  $("devices").disabled = Boolean(active) || state.discovering;
}
async function getStatus() {
  if (state.selecting) return;
  const epoch = state.selectionEpoch;
  let s;
  try { s = await api("/api/status"); }
  catch (error) {
    if (!state.selecting && epoch === state.selectionEpoch) {
      $("source").textContent = "Status unavailable";
      $("monitor-message").textContent = "Recording status unavailable. Reconnect and refresh.";
    }
    throw error;
  }
  if (state.selecting || epoch !== state.selectionEpoch) return;
  const wasConnected = state.status?.connected.connected;
  if (wasConnected !== s.connected.connected) {
    state.discoveryAttempted = false;
    $("device").replaceChildren(node("option", "Select household washer"));
    $("device").firstChild.value = "";
  }
  state.status = s;
  $("connection").textContent = s.connected.message;
  $("authorize").hidden = s.source === "mock" || !s.connected.configured;
  $("authorize").textContent = s.connected.connected ? "Reauthorize SmartHQ" : "Authorize SmartHQ";
  $("disconnect").hidden = s.source === "mock" || !s.connected.connected;
  $("selection-controls").hidden = !s.connected.connected;
  applyWasher(s.washer);
  if (state.view === "settings" && s.connected.connected && !activeId() && !state.discoveryAttempted && !state.discovering) await discover();
}
async function discover() {
  if (state.selecting || state.discovering || activeId() || !state.status?.connected.connected) return;
  state.discoveryAttempted = true;
  state.discovering = true;
  renderOverview();
  const epoch = state.selectionEpoch;
  try {
    const data = await api("/api/devices");
    if (state.selecting || epoch !== state.selectionEpoch || !state.status?.connected.connected) return;
    const select = $("device");
    select.replaceChildren(node("option", "Select household washer")); select.firstChild.value = "";
    const entries = data.devices.filter(d => typeof d.deviceId === "string");
    for (const d of entries) {
      const option = node("option", [d.deviceName || d.nickname || d.deviceType || "Washer", d.modelNumber || d.model].filter(Boolean).join(" · "));
      option.value = d.deviceId; select.append(option);
    }
    applyWasher(data.washer);
    if (data.washer && !entries.some(d => d.deviceId === data.washer.deviceId)) {
      notice("The saved washer was not returned by SmartHQ. Verify the household account.", true);
    } else if (!state.device) {
      notice(entries.length ? "Select the household washer once." : "No washers returned by SmartHQ.", !entries.length);
    }
  } finally { state.discovering = false; renderOverview(); }
}

// Session metadata belongs to the server. Keep a separate editing draft and
// send its revision with each save; a household browser never silently wins a conflict.
function draftFrom(s) {
  return {
    name: s.name || "Laundry session",
    products: (s.products || []).map(p => ({name: p.name || "", grams: p.grams === null || p.grams === undefined ? "" : String(p.grams)})),
    notes: s.notes || "",
    load_grams: String(s.load_grams ?? ""),
    load_fullness: s.load_fullness ?? "",
    prewash_odor: s.prewash_odor ?? "",
    postwash_odor: s.postwash_odor ?? "",
  };
}
const fullnessLabels = {quarter: "¼ full", half: "½ full", threequarters: "¾ full", full: "Full"};
const odorLabels = {none: "None", slight: "Slight", moderate: "Moderate", strong: "Strong"};
function optionalChoice(value, labels) {
  if (!value) return null;
  if (!Object.hasOwn(labels, value)) throw new Error("Choose one of the listed assessment values.");
  return value;
}
function validatedDraft(editor) {
  const name = editor.draft.name.trim();
  if (!name) throw new Error("Enter a session name.");
  const products = [];
  for (const p of editor.draft.products) {
    const product = p.name.trim(), grams = p.grams.trim();
    if (!product && !grams) continue;
    if (!product) throw new Error("Enter a product name for each amount.");
    if (!grams) { products.push({name: product, grams: null}); continue; }
    if (!/^(?:\d+(?:\.\d{1,6})?|\.\d{1,6})$/.test(grams) || grams.replace(".", "").length > 12) {
      throw new Error("Use nonnegative decimal grams (up to 12 digits and 6 decimal places).");
    }
    products.push({name: product, grams: grams.startsWith(".") ? "0" + grams : grams});
  }
  if (products.length > 100) throw new Error("Use at most 100 products.");
  const load = editor.draft.load_grams.trim();
  if (load && (!/^(?:\d+(?:\.\d{1,6})?|\.\d{1,6})$/.test(load) ||
      load.split(".")[0].replace(/^0+/, "").length > 6 || !/[1-9]/.test(load))) {
    throw new Error("Enter a positive dry laundry weight in grams (up to 6 whole digits and 6 decimal places), or leave it empty.");
  }
  return {
    name, products, notes: editor.draft.notes, revision: editor.revision,
    load_grams: !load ? null : load.startsWith(".") ? "0" + load : load,
    load_fullness: optionalChoice(editor.draft.load_fullness, fullnessLabels),
    prewash_odor: optionalChoice(editor.draft.prewash_odor, odorLabels),
    postwash_odor: optionalChoice(editor.draft.postwash_odor, odorLabels),
  };
}
function renderEditorRatios(editor) {
  // Only display server-derived ratios for the saved revision, not estimates
  // made from unsaved values or stale results from another browser.
  const saved = state.detail;
  const ratios = saved?.id === editor.session && saved.revision === editor.revision &&
    !editor.dirty && !editor.saving && !editor.conflict
    ? (saved.product_ratios || []).filter(r => r.grams_per_1000g != null)
    : [];
  $("editor-ratios").hidden = !ratios.length;
  const rows = $("editor-ratio-rows");
  rows.replaceChildren();
  for (const ratio of ratios) {
    const row = node("div", undefined, "ratio-row");
    row.append(node("span", ratio.name), node("span", String(ratio.grams_per_1000g) + " g"));
    rows.append(row);
  }
}
function editorStatus(editor, message = "", error = false) {
  if (state.editor !== editor) return;
  $("metadata-state").textContent = editor.conflict ? "Conflict" : editor.saving ? "Saving…" : editor.dirty ? "Unsaved" : "Saved";
  $("metadata-state").className = "small-label" + (editor.conflict || editor.dirty ? " unsaved" : "");
  $("metadata-message").textContent = message;
  $("metadata-message").hidden = !message;
  $("metadata-message").className = error ? "error" : "";
  $("metadata-reload").hidden = !editor.conflict;
  $("save-metadata").disabled = editor.conflict;
  renderEditorRatios(editor);
}
function metadataChanged(editor) {
  if (state.editor !== editor) return;
  editor.dirty = true;
  editor.version++;
  clearTimeout(editor.timer);
  if (editor.conflict) {
    editorStatus(editor, "Someone changed these details in another browser. Your unsaved entries are still here; reload the newest saved details before editing again.", true);
    return;
  }
  try { validatedDraft(editor); }
  catch (error) { editorStatus(editor, error.message, true); return; }
  editorStatus(editor);
  editor.timer = setTimeout(() => { void saveMetadata(editor); }, 500);
}
function renderProductInputs(editor) {
  const rows = $("products");
  rows.replaceChildren();
  for (const [i, product] of editor.draft.products.entries()) {
    const row = node("div", undefined, "product-row");
    const name = node("input"); name.placeholder = "Product"; name.maxLength = 120;
    name.setAttribute("aria-label", "Product " + (i + 1) + " name"); name.value = product.name;
    name.addEventListener("input", () => { product.name = name.value; metadataChanged(editor); });
    name.addEventListener("change", () => { void saveMetadata(editor); });
    const gramsWrap = node("div", undefined, "product-grams");
    const grams = node("input"); grams.type = "text"; grams.inputMode = "decimal";
    grams.placeholder = "Amount"; grams.maxLength = 14; grams.value = product.grams;
    grams.setAttribute("aria-label", "Product " + (i + 1) + " amount in grams");
    grams.addEventListener("input", () => { product.grams = grams.value; metadataChanged(editor); });
    grams.addEventListener("change", () => { void saveMetadata(editor); });
    gramsWrap.append(grams, node("span", "g"));
    const remove = node("button", "×", "remove-product"); remove.type = "button";
    remove.setAttribute("aria-label", "Remove product " + (i + 1));
    remove.onclick = () => { editor.draft.products.splice(i, 1); renderProductInputs(editor); metadataChanged(editor); void saveMetadata(editor); };
    row.append(name, gramsWrap, remove); rows.append(row);
  }
  $("add-product").disabled = editor.draft.products.length >= 100;
}
function populateEditor(editor) {
  $("session-name").value = editor.draft.name;
  $("session-notes").value = editor.draft.notes;
  $("load-grams").value = editor.draft.load_grams;
  $("load-fullness").value = editor.draft.load_fullness;
  $("prewash-odor").value = editor.draft.prewash_odor;
  $("postwash-odor").value = editor.draft.postwash_odor;
  renderProductInputs(editor);
}
function openEditor(s) {
  if (!canEdit(s)) return;
  const editor = {session: s.id, revision: s.revision, draft: draftFrom(s), dirty: false, conflict: false, version: 0, saving: null, timer: null};
  if (!editor.draft.products.length) editor.draft.products.push({name: "", grams: ""});
  state.editor = editor;
  populateEditor(editor);
  $("metadata-editor").hidden = false;
  $("save-metadata").textContent = isRecording(s) ? "Save & continue recording" : "Save details";
  editorStatus(editor);
}
function closeEditor() {
  if (state.editor) clearTimeout(state.editor.timer);
  state.editor = null;
  $("metadata-editor").hidden = true;
}
function updateEditor(s) {
  const editor = state.editor;
  if (!editor || editor.session !== s.id || editor.saving || editor.revision === s.revision) return;
  if (editor.dirty) {
    editor.conflict = true; clearTimeout(editor.timer);
    editorStatus(editor, "Session details changed in another browser. Your unsaved entries have not been overwritten.", true);
  } else {
    editor.revision = s.revision; editor.draft = draftFrom(s);
    if (!editor.draft.products.length) editor.draft.products.push({name: "", grams: ""});
    populateEditor(editor); editorStatus(editor);
  }
}
async function saveMetadata(editor, close = false) {
  if (!editor || state.editor !== editor) return true;
  clearTimeout(editor.timer);
  if (editor.saving) {
    await editor.saving;
    if (state.editor !== editor) return true;
  }
  if (editor.conflict) return false;
  if (!editor.dirty) { if (close) closeEditor(); return true; }
  let body;
  try { body = validatedDraft(editor); }
  catch (error) { editorStatus(editor, error.message, true); return false; }
  const version = editor.version, id = editor.session;
  const request = (async () => {
    try {
      const result = await api(recordingPath(id), "PUT", body);
      if (state.editor !== editor) return true;
      editor.revision = result.revision;
      editor.dirty = editor.version !== version;
      state.detailEpoch++;
      applyDetail(result);
      return true;
    } catch (error) {
      if (error.status === 409) editor.conflict = true;
      const message = editor.conflict ? "Someone saved changes first. Your entries are unsaved; reload the latest stored details before editing again." : "Could not save details: " + error.message;
      editorStatus(editor, message, true);
      return false;
    }
  })();
  editor.saving = request;
  editorStatus(editor);
  const saved = await request;
  if (editor.saving === request) editor.saving = null;
  if (state.editor !== editor) return saved;
  if (!saved) {
    // Keep the explicit failure visible when clearing the "Saving…" state.
    $("metadata-state").textContent = editor.conflict ? "Conflict" : "Unsaved";
    return false;
  }
  editorStatus(editor);
  if (editor.dirty) {
    if (close) return saveMetadata(editor, true);
    editor.timer = setTimeout(() => { void saveMetadata(editor); }, 500);
  } else if (close) closeEditor();
  return !editor.dirty;
}
async function leaveEditor() {
  const editor = state.editor;
  if (!editor) return true;
  if (await saveMetadata(editor, true)) return true;
  if (!confirm("Some session details have not been saved. Leave the editor and discard those unsaved changes? Recording is not affected.")) return false;
  closeEditor();
  return true;
}
$("session-name").oninput = () => { if (state.editor) {state.editor.draft.name = $("session-name").value; metadataChanged(state.editor);} };
$("session-name").onchange = () => { void saveMetadata(state.editor); };
$("session-notes").oninput = () => { if (state.editor) {state.editor.draft.notes = $("session-notes").value; metadataChanged(state.editor);} };
$("session-notes").onchange = () => { void saveMetadata(state.editor); };
$("load-grams").oninput = () => { if (state.editor) {state.editor.draft.load_grams = $("load-grams").value; metadataChanged(state.editor);} };
$("load-grams").onchange = () => { void saveMetadata(state.editor); };
for (const [id, field] of [["load-fullness", "load_fullness"], ["prewash-odor", "prewash_odor"], ["postwash-odor", "postwash_odor"]]) {
  $(id).onchange = () => {
    const editor = state.editor;
    if (!editor) return;
    editor.draft[field] = $(id).value;
    metadataChanged(editor);
    void saveMetadata(editor);
  };
}
$("add-product").onclick = () => {
  const editor = state.editor; if (!editor || editor.draft.products.length >= 100) return;
  editor.draft.products.push({name: "", grams: ""}); renderProductInputs(editor);
  $("products").lastElementChild?.querySelector("input")?.focus();
};
$("metadata-form").onsubmit = event => { event.preventDefault(); void saveMetadata(state.editor, true); };
$("metadata-reload").onclick = () => run(async () => {
  if (!state.editor || !confirm("Discard the unsaved entries and load the latest server-saved session details?")) return;
  closeEditor(); await loadDetails(); if (state.detail) openEditor(state.detail);
});
window.addEventListener("beforeunload", event => {
  if (state.editor?.dirty) { event.preventDefault(); event.returnValue = ""; }
});
$("edit-metadata").onclick = () => {
  if (state.editor) { $("metadata-editor").scrollIntoView({block: "start"}); return; }
  if (state.detail) { openEditor(state.detail); $("metadata-editor").scrollIntoView({block: "start"}); }
};

// History and Settings are the only tabs; a session is a drill-down within History.
function routeFromLocation() {
  const hash = location.hash.slice(1);
  if (hash === "settings") return {view: "settings", session: ""};
  if (hash.startsWith("session/")) {
    try { return {view: "history", session: decodeURIComponent(hash.slice(8))}; }
    catch { /* Fall back to History for a malformed link. */ }
  }
  return {view: "history", session: ""};
}
function pathFor(view, session) {
  return view === "settings" ? "/#settings" : session ? "/#session/" + encodeURIComponent(session) : "/";
}
async function showRoute(view, session = "", prepare = false) {
  if (state.view === view && state.session === session) {
    if (prepare && state.detail) openEditor(state.detail);
    return;
  }
  const oldView = state.view, oldSession = state.session;
  if (!await leaveEditor()) {
    history.replaceState(null, "", pathFor(oldView, oldSession));
    return;
  }
  state.detailEpoch++;
  state.recordEpoch++;
  state.view = view; state.session = session; state.detail = null; state.samples = null; state.latestKey = null;
  closeEditor(); notice("");
  $("recordings").hidden = view !== "history";
  $("settings-view").hidden = view !== "settings";
  $("history-overview").hidden = Boolean(session);
  $("detail-card").hidden = true;
  $("note-text").value = "";
  for (const button of document.querySelectorAll("[data-view]")) {
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  window.scrollTo(0, 0);
  if (view === "history") {
    await loadRecords();
    if (session && state.session === session) {
      resetSamples();
      await loadDetails();
      if (prepare && state.detail?.id === session) openEditor(state.detail);
      await loadSamples(true);
    }
  } else if (state.status?.connected.connected && !activeId() && !state.discoveryAttempted) await discover();
}
async function navigate(view, session = "", prepare = false) {
  if (state.view === view && state.session === session) return;
  history.pushState(null, "", pathFor(view, session));
  await showRoute(view, session, prepare);
}
for (const button of document.querySelectorAll("[data-view]")) button.onclick = () => run(() => navigate(button.dataset.view));
window.addEventListener("popstate", () => run(() => { const route = routeFromLocation(); return showRoute(route.view, route.session); }));
$("history-settings").onclick = $("detail-connect").onclick = () => run(() => navigate("settings"));
$("detail-back").onclick = () => run(() => navigate("history"));
$("open-active").onclick = () => run(() => { const id = activeId(); if (id) return navigate("history", id); });

async function loadRecords() {
  const epoch = ++state.recordEpoch, result = await api("/api/recordings");
  if (epoch !== state.recordEpoch) return;
  state.sessions = result.recordings || [];
  const key = JSON.stringify(state.sessions);
  if (state.recordListKey === key) return;
  state.recordListKey = key;
  renderOverview();
  const list = $("record-list");
  list.replaceChildren();
  if (!state.sessions.length) list.append(node("p", "No recorded laundry sessions yet."));
  for (const s of state.sessions) {
    const article = node("article", undefined, "history-row" + (isRecording(s) ? " active" : ""));
    const button = node("button", undefined, "history-link"); button.type = "button";
    const content = node("span", undefined, "row-text");
    content.append(node("strong", runTitle(s)));
    const time = [dateTime(s.started_at), s.ended_at ? durationBetween(s.started_at, s.ended_at) : "", originText(s)].filter(Boolean).join(" · ");
    content.append(node("span", time, "meta-line"));
    const counts = [typeof s.cycle_count === "number" ? s.cycle_count + (s.cycle_count === 1 ? " cycle" : " cycles") : "", sampleCount(s) + " snapshots", s.source === "mock" ? "Simulated" : ""].filter(Boolean);
    content.append(node("span", counts.join(" · "), "meta-line"));
    button.append(content, node("span", statusText(s), "pill " + badgeClass(s)), icon("chevron"));
    button.onclick = () => run(() => navigate("history", s.id));
    article.append(button); list.append(article);
  }
}
$("start-session").onclick = () => run(async () => {
  if (state.starting || !state.device) return;
  state.starting = true; renderOverview();
  try {
    const s = await api("/api/recordings", "POST");
    recordActive(s.id); renderOverview();
    await navigate("history", s.id, true);
  } finally { state.starting = false; renderOverview(); }
});

function renderStats(s) {
  if (!s) return;
  $("duration-label").textContent = isRecording(s) ? "Elapsed" : "Recorded span";
  const deadline = Date.parse(s.expires_at);
  const end = isRecording(s) ? new Date(Math.min(Date.now(), Number.isFinite(deadline) ? deadline : Date.now())).toISOString() : s.ended_at;
  $("elapsed").textContent = end ? durationBetween(s.started_at, end) : "—";
  $("snapshot-count").textContent = String(sampleCount(s));
  $("gap-count").textContent = String(gapCount(s));
}
function renderHealth(s) {
  const monitor = activeId() === s.id ? state.status?.monitor : null;
  const healthState = s.health_state || monitor?.state || "";
  let message = s.health_message || monitor?.message || "";
  if (!isRecording(s)) message = s.reason || (s.status === "timed_out" ? "Recording reached its 24-hour deadline." : "Recording is no longer running.");
  if (!message) message = isRecording(s) ? "Waiting for saved observations." : "Recording is no longer running.";
  $("monitor-message").textContent = message;
  const lastSuccess = s.last_successful_at || s.latestSample?.received_at || monitor?.lastSuccessfulAt;
  $("last-success").textContent = lastSuccess ? "Last successful saved snapshot: " + dateTime(lastSuccess) : "No successful snapshot has been saved.";
  const lastChecked = s.last_checked_at || monitor?.lastCheckedAt;
  $("poll-info").textContent = lastChecked ? "Last attempted capture: " + dateTime(lastChecked) : "";
  $("record-deadline").hidden = !s.expires_at;
  $("record-deadline").textContent = s.expires_at ? "24-hour deadline: " + dateTime(s.expires_at) : "";
  $("capture-health").className = "health" + (isRecording(s) && ["unavailable", "storage_unavailable", "waiting"].includes(healthState) || s.status === "timed_out" ? " attention" : "");
  $("detail-connect").hidden = !(isRecording(s) && !state.status?.connected.connected && state.status?.connected.configured);
}
function renderCycles(s) {
  const cycles = Array.isArray(s.cycles) ? s.cycles : [];
  $("cycle-title").textContent = "Detected machine cycles";
  $("cycle-empty").hidden = cycles.length > 0;
  $("cycle-empty").textContent = isManual(s) ? "No machine cycles identified yet." : "This earlier recording does not have per-cycle detection.";
  const select = $("cycle-filter");
  const selected = state.samples?.filter || "";
  const key = JSON.stringify(cycles);
  if ($("cycles").dataset.key === key && select.dataset.key === key) return;
  $("cycles").dataset.key = key; select.dataset.key = key;
  $("cycles").replaceChildren();
  select.replaceChildren(node("option", "Entire session")); select.firstChild.value = "";
  for (const [index, cycle] of cycles.entries()) {
    const id = String(cycle.id), label = enumLabel(cycle.cycle) || "Unknown cycle";
    const option = node("option", (index + 1) + ". " + label); option.value = id; select.append(option);
    const button = node("button", undefined, "cycle-item" + (["recording", "active"].includes(cycle.status) ? " active" : ""));
    button.type = "button"; button.dataset.cycle = id;
    button.setAttribute("aria-pressed", selected === id ? "true" : "false");
    const body = node("span", undefined, "cycle-body");
    body.append(node("strong", (index + 1) + ". " + label));
    const start = (cycle.start_known === false || cycle.start_known === 0 ? "First observed " : "Started ") + dateTime(cycle.started_at);
    body.append(node("span", start + (cycle.ended_at ? " · " + durationBetween(cycle.started_at, cycle.ended_at) + " observed" : "")));
    if (cycle.reason) body.append(node("span", String(cycle.reason)));
    button.append(body, node("span", statusText(cycle, true), "pill " + badgeClass(cycle)), icon("chevron"));
    button.onclick = () => run(async () => {
      await changeFilter(id);
      $("cycle-filter").scrollIntoView({block: "start"});
    });
    $("cycles").append(button);
  }
  if (selected && cycles.some(c => String(c.id) === selected)) select.value = selected;
  else select.value = "";
}
function renderMetadata(s) {
  const load = $("load-summary");
  load.hidden = !canEdit(s);
  load.replaceChildren();
  if (!load.hidden) {
    for (const [label, value] of [
      ["Dry laundry weight", s.load_grams == null ? "Not recorded" : String(s.load_grams) + " g"],
      ["Drum fullness", fullnessLabels[s.load_fullness] ?? "Not recorded"],
      ["Pre-wash odor", odorLabels[s.prewash_odor] ?? "Not recorded"],
      ["Post-wash odor", odorLabels[s.postwash_odor] ?? "Not recorded"],
    ]) {
      const row = node("div");
      row.append(node("dt", label), node("dd", value));
      load.append(row);
    }
  }
  const products = s.products || [];
  $("product-summary").replaceChildren();
  if (!products.length) $("product-summary").append(node("p", "No products entered."));
  for (const [i, product] of products.entries()) {
    const row = node("div", undefined, "product-summary-row");
    const amounts = node("div", undefined, "product-amounts");
    amounts.append(node("span", product.grams == null ? "Unknown amount" : String(product.grams) + " g", "grams"));
    const ratio = s.product_ratios?.[i];
    if (ratio?.name === product.name && ratio.grams_per_1000g != null) {
      amounts.append(node("span", String(ratio.grams_per_1000g) + " g per 1,000 g", "small-label"));
    }
    row.append(node("span", product.name), amounts);
    $("product-summary").append(row);
  }
  $("notes-summary").hidden = !s.notes;
  $("notes-summary").textContent = s.notes || "";
  $("timestamped-notes").replaceChildren();
  for (const note of s.timestampedNotes || []) {
    const li = node("li"), time = node("time", dateTime(note.created_at)), text = node("span", note.text);
    li.append(time, text); $("timestamped-notes").append(li);
  }
  $("edit-metadata").hidden = !canEdit(s);
  $("add-note-form").hidden = !canEdit(s);
  if (state.editor) $("save-metadata").textContent = isRecording(s) ? "Save & continue recording" : "Save details";
  updateEditor(s);
}

function reportedFields(payload) {
  const raw = payload?.raw;
  if (!raw || typeof raw !== "object") return {fields: [], sourceTime: null};
  const fields = [];
  const field = (label, value, enumValue = true) => {
    if (value !== null && value !== undefined && value !== "") fields.push([label, enumValue ? enumLabel(value) : String(value)]);
  };
  field("Reported presence", raw.presence);
  const services = Array.isArray(raw.services) ? raw.services : [];
  const service = services.find(s => s.serviceType === "cloud.smarthq.service.laundry.state.v1" && s.state && typeof s.state === "object");
  if (service) {
    const data = service.state;
    field("Cycle", data.cycle); field("Run status", data.runStatus);
    field("Phase", data.subCycle); field("Soil", data.laundrySoil);
    field("Temperature", data.laundryTemperature); field("Spin", data.laundrySpin); field("Rinse", data.laundryRinse);
    if (data.timeRemaining !== undefined && data.timeRemaining !== null) {
      const unit = service.config?.timeRemainingUnits?.split(".").pop();
      const remaining = Number(data.timeRemaining);
      const formatted = unit === "seconds" && Number.isFinite(remaining) && remaining >= 0 ? duration(remaining) :
        unit ? data.timeRemaining + " " + unit : data.timeRemaining + " (unit not reported)";
      field("Reported remaining", formatted, false);
    }
  }
  return {fields, sourceTime: service?.lastStateTime};
}
function renderLatest(s) {
  const latest = s.latestSample;
  const key = latest ? String(latest.id) + ":" + latest.received_at : "";
  if (state.latestKey === key) return;
  state.latestKey = key;
  $("latest-fields").replaceChildren();
  $("latest-snapshot").hidden = !latest;
  $("latest-receipt").textContent = latest ? "Snapshot received: " + dateTime(latest.received_at) : "No saved snapshots yet.";
  $("latest-source").textContent = "";
  if (!latest) { $("latest-json").textContent = ""; return; }
  const {fields, sourceTime} = reportedFields(latest.payload);
  for (const [name, value] of fields) {
    const row = node("div"); row.append(node("dt", name), node("dd", value)); $("latest-fields").append(row);
  }
  if (sourceTime) {
    const age = (Date.parse(latest.received_at) - Date.parse(sourceTime)) / 1000;
    $("latest-source").textContent = "Washer-reported state time: " + dateTime(sourceTime) +
      (Number.isFinite(age) && age >= 0 ? " (" + duration(age) + " before receipt)" : "");
  } else $("latest-source").textContent = "Washer-reported state time unavailable.";
  if ($("latest-snapshot").open) showLatestJson(latest);
  else $("latest-json").textContent = "";
}
function showLatestJson(latest) {
  const pre = $("latest-json"), position = pre.scrollTop;
  pre.textContent = JSON.stringify(latest.payload, null, 2);
  pre.scrollTop = position;
}
$("latest-snapshot").addEventListener("toggle", () => {
  if ($("latest-snapshot").open && state.detail?.latestSample) showLatestJson(state.detail.latestSample);
});

function applyDetail(s) {
  if (state.session !== s.id) return;
  state.detail = s;
  $("detail-card").hidden = false;
  $("detail-title").textContent = runTitle(s);
  $("detail-status").textContent = statusText(s);
  $("detail-status").className = "pill " + badgeClass(s);
  const timing = (s.origin === "automatic" && !s.start_known ? "First observed " : "Started ") + dateTime(s.started_at) +
    (s.ended_at ? " · Recorded until " + dateTime(s.ended_at) : "");
  $("record-meta").textContent = [timing, originText(s), s.source === "mock" ? "Simulated data" : ""].filter(Boolean).join(" · ");
  $("record-finish").hidden = !isRecording(s);
  $("record-delete").hidden = s.status === "recording";
  renderStats(s); renderHealth(s); renderCycles(s); renderMetadata(s); renderLatest(s);
}
async function loadDetails() {
  if (!state.session) return;
  const id = state.session, epoch = ++state.detailEpoch;
  let s;
  try { s = await api(recordingPath(id)); }
  catch (error) {
    if (error.status === 404 && state.session === id) { await navigate("history"); notice("This recording no longer exists.", true); return; }
    throw error;
  }
  if (state.session !== id || epoch !== state.detailEpoch) return;
  applyDetail(s);
}

// Raw observations are paginated. Append new rows by cursor when at the end
// rather than replacing the whole list; opened rows and scroll position survive.
function resetSamples(filter = "") {
  state.samples = {session: state.session, filter, cursor: 0, hasMore: true, initialized: false, busy: false, count: 0, previous: null, ids: new Set()};
  $("record-detail").replaceChildren();
  $("cycle-filter").value = filter;
  $("sample-status").textContent = "Loading observations…";
  $("load-more-samples").hidden = true;
}
async function changeFilter(filter) {
  if (!state.session) return;
  resetSamples(filter);
  for (const button of $("cycles").querySelectorAll("[data-cycle]")) button.setAttribute("aria-pressed", button.dataset.cycle === filter ? "true" : "false");
  await loadSamples(true);
}
$("cycle-filter").onchange = () => run(() => changeFilter($("cycle-filter").value));
$("load-more-samples").onclick = () => run(() => loadSamples(true));
function flatten(value) {
  const out = new Map(), stack = [["", value]];
  while (stack.length) {
    const [path, item] = stack.pop();
    if (item !== null && typeof item === "object" && Object.keys(item).length) {
      for (const [key, child] of Object.entries(item)) stack.push([path ? (Array.isArray(item) ? path + "[" + key + "]" : path + "." + key) : key, child]);
    } else out.set(path || "(root)", JSON.stringify(item));
  }
  return out;
}
function changesBetween(previous, current) {
  if (!previous || !current) return null;
  const changes = [];
  for (const [key, value] of current) {
    if (previous.get(key) !== value) changes.push([key, previous.get(key), value]);
  }
  for (const [key, value] of previous) {
    if (!current.has(key)) changes.push([key, value, undefined]);
  }
  return changes;
}
function sampleRow(sample, pager) {
  const item = node("details"), kind = sample.kind === "error" ? "Capture gap" : sample.kind === "event" ? "Event" : "Snapshot";
  const fields = sample.kind === "error" ? null : flatten(sample.payload?.raw ?? sample.payload);
  const changes = changesBetween(pager.previous, fields);
  pager.previous = fields || pager.previous;
  const changedLabel = changes ? " · " + (changes.length ? changes.length + (changes.length === 1 ? " changed field" : " changed fields") : "No field changes") : "";
  const summary = node("summary", kind + " · " + dateTime(sample.received_at) + changedLabel);
  item.append(summary);
  let built = false;
  item.addEventListener("toggle", () => {
    if (!item.open || built) return;
    built = true;
    if (sample.kind === "error") {
      item.append(node("p", sample.payload?.error || "Capture error; no successful snapshot was saved.", "sample-gap"));
    } else {
      const {sourceTime} = reportedFields(sample.payload);
      if (sourceTime) item.append(node("p", "Washer-reported state time: " + dateTime(sourceTime)));
      if (changes?.length) {
        const list = node("ul", undefined, "field-changes");
        for (const [path, before, after] of changes) {
          const li = node("li"); li.append(node("strong", path));
          li.append(node("code", (before ?? "(absent)") + " → " + (after ?? "(absent)")));
          list.append(li);
        }
        const changeDetails = node("details");
        changeDetails.append(node("summary", "View changed fields"), list);
        item.append(changeDetails);
      } else if (!changes) item.append(node("p", "No earlier loaded snapshot to compare."));
    }
    item.append(node("p", "Raw observation"), node("pre", JSON.stringify(sample.payload, null, 2)));
  });
  return item;
}
async function loadSamples(force = false) {
  const pager = state.samples;
  if (!pager || pager.busy || (pager.initialized && pager.hasMore && !force)) return;
  pager.busy = true;
  $("load-more-samples").disabled = true;
  const query = new URLSearchParams({after: String(pager.cursor), limit: "100"});
  if (pager.filter) query.set("cycle_id", pager.filter);
  try {
    const data = await api(recordingPath(pager.session) + "/samples?" + query);
    if (state.samples !== pager) return;
    const fragment = document.createDocumentFragment();
    for (const sample of data.samples || []) {
      if (pager.ids.has(sample.id)) continue;
      pager.ids.add(sample.id);
      pager.count++;
      fragment.append(sampleRow(sample, pager));
    }
    $("record-detail").append(fragment);
    pager.cursor = data.nextCursor;
    pager.hasMore = Boolean(data.hasMore);
    pager.initialized = true;
    $("sample-status").textContent = pager.count ? pager.count + (pager.count === 1 ? " saved observation shown" : " saved observations shown") + (pager.hasMore ? " · more available" : "") + "." : "No observations saved" + (pager.filter ? " for this cycle." : " yet.");
    $("load-more-samples").hidden = !pager.hasMore;
  } catch (error) {
    if (state.samples === pager) $("sample-status").textContent = "Could not load observations: " + error.message;
    throw error;
  } finally {
    pager.busy = false;
    if (state.samples === pager) $("load-more-samples").disabled = false;
  }
}
$("record-export").onclick = () => {
  if (!state.session) return;
  window.location.assign(recordingPath(state.session) + "/export");
};
$("record-finish").onclick = () => run(async () => {
  const id = state.session;
  if (!isRecording(state.detail) || !confirm("Finish recording this laundry session? This only stops data capture. It does not stop or change the physical washer.")) return;
  if (!await leaveEditor()) return;
  $("record-finish").disabled = true;
  try {
    await api(recordingPath(id) + "/finish", "POST");
    recordActive(null); renderOverview();
    if (state.session === id) {
      await loadDetails(); await loadSamples(false);
    }
    await loadRecords();
    notice("Recording finished. The washer was not changed.");
  } finally { $("record-finish").disabled = false; }
});
$("record-delete").onclick = () => run(async () => {
  const id = state.session;
  if (!id || isRecording(state.detail) || !confirm("Permanently delete this recording, its notes, and all saved observations?")) return;
  if (!await leaveEditor()) return;
  await api(recordingPath(id), "DELETE");
  if (state.session === id) await navigate("history");
  notice("Recording deleted.");
});
$("add-note-form").onsubmit = event => {
  event.preventDefault();
  void run(async () => {
    const id = state.session, text = $("note-text").value.trim();
    if (!id || !text) return;
    $("add-note").disabled = true;
    try {
      const result = await api(recordingPath(id) + "/notes", "POST", {text});
      if (state.session === id) {
        state.detailEpoch++; applyDetail(result);
        if ($("note-text").value.trim() === text) $("note-text").value = "";
      }
    } finally { $("add-note").disabled = false; }
  });
};
$("devices").onclick = () => run(discover);
$("authorize").onclick = () => run(async () => {
  const response = await api("/api/auth/begin", "POST");
  window.location.assign(response.url);
});
$("device").onchange = () => run(async () => {
  const id = $("device").value;
  if (!id || activeId() || state.selecting) { $("device").value = state.device; return; }
  state.selecting = true; state.selectionEpoch++; renderOverview();
  try {
    const result = await api("/api/washer", "PUT", {device_id: id});
    state.status.washer = result.washer;
    applyWasher(result.washer);
    notice("Household washer selected.");
  } finally {
    state.selecting = false; renderOverview();
    await getStatus();
  }
});
$("disconnect").onclick = () => run(async () => {
  if (activeId() || !confirm("Disconnect SmartHQ for the whole household? Saved recordings are kept.")) return;
  state.selecting = true; state.selectionEpoch++; renderOverview();
  try {
    await api("/api/auth/disconnect", "POST");
    state.discoveryAttempted = false;
    notice("SmartHQ disconnected.");
  } finally {
    state.selecting = false; renderOverview();
    await getStatus();
  }
});

// These status/history reads are local; the server owns the recording and its
// capture schedule. A closed or sleeping phone has no bearing on collection.
async function refresh() {
  if (state.refreshing) return;
  state.refreshing = true;
  try {
    try { await getStatus(); } catch (error) { notice("Could not refresh washer status: " + error.message, true); }
    if (state.view === "history") {
      if (state.session) {
        await loadDetails();
        if (state.samples) await loadSamples(false);
      } else await loadRecords();
    }
  } finally { state.refreshing = false; }
}
$("reload-records").onclick = () => run(refresh);
window.addEventListener("hashchange", () => run(() => { const route = routeFromLocation(); return showRoute(route.view, route.session); }));
window.addEventListener("focus", () => { void run(refresh); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) void run(refresh); });
setInterval(() => { if (!document.hidden) void run(refresh); }, 5000);
setInterval(() => { if (!document.hidden && isRecording(state.detail)) renderStats(state.detail); }, 1000);

void run(async () => {
  const auth = new URLSearchParams(location.search).get("auth");
  if (auth) history.replaceState(null, "", "/#settings");
  const route = routeFromLocation();
  try { await getStatus(); } catch (error) { notice("Could not refresh washer status: " + error.message, true); }
  await showRoute(route.view, route.session);
  if (auth) notice(auth === "success" ? "SmartHQ authorization succeeded." : "SmartHQ authorization failed. Try again.", auth !== "success");
});
