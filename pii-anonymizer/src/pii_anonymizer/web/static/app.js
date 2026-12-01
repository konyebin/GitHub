"use strict";
// Uploaded documents are untrusted: every value is inserted with textContent, never as HTML.

const CATEGORIES = ["NAME", "EMAIL", "PHONE", "LINKEDIN"];
const ROW_PAGE = 500;

const state = {
  job: null,
  files: [],            // entries from the server
  selected: "all",      // "all" or a file id
  categories: new Set(CATEGORIES),
  search: "",
  sort: { key: null, desc: false },
  limit: ROW_PAGE,
  mask: false,
  statuses: new Set(["anonymized", "kept"]),
  selected_rows: new Set(),   // phrases ticked in the table (lowercased)
  pending: new Map(),         // phrase (lowercased) -> { phrase, action: "allow" | "anonymize", category }
  extensions: [],
  queue: [],            // files being uploaded: { name, stage: "queued" | "working" }
  busy: false,
};

const $ = (id) => document.getElementById(id);

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v);
  }
  for (const kid of kids) if (kid != null) el.append(kid);
  return el;
}

// ---------------------------------------------------------------- masking (on screen only)

function maskValue(cat, v) {
  if (cat === "EMAIL" && v.includes("@")) { const i = v.indexOf("@"); return v.slice(0, 1) + "***" + v.slice(i); }
  if (cat === "PHONE") { const d = v.replace(/\D/g, ""); return "*".repeat(Math.max(d.length - 4, 0)) + d.slice(-4); }
  if (cat === "LINKEDIN") { const t = v.replace(/\/+$/, ""); const i = t.lastIndexOf("/"); return i >= 0 ? t.slice(0, i + 1) + "***" : v.slice(0, 1) + "***"; }
  if (cat === "NAME") return v.split(/\s+/).map((w) => w.slice(0, 1) + "*".repeat(Math.max(w.length - 1, 0))).join(" ");
  return v.slice(0, 1) + "*".repeat(Math.max(v.length - 1, 0));
}
const shown = (f) => (state.mask ? maskValue(f.category, f.original) : f.original);

// ---------------------------------------------------------------- upload

async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).error || msg; } catch (_) { /* not json */ }
    throw new Error(msg);
  }
  return r.json();
}

function showProgress(done, total, label) {
  $("progress").hidden = false;
  $("progress").textContent = label;
  const bar = $("bar");
  bar.hidden = false;
  if (total == null) { bar.removeAttribute("value"); return; }  // indeterminate: the work is one step we cannot measure
  bar.max = Math.max(total, 1);
  bar.value = done;
}

function hideProgress() {
  $("progress").hidden = true;
  $("bar").hidden = true;
}

function plural(n, word) { return `${n} ${word}${n === 1 ? "" : "s"}`; }

function banner(msg) {
  const b = $("banner");
  b.textContent = msg || "";
  b.hidden = !msg;
}

async function ensureJob() {
  if (!state.job) state.job = (await api("/api/jobs", { method: "POST" })).job;
  return state.job;
}

// A new upload can link a resume to a spreadsheet (or break a link), so the server also sends every file again:
// take that list as the truth. Entries for failed uploads (negative ids) are kept as they are.
function mergeFiles(res) {
  if (!res.all) { state.files.push(...res.files); return; }
  state.files = [...state.files.filter((f) => f.id < 0), ...res.all];
}

async function handleFiles(fileList) {
  const files = Array.from(fileList);
  if (!files.length || state.busy) return;
  state.busy = true;
  banner("");
  toast("");
  for (const f of state.files) delete f.stage;
  const queued = files.map((f) => ({ name: f.name, stage: "queued" }));
  state.queue.push(...queued);
  renderDecideBar();
  render();
  let failed = 0;
  try {
    const job = await ensureJob();
    for (let i = 0; i < files.length; i++) {
      const f = files[i], q = queued[i];
      q.stage = "working";
      showProgress(i, files.length, `Processing file ${i + 1} of ${files.length}: ${f.name}`);
      render();
      const body = new FormData();
      body.append("files", f, f.name);
      try {
        const res = await api(`/api/jobs/${job}/files`, { method: "POST", body });
        mergeFiles(res);
        if (res.files.some((x) => x.status === "error")) failed++;
      } catch (e) {
        failed++;
        state.files.push({ id: -1 - state.files.length, name: f.name, status: "error", output_name: "", counts: {}, notes: [String(e.message)], findings: [] });
      }
      state.queue = state.queue.filter((x) => x !== q);
      showProgress(i + 1, files.length, `Processed ${i + 1} of ${files.length}`);
      render();
    }
    toast(failed ? `Done loading: ${plural(files.length, "file")} processed, ${failed} with a problem (see the file list).` : `Done loading: ${plural(files.length, "file")} processed. Nothing more is running.`, failed ? "err" : "ok");
  } catch (e) {
    banner(`Could not process files: ${e.message}`);
  } finally {
    state.queue = state.queue.filter((x) => !queued.includes(x));
    hideProgress();
    state.busy = false;
    $("picker").value = "";
    render();
  }
}

async function handleInputFolder() {
  if (state.busy) return;
  state.busy = true;
  banner("");
  try {
    const job = await ensureJob();
    toast("");
    showProgress(0, null, "Processing every file in the input folder (this can take a while for many files)...");
    const res = await api(`/api/jobs/${job}/from-input-folder`, { method: "POST" });
    mergeFiles(res);
    render();
    if (!res.files.length) banner("No supported files found in the input folder.");
    else toast(`Done loading: ${plural(res.files.length, "file")} processed from the input folder.`, "ok");
  } catch (e) {
    banner(`Could not read the input folder: ${e.message}`);
  } finally {
    hideProgress();
    state.busy = false;
    render();
  }
}

// ---------------------------------------------------------------- rendering

function allFindings() {
  const rows = [];
  for (const f of state.files) {
    for (const fd of f.findings) rows.push({ ...fd, status: "anonymized", file: f.name, fileId: f.id });
    for (const kd of f.kept || []) rows.push({ category: kd.category, original: kd.original, location: kd.location, placeholder: "kept (not anonymized)", detector: kd.reason_text, reason: kd.reason, status: "kept", file: f.name, fileId: f.id });
  }
  return rows;
}

function visibleRows() {
  let rows = allFindings();
  if (state.selected !== "all") rows = rows.filter((r) => r.fileId === state.selected);
  rows = rows.filter((r) => state.categories.has(r.category) && state.statuses.has(r.status));
  const q = state.search.trim().toLowerCase();
  if (q) rows = rows.filter((r) => [r.original, r.file, r.location, r.category, r.detector, r.placeholder].some((s) => s.toLowerCase().includes(q)));
  const { key, desc } = state.sort;
  if (key) rows.sort((a, b) => (key === "original" ? shown(a).localeCompare(shown(b)) : String(a[key]).localeCompare(String(b[key]), undefined, { numeric: true })) * (desc ? -1 : 1));
  return rows;
}

function renderCards() {
  const everything = allFindings();
  const all = everything.filter((r) => r.status === "anonymized");
  const keptN = everything.length - all.length;
  const counts = Object.fromEntries(CATEGORIES.map((c) => [c, all.filter((r) => r.category === c).length]));
  const processed = state.files.filter((f) => f.status === "anonymized" || f.status === "clean").length;
  const cards = [["Files", state.files.length], ["Anonymized", processed], ["Items removed", all.length], ["Kept (not anonymized)", keptN], ...CATEGORIES.map((c) => [c[0] + c.slice(1).toLowerCase(), counts[c]])];
  $("cards").replaceChildren(...cards.map(([lbl, num]) => h("div", { class: "card" }, h("div", { class: "num", text: String(num) }), h("div", { class: "lbl", text: lbl }))));
}

function renderFileList() {
  const total = allFindings().filter((r) => r.status === "anonymized").length;
  const items = [fileItem({ id: "all", name: "All files", status: null, counts: {}, findings: { length: total }, kept: [], output_name: "", notes: [] })];
  for (const f of state.files) items.push(fileItem(f));
  for (const q of state.queue) items.push(queueItem(q));
  $("fileList").replaceChildren(...items);
}

const STAGE_TEXT = { queued: "waiting", working: "working...", done: "done" };

function queueItem(q) {
  return h("li", { class: "file waiting" },
    h("div", { class: "row1" }, h("span", { class: "fname", text: q.name }), h("span", { class: `badge ${q.stage}`, text: STAGE_TEXT[q.stage] })));
}

function fileItem(f) {
  const active = state.selected === f.id;
  const row1 = h("div", { class: "row1" }, h("span", { class: "fname", text: f.name }), f.status ? h("span", { class: `badge ${f.status}`, text: f.status }) : null);
  if (f.stage) row1.append(h("span", { class: `badge ${f.stage}`, text: STAGE_TEXT[f.stage] }));
  const row2 = h("div", { class: "row2" }, h("span", { text: `${f.findings.length} item${f.findings.length === 1 ? "" : "s"}` }));
  if ((f.kept || []).length) row2.append(h("span", { class: "pill kept", text: `kept ${f.kept.length}` }));
  if (f.linked) row2.append(h("span", { class: "pill linked", title: "Names in this file are linked to another file of this session: both say [CANDIDATE N] with the same N", text: "linked" }));
  for (const [cat, n] of Object.entries(f.counts || {})) row2.append(h("span", { class: `pill ${cat}`, text: `${cat.toLowerCase()} ${n}` }));
  if (f.output_name && state.job && f.id >= 0) row2.append(h("a", { class: "dl", href: "#", title: "Show this file in the anonymized files folder", onclick: (e) => { e.preventDefault(); e.stopPropagation(); reveal(f.id); }, text: "show in folder" }));
  if (f.output_name && state.job && f.id >= 0) row2.append(h("a", { class: "dl", href: `/api/jobs/${state.job}/files/${f.id}/download`, title: f.output_name, onclick: (e) => e.stopPropagation(), text: "download" }));
  return h("li", { class: `file${active ? " active" : ""}`, onclick: () => select(f.id) }, row1, row2);
}

function renderStatusChips() {
  const rows = allFindings().filter((r) => state.selected === "all" || r.fileId === state.selected);
  $("statusChips").replaceChildren(...["anonymized", "kept"].map((st) => {
    const n = rows.filter((r) => r.status === st).length;
    return h("button", { class: `chip${state.statuses.has(st) ? " on" : ""}`, type: "button", onclick: () => { state.statuses.has(st) ? state.statuses.delete(st) : state.statuses.add(st); state.limit = ROW_PAGE; renderDetail(); renderStatusChips(); renderChips(); }, text: `${st} ${n}` });
  }));
}

function renderChips() {
  const rows = allFindings().filter((r) => (state.selected === "all" || r.fileId === state.selected) && state.statuses.has(r.status));
  $("chips").replaceChildren(...CATEGORIES.map((c) => {
    const n = rows.filter((r) => r.category === c).length;
    return h("button", { class: `chip${state.categories.has(c) ? " on" : ""}`, type: "button", onclick: () => { state.categories.has(c) ? state.categories.delete(c) : state.categories.add(c); state.limit = ROW_PAGE; renderDetail(); renderChips(); } , text: `${c.toLowerCase()} ${n}` });
  }));
}

function renderDetail() {
  const sel = state.selected === "all" ? null : state.files.find((f) => f.id === state.selected);
  $("detailTitle").textContent = sel ? sel.name : "All files";
  $("detailMeta").textContent = sel && sel.output_name ? `saved as ${sel.output_name}` : "";
  const notes = sel ? sel.notes : state.files.flatMap((f) => f.notes.map((n) => `${f.name}: ${n}`));
  $("notes").replaceChildren(...notes.map((n) => h("div", { class: `note${sel && sel.status === "error" ? " err" : ""}`, text: n })));
  $("thFile").hidden = !!sel;

  const rows = visibleRows();
  const page = rows.slice(0, state.limit);
  $("rows").replaceChildren(...page.map((r) => {
    const tr = h("tr", { class: r.status === "kept" ? "kept" : "" });
    const pk = r.original.toLowerCase();
    tr.append(h("td", { class: "chk" }, h("input", {
      type: "checkbox", "aria-label": `Select ${shown(r)}`,
      checked: state.selected_rows.has(pk) ? "" : null,
      onchange: (e) => { e.target.checked ? state.selected_rows.add(pk) : state.selected_rows.delete(pk); renderDecideBar(); renderDetail(); },
    })));
    if (!sel) tr.append(h("td", { class: "file", text: r.file }));
    tr.append(
      h("td", {}, h("span", { class: `pill ${r.category}`, text: r.category.toLowerCase() })),
      h("td", { class: "val", text: shown(r) }),
      statusCell(r),
      h("td", { class: "ph", text: r.placeholder }),
      h("td", { class: "loc", text: r.location }),
      h("td", { class: "det", text: r.detector }),
    );
    return tr;
  }));
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = state.files.length && !allFindings().length ? "No PII was found in the uploaded files." : "Nothing matches the current filters.";
  $("moreBtn").hidden = rows.length <= state.limit;
  $("moreBtn").textContent = `Show more (${rows.length - state.limit} remaining)`;
  document.querySelectorAll("th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === state.sort.key);
    th.classList.toggle("desc", th.dataset.sort === state.sort.key && state.sort.desc);
  });
}

function renderActions() {
  const has = state.files.length > 0 || state.queue.length > 0;
  $("results").hidden = !has;
  $("topActions").hidden = !has;
  if (!state.job) return;
  const anyOut = state.files.some((f) => f.output_name);
  $("zipBtn").href = `/api/jobs/${state.job}/download.zip`;
  $("zipBtn").setAttribute("aria-disabled", String(!anyOut));
}

function render() {
  renderActions();
  renderCards();
  renderFileList();
  renderStatusChips();
  renderChips();
  renderDetail();
  renderDecideBar();
}

async function openFolder() {
  try { await api("/api/open-folder", { method: "POST" }); } catch (e) { banner(`Could not open the folder: ${e.message}`); }
}

async function reveal(id) {
  try { await api(`/api/jobs/${state.job}/files/${id}/reveal`, { method: "POST" }); } catch (e) { banner(`Could not show the file: ${e.message}`); }
}

const STATUS_TEXT = { anonymized: "Anonymized", kept: "Kept" };

// The current state as plain text. A choice that is not saved yet shows the old state crossed out and the new one next to it.
function statusCell(r) {
  const p = state.pending.get(r.original.toLowerCase());
  if (!p) return h("td", { class: `status ${r.status}`, text: STATUS_TEXT[r.status] });
  const next = p.action === "allow" ? "kept" : "anonymized";
  return h("td", { class: "status unsaved" }, h("s", { text: STATUS_TEXT[r.status] }), " \u2192 ", h("span", { text: `${STATUS_TEXT[next]} (not saved yet)` }));
}

function stage(action) {
  // only phrases whose current state would actually change are staged
  const byPhrase = new Map();
  for (const r of allFindings()) if (state.selected_rows.has(r.original.toLowerCase())) byPhrase.set(r.original.toLowerCase(), r);
  for (const [k, r] of byPhrase) {
    const changes = action === "allow" ? r.status === "anonymized" : r.status === "kept";
    if (changes) state.pending.set(k, { phrase: r.original, action, category: r.category });
    else state.pending.delete(k);
  }
  state.selected_rows.clear();
  renderDecideBar();
  renderDetail();
}

function renderDecideBar() {
  const n = state.selected_rows.size, p = state.pending.size;
  $("selCount").textContent = `${n} selected`;
  $("keepSel").disabled = $("anonymizeSel").disabled = n === 0 || state.busy;
  $("pendingCount").textContent = p ? `${p} unsaved change${p === 1 ? "" : "s"}` : "";
  $("discardPending").hidden = p === 0;
  $("saveBtn").disabled = p === 0 || state.busy;
  $("saveBtn").textContent = p ? `Save ${p} change${p === 1 ? "" : "s"}` : "Save";
}

function toast(msg, kind) {
  const t = $("toast");
  t.textContent = msg || "";
  t.className = `toast ${kind || ""}`;
  t.hidden = !msg;
}

async function saveDecisions() {
  if (state.busy || !state.job || !state.pending.size) return;
  const rules = Array.from(state.pending.values());
  state.busy = true;
  toast("");
  banner("");
  for (const f of state.files) delete f.stage;
  renderDecideBar();
  $("saveBtn").textContent = "Saving...";
  showProgress(0, null, `Saving ${plural(rules.length, "change")}...`);
  let res;
  try {
    res = await api(`/api/jobs/${state.job}/rules`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rules, rerun: false }),
    });
  } catch (e) {
    toast(`Could not save: ${e.message}. Your selections are still here; try again.`, "err");
    hideProgress();
    state.busy = false;
    render();
    return;
  }
  // Re-check the files one at a time so the bar and the file list show real progress.
  const ids = res.pending_files || [];
  const todo = state.files.filter((f) => ids.includes(f.id));
  todo.forEach((f) => { f.stage = "queued"; });
  render();
  let done = 0;
  try {
    for (const f of todo) {
      f.stage = "working";
      showProgress(done, todo.length, `Re-checking file ${done + 1} of ${todo.length}: ${f.name}`);
      render();
      const out = await api(`/api/jobs/${state.job}/files/${f.id}/rerun`, { method: "POST" });
      const at = state.files.findIndex((x) => x.id === f.id);
      state.files[at] = { ...out.file, stage: "done" };
      done++;
      showProgress(done, todo.length, `Re-checked ${done} of ${todo.length}`);
      render();
    }
    const fresh = await api(`/api/jobs/${state.job}`);  // links can renumber files: take the server's final picture
    const stages = new Map(state.files.map((f) => [f.id, f.stage]));
    state.files = fresh.files.map((f) => ({ ...f, stage: stages.get(f.id) }));
    state.pending.clear();
    state.selected_rows.clear();
    const parts = [];
    if (res.allowed) parts.push(`${plural(res.allowed, "item")} added to your allowlist (${res.rules_file})`);
    if (res.session_only) parts.push(`${plural(res.session_only, "anonymize choice")} applied (not stored anywhere)`);
    toast(`Done: ${parts.join("; ")}. Re-checked ${plural(done, "file")} in ${res.saved_dir}. Nothing more is running; you can safely close this tab.`, "ok");
  } catch (e) {
    toast(`Your choices were saved, but re-checking stopped at ${done} of ${todo.length} files: ${e.message}. Press Save again to finish.`, "err");
  } finally {
    hideProgress();
    state.busy = false;
    render();
  }
}

function select(id) {
  state.selected = id;
  state.limit = ROW_PAGE;
  render();
}

// ---------------------------------------------------------------- wiring

function wire() {
  const drop = $("drop"), picker = $("picker");
  drop.addEventListener("click", () => picker.click());
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); picker.click(); } });
  picker.addEventListener("change", () => handleFiles(picker.files));
  for (const ev of ["dragenter", "dragover"]) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); });
  for (const ev of ["dragleave", "drop"]) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); });
  drop.addEventListener("drop", (e) => handleFiles(e.dataTransfer.files));
  // dropping on the page outside the zone must not navigate away from the app
  for (const ev of ["dragover", "drop"]) window.addEventListener(ev, (e) => e.preventDefault());

  $("search").addEventListener("input", (e) => { state.search = e.target.value; state.limit = ROW_PAGE; renderDetail(); });
  $("moreBtn").addEventListener("click", () => { state.limit += ROW_PAGE; renderDetail(); });
  $("openBtn").addEventListener("click", openFolder);
  $("inputBtn").addEventListener("click", handleInputFolder);
  $("keepSel").addEventListener("click", () => stage("allow"));
  $("anonymizeSel").addEventListener("click", () => stage("anonymize"));
  $("saveBtn").addEventListener("click", saveDecisions);
  $("discardPending").addEventListener("click", () => { state.pending.clear(); state.selected_rows.clear(); renderDecideBar(); renderDetail(); });
  $("selectAll").addEventListener("change", (e) => {
    for (const r of visibleRows().slice(0, state.limit)) {
      const k = r.original.toLowerCase();
      e.target.checked ? state.selected_rows.add(k) : state.selected_rows.delete(k);
    }
    renderDecideBar();
    renderDetail();
  });
  window.addEventListener("beforeunload", (e) => { if (state.pending.size) { e.preventDefault(); e.returnValue = ""; } });
  $("maskToggle").addEventListener("change", (e) => { state.mask = e.target.checked; render(); });
  document.querySelectorAll("th[data-sort]").forEach((th) => th.addEventListener("click", () => {
    const key = th.dataset.sort;
    state.sort = state.sort.key === key ? { key, desc: !state.sort.desc } : { key, desc: false };
    renderDetail();
  }));
  $("clearBtn").addEventListener("click", async () => {
    if (state.job) { try { await api(`/api/jobs/${state.job}`, { method: "DELETE" }); } catch (_) { /* already gone */ } }
    Object.assign(state, { job: null, files: [], selected: "all", search: "", limit: ROW_PAGE });
    state.pending.clear(); state.selected_rows.clear(); toast("");
    $("search").value = "";
    banner("");
    render();
  });
  window.addEventListener("pagehide", () => { if (state.job) navigator.sendBeacon(`/api/jobs/${state.job}/discard`); });

  api("/api/info").then((info) => {
    state.extensions = info.extensions;
    $("savedDir").textContent = info.saved_dir;
    if (info.input_dir) { $("inputBtn").hidden = false; $("inputBtn").title = `Anonymize every file in ${info.input_dir}`; }
    $("dropSub").textContent = `Supported: ${info.extensions.join(", ")}. Multiple files are fine.`;
  }).catch(() => {});
}

wire();
render();
