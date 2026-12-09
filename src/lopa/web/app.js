"use strict";

// ---------- small DOM helpers: everything from the database goes in as text ----------
const $ = (id) => document.getElementById(id);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : String(v));
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));
const skeleton = (n = 6) => Array.from({ length: n }, () => h("div", { class: "skel" }));
const day = (iso) => (iso ? new Date(iso + (iso.length === 10 ? "T00:00:00" : "")).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "");
const when = (iso) => (iso ? new Date(iso).toLocaleString("en-IN", { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "");
const keyText = (key) => key.join(" · ");

// ---------- session token: arrives in the URL fragment, which never reaches a server ----------
let token = sessionStorage.getItem("lopa-token");
function takeToken() {
  const fromHash = location.hash.match(/token=([\w-]+)/);
  if (!fromHash) return false;
  token = fromHash[1];
  sessionStorage.setItem("lopa-token", token);
  history.replaceState(null, "", location.pathname);
  return true;
}
takeToken();
// Opening a new `lopa serve` link in the same tab only changes the fragment.
window.addEventListener("hashchange", () => { if (takeToken()) location.reload(); });

async function api(path, body) {
  const res = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: { "X-Lopa-Token": token || "", "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  let doc;
  try { doc = await res.json(); } catch { doc = { error: `the server answered ${res.status}` }; }
  if (!res.ok) {
    const err = new Error(doc.error || `the server answered ${res.status}`);
    err.status = res.status;
    err.kind = doc.kind;
    throw err;
  }
  return doc;
}

function errorBox(err, retry) {
  const msg = err.status === 401
    ? "This page has no valid session token. Open the link that `lopa serve` printed in your terminal."
    : err.message;
  return h("div", { class: "error", role: "alert" }, msg,
    retry && err.status !== 401 ? h("div", {}, h("button", { class: "btn secondary", type: "button", onclick: retry }, "Try again")) : null);
}

// ---------- status vocabulary ----------
const OWNERSHIP = {
  subject: ["YOU", "the person's own account row"],
  exclusive: ["OWN", "belongs only to this person"],
  shared: ["SHR", "belongs to this person and someone else"],
  mention: ["CPY", "someone else's row holding a copy of an identifier"],
};
const DECISION = {
  delete: ["DEL", "delete the row"],
  scrub: ["SCR", "keep the row, clear personal columns"],
  redact: ["RED", "redact copies of identifiers"],
  retain: ["KEP", "kept because the law requires it"],
  keep_for_other: ["SHR", "kept for the other person, identifiers redacted"],
  review: ["REV", "needs a person to decide"],
};
const legend = (vocab) => h("div", { class: "legend", "aria-label": "Status codes" },
  Object.values(vocab).map(([code, words]) => h("span", {}, h("span", { class: `code s-${code}` }, code), words)));

// ---------- state ----------
const state = { overview: null, subject: null, found: null, plan: null, planSel: null, personSel: null, receipts: null, receiptSel: null, sort: { col: "table", dir: 1 } };

// ---------- tabs ----------
const VIEWS = ["database", "person", "plan", "receipts"];
function show(view) {
  for (const v of VIEWS) {
    $(`v-${v}`).classList.toggle("on", v === view);
    $(`t-${v}`).setAttribute("aria-selected", String(v === view));
    $(`t-${v}`).tabIndex = v === view ? 0 : -1;
  }
  $("runbar").hidden = !(view === "plan" && state.plan && !state.plan.done);
  history.replaceState(null, "", `#${view}`);
  if (view === "database" && !state.overview) loadOverview();
  if (view === "receipts") loadReceipts();
}
document.querySelector(".tabs").addEventListener("click", (e) => { if (e.target.dataset.view) show(e.target.dataset.view); });
document.querySelector(".tabs").addEventListener("keydown", (e) => {
  const i = VIEWS.indexOf(document.activeElement.dataset.view);
  if (i < 0 || !["ArrowLeft", "ArrowRight"].includes(e.key)) return;
  const next = VIEWS[(i + (e.key === "ArrowRight" ? 1 : VIEWS.length - 1)) % VIEWS.length];
  show(next);
  $(`t-${next}`).focus();
});

// ---------- database ----------
async function loadOverview(refresh = false) {
  put($("database"), skeleton(10));
  try {
    state.overview = await api(`/api/overview${refresh ? "?refresh=1" : ""}`);
    $("demo").hidden = !state.overview.demo;
    $("dbname").textContent = `${state.overview.database} · lopa ${state.overview.version}`;
    renderOverview();
  } catch (err) {
    put($("database"), errorBox(err, () => loadOverview(refresh)));
  }
}

function renderOverview() {
  const o = state.overview;
  const q = ($("db-q")?.value || "").toLowerCase();
  const cat = $("db-cat")?.value || "";
  const hiddenOnly = $("db-hidden")?.checked || false;
  const personal = o.tables.flatMap((t) => t.personal.map((p) => ({ table: t.name, ...p })))
    .filter((p) => (!cat || p.category === cat) && (!q || `${p.table}.${p.column} ${p.kind}`.toLowerCase().includes(q)));
  const { col, dir } = state.sort;
  personal.sort((a, b) => (col === "confidence" ? (a.confidence - b.confidence) : String(a[col]).localeCompare(String(b[col]))) * dir
    || a.table.localeCompare(b.table) || a.column.localeCompare(b.column));
  const links = o.links.filter((l) => (!hiddenOnly || l.source !== "declared") && (!q || `${l.child}.${l.column} ${l.parent}`.toLowerCase().includes(q)));
  const declared = o.links.filter((l) => l.source === "declared").length;
  const categories = [...new Set(o.tables.flatMap((t) => t.personal.map((p) => p.category)))].sort();
  const sortBtn = (key, label) => h("button", { type: "button", onclick: () => { state.sort = { col: key, dir: state.sort.col === key ? -state.sort.dir : 1 }; renderOverview(); },
    "aria-label": `Sort by ${label}` }, label, state.sort.col === key ? (state.sort.dir > 0 ? " (A to Z)" : " (Z to A)") : "");
  const hadFocus = document.activeElement?.id;

  put($("database"),
    h("div", { class: "strip" }, h("h1", {}, "Database"),
      h("div", { class: "facts" },
        h("span", {}, `${o.tables.length} tables`),
        h("span", {}, `${o.tables.reduce((n, t) => n + t.personal.length, 0)} personal-data columns`),
        h("span", {}, `${declared} declared links, ${o.links.length - declared} found without a foreign key`),
        h("span", {}, `person table: ${o.principal || "not found, set principal in lopa.yaml"}`))),
    h("div", { class: "filters" },
      h("div", {}, h("label", { for: "db-q" }, "Filter by table or column"), h("input", { id: "db-q", value: q, oninput: renderOverview })),
      h("div", {}, h("label", { for: "db-cat" }, "Category"),
        h("select", { id: "db-cat", onchange: renderOverview }, h("option", { value: "" }, "All categories"),
          categories.map((c) => h("option", { value: c, selected: c === cat }, c.replace("_", " "))))),
      h("label", { class: "check" }, h("input", { type: "checkbox", id: "db-hidden", checked: hiddenOnly, onchange: renderOverview }), "Only links without a foreign key"),
      h("button", { class: "btn secondary", type: "button", onclick: () => loadOverview(true) }, "Scan again")),
    h("div", { class: "section" }, h("h2", {}, "Personal data"),
      h("p", { class: "small muted" }, "Found from the column name, from sampled values with checksums, or inside free text and JSON. Examples are masked."),
      personal.length ? h("table", { class: "data" },
        h("thead", {}, h("tr", {}, h("th", {}, sortBtn("table", "Table")), h("th", {}, "Column"), h("th", {}, sortBtn("kind", "Kind")),
          h("th", {}, sortBtn("confidence", "Confidence")), h("th", {}, "Evidence"), h("th", {}, "Example"))),
        h("tbody", {}, personal.map((p) => h("tr", {}, h("td", { class: "tablename" }, p.table), h("td", { class: "mono" }, p.column),
          h("td", { class: "kind" }, p.kind), h("td", { class: "num" }, p.confidence.toFixed(2)), h("td", {}, p.source), h("td", { class: "mono" }, p.example || "")))))
        : h("p", { class: "empty muted" }, "No personal-data column matches this filter.")),
    h("div", { class: "section" }, h("h2", {}, "Links"),
      h("p", { class: "small muted" }, "How rows point at other rows. Links found without a foreign key were checked against the data: the share of values that exist in the parent is shown."),
      links.length ? h("table", { class: "data" },
        h("thead", {}, h("tr", {}, h("th", {}, "Column"), h("th", {}, "Points at"), h("th", {}, "Found by"), h("th", {}, "Confidence"), h("th", {}, "Values found"), h("th", {}, "On delete"))),
        h("tbody", {}, links.map((l) => h("tr", {}, h("td", { class: "mono" }, `${l.child}.${l.column}`), h("td", { class: "tablename" }, l.parent),
          h("td", { class: `src-${l.source}` }, l.source === "declared" ? "foreign key" : l.source === "name" ? "column name" : l.source),
          h("td", { class: "num" }, l.confidence.toFixed(2)), h("td", { class: "num" }, l.containment == null ? "not checked" : `${Math.round(l.containment * 100)}%`),
          h("td", {}, l.on_delete || "")))))
        : h("p", { class: "empty muted" }, "No link matches this filter.")),
    o.warnings.length ? h("div", { class: "section" }, h("h2", {}, "Warnings"), h("div", { class: "lines" }, o.warnings.map((w) => h("div", {}, w)))) : null);
  if (hadFocus && $(hadFocus)) { $(hadFocus).focus(); if ($(hadFocus).setSelectionRange && $(hadFocus).type === "text") $(hadFocus).setSelectionRange(9999, 9999); }
}

// ---------- the footprint chart ----------
function chart(rows, codeOf, selected, onPick, distance) {
  const byTable = new Map();
  for (const r of rows) { if (!byTable.has(r.table)) byTable.set(r.table, []); byTable.get(r.table).push(r); }
  const tables = [...byTable.keys()].sort((a, b) => ((distance?.[a] ?? 99) - (distance?.[b] ?? 99)) || a.localeCompare(b));
  return h("table", { class: "chart" },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Table"), h("th", { scope: "col", class: "num" }, "Rows"), h("th", { scope: "col" }, "Each row, by key"))),
    h("tbody", {}, tables.map((t) => {
      const list = byTable.get(t).sort((a, b) => keyText(a.key).localeCompare(keyText(b.key), undefined, { numeric: true }));
      return h("tr", {},
        h("td", { class: "t" }, t, distance?.[t] != null ? h("small", {}, distance[t] === 0 ? "person table" : `${distance[t]} link${distance[t] > 1 ? "s" : ""} away`) : null),
        h("td", { class: "num" }, list.length),
        h("td", {}, h("div", { class: "cells" }, list.map((r) => {
          const [code, words] = codeOf(r);
          const isSel = selected && selected.table === r.table && keyText(selected.key) === keyText(r.key);
          return h("button", { type: "button", class: `cell s-${code}`, "aria-pressed": String(!!isSel),
            "aria-label": `${t} row ${keyText(r.key)}: ${words}`, onclick: () => onPick(r) }, code, h("i", {}, `#${keyText(r.key)}`));
        }))));
    })));
}

// ---------- person ----------
function subjectFromForm() {
  const f = new FormData($("lookup"));
  const s = {};
  for (const [k, v] of f.entries()) if (String(v).trim()) s[k] = String(v).trim();
  return s;
}

$("lookup").addEventListener("submit", async (e) => {
  e.preventDefault();
  const subject = subjectFromForm();
  if (!Object.keys(subject).length) { put($("person"), errorBox(new Error("Give an email, mobile, PAN, Aadhaar or row id."))); return; }
  state.subject = subject;
  state.personSel = null;
  busy($("find-btn"), true);
  put($("person"), skeleton(8));
  put($("person-panel"));
  try {
    state.found = await api("/api/find", subject);
    renderPerson();
  } catch (err) {
    put($("person"), errorBox(err));
  } finally { busy($("find-btn"), false); }
});

function renderPerson() {
  const f = state.found;
  put($("person-side"),
    h("h3", { class: "section" }, "Identifiers searched"),
    h("p", { class: "small muted" }, "Counted by kind; the values themselves never leave the server."),
    h("div", { class: "lines" }, Object.entries(f.identifier_kinds).map(([k, n]) => h("div", {}, h("span", {}, k.replace("in_mobile", "mobile")), h("span", { class: "mono" }, n)))),
    f.warnings.length ? h("div", { class: "notice" }, f.warnings.map((w) => h("p", {}, w))) : null);
  if (!f.rows.length) {
    put($("person"), h("div", { class: "empty" }, h("h2", {}, "Nobody matches"), h("p", { class: "muted" }, "No row in the person table has these identifiers. Check for a typo, or try another identifier.")));
    return;
  }
  const tables = new Set(f.rows.map((r) => r.table)).size;
  put($("person"),
    h("div", { class: "strip" }, h("h1", {}, "Footprint"), h("div", { class: "facts" }, h("span", {}, `${f.rows.length} rows in ${tables} tables`), h("span", {}, `person table: ${f.principal}`))),
    legend(OWNERSHIP),
    chart(f.rows, (r) => OWNERSHIP[r.status], state.personSel, (r) => { state.personSel = r; renderPerson(); }, f.distance));
  const r = state.personSel;
  put($("person-panel"), r
    ? h("div", { class: "reason" }, h("h2", {}, `${r.table} #${keyText(r.key)}`),
      h("p", { class: "mono small muted" }, OWNERSHIP[r.status][1]),
      h("p", { class: "when" }, "Reached through ", h("span", { class: "mono" }, r.via)),
      r.columns.length ? h("div", { class: "cite" }, h("h3", {}, "Columns holding an identifier"), h("div", { class: "cols" }, r.columns.map((c) => h("code", {}, c)))) : null)
    : h("p", { class: "muted" }, "Select a cell to see how lopa reached that row."));
}

// ---------- plan ----------
$("plan-btn").addEventListener("click", async () => {
  const subject = subjectFromForm();
  if (!Object.keys(subject).length) { put($("person"), errorBox(new Error("Give an email, mobile, PAN, Aadhaar or row id first."))); return; }
  state.subject = subject;
  await preparePlan();
});

async function preparePlan() {
  busy($("plan-btn"), true);
  show("plan");
  put($("plan"), skeleton(10));
  put($("plan-panel"));
  put($("plan-side"));
  try {
    const p = await api("/api/plan", state.subject);
    state.plan = p.empty ? null : p;
    state.planSel = null;
    $("confirm").value = "";
    renderPlan(p);
  } catch (err) {
    put($("plan"), errorBox(err, preparePlan));
  } finally { busy($("plan-btn"), false); show("plan"); }
}

function renderPlan(raw) {
  const p = state.plan;
  if (!p) {
    put($("plan"), h("div", { class: "empty" }, h("h2", {}, raw?.empty ? "Nobody matches" : "No plan yet"),
      h("p", { class: "muted" }, raw?.empty ? "No row matches this person, so there is nothing to erase." : "Look a person up on the Person tab, then choose Prepare plan. Preparing a plan changes nothing.")));
    put($("plan-side"));
    $("runbar").hidden = true;
    return;
  }
  const count = (a) => p.decisions.filter((d) => d.action === a).length;
  const ops = p.summary.rows_by_operation;
  put($("plan"),
    h("div", { class: "strip" }, h("h1", {}, p.done ? "Erased" : "Chart prepared"),
      h("div", { class: "facts" }, h("span", {}, `plan ${p.id.slice(0, 8)}`), h("span", {}, `hash ${p.hash.slice(0, 12)}`), h("span", {}, when(p.created_at)),
        h("span", {}, `${p.decisions.length} rows in ${p.summary.tables} tables`))),
    p.done ? h("div", { class: "notice" }, `Receipt #${p.done.seq} written. ${p.done.residue_outside_kept_rows} copies left outside kept rows.`) : null,
    legend(DECISION),
    chart(p.decisions, (d) => DECISION[d.action], state.planSel, (d) => { state.planSel = d; renderPlan(); }, p.distance),
    h("div", { class: "section" }, h("h2", {}, "What will run"),
      p.operations.length ? h("table", { class: "data" }, h("thead", {}, h("tr", {}, h("th", {}, "Order"), h("th", {}, "Operation"), h("th", {}, "Table"), h("th", {}, "Rows"), h("th", {}, "Columns"))),
        h("tbody", {}, p.operations.map((o, i) => h("tr", {}, h("td", { class: "num" }, i + 1), h("td", {}, o.op), h("td", { class: "tablename" }, o.table),
          h("td", { class: "num" }, o.keys.length), h("td", { class: "mono" }, o.columns.join(", "))))))
        : h("p", { class: "muted" }, "Nothing to change: every row is kept or waits for review.")));
  put($("plan-side"),
    h("h2", {}, "This plan"),
    h("div", { class: "lines" },
      h("div", {}, h("span", {}, "delete"), h("span", { class: "mono" }, count("delete"))),
      h("div", {}, h("span", {}, "scrub"), h("span", { class: "mono" }, count("scrub"))),
      h("div", {}, h("span", {}, "redact"), h("span", { class: "mono" }, count("redact"))),
      h("div", {}, h("span", {}, "kept by law"), h("span", { class: "mono" }, count("retain"))),
      h("div", {}, h("span", {}, "kept for others"), h("span", { class: "mono" }, count("keep_for_other"))),
      h("div", {}, h("span", {}, "needs review"), h("span", { class: "mono" }, count("review")))),
    h("p", { class: "small muted section" }, `Rules ${p.rules.jurisdiction} v${p.rules.version}, read ${p.rules.retrieved}. `,
      p.rules.reviewed_by ? `Reviewed by ${p.rules.reviewed_by}.` : "Not reviewed by a lawyer."),
    p.warnings.length ? h("div", { class: "notice" }, h("h3", {}, "Warnings"), p.warnings.slice(0, 12).map((w) => h("p", { class: "small" }, w))) : null);
  renderReason();
  $("run-sum").textContent = Object.entries(ops).map(([op, n]) => `${n} ${op}`).join(" · ") || "no changes";
  $("runbar").hidden = !!p.done || !$("v-plan").classList.contains("on");
}

function renderReason() {
  const d = state.planSel;
  const p = state.plan;
  if (!d) { put($("plan-panel"), h("p", { class: "muted" }, "Select a cell to see what happens to that row and which rule decides it.")); return; }
  const cites = d.reasons.map((id) => p.citations[id]).filter(Boolean);
  put($("plan-panel"), h("div", { class: "reason" },
    h("h2", {}, `${d.table} #${keyText(d.key)}`),
    h("p", { class: "mono small muted" }, `${d.status}${d.record_class ? ` · ${d.record_class.replace("_", " ")}` : ""}${d.row_date ? ` · dated ${day(d.row_date)}` : ""}`),
    h("p", { class: "when" }, h("span", { class: `code s-${DECISION[d.action][0]}` }, DECISION[d.action][0]), " ", DECISION[d.action][1],
      d.retain_until ? h("span", {}, " until ", h("b", { class: "mono" }, day(d.retain_until))) : null, "."),
    d.next_review ? h("p", { class: "when" }, "On ", h("b", { class: "mono" }, day(d.next_review)), ` ${d.next_scrub.join(", ")} ${d.next_scrub.length > 1 ? "are" : "is"} scrubbed; run lopa again that day.`) : null,
    d.note ? h("p", { class: "when muted" }, d.note) : null,
    d.scrub_columns.length ? h("div", { class: "cite" }, h("h3", {}, "Columns cleared"), h("div", { class: "cols" }, d.scrub_columns.map((c) => h("code", {}, c)))) : null,
    d.redact_columns.length ? h("div", { class: "cite" }, h("h3", {}, "Copies redacted in"), h("div", { class: "cols" }, d.redact_columns.map((c) => h("code", {}, c)))) : null,
    cites.length ? h("div", { class: "cite" }, h("h3", {}, cites.length > 1 ? "Rules that apply" : "Rule that applies"),
      cites.map((c) => [h("p", {}, h("span", { class: "law" }, `${c.law}, ${c.provision}`),
        h("span", { class: `flag${c.verified ? " ok" : ""}` }, c.verified ? "read in source" : "not yet verified")),
      h("p", { class: "small muted" }, c.summary),
      h("p", { class: "small" }, h("a", { href: c.source, target: "_blank", rel: "noopener noreferrer" }, "Source text"))])) : null));
}

$("confirm").addEventListener("input", () => { $("run-btn").disabled = $("confirm").value !== "ERASE"; });
$("run-btn").addEventListener("click", async () => {
  const p = state.plan;
  if (!p || $("confirm").value !== "ERASE") return;
  busy($("run-btn"), true);
  try {
    const receipt = await api("/api/erase", { plan_id: p.id, confirm: "ERASE" });
    p.done = receipt;
    state.overview = null;
    $("confirm").value = "";
    renderPlan();
  } catch (err) {
    const box = err.kind === "stale"
      ? h("div", { class: "error", role: "alert" }, "The data changed since this plan was prepared, so nothing was run. ",
        h("div", {}, h("button", { class: "btn secondary", type: "button", onclick: preparePlan }, "Prepare it again")))
      : err.kind === "verification"
        ? h("div", { class: "error", role: "alert" }, "Rolled back. After running, identifiers were still found outside the rows the law keeps, so every change was undone. Run lopa verify from the terminal to see where.")
        : errorBox(err);
    $("plan").prepend(box);
  } finally { busy($("run-btn"), false); $("run-btn").disabled = $("confirm").value !== "ERASE"; }
});

// ---------- receipts ----------
async function loadReceipts() {
  put($("receipts"), skeleton(6));
  try {
    state.receipts = await api("/api/receipts");
    renderReceipts();
  } catch (err) {
    put($("receipts"), errorBox(err, loadReceipts));
  }
}

function renderReceipts() {
  const r = state.receipts;
  put($("receipts"),
    h("div", { class: "strip" }, h("h1", {}, "Receipts"),
      h("div", { class: "facts" }, h("span", {}, r.path), h("span", {}, `${r.checked} entries`),
        h("span", { class: r.intact ? "" : "bad" }, r.intact ? "chain intact" : `chain broken: ${r.problem}`))),
    r.entries.length ? h("table", { class: "data" },
      h("thead", {}, h("tr", {}, h("th", {}, "No."), h("th", {}, "Written"), h("th", {}, "Plan"), h("th", {}, "Deleted"), h("th", {}, "Scrubbed or redacted"),
        h("th", {}, "Kept until"), h("th", {}, "Next review"), h("th", {}, "Copies left"))),
      h("tbody", {}, r.entries.map((e) => h("tr", {
        class: "pick", tabindex: 0, "aria-selected": String(state.receiptSel?.seq === e.seq),
        onclick: () => { state.receiptSel = e; renderReceipts(); },
        onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); state.receiptSel = e; renderReceipts(); } },
      }, h("td", { class: "num" }, e.seq), h("td", {}, when(e.at)), h("td", { class: "mono" }, String(e.plan_id).slice(0, 8)),
        h("td", { class: "num" }, e.rows?.delete ?? 0), h("td", { class: "num" }, (e.rows?.scrub ?? 0) + (e.rows?.redact ?? 0)),
        h("td", {}, day(e.retained_until)), h("td", {}, day(e.next_review)), h("td", { class: "num" }, e.residue_outside_kept_rows)))))
      : h("div", { class: "empty" }, h("h2", {}, "No erasures yet"), h("p", { class: "muted" }, "Each erasure appends a receipt here, chained to the one before it so no entry can be edited or removed unnoticed.")));
  const e = state.receiptSel;
  put($("receipt-panel"), e
    ? h("div", { class: "reason" }, h("h2", {}, `Receipt #${e.seq}`), h("p", { class: "mono small muted" }, when(e.at)),
      h("div", { class: "lines section" },
        [["plan", e.plan_id], ["plan hash", e.plan_hash], ["database", e.database], ["person (HMAC)", e.subject_hmac], ["previous", e.prev], ["this entry", e.hash], ["forced", e.forced ? "yes" : "no"]]
          .map(([k, v]) => h("div", {}, h("span", {}, k), h("span", { class: "mono" }, String(v ?? "").slice(0, 24))))),
      h("div", { class: "cite" }, h("h3", {}, "Rules applied"), h("div", { class: "cols" }, (e.obligations || []).map((o) => h("code", {}, o)))))
    : h("p", { class: "muted" }, "Select a receipt to see its hashes and the rules it applied."));
}

// ---------- misc ----------
function busy(btn, on) { btn.setAttribute("aria-busy", String(on)); btn.disabled = on; }

window.addEventListener("error", (e) => { const f = $("fatal"); f.hidden = false; f.textContent = `Something broke in this page: ${e.message}. Reload to continue.`; });

if (!token) {
  put($("database"), errorBox({ status: 401 }));
}
renderPlan();
show(VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "database");
