"use strict";
// Everything lives in these variables. Nothing is written to cookies or storage.
let INFO = { banks: [], cards: [], max_upload_mb: 10 };
let FILES = [];              // { name, transactions, reconciliation, ... }
const HELD = new Set();

const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const inr = (n) => "₹" + Math.round(n || 0).toLocaleString("en-IN");
const day = (d) => new Date(d).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v);
  }
  e.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return e;
}
async function post(path, body) {
  let r;
  try { r = await fetch(path, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) }); }
  catch { throw new Error(INFO.hosted ? "Could not reach the demo. Check your connection." : "StmtForge has stopped. Start it again with: stmtforge"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "Something went wrong. Try again.");
  return data;
}
const all = () => FILES.flatMap((f) => f.transactions.map((t) => ({ ...t, bank: f.bank_name })));

// ── adding files ─────────────────────────────────────────────────────────────
const base64 = (file) => new Promise((ok, no) => {
  const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = () => no(new Error("Could not read that file.")); r.readAsDataURL(file);
});
const TOTALS = { matched: "Matches the total printed on the statement.",
  unchecked: "No printed total was found to check against, so look over the amounts." };
async function add(files) {
  let added = false;
  for (const file of files) {
    const badge = el("span", { class: "badge" }, "Reading"), note = el("div", { class: "small muted" });
    const row = el("li", {}, badge, el("div", {}, el("b", {}, file.name), note));
    $("#files").prepend(row);
    const show = (cls, text, message, button) => {
      badge.className = "badge " + cls; badge.textContent = text; note.textContent = message;
      if (button) row.append(button);
    };
    if (file.size > INFO.max_upload_mb * 1048576) { show("bad", "Too large", `The limit is ${INFO.max_upload_mb} MB. Use the PDF your bank sent, not a scan.`); continue; }
    try {
      const r = await post("/api/parse", { pdf_base64: await base64(file), password: $("#pw").value, bank: $("#bank").value });
      const print = JSON.stringify(r.transactions);
      if (FILES.some((f) => f.print === print)) { show("", "Already added", "This statement is already counted."); continue; }
      FILES.push({ ...r, name: file.name, print }); added = true;
      const beta = r.beta && r.bank !== "unknown" ? " (beta)" : "";
      show(r.warnings.length ? "warn" : "good", r.warnings.length ? "Check this" : "Done",
        [`${r.transactions.length} transactions, ${r.bank_name}${beta}.`, ...r.warnings, TOTALS[r.reconciliation.status]].filter(Boolean).join(" "));
    } catch (e) {
      const locked = /password/i.test(e.message);
      show(locked ? "warn" : "bad", locked ? "Locked" : "Not read", e.message, locked && el("button", { class: "btn sm", type: "button", onclick: () => {
        if (!$("#pw").value) { $("#pw").focus(); return; }
        row.remove(); add([file]);
      } }, "Try again"));
      if (locked) $("#pw").focus();
    }
  }
  if (added) { await analyse(); $("#results").scrollIntoView({ block: "start" }); }
}
const drop = $("#drop");
drop.addEventListener("click", () => $("#file").click());
$("#file").addEventListener("click", (e) => e.stopPropagation());
drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); } });
$("#file").addEventListener("change", (e) => { const f = [...e.target.files]; e.target.value = ""; add(f); });
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => add([...e.dataTransfer.files]));
$("#sample").addEventListener("click", async (e) => {
  e.target.disabled = true;
  try {
    await add(await Promise.all(["sample-sep", "sample-oct", "sample-nov"].map(async (n) =>
      new File([await (await fetch(`/static/${n}.pdf`)).blob()], n + ".pdf", { type: "application/pdf" }))));
  } finally { e.target.disabled = false; }
});
$("#clear").addEventListener("click", () => { FILES = []; $("#files").replaceChildren(); $("#pw").value = ""; $("#results").classList.add("hidden"); scrollTo({ top: 0 }); });

// ── results ──────────────────────────────────────────────────────────────────
function bars(id, rows) {
  const max = Math.max(...rows.map((r) => r[1]), 1);
  $(id).replaceChildren(...rows.map(([name, v]) => el("div", { class: "bar" }, el("span", { title: name }, name),
    el("progress", { max, value: v, "aria-label": name }), el("span", { class: "num" }, inr(v)))));
}
async function analyse() {
  const fee = $("#fee").value.replace(/[^\d]/g, "");
  let r;
  try {
    r = await post("/api/analyse", { transactions: all().map(({ date, description, amount, type, category }) => ({ date, description, amount, type, category })),
      goal: $("#goal").value, max_fee: fee, n_cards: $("#n").value });
  } catch (e) { $("#ranking").replaceChildren(el("p", { class: "muted" }, e.message)); return; }
  const s = r.summary;
  $("#results").classList.remove("hidden");
  const off = FILES.filter((f) => f.reconciliation.status === "mismatch");
  $("#off").classList.toggle("hidden", !off.length);
  $("#off").textContent = off.length ? `These numbers may be incomplete: ${off.map((f) => f.name).join(", ")} did not match the bank's printed total.` : "";
  $("#kpis").replaceChildren(...[["Spent", inr(s.total_spend)], ["A month", inr(s.monthly_average_spend)],
    ["Purchases", s.debit_count], ["Paid and refunded", inr(s.total_credits)]].map(([k, v]) => el("div", {}, el("span", { class: "small muted" }, k), el("b", {}, String(v)))));
  bars("#cats", s.by_category.map((c) => [c.category, c.total]));
  bars("#merchants", s.top_merchants.slice(0, 8).map((m) => [m.merchant, m.total]));
  bars("#months", s.by_month.map((m) => [new Date(m.month + "-01").toLocaleDateString("en-IN", { month: "short", year: "numeric" }), m.total]));
  $("#notes").replaceChildren(...r.insights.notes.map((n) => el("li", {}, n.text)),
    ...r.insights.recurring.slice(0, 5).map((x) => el("li", {}, `${x.merchant[0].toUpperCase() + x.merchant.slice(1)} repeats: about ${inr(x.average)} each time.`)));
  cards(r, s); table();
}
function cards(r, s) {
  const few = s.debit_count < 25;
  $("#thin").replaceChildren(...(few ? [el("p", { class: "notice small" }, `Only ${s.debit_count} purchases so far. Add more statements for a fairer comparison.`)] : []));
  if (!r.ranking) { $("#ranking").replaceChildren(el("p", { class: "muted" }, r.ranking_note)); $("#combo").replaceChildren(); return; }
  const rules = r.ranking.rules;
  $("#ranking").replaceChildren(
    el("details", {}, el("summary", {}, "What this assumes"), el("ul", {}, ...r.ranking.assumptions.map((a) => el("li", {}, a)),
      el("li", {}, `Card rules were last checked between ${day(rules.oldest_check)} and ${day(rules.newest_check)}.`))),
    ...r.ranking.recommendations.map((c) => el("div", { class: "rec" }, el("h3", {}, c.card_name), el("div", { class: "val" }, inr(c.net_annual_value) + " a year"),
      el("ul", {}, ...c.why.map((w) => el("li", {}, w))),
      c.caveats.length ? el("details", { class: "small" }, el("summary", {}, "Why it could be less"), el("ul", {}, ...c.caveats.map((w) => el("li", {}, w)))) : null,
      el("div", { class: "small muted" }, `Fee ${inr(c.annual_fee)}. Rules checked ${day(c.last_verified)}. `,
        /^https:/.test(c.source_url || "") && el("a", { href: c.source_url, target: "_blank", rel: "noopener noreferrer" }, "Bank's page")))));
  const p = r.combination;
  $("#combo").replaceChildren(el("p", {}, el("b", {}, inr(p.combined_net_annual_value) + " a year"), ` with ${p.cards.map((c) => c.card_name).join(" + ")}.`),
    el("table", {}, el("tbody", {}, ...Object.entries(p.use_card_for_category).map(([cat, card]) => el("tr", {}, el("td", { class: "muted" }, cat), el("td", {}, card))))));
}
$("#rank-form").addEventListener("submit", (e) => { e.preventDefault(); analyse(); });
$("#best-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!$("#merchant").value.trim()) { $("#merchant").focus(); return; }
  try {
    const r = await post("/api/best-card", { merchant: $("#merchant").value, amount: $("#amount").value.replace(/[^\d.]/g, ""), my_cards: [...HELD] });
    const line = (label, c) => c && el("p", {}, el("span", { class: "muted" }, label + ": "), el("b", {}, c.card_name), ` ${(c.effective_reward_rate * 100).toFixed(1)}%`,
      c.estimated_reward_inr !== undefined && `, about ${inr(c.estimated_reward_inr)}`);
    $("#best").replaceChildren(...[el("p", { class: "small muted" }, "Counted as " + r.category), line("Your cards", r.best_of_my_cards), line("Any card", r.best_in_market)].filter(Boolean));
  } catch (err) { $("#best").replaceChildren(el("p", { class: "muted" }, err.message)); }
});

// ── transactions ─────────────────────────────────────────────────────────────
function table() {
  const q = $("#search").value.trim().toLowerCase();
  const rows = all().filter((t) => !q || (t.description + " " + t.category).toLowerCase().includes(q)).sort((a, b) => (b.date || "").localeCompare(a.date || ""));
  $("#rows").replaceChildren(...rows.slice(0, 500).map((t) => el("tr", {}, el("td", { class: "small" }, t.date ? day(t.date) : ""), el("td", {}, t.description),
    el("td", { class: "wide small muted" }, t.category), el("td", { class: "num" + (t.type === "credit" ? " credit" : "") }, (t.type === "credit" ? "+" : "") + inr(t.amount)))));
  $("#count").textContent = `${rows.length} transactions` + (rows.length > 500 ? ", showing the latest 500. The CSV has them all." : ".");
}
$("#search").addEventListener("input", table);
$("#csv").addEventListener("click", () => {
  // A leading =, +, - or @ would run as a formula in a spreadsheet.
  const cell = (v) => { let s = String(v ?? ""); if (/^[=+\-@\t\r]/.test(s)) s = "'" + s; return '"' + s.replace(/"/g, '""') + '"'; };
  const cols = ["date", "description", "amount", "type", "category", "bank"];
  const text = [cols.join(","), ...all().map((t) => cols.map((c) => cell(t[c])).join(","))].join("\r\n");
  const a = el("a", { href: URL.createObjectURL(new Blob(["\ufeff" + text], { type: "text/csv" })), download: "stmtforge.csv" });
  a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});

$$("[role=tab]").forEach((b) => b.addEventListener("click", () => {
  $$("[role=tab]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
  $$("[data-view]").forEach((v) => v.classList.toggle("hidden", v.dataset.view !== b.dataset.tab));
}));

fetch("/api/info").then((r) => r.json()).then((i) => {
  INFO = i;
  $$(".demo-only").forEach((n) => n.classList.toggle("hidden", !i.hosted));
  $("#limit").textContent = `or drop them here. Up to ${i.max_upload_mb} MB each.`;
  $("#bank").append(...i.banks.map((b) => el("option", { value: b.bank }, b.name + (b.beta ? " (beta)" : ""))));
  $("#mine").append(...i.cards.map((c) => el("button", { type: "button", "aria-pressed": "false", onclick: (e) => {
    HELD.has(c.id) ? HELD.delete(c.id) : HELD.add(c.id); e.currentTarget.setAttribute("aria-pressed", String(HELD.has(c.id)));
  } }, c.name.replace(/ Credit Card| Bank/g, ""))));
}).catch(() => {});
