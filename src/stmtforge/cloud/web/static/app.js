"use strict";
// StmtForge web app / PWA. Vanilla JS, no build step, no third-party code.
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const inr = (n) => "₹" + Math.round(n || 0).toLocaleString("en-IN");
const inrShort = (n) => n >= 1e7 ? "₹" + (n / 1e7).toFixed(1) + "Cr" : n >= 1e5 ? "₹" + (n / 1e5).toFixed(1) + "L" : n >= 1e3 ? "₹" + (n / 1e3).toFixed(1) + "k" : inr(n);
const SVGNS = "http://www.w3.org/2000/svg";
let CSRF = null, CONFIG = {}, ME = null, CARDS = null, TXNS = [];

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
function svg(tag, attrs = {}, ...kids) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  kids.forEach((k) => e.append(k)); return e;
}
function toast(msg) {
  $$(".toast").forEach((t) => t.remove());
  const t = el("div", { class: "toast", role: "status" }, msg);
  document.body.append(t); setTimeout(() => t.remove(), 3800);
}
async function api(path, { method = "GET", body } = {}) {
  const headers = { accept: "application/json" };
  if (method !== "GET") { headers["content-type"] = "application/json"; headers["x-csrf-token"] = CSRF || ""; }
  const r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined, credentials: "same-origin" });
  if (r.status === 401) { showSignin(); throw new Error("Please sign in again."); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error(data.error || "Something went wrong. Try again."); e.data = data; e.status = r.status; throw e; }
  return data;
}
const months = () => Number($("#months").value);
const fail = (e) => { toast(e.message); if (e.data?.upgrade) go("account"); };

function showSignin() {
  $("#app").classList.add("hidden"); $("#signin").classList.remove("hidden");
  if (!CONFIG.google) $("#google-btn").classList.add("hidden");
  if (CONFIG.dev_login) $("#dev-login").classList.remove("hidden");
}

// ── navigation ───────────────────────────────────────────────────────────────
const TITLES = { overview: "Overview", import: "Import", cards: "Cards", transactions: "Transactions",
  statements: "Statements", connect: "Connect", account: "Account" };
const USES_PERIOD = new Set(["overview", "cards", "transactions"]);
const loaders = {};
let current = null;
function go(name) {
  if (!Object.hasOwn(loaders, name)) name = "overview";
  current = name;
  $$(".nav button").forEach((b) => b.dataset.tab === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  $$("[data-view]").forEach((v) => {
    const on = v.dataset.view === name;
    v.classList.toggle("hidden", !on);
    if (on) { v.style.animation = "none"; void v.offsetWidth; v.style.animation = ""; }
  });
  $("#title").textContent = TITLES[name];
  document.title = TITLES[name] + " · StmtForge";
  $("#months").parentElement.classList.toggle("hidden", !USES_PERIOD.has(name));
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  scrollTo({ top: 0 });
  loaders[name]().catch(fail);
}
$$(".nav button").forEach((b) => b.addEventListener("click", () => go(b.dataset.tab)));
addEventListener("hashchange", () => go(location.hash.slice(1)));
$("#months").addEventListener("change", () => USES_PERIOD.has(current) && loaders[current]().catch(fail));

// ── charts ───────────────────────────────────────────────────────────────────
function bars(box, rows, max) {
  box.replaceChildren(...rows.map(([label, v], i) => {
    const fill = el("div", { class: "fill" });
    fill.style.width = Math.max(1.5, (v / (max || 1)) * 100) + "%";
    fill.style.animationDelay = i * 40 + "ms";
    return el("div", { class: "bar", title: `${label}: ${inr(v)}` }, el("span", { class: "name" }, label),
      el("div", { class: "track" }, fill), el("span", { class: "amt small" }, inr(v)));
  }));
}
function columns(box, rows) {
  const W = 600, H = 220, pad = 24, n = rows.length || 1;
  const max = Math.max(...rows.map((r) => r[1]), 1);
  const bw = Math.min(56, (W / n) * 0.62), step = W / n;
  const tip = el("div", { class: "tip" });
  const s = svg("svg", { viewBox: `0 0 ${W} ${H + pad}`, preserveAspectRatio: "none", role: "img", "aria-label": "Spend by month" });
  [0.25, 0.5, 0.75, 1].forEach((f) => s.append(svg("line", { class: "grid-l", x1: 0, x2: W, y1: H - H * f, y2: H - H * f })));
  rows.forEach(([label, v], i) => {
    const h = Math.max(2, (v / max) * (H - 12)), x = i * step + (step - bw) / 2;
    const rect = svg("rect", { class: "col grow" + (i === n - 1 ? " last" : ""), x, y: H - h, width: bw, height: h, rx: 6 });
    rect.style.animationDelay = i * 50 + "ms";
    const t = svg("text", { class: "lbl", x: x + bw / 2, y: H + 17, "text-anchor": "middle" });
    const [y, m] = label.split("-");
    t.textContent = new Date(Number(y), Number(m) - 1).toLocaleString("en-IN", { month: "short" });
    const hit = svg("rect", { x: i * step, y: 0, width: step, height: H, fill: "transparent" });
    const g = svg("g", {}, rect, t, hit);
    g.addEventListener("pointerenter", () => {
      tip.textContent = `${t.textContent} ${y}: ${inr(v)}`;
      tip.style.left = ((x + bw / 2) / W) * 100 + "%"; tip.style.top = ((H - h) / (H + pad)) * 100 + "%";
      tip.classList.add("on");
    });
    g.addEventListener("pointerleave", () => tip.classList.remove("on"));
    s.append(g);
  });
  box.replaceChildren(s, tip);
}

// ── overview ─────────────────────────────────────────────────────────────────
function recList(box, recs, limit) {
  box.replaceChildren(...recs.slice(0, limit).map((r) => el("div", { class: "rec" },
    el("span", { class: "rank" }, "#" + r.rank),
    el("div", {}, el("h4", {}, r.card_name),
      el("span", { class: "small muted" }, `Annual fee ${inr(r.annual_fee)}${r.fee_waived ? ", waived on your spend" : ""}`),
      limit > 3 ? el("ul", {}, ...(r.why || []).map((w) => el("li", {}, w)), ...(r.caveats || []).map((c) => el("li", {}, c))) : null),
    el("div", { class: "val" }, el("b", {}, inr(r.net_annual_value)), el("span", { class: "small faint" }, "net a year")))));
}
loaders.overview = async () => {
  let s;
  try { s = await api("/api/summary?months=" + months()); }
  catch (e) {
    if (e.status === 400) { $("#ov-empty").classList.remove("hidden"); $("#ov-body").classList.add("hidden"); return; }
    throw e;
  }
  $("#ov-empty").classList.add("hidden"); $("#ov-body").classList.remove("hidden");
  const kpi = (k, v, d) => el("div", { class: "kpi" }, el("div", { class: "k" }, k), el("div", { class: "v" }, v), d ? el("div", { class: "d" }, d) : null);
  $("#kpis").replaceChildren(kpi("Total spend", inr(s.total_spend)), kpi("Monthly average", inr(s.monthly_average_spend)),
    kpi("Transactions", (s.debit_count || 0).toLocaleString("en-IN")), kpi("Refunds and credits", inr(s.total_credits)));
  const bm = [...(s.by_month || [])].sort((a, b) => a.month.localeCompare(b.month));
  columns($("#chart"), bm.map((m) => [m.month, m.total]));
  $("#ov-range").textContent = bm.length ? `${bm[0].month} to ${bm[bm.length - 1].month}` : "";
  bars($("#cats"), (s.by_category || []).slice(0, 8).map((c) => [c.category, c.total]), s.by_category?.[0]?.total);
  bars($("#merchants"), (s.top_merchants || []).slice(0, 8).map((m) => [m.merchant, m.total]), s.top_merchants?.[0]?.total);
  api("/api/insights?months=" + months()).then((ins) => {
    $("#insights").replaceChildren(...(ins.notes.length
      ? ins.notes.map((n) => el("div", { class: "insight" },
          el("span", { class: "dot " + (n.change_pct > 0 || n.change > 0 ? "up" : "down") }),
          el("span", {}, n.text)))
      : [el("p", { class: "muted small" }, "Import a second month to see what changed.")]));
    $("#rec-total").textContent = ins.recurring.length
      ? inr(ins.recurring_annual_estimate) + " a year" : "";
    $("#recurring").replaceChildren(...ins.recurring.slice(0, 8).map((r) => el("tr", {},
      el("td", {}, r.merchant), el("td", { class: "hide-sm small muted" }, r.category || ""),
      el("td", { class: "num" }, r.months_active), el("td", { class: "num amt" }, inr(r.average)),
      el("td", { class: "num amt" }, inr(r.estimated_annual)))));
    $("#rec-empty").textContent = ins.recurring.length ? ""
      : "Nothing charged in three or more separate months yet.";
  }).catch(() => {});
  const thin = thinDataNote(s);
  api("/api/recommendations", { method: "POST", body: { months: months(), top_n: 3 } })
    .then((r) => { recList($("#ov-recs"), r.recommendations, 3); if (thin) $("#ov-recs").prepend(thin); })
    .catch((e) => $("#ov-recs").replaceChildren(el("p", { class: "muted small" }, e.message)));
};

// ── import: Gmail ────────────────────────────────────────────────────────────
const STATUS_BADGE = { imported: ["good", "Imported"], duplicate: ["", "Already had"],
  locked: ["warn", "Locked"], failed: ["bad", "Failed"], skipped: ["", "Skipped"],
  quota: ["bad", "Limit reached"] };
function logItem(r) {
  const [cls, text] = STATUS_BADGE[r.status] || ["", r.status];
  const detail = r.status === "imported" || r.status === "duplicate"
    ? [r.bank, r.transactions != null ? `${r.transactions} transactions` : null,
       r.spend != null ? inr(r.spend) : null].filter(Boolean).join(" · ")
    : "";
  return el("li", { class: r.status === "skipped" ? "sk" : "" },
    el("span", { class: "badge " + cls }, text),
    el("div", { class: "subj" }, el("div", { class: "desc", title: r.subject || "" }, r.subject || "Statement"),
      el("div", { class: "reason" }, [detail, r.reason].filter(Boolean).join(" — "))),
    el("span", { class: "small faint" }, r.date || ""));
}
function when(ts) { return ts ? new Date(ts * 1000).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "never"; }
loaders.import = async () => {
  const [g, pp] = await Promise.all([api("/api/gmail"), api("/api/pdf-profile")]);
  const show = (id, on) => $(id).classList.toggle("hidden", !on);
  if (!g.available) $("#gm-status").textContent = "Gmail import is not available on this server.";
  else if (g.connected) $("#gm-status").textContent = `Connected to ${g.email}. Last import: ${when(g.last_sync)}.`;
  else $("#gm-status").textContent = "Connect once with read-only access. StmtForge only looks at statement emails from your banks.";
  ["#gm-sync", "#gm-range", "#gm-off"].forEach((id) => show(id, g.connected));
  show("#gm-connect", g.available && !g.connected);
  const seen = g.seen || {}, locked = seen.locked || 0, skipped = seen.skipped || 0;
  show("#gm-recheck", g.connected && (locked + skipped + (seen.failed || 0)) > 0);
  $("#gm-locked").classList.toggle("hidden", !locked);
  if (locked) $("#gm-locked").replaceChildren(el("div", { class: "notice" },
    el("b", {}, `${locked} statement${locked > 1 ? "s" : ""} could not be opened.`),
    el("span", {}, " They are password-protected. Save your hints below, then choose Re-check skipped."),
    el("button", { class: "btn sm", type: "button", onclick: () => runSync(true) }, "Re-check now")));
  $("#pp-badge").textContent = pp.configured ? "Saved" : "Not set";
  $("#pp-badge").className = "badge " + (pp.configured ? "good" : "warn");
  $("#pp-name").placeholder = pp.name || "Madhav P"; $("#pp-dob").placeholder = pp.dob || "DDMMYYYY";
  $("#pp-pan").placeholder = pp.pan || "ABCDE1234F"; $("#pp-l4").placeholder = pp.card_last4?.length ? pp.card_last4.join(", ") : "1234, 5678";
  $("#pp-custom").placeholder = pp.custom_count ? `${pp.custom_count} saved` : "Comma-separated";
};
let syncing = false;
const TALLY = [["imported", "imported", "good"], ["duplicate", "already had", ""],
  ["locked", "need a password", "warn"], ["failed", "failed", "bad"], ["skipped", "not statements", ""]];
async function runSync(recheck = false) {
  if (syncing) return; syncing = true;
  const range = $("#gm-range").value;
  $$("#gm-acts button, #gm-range").forEach((b) => b.disabled = true);
  $("#gm-run").classList.remove("hidden"); $("#gm-log").replaceChildren();
  $("#gm-tally").replaceChildren(); $("#gm-bar").style.width = "0%";
  const total = {}; let scanned = 0, found = null;
  const tally = () => $("#gm-tally").replaceChildren(
    el("span", { class: "badge" }, `${scanned} of ${found ?? "?"} scanned`),
    ...TALLY.filter(([k]) => total[k]).map(([k, label, cls]) => el("span", { class: "badge " + cls }, `${total[k]} ${label}`)));
  try {
    for (let i = 0; i < 60; i++) {
      $("#gm-line").textContent = i ? "Reading statements…" : "Searching your inbox…";
      const r = await api("/api/gmail/sync", { method: "POST",
        body: { months: range ? Number(range) : null, recheck: recheck && i === 0 } });
      if (found === null) found = r.found;
      scanned += Object.values(r.counts).reduce((a, b) => a + b, 0);
      for (const k in r.counts) total[k] = (total[k] || 0) + r.counts[k];
      r.results.forEach((x) => $("#gm-log").prepend(logItem(x)));
      $("#gm-bar").style.width = (found ? Math.min(100, (scanned / found) * 100) : 100) + "%";
      tally();
      if (r.done) break;
    }
    $("#gm-bar").style.width = "100%";
    $("#gm-line").textContent = !found
      ? "No statement emails matched. Try a longer period, or upload a PDF below."
      : !scanned ? "You're up to date. Nothing new since the last import."
      : `Done. ${scanned} new of ${found} statement emails found` +
        (found > scanned ? `; the other ${found - scanned} were handled in an earlier import.` : ".") +
        (total.locked ? " Add your password hints below, then run it again to unlock the locked ones." : "");
    if (total.imported) toast(`Imported ${total.imported} statement${total.imported > 1 ? "s" : ""}`);
  } catch (e) { $("#gm-line").textContent = e.message; fail(e); }
  finally { syncing = false; $$("#gm-acts button, #gm-range").forEach((b) => b.disabled = false); loaders.import().catch(() => {}); }
}
$("#gm-sync").addEventListener("click", () => runSync(false));
$("#gm-recheck").addEventListener("click", () => runSync(true));
$("#gm-off").addEventListener("click", async () => {
  if (!confirm("Disconnect Gmail? StmtForge's access is revoked at Google. Imported statements stay.")) return;
  await api("/api/gmail", { method: "DELETE" }).catch(fail); toast("Gmail disconnected"); loaders.import();
});
const list = (v) => v.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);
$("#pp-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { name: $("#pp-name").value.trim(), dob: $("#pp-dob").value.trim(), pan: $("#pp-pan").value.trim(),
    card_last4: list($("#pp-l4").value), custom: list($("#pp-custom").value) };
  try {
    await api("/api/pdf-profile", { method: "PUT", body });
    ["#pp-name", "#pp-dob", "#pp-pan", "#pp-l4", "#pp-custom"].forEach((s) => $(s).value = "");
    toast("Password hints saved"); await loaders.import(); runSync(true);
  } catch (err) { fail(err); }
});
$("#pp-clear").addEventListener("click", async () => {
  if (!confirm("Remove all saved password hints?")) return;
  await api("/api/pdf-profile", { method: "PUT", body: { clear: true } }).catch(fail); toast("Password hints cleared"); loaders.import();
});

// ── import: manual upload ────────────────────────────────────────────────────
const readB64 = (f) => new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = bad; r.readAsDataURL(f); });
async function upload(files) {
  for (const file of files) {
    const li = el("li", {}, el("span", { class: "badge" }, "Reading"), el("span", { class: "subj" }, file.name), el("span"));
    $("#up-log").prepend(li);
    const set = (cls, text, note) => { li.children[0].className = "badge " + cls; li.children[0].textContent = text; li.children[2].textContent = note || ""; li.children[2].className = "small faint"; };
    const cap = (CONFIG.max_upload_mb || 10) * 1024 * 1024;
    if (file.size > cap) { set("bad", "Too large", `Max ${CONFIG.max_upload_mb || 10} MB here; Gmail import has no such limit`); continue; }
    try {
      const b64 = await readB64(file); set("", "Parsing");
      const res = await api("/api/statements", { method: "POST", body: { pdf_base64: b64, passwords: $("#pw").value, bank: $("#bank").value || null } });
      res.duplicate ? set("", "Already had") : set("good", "Imported", `${res.statement.transaction_count} transactions, ${res.bank_name}`);
    } catch (e) {
      set(/password/i.test(e.message) ? "warn" : "bad", /password/i.test(e.message) ? "Locked" : "Failed", e.message);
      if (e.data?.upgrade) { fail(e); break; }
    }
  }
  $("#pw").value = "";
}
$("#drop").addEventListener("click", () => $("#file").click());
$("#drop").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); } });
$("#file").addEventListener("change", (e) => { upload([...e.target.files]); e.target.value = ""; });
["dragover", "dragenter"].forEach((t) => $("#drop").addEventListener(t, (e) => { e.preventDefault(); $("#drop").classList.add("over"); }));
["dragleave", "drop"].forEach((t) => $("#drop").addEventListener(t, (e) => { e.preventDefault(); $("#drop").classList.remove("over"); }));
$("#drop").addEventListener("drop", (e) => upload([...e.dataTransfer.files].filter((f) => f.type === "application/pdf" || f.name.endsWith(".pdf"))));

// ── cards ────────────────────────────────────────────────────────────────────
const held = new Set();
function thinDataNote(s) {
  if (!s) return null;
  const n = s.debit_count || 0, spend = s.total_spend || 0;
  if (n >= 25 && spend >= 10000) return null;
  return el("p", { class: "badge warn" },
    `Only ${n} transaction${n === 1 ? "" : "s"} (${inr(spend)}) imported, so this ranking is not meaningful yet. Import more statements first.`);
}
async function rank() {
  const fee = $("#rc-fee").value.trim();
  const maxFee = fee ? Number(fee) : null;
  $("#rc-out").replaceChildren(el("p", { class: "muted small" }, "Ranking…"));
  try {
    const [rec, pf] = await Promise.all([
      api("/api/recommendations", { method: "POST", body: { months: months(), top_n: 6, max_annual_fee: maxFee, goal: $("#rc-goal").value || null } }),
      api("/api/portfolio", { method: "POST", body: { months: months(), n_cards: Number($("#rc-n").value), max_annual_fee_per_card: maxFee } })]);
    recList($("#rc-out"), rec.recommendations, 6);
    api("/api/summary?months=" + months()).then((sm) => {
      const note = thinDataNote(sm);
      $("#rc-thin").replaceChildren(...(note ? [note] : []));
    }).catch(() => {});
    $("#rc-note").textContent = rec.disclaimer || "";
    $("#pf-out").replaceChildren(
      el("div", { class: "pf-total" }, el("div", { class: "small muted" }, "Combined net value a year"), el("div", { class: "v amt" }, inr(pf.combined_net_annual_value)),
        el("div", { class: "small faint" }, `${inr(pf.gain_vs_best_single_card)} more than the best single card`)),
      el("div", { class: "best" }, ...pf.cards.map((c) => el("div", { class: "opt" }, el("b", {}, c.card_name), el("span", { class: "small muted" }, c.issuer || "")))),
      el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, el("tr", {}, el("th", {}, "Spend on"), el("th", {}, "Use"))),
        el("tbody", {}, ...Object.entries(pf.use_card_for_category).map(([cat, card]) => el("tr", {}, el("td", {}, cat), el("td", {}, card)))))));
  } catch (e) {
    $("#rc-out").replaceChildren(el("p", { class: "muted" }, e.status === 400 ? "Import a statement first so there is spend to rank against." : e.message));
    $("#pf-out").replaceChildren(); if (e.data?.upgrade) fail(e);
  }
}
loaders.cards = async () => {
  if (!CARDS) CARDS = await api("/api/cards");
  held.clear(); (await api("/api/my-cards")).forEach((c) => held.add(c.card_id));
  $("#my-cards").replaceChildren(...CARDS.map((c) => el("button", { class: "chip", type: "button", "aria-pressed": String(held.has(c.card_id)),
    onclick: (e) => { held.has(c.card_id) ? held.delete(c.card_id) : held.add(c.card_id); e.currentTarget.setAttribute("aria-pressed", String(held.has(c.card_id))); } },
    c.name.replace(/ Credit Card| Bank/g, ""))));
  rank();
};
$("#rc-form").addEventListener("submit", (e) => { e.preventDefault(); rank(); });
$("#save-cards").addEventListener("click", async () => { await api("/api/my-cards", { method: "PUT", body: { card_ids: [...held] } }).catch(fail); toast("Your cards are saved"); });
$("#bc-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = $("#bc-q").value.trim(); if (!q) return;
  const amt = $("#bc-amt").value.trim();
  try {
    const r = await api(`/api/best-card?q=${encodeURIComponent(q)}${amt ? "&amount=" + encodeURIComponent(amt) : ""}`);
    const opt = (label, c) => c ? el("div", { class: "opt" }, el("div", {}, el("div", { class: "small muted" }, label), el("b", {}, c.card_name)),
      el("div", { class: "val" }, el("b", { class: "amt" }, (c.effective_reward_rate * 100).toFixed(1) + "%"),
        c.estimated_reward_inr !== undefined ? el("div", { class: "small faint" }, "about " + inr(c.estimated_reward_inr)) : null)) : null;
    $("#bc-out").replaceChildren(el("span", { class: "small faint" }, "Counted as " + r.category),
      opt("Best of your cards", r.best_of_my_cards) || el("p", { class: "small muted" }, "Mark the cards you hold to compare them."),
      opt("Best card in the market", r.best_in_market));
  } catch (err) { fail(err); }
});

// ── transactions ─────────────────────────────────────────────────────────────
function drawTx() {
  const q = $("#tx-q").value.trim().toLowerCase();
  const rows = q ? TXNS.filter((t) => (t.description + " " + t.category).toLowerCase().includes(q)) : TXNS;
  const shown = rows.slice(0, 600);
  $("#tx-list").replaceChildren(...shown.map((t) => el("tr", {},
    el("td", { class: "num small" }, new Date(t.date).toLocaleDateString("en-IN", { day: "2-digit", month: "short" })),
    el("td", {}, el("div", { class: "desc", title: t.description }, t.description), el("div", { class: "small faint" }, (t.bank || "").toUpperCase())),
    el("td", { class: "hide-sm" }, el("span", { class: "badge" }, t.category)),
    el("td", { class: "num amt" + (t.type === "credit" ? " good" : "") }, (t.type === "credit" ? "+" : "") + inr(t.amount)))));
  const total = rows.filter((t) => t.type === "debit").reduce((a, t) => a + t.amount, 0);
  $("#tx-count").textContent = rows.length ? `${rows.length} transactions, ${inr(total)} spent${rows.length > shown.length ? ". Showing the latest 600." : "."}` : "No transactions match.";
}
loaders.transactions = async () => {
  const cat = $("#tx-cat").value, type = $("#tx-type").value;
  TXNS = await api(`/api/transactions?months=${months()}&limit=2000${cat ? "&category=" + encodeURIComponent(cat) : ""}${type ? "&type=" + type : ""}`);
  if ($("#tx-cat").options.length <= 1) [...new Set(TXNS.map((r) => r.category))].sort().forEach((c) => $("#tx-cat").append(el("option", {}, c)));
  drawTx();
};
let txTimer;
$("#tx-q").addEventListener("input", () => { clearTimeout(txTimer); txTimer = setTimeout(drawTx, 120); });
["#tx-cat", "#tx-type"].forEach((s) => $(s).addEventListener("change", () => loaders.transactions().catch(fail)));

// ── statements ───────────────────────────────────────────────────────────────
loaders.statements = async () => {
  const rows = await api("/api/statements");
  $("#st-empty").classList.toggle("hidden", rows.length > 0);
  $("#st-list").replaceChildren(...rows.map((s) => el("tr", {},
    el("td", {}, el("b", {}, s.bank.toUpperCase())),
    el("td", { class: "small" }, `${s.period_start || "?"} to ${s.period_end || "?"}`),
    el("td", { class: "num hide-sm" }, s.transaction_count), el("td", { class: "num amt" }, inr(s.total_debits)),
    el("td", { class: "hide-sm" }, el("span", { class: "badge" }, s.source === "gmail" ? "Gmail" : s.source === "mcp" ? "Claude" : "Upload")),
    el("td", { class: "num" }, el("button", { class: "btn sm danger", type: "button", onclick: async () => {
      if (!confirm("Delete this statement and its transactions?")) return;
      await api("/api/statements/" + s.id, { method: "DELETE" }).catch(fail); toast("Statement deleted"); loaders.statements();
    } }, "Delete")))));
};

// ── connect ──────────────────────────────────────────────────────────────────
loaders.connect = async () => {
  $("#mcp-url").textContent = CONFIG.mcp_url;
  const toks = await api("/api/tokens");
  $("#tok-list").replaceChildren(...(toks.length ? toks.map((t) => el("tr", {},
    el("td", {}, el("span", { class: "badge" }, t.kind === "refresh" ? "App" : "Token")), el("td", {}, t.label || t.client_id || ""),
    el("td", { class: "small faint hide-sm" }, new Date(t.created_at * 1000).toLocaleDateString("en-IN")),
    el("td", { class: "num" }, el("button", { class: "btn sm danger", type: "button", onclick: async () => {
      await api("/api/tokens/" + t.id, { method: "DELETE" }).catch(fail); toast("Access revoked"); loaders.connect(); } }, "Revoke"))))
    : [el("tr", {}, el("td", { class: "muted" }, "Nothing connected yet."))]));
};
$("#copy-mcp").addEventListener("click", async () => { await navigator.clipboard.writeText(CONFIG.mcp_url); toast("URL copied"); });
$("#tok-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await api("/api/tokens", { method: "POST", body: { label: $("#tok-label").value || "API token" } });
    $("#tok-out").textContent = r.token + "\n\n" + r.note; $("#tok-out").classList.remove("hidden"); $("#tok-label").value = ""; loaders.connect();
  } catch (err) { fail(err); }
});

// ── account ──────────────────────────────────────────────────────────────────
function planBadge(node, plan) {
  node.textContent = plan === "owner" ? "Owner, unlimited" : plan === "pro" ? "Pro" : "Free";
  node.className = "badge" + (plan === "owner" ? " foil" : plan === "pro" ? " good" : "");
}
loaders.account = async () => {
  ME = await api("/api/me"); CSRF = ME.csrf;
  planBadge($("#plan-name"), ME.plan); planBadge($("#plan-badge"), ME.plan);
  const u = ME.usage, unlimited = ME.plan === "owner";
  const meter = (label, x) => {
    const pct = unlimited ? 0 : Math.min(100, (x.used / x.limit) * 100);
    const bar = el("div", { class: "fill" }); bar.style.width = (unlimited ? 100 : Math.max(1.5, pct)) + "%";
    return el("div", { class: "bar" }, el("span", { class: "name" }, label), el("div", { class: "track" }, bar),
      el("span", { class: "small" }, unlimited ? `${x.used} this month` : `${x.used} of ${x.limit}`));
  };
  $("#plan").replaceChildren(el("p", { class: "muted small" }, unlimited ? "Every feature is on with no monthly limits." :
      ME.plan_expires_at ? `Renews by ${new Date(ME.plan_expires_at * 1000).toLocaleDateString("en-IN")}.` : "Usage resets on the 1st of each month."),
    el("div", { class: "bars" }, meter("Statements", u["statement-parse"]), meter("Card analyses", u.analysis)));
  $("#upgrade").classList.toggle("hidden", ME.plan !== "free" || !CONFIG.billing);
};
$("#upgrade").addEventListener("click", async () => { try { const r = await api("/api/billing/subscribe", { method: "POST", body: {} }); location.href = r.checkout_url; } catch (e) { fail(e); } });
$("#logout").addEventListener("click", async () => {
  await fetch("/auth/logout", { method: "POST", headers: { "x-csrf-token": CSRF || "" }, credentials: "same-origin" });
  location.href = "/";
});
$("#delete-acct").addEventListener("click", async () => {
  if (prompt("This permanently deletes your account and all data. Type DELETE to confirm.") !== "DELETE") return;
  await api("/api/me", { method: "DELETE" }).catch(fail); location.href = "/";
});

// ── boot ─────────────────────────────────────────────────────────────────────
(async () => {
  if ("serviceWorker" in navigator) {
    const had = !!navigator.serviceWorker.controller;
    let reloading = false;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (had && !reloading) { reloading = true; location.reload(); }
    });
    navigator.serviceWorker.register("/sw.js").then((r) => r.update()).catch(() => {});
  }
  CONFIG = await api("/api/config").catch(() => ({ banks: [] }));
  CONFIG.banks?.forEach((b) => $("#bank").append(el("option", { value: b.bank }, b.name)));
  if ($("#up-limit")) $("#up-limit").textContent = `Up to ${CONFIG.max_upload_mb || 10} MB each`;
  try { ME = await api("/api/me"); } catch { return; }
  CSRF = ME.csrf;
  $("#who").textContent = ME.user.email;
  planBadge($("#plan-badge"), ME.plan);
  $("#signin").classList.add("hidden"); $("#app").classList.remove("hidden");
  go(location.hash.slice(1) || (ME.statements ? "overview" : "import"));
})();
