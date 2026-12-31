"use strict";
// OnYourBox Paper Review UI: talks to the local engine server (same origin) with the per-session token.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const token = new URLSearchParams(location.search).get("token") || sessionStorage.getItem("pr-token") || "";
sessionStorage.setItem("pr-token", token);
history.replaceState(null, "", "/?token=" + encodeURIComponent(token) + location.hash);

const state = { status: null, runs: [], current: null, es: null, timer: null };

async function api(path, opts = {}) {
  const res = await fetch("/api/" + path, {
    method: opts.method || "GET",
    headers: { "X-Token": token, ...(opts.body ? { "Content-Type": "application/json" } : {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
const fileUrl = (run, name) => `/runs/${encodeURIComponent(run.id)}/${encodeURIComponent(name)}?token=${encodeURIComponent(token)}`;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const base = (p) => String(p || "").split(/[\\/]/).pop();
function when(t) {
  const d = new Date(t * 1000), now = new Date();
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === now.toDateString()) return "Today " + time;
  if (new Date(now - 864e5).toDateString() === d.toDateString()) return "Yesterday " + time;
  return d.toLocaleDateString();
}
const dur = (s) => (s >= 60 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.round(s)} s`);
const finder = () => (state.status?.platform === "darwin" ? "Finder" : state.status?.platform === "win32" ? "Explorer" : "file manager");

// ---- views ----------------------------------------------------------------------------------------
function show(view) {
  $$(".view").forEach((v) => (v.hidden = v.id !== "view-" + view));
  $$(".nav[data-view]").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  if (view !== "run") { state.current = null; renderHistory(); }
  if (view === "settings") loadSettings();
}
$$(".nav[data-view]").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));

// ---- status / history -----------------------------------------------------------------------------
async function loadStatus() {
  state.status = await api("status");
  const st = state.status;
  $("#version").textContent = "OnYourBox Paper Review " + st.version;
  $("#home").textContent = st.home;
  $("#profile").innerHTML = st.profiles.map((p) => `<option value="${esc(p.id)}" title="${esc(p.description || "")}">${esc(p.title)}</option>`).join("");
  const saved = localStorage.getItem("pr-profile");
  if (saved && st.profiles.some((p) => p.id === saved)) $("#profile").value = saved;
  if (!st.native_dialogs) {  // no file dialogs on this platform: type the paths instead
    $$(".filepick").forEach((b) => (b.hidden = true));
    $$(".pathin").forEach((i) => (i.hidden = false));
  }
  $("#reveal").textContent = "Show files in " + finder();
  $("#open-home").textContent = "Show in " + finder();
  renderLLM();
}
function renderLLM() {
  const on = !!state.status?.llm?.model;
  $("#ai").disabled = !on;
  if (!on) $("#ai").checked = false;
  else if (localStorage.getItem("pr-ai") !== null) $("#ai").checked = localStorage.getItem("pr-ai") === "1";
  $("#ai-hint").innerHTML = on ? "" : 'Set up an AI model in <a href="#" data-goto-settings>Settings</a> to turn this on.';
  $("#ai-dot").hidden = on;
}
document.addEventListener("click", (e) => { if (e.target.closest("[data-goto-settings]")) { e.preventDefault(); show("settings"); } });

async function loadRuns() {
  state.runs = await api("runs");
  renderHistory();
}
function groupsOf(s) {
  if (s.groups) return s.groups;
  const v = s.findings_by_severity || {};
  return { fix: (v.critical || 0) + (v.major || 0), check: v.minor || 0 };
}
function runLine(r) {
  if (r.status === "running" || r.status === "queued") return "Checking…";
  if (r.status === "failed") return "Couldn't finish";
  if (r.status === "cancelled") return "Stopped";
  const g = groupsOf(r.summary || {});
  const bits = [g.fix ? `${g.fix} to fix` : "", g.check ? `${g.check} to check` : ""].filter(Boolean);
  return (bits.join(" · ") || "No problems") + " · " + when(r.created);
}
function renderHistory() {
  const h = $("#history");
  if (!state.runs.length) { h.innerHTML = '<p class="empty-side">Your checked papers will appear here.</p>'; return; }
  h.innerHTML = state.runs.map((r) => `<button class="hist ${state.current === r.id ? "active" : ""}" data-id="${esc(r.id)}" title="${esc(r.paper)}">
      <b>${esc(r.summary?.title || r.paper_name)}</b><span><i class="dot ${r.status}"></i>${esc(runLine(r))}</span></button>`).join("");
  $$(".hist", h).forEach((b) => b.addEventListener("click", () => openRun(b.dataset.id)));
}

// ---- new check ------------------------------------------------------------------------------------
const PICK = {
  paper: { kind: "file", prompt: "Choose the paper to check", types: ["docx", "pdf"] },
  sources: { kind: "folder", prompt: "Choose a folder with comparison sources" },
  prior: { kind: "folder", prompt: "Choose the folder with your earlier papers" },
};
function setPath(key, path) {
  $("#" + key).value = path || "";
  const b = $(`.filepick[data-pick="${key}"]`);
  const t = $("b", b), s = $("small", b);
  t.textContent = path ? base(path) : t.dataset.empty;
  s.textContent = path ? path.slice(0, -base(path).length) : "";
  b.classList.toggle("chosen", !!path);
  $(".fp-act", b).textContent = path ? "Change…" : "Choose…";
  if (key !== "paper") $("#clear-" + key).hidden = !path;
  if (key === "paper") {
    if (path) { $("#paper-link").value = ""; $("#paper-link-hint").hidden = true; }
    $("#start").disabled = !paperValue();
  }
}
const paperValue = () => $("#paper-link").value.trim() || $("#paper").value.trim();
$("#paper-link").addEventListener("input", () => {
  const v = $("#paper-link").value.trim();
  if (v && $("#paper").value) setPath("paper", "");
  $("#paper-link-hint").hidden = !v;
  $("#start").disabled = !paperValue();
});
$$(".filepick").forEach((b) => b.addEventListener("click", async () => {
  b.disabled = true;
  try {
    const r = await api("pick", { method: "POST", body: PICK[b.dataset.pick] });
    if (r.path) {
      setPath(b.dataset.pick, r.path);
      if (b.dataset.pick === "sources") localStorage.setItem("pr-last-" + b.dataset.pick, r.path);
    }
  } catch (e) { $("#new-error").textContent = e.message; }
  b.disabled = false;
}));
$("#paper").addEventListener("input", () => ($("#start").disabled = !paperValue()));
$("#profile").addEventListener("change", (e) => localStorage.setItem("pr-profile", e.target.value));
$("#ai").addEventListener("change", (e) => localStorage.setItem("pr-ai", e.target.checked ? "1" : "0"));

for (const key of ["sources", "prior"]) {
  $("#clear-" + key).onclick = () => {
    setPath(key, "");
    localStorage.removeItem("pr-last-" + key);
  };
}
const libraryMode = $("#library-mode");
const selectedArticles = new Set();
let articles = [], visibleLimit = 100, resultCount = 0;
function showArticles() {
  const filter = $("#library-filter").value.trim().toLowerCase();
  const results = articles.filter(a => [a.name, a.title, a.id].some(t => t?.toLowerCase().includes(filter)));
  $("#library-list").innerHTML = results.slice(0, visibleLimit).map(a =>
    `<label class="check"><input type="checkbox" value="${esc(a.id)}" ${selectedArticles.has(a.id) ? "checked" : ""}>
      ${esc(a.name)}<small>${esc(a.title || "")} · ${a.words} words · ${esc(a.id.slice(0, 12))}</small></label>`
  ).join("");
  $("#library-more").hidden = results.length <= visibleLimit;
  resultCount = results.length;
  updateLibraryCount();
}
function updateLibraryCount() {
  $("#library-count").textContent = articles.length
    ? `${selectedArticles.size} selected · ${resultCount} found`
    : "Your library has no eligible articles. Choose a sources folder first.";
}
$("#library-filter").oninput = () => { visibleLimit = 100; showArticles(); };
$("#library-more").onclick = () => { visibleLimit += 100; showArticles(); };
$("#library-list").onchange = e => {
  const box = e.target;
  if (box.checked) selectedArticles.add(box.value); else selectedArticles.delete(box.value);
  updateLibraryCount();
};
libraryMode.onchange = async () => {
  selectedArticles.clear();
  visibleLimit = 100;
  $("#library-more").hidden = true;
  $("#library-filter").value = "";
  $("#library-picker").hidden = libraryMode.value !== "choose";
  $("#library-hint").hidden = libraryMode.value === "none";
  if (libraryMode.value !== "choose") return;
  articles = [];
  $("#library-list").replaceChildren();
  $("#library-count").textContent = "Reading your library…";
  try {
    articles = await api("library");
    showArticles();
  } catch (e) { $("#library-count").textContent = e.message; }
};
function updateDiscovery() {
  $("#discover").disabled = !$("#online").checked;
  if ($("#discover").disabled) $("#discover").checked = false;
  $("#keyword-field").hidden = !$("#discover").checked;
  if ($("#keyword-field").hidden) $("#keywords").value = "";
}
$("#online").onchange = $("#discover").onchange = updateDiscovery;
updateDiscovery();

$("#start").addEventListener("click", async () => {
  $("#new-error").textContent = "";
  if (!$("#minwords").checkValidity()) {
    $("#view-new details.more").open = true;
    $("#minwords").reportValidity();
    return;
  }
  const online = $("#online").checked;
  const terms = online && $("#discover").checked ? $("#keywords").value.trim() : "";
  if ($("#discover").checked && terms.length < 3) {
    $("#new-error").textContent = "Enter at least three characters for Europe PMC.";
    $("#keywords").focus();
    return;
  }
  if (libraryMode.value === "choose" && !selectedArticles.size) {
    $("#new-error").textContent = "Select at least one article from the library.";
    return;
  }
  const body = {
    paper: paperValue(),
    sources: $("#sources").value.trim() || null,
    prior: $("#prior").value.trim() || null,
    profile: $("#profile").value,
    privacy: terms ? 2 : online ? 1 : 0,
    search_terms: terms,
    fetch_missing: online,
    all_library: libraryMode.value === "all",
    library_ids: libraryMode.value === "choose" ? [...selectedArticles] : [],
    min_words: +$("#minwords").value || 8,
    ai: $("#ai").checked,
    no_cache: $("#nocache").checked,
  };
  if (!body.paper) { $("#new-error").textContent = "Choose the paper or paste a link first."; return; }
  $("#start").disabled = true;
  try {
    const r = await api("runs", { method: "POST", body });
    state.runs.unshift(r);
    $("#discover").checked = false;
    updateDiscovery();
    libraryMode.value = "none";
    libraryMode.onchange();
    setPath("paper", "");
    $("#paper-link").value = ""; $("#paper-link-hint").hidden = true;
    openRun(r.id);
  } catch (e) { $("#new-error").textContent = e.message; $("#start").disabled = false; }
});

// ---- one check ------------------------------------------------------------------------------------
const STEPS = [
  ["Reading the paper", /^(Reading the paper|Downloading the (paper|article)|Downloading the open-access copy from PubMed)/],
  ["Finding the cited articles", /^(Matching sources|Indexing source|Searching Europe PMC|Checking open-access|Fetching open-access|Fetching cited web|Checking references)/],
  ["Comparing text and citations", /^(Comparing text|Checking citations)/],
  ["AI review", /^AI/],
  ["Writing the report", /^Writing the annotated/],
];
let step = -1;
function renderSteps(ai) {
  $("#steps").innerHTML = STEPS.map(([label], i) => (i === 3 && !ai) ? "" :
    `<li class="${i < step ? "done" : i === step ? "now" : ""}"><i></i>${label}</li>`).join("");
}

async function openRun(id) {
  if (state.es) { state.es.close(); state.es = null; }
  clearInterval(state.timer);
  state.current = id;
  show("run");
  state.current = id;
  renderHistory();
  const r = await api("runs/" + encodeURIComponent(id));
  if (state.current !== id) return;
  $("#run-log").innerHTML = "";
  step = -1;
  $("#run-msg").hidden = true;
  renderRun(r);
  (r.log || []).forEach(addEvent);
  if (r.status === "queued" || r.status === "running") follow(r, (r.log || []).length);
}

function renderRun(r) {
  const o = r.options || {};
  const busy = r.status === "queued" || r.status === "running";
  const profile = state.status?.profiles.find((p) => p.id === o.profile)?.title || o.profile;
  $("#run-title").textContent = r.summary?.title || r.paper_name;
  $("#run-sub").textContent = busy ? "Checking your paper. This usually takes a few minutes; the results will appear here."
    : [r.paper_name, profile, when(r.created)].filter(Boolean).join(" · ");
  $("#run-actions").hidden = r.status !== "done";
  $("#run-progress").hidden = !busy;
  $("#run-error").hidden = !(r.status === "failed" || r.status === "cancelled");
  if (r.status === "failed" || r.status === "cancelled") renderError(r);
  $("#report").hidden = r.status !== "done";
  renderSteps(o.ai);
  clearInterval(state.timer);
  if (busy) {
    const t0 = r.started || r.created;
    const tick = () => ($("#run-elapsed").textContent = dur(Date.now() / 1000 - t0));
    tick();
    state.timer = setInterval(tick, 1000);
    if (r.status === "queued") $("#run-now").textContent = "Waiting for the previous check to finish…";
  }
  if (r.status === "done") renderResult(r);
  const i = state.runs.findIndex((x) => x.id === r.id);
  if (i >= 0) state.runs[i] = r; else state.runs.unshift(r);
  renderHistory();
}

function renderError(r) {
  const raw = r.error || "";
  let human = "Something went wrong while checking this paper.";
  if (r.status === "cancelled") human = "The check was stopped.";
  else if (/PaperLinkError|from this link/i.test(raw)) human = raw.replace(/^\w+Error: /, "");
  else if (/no such file|not found|cannot open|unsupported|not a (zip|pdf)|password/i.test(raw)) human = "The file couldn't be opened. Make sure it is a Word (.docx) or PDF file that opens normally.";
  else if (/llm|connect|timed? ?out|refused|model/i.test(raw)) human = "The AI app stopped responding. Check that it is running, or turn off AI reviewer comments.";
  $("#run-error h2").textContent = r.status === "cancelled" ? "Check stopped" : "The check couldn't finish";
  $("#err-human").textContent = human;
  $("#err-raw").textContent = raw;
  $("#err-raw").hidden = true;
  $("#err-toggle").hidden = !raw;
  $("#err-toggle").textContent = "Show details";
}
$("#err-toggle").addEventListener("click", () => {
  const p = $("#err-raw"); p.hidden = !p.hidden;
  $("#err-toggle").textContent = p.hidden ? "Show details" : "Hide details";
});

function addEvent(ev) {
  if (ev.kind !== "log") return;
  $("#run-now").textContent = ev.message;
  const k = STEPS.findIndex(([, rx]) => rx.test(ev.message));
  if (k > step) { step = k; renderSteps(cur()?.options?.ai); }
  const li = document.createElement("li");
  li.textContent = ev.message;
  $("#run-log").appendChild(li);
  $("#run-log").scrollTop = 1e9;
}
$("#log-toggle").addEventListener("click", () => {
  const l = $("#run-log"); l.hidden = !l.hidden;
  $("#log-toggle").textContent = l.hidden ? "Show technical log" : "Hide technical log";
});

function follow(r, since) {
  const es = new EventSource(`/api/runs/${encodeURIComponent(r.id)}/events?since=${since}&token=${encodeURIComponent(token)}`);
  state.es = es;
  es.onmessage = async (m) => {
    const ev = JSON.parse(m.data);
    if (state.current !== r.id) return;
    addEvent(ev);
    if (ev.kind === "status") {
      const full = await api("runs/" + encodeURIComponent(r.id));
      if (state.current === r.id) renderRun(full);
    }
  };
  es.addEventListener("end", () => { es.close(); loadRuns(); });
  es.onerror = () => { es.close(); setTimeout(() => state.current === r.id && openRun(r.id), 2000); };
}

function renderResult(r) {
  const s = r.summary;
  const ann = s.annotated || {};
  $("#open-annotated").hidden = !ann.file;
  $("#open-annotated").textContent = s.format === "pdf" ? "Open PDF with comments" : "Open in Word with comments";
  $("#open-annotated").title = ann.file ? `${ann.comments} comments in ${base(ann.file)}` : "";
  if (ann.error) toast("The copy with comments could not be written: " + ann.error, true);
  $("#export-full").hidden = true;
  api(`runs/${encodeURIComponent(r.id)}/export`).then((c) => {
    if (!c.open) return;
    $("#export-full").firstChild.textContent = `Share with open-access articles (${c.open})`;
    $("#export-full-n").textContent = `Larger file; includes ${c.open} openly licensed article${c.open === 1 ? "" : "s"}` +
      (c.linked ? `. The other ${c.linked} source${c.linked === 1 ? " is" : "s are"} listed by DOI, not copied.` : "");
    $("#export-full").hidden = false;
  }).catch(() => {});
  const frame = $("#report");
  const url = fileUrl(r, "report.html");
  if (frame.dataset.src !== url) { frame.src = url; frame.dataset.src = url; }
}

function toast(text, bad) {
  const t = $("#run-msg");
  t.textContent = text;
  t.classList.toggle("bad", !!bad);
  t.hidden = false;
  clearTimeout(t._h);
  if (!bad) t._h = setTimeout(() => (t.hidden = true), 8000);
}
const alertErr = (e) => toast(e.message, true);

const cur = () => state.runs.find((x) => x.id === state.current);
$("#open-annotated").addEventListener("click", () => api("open", { method: "POST", body: { path: cur().summary.annotated.file } }).catch(alertErr));
$("#open-report").addEventListener("click", () => api("open", { method: "POST", body: { path: cur().summary.report } }).catch(alertErr));
$("#reveal").addEventListener("click", () => api("open", { method: "POST", body: { path: cur().summary.report, reveal: true } }).catch(alertErr));

// ---- menus (Share…, •••) ------------------------------------------------------------------------------
function menu(btn, m, open) {
  $(m).hidden = !open;
  $(btn).setAttribute("aria-expanded", String(open));
}
const closeMenus = () => { menu("#share", "#share-menu", false); menu("#more", "#more-menu", false); disarm(); };
$("#share").addEventListener("click", (e) => { e.stopPropagation(); const o = $("#share-menu").hidden; closeMenus(); menu("#share", "#share-menu", o); });
$("#more").addEventListener("click", (e) => { e.stopPropagation(); const o = $("#more-menu").hidden; closeMenus(); menu("#more", "#more-menu", o); });
document.addEventListener("click", (e) => { if (!e.target.closest(".menuwrap")) closeMenus(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeMenus(); });
$$(".menu button:not(#run-delete)").forEach((b) => b.addEventListener("click", () => closeMenus()));

$("#import-review").addEventListener("click", () => $("#portable-file").click());
$("#portable-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  event.target.value = "";
  const msg = $("#import-status");
  msg.hidden = false;
  msg.textContent = "Importing review…";
  $("#import-review").disabled = true;
  try {
    if (file.size > 128 * 1024 * 1024) throw new Error("Choose a portable ZIP up to 128 MiB.");
    const res = await fetch("/api/import", { method: "POST", headers: { "X-Token": token }, body: file });
    const run = await res.json();
    if (!res.ok) throw new Error(run.error || "Cannot import this review.");
    await loadRuns();
    await openRun(run.id);
    msg.hidden = true;
    toast("Review imported as a separate copy. No AI or online checks were run.");
  } catch (e) { msg.textContent = e.message; }
  finally { $("#import-review").disabled = false; }
});
$("#export-portable").addEventListener("click", async () => {
  const btn = $("#share");
  btn.disabled = true;
  btn.textContent = "Preparing…";
  try {
    const x = await api(`runs/${encodeURIComponent(cur().id)}/portable`, { method: "POST" });
    toast("Private ZIP ready. On the other computer choose Import review and select portable-review.zip.");
    await api("open", { method: "POST", body: { path: x.file, reveal: true } });
  } catch (e) { alertErr(e); }
  finally { btn.disabled = false; btn.textContent = "Share…"; }
});

async function doExport(sources) {
  const btn = $("#share");
  btn.disabled = true; btn.textContent = "Preparing…";
  try {
    const x = await api(`runs/${encodeURIComponent(cur().id)}/export`, { method: "POST", body: { sources } });
    const mb = (x.bytes / 1048576).toFixed(x.bytes < 10485760 ? 1 : 0);
    toast(`Ready: a ${mb} MB .zip file${x.sources ? ` with ${x.sources} open-access article${x.sources === 1 ? "" : "s"}` : ""}. Attach it to an e-mail or upload it to share.`);
    await api("open", { method: "POST", body: { path: x.file, reveal: true } });
  } catch (e) { alertErr(e); } finally { btn.disabled = false; btn.textContent = "Share…"; }
}
$("#export-full").addEventListener("click", () => doExport(true));
$("#export-light").addEventListener("click", () => doExport(false));
$("#open-home").addEventListener("click", () => api("open", { method: "POST", body: { path: state.status.home } }).catch(alertErr));
$("#run-cancel").addEventListener("click", async () => {
  $("#run-cancel").disabled = true;
  $("#run-now").textContent = "Stopping after the current step…";
  await api(`runs/${encodeURIComponent(state.current)}/cancel`, { method: "POST" }).catch(alertErr);
  $("#run-cancel").disabled = false;
});
async function again() {
  try {
    const r = await api("runs", { method: "POST", body: cur().options });
    state.runs.unshift(r);
    openRun(r.id);
  } catch (e) { alertErr(e); }
}
$("#run-again").addEventListener("click", again);
$("#err-again").addEventListener("click", again);
let armed = false;
function disarm() { armed = false; $("#run-delete").textContent = "Delete this check"; }
$("#run-delete").addEventListener("click", async (e) => {
  e.stopPropagation();
  if (!armed) { armed = true; $("#run-delete").textContent = "Click again to delete"; return; }  // no confirm() in the desktop shell
  closeMenus();
  await api("runs/" + encodeURIComponent(state.current), { method: "DELETE" }).catch(alertErr);
  await loadRuns();
  show("new");
});

// ---- settings -------------------------------------------------------------------------------------
function fillSelect(sel, items, value, empty) {
  const opts = (empty ? [`<option value="">${esc(empty)}</option>`] : []).concat(
    [...new Set([...(value && !items.includes(value) ? [value] : []), ...items])].map((m) => `<option value="${esc(m)}">${esc(m)}</option>`));
  sel.innerHTML = opts.join("");
  sel.value = value || "";
}
function loadSettings() {
  const l = state.status?.llm || {};
  const own = l.source === "server";
  $("#llm-url").value = (own && l.base_url) || "http://localhost:1234/v1";
  fillSelect($("#llm-model"), [], (own && l.model) || "", "Connect to the server first");
  fillSelect($("#llm-embed"), [], (own && l.embed_model) || "", "None (no paraphrase or translation check)");
  $("#llm-tier").value = l.tier || "medium";
  $("#llm-parallel").value = l.parallel || 4;
  $("#llm-embed-url").value = (own && l.embed_base_url) || "";
  $("#llm-ctx").value = l.context_tokens || 8192;
  $("#llm-key").value = "";
  $("#llm-msg").textContent = "";
  $("#llm-result").hidden = true;
  $("#ai-server").open = own && !!l.model;
  if ($("#ai-server").open) detect();
  loadAI();
}
$("#ai-server").addEventListener("toggle", () => { if ($("#ai-server").open) detect(); });

// built-in models: recommended for this computer, found in LM Studio / Ollama, or downloaded here
const gb = (b) => (b / 2 ** 30 >= 10 ? Math.round(b / 2 ** 30) : (b / 2 ** 30).toFixed(1)) + " GB";
let aiPoll = null;
async function loadAI() {
  try { renderAI(await api("ai")); } catch (e) { $("#ai-now").textContent = "Couldn't read the AI setup: " + e.message; }
}
async function aiDo(path, body) {
  $("#ai-msg").hidden = true;
  try {
    renderAI(await api("ai/" + path, { method: "POST", body }));
    state.status.llm = await api("llm");
    localStorage.removeItem("pr-ai");
    renderLLM();
  } catch (e) { $("#ai-msg").textContent = e.message; $("#ai-msg").hidden = false; }
}
function dlSize(a, m) { return (m.found ? 0 : m.size) + (a.embed.found ? 0 : a.embed.size); }
function renderAI(a) {
  const byId = Object.fromEntries(a.models.map((m) => [m.id, m]));
  const cur = a.source === "builtin" ? byId[a.model] : null;
  const dl = a.download, busy = dl?.status === "running";
  const ram = a.hardware.ram_gb;

  // what is used now
  let now;
  if (cur) now = `<span class="ok">●</span> Using <b>${esc(cur.label)}</b> <span class="dim">· ${cur.found === "OnYourBox Paper Review" ? "downloaded" : "found in " + esc(cur.found)}</span>`;
  else if (a.source === "server" && a.server_model) now = `<span class="ok">●</span> Using your own AI server <span class="dim">· ${esc(a.server_model)}</span>`;
  else now = `<span class="warn-dot">●</span> Not set up. The checks still run, without AI reviewer comments.`;
  $("#ai-now").innerHTML = now;

  // the recommendation for this computer
  const rec = byId[a.recommended], box = $("#ai-rec");
  let html = "";
  if (!a.runtime) html = `<p class="small dim">The built-in AI isn't part of this installation. You can use your own AI server below.</p>`;
  else if (!rec) html = `<p class="small dim">This computer has ${ram} GB of memory. The built-in AI needs at least 8 GB, so the checks run without AI reviewer comments.</p>`;
  else if (!cur || cur.id !== rec.id) {
    const size = dlSize(a, rec);
    const btn = rec.found ? `<button class="btn primary" data-ai-use="${rec.id}">Use</button>`
      : `<button class="btn primary" data-ai-dl="${rec.id}" ${busy ? "disabled" : ""}>Download ${gb(size)}</button>`;
    html = `<div class="ai-row"><div><b>Recommended for this computer (${ram} GB): ${esc(rec.label)}</b>
      <small>${esc(rec.note)}${rec.found ? " Already on this computer (" + esc(rec.found) + ")." : " Downloaded once from Hugging Face; nothing about you or your papers is sent."}</small></div>${btn}</div>`;
  }
  box.innerHTML = html;
  box.hidden = !html;

  // download progress
  $("#ai-dl").hidden = !(dl && (busy || dl.status === "failed"));
  if (dl) {
    $("#ai-dl-bar").style.width = (dl.total ? (100 * dl.done) / dl.total : 0).toFixed(1) + "%";
    $("#ai-dl-text").className = "small " + (dl.status === "failed" ? "error" : "dim");
    $("#ai-dl-text").textContent = busy ? `Downloading ${dl.label} · ${gb(dl.done)} of ${gb(dl.total)}`
      : dl.status === "failed" ? `Download failed: ${dl.error}` : "";
    $("#ai-dl-cancel").hidden = !busy;
  }
  clearTimeout(aiPoll);
  if (busy) aiPoll = setTimeout(() => { if (!$("#view-settings").hidden) loadAI(); }, 1000);
  if (dl?.status === "done" && state.lastDl === "running") api("llm").then((l) => { state.status.llm = l; renderLLM(); });
  state.lastDl = dl?.status;

  // other models + no AI
  $("#ai-other").hidden = !a.runtime;
  $("#ai-list").innerHTML = a.models.map((m) => {
    const inUse = cur?.id === m.id;
    const where = m.found ? (m.found === "OnYourBox Paper Review" ? "Downloaded" : "In " + m.found) : gb(dlSize(a, m)) + " download";
    const acts = inUse ? `<span class="small ok">In use</span>`
      : m.found ? `<button class="btn" data-ai-use="${m.id}">Use</button>`
      : `<button class="btn" data-ai-dl="${m.id}" ${busy ? "disabled" : ""}>Download</button>`;
    const rm = m.removable ? `<button class="linkbtn danger" data-ai-rm="${m.id}">Remove</button>` : "";
    return `<div class="ai-row${m.fits ? "" : " nofit"}"><div><b>${esc(m.label)}</b> <span class="small dim">· ${where}${m.fits ? "" : ` · meant for ${m.min_ram_gb} GB or more`}</span>
      <small>${esc(m.note)} Uses about ${m.ram_gb} GB of memory while checking. ${esc(m.licence)}.</small></div><div class="ai-acts">${rm}${acts}</div></div>`;
  }).join("") + `<div class="ai-row"><div><b>No AI</b><small>Only the checks that need no AI model.</small></div>${
    a.source === "builtin" && !a.model ? `<span class="small ok">In use</span>` : `<button class="btn" data-ai-use="">Use</button>`}</div>`;
}
$("#ai-card").addEventListener("click", (e) => {
  const t = e.target.closest("[data-ai-use],[data-ai-dl],[data-ai-rm]");
  if (!t) return;
  if (t.dataset.aiDl) aiDo("download", { id: t.dataset.aiDl });
  else if (t.dataset.aiRm) aiDo("remove", { id: t.dataset.aiRm });
  else aiDo("use", { id: t.dataset.aiUse });
});
$("#ai-dl-cancel").addEventListener("click", () => api("ai/cancel", { method: "POST" }).then(loadAI));

function llmForm() {
  return {
    base_url: $("#llm-url").value.trim(), model: $("#llm-model").value, embed_model: $("#llm-embed").value,
    tier: $("#llm-tier").value, parallel: +$("#llm-parallel").value || 4, embed_base_url: $("#llm-embed-url").value.trim(),
    context_tokens: +$("#llm-ctx").value || 8192, api_key: $("#llm-key").value || null,
  };
}
async function detect() {
  const c = $("#llm-conn");
  c.className = "hint";
  c.textContent = "Connecting…";
  try {
    const r = await api("llm/models", { method: "POST", body: llmForm() });
    const f = llmForm();
    fillSelect($("#llm-model"), r.chat, f.model || r.chat[0] || "", r.chat.length ? null : "No model loaded in the AI app");
    fillSelect($("#llm-embed"), r.embed, f.embed_model || r.suggested_embed, "None (no paraphrase or translation check)");
    c.className = "hint ok";
    c.textContent = `✓ Connected · ${r.chat.length} model${r.chat.length === 1 ? "" : "s"} available`;
  } catch (e) {
    c.className = "hint error";
    c.textContent = "Can't reach the AI app at this address. Is it running?";
  }
}
$("#llm-url").addEventListener("change", detect);
$("#llm-save").addEventListener("click", async () => {
  const b = $("#llm-save"), msg = $("#llm-msg"), out = $("#llm-result");
  msg.textContent = "";
  if (!$("#llm-model").value) { msg.className = "small error"; msg.textContent = "Choose a model first."; return; }
  b.disabled = true; b.textContent = "Testing…";
  out.hidden = true;
  try {
    const r = await api("llm/test", { method: "POST", body: llmForm() });
    const c = r.chat, e = r.embed;
    out.innerHTML =
      (c && c.ok ? `<div class="ok">✓ The model answers correctly (${c.seconds} s)</div>` : `<div class="bad">✗ The model did not answer correctly: ${esc(c?.error || "no valid answer")}</div>`) +
      (e ? (e.ok ? (e.same_meaning - e.unrelated < 0.25
        ? `<div class="bad">⚠ The meaning-comparison model is weak with other languages; bge-m3 works better</div>`
        : `<div class="ok">✓ Paraphrase and translation detection works</div>`)
        : `<div class="bad">✗ Meaning-comparison model: ${esc(e.error)}</div>`) : `<div class="dim">No meaning-comparison model: paraphrase and translation checks are off</div>`);
    out.hidden = false;
    if (!(c && c.ok)) throw new Error("Not saved: choose another model or check the AI app.");
    state.status.llm = await api("llm", { method: "PUT", body: llmForm() });
    localStorage.removeItem("pr-ai");
    renderLLM();
    loadAI();
    $("#ai").checked = true;
    msg.className = "small ok";
    msg.textContent = "Saved.";
  } catch (err) { msg.className = "small error"; msg.textContent = err.message; }
  b.disabled = false; b.textContent = "Test and use this server";
});

// Desktop updates. Settings live in the app home because the local port changes on restart.
window.reviewUpdate = (stage, message) => {
  const available = stage === "available";
  $("#update-status").textContent = message;
  $("#check-update").disabled = ["checking", "installing"].includes(stage);
  $("#install-update").hidden = !available;
  $("#update-badge").hidden = !available;
  if (stage === "installing") document.querySelector(".shell").inert = true;
  else document.querySelector(".shell").inert = false;
};
async function requestUpdate(install) {
  window.reviewUpdate("checking", "Checking GitHub…");
  try {
    await api("desktop-update", {method:"POST", body:{install}});
  } catch (e) { window.reviewUpdate("error", e.message); }
}
async function setupUpdates() {
  if (!state.status.desktop_version) return;
  $("#updates").hidden = false;
  $("#check-update").onclick = () => requestUpdate(false);
  $("#install-update").onclick = () => requestUpdate(true);
  const auto = $("#auto-update");
  auto.checked = state.status.auto_update;
  auto.onchange = async () => {
    try {
      await api("desktop-update", {method:"POST", body:{automatic:auto.checked}});
    } catch (e) { auto.checked = !auto.checked; window.reviewUpdate("error", e.message); }
  };
  if (auto.checked) await requestUpdate(false);
}
// ---- start ----------------------------------------------------------------------------------------
(async () => {
  try {
    await loadStatus();
    await loadRuns();
    setupUpdates();
    for (const k of ["paper", "sources", "prior"]) setPath(k, k === "sources" ? localStorage.getItem("pr-last-" + k) || "" : "");
    const hash = location.hash.slice(1);
    const running = state.runs.find((r) => r.status === "running" || r.status === "queued");
    if (hash.startsWith("run=")) openRun(decodeURIComponent(hash.slice(4)));
    else if (hash === "settings") show("settings");
    else if (running) openRun(running.id); else show("new");
  } catch (e) {
    document.body.innerHTML = `<div style="padding:40px;font:15px system-ui">Cannot reach the review engine: ${esc(e.message)}</div>`;
  }
})();
