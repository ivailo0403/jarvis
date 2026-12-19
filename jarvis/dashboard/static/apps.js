/* The Apps view: every module of JARVIS as its own screen, usable without talking to him.
   Each button runs one tool through the same safety guard and action log as JARVIS's own steps. */
"use strict";
(() => {
const A = { cat: null, app: "programs", jobs: new Map(), tool: "", tape: [], dir: "", filesFilter: "" };
/* The apps, their groups and icons live in catalog.js (the page uses them too). */
const LIST = CATALOG.map(([group, , items]) => [group, items.map(x => x.slice(0, 4))]);
const TITLES = Object.fromEntries(LIST.flatMap(([, items]) => items.map(([id, , name, sub]) => [id, [name, sub]])));

/* ---- small helpers ---- */
function h(tag, attrs, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "value") n.value = v;
    else if (k === "checked") n.checked = !!v;
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(3)) if (c != null && c !== false) n.append(c instanceof Node ? c : String(c));
  return n;
}
const btn = (label, onclick, cls, title) => h("button", { class: "ib" + (cls ? " " + cls : ""), type: "button", onclick, title }, label);
const fld = (label, input, hint, cls) => h("label", { class: "fld" + (cls ? " " + cls : "") }, h("span", {}, label), input, hint ? h("small", {}, hint) : null);
const inp = (name, attrs) => h("input", { name, autocomplete: "off", spellcheck: "false", ...(attrs || {}) });
const num = (name, attrs) => inp(name, { type: "number", step: "any", inputmode: "decimal", ...(attrs || {}) });
const sel = (name, opts, value) => h("select", { name }, opts.map(([v, l]) => h("option", { value: v, selected: v === value }, l)));
const chk = (name, label, on) => h("label", { class: "chk" }, h("input", { type: "checkbox", name, checked: on }), h("span", {}, label));
const card = (title, ...kids) => h("section", { class: "card" }, title ? h("h3", {}, title) : null, ...kids);
const note = (text, warn) => h("p", { class: "anote" + (warn ? " warn" : "") }, text);
const fileUrl = (path, thumb) => "/api/file?token=" + encodeURIComponent(TOKEN) + "&path=" + encodeURIComponent(path) + (thumb ? "&thumb=1" : "");
const has = name => !!(A.cat && A.cat.tools.some(t => t.name === name));
const prog = id => A.cat && A.cat.programs.find(p => p.id === id);
function size(n) {
  if (n == null) return "";
  const u = ["B", "KB", "MB", "GB"]; let i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  return (i ? n.toFixed(n < 10 ? 1 : 0) : n) + " " + u[i];
}
function ago(ts) {
  const s = Date.now() / 1000 - ts;
  if (s < 60) return "just now";
  if (s < 3600) return Math.round(s / 60) + " min ago";
  if (s < 86400) return Math.round(s / 3600) + " h ago";
  return new Date(ts * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: s > 300 * 86400 ? "numeric" : undefined });
}
function values(form) {
  const out = {};
  form.querySelectorAll("[name]").forEach(n => {
    if (n.type === "checkbox") out[n.name] = n.checked;
    else if (n.type === "radio") { if (n.checked) out[n.name] = n.value; }
    else out[n.name] = n.value.trim();
  });
  return out;
}
function say(text, warn) {
  const n = $("apphint"); if (!n) return;
  clearTimeout(say.t);
  n.textContent = text || ""; n.className = "apphint" + (warn ? " warn" : "");
  if (text) say.t = setTimeout(() => { n.textContent = ""; }, 7000);
}

/* ---- running tools ---- */
async function run(tool, args, opts) {
  opts = opts || {};
  try {
    const job = await api("/api/job", { tool, args: args || {}, app: opts.app || A.app, wait: opts.wait || 0 });
    keep(job);
    if (!opts.quiet) reveal(job);
    if (job.state === "failed" && opts.quiet) say(job.result.replace(/^ERROR:\s*/, ""), true);
    return job;
  } catch (e) { say(e.message, true); return null; }
}
async function openThing(body, label) {
  try {
    const job = await api("/api/apps/open", { app: A.app, ...body });
    keep(job);
    if (A.refreshWins && job.state !== "failed") [1500, 4000].forEach(ms => setTimeout(() => A.refreshWins && A.refreshWins(), ms));
    if (job.state === "failed") say(job.result.replace(/^ERROR:\s*/, ""), true);
    else if (job.state === "done") say(job.result);
    else say((label || "Opening") + "…");
  } catch (e) { say(e.message, true); }
}
const openPath = (path, how) => openThing(how ? { path, with: how } : { path });
// Bring a new result into view: on long screens it lands below the fold, so it looked as if nothing happened.
function reveal(job) {
  if (!job || !job.id) return;
  requestAnimationFrame(() => {
    const n = document.querySelector(`.job[data-job="${CSS.escape(job.id)}"]`);
    if (!n) return;
    const r = n.getBoundingClientRect();
    if (r.top < 0 || r.top > innerHeight - 80) n.scrollIntoView({ block: "center", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    n.classList.add("fresh"); setTimeout(() => n.classList.remove("fresh"), 1600);
  });
}

function keep(job) {
  if (!job || !job.id) return;
  const old = A.jobs.get(job.id), rank = { queued: 0, running: 1 };
  if (old && (rank[old.state] ?? 2) > (rank[job.state] ?? 2)) return;  // an answer that arrived after the live update is older
  if (old && old.image && !job.image) job.image = old.image;
  A.jobs.set(job.id, job);
  document.querySelectorAll(`.jobs[data-app="${CSS.escape(job.app)}"], .jobs[data-app="*"]`).forEach(box => fillJobs(box));
  homeJobs();
  if (job.state === "done" && ["pictures", "video", "3d", "store", "workshop", "upscayl", "openscad", "sketch", "motion"].includes(job.app) && job.files && job.files.length) refreshRecent();
}
window.Apps = { onJob: e => { const { type, ...job } = e; keep(job); }, show: () => window.route(), reload: () => load(true), open: (sub, view) => route(sub, view),
  wall: () => wall(), pcLine: () => pcLine(),
  onPhone: e => { if (A.app === "phone" && A.phoneRefresh) A.phoneRefresh(); if (e.done && e.text) say(e.text); } };

function jobsBox(app) { const box = h("div", { class: "jobs", "data-app": app }); fillJobs(box); return box; }
function fillJobs(box) {
  const app = box.dataset.app;
  const list = [...A.jobs.values()].filter(j => app === "*" || j.app === app).sort((a, b) => b.ts - a.ts).slice(0, app === "*" ? 40 : 12);
  box.textContent = "";
  if (!list.length) return;
  box.append(h("h3", { class: "jobsh" }, "Results"), ...list.map(jobCard));
}
const STATES = { queued: "Waiting its turn", running: "Working", done: "Done", failed: "Didn't work", cancelled: "Cancelled" };
function jobCard(j) {
  const live = j.state === "queued" || j.state === "running";
  const head = h("div", { class: "jh" },
    h("b", {}, j.summary),
    j.via === "jarvis" ? h("i", { class: "byj", title: "JARVIS did this on its own" }, "JARVIS") : null,
    h("span", { class: "st", "data-since": live && j.started ? j.started : null },
      STATES[j.state] || j.state, j.seconds != null ? `, ${j.seconds} s` : "", live && j.started ? h("i", { class: "el" }) : null),
    live ? btn("Cancel", async () => { try { await api("/api/job/cancel", { id: j.id }); } catch (e) {} }, "sm") : null);
  const box = h("article", { class: "job " + j.state + (j.ask && live ? " asking" : ""), "data-job": j.id }, head);
  if (j.ask && live) {  // the "may I?" for this run, right here (it also shows on the Assistant tab)
    const answer = allow => async () => {
      box.querySelectorAll(".jask button").forEach(b => b.disabled = true);
      try { await api("/api/confirm", { id: j.ask.id, allow }); } catch (e) { say(e.message, true); }
    };
    box.append(h("div", { class: "jask", role: "group", "aria-label": "Needs your OK" },
      h("span", {}, "Needs your OK: ", h("b", {}, j.ask.summary)),
      btn("Allow", answer(true), "sm go"), btn("Refuse", answer(false), "sm")));
  }
  const text = (j.result || "").trim();
  if (text) {
    if (text.length > 700) box.append(h("details", {}, h("summary", {}, text.slice(0, 260).trim() + "…"), h("pre", { class: "jr" }, text)));
    else box.append(h("pre", { class: "jr" }, text));
  }
  if (j.image) box.append(h("img", { class: "ji", src: j.image, alt: "What the tool made" }));
  if (j.files && j.files.length) {
    const media = j.files.filter(f => f.kind === "video" || f.kind === "audio").slice(0, 2);
    media.forEach(f => box.append(player(f)));
    box.append(h("div", { class: "jf" }, j.files.map(f => fileRow(f, true))));
  }
  return box;
}
setInterval(() => document.querySelectorAll("[data-since] .el").forEach(n => {
  const s = Math.max(0, Math.round(Date.now() / 1000 - Number(n.parentNode.dataset.since)));
  n.textContent = ` ${s} s`;
}), 1000);

function player(f) {
  return f.kind === "video" ? h("video", { class: "jv", src: fileUrl(f.path), controls: true, preload: "metadata" })
       : h("audio", { class: "ja", src: fileUrl(f.path), controls: true, preload: "metadata" });
}
function fileRow(f, compact) {
  const acts = [btn("Open", () => openPath(f.path), "sm")];
  if (A.preview && A.app === "files" && ["image", "video", "audio", "text"].includes(f.kind)) acts.unshift(btn("View", () => A.preview(f), "sm"));
  if (f.kind === "blender" && prog("blender")) acts.unshift(btn("Open in Blender", () => openPath(f.path, "blender"), "sm"));
  if (f.kind === "model" && /\.(fcstd|step|stp|stl)$/i.test(f.name) && prog("freecad")) acts.unshift(btn("Open in FreeCAD", () => openPath(f.path, "freecad"), "sm"));
  if (f.kind === "video" && A.app !== "video") acts.push(btn("Edit", () => { A.videoPath = f.path; go("video"); }, "sm"));
  if (f.kind === "video" && A.app === "video") acts.push(btn("Edit", () => { const i = document.querySelector("#vform [name=path]"); if (i) { i.value = f.path; i.focus(); } }, "sm"));
  if (A.cat && A.cat.windows) acts.push(btn("Show in folder", () => openPath(f.path, "explorer"), "sm"));
  const thumb = f.kind === "image" ? h("img", { class: "th", src: fileUrl(f.path, true), alt: "", loading: "lazy" }) : h("i", { class: "tag" }, tagOf(f));
  return h("div", { class: "frow" + (compact ? " compact" : "") }, thumb,
    h("div", { class: "fn" }, h("span", { title: f.path }, f.name), h("small", {}, [size(f.size), f.mtime ? ago(f.mtime) : ""].filter(Boolean).join(", "))),
    h("div", { class: "fa" }, acts));
}
function initials(name) {  // "Visual Studio Code" -> VSC, "Notepad" -> NOT
  const words = name.replace(/[^A-Za-z0-9 ]+/g, " ").split(/\s+/).filter(w => w && !/^\d/.test(w));
  const t = words.length > 1 ? words.slice(0, 3).map(w => w[0]).join("") : (words[0] || name).slice(0, 3);
  return (t || "?").toUpperCase();
}
const TAGS = { folder: "DIR", image: "IMG", video: "VID", audio: "SND", blender: "BLD", model: "3D", document: "DOC", file: "FIL" };
const tagOf = f => TAGS[f.kind] || (f.name.split(".").pop() || "").slice(0, 3).toUpperCase() || "FIL";

/* ---- the file picker behind every Browse button ---- */
function picker(done, opts) {
  opts = opts || {};
  const shade = h("div", { class: "pickshade", role: "dialog", "aria-modal": "true", "aria-label": opts.dirs ? "Choose a folder" : "Choose a file" });
  const where = h("div", { class: "crumb" }), list = h("div", { class: "flist" }), top = h("div", { class: "acts" });
  const close = () => { shade.remove(); document.removeEventListener("keydown", esc); };
  const esc = e => { if (e.key === "Escape") close(); };
  const box = h("section", { class: "panel pickbox" },
    h("div", { class: "ph" }, h("h2", {}, opts.dirs ? "Choose a folder" : "Choose a file"), h("small", {}, opts.hint || ""), btn("Cancel", close, "sm")),
    h("div", { class: "pickbody" }, h("div", { class: "places" }, A.cat.folders.map(f => btn(f.name, () => go(f.path), "sm")), A.cat.drives.map(d => btn(d, () => go(d), "sm"))),
      where, top, list));
  shade.append(box);
  shade.addEventListener("click", e => { if (e.target === shade) close(); });
  document.addEventListener("keydown", esc);
  document.body.append(shade);
  async function go(path) {
    let d; try { d = await api("/api/apps/list?path=" + encodeURIComponent(path || "")); } catch (e) { where.textContent = e.message; return; }
    A.pickDir = d.path; where.textContent = d.path; list.textContent = ""; top.textContent = "";
    if (opts.dirs) top.append(btn("Use this folder", () => { close(); done(d.path); }, "go"));
    if (d.parent) list.append(h("button", { class: "frow up", type: "button", onclick: () => go(d.parent) }, h("i", { class: "tag" }, ".."), h("div", { class: "fn" }, h("span", {}, "Up one folder"))));
    const ok = f => !opts.ext || opts.ext.test(f.name);
    d.items.filter(i => i.dir || (!opts.dirs && ok(i))).forEach(i => list.append(h("button", { class: "frow" + (i.dir ? " dir" : ""), type: "button",
      onclick: () => i.dir ? go(i.path) : (close(), done(i.path)) }, h("i", { class: "tag" }, tagOf(i)),
      h("div", { class: "fn" }, h("span", {}, i.name), h("small", {}, i.dir ? "folder" : size(i.size) + ", " + ago(i.mtime))))));
    if (!list.childElementCount) list.append(note(opts.dirs ? "No folders inside." : "Nothing here to pick."));
  }
  go(opts.start || A.pickDir || A.cat.workspace);
}
// An input with a Browse button next to it; lines=true adds each pick as a new line.
function withBrowse(input, opts) {
  const pick = btn("Browse", () => picker(p => {
    input.value = opts && opts.lines && input.value.trim() ? input.value.trim() + "\n" + p : p;
    input.dispatchEvent(new Event("input"));
  }, opts), "sm");
  return h("div", { class: "pathin" }, input, pick);
}
const VIDEOS = /\.(mp4|mkv|mov|webm|avi|m4v|mp3|wav|m4a|flac|ogg)$/i, SOUNDS = /\.(mp3|wav|m4a|flac|ogg|aac)$/i;

/* ---- views and routing ---- */
function go(app) { location.hash = "#apps/" + app; }
/* #apps is the launcher, #security the launcher's Security group, #apps/<id> one app's own screen (index.html routes here). */
function route(sub, view) {
  const one = sub && TITLES[sub];
  $("launcher").hidden = !!one; $("appopen").hidden = !one;
  if (!one) { drawLauncher(view === "security" ? "Security" : ""); load(); return; }
  if (sub !== A.app || !$("appbody").childElementCount) { A.app = sub; draw(); }
  window.heading && window.heading(TITLES[sub][0], TITLES[sub][1], appIcon(sub, "lg"));
  renderDock();
  load();
}

/* The launcher: every app as a tile with its icon, in its group's colour, with a search box. */
const SEC = /^(strix|defense|security)$/;
const ltile = ([id, , name, sub]) => h("a", { class: "mon apptile ltile", href: "#apps/" + id, "data-app": id, style: `--c:var(${APP[id].color})` },
  appIcon(id), h("span", {}, h("b", {}, name), h("small", {}, sub)));
function drawLauncher(only) {
  const box = $("lgroups"), q = ($("appq").value || "").trim().toLowerCase();
  box.textContent = "";
  const groups = only ? CATALOG.filter(([g]) => g === only) : CATALOG;
  let shown = 0;
  groups.forEach(([group, color, items]) => {
    const hit = items.filter(([id, tag, name, sub]) => !q || (name + " " + sub + " " + tag).toLowerCase().includes(q));
    if (!hit.length) return;
    shown += hit.length;
    box.append(h("section", { class: "lgroup", style: `--c:var(${color})` }, only ? null : h("h3", {}, group),
      h("div", { class: "ltiles" }, hit.map(ltile))));
  });
  $("appfind").hidden = !!only;
  if (only === "Security") {
    const d = S.defense, lvl = d ? ({ medium: "mid", high: "bad" }[d.level] || "") : "dim";
    box.prepend(note("Strix tests your own apps for holes. Defense watches who knocks on this PC. The Security lab runs scans from the Kali VM."));
    box.prepend(h("a", { class: "mon secsum", href: "#apps/defense", style: `--c:var(--${lvl === "bad" ? "red" : lvl === "mid" ? "amb" : "grn"})` },
      h("div", { class: "cam" }, "Defense now"), h("div", { class: "bigword " + lvl }, $("hdef").textContent), h("p", {}, $("hdefnote").textContent)));
  }
  if (!shown) box.append(note("No app matches that. Press Enter in the bar below to ask JARVIS instead."));
}
$("appq").addEventListener("input", () => drawLauncher(location.hash.startsWith("#security") ? "Security" : ""));

/* Home's small tiles: the apps used most, each with one live line where there is something to say. */
const WALL = ["reminders", "mail", "weather", "programs", "workshop", "pictures", "video", "3d", "files", "messages"];
function wall() {
  const box = $("smalltiles"); if (!box) return;
  const line = id => {
    if (id === "reminders") {
      const r = (S.reminders || [])[0];
      return r ? [r.text + ", " + r.when.replace(/\s*\(.*$/, ""), "c"] : ["None set", ""];
    }
    if (id === "mail") return A.cat ? (A.cat.mail && A.cat.mail.set ? ["Connected", "c"] : ["Not set up", ""]) : [TITLES.mail[1], ""];
    if (id === "programs") return S.pcline ? [S.pcline[0], S.pcline[1] ? "hot" : ""] : [TITLES.programs[1], ""];
    const live = [...A.jobs.values()].find(j => j.app === id && (j.state === "queued" || j.state === "running"));
    return live ? ["Working: " + (live.summary || live.tool), "c"] : [TITLES[id][1], ""];
  };
  if (!box.childElementCount) {
    WALL.forEach(id => box.append(h("a", { class: "mon apptile", href: "#apps/" + id, "data-app": id, style: `--c:var(${APP[id].color})` },
      appIcon(id), h("span", {}, h("b", {}, id === "programs" ? "This PC" : id === "messages" ? "WhatsApp" : TITLES[id][0]), h("small")))));
    box.append(h("a", { class: "mon apptile all", href: "#apps", style: "--c:var(--cy)" },
      h("span", { class: "ic" }, icon("layout-grid")), h("span", {}, h("b", {}, `All ${LIST.flatMap(([, i]) => i).length} apps`), h("small", {}, "Every tool, by group"))));
  }
  box.querySelectorAll("[data-app]").forEach(a => {
    const [text, cls] = line(a.dataset.app), s = a.querySelector("small");
    s.textContent = text; s.className = cls;
  });
}
function pcLine() { wall(); }

/* Home's Running now: live runs first, then the newest finished ones. The Strix camera shows its own scan. */
function homeJobs() {
  const box = $("hjobs"); if (!box) return;
  const live = j => j.state === "queued" || j.state === "running";
  const all = [...A.jobs.values()].sort((a, b) => (live(b) - live(a)) || (b.ts - a.ts)), list = all.slice(0, 3);
  box.textContent = "";
  if (!list.length) box.append(h("div", { class: "empty" }, "Nothing running. Start something from All apps, or just ask."));
  list.forEach(j => {
    const on = live(j), st = j.state === "done" ? "ok" : j.state === "failed" ? "no" : on ? "cy" : "";
    const app = APP[j.app] ? j.app : "runs";
    box.append(h("a", { class: "run", href: "#apps/" + app, style: `--c:var(${APP[app].color})` }, appIcon(app),
      h("div", {}, h("b", {}, j.summary || j.tool), h("small", {}, on ? (j.ask ? "Needs your OK" : "Working") : (STATES[j.state] || j.state) + (j.seconds != null ? `, ${j.seconds} s` : "")),
        on ? h("div", { class: "prog" }, h("u")) : null),
      h("em", { class: st }, on ? "live" : j.state === "done" ? "done" : j.state)));
  });
  strixCam(all.find(j => j.app === "strix" && live(j)));
  wall();
}
async function strixCam(scan) {
  const box = $("strixbox"); if (!box) return;
  $("strixrec").hidden = !scan;
  if (scan) {
    box.textContent = "";
    const mins = Math.max(1, Math.round((Date.now() / 1000 - (scan.started || scan.ts)) / 60));
    box.append(h("div", { class: "bigword", style: "color:var(--c)" }, "Scanning"), h("p", {}, scan.summary || "A Strix scan"),
      h("div", { class: "prog" }, h("u")), h("p", {}, `${mins} min so far. Open Strix to follow it.`));
    return;
  }
  if (strixCam.t && Date.now() - strixCam.t < 60000 && box.childElementCount) return;
  strixCam.t = Date.now();
  let d; try { d = await api("/api/x/strix"); } catch (e) { d = null; }
  if ($("strixrec").hidden === false) return;
  box.textContent = "";
  const r = d && (d.runs || [])[0];
  if (!d) box.append(h("div", { class: "bigword dim" }, "Not running"), h("p", {}, "Open Strix to see why."));
  else if (!d.installed) box.append(h("div", { class: "bigword dim" }, "Not set up"), h("p", {}, "Open Strix to connect it."));
  else if (!r) box.append(h("div", { class: "bigword dim" }, "No scans yet"), h("p", {}, "Open Strix to test one of your own apps."));
  else {
    const bad = r.findings > 0, worst = r.worst ? `, worst: ${r.worst}` : "";
    box.append(h("div", { class: "bigword " + (bad ? (/crit|high/i.test(r.worst || "") ? "bad" : "mid") : "") }, bad ? `${r.findings} finding${r.findings === 1 ? "" : "s"}` : "Nothing found"),
      h("p", {}, `Last scan: ${r.target || r.name || "a target"}${worst}.`), h("p", {}, r.mtime ? ago(r.mtime) : ""));
  }
}

function renderDock() {
  const box = $("applist");
  if (!box.childElementCount) {
    LIST.forEach(([group, items]) => {
      box.append(h("div", { class: "grp" }, group));
      items.forEach(([id, tag, name, sub]) => box.append(
        h("a", { class: "dk", href: "#apps/" + id, "data-app": id }, h("i", { class: "tag" }, tag), h("span", {}, h("b", {}, name), h("small", {}, sub)))));
    });
  }
  box.querySelectorAll(".dk").forEach(a => a.setAttribute("aria-current", a.dataset.app === A.app ? "page" : "false"));
}

async function load(force) {
  if (A.cat && !force) return;
  if (load.busy) return;
  load.busy = true;
  try {
    A.cat = await api("/api/apps");
    const list = await api("/api/jobs");
    (list.jobs || []).forEach(j => { if (!A.jobs.has(j.id)) A.jobs.set(j.id, j); });
    if (!$("appsview").hidden && !$("appopen").hidden) draw();
    homeJobs();
  } catch (e) {
    if (!$("appsview").hidden) { $("appbody").textContent = ""; $("appbody").append(note(S.booting ? "JARVIS is still starting. The apps appear in a moment." : "Couldn't load the apps: " + e.message, !S.booting)); }
    load.busy = false;
    if (!$("appsview").hidden) setTimeout(() => load(true), 3000);
    return;
  }
  load.busy = false;
}

function draw() {
  const body = $("appbody"), [name, sub] = TITLES[A.app];
  $("apptitle").textContent = name; $("appsub").textContent = sub;  // the page heading shows them; these are for screen readers
  const tools = $("apptools"); tools.textContent = "";
  body.textContent = ""; say("");
  if (!A.cat) { body.append(note("Loading…")); return; }
  const screen = SCREENS[A.app];
  try { body.append(screen(tools)); } catch (e) { body.append(note("This screen failed to draw: " + e.message, true)); }
  body.scrollTop = 0;
}

/* ---- recent files (pictures, videos, 3D, offers) ---- */
async function recentInto(box, folder, ext, n, gallery) {
  let data;
  try { data = await api(`/api/apps/files?folder=${folder}&n=${n || 20}` + (ext ? "&ext=" + ext : "")); } catch (e) { return; }
  box.textContent = "";
  if (!data.files.length) { box.append(note("Nothing here yet.")); return; }
  if (gallery) {
    box.append(h("div", { class: "gal" }, data.files.map(f => h("button", { class: "pic", type: "button", title: f.name + "\nOpen it", onclick: () => openPath(f.path) },
      h("img", { src: fileUrl(f.path, true), alt: f.name, loading: "lazy" }), h("small", {}, ago(f.mtime))))));
  } else box.append(...data.files.map(f => fileRow(f)));
}
function refreshRecent() { document.querySelectorAll("[data-recent]").forEach(b => b.refresh && b.refresh()); }
function recent(folder, ext, n, gallery) {
  const box = h("div", { class: "recent", "data-recent": folder });
  box.refresh = () => recentInto(box, folder, ext, n, gallery);
  box.refresh();
  return box;
}
const folderBtn = (id, label) => btn(label || "Open folder", () => openThing({ folder: id }, "Opening the folder"), "sm");
const progBtn = (id, label) => prog(id) ? btn(label || "Open " + prog(id).name, () => openThing({ id }, "Starting " + prog(id).name), "sm") : null;

/* ---- the screens ---- */
const SCREENS = {};

SCREENS.programs = tools => {
  tools.append(btn("Read the Start menu again", async () => { say("Reading the Start menu…"); try { A.cat = await api("/api/apps?fresh=1"); draw(); say("Up to date."); } catch (e) { say(e.message, true); } }, "sm"));
  const wrap = h("div");
  const find = inp("find", { placeholder: "Find a program", "aria-label": "Find a program" });
  const tiles = h("div", { class: "tiles" });
  const drawTiles = () => {
    const q = find.value.trim().toLowerCase();
    tiles.textContent = "";
    const groups = {};
    A.cat.programs.filter(p => !q || p.name.toLowerCase().includes(q)).forEach(p => (groups[p.group] = groups[p.group] || []).push(p));
    Object.entries(groups).forEach(([g, list]) => {
      tiles.append(h("div", { class: "tg" }, g + (g === "Start menu" ? ` (${list.length})` : "")));
      list.forEach(p => tiles.append(h("button", { class: "tile", type: "button", onclick: () => openThing({ id: p.id }, "Starting " + p.name), title: "Open " + p.name },
        h("i", { class: "tag" }, initials(p.name)), h("b", {}, p.name))));
    });
    if (!tiles.childElementCount) tiles.append(note(q ? "No program by that name. Try fewer letters." : "No programs found."));
  };
  find.addEventListener("input", drawTiles);
  find.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); const b = tiles.querySelector(".tile"); if (b) b.click(); } });
  drawTiles();
  wrap.append(card("Programs", h("div", { class: "row1" }, find), tiles));
  wrap.append(card("Folders", h("div", { class: "tiles" }, A.cat.folders.map(f => h("button", { class: "tile", type: "button", title: f.path,
    onclick: () => openThing({ folder: f.id }, "Opening " + f.name) }, h("i", { class: "tag" }, "DIR"), h("b", {}, f.name))))));
  const other = h("form", { class: "row2", onsubmit: e => { e.preventDefault(); const v = values(e.target).name; if (v) run("open_app", { name: v }, { wait: 15, quiet: true }); } },
    fld("Open something else", withBrowse(inp("name", { placeholder: "a program's name, or the path of a file or program" }))), h("button", { class: "ib go", type: "submit" }, "Open"));
  const web = h("form", { class: "row2", onsubmit: e => { e.preventDefault(); const v = values(e.target).url; if (v) run("open_web", { url: v }, { wait: 10, quiet: true }); } },
    fld("Go to a website", inp("url", { placeholder: "bbc.com/weather", inputmode: "url" }), "Opens in your own browser"), h("button", { class: "ib go", type: "submit" }, "Go"));
  wrap.append(card("Open", other, web));
  if (A.cat.windows) {
    const box = h("div", { class: "wins" });
    const fill = async () => {
      let data; try { data = await api("/api/apps/windows"); } catch (e) { return; }
      box.textContent = "";
      if (!data.windows.length) { box.append(note(data.note || "No windows open.")); return; }
      data.windows.forEach(w => box.append(h("div", { class: "frow" }, h("i", { class: "tag" }, w.program.slice(0, 3).toUpperCase()),
        h("div", { class: "fn" }, h("span", {}, w.title), h("small", {}, w.program)),
        h("div", { class: "fa" }, btn("Bring to front", () => run("focus_window", { title: w.title }, { wait: 10, quiet: true }), "sm"),
          btn("Close " + w.program, async () => { await run("close_app", { name: w.program }, { wait: 15 }); setTimeout(fill, 600); }, "sm")))));
    };
    fill();
    A.refreshWins = () => { if (box.isConnected) fill(); else A.refreshWins = null; };
    wrap.append(card("Open windows", h("div", { class: "cardtools" }, btn("Refresh", fill, "sm")), box));
  }
  wrap.append(jobsBox("programs"));
  return wrap;
};

function recolourCard() {
  let img = null, view = null, mask = null, vctx = null, mctx = null;
  let painting = false, erase = false, brush = 28, painted = false, colour = "dark green";
  const file = h("input", { type: "file", accept: "image/*", style: "display:none",
    onchange: e => { if (e.target.files && e.target.files[0]) load(e.target.files[0]); } });
  const stage = h("div", { class: "recol-stage" }, note("Choose a photo, brush over the part to recolour, pick a colour, then Recolour."));
  const tools = h("div", { class: "recol-tools", style: "display:none" });

  function load(f) {
    if (!f.type.startsWith("image/")) { say("That isn't an image.", true); return; }
    const im = new Image();
    im.onload = () => { img = im; build(); };
    im.onerror = () => say("Couldn't read that image.", true);
    const r = new FileReader(); r.onload = () => { im.src = r.result; }; r.readAsDataURL(f);
  }
  function build() {
    const s = Math.min(1, 540 / img.naturalWidth);
    const w = Math.round(img.naturalWidth * s), hh = Math.round(img.naturalHeight * s);
    view = h("canvas", { width: w, height: hh, class: "recol-view" });
    mask = document.createElement("canvas"); mask.width = w; mask.height = hh;
    vctx = view.getContext("2d"); mctx = mask.getContext("2d");
    painted = false; erase = false;
    stage.textContent = ""; stage.append(view);
    const pos = e => { const r = view.getBoundingClientRect(); return [(e.clientX - r.left) * view.width / r.width, (e.clientY - r.top) * view.height / r.height]; };
    const dab = (x, y) => { mctx.globalCompositeOperation = erase ? "destination-out" : "source-over";
      mctx.fillStyle = "#fff"; mctx.beginPath(); mctx.arc(x, y, brush / 2, 0, 7); mctx.fill();
      mctx.globalCompositeOperation = "source-over"; painted = true; redraw(); };
    view.addEventListener("pointerdown", e => { e.preventDefault(); painting = true; const [x, y] = pos(e); dab(x, y); });
    view.addEventListener("pointermove", e => { if (!painting) return; e.preventDefault(); const [x, y] = pos(e); dab(x, y); });
    window.addEventListener("pointerup", () => { painting = false; });
    redraw(); tools.style.display = "";
  }
  function redraw() {
    vctx.clearRect(0, 0, view.width, view.height);
    vctx.drawImage(img, 0, 0, view.width, view.height);
    const t = h("canvas", { width: view.width, height: view.height });
    const tc = t.getContext("2d"); tc.drawImage(mask, 0, 0);
    tc.globalCompositeOperation = "source-in"; tc.fillStyle = "#19c3ff"; tc.fillRect(0, 0, t.width, t.height);
    vctx.globalAlpha = 0.45; vctx.drawImage(t, 0, 0); vctx.globalAlpha = 1;
  }
  async function go() {
    if (!img) { say("Choose a photo first.", true); return; }
    if (!painted) { say("Brush over the part you want to recolour.", true); return; }
    if (!colour) { say("Pick a colour.", true); return; }
    const s = Math.min(1, 1600 / Math.max(img.naturalWidth, img.naturalHeight));
    const pc = h("canvas", { width: Math.round(img.naturalWidth * s), height: Math.round(img.naturalHeight * s) });
    pc.getContext("2d").drawImage(img, 0, 0, pc.width, pc.height);
    try {
      await api("/api/recolour", { photo: pc.toDataURL("image/jpeg", 0.9).split(",")[1],
        mask: mask.toDataURL("image/png").split(",")[1], colour, feather: 3 });
      say("Recolouring to " + colour + ". The result appears below.");
    } catch (e) { say("Couldn't recolour: " + (e.status === 413 ? "the photo is too large." : e.message), true); }
  }

  const SW = [["dark green", "#1f5130"], ["green", "#2e8b45"], ["navy", "#1f2d5a"], ["blue", "#2f5fd0"],
    ["teal", "#1b7f86"], ["grey", "#8a8f94"], ["charcoal", "#36393b"], ["white", "#eef0f2"], ["cream", "#f3ead3"],
    ["oak", "#c8a06a"], ["walnut", "#5b3a29"], ["black", "#1c1d1f"], ["red", "#b23b38"], ["burgundy", "#5c1a24"], ["mustard", "#c9960c"]];
  const colourField = inp("colour", { value: colour, placeholder: "a colour name or #hex" });
  colourField.oninput = () => { colour = colourField.value.trim(); };
  const swatches = h("div", { class: "recol-sw" }, SW.map(([name, hex]) =>
    h("button", { type: "button", class: "sw", title: name, style: "background:" + hex,
      onclick: () => { colour = name; colourField.value = name; } })));
  const sizeField = h("input", { type: "range", min: 6, max: 90, value: brush, oninput: e => { brush = +e.target.value; } });
  const eraseBtn = btn("Erase", () => { erase = !erase; eraseBtn.classList.toggle("on", erase); eraseBtn.textContent = erase ? "Erasing" : "Erase"; });
  const clearBtn = btn("Clear", () => { if (mctx) { mctx.clearRect(0, 0, mask.width, mask.height); painted = false; redraw(); } });
  tools.append(fld("Brush size", sizeField), h("div", { class: "recol-row" }, eraseBtn, clearBtn),
    fld("New colour", colourField, "Click a swatch or type a name or #hex."), swatches,
    h("div", { class: "acts" }, btn("Recolour", go, "go")));
  return card("Change a photo's colour", note("Paint over one thing — a cabinet, a wall — and change only its colour. The shape, grain and shadows stay. No graphics card, instant."),
    btn("Choose a photo", () => file.click()), file, stage, tools);
}

SCREENS.pictures = tools => {
  tools.append(folderBtn("pictures"));
  const wrap = h("div");
  if (!has("make_picture")) wrap.append(note("Picture making isn't set up on this PC yet (pictures: in config.yaml).", true));
  else {
    const form = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault();
      const v = values(form); if (!v.prompt) { form.prompt.focus(); return; }
      const [w, hh] = v.size.split("x");
      const args = { prompt: v.prompt, avoid: v.avoid, width: w, height: hh, seed: v.seed };
      await run("make_picture", args);
      say("Making it. About a minute; the result appears below.");
    } },
      fld("What to draw", h("textarea", { name: "prompt", rows: 3, placeholder: "A lighthouse on a cliff at dusk, oil painting, warm light, wide view" }), "In English: the subject, the style, the light, the framing.", "wide"),
      fld("Leave out", inp("avoid", { placeholder: "text, watermark, blur" })),
      fld("Size", sel("size", [["768x768", "Square, about a minute"], ["1024x1024", "Large square, slower"], ["1024x576", "Wide"], ["576x1024", "Tall, for a phone"]], "768x768")),
      fld("Seed", num("seed", { placeholder: "random", step: 1 }), "The same seed and words give the same picture."),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Make picture")));
    wrap.append(card("Make a picture", form, note("Runs on your graphics card. The local brain pauses until the picture is done.")));

    const edit = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault();
      const v = values(edit); if (!v.prompt) { edit.prompt.focus(); return; }
      await run("edit_picture", { prompt: v.prompt, strength: v.strength || 0.55, source: v.source, avoid: v.avoid, seed: v.seed });
      say("Changing it. About a minute; the result appears below.");
    } },
      fld("What it should become", h("textarea", { name: "prompt", rows: 2, placeholder: "the same living room, but with a dark green wooden cabinet" }), "Describe the whole result, not just the change.", "wide"),
      fld("Photo to change", inp("source", { placeholder: "leave blank to use the photo you sent in chat" }), "A file path on this PC, or blank to use the last photo you attached in the chat."),
      fld("How much to change", num("strength", { placeholder: "0.55", step: 0.05, min: 0.1, max: 0.95 }), "0.1 keeps the photo close, 0.95 changes a lot. 0.55 is a good start."),
      fld("Leave out", inp("avoid", { placeholder: "text, watermark" })),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Change photo")));
    wrap.append(card("Change a photo", edit, note("Redraws the whole picture to match, so small details shift. For a precise, one-object change, use Change a photo's colour below.")));
  }
  if (has("recolour")) wrap.append(recolourCard());
  wrap.append(jobsBox("pictures"));
  wrap.append(card("Your pictures", recent("pictures", "png,jpg,jpeg,webp", 24, true)));
  return wrap;
};

const VIDEO = {
  info: ["Show its details", []], cut: ["Keep one part", ["start", "end"]], remove: ["Take a part out", ["start", "end"]],
  join: ["Join videos", ["paths"]], convert: ["Change the format", ["format"]], shrink: ["Make it smaller", ["size_mb"]],
  music: ["Add music", ["audio", "volume"]], subtitles: ["Add subtitles", ["language", "burn"]],
  reshape: ["Reshape for a phone, square or wide", ["shape", "fill"]], speed: ["Change the speed", ["speed"]], frame: ["Save one frame as a picture", ["start"]],
};
SCREENS.video = tools => {
  tools.append(progBtn("concat", "Open Concat editor") || "", folderBtn("videos"));
  const wrap = h("div");
  if (!has("video")) { wrap.append(note("Video editing isn't on in this JARVIS (tools: video in config.yaml).", true)); return wrap; }
  const list = h("datalist", { id: "vidlist" });
  api("/api/apps/files?folder=videos&n=30&ext=mp4,mkv,mov,webm,avi,mp3,wav,m4a").then(d => d.files.forEach(f => list.append(h("option", { value: f.path }, f.name)))).catch(() => {});
  const extra = h("div", { class: "form sub" });
  const fieldFor = k => ({
    start: fld("From", inp("start", { placeholder: "0:30" }), "minutes:seconds"),
    end: fld("To", inp("end", { placeholder: "1:45" })),
    paths: fld("Videos, in order", withBrowse(h("textarea", { name: "paths", rows: 3, placeholder: "one path per line" }), { lines: true, ext: VIDEOS }), "", "wide"),
    format: fld("New format", sel("format", A.cat.video.formats.map(f => [f, f === "mp3" ? "mp3 (only the sound)" : f]), "mp4")),
    size_mb: fld("Fit into", num("size_mb", { placeholder: "25" }), "megabytes"),
    audio: fld("Music file", withBrowse(inp("audio", { placeholder: "path of an mp3" }), { ext: SOUNDS }), "", "wide"),
    volume: fld("Music volume", num("volume", { min: 0, max: 1, step: 0.05, value: "0.3" }), "0 to 1"),
    language: fld("Spoken language", sel("language", [["", "Find out by itself"], ["bg", "Bulgarian"], ["en", "English"], ["de", "German"], ["it", "Italian"], ["ru", "Russian"]], "")),
    burn: chk("burn", "Write the words into the picture (off: a separate .srt file)", true),
    shape: fld("Shape", sel("shape", A.cat.video.shapes.map(s => [s, { vertical: "Vertical, for phones", square: "Square", wide: "Wide" }[s] || s]), "vertical")),
    fill: fld("Empty space", sel("fill", [["blur", "Blurred copy behind"], ["crop", "Crop to fill"]], "blur")),
    speed: fld("Speed", num("speed", { placeholder: "2", step: 0.25 }), "2 is twice as fast, 0.5 half"),
  })[k];
  const action = sel("action", Object.entries(VIDEO).map(([k, [label]]) => [k, label]), "cut");
  const showFields = () => {
    extra.textContent = "";
    const keys = VIDEO[action.value][1];
    keys.forEach(k => extra.append(fieldFor(k)));
    if (action.value !== "info") extra.append(fld("Name for the new file", inp("output", { placeholder: "optional" })));
    form.querySelector("[name=path]").closest(".fld").hidden = action.value === "join";
  };
  action.addEventListener("change", showFields);
  const form = h("form", { id: "vform", class: "form", onsubmit: async e => {
    e.preventDefault();
    const v = values(form), args = { action: v.action };
    if (v.action === "join") args.paths = (v.paths || "").split(/\n+/).map(s => s.trim()).filter(Boolean);
    else { if (!v.path) { form.path.focus(); return; } args.path = v.path; }
    VIDEO[v.action][1].filter(k => k !== "paths").forEach(k => { args[k] = v[k]; });
    if (v.output) args.output = v.output;
    await run("video", args);
    say("Working on it. The original stays as it is; a new file is made.");
  } },
    fld("Video", withBrowse(inp("path", { list: "vidlist", placeholder: "pick a recent one, browse, or paste a path", value: A.videoPath || "" }), { ext: VIDEOS }), "", "wide"),
    fld("What to do", action), extra, h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run")), list);
  A.videoPath = "";
  showFields();
  wrap.append(card("Edit a video", form));
  if (has("video_download")) {
    const dl = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(dl); if (!v.url) return;
      await run("video_download", { url: v.url, sound_only: v.sound_only });
      say("Downloading into the Videos folder.");
    } },
      fld("Web page of the video", inp("url", { placeholder: "https://…", inputmode: "url" }), "", "wide"), chk("sound_only", "Only the sound (mp3)"),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Download")));
    wrap.append(card("Download a video", dl, note("Only videos you made, have permission for, or that are free to download.")));
  }
  const concat = A.cat.tools.filter(t => t.name.startsWith("concat__"));
  if (concat.length) {
    const pickT = sel("ctool", concat.map(t => [t.name, t.name.slice(8).replace(/_/g, " ")]), concat[0].name), holder = h("div");
    const show = () => {
      holder.textContent = "";
      const t = concat.find(x => x.name === pickT.value);
      holder.append(h("p", { class: "td" }, t.description), schemaForm(t, "video"));
    };
    pickT.addEventListener("change", show); show();
    wrap.append(card("Concat timelines", h("div", { class: "row1" }, fld(`${concat.length} tools of the Concat editor`, pickT)), holder,
      note("Multitrack timelines, captions and export. Open the Concat window with the button at the top to see the timeline.")));
  }
  wrap.append(jobsBox("video"));
  wrap.append(card("Recent videos", recent("videos", "mp4,mkv,mov,webm,avi,mp3,wav,m4a,srt,gif", 20)));
  return wrap;
};

SCREENS["3d"] = tools => {
  tools.append(progBtn("blender") || "", progBtn("freecad") || "", folderBtn("3d"));
  const wrap = h("div"), two = h("div", { class: "two" });
  if (has("blender_run")) {
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f);
      await run("blender_run", { script: v.script, name: v.name, export: v.export, render: v.render });
      say("Blender is working on it. A picture of the result appears below.");
    } },
      fld("Script", h("textarea", { name: "script", rows: 9, class: "code", spellcheck: "false" }, A.cat.examples.blender), "Ready to use: cube, cylinder, cone, sphere, torus, plane, paint, material; colours by name.", "wide"),
      fld("Name", inp("name", { placeholder: "tree" })),
      fld("Also save as", sel("export", [["", "only .blend"], ["stl", "STL, for 3D printing"], ["glb", "GLB, for web and games"], ["obj", "OBJ"]], "")),
      chk("render", "Make a picture of it", true),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run in Blender")));
    two.append(card("Blender", f));
  } else two.append(card("Blender", note("Blender isn't installed, or JARVIS can't find it.", true)));
  if (has("freecad_run")) {
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f);
      await run("freecad_run", { script: v.script, name: v.name });
      say("FreeCAD is working on it. Sizes and volume appear below.");
    } },
      fld("Script, in millimetres", h("textarea", { name: "script", rows: 9, class: "code", spellcheck: "false" }, A.cat.examples.freecad), "Ready to use: box, cylinder, cone, sphere, cut, fuse, hole, fillet, chamfer; end with show(part, 'Name').", "wide"),
      fld("Name", inp("name", { placeholder: "bracket" })),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run in FreeCAD")));
    two.append(card("FreeCAD, precise parts", f, note("Every part is saved as STL for printing and STEP.")));
  } else two.append(card("FreeCAD", note("FreeCAD isn't installed, or JARVIS can't find it.", true)));
  wrap.append(two, jobsBox("3d"), card("Your 3D files", recent("3d", "", 24)));
  return wrap;
};

const MAT = {
  paint: [["length", "Room length, m"], ["width", "Room width, m"], ["height", "Wall height, m"], ["openings", "Doors and windows, m²"],
          ["ceiling", "Ceiling too", "bool"], ["coats", "Coats", "", "2"], ["coverage", "Coverage, m² per litre", "", "10"], ["sizes", "Pack sizes, litres", "text", "15, 5, 2.5"]],
  tiles: [["area", "Area, m²"], ["length", "or length, m"], ["width", "and width, m"], ["piece", "Tile, cm", "text", "30x60"], ["pack", "m² per box"]],
  flooring: [["area", "Area, m²"], ["length", "or length, m"], ["width", "and width, m"], ["pack", "m² per pack"]],
  wallpaper: [["length", "Room length, m"], ["width", "Room width, m"], ["wall_width", "or one wall's width, m"], ["height", "Wall height, m"],
              ["roll_width", "Roll width, m", "", "0.53"], ["roll_length", "Roll length, m", "", "10.05"], ["repeat", "Pattern repeat, cm"]],
  bags: [["area", "Area, m²"], ["rate", "Use, kg per m² (per mm)"], ["thickness", "Thickness, mm"], ["bag", "Bag, kg", "", "25"]],
  concrete: [["length", "Length, m"], ["width", "Width, m"], ["thickness", "Thickness, cm"]],
};
SCREENS.store = tools => {
  tools.append(folderBtn("offers", "Offers folder"));
  const wrap = h("div"), two = h("div", { class: "two" });
  // calculator
  const tape = h("div", { class: "tape" });
  const drawTape = () => { tape.textContent = ""; A.tape.slice(-8).reverse().forEach(([q, a]) => tape.append(h("div", {}, h("span", {}, q), h("b", {}, a)))); };
  const calc = h("form", { class: "row2", onsubmit: async e => {
    e.preventDefault(); const q = values(calc).expression; if (!q) return;
    const job = await run("calculate", { expression: q }, { wait: 10, app: "store-calc" });
    if (job) { A.tape.push([q, job.state === "done" ? job.result.split(" = ").pop() : job.result.replace(/^ERROR:\s*/, "")]); drawTape(); if (job.state === "done") calc.expression.select(); }
  } }, fld("Sum", inp("expression", { placeholder: "89*3 + 6.5*2   or   120*1.2   or   45/bgn" }), "20% is 0.2; /bgn turns leva into euro"), h("button", { class: "ib go", type: "submit" }, "="));
  two.append(card("Calculator", calc, tape));
  drawTape();
  // materials
  const kind = sel("kind", Object.keys(MAT).map(k => [k, k[0].toUpperCase() + k.slice(1).replace("Bags", "Bags (adhesive, plaster, screed)")]), "paint");
  const mf = h("div", { class: "form sub" });
  const drawMat = () => {
    mf.textContent = "";
    MAT[kind.value].forEach(([k, label, type, val]) => mf.append(type === "bool" ? chk(k, label) : fld(label, type === "text" ? inp(k, { value: val || "" }) : num(k, { value: val || "" }))));
    mf.append(fld("Extra for waste, %", num("waste", { placeholder: "5" })));
  };
  kind.addEventListener("change", drawMat);
  const mat = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(mat);
    await run("materials", v, { wait: 10 });
  } }, fld("Job", kind), mf, h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Work it out")));
  drawMat();
  two.append(card("Materials", mat));
  wrap.append(two);
  // offer
  const rows = h("div", { class: "items" });
  const addRow = (it) => {
    it = it || {};
    const r = h("div", { class: "item" }, inp("iname", { placeholder: "Item", value: it.name || "" }), num("iqty", { placeholder: "Qty", value: it.qty || "1" }),
      inp("iunit", { placeholder: "pcs", value: it.unit || "" }), num("iprice", { placeholder: "Price", value: it.price || "" }),
      h("button", { class: "ib sm x", type: "button", title: "Remove this line", "aria-label": "Remove this line", onclick: () => { r.remove(); if (!rows.childElementCount) addRow(); } }, "\u00d7"));
    rows.append(r);
  };
  addRow(); addRow();
  const offer = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(offer);
    const items = [...rows.children].map(r => ({ name: r.querySelector("[name=iname]").value.trim(), qty: Number(r.querySelector("[name=iqty]").value || 1),
      unit: r.querySelector("[name=iunit]").value.trim(), price: Number(r.querySelector("[name=iprice]").value) })).filter(i => i.name && i.price >= 0);
    if (!items.length) { say("Add at least one item with a price.", true); return; }
    await run("make_offer", { customer: v.customer, items, prices: v.prices, discount: v.discount, valid_days: v.valid_days, notes: v.notes, lang: v.lang, show_bgn: v.show_bgn }, { wait: 20 });
  } },
    fld("Customer", inp("customer", { placeholder: "name or company" })),
    fld("Language", sel("lang", [["bg", "Bulgarian"], ["en", "English"]], "bg")),
    fld("Prices are", sel("prices", [["gross", "with VAT"], ["net", "without VAT (VAT added)"]], "gross")),
    fld("Discount, %", num("discount", { placeholder: "0" })),
    fld("Valid for, days", num("valid_days", { placeholder: "14", step: 1 })),
    chk("show_bgn", "Also show leva"),
    h("div", { class: "wide" }, h("div", { class: "itemh" }, h("span", {}, "Item"), h("span", {}, "Qty"), h("span", {}, "Unit"), h("span", {}, "Unit price"), h("span", {})), rows,
      btn("Add a line", () => addRow(), "sm")),
    fld("Notes", h("textarea", { name: "notes", rows: 2, placeholder: "Delivery, payment terms…" }), "", "wide"),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Make the offer")));
  wrap.append(card("Offer for a customer", offer, note("A Word file in the Offers folder, with VAT and totals worked out exactly. Not an invoice.")));
  wrap.append(jobsBox("store"), card("Recent offers", recent("offers", "docx,pdf", 12)));
  return wrap;
};

SCREENS.documents = tools => {
  const wrap = h("div");
  if (!has("search_documents")) { wrap.append(note("Document search is off (tools: documents in config.yaml).", true)); return wrap; }
  const f = h("form", { class: "row2", onsubmit: async e => {
    e.preventDefault(); const v = values(f); if (!v.query) return;
    await run("search_documents", { query: v.query, folder: v.folder, limit: 8 });
  } }, fld("Find", inp("query", { placeholder: "the offer for the bathroom tiles in March" }), "Finds the passage even when it's worded differently."),
    fld("Only in folder", withBrowse(inp("folder", { placeholder: "optional" }), { dirs: true })), h("button", { class: "ib go", type: "submit" }, "Search"));
  wrap.append(card("Search your documents", f));
  const d = S.documents, n = x => Number(x || 0).toLocaleString("en-GB");
  const st = d ? (d.files ? `${n(d.files)} files read, ${n(d.passages)} passages, ${n(d.vectors)} searchable by meaning` + (d.reading ? ". Reading now." : ".") : "Nothing read yet.") : "";
  const add = h("form", { class: "row2", onsubmit: async e => {
    e.preventDefault(); const v = values(add); if (!v.folder) return;
    await run("documents_index", { action: "add", folder: v.folder }, { wait: 15 });
  } }, fld("Add a folder to search", withBrowse(inp("folder", { placeholder: "a folder's path" }), { dirs: true })), h("button", { class: "ib", type: "submit" }, "Add"));
  wrap.append(card("What's searched", note(st),
    h("div", { class: "acts" }, btn("Read changes now", () => run("documents_index", { action: "refresh" }, { wait: 15 })),
      btn("Show the folders", () => run("documents_index", { action: "status" }, { wait: 15 }))), add));
  wrap.append(jobsBox("documents"));
  return wrap;
};

SCREENS.files = tools => {
  const wrap = h("div");
  const where = inp("path", { "aria-label": "Folder" });
  const filter = inp("filter", { placeholder: "Filter", "aria-label": "Filter by name" });
  const list = h("div", { class: "flist" }), pv = h("div", { class: "pv" });
  A.preview = f => {
    pv.textContent = "";
    const shut = btn("Close", () => { pv.textContent = ""; }, "sm");
    let body;
    if (f.kind === "image") body = h("img", { src: fileUrl(f.path), alt: f.name });
    else if (f.kind === "video" || f.kind === "audio") body = player(f);
    else {
      body = h("pre", {}, "Loading…");
      api("/api/apps/text?path=" + encodeURIComponent(f.path)).then(r => { body.textContent = r.text + (r.more ? "\n… (only the start is shown)" : ""); })
        .catch(e => { body.textContent = e.message; });
    }
    pv.append(h("div", { class: "pvh" }, h("b", {}, f.name), h("div", { class: "fa" }, btn("Open", () => openPath(f.path), "sm"), shut)), body);
    pv.scrollIntoView({ block: "nearest" });
  };
  const places = h("div", { class: "places" },
    A.cat.folders.map(f => btn(f.name, () => browse(f.path), "sm")), A.cat.drives.map(d => btn(d, () => browse(d), "sm")));
  async function browse(path) {
    let data;
    try { data = await api("/api/apps/list?path=" + encodeURIComponent(path || "")); }
    catch (e) { say(e.message, true); return; }
    A.dir = data.path; where.value = data.path; list.textContent = ""; list.data = data;
    if (data.error) { list.append(note(data.error, true)); return; }
    drawList();
  }
  function drawList() {
    const data = list.data; if (!data) return;
    const q = filter.value.trim().toLowerCase();
    list.textContent = "";
    if (data.parent) list.append(h("button", { class: "frow up", type: "button", onclick: () => browse(data.parent) }, h("i", { class: "tag" }, ".."), h("div", { class: "fn" }, h("span", {}, "Up one folder"))));
    const items = data.items.filter(i => !q || i.name.toLowerCase().includes(q));
    if (!items.length) list.append(note(q ? "Nothing here matches." : "This folder is empty."));
    items.forEach(i => {
      if (i.dir) list.append(h("button", { class: "frow dir", type: "button", onclick: () => browse(i.path) }, h("i", { class: "tag" }, "DIR"),
        h("div", { class: "fn" }, h("span", {}, i.name), h("small", {}, ago(i.mtime)))));
      else list.append(fileRow(i));
    });
    if (data.more) list.append(note(`${data.more} more not shown. Use the filter.`));
  }
  filter.addEventListener("input", drawList);
  const bar = h("form", { class: "pathbar", onsubmit: e => { e.preventDefault(); browse(where.value.trim()); } },
    btn("Up", () => list.data && list.data.parent && browse(list.data.parent), "sm"), where, h("button", { class: "ib sm", type: "submit" }, "Go"),
    A.cat.windows ? btn("Open in Explorer", () => A.dir && run("open_app", { name: A.dir }, { wait: 10, quiet: true }), "sm") : null, filter);
  wrap.append(card(null, places, bar, pv, list));
  browse(A.dir || A.cat.workspace);
  wrap.append(jobsBox("files"));
  return wrap;
};

SCREENS.weather = tools => {
  const wrap = h("div"), two = h("div", { class: "two" });
  const w = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(w);
    await run("weather", { place: v.place, days: v.days }, { wait: 30 });
  } }, fld("Place", inp("place", { placeholder: "home, or a town like Sofia, Bulgaria" })),
    fld("Days", sel("days", [["1", "Today"], ["3", "3 days"], ["5", "5 days"], ["7", "A week"]], "3")),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Get the weather")));
  two.append(card("Weather", w));
  const b = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(b); if (!v.when) return;
    await run("briefing", { when: v.when, repeat: v.repeat }, { wait: 15 });
  } }, h("div", { class: "acts wide" }, btn("Give me the briefing now", () => run("briefing", {}, { wait: 30 }), "go")),
    fld("Or every morning at", inp("when", { placeholder: "6:30" })),
    fld("Days", sel("repeat", [["daily", "Every day"], ["weekdays", "Weekdays"], ["weekly", "Once a week"]], "weekdays")),
    h("div", { class: "acts" }, h("button", { class: "ib", type: "submit" }, "Set it")));
  if (has("briefing")) two.append(card("Briefing", b, note("Date, weather at home and today's reminders. Set your town under briefing: in config.yaml.")));
  wrap.append(two, jobsBox("weather"));
  return wrap;
};

SCREENS.reminders = tools => {
  const wrap = h("div"), two = h("div", { class: "two" });
  if (!has("remind_me")) { wrap.append(note("Reminders are off (tools: reminders in config.yaml).", true)); return wrap; }
  const r = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(r); if (!v.when || !v.text) return;
    const job = await run("remind_me", v, { wait: 10 });
    if (job && job.state === "done") { r.reset(); list.refresh(); }
  } }, fld("When", inp("when", { placeholder: "18:30, in 20 minutes, tomorrow 9:00, friday 17:00" }), "", "wide"),
    fld("What", inp("text", { placeholder: "call the supplier" }), "", "wide"),
    fld("Repeat", sel("repeat", [["", "Once"], ["daily", "Every day"], ["weekdays", "Weekdays"], ["weekly", "Every week"]], "")),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Set reminder")));
  const t = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(t); if (!v.duration) return;
    const job = await run("set_timer", v, { wait: 10 });
    if (job && job.state === "done") { t.reset(); list.refresh(); }
  } }, fld("How long", inp("duration", { placeholder: "10 minutes" })), fld("For", inp("label", { placeholder: "tea" })),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Start timer")),
    h("div", { class: "acts wide" }, ["5 minutes", "10 minutes", "25 minutes", "1 hour"].map(d => btn(d, async () => { await run("set_timer", { duration: d }, { wait: 10 }); list.refresh(); }, "sm"))));
  two.append(card("Reminder", r), card("Timer", t));
  const list = h("div", { class: "remlist" });
  list.refresh = async () => {
    let data; try { data = await api("/api/reminders"); } catch (e) { return; }
    list.textContent = "";
    if (!data.reminders.length) { list.append(note("Nothing set.")); return; }
    data.reminders.forEach(x => list.append(h("div", { class: "frow" }, h("i", { class: "tag" }, x.timer ? "TMR" : "REM"),
      h("div", { class: "fn" }, h("span", {}, x.text), h("small", {}, x.when + (x.repeat ? `, repeats ${x.repeat}` : ""))),
      h("div", { class: "fa" }, btn("Cancel", async () => { try { await api("/api/reminders/cancel", { id: x.id }); } catch (e) {} list.refresh(); if (window.loadReminders) loadReminders(); }, "sm")))));
  };
  list.refresh();
  wrap.append(two, card("Set now", list), jobsBox("reminders"));
  return wrap;
};

/* ---- Mail ---- */
const MAILBOXES = [["inbox", "Inbox"], ["starred", "Starred"], ["sent", "Sent"], ["drafts", "Drafts"], ["spam", "Spam"], ["trash", "Trash"], ["all", "All mail"]];
SCREENS.mail = tools => {
  const wrap = h("div");
  if (!has("mail_send")) { wrap.append(note("Email is off (tools: disabled has mail in config.yaml).", true)); return wrap; }
  if (!A.cat.mail || !A.cat.mail.set) { wrap.append(mailConnect()); return wrap; }
  const M = A.mail = A.mail || { folder: "inbox", q: "", unread: false, open: null };
  tools.append(btn("Write an email", () => compose({}), "sm go"), btn("Check for new mail", () => list.refresh(), "sm"));
  const find = h("form", { class: "mailfind", onsubmit: e => { e.preventDefault(); M.q = values(find).q; list.refresh(); } },
    sel("folder", MAILBOXES, M.folder), inp("q", { value: M.q, placeholder: "Search (on Gmail: from:petar has:attachment)", "aria-label": "Search mail" }),
    chk("unread", "Unread only", M.unread), h("button", { class: "ib", type: "submit" }, "Find"));
  find.querySelector("[name=folder]").addEventListener("change", e => { M.folder = e.target.value; M.open = null; list.refresh(); });
  find.querySelector("[name=unread]").addEventListener("change", e => { M.unread = e.target.checked; list.refresh(); });
  const list = h("div", { class: "mlist", role: "list" }), pane = h("div", { class: "mpane" });
  list.refresh = async () => {
    list.textContent = ""; list.append(note("Reading your " + (MAILBOXES.find(x => x[0] === M.folder) || [, M.folder])[1].toLowerCase() + "…"));
    let d;
    try { d = await api(`/api/mail/list?folder=${encodeURIComponent(M.folder)}&q=${encodeURIComponent(M.q)}&unread=${M.unread ? 1 : 0}&n=40`); }
    catch (e) { list.textContent = ""; list.append(note(e.message, true)); return; }
    list.textContent = "";
    list.append(h("small", { class: "mcount" }, `${d.total} ${M.q || M.unread ? "found" : "in " + d.folder}` + (d.total > d.items.length ? `, newest ${d.items.length} shown` : "")));
    if (!d.items.length) { list.append(note(M.q ? "Nothing matches. Try fewer words." : "Nothing here.")); return; }
    d.items.forEach(m => list.append(h("button", { class: "mrow" + (m.unread ? " unread" : "") + (M.open === m.uid ? " on" : ""), type: "button", role: "listitem",
      onclick: e => { list.querySelectorAll(".mrow.on").forEach(n => n.classList.remove("on")); e.currentTarget.classList.add("on"); e.currentTarget.classList.remove("unread"); openMail(m.uid); } },
      h("span", { class: "mfrom" }, m.from_name || m.from_addr, m.starred ? h("i", { class: "star", title: "Starred" }, "★") : null),
      h("span", { class: "mwhen" }, m.when), h("span", { class: "msub" }, m.subject, m.attachment ? h("i", { class: "clip", title: "Has attachments" }, " +file") : null))));
  };
  async function openMail(uid) {
    M.open = uid; pane.textContent = ""; pane.append(note("Opening…"));
    let m; try { m = await api(`/api/mail/message?uid=${encodeURIComponent(uid)}&folder=${encodeURIComponent(M.folder)}`); }
    catch (e) { pane.textContent = ""; pane.append(note(e.message, true)); return; }
    pane.textContent = "";
    const act = (label, action, extra) => btn(label, async () => {
      const job = await run("mail_manage", { action, uid, folder: M.folder, ...(extra || {}) }, { wait: 20 });
      if (job && job.state === "done") { if (["archive", "spam", "trash", "move"].includes(action)) { pane.textContent = ""; pane.append(note("Moved.")); } list.refresh(); }
    }, "sm");
    pane.append(h("header", { class: "mhead" }, h("h3", {}, m.subject),
      h("p", {}, h("b", {}, "From "), m.from), h("p", {}, h("b", {}, "To "), m.to), m.cc ? h("p", {}, h("b", {}, "Cc "), m.cc) : null, h("p", { class: "dim" }, m.date),
      h("div", { class: "acts" }, btn("Reply", () => compose({ reply: m }), "sm go"), btn("Reply all", () => compose({ reply: m, all: true }), "sm"),
        btn("Forward", () => compose({ forward: m }), "sm"), act(m.starred ? "Unstar" : "Star", m.starred ? "unstar" : "star"), act("Mark unread", "unread"),
        M.folder === "inbox" ? act("Archive", "archive") : null, M.folder !== "spam" ? act("Spam", "spam") : act("Not spam", "inbox"), M.folder !== "trash" ? act("Trash", "trash") : null)));
    if (m.attachments.length) pane.append(h("div", { class: "matt" }, m.attachments.map(a => h("span", { class: "chip" }, a.name, h("small", {}, " " + size(a.size)),
      btn("Save", () => run("mail_read", { uid, folder: M.folder, save: a.name }, { wait: 30 }), "sm")))),
      m.attachments.length > 1 ? btn("Save all", () => run("mail_read", { uid, folder: M.folder, save: "all" }, { wait: 60 }), "sm") : null);
    pane.append(h("div", { class: "mtext" }, m.text || "(This email has no text.)"));
  }
  function compose(o) {
    const r = o.reply, f = o.forward;
    const addr = s => (s.match(/<([^>]+)>/) || [, s])[1].trim();
    let to = o.to || "", cc = "", subject = "", body = "";
    if (r) {
      to = addr(r.reply_to || r.from);
      if (o.all) cc = [r.to, r.cc].join(",").split(",").map(x => x.trim()).filter(x => x && !x.toLowerCase().includes((A.cat.mail.address || "").toLowerCase())).join(", ");
      subject = /^\s*re:/i.test(r.subject) ? r.subject : "Re: " + r.subject;
    }
    if (f) { subject = "Fwd: " + f.subject; body = `\n\n---------- Forwarded message ----------\nFrom: ${f.from}\nDate: ${f.date}\nSubject: ${f.subject}\nTo: ${f.to}\n\n${f.text}`; }
    const form = h("form", { class: "form", onsubmit: e => e.preventDefault() },
      fld("To", inp("to", { value: to, placeholder: "name@example.com, another@example.com", inputmode: "email" }), "Separate addresses with commas.", "wide"),
      fld("Cc", inp("cc", { value: cc }), "", "wide"), fld("Subject", inp("subject", { value: subject }), "", "wide"),
      fld("Message", h("textarea", { name: "body", rows: 10 }, body), r ? "The email you're answering is quoted below your text when it's sent." : "", "wide"),
      fld("Attachments", withBrowse(h("textarea", { name: "attachments", rows: 2, placeholder: "one file per line" }), { lines: true }), "Up to about 20 MB in all.", "wide"),
      h("div", { class: "acts" }, btn("Send", () => go(false), "go"), btn("Save as draft", () => go(true)), btn("Discard", () => box.remove())));
    async function go(draft) {
      const v = values(form);
      if (!v.to) { say("Who is it to?", true); return; }
      const args = { to: v.to, cc: v.cc, subject: v.subject, body: v.body, draft, attachments: v.attachments.split("\n").map(x => x.trim()).filter(Boolean) };
      if (r && !f) { args.reply_to_uid = r.uid; args.folder = M.folder; }
      const job = await run("mail_send", args, { wait: 45 });
      if (job && job.state === "done") { box.remove(); say(draft ? "Saved in Drafts." : "Sent."); if (M.folder === "sent" || M.folder === "drafts") list.refresh(); }
    }
    document.querySelectorAll(".mcompose").forEach(n => n.remove());
    const box = card(r ? "Reply" : f ? "Forward" : "New email", form); box.classList.add("mcompose");
    wrap.prepend(box);
    box.scrollIntoView({ block: "start" });
    form.querySelector(r ? "[name=body]" : "[name=to]").focus();
  }
  wrap.append(card(null, find), h("div", { class: "mailgrid" }, list, pane));
  pane.append(note("Pick an email to read it."));
  list.refresh();
  if (M.open) openMail(M.open);
  if (A.mailTo) { const t = A.mailTo; A.mailTo = null; setTimeout(() => compose({ to: t }), 0); }
  wrap.append(h("details", { class: "card mset" }, h("summary", {}, "Mailbox: " + A.cat.mail.address),
    h("p", { class: "anote" }, "The password stays on this PC, in JARVIS's private folder. JARVIS sends on your word to addresses you give him or contacts you name; any other address is shown to you first."),
    btn("Disconnect this mailbox", async () => { try { await api("/api/mail", { forget: true }); A.cat = await api("/api/apps"); A.mail = null; draw(); } catch (e) { say(e.message, true); } }, "sm")),
    jobsBox("mail"));
  return wrap;
};
function mailConnect() {
  const hint = h("p", { class: "anote" });
  const form = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(form);
    say("Checking with your mail provider…");
    const b = form.querySelector("button[type=submit]"); b.disabled = true;
    try { await api("/api/mail", v); A.cat = await api("/api/apps"); say("Connected."); draw(); }
    catch (err) { say(err.message, true); hint.textContent = err.message; hint.className = "anote warn"; }
    finally { b.disabled = false; }
  } },
    fld("Your email address", inp("address", { type: "email", inputmode: "email", placeholder: "you@gmail.com", required: true }), "", "wide"),
    fld("Password", inp("password", { type: "password", autocomplete: "new-password", required: true }), "For Gmail and Yahoo, an app password (16 letters), not your normal one.", "wide"),
    fld("Your name on emails", inp("name", { placeholder: "Ivaylo, Hameleon" })),
    h("details", { class: "wide" }, h("summary", {}, "Server settings (filled in for you)"),
      h("div", { class: "form sub" }, fld("IMAP server", inp("imap_host")), fld("IMAP port", num("imap_port", { placeholder: "993" })),
        fld("SMTP server", inp("smtp_host")), fld("SMTP port", num("smtp_port", { placeholder: "465" }), "465 or 587"))),
    hint, h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Connect")));
  form.querySelector("[name=address]").addEventListener("change", async e => {
    const a = e.target.value.trim(); if (!a.includes("@")) return;
    try {
      const g = await api("/api/mail/guess?address=" + encodeURIComponent(a));
      hint.textContent = g.error || g.hint || ""; hint.className = "anote" + (g.error ? " warn" : "");
      ["imap_host", "imap_port", "smtp_host", "smtp_port"].forEach(k => { if (g[k]) form.querySelector(`[name=${k}]`).value = g[k]; });
    } catch (err) {}
  });
  return h("div", {}, card("Connect your mailbox", h("p", { class: "anote" }, "JARVIS reads, sorts and writes email from your own address. Gmail: turn on 2-Step Verification, then make an app password at myaccount.google.com/apppasswords. abv.bg and mail.bg: switch on IMAP in their webmail settings first."), form));
}

/* ---- WhatsApp and calls ---- */
SCREENS.messages = tools => {
  const wrap = h("div");
  if (!has("send_whatsapp")) { wrap.append(note("Messages are off (tools: disabled has messages in config.yaml).", true)); return wrap; }
  if (!A.cat.windows) wrap.append(note("WhatsApp and calls work on the Windows PC, through WhatsApp Desktop and Phone Link.", true));
  const people = h("datalist", { id: "msgpeople" });
  api("/api/contacts").then(d => d.contacts.filter(c => c.phone).forEach(c => people.append(h("option", { value: c.name }, c.phone)))).catch(() => {});
  const form = h("form", { class: "form", onsubmit: e => e.preventDefault() },
    fld("To", inp("to", { list: "msgpeople", value: A.waTo || "", placeholder: "0888 123 456, or a contact's name" }), "A name works once the contact has a number.", "wide"),
    fld("Message", h("textarea", { name: "text", rows: 4, placeholder: "Running 10 minutes late." }), "", "wide"),
    h("div", { class: "acts" },
      btn("Send on WhatsApp", () => send(true), "go"), btn("Write it in WhatsApp, I'll send", () => send(false)),
      btn("Call", async () => { const v = values(form); if (!v.to) return say("Who should I ring?", true); await run("phone_call", { to: v.to }, { wait: 15 }); })), people);
  A.waTo = null;
  async function send(really) {
    const v = values(form);
    if (!v.to || !v.text) { say(v.to ? "Write the message first." : "Who is it to?", true); return; }
    const job = await run("send_whatsapp", { to: v.to, text: v.text, send: really }, { wait: 40 });
    if (job && job.state === "done" && really) form.querySelector("[name=text]").value = "";
  }
  wrap.append(card("Message or call", form),
    card("Before the first message", h("p", { class: "anote" }, "WhatsApp Desktop (free in the Microsoft Store) must be open once and linked to your phone. Calls ring through Phone Link with your phone paired over Bluetooth. Both are one-time steps on your side. JARVIS writes to numbers you give him and contacts you name; any other number is shown to you first.")),
    jobsBox("messages"));
  return wrap;
};

/* ---- Phone line: JARVIS's own number (Twilio), he talks on calls himself ---- */
const PHONE_STATES = { ringing: "Ringing", talking: "On the call", done: "Ended", "no answer": "No answer", failed: "Failed" };
SCREENS.phone = tools => {
  const wrap = h("div");
  if (!has("ai_call")) { wrap.append(note("The phone line is off (tools: disabled has phone in config.yaml).", true)); return wrap; }
  const body = h("div");
  tools.append(btn("Refresh", () => refresh(), "sm"));
  async function post(b, ok) {
    try { await api("/api/phone", b); if (ok) say(ok); refresh(); return true; } catch (e) { say(e.message, true); return false; }
  }
  async function refresh() {
    let d; try { d = await api("/api/phone"); } catch (e) { body.textContent = ""; body.append(card(null, note(e.message, true))); return; }
    body.textContent = "";
    if (d.installed) body.append(card("Not installed yet", note("JARVIS can't make calls yet: " + d.installed + ".", true)));
    if (!d.configured) { body.append(connectCard()); return; }
    const s = d.settings;
    // a call now
    if (d.live.length) body.append(card("Now", ...d.live.map(c => h("div", { class: "frow" }, h("i", { class: "tag" }, c.direction === "inbound" ? "IN" : "OUT"),
      h("div", { class: "fn" }, h("span", {}, (c.who || c.to || c.from) + " · " + (PHONE_STATES[c.status] || c.status)), h("small", {}, c.goal || "Taking a message"))))));
    // place a call
    const people = h("datalist", { id: "telpeople" });
    api("/api/contacts").then(r => r.contacts.filter(c => c.phone).forEach(c => people.append(h("option", { value: c.name }, c.phone)))).catch(() => {});
    const form = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(form);
      if (!v.to || !v.purpose) return say(v.to ? "Say what the call is for." : "Who should JARVIS call?", true);
      const job = await run("ai_call", { to: v.to, purpose: v.purpose, language: v.language }, { wait: 60 });
      if (job && job.state === "done") { form.querySelector("[name=purpose]").value = ""; refresh(); }
    } },
      fld("Call", inp("to", { list: "telpeople", placeholder: "+359 888 123 456, or a contact's name" }), "With the country code, or a saved contact.", "wide"),
      fld("What for", h("textarea", { name: "purpose", rows: 3, placeholder: "Book a table for two tonight at 8, name Ivaylo. If 8 is full, 8:30 is fine." }),
        "Give every detail they may ask for. JARVIS sticks to this.", "wide"),
      fld("Language", sel("language", [["en", "English"], ["bg", "Bulgarian" + (d.bulgarian ? "" : " (needs the Bulgarian voice below)")]], s.language)),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Call now")), people);
    body.append(card("JARVIS makes a call", form,
      note(`From ${d.number}. He opens with "this is ${s.owner ? s.owner + "'s" : "your"} AI assistant", talks with ${d.brain}, and hangs up by himself; at most ${s.max_minutes} minutes. His report comes to the Assistant page, aloud, and here.`)));
    // answering
    if (d.kind === "verified") body.append(card("Answering", note("JARVIS calls from your own mobile (" + d.number + "), so people see your number. Answering calls needs a number you got in Twilio; your mobile still rings your phone.")));
    else body.append(card("Answering",
      h("div", { class: "acts" }, h("b", {}, d.answering ? "ON: JARVIS answers calls to " + d.number + " and takes a message." : "Off: calls to " + d.number + " don't reach JARVIS."),
        btn(d.answering ? "Switch off" : "Switch on", () => post({ answering: !d.answering }, d.answering ? "Answering is off." : "Answering is on."), d.answering ? "sm" : "sm go")),
      note("When on, the line stays open while JARVIS runs (a Cloudflare tunnel to this PC; Twilio's signature is checked on every call).")));
    // recent calls
    const list = h("div", { class: "remlist" });
    if (!d.calls.length) list.append(note("No calls yet."));
    d.calls.forEach(c => {
      const when = new Date(c.created * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
      const head = (c.direction === "inbound" ? "From " : "To ") + (c.who || c.to || c.from) + " · " + when + " · " + (PHONE_STATES[c.status] || c.status) +
        (c.seconds ? " · " + Math.max(1, Math.round(c.seconds / 60)) + " min" : "");
      list.append(h("details", { class: "card" }, h("summary", {}, head),
        c.goal ? h("p", { class: "anote" }, "Purpose: " + c.goal) : null,
        h("p", { class: "mtext" }, c.report || c.error || "No report."),
        (c.transcript || []).length ? h("div", { class: "mtext" }, c.transcript.map(t => h("div", {}, h("b", {}, t.who === "them" ? "Them: " : "JARVIS: "), t.text))) : null));
    });
    body.append(card("Recent calls", list));
    // settings
    const set = h("form", { class: "form", onsubmit: e => { e.preventDefault(); const v = values(set);
      post({ settings: { owner: v.owner, brain: v.brain, claude_model: v.claude_model, max_minutes: Number(v.max_minutes) || 10, language: v.language } }, "Saved."); } },
      fld("Your name on calls", inp("owner", { value: s.owner, placeholder: "Ivaylo" }), "\"This is JARVIS, Ivaylo's AI assistant\"."),
      fld("Call brain", sel("brain", [["auto", "Auto (Claude if there's a key)"], ["claude", "Claude"], ["local", "Local brain"]], s.brain)),
      fld("Claude model", sel("claude_model", [["claude-haiku-5-5", "Haiku 5.5 (fastest, cheapest)"], ["claude-sonnet-5-5", "Sonnet 5.5 (smarter)"]], s.claude_model)),
      fld("Longest call (minutes)", num("max_minutes", { value: s.max_minutes, min: 1, max: 60, step: 1 })),
      fld("Usual language", sel("language", [["en", "English"], ["bg", "Bulgarian"]], s.language)),
      h("div", { class: "acts" }, h("button", { class: "ib", type: "submit" }, "Save")));
    const az = h("form", { class: "form", onsubmit: e => { e.preventDefault(); const v = values(az); post({ azure: { key: v.key, region: v.region } }, v.key ? "Bulgarian voice saved." : "Bulgarian voice removed."); } },
      fld("Azure Speech key", inp("key", { type: "password", autocomplete: "new-password", placeholder: d.bulgarian ? "saved (type a new one to replace)" : "" })),
      fld("Region", inp("region", { placeholder: "westeurope" })),
      h("div", { class: "acts" }, h("button", { class: "ib", type: "submit" }, "Save")));
    body.append(h("details", { class: "card" }, h("summary", {}, "Settings"), set),
      h("details", { class: "card" }, h("summary", {}, "Bulgarian voice " + (d.bulgarian ? "(on)" : "(off)")),
        note("JARVIS's own voice speaks English only. For calls in Bulgarian he uses Microsoft's Azure Speech (free for 5 hours of listening and 500,000 characters of speech a month): make a Speech resource at portal.azure.com, then paste its key and region here."), az),
      h("details", { class: "card" }, h("summary", {}, "Twilio account"), note("Number " + d.number + ". The keys stay on this PC (data/phone.key)."),
        h("div", { class: "acts" }, btn("Disconnect", () => post({ forget: true }, "Disconnected."), "sm"), d.up ? btn("Close the line now", () => post({ stop: true }, "Line closed."), "sm") : null)));
  }
  function connectCard() {
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f);
      say("Checking with Twilio…");
      if (await post({ account_sid: v.account_sid, auth_token: v.auth_token, number: v.number }, "Connected.")) f.reset();
    } },
      fld("Account SID", inp("account_sid", { placeholder: "AC…", required: true }), "Twilio Console, home page, Account Info."),
      fld("Auth Token", inp("auth_token", { type: "password", autocomplete: "new-password", required: true }), "Right under it; press Show, then copy."),
      fld("Number to call from", inp("number", { type: "tel", placeholder: "+359 88 123 4567", required: true }), "A number you got in Twilio, or your own mobile that Twilio verified (then people see your number). With +."),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Connect")));
    return card("Connect your Twilio number", note("JARVIS calls from your Twilio number, or from your own verified mobile, and talks himself. Paste the three things from twilio.com/console. They stay on this PC; JARVIS checks them with Twilio first."), f);
  }
  A.phoneRefresh = refresh;
  wrap.append(body, jobsBox("phone"));
  refresh();
  return wrap;
};

/* ---- Business apps (Odoo, Twenty, Akaunting, Chatwoot, listmonk, Mautic, Postiz, n8n, OpenHands) ---- */
// Find the list of records in an app's answer: [..], {data: [..]}, {data: {people: [..]}}, Mautic's {contacts: {"12": {..}}}.
function records(d, depth) {
  depth = depth || 0;
  if (Array.isArray(d)) return d.length && typeof d[0] === "object" && d[0] ? d : (depth ? null : d);
  if (!d || typeof d !== "object" || depth > 3) return null;
  const vals = Object.values(d);
  if (vals.length && vals.every(v => v && typeof v === "object" && !Array.isArray(v) && "id" in v)) return vals;
  for (const k of ["data", "payload", "results", "items", "records", "result"]) if (d[k] !== undefined) { const r = records(d[k], depth + 1); if (r) return r; }
  for (const v of vals) if (Array.isArray(v) && v.length && v[0] && typeof v[0] === "object") return v;
  for (const v of vals) if (v && typeof v === "object" && !Array.isArray(v)) { const r = records(v, depth + 1); if (r) return r; }
  return null;
}
function cellText(v) {
  if (v == null || v === false) return "";
  if (Array.isArray(v)) return v.length === 2 && typeof v[0] === "number" && typeof v[1] === "string" ? v[1] : v.map(cellText).filter(Boolean).join(", ");
  if (typeof v === "object") return Object.values(v).filter(x => x != null && typeof x !== "object" && x !== "").slice(0, 3).join(" ");
  if (typeof v === "string" && /^\d{4}-\d\d-\d\d[T ]\d\d:\d\d/.test(v)) {  // 2026-12-17T06:26:58Z -> 17 Dec 2026, 08:26
    const d = new Date(v.replace(" ", "T"));
    if (!isNaN(d)) return d.toLocaleString("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  return String(v);
}
const BIZCOLS = ["name", "display_name", "title", "subject", "firstname", "lastname", "email", "emails", "primaryEmail", "phone", "phones",
  "partner_id", "status", "state", "payment_state", "amount_total", "amount", "total", "list_price", "qty_available", "subscriber_count",
  "document_number", "due_at", "createdAt", "created_at", "date_added", "active", "type"];
function recordTable(rows) {
  const keys = Object.keys(rows[0] || {});
  let cols = BIZCOLS.filter(k => keys.includes(k)).slice(0, 6);
  if (!cols.length) cols = keys.filter(k => !/^(id|_|__)/.test(k) && cellText(rows[0][k]).length < 80).slice(0, 6);
  const t = h("table", { class: "btable" }, h("thead", {}, h("tr", {}, cols.map(c => h("th", { scope: "col" }, c.replace(/_/g, " "))))),
    h("tbody", {}, rows.slice(0, 60).map(r => h("tr", {}, cols.map(c => h("td", {}, cellText(r[c]).slice(0, 120)))))));
  return h("div", { class: "btwrap" }, t, rows.length > 60 ? note(`First 60 of ${rows.length}.`) : null);
}
const ADMIN_PATH = { shopify: "/admin", woocommerce: "/wp-admin/admin.php?page=wc-admin" };
SCREENS.business = tools => {
  const wrap = h("div");
  if (!has("business_call")) { wrap.append(note("Business apps are off (tools: disabled has business in config.yaml).", true)); return wrap; }
  const B = A.biz = A.biz || { open: null, data: null };
  const grid = h("div", { class: "bizgrid" }), top = h("div"), detail = h("div");
  tools.append(btn("Check again", () => refresh(), "sm"));
  async function refresh() {
    try { B.data = await api("/api/business"); } catch (e) { top.textContent = ""; top.append(card(null, note(e.message, true))); return; }
    paint();
  }
  const stateOf = a => !a.stack ? ["Runs elsewhere", ""] : a.running ? ["Running", "on"] : a.installed ? ["Stopped", ""] : ["Not installed", "off"];
  function paint() {
    const d = B.data;
    top.textContent = "";
    top.append(card("Where they run", note(!d.docker
      ? "Docker Desktop isn't installed yet. It runs these apps on this PC (each one only reachable from here). Install it once: scripts\\business\\install_docker.ps1. Apps in their own cloud work without it: just connect them."
      : d.engine ? "Docker Desktop is running. Start an app when you need it and stop it after; the PC has 16 GB, and Postiz, Twenty and Chatwoot are the heavy ones."
      : "Docker Desktop is installed but not running: starting an app starts it.")));
    grid.textContent = "";
    d.apps.forEach(a => {
      const [st, cls] = stateOf(a);
      const tile = h("article", { class: "biz" + (B.open === a.id ? " sel" : ""), "data-app": a.id },
        h("div", { class: "bh" }, h("i", { class: "tag" }, a.title.slice(0, 3).toUpperCase()),
          h("div", {}, h("b", {}, a.title), h("small", {}, a.what))),
        h("div", { class: "bchips" }, h("span", { class: "bst " + cls }, st), h("span", { class: "bst " + (a.connected ? "on" : "") }, a.connected ? "Connected" : "Not connected")),
        h("div", { class: "acts" },
          btn(B.open === a.id ? "Close" : "Open screen", () => { B.open = B.open === a.id ? null : a.id; paint(); if (B.open) detail.scrollIntoView({ block: "start" }); }, "sm go"),
          (a.running || !a.stack) && a.url ? btn("Open in browser", () => run("open_web", { url: a.url + (ADMIN_PATH[a.id] || "") }, { wait: 10, quiet: true }), "sm") : null,
          a.stack && a.running ? btn("Stop", () => server(a, "stop"), "sm") : null,
          a.stack && !a.running && (a.installed || a.id !== "akaunting") ? btn(a.installed ? "Start" : "Install and start", () => server(a, "start"), "sm") : null,
          a.id === "akaunting" && !a.installed ? btn("Set up", () => { B.open = a.id; paint(); detail.scrollIntoView({ block: "start" }); }, "sm") : null));
      grid.append(tile);
    });
    detail.textContent = "";
    const a = d.apps.find(x => x.id === B.open);
    if (a) detail.append(appScreen(a));
  }
  async function server(a, action) {
    say(action === "stop" ? `Stopping ${a.title}…` : a.installed ? `Starting ${a.title}…` : `Downloading and starting ${a.title}: the first time takes a few minutes.`);
    const job = await run("business_server", { app: a.id, action }, { wait: action === "stop" ? 60 : 900 });
    if (job && job.state !== "queued" && job.state !== "running") refresh();
  }
  function appScreen(a) {
    const box = h("div");
    if (a.id === "akaunting" && !a.installed) {
      const f = h("form", { class: "form", onsubmit: async e => {
        e.preventDefault(); const v = values(f);
        try { const job = await api("/api/business/first", { app: "akaunting", ...v }); keep(job); reveal(job); f.reset(); say("Akaunting is being set up: a few minutes."); }
        catch (err) { say(err.message, true); }
      } }, fld("Your login email", inp("admin_email", { type: "email", required: true })),
        fld("Your password", inp("admin_password", { type: "password", minlength: 8, required: true, autocomplete: "new-password" }), "8 or more characters. Used for this one setup and not kept by JARVIS."),
        fld("Company name", inp("company_name", { placeholder: "Hameleon" })), fld("Company email", inp("company_email", { type: "email" })),
        h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Install and start Akaunting")));
      box.append(card("Akaunting's first start", note("Akaunting makes its admin login from what you type here."), f));
    }
    box.append(card(a.title + ": first steps", note(a.first), h("p", { class: "anote" }, "Docs: ", h("span", { class: "mono" }, a.docs))));
    const keyIn = inp("key", { type: "password", autocomplete: "new-password", placeholder: a.connected ? "saved: paste a new one to change it" : "paste it here" });
    const extra = [];
    if (a.fields.includes("user")) extra.push(fld(a.auth === "token" ? "API user name" : a.auth === "shopify" ? "Client ID" : a.id === "woocommerce" ? "Consumer key (ck_…)" : "User (your login)", inp("user", { value: a.user })));
    if (a.fields.includes("db")) extra.push(fld("Database name", inp("db", { value: a.db, placeholder: "the one you made in Odoo" })));
    if (a.fields.includes("account_id")) extra.push(fld("Account number", inp("account_id", { value: a.account_id, inputmode: "numeric" }), "Fills itself in"));
    if (a.fields.includes("company_id")) extra.push(fld("Company number", inp("company_id", { value: a.company_id || "1", inputmode: "numeric" })));
    const conn = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(conn);
      say(`Checking ${a.title}…`);
      try { await api("/api/business", { app: a.id, ...v }); keyIn.value = ""; say(`${a.title} is connected. JARVIS can use it now.`); refresh(); }
      catch (err) { say(err.message, true); }
    } }, fld("Address", inp("url", { value: a.url, inputmode: "url", placeholder: { shopify: "https://your-shop.myshopify.com", woocommerce: "https://your-shop-address" }[a.id] || "" }), a.stack ? "This PC's copy, or the app's cloud address" : ""),
      a.auth !== "none" ? fld(a.id === "woocommerce" ? "Consumer secret (cs_…)" : a.auth === "basic" ? "Password" : a.auth === "shopify" ? "Client secret (or shpat_ token)" : "API key", keyIn) : null, ...extra,
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, a.connected ? "Save and check" : "Connect"),
        a.connected ? btn("Forget the key", async () => { try { await api("/api/business", { app: a.id, forget: true }); say(`${a.title}'s key is gone.`); refresh(); } catch (err) { say(err.message, true); } }, "sm") : null));
    box.append(card("Connect " + a.title, note(a.key_where), conn));
    if (a.connected && a.looks.length) {
      const out = h("div", { class: "blook" });
      const looks = h("div", { class: "acts" }, a.looks.map(([label, method, path, body]) => btn(label, async () => {
        out.textContent = ""; out.append(note(`Asking ${a.title}…`));
        const job = await run("business_call", body ? { app: a.id, method, path, body } : { app: a.id, method, path }, { wait: 40, quiet: true });
        out.textContent = "";
        if (!job || job.state === "failed") { out.append(note(job ? job.result.replace(/^ERROR:\s*/, "") : "It didn't run.", true)); return; }
        let data = null; try { data = JSON.parse(job.result.slice(job.result.indexOf("\n") + 1)); } catch (e) {}
        const rows = records(data);
        out.append(h("h4", { class: "bh4" }, label), rows && rows.length ? recordTable(rows) : rows ? note("Nothing there yet.") : h("pre", { class: "jr" }, job.result));
      }, "sm")));
      box.append(card("Look inside", looks, out));
    }
    if (a.connected) {
      const raw = h("form", { class: "form", onsubmit: async e => {
        e.preventDefault(); const v = values(raw); if (!v.path) return;
        const args = { app: a.id, method: v.method, path: v.path };
        if (v.body) { try { args.body = JSON.parse(v.body); } catch (err) { say("The body isn't valid JSON.", true); return; } }
        run("business_call", args, { wait: 40 });
      } }, fld("Method", sel("method", [["GET", "GET (read)"], ["POST", "POST (create)"], ["PATCH", "PATCH (change)"], ["PUT", "PUT"], ["DELETE", "DELETE (asks first)"]], a.id === "odoo" ? "POST" : "GET")),
        fld("Path", inp("path", { placeholder: (a.looks[0] || [])[2] || "" })), h("label", { class: "fld wide" }, h("span", {}, "Body (JSON)"), h("textarea", { name: "body", rows: 4, spellcheck: "false", placeholder: '{"name": "Petar"}' })),
        h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run")));
      box.append(card("Anything else (the app's API)", raw));
    }
    return box;
  }
  wrap.append(top, card("Apps", grid), detail, jobsBox("business"));
  if (B.data) paint();
  refresh();
  return wrap;
};

/* ---- Shop dashboard: sales, best sellers, stock running low and money, from the connected apps ---- */
const SHOP_PERIODS = [["today", "Today"], ["7d", "7 days"], ["30d", "30 days"], ["month", "This month"]];
function fmtMoney(v, c, compact) {
  try { return new Intl.NumberFormat("en-GB", { style: "currency", currency: c || "EUR", notation: compact ? "compact" : "standard", maximumFractionDigits: compact ? 1 : 2, minimumFractionDigits: compact ? 0 : 2 }).format(v || 0); }
  catch (e) { return (v || 0).toFixed(2) + " " + (c || ""); }
}
const dayDate = iso => new Date(iso + "T12:00:00");
const dayLong = iso => dayDate(iso).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
const whenShort = iso => { const t = new Date(iso); return isNaN(t) ? "" : t.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }); };
const stat = (label, value) => h("div", { class: "sstat" }, h("span", {}, label), h("b", {}, value));
const numTd = v => h("td", { class: "num" }, v);
function simpleTable(head, rows, numCols, nowrap) {
  numCols = numCols || [];
  return h("div", { class: "btwrap" }, h("table", { class: "btable" + (nowrap ? " nowrap" : "") },
    h("thead", {}, h("tr", {}, head.map((c, i) => h("th", { scope: "col", class: numCols.includes(i) ? "num" : null }, c)))),
    h("tbody", {}, rows)));
}
function niceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v))), m = v / p;
  return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
}
// Sales per day as columns: one series, so no legend; the hover tip and the table view carry every value.
function dayChart(rows, cur, fmt, what) {
  what = what || "Sales";
  const f = fmt || ((v, compact) => fmtMoney(v, cur, compact));
  const box = h("div", { class: "schart" }), tip = h("div", { class: "tip", hidden: true, role: "status" });
  let table = false;
  const toggle = btn("Show as table", () => { table = !table; toggle.textContent = table ? "Show as chart" : "Show as table"; draw(); }, "sm");
  const NS = "http://www.w3.org/2000/svg";
  const sv = (tag, attrs, text) => { const n = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); if (text != null) n.textContent = text; return n; };
  function draw() {
    box.textContent = ""; box.append(h("div", { class: "cardtools" }, toggle));
    if (table) {
      box.append(simpleTable(["Day", what], rows.map(r => h("tr", {}, h("td", {}, dayLong(r.day)), numTd(f(r.amount)))), [1]));
      return;
    }
    const W = Math.max(320, Math.round(box.clientWidth || 700)), H = 210, pl = 58, pr = 8, pt = 10, pb = 26;
    const n = rows.length, band = (W - pl - pr) / n, bw = Math.max(2, Math.min(24, band - 2));
    const top = niceMax(Math.max(...rows.map(r => r.amount))), y = v => pt + (H - pt - pb) * (1 - v / top);
    const svg = sv("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${what} per day, ${dayLong(rows[0].day)} to ${dayLong(rows[n - 1].day)}` });
    [0, top / 2, top].forEach(v => {
      svg.append(sv("line", { class: "sgrid", x1: pl, x2: W - pr, y1: Math.round(y(v)) + .5, y2: Math.round(y(v)) + .5 }));
      svg.append(sv("text", { class: "saxis", x: pl - 8, y: y(v) + 4, "text-anchor": "end" }, f(v, true)));
    });
    const short = n > 7 || band < 46, every = Math.max(1, Math.ceil((short ? 26 : 46) / band), n > 10 ? Math.ceil(n / 8) : 1);
    rows.forEach((r, i) => {
      const x = pl + band * i + (band - bw) / 2, yv = y(r.amount), base = y(0), hgt = base - yv;
      const d = dayDate(r.day);
      if ((n - 1 - i) % every === 0) svg.append(sv("text", { class: "saxis", x: x + bw / 2, y: H - 8, "text-anchor": "middle" },
        !short ? d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric" }) : d.toLocaleDateString("en-GB", { day: "numeric", month: i === 0 || d.getDate() === 1 ? "short" : undefined })));
      let bar = null;
      if (hgt >= 0.5) {
        const rr = Math.min(4, hgt, bw / 2);
        bar = sv("path", { class: "sbar", d: `M${x},${base}V${yv + rr}Q${x},${yv} ${x + rr},${yv}H${x + bw - rr}Q${x + bw},${yv} ${x + bw},${yv + rr}V${base}Z` });
        svg.append(bar);
      }
      const label = `${dayLong(r.day)}: ${f(r.amount)}`;
      const hit = sv("rect", { class: "shit", x: pl + band * i, y: pt, width: band, height: H - pt - pb, tabindex: 0, "aria-label": label });
      const show = () => { if (bar) bar.classList.add("on"); tip.textContent = label; tip.hidden = false;
        tip.style.left = Math.min(W - 70, Math.max(70, x + bw / 2)) + "px"; tip.style.top = (Math.min(yv, base - 2) - 6) + "px"; };
      const hide = () => { if (bar) bar.classList.remove("on"); tip.hidden = true; };
      hit.addEventListener("mouseenter", show); hit.addEventListener("focus", show);
      hit.addEventListener("mouseleave", hide); hit.addEventListener("blur", hide);
      svg.append(hit);
    });
    box.append(svg, tip);
  }
  requestAnimationFrame(draw);
  if (window.ResizeObserver) { let w = 0; new ResizeObserver(es => { const nw = Math.round(es[0].contentRect.width); if (nw && Math.abs(nw - w) > 24) { w = nw; if (!table) draw(); } }).observe(box); }
  return box;
}
SCREENS.shop = tools => {
  const wrap = h("div");
  if (!has("shop_report")) { wrap.append(note("The shop dashboard comes with Business apps, which are off (tools: disabled has business in config.yaml).", true)); return wrap; }
  const st = A.shop = A.shop || { period: "7d", low: 3, data: null };
  const seg = h("div", { class: "segctl", role: "group", "aria-label": "Period" },
    SHOP_PERIODS.map(([v, l]) => h("button", { type: "button", class: "ib sm", "aria-pressed": String(st.period === v), onclick: () => { st.period = v; refresh(false); } }, l)));
  const stamp = h("small", { class: "shopstamp" });
  tools.append(seg, btn("Refresh", () => refresh(true), "sm"), stamp);
  const body = h("div");
  async function refresh(fresh) {
    seg.querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-pressed", String(SHOP_PERIODS[i][0] === st.period)));
    if (!st.data || st.data.period !== st.period || st.data.low !== st.low) { body.textContent = ""; body.append(card(null, note("Asking your shop apps…"))); }
    else if (fresh) say("Asking the apps again…");
    try { st.data = await api(`/api/shop?period=${st.period}&low=${st.low}` + (fresh ? "&fresh=1" : "")); }
    catch (e) { body.textContent = ""; body.append(card(null, note("Couldn't read the shop: " + e.message, true))); return; }
    if (fresh) say("");
    paint();
  }
  function paint() {
    const d = st.data, s = d.sales;
    stamp.textContent = "Updated " + ago(d.made);
    body.textContent = "";
    if (!d.sources.some(x => x.state !== "off")) {
      body.append(card("Nothing connected yet",
        note("This screen fills itself in from your apps: Shopify or WooCommerce for the online shop, Odoo for sales, stock and invoices, Akaunting for invoices and bank accounts, and Chatwoot for customer chats. Connect any one of them and its numbers show up here."),
        h("div", { class: "acts", style: "margin-top:12px" }, h("a", { class: "ib go", href: "#apps/business" }, "Connect an app"))));
      body.append(sourcesCard(d));
      return;
    }
    if (s) body.append(salesCard(d));
    body.append(h("div", { class: "two" }, s ? bestCard(d) : null, stockCard(d)));
    body.append(moneyCard(d));
    if (s && s.latest.length) body.append(latestCard(d));
    body.append(sourcesCard(d));
  }
  function salesCard(d) {
    const s = d.sales, c = s.currency;
    const kids = [h("div", { class: "shero" }, h("div", { class: "shnum" }, fmtMoney(s.revenue, c)),
      h("div", { class: "shsub" }, `from ${s.orders} order${s.orders === 1 ? "" : "s"}, ${d.label.toLowerCase()}`)),
      h("div", { class: "sstats" }, stat("Average order", s.orders ? fmtMoney(s.average, c) : "none yet"),
        stat("New customers", s.new_customers == null ? "not known" : String(s.new_customers)),
        stat("Waiting to be sent", s.to_ship == null ? "not known" : String(s.to_ship)),
        d.inbox != null ? stat("Open customer chats", String(d.inbox)) : null)];
    if (s.by_day.length > 1) kids.push(dayChart(s.by_day, c));
    if (s.partial) kids.push(note("Only the newest 500 Shopify orders are counted in this period."));
    const other = Object.entries(s.other_currencies || {});
    if (other.length) kids.push(note("Also sold in other currencies, not in the total: " + other.map(([k, v]) => fmtMoney(v, k)).join(", ") + "."));
    return card("Sales", ...kids);
  }
  function bestCard(d) {
    const s = d.sales, money = s.products.some(p => p.amount != null);
    if (!s.products.length) return card("Best sellers", note("Nothing sold in this period yet."));
    return card("Best sellers", simpleTable(money ? ["Product", "Sold", "Sales"] : ["Product", "Sold"],
      s.products.map(p => h("tr", {}, h("td", {}, p.name), numTd(String(+p.qty.toFixed(2))), money ? numTd(p.amount == null ? "" : fmtMoney(p.amount, s.currency)) : null)), money ? [1, 2] : [1]));
  }
  function stockCard(d) {
    const pick = sel("low", [["0", "Out of stock"], ["1", "1 or fewer"], ["3", "3 or fewer"], ["5", "5 or fewer"], ["10", "10 or fewer"]], String(st.low));
    pick.addEventListener("change", () => { st.low = +pick.value; refresh(false); });
    const can = d.sources.some(x => ["shopify", "woocommerce", "odoo"].includes(x.app) && x.state === "ok");
    const kids = [h("div", { class: "stockpick" }, fld("Show products with", pick))];
    if (!can) kids.push(note("Stock comes from Shopify, WooCommerce or Odoo."));
    else if (!d.stock.length) kids.push(note(st.low ? `Nothing is down to ${st.low} or fewer.` : "Nothing is out of stock."));
    else kids.push(simpleTable(["Product", "Left", "Code"], d.stock.map(x => h("tr", {}, h("td", {}, x.name),
      numTd(x.qty == null ? "?" : x.qty <= 0 ? "0, out" : String(x.qty)), h("td", { class: "mono" }, x.sku || ""))), [1]));
    return card("Running low", ...kids);
  }
  function moneyCard(d) {
    const m = d.money, u = m.unpaid, kids = [];
    if (u.from.length) {
      kids.push(h("div", { class: "sstats" }, stat("Unpaid invoices", String(u.count)), stat("Still to come in", fmtMoney(u.total, u.currency)),
        stat("Overdue", String(u.overdue))));
      if (u.list.length) kids.push(h("div", { style: "margin-top:12px" }, simpleTable(["Invoice", "Due", "Left to pay"], u.list.map(i => h("tr", {},
        h("td", { class: "mono" }, i.name), h("td", {}, i.due ? dayLong(i.due) : "no date", i.overdue ? h("span", { class: "sover" }, " overdue") : null),
        numTd(fmtMoney(i.left, i.currency || u.currency)))), [2], true)));
    }
    if (m.income != null || m.expense != null) {
      const inc = m.income || 0, exp = m.expense || 0;
      kids.push(h("div", { class: "sstats" }, stat("Money in", fmtMoney(inc, m.currency)), stat("Money out", fmtMoney(exp, m.currency)), stat("Difference", fmtMoney(inc - exp, m.currency))));
    }
    if (m.accounts.length) kids.push(h("div", { style: "margin-top:12px" }, simpleTable(["Account", "Balance"], m.accounts.map(a => h("tr", {}, h("td", {}, a.name), numTd(fmtMoney(a.balance, a.currency)))), [1])));
    if (!kids.length) kids.push(note("Unpaid invoices come from Odoo or Akaunting; money in and out and bank balances from Akaunting."));
    return card("Money", ...kids);
  }
  function latestCard(d) {
    const s = d.sales;
    return card("Latest orders", simpleTable(["Order", "When", "Total", "State"], s.latest.map(o => h("tr", {},
      h("td", { class: "mono" }, o.name), h("td", {}, whenShort(o.at)), numTd(fmtMoney(o.total, o.currency || s.currency)), h("td", {}, [o.status, o.paid].filter(Boolean).join(", ")))), [2], true));
  }
  function sourcesCard(d) {
    const label = { ok: "Connected", off: "Not connected", error: "Didn't answer" };
    return card("Where the numbers come from", h("div", { class: "srcs" }, d.sources.map(x => h("div", { class: "src" },
      h("b", {}, x.title), h("span", { class: "bst " + (x.state === "ok" ? "on" : x.state === "off" ? "off" : "bad") }, label[x.state]),
      h("small", {}, x.why || (x.skipped.length ? "Left out: " + x.skipped.join("; ") : ""))))),
      h("div", { class: "acts", style: "margin-top:12px" }, h("a", { class: "ib sm", href: "#apps/business" }, "Business apps")));
  }
  wrap.append(body);
  if (st.data && st.data.period === st.period) paint();
  refresh(false);
  return wrap;
};

/* ---- Speed and cost: how fast JARVIS answers and what the Claude brain costs ---- */
const fmtUsd = v => !v ? "$0" : v < 0.01 ? "$" + v.toFixed(4) : "$" + v.toFixed(2);
const fmtTok = n => n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1000 ? (n / 1000).toFixed(n >= 1e4 ? 0 : 1) + "k" : String(n || 0);
SCREENS.usage = tools => {
  const wrap = h("div"), st = A.usage = A.usage || { period: "7d" };
  const seg = h("div", { class: "segctl", role: "group", "aria-label": "Period" },
    SHOP_PERIODS.map(([v, l]) => h("button", { type: "button", class: "ib sm", "aria-pressed": String(st.period === v), onclick: () => { st.period = v; refresh(); } }, l)));
  tools.append(seg, btn("Refresh", () => refresh(), "sm"));
  const body = h("div");
  async function refresh() {
    seg.querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-pressed", String(SHOP_PERIODS[i][0] === st.period)));
    let d;
    try { d = await api("/api/usage?period=" + st.period); } catch (e) { body.textContent = ""; body.append(card(null, note(e.message, true))); return; }
    body.textContent = "";
    if (!d.requests) { body.append(card("Nothing yet", note(`No questions ${d.label.toLowerCase()} yet. Every answer adds its time, tokens and cost here.`))); return; }
    body.append(card("Answers",
      h("div", { class: "shero" }, h("div", { class: "shnum" }, String(d.requests)), h("div", { class: "shsub" }, `request${d.requests === 1 ? "" : "s"}, ${d.label.toLowerCase()}`)),
      h("div", { class: "sstats" }, stat("Half answered within", d.median_s + " s"), stat("9 in 10 within", d.p90_s + " s"),
        stat("Claude cost", fmtUsd(d.cost)), stat("Tokens", fmtTok(d.tokens)), d.saved ? stat("Saved by shrinking", "≈" + fmtTok(Math.round(d.saved / 4)) + " tokens") : null),
      d.cost && d.by_day.length > 1 ? dayChart(d.by_day.map(x => ({ day: x.day, amount: x.cost })), "USD", fmtUsd, "Claude cost") : null));
    body.append(card("Per brain", simpleTable(["Brain", "Requests", "Typical time", "Tokens in", "Tokens out", "From cache", "Speed", "Cost"],
      d.brains.map(b => h("tr", {}, h("td", {}, b.name), numTd(String(b.requests)), numTd(b.median_s + " s"), numTd(fmtTok(b.in)), numTd(fmtTok(b.out)),
        numTd(fmtTok(b.cache_read)), numTd(b.tps ? b.tps + " tok/s" : ""), numTd(fmtUsd(b.cost)))), [1, 2, 3, 4, 5, 6, 7], true),
      note("Costs are estimates from Anthropic's prices per million tokens, in US dollars. The local model costs nothing.")));
    body.append(card("Slowest answers", simpleTable(["When", "Took", "Thinking", "Tools", "Rounds", "Brain"],
      d.slowest.map(r => h("tr", {}, h("td", {}, new Date(r.ts * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })),
        numTd(r.seconds + " s"), numTd((r.brain_s || 0) + " s"), numTd((r.tool_s || 0) + " s"), numTd(String(r.rounds || 0)), h("td", {}, r.name))), [1, 2, 3, 4], true),
      note("Thinking is the time the brain took; Tools is the time the steps took (opening programs, the browser, downloads).")));
  }
  wrap.append(body);
  refresh();
  return wrap;
};

/* ---- Contacts ---- */
SCREENS.contacts = tools => {
  const wrap = h("div");
  const add = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(add); if (!v.name) return;
    const job = await run("contacts", { action: "add", ...v }, { wait: 10 });
    if (job && job.state === "done") { add.reset(); list.refresh(); }
  } }, fld("Name", inp("name", { placeholder: "Petar Ivanov", required: true })), fld("Email", inp("email", { type: "email", inputmode: "email" })),
    fld("Phone", inp("phone", { type: "tel", inputmode: "tel", placeholder: "0888 123 456" })), fld("Note", inp("note", { placeholder: "supplier, paints" })),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Save contact")));
  const find = inp("q", { placeholder: "Find by name, email or number", "aria-label": "Find a contact" });
  const list = h("div", { class: "remlist" });
  list.refresh = async () => {
    let d; try { d = await api("/api/contacts?q=" + encodeURIComponent(find.value.trim())); } catch (e) { list.textContent = ""; list.append(note(e.message, true)); return; }
    list.textContent = "";
    if (!d.contacts.length) { list.append(note(find.value.trim() ? "No one by that name." : "No contacts yet. JARVIS also saves the people you email by name.")); return; }
    d.contacts.forEach(c => list.append(h("div", { class: "frow" }, h("i", { class: "tag" }, initials(c.name)),
      h("div", { class: "fn" }, h("span", {}, c.name), h("small", {}, [c.email, c.phone, c.note].filter(Boolean).join(", "))),
      h("div", { class: "fa" }, c.email && has("mail_send") ? btn("Email", () => { A.mail = A.mail || { folder: "inbox", q: "", unread: false, open: null }; A.mailTo = c.email; go("mail"); }, "sm") : null,
        c.phone && has("send_whatsapp") ? btn("WhatsApp", () => { A.waTo = c.name; go("messages"); }, "sm") : null,
        btn("Delete", async () => { const job = await run("contacts", { action: "remove", name: c.name }, { wait: 60 }); if (job && job.state === "done") list.refresh(); }, "sm")))));
  };
  let t; find.addEventListener("input", () => { clearTimeout(t); t = setTimeout(list.refresh, 250); });
  list.refresh();
  wrap.append(card("New contact", add), card("Contacts", h("div", { class: "row1" }, find), list), jobsBox("contacts"));
  return wrap;
};

SCREENS.runs = tools => {
  tools.append(btn("Clear finished", () => { [...A.jobs.values()].filter(j => !["queued", "running"].includes(j.state)).forEach(j => A.jobs.delete(j.id)); draw(); }, "sm"));
  const box = jobsBox("*");
  return h("div", {}, box.childElementCount ? box : card(null, note("Nothing run from here yet. What you run on any screen is listed here, and under Actions on the Assistant page.")));
};

/* ---- Security lab (Kali VM: nmap, Metasploit, sqlmap, hashcat, aircrack, reverse engineering) ---- */
SCREENS.security = tools => {
  const wrap = h("div");
  if (!has("lab_status")) { wrap.append(note("The security lab is off (tools.disabled has \"security\" in config.yaml).", true)); return wrap; }

  const statusOut = h("pre", { class: "code", style: "white-space:pre-wrap;margin:.4rem 0 0" }, "Press “Check the lab”.");
  const check = async () => {
    statusOut.textContent = "Checking the lab…";
    const job = await run("lab_status", {}, { app: "security", wait: 25, quiet: true });
    statusOut.textContent = (job && job.result) || "No answer.";
  };
  wrap.append(card("The lab",
    note("The toolkit runs inside an isolated Kali Linux VM, so nothing touches this PC or your real work. Set it up once, then every tool here works by hand or through JARVIS. Every scan is checked against your authorized targets and written to a log."),
    h("div", { class: "cardtools" }, btn("Check the lab", check, "sm")), statusOut));

  wrap.append(card("Set up the lab (one time)",
    note("Not installed yet? Run this on this PC — it installs VirtualBox, downloads and verifies the official Kali image, and installs the whole toolkit:"),
    h("pre", { class: "code", style: "white-space:pre-wrap" }, "powershell -ExecutionPolicy Bypass -File scripts\\security_lab\\install_kali_vm.ps1"),
    note("Or ask JARVIS to set up the lab. Full guide: docs/SECURITY_LAB.md. WiFi capture also needs a monitor-mode USB adapter.")));

  const authOut = h("pre", { class: "code", style: "white-space:pre-wrap;margin:.4rem 0 0" }, "Loading…");
  const refreshAuth = async () => {
    const job = await run("list_authorizations", {}, { app: "security", wait: 15, quiet: true });
    authOut.textContent = (job && job.result) || "—";
  };
  const authCard = card("Authorized targets",
    note("Scans run only against targets you authorize. You don't have to add one here first: start a scan and, if the target isn't on this list yet, you get one Allow / Decline prompt that authorizes it and runs. Approve only for a machine, network, site or file that is yours or that you have written permission to test. Everything authorized shows here and every use is logged; you can revoke any of them below."),
    h("div", { class: "cardtools" }, btn("Refresh", refreshAuth, "sm")), authOut);
  const addTool = A.cat.tools.find(t => t.name === "authorize_target");
  if (addTool) authCard.append(h("details", {}, h("summary", {}, "Authorize a target"), schemaForm(addTool, "security")));
  const revTool = A.cat.tools.find(t => t.name === "revoke_authorization");
  if (revTool) authCard.append(h("details", {}, h("summary", {}, "Remove an authorization"), schemaForm(revTool, "security")));
  wrap.append(authCard);
  refreshAuth();

  const SECT = [["Scan and attack", ["nmap_scan", "run_sqlmap", "msf_run", "hashcat_crack"]],
                ["Your WiFi", ["wifi_scan", "wifi_capture"]],
                ["Reverse engineering", ["analyze_file", "decompile_apk"]]];
  const toolCard = card("Tools");
  SECT.forEach(([title, names]) => {
    const present = names.map(n => A.cat.tools.find(t => t.name === n)).filter(Boolean);
    if (!present.length) return;
    toolCard.append(h("div", { class: "grp" }, title));
    present.forEach(t => toolCard.append(h("details", {},
      h("summary", {}, t.name + (t.asks ? " — asks you first" : "")),
      h("p", { class: "td" }, t.description), schemaForm(t, "security"))));
  });
  wrap.append(toolCard, jobsBox("security"));
  return wrap;
};

/* Every tool, with a form made from what it accepts. */
const BIG = new Set(["script", "text", "content", "prompt", "code", "body", "notes", "command", "query"]);
const PATHY = /(^|_)(path|paths|src|dst|file|files|folder|dir|audio|image|picture|video|input|output_dir)$/i;
function schemaForm(t, app) {
  const props = (t.parameters && t.parameters.properties) || {}, req = new Set((t.parameters && t.parameters.required) || []);
  const form = h("form", { class: "form" });
  const keys = Object.keys(props);
  if (!keys.length) form.append(note("Nothing to fill in."));
  keys.forEach(k => {
    const p = props[k] || {};
    const type = Array.isArray(p.type) ? p.type.find(x => x !== "null") : p.type;
    const label = k.replace(/_/g, " ") + (req.has(k) ? "" : " (optional)");
    const hint = (p.description || "").slice(0, 220);
    let input, wide = false, kind = type;
    if (p.enum) input = sel(k, [...(req.has(k) ? [] : [["", "(leave out)"]]), ...p.enum.map(v => [String(v), String(v)])], req.has(k) ? String(p.enum[0]) : "");
    else if (type === "boolean") { form.append(h("div", { class: "fld" }, chk(k, label, p.default === true), hint ? h("small", {}, hint) : null)); return; }
    else if (type === "integer" || type === "number") input = num(k, { step: type === "integer" ? 1 : "any" });
    else if (type === "array" && p.items && ["string", "number", "integer"].includes(p.items.type)) { input = h("textarea", { name: k, rows: 3, placeholder: "one per line" }); wide = true; kind = "lines"; if (PATHY.test(k)) { input.dataset.kind = kind; form.append(fld(label, withBrowse(input, { lines: true }), hint, "wide")); return; } }
    else if (type === "array" || type === "object") { input = h("textarea", { name: k, rows: 4, class: "code", placeholder: type === "array" ? "[ ]  (JSON)" : "{ }  (JSON)" }); wide = true; kind = "json"; }
    else if (BIG.has(k) || /script|code/.test(k)) { input = h("textarea", { name: k, rows: k === "script" ? 9 : 3, class: /script|code/.test(k) ? "code" : "" }); wide = true; }
    else if (PATHY.test(k)) { input = inp(k); input.dataset.kind = "string"; form.append(fld(label, withBrowse(input, { dirs: /folder|dir/.test(k) }), hint, "wide")); return; }
    else input = inp(k);
    input.dataset.kind = kind || "string";
    form.append(fld(label, input, hint, wide ? "wide" : ""));
  });
  form.append(h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run")));
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const args = {};
    for (const n of form.querySelectorAll("[name]")) {
      const k = n.name, kind = n.dataset.kind;
      if (n.type === "checkbox") { args[k] = n.checked; continue; }
      const v = n.value.trim(); if (!v) continue;
      if (kind === "lines") args[k] = v.split(/\n+/).map(s => s.trim()).filter(Boolean).map(s => /^(number|integer)$/.test((props[k].items || {}).type) ? Number(s) : s);
      else if (kind === "json") { try { args[k] = JSON.parse(v); } catch (err) { say(`${k} isn't valid JSON: ${err.message}`, true); n.focus(); return; } }
      else args[k] = v;
    }
    const missing = [...req].filter(k => args[k] === undefined || args[k] === "");
    if (missing.length) { say("Fill in: " + missing.join(", "), true); return; }
    await run(t.name, args, { app: app || "tools" });
  });
  return form;
}
SCREENS.tools = tools => {
  const wrap = h("div", { class: "toolsv" });
  const q = inp("q", { placeholder: "Find a tool", "aria-label": "Find a tool" });
  const list = h("div", { class: "tlist" }), pane = h("div", { class: "tpane" });
  const drawList = () => {
    const s = q.value.trim().toLowerCase();
    list.textContent = "";
    let group = "";
    A.cat.tools.filter(t => !s || (t.name + " " + t.description + " " + t.group).toLowerCase().includes(s)).forEach(t => {
      if (t.group !== group) { group = t.group; list.append(h("div", { class: "grp" }, group)); }
      list.append(h("button", { class: "tn", type: "button", "aria-current": t.name === A.tool ? "true" : "false", onclick: () => { A.tool = t.name; drawList(); drawPane(); } }, t.name));
    });
  };
  const drawPane = () => {
    pane.textContent = "";
    const t = A.cat.tools.find(x => x.name === A.tool);
    if (!t) { pane.append(note("Pick a tool on the left. Each one runs through the same safety checks as when JARVIS uses it, and shows up under Actions.")); return; }
    pane.append(h("h3", { class: "tt" }, t.name, h("small", {}, t.group + (t.asks ? ", asks you first" : ""))), h("p", { class: "td" }, t.description), schemaForm(t));
  };
  q.addEventListener("input", drawList);
  drawList(); drawPane();
  wrap.append(h("div", { class: "tside" }, q, list), h("div", {}, pane, jobsBox("tools")));
  return wrap;
};


/* ---- module screens: each asks GET /api/x/<name> for what it has ---- */
async function xstatus(name, opts) { return api("/api/x/" + name + ((opts && opts.fresh) ? "?fresh=1" : "")); }
const pill = (on, yes, no) => h("span", { class: "pill" + (on ? " on" : "") }, on ? yes : no);
function xscreen(name, fill) {
  const wrap = h("div"), body = h("div");
  wrap.append(body);
  const refresh = async opts => {
    let d; try { d = await xstatus(name, opts); } catch (e) { body.textContent = ""; body.append(card(null, note(e.message, true))); return; }
    body.textContent = ""; fill(body, d, refresh);
  };
  wrap.refresh = refresh; refresh();
  return wrap;
}

/* Workshop: furniture jobs */
SCREENS.workshop = tools => {
  tools.append(folderBtn("workshop", "Jobs folder"));
  const wrap = h("div");
  const f = h("form", { class: "form", onsubmit: async e => {
    e.preventDefault(); const v = values(f);
    const args = { kind: v.kind, name: v.name, width: v.width, height: v.height, depth: v.depth, thickness: v.thickness,
      doors: v.doors === "" ? undefined : v.doors, shelves: v.shelves === "" ? undefined : v.shelves, base: v.base, mount: v.mount,
      joinery: v.joinery, back: v.back, grain: v.grain, handles: v.handles, material: v.material, notes: v.notes, printer: v.printer };
    Object.keys(args).forEach(k => (args[k] === "" || args[k] === undefined) && delete args[k]);
    await run("workshop", args);
    say("Drawing it: drawing, sketch, cut list, hardware, steps and 3D files. About half a minute.");
  } },
    fld("What", sel("kind", [["cabinet", "Cabinet with doors"], ["shelf", "Open shelf unit / bookcase"], ["box", "Box"]], "cabinet")),
    fld("Name", inp("name", { placeholder: "Bathroom cabinet" })),
    fld("Width, mm", num("width", { value: "600" })), fld("Height, mm", num("height", { value: "450" })),
    fld("Depth, mm", num("depth", { value: "300" }), "Overall, doors and back included"),
    fld("Board, mm", num("thickness", { value: "18" })),
    fld("Doors", num("doors", { placeholder: "auto", step: 1, min: 0, max: 4 })), fld("Shelves", num("shelves", { placeholder: "auto", step: 1, min: 0 })),
    fld("Base", sel("base", [["", "Auto"], ["none", "None"], ["feet", "Adjustable feet"], ["plinth", "Plinth"]], "")),
    fld("Stands", sel("mount", [["floor", "On the floor"], ["wall", "On the wall"]], "floor")),
    fld("Joints", sel("joinery", [["confirmat", "Confirmat screws"], ["screws", "Chipboard screws"], ["dowels", "Dowels and glue"]], "confirmat")),
    fld("Board name", inp("material", { placeholder: "Chipboard 18 mm, white" })),
    fld("3D printer bed, mm", inp("printer", { placeholder: "220x220x250" })),
    chk("back", "Back panel (HDF 3 mm)", true), chk("handles", "Handles", true), chk("grain", "Wood-look board: keep the grain", false),
    fld("Notes for the drawing", h("textarea", { name: "notes", rows: 2 }), "", "wide"),
    h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Draw it")));
  wrap.append(card("New piece", f, note("Or just tell JARVIS: \"sketch a small wooden cabinet\". Sizes are the outside: width x height x depth.")));
  wrap.append(jobsBox("workshop"));
  wrap.append(xscreen("workshop", (body, d, refresh) => {
    const cur = d.currency || "EUR";
    const rows = h("div", { class: "items" });
    d.prices.forEach(p => rows.append(h("div", { class: "item prices", "data-key": p.key },
      h("span", {}, p.name, h("small", {}, " per " + p.unit)), inp("code", { placeholder: "store code", value: p.code || "" }),
      num("price", { placeholder: "price", value: p.price == null ? "" : String(p.price) }))));
    const pf = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault();
      const set = {};
      rows.querySelectorAll("[data-key]").forEach(r => {
        const pr = r.querySelector("[name=price]").value.trim(), code = r.querySelector("[name=code]").value.trim();
        set[r.dataset.key] = { price: pr === "" ? null : Number(pr), code };
      });
      const job = await run("workshop_prices", { set, currency: values(pf).currency }, { wait: 10, quiet: true });
      if (job && job.state === "done") { say("Prices saved."); refresh(); }
    } }, fld("Currency", inp("currency", { value: cur })), h("div", { class: "wide" }, rows),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Save prices")));
    body.append(card("Prices from your store", note("The hardware list uses only these. Leave a price empty and it says so; nothing is guessed."), pf));
    if (d.jobs.length) body.append(card("Recent pieces", h("div", { class: "recent" }, d.jobs.map(j => h("div", { class: "frow" },
      j.png ? h("img", { class: "th", src: fileUrl(j.png, true), alt: "" }) : h("i", { class: "tag" }, "WSH"),
      h("div", { class: "fn" }, h("span", {}, j.name), h("small", {}, ago(j.mtime))),
      h("div", { class: "fa" }, j.pack ? btn("Open the pack (PDF)", () => openPath(j.pack), "sm") : null,
        btn("Open folder", () => openPath(j.folder), "sm")))))));
  }));
  return wrap;
};

/* Upscayl */
SCREENS.upscayl = tools => {
  tools.append(folderBtn("upscaled"));
  return xscreen("upscayl", (body, d) => {
    if (!d.installed) body.append(note("Upscayl isn't installed on this PC yet. JARVIS installs it on his next PC session (winget install Upscayl.Upscayl).", true));
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f); if (!v.path) { say("Pick a picture or a folder.", true); return; }
      await run("upscale", { path: v.path, scale: Number(v.scale), model: v.model, format: v.format });
      say("Upscaling on the graphics card…");
    } },
      fld("Picture or folder", withBrowse(inp("path", { placeholder: "a .png / .jpg, or a folder of them" }), { ext: /\.(png|jpe?g|webp)$/i }), "", "wide"),
      fld("Bigger by", sel("scale", [["4", "4 times"], ["3", "3 times"], ["2", "2 times"]], "4")),
      fld("Model", sel("model", d.models.map(m => [m.id, m.id + (m.what ? " — " + m.what : "")]), d.models[0] && d.models[0].id)),
      fld("Save as", sel("format", [["png", "PNG"], ["jpg", "JPG"], ["webp", "WEBP"]], "png")),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Upscale")));
    body.append(card("Upscale pictures", f, note("Runs on your graphics card (Vulkan). The result is saved in the Upscaled pictures folder.")),
      jobsBox("upscayl"), card("Upscaled pictures", recent("upscaled", "png,jpg,jpeg,webp", 24, true)));
  });
};

/* Strix: AI pentesting agents (usestrix/strix), started and read by JARVIS */
SCREENS.strix = tools => {
  const sev = s => h("i", { class: "tag" }, (s || "?").slice(0, 4).toUpperCase());
  return xscreen("strix", (body, d, refresh) => {
    tools.textContent = "";
    tools.append(btn("Open runs folder", () => openPath(d.folder), "sm"),
      btn("Strix dashboard", async () => {
        await run("strix_dashboard", {}, { wait: 8, quiet: true });
        say("Opening Strix's dashboard in your browser…");
      }, "sm", "Strix's own web view of your runs, live and finished"),
      btn("Refresh", refresh, "sm"));
    body.append(card("Connection", h("div", { class: "sstats" },
      stat("Strix", d.installed ? "found" : "not found"), stat("AI model", d.model || "not set"), stat("Key", d.model === "local/jarvis" ? "not needed" : (d.key ? "ready" : "missing"))),
      d.installed ? null : note("Set strix.command in config.yaml to Strix's strix.exe (the one in its .venv folder).", true),
      d.model ? null : note("Pick a model below; an OpenRouter model uses JARVIS's OpenRouter key.", true)));
    const known = d.choices.some(c => c.id === d.model);
    const pick = sel("model", (known || !d.model ? [] : [[d.model, d.model + " (from config.yaml)"]]).concat(
      d.choices.map(c => [c.id, c.label + (c.about ? " — " + c.about : "")])), d.model);
    pick.onchange = async () => {
      const job = await run("strix_model", { model: pick.value }, { wait: 10, quiet: true });
      if (job && job.state === "done") { say(job.result); refresh(); }
    };
    body.append(card("AI model", fld("Strix scans with", pick, "Kept after a restart. Each scan's cost depends on the model.", "wide"),
      d.model === "local/jarvis" ? note("Your own LLM is free and stays on this PC, but a scan usually sends far more text than its context window holds, so most scans fail with a context-size error. Use it only for very small targets; otherwise pick a cloud model like DeepSeek V4.1 Flash.", true) : null));
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f); if (!v.target) { say("Give Strix a target.", true); return; }
      await run("strix_scan", { target: v.target, mode: v.mode, instruction: v.instruction, budget_usd: Number(v.budget) || undefined });
      say("Strix is starting in its Docker sandbox…");
    } },
      fld("Target", inp("target", { placeholder: "a code folder, a repository URL, or a web app you own" }), "", "wide"),
      fld("Mode", sel("mode", [["quick", "Quick"], ["standard", "Standard"], ["deep", "Deep (slow)"]], "quick")),
      fld("Budget (USD)", inp("budget", { type: "number", min: "0.1", step: "0.1", value: String(d.budget) })),
      fld("Focus (optional)", inp("instruction", { placeholder: "e.g. check the login and file upload" }), "", "wide"),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Start scan"),
        btn("Open live terminal", async () => {
          const v = values(f);
          await run("strix_terminal", { target: v.target || undefined, mode: v.mode, instruction: v.instruction || undefined });
          say("Opening Strix's live terminal — approve the prompt, then watch it in the new window.");
        }, "", "Strix's own full-screen terminal: watch the agents and type instructions to them")));
    body.append(card("New scan", f,
      note("Start scan runs quietly and brings the findings back here. Open live terminal opens Strix's real terminal in its own window, like running it yourself: you watch the agents and type more instructions to them, and the run and report still land here. Leave the target empty to choose it inside the terminal."),
      note("Your own code folders and repos scan straight away. For a live web app or host, approving also authorizes that target — do it only for something you own or have permission to test. Docker Desktop must be running.")),
      jobsBox("strix"));
    // A run's findings and full report, read right here in JARVIS (not only as a file to open elsewhere).
    const reportBox = h("div");
    const showReport = async r => {
      const title = "Report — " + (r.target || r.name);
      reportBox.textContent = "";
      reportBox.append(card(title, note("Loading the report…")));
      const job = await run("strix_report", { run: r.name }, { wait: 20, quiet: true });
      reportBox.textContent = "";
      reportBox.append(card(title,
        h("pre", { style: "white-space:pre-wrap;word-break:break-word;max-height:60vh;overflow:auto;margin:0;font:12px/1.5 ui-monospace,Consolas,monospace" },
          job && job.state === "done" ? job.result : "Couldn't load this report."),
        h("div", { class: "acts" },
          r.report ? btn("Open the file", () => openPath(r.report), "sm") : null,
          btn("Close", () => { reportBox.textContent = ""; }, "sm"))));
      reportBox.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
    if (d.runs.length) body.append(card("Runs", h("div", { class: "recent" }, d.runs.map(r => h("div", { class: "frow" },
      sev(r.worst || (r.findings ? "" : "ok")),
      h("div", { class: "fn" }, h("span", {}, (r.target || r.name) + " — " + r.findings + " finding(s), " + r.status), h("small", {}, ago(r.mtime))),
      h("div", { class: "fa" }, btn("Report", () => showReport(r), "sm"), btn("Folder", () => openPath(r.folder), "sm")))))));
    body.append(reportBox);
    if (d.findings.length) body.append(card("Findings in the newest run", h("div", {}, d.findings.map(x => h("div", { class: "frow" },
      sev(x.severity), h("div", { class: "fn" }, h("span", {}, x.title)))))));
  });
};

/* Jarvis Eye: the live 3D globe (its own app, tools/eye.py) shown here, started and stopped by JARVIS */
SCREENS.eye = tools => {
  let view = "";  // the frame's link once flown somewhere, so a refresh keeps the place
  return xscreen("eye", (body, d, refresh) => {
    tools.textContent = "";
    const act = async (tool, args, wait) => {
      const job = await run(tool, args || {}, { wait: wait || 90, quiet: true });
      if (job && job.state === "done") say(job.result);
      refresh();
      return job;
    };
    tools.append(...[d.running ? btn("Open in browser", () => act("eye_open", {}), "sm") : null,
      d.running && d.ours ? btn("Stop", () => act("eye_stop", {}, 20), "sm") : null,
      !d.running && d.installed ? btn("Start", () => { say("Starting Jarvis Eye… the first start takes up to a minute."); act("eye_start"); }, "sm go") : null,
      btn("Refresh", refresh, "sm")].filter(Boolean));
    body.append(card("Connection", h("div", { class: "sstats" },
      stat("Jarvis Eye", d.folder ? "found" : "not found"), stat("Packages", d.installed ? "installed" : "not installed"),
      stat("Running", d.running ? "yes" : "no"), stat("History", d.history ? "recording" : "off"),
      stat("Tools for JARVIS", d.connected ? String(d.tools.length) : "after a restart")),
      d.folder ? null : note("Clone github.com/ivailo0403/jarvis-eye next to the jarvis folder (or set eye.folder in config.yaml), with the portable node-v24 folder beside it.", true),
      d.folder && !d.installed ? h("div", { class: "acts" }, btn("Install its packages", () => { say("Installing Jarvis Eye's packages… a few minutes."); act("eye_setup", {}, 5); }, "go")) : null,
      d.installed && !d.connected ? note("Restart JARVIS once so the brain can use the Eye's tools (flights, ships, cameras, history).") : null));
    if (!d.running) return;
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f); if (!v.place) return;
      const job = await run("eye_open", { place: v.place, height_km: Number(v.height) || 25, browser: false }, { wait: 30, quiet: true });
      const link = job && job.state === "done" ? (job.result.match(/https?:\/\/\S+$/) || [""])[0] : "";
      if (link) { view = link; frame.src = link; }
    } },
      fld("Fly to", inp("place", { placeholder: "Sofia Airport, Varna, Mount Everest…" }), "", "wide"),
      fld("Height, km", inp("height", { type: "number", min: "0.3", step: "1", value: "25" })),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Fly")));
    const frame = h("iframe", { class: "eyeframe", src: view || d.embed, title: "Jarvis Eye", allow: "fullscreen; geolocation; microphone" });
    body.append(card("Globe", f, frame,
      note("Ask JARVIS too: \"what landed in Sofia in the last hour?\", \"which planes are over Varna?\", \"show me the cameras in Bansko\".")));
  });
};

/* Defense: who is knocking on this PC (tools/defense.py). Read-only; Block asks first, then Windows' admin prompt. */
SCREENS.defense = tools => {
  const LV = { info: ["All quiet", "d-ok"], low: ["Nothing serious", "d-low"], medium: ["Worth a look", "d-mid"], high: ["Act now", "d-high"] };
  const WHAT = { scan: "Port scan", blocked: "Blocked", login: "Failed sign-in", guessing: "Password guessing",
    threat: "Threat (Defender)", inbound: "Connection in", outgoing: "Unusual outgoing",
    sigma: "Attacker behaviour", wiped: "Logs erased", tamper: "Protection off", bait: "Bait file opened",
    trail: "Known-bad address (Maltrail)", ids: "Network attack (Suricata)" };
  const SVGNS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs, ...kids) => { const n = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) if (v != null) n.setAttribute(k, v);
    for (const c of kids.flat()) if (c != null) n.append(c instanceof Node ? c : document.createTextNode(String(c))); return n; };
  const lvTag = l => h("i", { class: "tag dlv " + (LV[l] || LV.low)[1] }, ({ info: "INFO", low: "LOW", medium: "MED", high: "HIGH" })[l] || "?");
  const where = i => { const f = i.info || {}; return [f.where, f.org, f.host].filter(Boolean).join(" · ") || (i.ip ? "" : "this PC"); };
  let showLow = false, timer = null;

  const map = d => {
    const pts = new Map();
    for (const i of d.incidents) { const f = i.info || {}; if (f.lat == null || f.lon == null) continue;
      const k = f.lat + "," + f.lon, p = pts.get(k) || { lat: f.lat, lon: f.lon, n: 0, lv: "low", ips: [] , where: f.where };
      p.n += i.count; p.ips.push(i.ip); if (["info", "low", "medium", "high"].indexOf(i.level) > ["info", "low", "medium", "high"].indexOf(p.lv)) p.lv = i.level; pts.set(k, p); }
    const svg = s("svg", { viewBox: "0 0 360 150", class: "dmap", role: "img", "aria-label": "Where the addresses are" },
      s("image", { href: "/static/worldmap.svg", x: 0, y: 0, width: 360, height: 150 }));
    for (const p of pts.values()) {
      const x = p.lon + 180, y = 90 - p.lat, r = Math.min(7, 1.6 + Math.log2(1 + p.n));
      svg.append(s("circle", { cx: x, cy: y, r: r * 2.2, class: "pulse " + LV[p.lv][1] }),
        s("circle", { cx: x, cy: y, r, class: "dot " + LV[p.lv][1] }, s("title", {}, `${p.where}\n${p.ips.join(", ")}\n${p.n} event(s)`)));
    }
    const local = d.incidents.filter(i => i.info && i.info.local).length;
    return h("div", {}, svg, note(pts.size ? `${pts.size} place(s) on the map` + (local ? `; ${local} from your own network (not on the map).` : ".")
      : (d.lookups ? "No internet addresses to place yet." : "IP lookups are off (defense.ip_lookup), so nothing can be placed on the map.")));
  };

  const countries = d => {
    const c = new Map();
    for (const i of d.incidents) { if (!i.ip || i.kind === "outgoing") continue; const k = (i.info && (i.info.local ? "Your network" : i.info.country)) || "Unknown"; c.set(k, (c.get(k) || 0) + i.count); }
    const rows = [...c.entries()].sort((a, b) => b[1] - a[1]).slice(0, 10), top = rows.length ? rows[0][1] : 1;
    if (!rows.length) return note("Nobody yet.");
    return h("div", { class: "dbars" }, rows.map(([k, n]) => h("div", { class: "dbar" }, h("span", {}, k),
      h("i", { style: `width:${Math.max(3, 100 * n / top)}%` }), h("b", {}, String(n)))));
  };

  const chart = d => {
    const hb = d.hourly, W = 720, H = 140, pad = 22, bw = (W - pad) / hb.length;
    const tot = b => b.blocked + b.login + b.threat, top = Math.max(1, ...hb.map(tot));
    const svg = s("svg", { viewBox: `0 0 ${W} ${H + 18}`, class: "dchart", role: "img", "aria-label": "Events per hour" });
    svg.append(s("text", { x: 0, y: 10, class: "ax" }, String(top)), s("line", { x1: pad, x2: W, y1: H, y2: H, class: "base" }));
    hb.forEach((b, i) => {
      let y = H; const x = pad + i * bw + 1;
      for (const [k, cls] of [["blocked", "d-low"], ["login", "d-mid"], ["threat", "d-high"]]) {
        if (!b[k]) continue; const hgt = Math.max(1.5, (H - 14) * b[k] / top); y -= hgt;
        svg.append(s("rect", { x, y, width: Math.max(1, bw - 2), height: hgt, class: "bar " + cls },
          s("title", {}, `${new Date(b.t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}: ${b[k]} ${k === "blocked" ? "blocked packet(s)" : k === "login" ? "failed sign-in(s)" : "threat(s)"}`)));
      }
      if (i % 6 === 0) svg.append(s("text", { x, y: H + 14, class: "ax" }, new Date(b.t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })));
    });
    return h("div", {}, svg, h("div", { class: "dkey" }, h("span", { class: "d-low" }, "blocked by the firewall"),
      h("span", { class: "d-mid" }, "failed sign-ins"), h("span", { class: "d-high" }, "threats")));
  };

  // These actions pass through JARVIS's safety guard, which may ask "may I?" first. That question is
  // published to the chat, but this screen has no chat, so the button looked dead. Show it right here.
  const confirmBox = (ask, decide) => {
    const shade = h("div", { class: "pickshade", role: "dialog", "aria-modal": "true", "aria-label": "Needs your OK" });
    const close = () => { shade.remove(); document.removeEventListener("keydown", esc); };
    const esc = e => { if (e.key === "Escape") { close(); decide(false); } };
    const go = allow => () => { close(); decide(allow); };
    shade.append(h("section", { class: "panel pickbox dconfirm" },
      h("div", { class: "ph" }, h("h2", {}, "Needs your OK")),
      h("div", { class: "pickbody" }, h("p", { class: "dcq" }, ask.summary),
        h("div", { class: "fa" }, btn("Allow", go(true), "go"), btn("Not now", go(false), "sm")))));
    shade.addEventListener("click", e => { if (e.target === shade) { close(); decide(false); } });
    document.addEventListener("keydown", esc);
    document.body.append(shade);
  };
  const done = j => { say((j.result || "").replace(/^ERROR:\s*/, ""), j.state === "failed"); SCREENS.defense.ref && SCREENS.defense.ref(); };
  // Run a guarded tool and surface its "may I?" here. The live job updates arrive over SSE into A.jobs.
  const guardedRun = async (tool, args) => {
    const j0 = await run(tool, args, { wait: 1, quiet: true });
    if (!j0) return;
    if (j0.state === "done" || j0.state === "failed") return done(j0);
    let answered = false, start = Date.now();
    const tick = () => {
      const j = A.jobs.get(j0.id) || j0;
      if (j.ask && j.ask.id && !answered) {
        answered = true;
        confirmBox(j.ask, async allow => {
          try { await api("/api/confirm", { id: j.ask.id, allow }); } catch (e) { say(e.message, true); return; }
          if (allow) { say("Working…"); start = Date.now(); watch(); }
          else say("Left as it is.");
        });
        return;  // stop polling until the answer; watch() resumes it
      }
      if (j.state === "done" || j.state === "failed") return done(j);
      if (Date.now() - start < 180000) setTimeout(tick, 500);
    };
    const watch = () => { const w = () => { const j = A.jobs.get(j0.id); if (j && (j.state === "done" || j.state === "failed")) return done(j); if (Date.now() - start < 180000) setTimeout(w, 500); }; w(); };
    tick();
  };

  const block = (ip, un) => guardedRun("block_ip", un ? { ip, unblock: true } : { ip });
  const mark = args => guardedRun("defense_mark", args);
  const guardAct = (action, pid) => guardedRun("guard_mode", pid ? { action, pid } : { action });

  // Info: everything JARVIS has on one warning (tools/defense_info.py), in a panel over the screen.
  const when = t => t ? new Date(t * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
  const LABEL = k => k === "t" ? "When" : k.replace(/_/g, " ").replace(/^./, c => c.toUpperCase());
  const val = (k, v) => v == null || v === "" ? null : typeof v === "boolean" ? (v ? "yes" : "no")
    : /^(t|last|first|started|modified|created|collected_at|since)$/.test(k) && typeof v === "number" ? when(v)
    : k === "size" ? size(v) : Array.isArray(v) ? (v.length ? v.map(x => typeof x === "object" ? JSON.stringify(x) : String(x)).join(", ") : null)
    : typeof v === "object" ? JSON.stringify(v) : String(v);
  const kv = (o, skip) => { const rows = Object.entries(o || {}).filter(([k, v]) => !(skip || []).includes(k) && val(k, v) != null);
    return rows.length ? h("div", { class: "dkv" }, rows.map(([k, v]) => [h("b", {}, LABEL(k)), h("span", {}, val(k, v))])) : null; };
  const links = ls => ls && ls.length ? h("div", { class: "dlinks" }, ls.map(l => h("a", { href: l.url, target: "_blank", rel: "noopener noreferrer" }, l.name))) : null;
  const sect = (title, ...kids) => kids.flat().some(k => k) ? h("section", { class: "dinfo-s" }, h("h4", {}, title), ...kids) : null;
  const records = d => {
    const rs = d.records || [];
    if (!rs.length) return null;
    return sect(`Every record behind it (${d.records_total}${d.records_total > rs.length ? ", newest " + rs.length + " shown" : ""})`,
      h("div", { class: "drecs" }, rs.map((r, n) => {
        const head = [when(r.t), r.program || r.account || r.trail || r.signature || r.file || r.port || r.remote || r.log || ""].filter(Boolean).join(" · ");
        const flat = Object.fromEntries(Object.entries(r).filter(([k]) => !["fields", "more_fields"].includes(k)));
        return h("details", { open: n < 3 || null }, h("summary", {}, head || "record " + (n + 1)), kv(flat),
          r.fields ? h("div", {}, h("small", { class: "dsub" }, "Event fields"), kv(r.fields)) : null,
          r.more_fields ? h("div", {}, h("small", { class: "dsub" }, "More fields"), kv(r.more_fields)) : null);
      })));
  };
  const program = p => h("details", { open: true, class: "dprog" },
    h("summary", {}, p.name + (p.running && p.running.length ? "  · running now" : p.exists ? "" : "  · not on disk any more")),
    kv({ path: p.path, exists: p.exists, size: p.size, created: p.created, modified: p.modified, sha256: p.sha256,
      unusual_folder: p.odd_place || null,
      signature: p.signature ? `${p.signature.status}${p.signature.signer ? " · " + p.signature.signer : ""}` : (p.exists ? "not checked" : null),
      signed_by_authority: p.signature && p.signature.issuer, signature_valid_until: p.signature && p.signature.valid_until }),
    (p.running || []).map(r => h("div", { class: "drun" }, h("small", { class: "dsub" }, `Running as pid ${r.pid}`),
      kv({ status: r.status, user: r.user, started: r.started, command_line: r.cmdline,
        started_by: (r.parents || []).map(x => `${x.name} (pid ${x.pid})`).join(" ← "),
        connections: (r.connections || []).map(c => `${c.remote} ${c.status}`).join(", ") }))),
    links(p.links));
  const info = async i => {
    const shade = h("div", { class: "pickshade", role: "dialog", "aria-modal": "true", "aria-label": "Everything about this warning" });
    const body = h("div", { class: "pickbody dinfo" }, note("Gathering everything about it..."));
    const close = () => { shade.remove(); document.removeEventListener("keydown", esc); };
    const esc = e => { if (e.key === "Escape") close(); };
    const acts = h("span", { class: "fa" }), title = h("h2", {}, WHAT[i.kind] || i.kind);
    shade.append(h("section", { class: "panel pickbox dinfobox" }, h("div", { class: "ph" }, title, acts, btn("Close", close, "sm")), body));
    shade.addEventListener("click", e => { if (e.target === shade) close(); });
    document.addEventListener("keydown", esc);
    document.body.append(shade);
    let d;
    try { d = await api("/api/defense/info?key=" + encodeURIComponent(i.key)); } catch (e) { body.textContent = ""; body.append(note(e.message, true)); return; }
    body.textContent = "";
    if (d.error) { body.append(note(d.error, true)); return; }
    const text = JSON.stringify(d, null, 2);
    acts.append(btn("Copy all", () => { navigator.clipboard && navigator.clipboard.writeText(text); say("Copied everything about this warning"); }, "sm"),
      h("a", { class: "ib sm", href: URL.createObjectURL(new Blob([text], { type: "application/json" })), download: `defense-${i.kind}-${Math.round(d.collected_at)}.json` }, "Save"));
    const inc = d.incident, a = d.address, g = d.guard || {};
    body.append(...[
      h("div", { class: "dinfo-top" }, lvTag(d.level), h("b", {}, inc.rule || inc.detail),
        h("small", {}, `${inc.count} time(s) · first ${when(inc.first)} · last ${when(inc.last)}`)),
      sect("What it means", h("p", {}, d.what_it_means), d.what_to_do ? h("p", { class: "dtodo" }, d.what_to_do) : null),
      sect("The warning", kv(inc, ["key", "pidpaths", "info", "sample"]), inc.sample ? h("pre", { class: "dlog" }, inc.sample) : null),
      a ? sect("The other side's address", kv({ address: a.ip, ip_version: a.version ? "IPv" + a.version : "", network_kind: a.local,
        reverse_dns: a.reverse_dns, hostname: a.host, place: a.where, city: a.city, country: a.country, network_owner: a.org, asn: a.asn,
        latitude: a.lat, longitude: a.lon, blocked_by_you: a.blocked_by_you, blocked_by_guard: a.blocked_by_guard,
        packets_dropped: a.firewall_drops, protocols: Object.entries(a.protocols || {}).map(([k, v]) => `${k} ${v}`).join(", "),
        ports_tried: (a.ports_tried || []).map(p => `${p.port} (${p.times}×)`).join(", "), failed_sign_ins: a.failed_signins,
        connected_now: (a.connected_now || []).map(c => `${c.program} pid ${c.pid} ${c.local_port}→${c.remote_port}`).join(", "),
        on_bad_lists: (a.on_bad_lists || []).join("; ") }),
        (a.other_warnings || []).length ? h("div", {}, h("small", { class: "dsub" }, "Other warnings from this address"),
          h("div", { class: "drecs" }, a.other_warnings.map(o => h("div", { class: "dline" }, lvTag(o.level), ` ${o.what} · ${o.count}× · ${when(o.last)}`)))) : null,
        links(a.links), a.links && a.links.length ? note("These sites only see the address when you open a link.") : null) : null,
      d.rule ? sect("The rule", kv(d.rule)) : null,
      (d.programs || []).length ? sect("Programs involved", d.programs.map(program)) : null,
      sect("Touched", kv({ files: (d.files || []).join("\n"), registry_keys: (d.registry || []).join("\n"), accounts: (d.accounts || []).join(", "),
        other_addresses: (d.other_addresses || []).join(", ") })),
      sect("Guard mode", kv({ guard_now: g.mode, automatic_guard: g.setting, guard_acts_on_this: g.would_act, address_blocked_by_guard: g.blocked,
        frozen: (g.frozen || []).map(f => `${(f.path || "").split("\\").pop()} pid ${f.pid}`).join(", ") }),
        (g.history || []).length ? h("div", { class: "drecs" }, g.history.map(x => h("div", { class: "dline" }, `${when(x.t)}  ${x.what}`))) : null),
      records(d),
      (d.timeline || []).length ? sect("Timeline around it (same address or programs, ±10 min)",
        h("div", { class: "drecs" }, d.timeline.map(x => h("div", { class: "dline" }, h("code", {}, when(x.t)), ` ${x.source}: ${x.what}`)))) : null,
      sect("Look it up", links(d.links)),
      note(`Collected ${when(d.collected_at)} on this PC. Nothing here leaves the PC unless you copy, save or open a link.`)].filter(Boolean));
  };
  const infoBtn = i => i.key ? btn("Info", () => info(i), "sm", "Everything JARVIS knows about this warning") : null;

  // Guard mode (tools/guardmode.py): Guard starts by itself on a real alarm; Lockdown only when you press it.
  const guardCard = g => {
    if (!g) return null;
    const MODE = { watch: ["Watching", "d-ok", "Guard starts by itself on a new high alarm: it blocks the attacker's address and freezes the program."],
      guard: ["GUARD MODE ON", "d-high", "The attacker's address is blocked and the program frozen. Lock down to cut the internet too, or go back to watching if this was you."],
      lockdown: ["LOCKDOWN", "d-high", "Every internet connection is blocked except Telegram and your home network. All clear lifts it (Windows asks for admin)."] };
    const [title, cls, say1] = MODE[g.mode] || MODE.watch;
    const setting = g.setting === "auto" ? "" : g.setting === "manual" ? " Automatic Guard is off (defense.guard: manual)." : " Guard mode is off (defense.guard: off).";
    return h("section", { class: "card dguard " + cls },
      h("div", { class: "dlevel" }, h("b", {}, title), h("small", {}, (g.since ? "since " + ago(g.since) + ". " : "") + say1 + setting)),
      g.installed ? h("div", { class: "fa" },
        g.mode !== "lockdown" ? btn("Lock down", () => guardAct("lockdown"), "sm", "Cut every internet connection except Telegram and your home network, and lock the screen") : null,
        g.mode === "lockdown" ? btn("All clear", () => guardAct("all_clear"), "sm", "Lift the lockdown. Windows asks for admin.") : null,
        g.mode === "guard" ? btn("Back to watching", () => guardAct("calm"), "sm", "It was you: stop Guard mode (blocked addresses and frozen programs stay until you undo them)") : null,
        g.mode === "watch" ? btn("Guard now", () => guardAct("guard"), "sm") : null)
        : note("One-time: run scripts/defense/setup_guard_mode.ps1 in PowerShell as administrator, then restart JARVIS.", true),
      g.frozen.length ? h("div", { class: "dtable" }, g.frozen.map(p => h("div", { class: "drow dfz" }, h("i", { class: "tag dlv d-high" }, "FROZEN"),
        h("span", { title: p.why }, (p.path || "").split("\\").pop() || "pid " + p.pid, h("small", {}, `pid ${p.pid} · ${p.path || ""} · ${p.why || ""}`)),
        h("span", { class: "fa" }, btn("End it", () => guardAct("end", p.pid), "sm", "Close this program for good (Windows asks for admin)"),
          btn("Resume", () => guardAct("resume", p.pid), "sm", "It's fine: let it run again (Windows asks for admin)"))))) : null,
      g.blocked.length ? note("Blocked by Guard: " + g.blocked.join(", ") + ". Unblock them in the list below.") : null,
      g.log && g.log.length ? h("details", {}, h("summary", {}, "What the helper did"), h("pre", { class: "dlog" }, g.log.join("\n"))) : null);
  };

  const wrap = xscreen("defense", (body, d, refresh) => {
    SCREENS.defense.ref = refresh;
    tools.textContent = "";
    tools.append(
      btn(showLow ? "Hide small stuff" : "Show everything", () => { showLow = !showLow; say(showLow ? "Showing small items too." : "Hiding single blocked packets."); refresh(); }, "sm"),
      btn("Refresh", async () => {
        say("Refreshing…");
        await refresh({ fresh: true });
        const hd = body.querySelector(".dhead"); if (hd) { hd.classList.add("flash"); setTimeout(() => hd.classList.remove("flash"), 900); }
        say("Updated " + new Date().toLocaleTimeString() + ".");
      }, "sm"));
    clearInterval(timer);
    timer = setInterval(() => { if (!document.body.contains(wrap)) { clearInterval(timer); return; } refresh(); }, 30000);
    const c = d.counts, [head, cls] = LV[d.level];
    body.append(h("section", { class: "card dhead " + cls },
      h("div", { class: "dlevel" }, h("b", {}, head), h("small", {}, `last ${d.hours} h · checked ${new Date(d.at * 1000).toLocaleTimeString()}`)),
      h("div", { class: "sstats" }, stat("Addresses", String(d.attackers)), stat("Blocked packets", String(c.blocked)), stat("Port scans", String(c.scans)),
        stat("Failed sign-ins", String(c.logins)), stat("Threats", String(c.threats)), stat("Unusual outgoing", String(c.outgoing)),
        stat("Attacker behaviour", String(c.sigma || 0)), stat("Tampering", String(c.tamper || 0)), stat("Bad traffic", String(c.network || 0)))));
    if (d.guard) body.append(guardCard(d.guard));
    const on = (ok, yes, no) => h("span", { class: "dstate " + (ok ? "d-ok" : "d-mid") }, ok ? yes : no);
    const baitOn = d.bait_files.filter(b => b.there).length, mp = d.defender || {};
    body.append(card("Deep watch", h("div", { class: "ddeep" },
      h("div", {}, h("b", {}, "Sysmon"), on(d.sysmon === "Running", "recording", d.sysmon === "missing" || !d.sysmon ? "not installed" : d.sysmon), h("small", {}, "every program, connection and autostart change")),
      h("div", {}, h("b", {}, "Sigma rules"), on(d.hunt.ran && !d.hunt.note, d.hunt.ran ? "hunted " + ago(d.hunt.ran) : "on", "not running"), h("small", {}, d.hunt.note || `${d.hunt.rules_fired} rule(s) fired in the last ${d.hours} h`)),
      h("div", {}, h("b", {}, "Bait files"), on(baitOn && baitOn === d.bait_files.length, baitOn + " armed", "not set up"), h("small", {}, "any read raises an alarm at once")),
      h("div", {}, h("b", {}, "Defender"), on(mp.realtime !== false, mp.tamper ? "on, tamper-protected" : "on", "real-time OFF"), h("small", {}, "real-time protection")),
      h("div", {}, h("b", {}, "Maltrail"), on(d.sources.maltrail && d.sources.maltrail.ok, "watching traffic", "not installed"), h("small", {}, (d.sources.maltrail && d.sources.maltrail.note) || "known-bad addresses and domains this PC talks to")),
      h("div", {}, h("b", {}, "Suricata"), on(d.sources.suricata && d.sources.suricata.ok, "connected", "needs a sensor box"), h("small", {}, (d.sources.suricata && d.sources.suricata.ok) ? "network attacks on the whole home network" : (d.sources.suricata && d.sources.suricata.note) || "")),
      h("div", {}, h("b", {}, "Copies off this PC"), on(!!d.offsite, "on", "Telegram only"), h("small", {}, d.offsite || "set defense.offsite_folder to a cloud-synced folder"))),
      d.sources.sysmon.ok && d.sources.bait.ok ? null : note("One-time: run scripts/defense/setup_deep_defense.ps1 in PowerShell as administrator, then restart JARVIS.")));
    const off = Object.entries(d.sources).filter(([k, v]) => !v.ok && !["sysmon", "sigma", "bait", "maltrail", "suricata"].includes(k));  // those: Deep watch
    if (off.length) body.append(card("Not visible yet", note(off.map(([k, v]) => `${k}: ${v.note || "off"}`).join(" · "), true),
      note(`One-time fix: run ${d.setup} in PowerShell as administrator, then sign out and back in.`)));
    body.append(h("div", { class: "two" }, card("Where they come from", map(d)), card("By country", countries(d))));
    body.append(card("Events per hour", chart(d)));
    const sig = d.incidents.filter(i => i.kind === "sigma");
    body.append(card("Attacker behaviour (Sigma rules over Sysmon and Windows logs)", sig.length ? h("div", { class: "dtable" },
      sig.slice().sort((a, b) => (a.known ? 1 : 0) - (b.known ? 1 : 0)).slice(0, 40).map(i => h("div", { class: "drow dsig" }, lvTag(i.level),
        h("span", { title: i.detail }, i.rule, h("small", {}, (i.known ? "normal on this PC since setup, not alerted. " : "") + (i.sample || ""))),
        h("span", { class: "dtac" }, (i.tactics || []).map(t => h("em", {}, t))),
        h("span", {}, i.count + "×"), h("span", {}, ago(i.last)),
        h("span", { class: "fa" }, infoBtn(i), i.marked ? btn("Alert again", () => mark({ action: "not_normal", rule: i.rule, program: i.proc }), "sm")
          : i.dismissed ? btn("Undo", () => mark({ action: "undismiss", key: i.key }), "sm")
          : !i.known && i.proc ? btn("Mark normal", () => mark({ action: "normal", rule: i.rule, program: i.proc }), "sm",
            "Checked it and it's fine: stop alerting on this rule from " + i.proc + " (other programs still alert)")
          : !i.known ? btn("Dismiss", () => mark({ action: "dismiss", key: i.key }), "sm",
            "No single program to mark: this lowers it until the rule fires again") : null))))
      : note(d.hunt.ran ? "No Sigma rule fired. Hayabusa checks the newest events every 10 minutes." : "Waiting for the first hunt (needs Sysmon and Hayabusa from the deep-defense setup).")));
    const list = d.incidents.filter(i => i.kind !== "sigma" && (showLow || i.level !== "low"));
    const hidden = d.incidents.filter(i => i.kind !== "sigma").length - list.length;
    body.append(card("Who's knocking", list.length ? h("div", { class: "dtable" },
      h("div", { class: "drow dth" }, h("span", {}, ""), h("span", {}, "What"), h("span", {}, "Address"), h("span", {}, "Where / network"),
        h("span", {}, "Times"), h("span", {}, "Last"), h("span", {}, "")),
      list.slice(0, 120).map(i => h("div", { class: "drow" }, lvTag(i.level),
        h("span", { title: i.detail }, WHAT[i.kind] || i.kind, h("small", {}, i.detail)),
        h("code", {}, i.ip || "—"), h("span", { class: "dwhere" }, where(i) || "—"),
        h("span", {}, String(i.count)), h("span", {}, ago(i.last)),
        h("span", { class: "fa" }, infoBtn(i), i.ip && !(i.info && i.info.local && i.kind !== "inbound")
          ? (i.blocked ? btn("Unblock", () => block(i.ip, true), "sm") : btn("Block", () => block(i.ip), "sm")) : null,
          i.ip ? btn("Copy", () => { navigator.clipboard && navigator.clipboard.writeText(i.ip); say("Copied " + i.ip); }, "sm") : null,
          i.dismissed ? btn("Undo", () => mark({ action: "undismiss", key: i.key }), "sm")
            : i.level !== "low" ? btn("Dismiss", () => mark({ action: "dismiss", key: i.key }), "sm") : null))))
      : note(d.incidents.length ? "Only small stuff (single blocked packets). Show everything to see it." : "Nobody is knocking. Nothing was blocked, no failed sign-ins, no threats."),
      hidden && list.length ? note(`${hidden} small item(s) hidden: single blocked packets from one address.`) : null));
    body.append(h("div", { class: "two" },
      card("Programs talking to the internet", d.talkers.length ? h("div", { class: "recent" }, d.talkers.map(t => h("div", { class: "frow compact" },
        h("i", { class: "tag" }, String(t.count)), h("div", { class: "fn" }, h("span", {}, t.name + " → " + t.ip), h("small", {}, [t.info.where, t.info.org].filter(Boolean).join(" · "))), h("span", {}))))
        : note("No connections to the internet right now, or they couldn't be read.")),
      card("Open doors (listening for the network)", d.exposed.length ? h("div", { class: "recent" }, d.exposed.map(x => h("div", { class: "frow compact" },
        h("i", { class: "tag" }, String(x.port)), h("div", { class: "fn" }, h("span", {}, x.name), h("small", {}, x.path || x.on)), h("span", {}))))
        : note("Nothing is listening for the network."),
        note("Each of these can be reached by other devices on your network, if the firewall lets them in. Close what you don't use."))));
    if (d.blocked_ips.length) body.append(card("Blocked by you", h("div", { class: "recent" }, d.blocked_ips.map(ip => h("div", { class: "frow compact" },
      h("i", { class: "tag" }, "BLK"), h("div", { class: "fn" }, h("code", {}, ip)), h("div", { class: "fa" }, btn("Unblock", () => block(ip, true), "sm")))))));
    body.append(h("div", { style: "margin:4px 14px 0" }, note("JARVIS only watches and blocks; he never acts against the other side. Internet addresses are looked up at ipinfo.io (the address only); local ones never leave this PC.")));
  });
  return wrap;
};

/* OBS */
SCREENS.obs = tools => {
  const act = (action, name) => run("obs", name ? { action, name } : { action }, { wait: 10, quiet: true }).then(j => { if (j && j.state === "done") say(j.result); setTimeout(() => SCREENS.obs.ref && SCREENS.obs.ref(), 700); });
  const obsProg = A.cat.programs.find(p => /^obs/i.test(p.name));
  if (obsProg) tools.append(btn("Open OBS", () => openThing({ id: obsProg.id }, "Starting OBS"), "sm"));
  const w = xscreen("obs", (body, d) => {
    if (!d.connected) {
      body.append(card("Not connected", note(d.installed ? "Start OBS, then in OBS: Tools > WebSocket Server Settings > Enable WebSocket server. JARVIS reads the password itself." : "OBS Studio isn't installed on this PC yet (winget install OBSProject.OBSStudio).", true),
        d.error ? note(d.error) : null, btn("Try again", () => SCREENS.obs.ref(), "sm")));
      return;
    }
    const rec = d.record || {}, st = d.stream || {};
    body.append(card("Now", h("div", { class: "sstats" },
      stat("Scene", d.scene || "?"), stat("Recording", rec.outputActive ? (rec.outputPaused ? "paused " : "ON ") + (rec.outputTimecode || "").slice(0, 8) : "off"),
      stat("Streaming", st.outputActive ? "LIVE " + (st.outputTimecode || "").slice(0, 8) : "off")),
      h("div", { class: "acts" },
        rec.outputActive ? btn("Stop recording", () => act("record_stop"), "go") : btn("Start recording", () => act("record_start"), "go"),
        rec.outputActive ? (rec.outputPaused ? btn("Resume", () => act("record_resume"), "sm") : btn("Pause", () => act("record_pause"), "sm")) : null,
        st.outputActive ? btn("Stop streaming", () => act("stream_stop")) : btn("Go live", () => act("stream_start"), "", "Asks first: this goes out to the public"),
        btn("Save replay", () => act("replay_save"), "sm"), btn("Picture of the scene", () => run("obs", { action: "screenshot" }), "sm"))));
    body.append(card("Scenes", h("div", { class: "tiles" }, (d.scenes || []).map(s => h("button", { class: "tile", type: "button", "aria-pressed": String(s === d.scene), onclick: () => act("scene", s) }, h("i", { class: "tag" }, initials(s)), h("b", {}, s))))));
    body.append(card("Sources", h("div", {}, (d.inputs || []).map(i => h("div", { class: "frow" }, h("i", { class: "tag" }, "SRC"), h("div", { class: "fn" }, h("span", {}, i)),
      h("div", { class: "fa" }, btn("Mute", () => act("mute", i), "sm"), btn("Unmute", () => act("unmute", i), "sm")))))));
  });
  SCREENS.obs.ref = () => w.isConnected && w.refresh();
  const wrap = h("div"); wrap.append(w, jobsBox("obs")); return wrap;
};

/* Music: Pear Desktop */
SCREENS.music = tools => {
  const pear = A.cat.programs.find(p => /^(pear|youtube music)/i.test(p.name));
  if (pear) tools.append(btn("Open " + pear.name, () => openThing({ id: pear.id }, "Starting " + pear.name), "sm"));
  tools.append(btn("Refresh", () => SCREENS.music.ref(), "sm"));
  const act = (action, extra) => run("music", { action, ...(extra || {}) }, { wait: 15, quiet: true }).then(j => { if (j && j.state === "done") say(j.result); setTimeout(() => SCREENS.music.ref(), 500); });
  const w = xscreen("music", (body, d) => {
    if (!d.connected) {
      body.append(card("Not connected", note(d.installed ? "Open Pear Desktop and turn on Plugins > API Server (authorization: none, or accept JARVIS's pop-up once)." : "Pear Desktop isn't installed on this PC yet (winget install th-ch.YouTubeMusic).", true), d.error ? note(d.error) : null));
      return;
    }
    const s = d.song || {}, v = d.volume || {};
    const vol = h("input", { type: "range", min: 0, max: 100, value: String(v.state ?? 50), "aria-label": "Volume", onchange: e => act("volume", { value: Number(e.target.value) }) });
    body.append(card("Now playing",
      s.title ? h("div", { class: "frow" }, s.imageSrc ? null : h("i", { class: "tag" }, "MUS"), h("div", { class: "fn" }, h("span", {}, s.title), h("small", {}, [s.artist, s.album].filter(Boolean).join(" · ")))) : note("Nothing playing."),
      h("div", { class: "acts" }, btn("⏮", () => act("previous"), "", "Previous"), btn(s.isPaused === false ? "Pause" : "Play", () => act("toggle"), "go"), btn("⏭", () => act("next"), "", "Next"),
        btn("Like", () => act("like"), "sm"), btn("Shuffle", () => act("shuffle"), "sm"), btn("Repeat", () => act("repeat"), "sm")),
      fld("Volume", vol)));
    const sf = h("form", { class: "row2", onsubmit: e => { e.preventDefault(); const q = values(sf).q; if (q) act(e.submitter && e.submitter.value === "queue" ? "add_to_queue" : "play_song", { query: q }); } },
      fld("Play a song", inp("q", { placeholder: "artist and song" })), h("button", { class: "ib go", type: "submit", value: "play" }, "Play now"), h("button", { class: "ib", type: "submit", value: "queue" }, "Play next"));
    body.append(card("Find music", sf));
  });
  SCREENS.music.ref = () => w.isConnected && w.refresh();
  const wrap = h("div"); wrap.append(w, jobsBox("music")); return wrap;
};

/* Audiobooks */
SCREENS.audiobooks = tools => {
  tools.append(btn("Open audiobookshelf", () => go("business"), "sm"));
  return xscreen("audiobooks", (body, d, refresh) => {
    if (!d.tool && !d.docker) body.append(note("ebook2audiobook isn't on this PC yet. JARVIS sets it up on his next PC session.", true));
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f); if (!v.path) { say("Pick an ebook.", true); return; }
      await run("audiobook", { action: "make", path: v.path, language: v.language, voice: v.voice, engine: v.engine }, { wait: 20 });
      setTimeout(refresh, 1500);
    } },
      fld("Ebook", withBrowse(inp("path", { placeholder: "EPUB, PDF, MOBI, TXT, DOCX" }), { ext: /\.(epub|pdf|mobi|azw3|fb2|txt|docx|rtf|odt|html?)$/i }), "", "wide"),
      fld("Language", sel("language", [["en", "English"], ["bg", "Bulgarian"], ["de", "German"], ["ru", "Russian"], ["it", "Italian"], ["es", "Spanish"]], "en")),
      fld("Voice", sel("engine", [["", "Best for the language"], ["xtts", "XTTS (natural, slow)"], ["vits", "VITS (faster)"], ["fairseq", "Fairseq (many languages)"]], "")),
      fld("Clone a voice (optional)", withBrowse(inp("voice", { placeholder: "a clean 10-30 s WAV" }), { ext: /\.(wav|mp3)$/i }), "", "wide"),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Make the audiobook")));
    body.append(card("Make an audiobook", f, note("A whole book takes hours on the processor. It runs in the background; you can close this.")));
    if (d.jobs.length) body.append(card("Being made", h("div", { class: "cardtools" }, btn("Refresh", refresh, "sm"), btn("Stop all", () => run("audiobook", { action: "stop" }, { wait: 10 }).then(refresh), "sm")),
      d.jobs.slice(0, 8).map(j => h("div", { class: "frow" }, h("i", { class: "tag" }, j.running ? "…" : "OK"),
        h("div", { class: "fn" }, h("span", {}, j.book.split(/[\\/]/).pop()), h("small", {}, (j.running ? "working " + (j.progress || "") : (j.ended || "ended")) + ", started " + j.started)),
        h("div", { class: "fa" }, btn("Folder", () => openPath(j.out), "sm"))))));
    body.append(card("Your audiobooks", d.books.length ? h("div", {}, d.books.map(b => fileRow({ ...b, kind: "audio" }))) : note("None yet. They are kept in " + d.library + ".")));
  });
};

/* OpenSCAD */
SCREENS.openscad = tools => {
  tools.append(folderBtn("3d"));
  return xscreen("openscad", (body, d) => {
    if (!d.installed) body.append(note("OpenSCAD isn't installed on this PC yet (winget install OpenSCAD.OpenSCAD).", true));
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f);
      await run("openscad_run", { script: v.script, name: v.name, export: v.export, render: true });
      say("OpenSCAD is working on it.");
    } },
      fld("Script, in millimetres", h("textarea", { name: "script", rows: 10, class: "code", spellcheck: "false" }, d.example), "cube, cylinder, sphere, translate, rotate, difference, union, hull, linear_extrude, text", "wide"),
      fld("Name", inp("name", { placeholder: "bracket" })),
      fld("Save as", sel("export", [["stl", "STL, for printing"], ["3mf", "3MF, for printing (with units)"], ["svg", "SVG (2D)"], ["dxf", "DXF (2D, laser/CNC)"]], "stl")),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Run in OpenSCAD")));
    body.append(card("OpenSCAD", f), jobsBox("openscad"), card("Your 3D files", recent("3d", "stl,3mf,scad,png", 24)));
  });
};

/* Motion: animated video from HTML + GSAP, rendered by HyperFrames */
SCREENS.motion = tools => {
  tools.append(folderBtn("motion"));
  return xscreen("motion", (body, d) => {
    if (!d.installed) body.append(note(d.why || "Motion graphics needs Node.js 22+, HyperFrames and FFmpeg (scripts\\media\\install_motion.ps1).", true));
    const f = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(f);
      if (!v.text && !v.html.trim()) { say("Type a title, or paste a full HTML composition.", true); return; }
      const wh = (v.size || "1280x720").split("x");
      await run("motion_make", { html: v.html, text: v.text, subtitle: v.subtitle, bg: v.bg, fg: v.fg,
        seconds: Number(v.seconds) || 5, width: Number(wh[0]) || 1280, height: Number(wh[1]) || 720,
        fps: Number(v.fps) || 30, name: v.name });
      say("Rendering the clip… this runs on the processor, so a few seconds of video takes a little while.");
    } },
      fld("Title text", inp("text", { placeholder: "Hameleon" })),
      fld("Subtitle", inp("subtitle", { placeholder: "everything for your home" })),
      h("div", { class: "row" }, fld("Seconds", inp("seconds", { type: "number", value: "5", min: "1", max: "60" })),
        fld("FPS", sel("fps", [["30", "30"], ["24", "24"], ["60", "60"]], "30")),
        fld("Size", sel("size", [["1280x720", "720p"], ["1920x1080", "1080p"], ["1080x1080", "Square"], ["1080x1920", "Vertical"]], "1280x720"))),
      h("div", { class: "row" }, fld("Background", inp("bg", { type: "color", value: "#0b1020" })), fld("Text colour", inp("fg", { type: "color", value: "#ffffff" }))),
      fld("Name", inp("name", { placeholder: "intro" })),
      fld("Or a full HTML composition (advanced)", h("textarea", { name: "html", rows: 8, class: "code", spellcheck: "false", placeholder: "leave empty to use the title card above" }), "a page with a paused GSAP timeline pushed to window.__timelines", "wide"),
      h("div", { class: "acts" }, h("button", { class: "ib go", type: "submit" }, "Render video")));
    body.append(card("Motion graphics", f, note("Title cards, lower-thirds, logo stings, kinetic text. Rendered to MP4 with HyperFrames (headless Chrome + FFmpeg).")),
      jobsBox("motion"), card("Your clips", recent("motion", "mp4", 18, true)));
  });
};

/* Sketches: Excalidraw */
SCREENS.sketch = tools => {
  tools.append(folderBtn("sketches"));
  return xscreen("sketch", (body, d) => {
    body.append(card("Excalidraw", note("Ask JARVIS for a sketch (\"sketch the shop's layout\") or make furniture in the Workshop: each makes a .excalidraw file. Open it in Excalidraw to keep drawing: the local one (Apps > Business apps > Excalidraw) or excalidraw.com, menu > Open."),
      h("div", { class: "acts" }, btn("Open excalidraw.com", () => run("open_web", { url: "https://excalidraw.com" }, { wait: 10, quiet: true })), btn("Local Excalidraw", () => go("business"), "sm"))));
    body.append(card("Your sketches", d.files.length ? h("div", { class: "gal" }, d.files.map(f => h("div", { class: "pic" },
      f.png ? h("img", { src: fileUrl(f.png, true), alt: f.name, loading: "lazy" }) : h("i", { class: "tag" }, "SKT"),
      h("small", {}, f.name), h("div", { class: "fa" }, btn("Show file", () => openPath(f.path, "explorer"), "sm"))))) : note("No sketches yet.")));
    body.append(jobsBox("sketch"));
  });
};

/* Sync: rclone + Syncthing */
SCREENS.sync = tools => {
  return xscreen("sync", (body, d, refresh) => {
    const c = h("form", { class: "form", onsubmit: async e => {
      e.preventDefault(); const v = values(c); if (!v.source) return;
      await run("cloud", { action: e.submitter ? e.submitter.value : "list", source: v.source, target: v.target });
    } },
      fld("From", withBrowse(inp("source", { placeholder: "gdrive:Photos  or a folder here" }), { dirs: true }), "", "wide"),
      fld("To", withBrowse(inp("target", { placeholder: "a folder here  or onedrive:Backup" }), { dirs: true }), "", "wide"),
      h("div", { class: "acts" }, h("button", { class: "ib", type: "submit", value: "list" }, "Look inside"), h("button", { class: "ib", type: "submit", value: "size" }, "Size"),
        h("button", { class: "ib go", type: "submit", value: "copy" }, "Copy"), h("button", { class: "ib", type: "submit", value: "check" }, "Compare"),
        h("button", { class: "ib", type: "submit", value: "sync", title: "Makes To an exact copy of From: deletes extra files there. Asks first." }, "Mirror (asks)")));
    body.append(card("Cloud drives (rclone)", d.rclone ? (d.remotes && d.remotes.length ? h("div", { class: "tiles" }, d.remotes.map(r => h("button", { class: "tile", type: "button", onclick: () => { c.source.value = r.split(/\s+/)[0]; } }, h("i", { class: "tag" }, "CLD"), h("b", {}, r))))
      : note("No cloud connected yet. Connecting one needs your login once: open Terminal, run rclone config, and follow it (n = new, pick the cloud, accept in the browser).")) : note("rclone isn't installed on this PC yet (winget install Rclone.Rclone).", true), c));
    const st = card("Syncthing", h("div", { class: "cardtools" }, btn("Refresh", refresh, "sm")));
    if (!d.st_running) st.append(note(d.syncthing ? (d.st_error || "Syncthing isn't running.") : "Syncthing isn't installed on this PC yet (winget install Syncthing.Syncthing).", !d.syncthing));
    else {
      st.append(...(d.folders || []).map(f => h("div", { class: "frow" }, h("i", { class: "tag" }, "DIR"),
        h("div", { class: "fn" }, h("span", {}, f.label), h("small", {}, (f.paused ? "paused" : f.state) + (f.need ? `, ${f.need} to sync` : "") + `, ${f.files} files, ${size(f.bytes)}` + (f.errors ? `, ${f.errors} errors` : ""))),
        h("div", { class: "fa" }, btn("Rescan", () => run("syncthing", { action: "rescan", folder: f.id }, { wait: 10, quiet: true }).then(refresh), "sm"),
          btn(f.paused ? "Resume" : "Pause", () => run("syncthing", { action: f.paused ? "resume" : "pause", folder: f.id }, { wait: 10, quiet: true }).then(refresh), "sm")))));
      st.append(h("div", { class: "tiles" }, (d.devices || []).map(dv => h("div", { class: "tile" }, h("i", { class: "tag" }, dv.connected ? "ON" : "OFF"), h("b", {}, dv.name)))));
    }
    body.append(st, jobsBox("sync"));
  });
};

homeJobs();
load();
if (window.route) window.route();
})();
