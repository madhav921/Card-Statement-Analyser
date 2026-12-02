"use strict";
// StmtForge web app / PWA. Vanilla JS, no build step, no third-party code.
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const inr = (n) => "₹" + Math.round(n || 0).toLocaleString("en-IN");
let CSRF = null, CONFIG = null, ME = null, CARDS = null;

function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null) e.setAttribute(k, v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined) e.append(k instanceof Node ? k : String(k));
  return e;
}
function toast(msg) {
  const t = el("div", { class: "toast", role: "status" }, msg);
  document.body.append(t); setTimeout(() => t.remove(), 3500);
}
async function api(path, { method = "GET", body } = {}) {
  const headers = { "accept": "application/json" };
  if (method !== "GET") { headers["content-type"] = "application/json"; headers["x-csrf-token"] = CSRF || ""; }
  const r = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined, credentials: "same-origin" });
  if (r.status === 401) { showSignin(); throw new Error("Please sign in"); }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) { const e = new Error(data.error || "Request failed"); e.data = data; e.status = r.status; throw e; }
  return data;
}
function bars(container, rows, total) {
  container.replaceChildren(...rows.map(([label, v]) => {
    const fill = el("div", { class: "fill" }); fill.style.width = Math.max(2, (v / (total || 1)) * 100) + "%";
    return el("div", { class: "bar" }, el("span", {}, label), el("div", { class: "track" }, fill), el("span", { class: "small" }, inr(v)));
  }));
}
function showSignin() {
  $("#app").classList.add("hidden"); $("#signin").classList.remove("hidden");
  if (CONFIG && !CONFIG.google) $("#google-btn").classList.add("hidden");
  if (CONFIG?.dev_login) $("#dev-login").classList.remove("hidden");
}

// ── tabs ─────────────────────────────────────────────────────────────────────
const loaders = {};
function selectTab(name) {
  if (!loaders[name]) name = "overview";
  $$(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $$("[data-panel]").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== name));
  if (location.hash !== "#" + name) history.replaceState(null, "", "#" + name);
  loaders[name]().catch((e) => toast(e.message));
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
window.addEventListener("hashchange", () => selectTab(location.hash.slice(1)));

// ── overview ─────────────────────────────────────────────────────────────────
loaders.overview = async () => {
  let s;
  try { s = await api("/api/summary?months=" + $("#ov-months").value); }
  catch (e) { if (e.status === 400) { $("#ov-empty").classList.remove("hidden"); $("#ov-body").classList.add("hidden"); return; } throw e; }
  $("#ov-empty").classList.add("hidden"); $("#ov-body").classList.remove("hidden");
  const stat = (k, v) => el("div", { class: "card stat" }, el("div", { class: "k" }, k), el("div", { class: "v" }, v));
  $("#ov-stats").replaceChildren(stat("Total spend", inr(s.total_spend)), stat("Monthly average", inr(s.monthly_average_spend)),
    stat("Transactions", s.debit_count), stat("Refunds & credits", inr(s.total_credits)));
  bars($("#ov-cats"), s.by_category.map((c) => [c.category, c.total]), s.by_category[0]?.total);
  const maxM = Math.max(...s.by_month.map((m) => m.total), 1);
  bars($("#ov-months-bars"), s.by_month.map((m) => [m.month, m.total]), maxM);
  bars($("#ov-merchants"), s.top_merchants.slice(0, 6).map((m) => [m.merchant, m.total]), s.top_merchants[0]?.total);
};
$("#ov-months").addEventListener("change", () => loaders.overview().catch((e) => toast(e.message)));

// ── statements ───────────────────────────────────────────────────────────────
loaders.statements = async () => {
  const list = await api("/api/statements");
  $("#st-empty").classList.toggle("hidden", list.length > 0);
  $("#st-list").replaceChildren(...list.map((s) => el("tr", {},
    el("td", {}, s.bank.toUpperCase()), el("td", {}, `${s.period_start || "?"} → ${s.period_end || "?"}`),
    el("td", { class: "num" }, s.transaction_count), el("td", { class: "num" }, inr(s.total_debits)),
    el("td", { class: "num" }, el("button", { class: "btn sm danger", type: "button", onclick: async () => {
      if (!confirm("Delete this statement and its transactions?")) return;
      await api("/api/statements/" + s.id, { method: "DELETE" }); toast("Deleted"); loaders.statements();
    } }, "Delete")))));
};
async function upload(file) {
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) return toast("PDF is over 10 MB");
  const status = $("#up-status"); status.textContent = "Reading " + file.name + "…";
  const b64 = await new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = bad; r.readAsDataURL(file); });
  status.textContent = "Parsing…";
  try {
    const res = await api("/api/statements", { method: "POST", body: { pdf_base64: b64, passwords: $("#pw").value, bank: $("#bank").value || null } });
    status.textContent = res.duplicate ? "Already uploaded." : `Added ${res.statement.transaction_count} transactions from ${res.bank_name}.`;
    $("#pw").value = ""; loaders.statements();
  } catch (e) {
    status.textContent = e.message;
    if (e.data?.upgrade) selectTab("account");
  }
}
$("#drop").addEventListener("click", () => $("#file").click());
$("#drop").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") $("#file").click(); });
$("#file").addEventListener("change", (e) => upload(e.target.files[0]));
["dragover", "dragenter"].forEach((t) => $("#drop").addEventListener(t, (e) => { e.preventDefault(); $("#drop").classList.add("over"); }));
["dragleave", "drop"].forEach((t) => $("#drop").addEventListener(t, (e) => { e.preventDefault(); $("#drop").classList.remove("over"); }));
$("#drop").addEventListener("drop", (e) => upload(e.dataTransfer.files[0]));

// ── cards ────────────────────────────────────────────────────────────────────
const held = new Set();
loaders.cards = async () => {
  if (!CARDS) CARDS = await api("/api/cards");
  (await api("/api/my-cards")).forEach((c) => held.add(c.card_id));
  $("#my-cards").replaceChildren(...CARDS.map((c) => el("button", { class: "chip", type: "button", "aria-pressed": String(held.has(c.card_id)),
    onclick: (e) => { held.has(c.card_id) ? held.delete(c.card_id) : held.add(c.card_id); e.target.setAttribute("aria-pressed", String(held.has(c.card_id))); } },
    c.name.replace(/ Credit Card| Bank/g, ""))));
};
$("#save-cards").addEventListener("click", async () => { await api("/api/my-cards", { method: "PUT", body: { card_ids: [...held] } }); toast("Saved"); });
$("#bc-go").addEventListener("click", async () => {
  const q = $("#bc-q").value.trim(); if (!q) return;
  const amt = $("#bc-amt").value.trim();
  const r = await api(`/api/best-card?q=${encodeURIComponent(q)}${amt ? "&amount=" + encodeURIComponent(amt) : ""}`);
  const line = (label, c) => c ? el("p", {}, el("b", {}, label + ": "), `${c.card_name} · ${(c.effective_reward_rate * 100).toFixed(1)}%`,
    c.estimated_reward_inr !== undefined ? ` (≈${inr(c.estimated_reward_inr)})` : "") : null;
  $("#bc-out").replaceChildren(el("p", { class: "muted small" }, "Category: " + r.category),
    line("Your best card", r.best_of_my_cards) || el("p", { class: "muted small" }, "Mark the cards you hold to compare them."), line("Best in market", r.best_in_market));
});
$("#rc-go").addEventListener("click", async () => {
  const fee = $("#rc-fee").value.trim();
  const opts = { months: 6, max_annual_fee: fee ? Number(fee) : null, goal: $("#rc-goal").value || null };
  try {
    const [rec, pf] = await Promise.all([api("/api/recommendations", { method: "POST", body: { ...opts, top_n: 5 } }),
      api("/api/portfolio", { method: "POST", body: { months: 6, n_cards: Number($("#rc-n").value), max_annual_fee_per_card: opts.max_annual_fee } })]);
    $("#rc-out").replaceChildren(...rec.recommendations.map((r) => el("div", { class: "rec" },
      el("h3", {}, `#${r.rank} ${r.card_name}`), el("div", {}, el("span", { class: "nv" }, inr(r.net_annual_value) + "/yr net"), ` · fee ${inr(r.annual_fee)}${r.fee_waived ? " (waived)" : ""}`),
      el("ul", { class: "small muted" }, ...r.why.map((w) => el("li", {}, w)), ...r.caveats.map((c) => el("li", {}, "⚠ " + c))))),
      el("p", { class: "small muted" }, rec.disclaimer));
    $("#pf-out").replaceChildren(el("p", {}, el("span", { class: "nv" }, inr(pf.combined_net_annual_value) + "/yr"), ` combined (+${inr(pf.gain_vs_best_single_card)} vs one card)`),
      el("ul", {}, ...pf.cards.map((c) => el("li", {}, c.card_name))),
      el("table", {}, el("tbody", {}, ...Object.entries(pf.use_card_for_category).map(([cat, card]) => el("tr", {}, el("td", {}, cat), el("td", {}, card))))));
  } catch (e) { toast(e.message); if (e.data?.upgrade) selectTab("account"); }
});

// ── transactions ─────────────────────────────────────────────────────────────
loaders.transactions = async () => {
  const cat = $("#tx-cat").value;
  const rows = await api(`/api/transactions?months=${$("#tx-months").value}&limit=500${cat ? "&category=" + encodeURIComponent(cat) : ""}`);
  if ($("#tx-cat").options.length <= 1) {
    const cats = [...new Set(rows.map((r) => r.category))].sort();
    cats.forEach((c) => $("#tx-cat").append(el("option", {}, c)));
  }
  $("#tx-list").replaceChildren(...rows.map((t) => el("tr", {}, el("td", {}, t.date), el("td", {}, t.description), el("td", { class: "small" }, t.category),
    el("td", { class: "num" }, (t.type === "credit" ? "+" : "") + inr(t.amount)))));
};
["#tx-cat", "#tx-months"].forEach((s) => $(s).addEventListener("change", () => loaders.transactions().catch((e) => toast(e.message))));

// ── connect ──────────────────────────────────────────────────────────────────
loaders.connect = async () => {
  $("#mcp-url").textContent = CONFIG.mcp_url;
  const toks = await api("/api/tokens");
  $("#tok-list").replaceChildren(...(toks.length ? toks.map((t) => el("tr", {},
    el("td", {}, t.kind === "refresh" ? "Connected app" : "API token"), el("td", {}, t.label || t.client_id || ""),
    el("td", { class: "small muted" }, new Date(t.created_at * 1000).toLocaleDateString()),
    el("td", { class: "num" }, el("button", { class: "btn sm danger", type: "button", onclick: async () => {
      await api("/api/tokens/" + t.id, { method: "DELETE" }); toast("Revoked"); loaders.connect(); } }, "Revoke"))))
    : [el("tr", {}, el("td", { class: "muted" }, "Nothing connected yet."))]));
};
$("#copy-mcp").addEventListener("click", async () => { await navigator.clipboard.writeText(CONFIG.mcp_url); toast("Copied"); });
$("#tok-new").addEventListener("click", async () => {
  const r = await api("/api/tokens", { method: "POST", body: { label: $("#tok-label").value || "API token" } });
  $("#tok-out").textContent = r.token + "\n\n" + r.note; $("#tok-out").classList.remove("hidden"); loaders.connect();
});

// ── account ──────────────────────────────────────────────────────────────────
loaders.account = async () => {
  ME = await api("/api/me");
  const u = ME.usage;
  $("#plan").replaceChildren(el("p", {}, el("span", { class: "tag" }, ME.plan.toUpperCase()), ME.plan_expires_at ? ` · renews by ${new Date(ME.plan_expires_at * 1000).toLocaleDateString()}` : ""),
    el("p", {}, `Statements this month: ${u["statement-parse"].used} / ${u["statement-parse"].limit}`),
    el("p", {}, `Card analyses this month: ${u.analysis.used} / ${u.analysis.limit}`));
  $("#upgrade").classList.toggle("hidden", ME.plan !== "free" || !CONFIG.billing);
};
$("#upgrade").addEventListener("click", async () => { const r = await api("/api/billing/subscribe", { method: "POST", body: {} }); location.href = r.checkout_url; });
$("#logout").addEventListener("click", async () => {
  await fetch("/auth/logout", { method: "POST", headers: { "x-csrf-token": CSRF || "" }, credentials: "same-origin" });
  location.href = "/";
});
$("#delete-acct").addEventListener("click", async () => {
  if (prompt('This permanently deletes your account and all data. Type DELETE to confirm.') !== "DELETE") return;
  await api("/api/me", { method: "DELETE" }); location.href = "/";
});

// ── boot ─────────────────────────────────────────────────────────────────────
(async () => {
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  CONFIG = await api("/api/config").catch(() => ({ banks: [] }));
  CONFIG.banks?.forEach((b) => $("#bank").append(el("option", { value: b.bank }, b.name)));
  try { ME = await api("/api/me"); } catch { return; }
  CSRF = ME.csrf;
  $("#who").textContent = ME.user.email;
  $("#signin").classList.add("hidden"); $("#app").classList.remove("hidden");
  selectTab(location.hash.slice(1) || (ME.statements ? "overview" : "statements"));
})();
