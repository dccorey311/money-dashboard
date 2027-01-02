"use strict";
const $ = (s) => document.querySelector(s);
const page = $("#page"), tip = $("#tip");
const usd = (c, whole) => c == null ? "–" : (c / 100).toLocaleString("en-US", { style: "currency", currency: "USD", ...(whole && { maximumFractionDigits: 0 }) });
const other = (c, currency) => currency === "USD" ? usd(c) : `${(c / 100).toLocaleString("en-US", { minimumFractionDigits: 2 })} ${currency}`;
const signed = (c) => (c > 0 ? "+" : "") + usd(c);
const pct = (x) => x == null ? "–" : `${(x * 100).toFixed(1)}%`;
const day = (d, year) => new Date(d + "T12:00").toLocaleDateString("en-US", { month: "short", day: "numeric", ...(year && { year: "numeric" }) });
const month = (m, long) => new Date(m + "-15T12:00").toLocaleDateString("en-US", { month: long ? "long" : "short", ...(long && { year: "numeric" }) });
const short = (c) => { const v = Math.abs(c / 100), s = c < 0 ? "-" : ""; return v >= 1e6 ? `${s}$${+(v / 1e6).toFixed(2)}M` : v >= 1e4 ? `${s}$${+(v / 1e3).toFixed(1)}K` : `${s}$${v.toLocaleString("en-US")}`; };
const plural = (n, word) => `${n.toLocaleString("en-US")} ${word}${n === 1 ? "" : "s"}`;
let toastTimer, pollTimer, turn = 0, who = null, keep = { range: "1y", group: "all", versus: "all" };

function el(tag, props = {}, ...children) {
  const { data, attrs, ...rest } = props, node = Object.assign(document.createElement(tag), rest);
  Object.assign(node.dataset, data);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) node.setAttribute(k, v);
  node.append(...children.flat(3).filter((c) => c != null && c !== false));
  return node;
}
function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children.flat());
  return node;
}
const block = (title, ...body) => el("section", { className: "block" }, el("h2", { textContent: title }), body);
const button = (text, onclick, className = "") => el("button", { type: "button", textContent: text, onclick, className });
const options = (list, chosen) => list.map((o) => { const [v, t] = Array.isArray(o) ? o : [o, o]; return el("option", { value: v, textContent: t, selected: String(v) === String(chosen) }); });

async function call(method, path, body) {
  let r;
  try {
    r = await fetch(path, { method, headers: body || method !== "GET" ? { "Content-Type": "application/json" } : {}, body: method === "GET" || method === "DELETE" ? undefined : JSON.stringify(body || {}) });
  } catch { throw new Error("Can't reach the app. Check that its container is running."); }
  const data = (r.headers.get("Content-Type") || "").includes("json") ? await r.json() : null;
  if (r.status === 401) { start(); throw new Error("Sign in again to carry on."); }
  if (!r.ok) throw new Error(data?.error || (r.status === 413 ? "That file is too big. Export a shorter date range." : `The app answered with error ${r.status}.`));
  return data;
}
function toast(text, action, run) {
  clearTimeout(toastTimer);
  $("#toast").replaceChildren(el("span", { textContent: text }), ...(action ? [button(action, () => { $("#toast").hidden = true; run(); })] : []));
  $("#toast").hidden = false;
  toastTimer = setTimeout(() => { $("#toast").hidden = true; }, action ? 9000 : 4500);
}
const attempt = (run) => async (e) => {
  e?.preventDefault?.();
  const b = e?.submitter || (e?.currentTarget?.tagName === "BUTTON" ? e.currentTarget : null);
  if (b) b.disabled = true;
  try { await run(e); } catch (err) { toast(err.message); } finally { if (b) b.disabled = false; }
};

// ---- charts
function ticks(low, high, count = 4) {
  const span = high - low || Math.abs(high) || 1, raw = span / count, p = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((s) => s * p >= raw) * p;
  const out = [];
  for (let v = Math.floor(low / step) * step; v < high + step; v += step) out.push(Math.round(v));
  return out;
}
function showTip(x, y, title, lines) {
  tip.replaceChildren(el("b", { textContent: title }), ...lines.map((t) => el("div", { textContent: t })));
  tip.hidden = false;
  tip.style.left = `${Math.max(8, Math.min(x + 14, innerWidth - tip.offsetWidth - 8))}px`;
  tip.style.top = `${Math.max(8, y - tip.offsetHeight - 12)}px`;
}
const hideTip = () => { tip.hidden = true; };
function chart(draw) {
  const box = el("div", { className: "chart" });
  let drawn = 0;
  new ResizeObserver(() => { const w = box.clientWidth - 24; if (w > 0 && w !== drawn) { drawn = w; hideTip(); box.replaceChildren(draw(w)); } }).observe(box);
  return box;
}
const asTable = (heads, rows) => el("details", {}, el("summary", { textContent: "Show as a table" }), el("div", { className: "scroll" },
  el("table", {}, el("thead", {}, el("tr", {}, heads.map((h, i) => el("th", { textContent: h, className: i ? "n" : "" })))), el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { textContent: c, className: i ? "n" : "" }))))))));

function lineChart(points, joined, label, { fmt = usd, axis = short, names, h = 250 } = {}) {
  // names: [first, second] when each point also has an `other` value, drawn in orange.
  return chart((w) => {
    const left = 58, right = 12, top = 12, bottom = 24, t = (d) => Date.parse(d);
    const values = points.map((p) => p.amount), all = names ? values.concat(points.map((p) => p.other)) : values, scale = ticks(Math.min(...all), Math.max(...all), h < 220 ? 3 : 4), low = scale[0], high = scale.at(-1);
    const t0 = t(points[0].day), t1 = t(points.at(-1).day) || t0 + 1;
    const x = (d) => left + (w - left - right) * (t1 === t0 ? 1 : (t(d) - t0) / (t1 - t0)), y = (v) => top + (h - top - bottom) * (1 - (v - low) / (high - low || 1));
    const root = svg("svg", { viewBox: `0 0 ${w} ${h}`, height: h, role: "img", tabindex: 0, "aria-label": `${label}: ${names ? `${names[0]} ` : ""}${fmt(values[0])} on ${day(points[0].day, true)}, ${fmt(values.at(-1))}${names ? `, and ${names[1]} ${fmt(points.at(-1).other)}` : ""} on ${day(points.at(-1).day, true)}. Use the arrow keys to step through.` });
    for (const v of scale) root.append(svg("line", { class: names && v === 0 ? "base" : "grid", x1: left, x2: w - right, y1: y(v), y2: y(v) }), svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, axis(v)));
    const n = Math.max(2, Math.min(6, Math.floor(w / 110))), long = t1 - t0 > 300 * 864e5;
    if (t1 > t0) for (let i = 0; i < n; i++) {
      const d = new Date(t0 + (t1 - t0) * i / (n - 1)).toISOString().slice(0, 10);
      root.append(svg("text", { x: x(d), y: h - 4, "text-anchor": i === 0 ? "start" : i === n - 1 ? "end" : "middle" }, long ? `${month(d.slice(0, 7))} ${d.slice(0, 4)}` : day(d)));
    }
    for (const j of joined) root.append(svg("line", { class: "join", x1: x(j.day), x2: x(j.day), y1: top, y2: h - bottom }));
    const trace = (k) => points.map((p, i) => `${i ? "L" : "M"}${x(p.day).toFixed(1)} ${y(p[k]).toFixed(1)}`).join(""), path = trace("amount");
    if (names) root.append(svg("path", { class: "line second", d: trace("other") }));
    if (low === 0 && !names) root.append(svg("path", { class: "wash", d: `${path}V${h - bottom}H${x(points[0].day)}Z` }));  // a filled area is only honest from zero
    root.append(svg("path", { class: "line", d: path }));
    const cross = svg("line", { class: "cross", y1: top, y2: h - bottom, visibility: "hidden" }), dot = svg("circle", { class: "dot", r: 5, cx: x(points.at(-1).day), cy: y(values.at(-1)) });
    root.append(cross, dot);
    let at = points.length - 1;
    const show = (i) => {
      at = Math.max(0, Math.min(points.length - 1, i));
      const p = points[at], r = root.getBoundingClientRect(), px = x(p.day);
      cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", px); dot.setAttribute("cy", y(p.amount));
      showTip(r.left + px, r.top + y(p.amount), names ? day(p.day, true) : fmt(p.amount), [...(names ? [`${names[0]}: ${fmt(p.amount)}`, `${names[1]}: ${fmt(p.other)}`] : [day(p.day, true)]), ...joined.filter((j) => j.day <= p.day && j.day > (points[at - 1]?.day || "")).map((j) => `${j.name} added`)]);
    };
    const rest = () => { hideTip(); cross.setAttribute("visibility", "hidden"); dot.setAttribute("cx", x(points.at(-1).day)); dot.setAttribute("cy", y(values.at(-1))); };
    root.onpointermove = (e) => { const px = e.clientX - root.getBoundingClientRect().left; show(points.reduce((b, p, i) => Math.abs(x(p.day) - px) < Math.abs(x(points[b].day) - px) ? i : b, 0)); };
    root.onpointerleave = root.onblur = rest;
    root.onkeydown = (e) => { const s = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (s) { e.preventDefault(); show(at + s); } };
    return root;
  });
}
function columns(rows, series, label, pick) {
  // rows: {name, title, values[]}; series: names. Two series at most, always blue then orange.
  return chart((w) => {
    const h = 220, left = 58, right = 6, top = 10, bottom = 24, all = rows.flatMap((r) => r.values), scale = ticks(Math.min(0, ...all), Math.max(1, ...all));
    const low = scale[0], high = scale.at(-1), y = (v) => top + (h - top - bottom) * (1 - (v - low) / (high - low)), slot = (w - left - right) / rows.length;
    const thick = Math.min(24, (slot * 0.7 - 2) / series.length), root = svg("svg", { viewBox: `0 0 ${w} ${h}`, height: h, role: "group", "aria-label": label });
    for (const v of scale) root.append(svg("line", { class: v === 0 ? "base" : "grid", x1: left, x2: w - right, y1: y(v), y2: y(v) }), svg("text", { x: left - 8, y: y(v) + 4, "text-anchor": "end" }, short(v)));
    const every = Math.ceil(38 / slot);
    rows.forEach((r, i) => {
      const x0 = left + slot * i, total = thick * series.length + 2 * (series.length - 1), lines = r.values.map((v, k) => (series.length > 1 ? `${series[k]}: ` : "") + usd(v)).concat(r.notes || []);
      r.values.forEach((v, k) => {
        if (!v) return;
        const x = x0 + (slot - total) / 2 + k * (thick + 2), a = y(0), b = y(v), c = Math.min(4, Math.abs(a - b), thick / 2), s = v > 0 ? 1 : -1;
        root.append(svg("path", { class: `f${k + 1}`, d: `M${x} ${a}V${b + s * c}Q${x} ${b} ${x + c} ${b}H${x + thick - c}Q${x + thick} ${b} ${x + thick} ${b + s * c}V${a}Z` }));
      });
      if (i % every === 0) root.append(svg("text", { x: x0 + slot / 2, y: h - 4, "text-anchor": "middle" }, r.name));
      const hit = svg("rect", { class: "slot", x: x0, y: top, width: slot, height: h - top - bottom, tabindex: 0, role: pick ? "button" : "img", "aria-label": `${r.title}. ${lines.join(". ")}` });
      const show = () => { const b = hit.getBoundingClientRect(); showTip(b.left + b.width / 2, b.top + 30, r.title, lines); };
      hit.onpointerenter = hit.onfocus = show; hit.onpointerleave = hit.onblur = hideTip;
      if (pick) { hit.style.cursor = "pointer"; hit.onclick = () => pick(r); hit.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(r); } }; }
      root.append(hit);
    });
    return root;
  });
}
const flowChart = (flow, pick) => [
  el("div", { className: "legend" }, el("span", {}, el("i", { className: "k1" }), "Money in"), el("span", {}, el("i", { className: "k2" }), "Money out")),
  columns(flow.map((m) => ({ key: m.month, name: month(m.month), title: month(m.month, true), values: [m.in, m.out], notes: [`Left over: ${usd(m.in - m.out)}`, ...(m.partial ? ["Your records start partway through"] : [])] })), ["In", "Out"], "Money in and out by month", pick),
  asTable(["Month", "In", "Out", "Left over"], [...flow].reverse().map((m) => [month(m.month, true), usd(m.in), usd(m.out), usd(m.in - m.out)]))];

// ---- pages
const pages = {
  async overview(q, listed) {
    const [d, { accounts }] = await Promise.all([call("GET", `/api/overview?range=${keep.range}&group=${keep.group}`), listed]);
    if (d.net == null) return [el("section", { className: "block" }, el("p", { className: "empty" }, "Nothing to show yet. ", el("a", { href: "#accounts", textContent: "Connect Fidelity or import a bank file" }), " to begin."))];
    const owed = -d.groups.filter((g) => ["credit", "loan"].includes(g.kind)).reduce((n, g) => n + g.amount, 0);
    return [
      d.left_out.length > 0 && el("div", { className: "notice warn" }, el("p", {}, `Not in these totals: ${d.left_out.map((l) => `${l.name} (${l.why})`).join(", ")}. `, el("a", { href: "#accounts", textContent: "Manage accounts" }))),
      flowBlock(accounts, d),
      el("div", { className: "three" },
        el("div", {}, el("section", { className: "block" }, el("header", {}, el("h2", { textContent: "Net worth" }), groupPick()), el("div", { className: "pad" }, el("p", { className: "mid", textContent: usd(d.net) }), marketMove(accounts),
          owed > 0 && el("p", { className: "small muted", textContent: `${usd(d.net + owed)} in accounts, less ${usd(owed)} owed` })), historyPart(d.history, "overview")),
          d.ira.length > 0 && iraBlock(d.ira)),
        el("div", {}, d.safe && safeBlock(d.safe), spentBlock(d.spent, d.unsorted)),
        el("div", {}, recentBlock(d.recent, "#transactions"), d.goals.length > 0 && goalsShort(d.goals),
          d.bills.length > 0 && block("Expected in the next 30 days", bills(d.bills), el("p", { className: "small muted pad", textContent: "Worked out from past payments, so dates and amounts can differ." }))))];
  },
  async account(q) {
    const id = new URLSearchParams(q).get("id"), d = await call("GET", `/api/accounts/${encodeURIComponent(id)}?range=${keep.range}`), a = d.account, debt = ["credit", "loan"].includes(a.kind) && a.balance < 0;
    title(a.name);
    return [el("div", { className: "two" },
      el("div", {}, el("section", { className: "block" }, el("h2", { textContent: debt ? "Owed" : "Balance" }), el("div", { className: "pad" }, el("p", { className: "mid", textContent: a.balance == null ? "No balance yet" : other(debt ? -a.balance : a.balance, a.currency) }), a.change && moved(a.change),
        el("p", { className: "small muted", textContent: [a.institution, a.mask && `ending ${a.mask}`, a.balance_day && `balance from ${day(a.balance_day, true)}`].filter(Boolean).join(", ") })), historyPart(d.history, "account")),
        d.holdings.length > 0 && block("Holdings", el("ul", { className: "rows" }, d.holdings.map((h) => el("li", { className: "row" }, el("span", {}, h.symbol || h.name, h.symbol && el("small", { textContent: h.name })), el("span", { className: "n" }, h.value == null ? "–" : other(h.value, h.currency), h.value != null && h.cost > 0 && el("small", { className: h.value < h.cost ? "bad" : "good", textContent: `${signed(h.value - h.cost)} since you bought` }))))))),
      el("div", {}, recentBlock(d.recent, `#transactions?account=${a.id}`, a)))];
  },
  async goals(q) {
    const d = await call("GET", "/api/goals");
    return [goalsBlock(d.goals, d.places, new URLSearchParams(q).get("go") === "new")];
  },
  async transactions(q) {
    const params = new URLSearchParams(q), path = (o) => { const p = new URLSearchParams(params); if (o) p.set("offset", o); return `/api/transactions?${p}`; };
    const d = await call("GET", path());
    const set = (k, v) => { v ? params.set(k, v) : params.delete(k); if (k !== "q") params.delete("only"); location.hash = `#transactions${params.size ? "?" + params : ""}`; };
    const body = el("tbody"), row = (r) => {
      const select = el("select", { attrs: { "aria-label": `Category for ${r.description}` } }, options(d.choices, r.category), el("option", { value: "+", textContent: "New category…" }));
      const save = async (category, all) => { const a = await call("PATCH", `/api/transactions/${r.id}`, { category, all }); r.category = category; return a.payee; };
      select.onchange = attempt(async () => {
        let c = select.value;
        if (c === "+") { c = (prompt("Name for the new category") || "").trim(); if (!c) { select.value = r.category; return; } select.prepend(el("option", { value: c, textContent: c })); select.value = c; }
        try { const name = await save(c); toast(`Saved. Do the same for everything from “${name}”?`, "Yes, all of them", attempt(async () => { await save(c, true); await show(true); toast(`Everything from “${name}” is now ${c}.`); })); } catch (e) { select.value = r.category; throw e; }
      });
      return el("tr", {}, el("td", { className: "day", textContent: day(r.day, true) }), el("td", { className: "n show", textContent: other(r.amount, r.currency) }), el("td", { className: "wide" }, r.description, el("small", { textContent: [r.account, r.symbol].filter(Boolean).join(" · ") })), el("td", { className: "wide" }, select));
    };
    body.append(...d.rows.map(row));
    const more = button("Show more", attempt(async () => { const n = await call("GET", path(body.children.length)); body.append(...n.rows.map(row)); more.hidden = body.children.length >= n.total; }));
    more.hidden = d.rows.length >= d.total;
    const search = el("input", { type: "search", placeholder: "Search transactions", value: params.get("q") || "", attrs: { "aria-label": "Search transactions" }, onchange: (e) => set("q", e.target.value.trim()) });
    const picker = (label, k, list) => el("select", { attrs: { "aria-label": label }, onchange: (e) => set(k, e.target.value) }, options([["", label], ...list], params.get(k) || ""));
    return [el("div", { className: "filters" }, search, picker("All categories", "category", d.choices), picker("All accounts", "account", d.accounts.map((a) => [a.id, a.name])),
      el("input", { type: "month", value: params.get("month") || "", attrs: { "aria-label": "Month" }, onchange: (e) => set("month", e.target.value) }), params.size > 0 && button("Clear", () => { location.hash = "#transactions"; }, "plain")),
      el("section", { className: "block" }, el("header", {}, el("h2", { textContent: plural(d.total, "transaction") }), d.total > 0 && el("a", { href: `/api/export?${params}`, textContent: "Download as CSV" })),
        d.total ? el("table", { className: "stack" }, el("thead", {}, el("tr", {}, ["Date", "Amount", "Description", "Category"].map((t, i) => el("th", { textContent: t, className: i === 1 ? "n" : "" })))), body) : el("p", { className: "empty", textContent: params.size ? "Nothing matches. Try fewer filters." : "No transactions yet." }),
        !more.hidden && el("div", { className: "pad" }, more))];
  },
  async spending(q) {
    const chosen = new URLSearchParams(q).get("month"), d = await call("GET", `/api/spending${chosen ? `?month=${encodeURIComponent(chosen)}` : ""}`);
    const go = (m) => { location.hash = `#spending?month=${m}`; }, step = (n) => { const [y, m] = d.month.split("-").map(Number); return new Date(Date.UTC(y, m - 1 + n, 15)).toISOString().slice(0, 7); };
    if (!d.flow.length) return [el("section", { className: "block" }, el("p", { className: "empty" }, "This needs bank or card transactions. ", el("a", { href: "#accounts", textContent: "Import a file" })))];
    const top = Math.max(1, ...d.categories.flatMap((c) => [c.spent, c.budget || 0])), first = d.flow[0].month, used = new Set(d.categories.map((c) => c.category));
    const save = (category) => attempt(async (e) => { await call("PUT", "/api/budgets", { category, amount: e.target.value }); await show(true); });
    const line = (c) => {
      const over = c.budget && c.spent > c.budget, bar = el("span", { className: "bar" }), track = el("span", { className: "track" });
      bar.style.width = `${Math.max(0, c.spent / top) * 100}%`; bar.hidden = c.spent <= 0;
      track.style.width = `${(c.budget || 0) / top * 100}%`; track.hidden = !c.budget;
      const fixed = c.category === "Uncategorized";
      return el("div", { className: "cat" }, el("a", { href: `#transactions?${new URLSearchParams({ category: c.category, month: d.month, only: "spending" })}`, textContent: c.category }),
        el("span", { className: "wide" }, el("span", { className: `meter${over ? " over" : ""}` }, track, bar), c.budget && el("small", { className: over ? "bad" : "muted", textContent: over ? `Over budget by ${usd(c.spent - c.budget)}` : `${usd(c.budget - c.spent)} left` })),
        el("span", { className: "n", textContent: usd(c.spent) }), el("span", { className: "n muted usual", textContent: c.usual == null ? "–" : `${innerWidth < 700 ? "Usually " : ""}${usd(c.usual)}` }),
        el("span", { className: "budget" }, !fixed && el("input", { inputMode: "decimal", placeholder: "No budget", value: c.budget ? (c.budget / 100).toString() : "", attrs: { "aria-label": `Monthly budget for ${c.category}` }, onchange: save(c.category) })));
    };
    const add = el("select", { attrs: { "aria-label": "Add a budget for another category" }, onchange: attempt(async (e) => { const c = e.target.value, a = prompt(`Monthly budget for ${c}`); e.target.value = ""; if (a) { await call("PUT", "/api/budgets", { category: c, amount: a }); await show(true); } }) },
      options([["", "Budget another category…"], ...d.choices.filter((c) => !used.has(c) && !["Transfer", "Uncategorized", "Income", "Interest & dividends"].includes(c))], ""));
    const subs = d.recurring.filter((r) => r.subscription).sort((a, b) => b.yearly - a.yearly), rest = d.recurring.filter((r) => !r.subscription), sum = (l, k) => l.reduce((s, r) => s + r[k], 0);
    return [el("header", { className: "filters" }, el("h2", { textContent: month(d.month, true) }), el("span", { className: "side" }, el("button", { type: "button", textContent: "Earlier", disabled: d.month <= first, onclick: () => go(step(-1)) }), el("button", { type: "button", textContent: "Later", disabled: d.running, onclick: () => go(step(1)) }))),
      el("section", { className: "block" }, el("header", {}, el("h2", { textContent: `${usd(d.total)} spent${d.running ? " so far" : ""}` }), add),
        d.categories.length ? [el("div", { className: "cat top" }, ["Category", "", "Spent", d.usual_months ? `Usual (${d.usual_months}-mo. avg.)` : "Usual", "Monthly budget"].map((t, i) => el("span", { textContent: t, className: i > 1 ? "n" : "" }))), d.categories.map(line)] : el("p", { className: "empty", textContent: "No spending recorded for this month." })),
      el("div", { className: "two" }, el("div", {}, summaryBlock(d.summary, d.month, d.running), el("section", { className: "block" }, el("h2", { textContent: "Month by month" }), flowChart(d.flow, (r) => go(r.key)))),
        el("div", {}, block("Subscriptions", subs.length ? [el("p", { className: "pad" }, el("b", { textContent: `${usd(sum(subs, "yearly"), true)} a year` }), el("span", { className: "muted small", textContent: ` for ${subs.length}, or about ${usd(sum(subs, "monthly"), true)} a month` })), bills(subs, true)]
          : el("p", { className: "empty", textContent: "None found yet. Monthly ones need three payments on record." })),
          rest.length > 0 && block("Other regular payments", el("p", { className: "pad small muted", textContent: `About ${usd(sum(rest, "monthly"), true)} a month, based on the latest of each.` }), bills(rest, true)),
          el("p", { className: "small muted", textContent: "Both lists are found by pattern. Choose Not regular for anything that doesn't belong, and it won't count in safe to spend either." }),
          d.ignored.length > 0 && block("Marked as not regular", el("ul", { className: "rows" }, d.ignored.map((r) => el("li", { className: "row" }, el("span", { textContent: r.name }), button("Put back", attempt(async () => { await call("DELETE", `/api/ignored?payee=${encodeURIComponent(r.payee)}`); await show(true); }), "plain")))))))];
  },
  async investments() {
    const d = await call("GET", `/api/investments?range=${keep.versus}`);
    if (d.total == null && !d.holdings.length) return [el("section", { className: "block" }, el("p", { className: "empty" }, "Your Fidelity holdings show here once SnapTrade is connected. ", el("a", { href: "#accounts", textContent: "Set it up" })))];
    const paid = d.income.reduce((s, m) => s + m.amount, 0), tile = (k, v, c) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v, className: c || "" }));
    const rows = d.holdings.map((h) => {
      const bar = el("span", { className: "bar" }); bar.style.width = `${Math.max(0, h.share || 0) * 100}%`;
      return el("tr", {}, el("td", {}, el("b", { textContent: h.symbol || h.name }), el("small", { textContent: `${h.symbol ? h.name + " · " : ""}${h.accounts.join(", ")}` })),
        el("td", { className: "n", data: { l: "Value" }, textContent: h.currency === "USD" ? usd(h.value) : `Held in ${h.currency}` }),
        el("td", { className: "n", data: { l: "Shares" }, textContent: h.units == null ? "–" : h.units.toLocaleString("en-US", { maximumFractionDigits: 3 }) }),
        el("td", { className: "n", data: { l: "Price" }, textContent: h.price == null ? "–" : (+h.price).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 }) }),
        el("td", { className: "n", data: { l: "Gain" } }, el("span", { className: h.gain > 0 ? "good" : h.gain < 0 ? "bad" : "", textContent: h.gain == null ? "–" : signed(h.gain) }), h.gain != null && el("small", { textContent: `${h.gain_part > 0 ? "+" : ""}${pct(h.gain_part)}` })),
        el("td", { className: "wide share" }, bar, el("small", { textContent: `${pct(h.share)} of the total` })));
    });
    return [el("section", { className: "block" }, el("div", { className: "worth" }, el("div", {}, el("p", { className: "muted", textContent: "Total invested, with cash" }), el("p", { className: "big", textContent: usd(d.total) })),
      el("dl", { className: "tiles" }, tile("Unrealized gain", d.gain == null ? "–" : signed(d.gain), d.gain > 0 ? "good" : d.gain < 0 ? "bad" : ""), tile("Cash", usd(d.cash)), tile("Dividends and interest, 12 months", usd(paid)))),
      el("p", { className: "small muted pad" }, d.gain != null && `The gain covers the ${plural(d.gain_covers, "holding")} with a known purchase price. `, d.other !== 0 && `${usd(d.other)} of the balance isn't broken down by SnapTrade.`)),
      d.versus && versusBlock(d.versus),
      el("section", { className: "block" }, el("h2", { textContent: "Holdings" }), d.holdings.length ? el("div", { className: "scroll" }, el("table", { className: "stack" }, el("thead", {}, el("tr", {}, ["Holding", "Value", "Shares", "Price", "Gain", "Share of total"].map((t, i) => el("th", { textContent: t, className: i && i < 5 ? "n" : "" })))), el("tbody", {}, rows))) : el("p", { className: "empty", textContent: "No holdings reported." })),
      paid !== 0 && el("section", { className: "block" }, el("h2", { textContent: "Dividends and interest by month" }), columns(d.income.map((m) => ({ name: month(m.month), title: month(m.month, true), values: [m.amount] })), ["Paid"], "Dividends and interest by month"), asTable(["Month", "Paid"], [...d.income].reverse().map((m) => [month(m.month, true), usd(m.amount)])))];
  },
  async research(q) {
    const one = new URLSearchParams(q).get("stock"), d = await call("GET", "/api/research");
    const trouble = d.problem && el("div", { className: "notice warn" }, el("p", { textContent: d.problem }));
    if (one) return [trouble, ...stockPage(d, one)];
    const fresh = d.connected && !d.problem ? d.stocks.filter((s) => !s.bot) : [], waiting = [...d.stocks, ...d.watching].some((s) => s.bot?.checking);
    const table = el("table", { className: "stack" }, el("thead", {}, el("tr", {}, ["Stock", "You hold", "Price", "Estimated worth", "What the value bot says"].map((t, i) => el("th", { textContent: t, className: i && i < 4 ? "n" : "" })))),
      el("tbody", {}, d.stocks.map((s) => { const r = s.bot?.result; return el("tr", {}, stockCell(s),
        el("td", { className: "n", data: { l: "You hold" }, textContent: usd(s.value) }), el("td", { className: "n", data: { l: "Price" }, textContent: dollars(r?.price) }), el("td", { className: "n", data: { l: "Worth" }, textContent: worth(r) }),
        el("td", { className: "wide" }, verdict(s, d), r && el("small", { textContent: r.reason }))); })));
    if (waiting) refreshSoon(table);
    return [trouble, !d.connected && connectBot(),
      el("div", { className: "two" }, el("div", {}, d.connected && watchBlock(d), d.stocks.length > 0 && el("section", { className: "block" }, el("header", {}, el("h2", { textContent: "Stocks you hold" }), fresh.length > 0 && checkButton(fresh, fresh.length > 1 ? `Check all ${fresh.length}` : `Check ${fresh[0].symbol}`)), el("div", { className: "scroll" }, table),
        fresh.length > 0 && el("p", { className: "small muted pad", textContent: "Checking a stock adds its ticker to the value bot's watchlist. The value bot has no password, so anyone on your home network can see that list. Your balances aren't shared." }),
        el("p", { className: "small muted pad", textContent: "The estimates come from the value bot's own rules and public filings. They can be wrong, and they aren't advice to buy or sell." })),
        journalBlock(d),
        d.others.length > 0 && block("Not looked up", el("p", { className: "small muted pad", textContent: "Funds, crypto and the like don't file company reports, so there's nothing for the value bot to check." }), el("ul", { className: "rows top" }, d.others.map((o) => el("li", { className: "row" }, el("span", {}, o.symbol || o.name, o.symbol && el("small", { textContent: o.name })), el("span", { className: "n muted", textContent: o.kind })))))),
        (d.stocks.length > 0 || d.watching.length > 0) && el("div", {}, newsBlock()))];
  },
  async accounts(q, listed) {
    const [d, rules] = await Promise.all([listed, call("GET", "/api/rules")]), kinds = Object.entries(d.kinds);
    const owes = (a) => a.balance == null ? "No balance yet" : ["credit", "loan"].includes(a.kind) && a.balance < 0 ? `${usd(-a.balance)} owed` : other(a.balance, a.currency);
    const from = { snaptrade: "SnapTrade", file: "Imported files", manual: "Entered by hand" };
    const line = (a) => {
      const edit = el("form", { className: "edit", hidden: true }), box = el("div", { className: `account${a.hidden ? " off" : ""}` });
      const name = el("input", { value: a.name, maxLength: 60, required: true }), kind = el("select", {}, options(kinds, a.kind)), balance = el("input", { inputMode: "decimal", size: 12, placeholder: a.balance == null ? "0.00" : (Math.abs(a.balance) / 100).toFixed(2) }), hidden = el("input", { type: "checkbox", checked: a.hidden });
      edit.append(el("label", {}, "Name", name), el("label", {}, "Kind", kind), ...(a.source === "snaptrade" ? [] : [el("label", {}, "Balance today", balance)]), el("label", { className: "tick" }, hidden, "Hide and leave out of totals"), el("button", { type: "submit", className: "main", textContent: "Save" }),
        ...(a.source === "snaptrade" ? [] : [button("Delete account", attempt(async () => { if (confirm(`Delete ${a.name} and its ${plural(a.transactions, "transaction")} from this app? This can't be undone.`)) { await call("DELETE", `/api/accounts/${a.id}`); await show(true); } }), "plain")]));
      edit.onsubmit = attempt(async () => { await call("PATCH", `/api/accounts/${a.id}`, { name: name.value, kind: kind.value, hidden: hidden.checked, balance: balance.value }); await show(true); toast("Saved."); });
      const toggle = button("Edit", () => { edit.hidden = !edit.hidden; toggle.setAttribute("aria-expanded", !edit.hidden); });
      toggle.setAttribute("aria-label", `Edit ${a.name}`);
      box.append(el("div", {}, a.name, el("small", { className: "muted small" }, " " + [a.mask && `ending ${a.mask}`, a.institution, d.kinds[a.kind], from[a.source], a.hidden && "hidden"].filter(Boolean).join(" · ")),
        a.transactions > 0 && el("div", { className: "small muted", textContent: `${plural(a.transactions, "transaction")}, ${day(a.first, true)} to ${day(a.last, true)}` }),
        a.gap && el("div", { className: "small warm", textContent: `Transactions between ${day(a.gap.from, true)} and ${day(a.gap.to, true)} don't match the balances. They're off by ${usd(Math.abs(a.gap.amount))}, so a file may be missing.` })),
        el("span", { className: "n", textContent: owes(a) }), toggle, edit);
      return box;
    };
    const add = { name: el("input", { required: true, maxLength: 60, placeholder: "Car, house, student loan" }), kind: el("select", {}, options(kinds, "property")), balance: el("input", { inputMode: "decimal", required: true, placeholder: "12000" }) };
    const pw = { old: el("input", { type: "password", autocomplete: "current-password", required: true }), new: el("input", { type: "password", autocomplete: "new-password", required: true, minLength: 10 }) };
    return [!d.sync.configured && block("Connect Fidelity with SnapTrade", el("div", { className: "pad" }, el("ol", { className: "steps" },
      el("li", {}, "Make a free personal account at ", link("https://dashboard.snaptrade.com/signup"), " and turn on two-factor sign-in."),
      el("li", {}, "In that dashboard, connect Fidelity. Choose read-only if it asks."),
      el("li", {}, "Create a personal API key at ", link("https://dashboard.snaptrade.com/api-key"), "."),
      el("li", {}, "In Portainer, open this stack and add two environment variables: ", el("code", { textContent: "SNAPTRADE_CLIENT_ID" }), " and ", el("code", { textContent: "SNAPTRADE_CONSUMER_KEY" }), "."),
      el("li", {}, "Update the stack. Your accounts appear here within a few minutes.")))),
      el("section", { className: "block" }, el("h2", { textContent: "Your accounts" }), d.accounts.length ? d.accounts.map(line) : el("p", { className: "empty", textContent: "None yet." })),
      Object.assign(block("Import a bank or card file", importer()), { id: "import" }),
      el("div", { className: "two" }, Object.assign(block("Add something by hand", el("form", { className: "lines pad", onsubmit: attempt(async () => { await call("POST", "/api/accounts", { name: add.name.value, kind: add.kind.value, balance: add.balance.value }); await show(true); toast("Added."); }) },
        el("label", {}, "Name", add.name), el("label", {}, "Kind", add.kind), el("label", {}, "What it's worth, or what you owe on it", add.balance), el("div", {}, el("button", { type: "submit", className: "main", textContent: "Add" })))), { id: "add" }),
      el("div", {}, rules.length > 0 && block("Your sorting rules", el("ul", { className: "rows" }, rules.map((r) => el("li", { className: "row" }, el("span", {}, r.payee, el("small", { textContent: r.category })), button("Remove", attempt(async () => { await call("DELETE", `/api/rules?payee=${encodeURIComponent(r.payee)}`); await show(true); }), "plain"))))),
        !who.demo && block("Change password", el("form", { className: "lines pad", onsubmit: attempt(async (e) => { await call("POST", "/api/password", { old: pw.old.value, new: pw.new.value }); e.target?.reset?.(); toast("Password changed. Other devices are signed out."); }) },
          el("label", {}, "Current password", pw.old), el("label", {}, "New password, 10 characters or more", pw.new), el("div", {}, el("button", { type: "submit", textContent: "Change password" }))))))];
  },
};
const link = (url) => el("a", { href: url, target: "_blank", rel: "noreferrer", textContent: url.replace("https://", "") });
const pace = (every) => every === "half month" ? "Twice a month" : `Every ${every}`;
const bills = (list, full) => el("ul", { className: "rows" }, list.map((b) => el("li", { className: "row" }, el("span", {}, b.name, el("small", { textContent: `${pace(b.every)}, next around ${day(b.next)}${b.varies ? ". Amount varies" : ""}` }),
  full && b.changed && el("small", { className: b.amount > b.changed.from ? "warm" : "good", textContent: `${b.amount > b.changed.from ? "Went up" : "Went down"} from ${usd(b.changed.from)} on ${day(b.changed.day, true)}` }),
  full && button("Not regular", attempt(async () => { await call("PUT", "/api/ignored", { payee: b.payee, name: b.name }); await show(true); toast(`${b.name} is off the list.`, "Undo", attempt(async () => { await call("DELETE", `/api/ignored?payee=${encodeURIComponent(b.payee)}`); await show(true); })); }), "plain tight")),
  el("span", { className: "n" }, usd(b.amount), full ? b.every !== "year" && el("small", { textContent: `${usd(b.yearly, true)} a year` }) : !b.varies && b.amount !== b.previous && el("small", { textContent: `was ${usd(b.previous)}` })))));

// ---- Summary pieces
const ranges = [["1m", "1M"], ["3m", "3M"], ["1y", "1Y"], ["5y", "5Y"], ["all", "All"]];
const moved = (c) => el("p", { className: "small" }, el("span", { className: c.amount < 0 ? "bad" : c.amount > 0 ? "good" : "", textContent: `${signed(c.amount)} (${c.amount > 0 ? "+" : ""}${(c.part * 100).toFixed(2)}%)` }), el("span", { className: "muted", textContent: ` since ${day(c.since)}` }));
function marketMove(accounts) {
  const list = accounts.filter((a) => a.change && !a.hidden), amount = list.reduce((n, a) => n + a.change.amount, 0), since = list.map((a) => a.change.since).sort()[0];
  return list.length > 0 && el("p", { className: "small" }, el("span", { className: amount < 0 ? "bad" : amount > 0 ? "good" : "", textContent: signed(amount) }), el("span", { className: "muted", textContent: ` in investments since ${day(since)}` }));
}
const groupPick = () => el("select", { className: "slim", attrs: { "aria-label": "Accounts in the chart" }, onchange: (e) => { keep.group = e.target.value; show(true); } }, options([["all", "Chart everything"], ["spending", "Chart cash and cards"], ["investments", "Chart investments"]], keep.group));
function historyPart(h, where) {
  const picks = el("div", { className: "picks middle", attrs: { role: "group", "aria-label": "Time range" } }, ranges.map(([v, t]) => el("button", { type: "button", textContent: t, attrs: { "aria-pressed": keep.range === v }, onclick: () => { keep.range = v; show(true); } })));
  if (h.points.length < 2) return el("p", { className: "small muted pad", textContent: h.points.length ? "The chart begins once there are two days of balances." : "No balance history yet." });
  return [lineChart(h.points, h.joined, "Balance over time", { h: where === "overview" ? 190 : 250 }), picks,
    el("p", { className: "small muted pad" }, h.change != null && `${h.change < 0 ? "Down" : "Up"} ${usd(Math.abs(h.change))} since ${day(h.since, true)}, counting money you put in or took out.`, h.joined.length > 0 && ` Dashed lines mark accounts being added (${h.joined.map((j) => j.name).join(", ")}), so jumps there aren't gains.`),
    asTable(["Date", "Total"], [...h.points].reverse().map((p) => [day(p.day, true), usd(p.amount)]))];
}
function recentBlock(list, more, one) {
  const note = (r) => [day(r.day), !one && r.account, r.category === "Transfer" ? (one?.kind === "investment" ? "" : "not counted") : r.category === "Uncategorized" ? "" : r.category].filter(Boolean).join(" · ");
  return block("Recent activity", list.length ? el("ul", { className: "rows" }, list.map((r) => el("li", { className: "row" }, el("span", {}, r.description, el("small", { textContent: note(r) })), el("span", { className: "n", textContent: (r.amount > 0 ? "+" : "") + other(r.amount, r.currency) })))) : el("p", { className: "empty", textContent: "No transactions yet." }),
    list.length > 0 && el("p", { className: "pad" }, el("a", { className: "out", href: more, textContent: "All transactions" })));
}
function spentBlock(s, unsorted) {
  if (!s) return block("Spending", el("p", { className: "empty" }, "This needs bank or card transactions. ", el("a", { href: "#accounts?go=import", textContent: "Import a file" })));
  const top = Math.max(...s.categories.map((c) => c.spent));
  return block(`Spending in ${month(s.month, true)}`, el("div", { className: "pad" }, el("p", { className: "mid", textContent: usd(s.total) }), el("p", { className: "small muted", textContent: `${s.running ? "So far this month. " : ""}Paying a card isn't counted again.` })),
    el("ul", { className: "cats" }, s.categories.map((c) => { const bar = el("span", { className: "bar" }); bar.style.width = `${c.spent / top * 100}%`; return el("li", {}, el("a", { href: `#transactions?${new URLSearchParams({ category: c.category, month: s.month, only: "spending" })}`, textContent: c.category }), el("span", {}, bar), el("span", { className: "n", textContent: usd(c.spent) })); })),
    el("p", { className: "pad side" }, el("a", { className: "out", href: `#spending?month=${s.month}`, textContent: s.more ? `${s.more} more and budgets` : "Budgets and details" }), unsorted > 0 && el("a", { className: "small", href: "#transactions?category=Uncategorized", textContent: `${plural(unsorted, "transaction")} to sort` })));
}
const progress = (part, label) => { const bar = el("span", { className: "bar" }); bar.style.width = `${Math.max(0, Math.min(1, part)) * 100}%`; bar.hidden = part <= 0; return el("span", { className: "meter thin", attrs: { role: "img", "aria-label": label } }, el("span", { className: "track full" }), bar); };
const iraBlock = (years) => block("IRA deposits", years.map((y) => el("div", { className: "goal" }, el("div", { className: "goalhead" }, el("b", { textContent: y.year }), el("span", { className: "n", textContent: y.limit ? `${usd(Math.max(0, y.limit - y.amount))} left` : usd(y.amount) })),
  y.limit && progress(y.amount / y.limit, `${Math.floor(y.amount / y.limit * 100)}% of the limit`), y.limit && el("div", { className: "goalhead" }, el("small", { className: "muted", textContent: `${usd(y.amount)} deposited` }), el("small", { className: "muted", textContent: `${usd(y.limit)} limit under 50` })))),
  el("p", { className: "small muted pad", textContent: "Counted by the day you deposited. Fidelity's own page shows which tax year each one is for." }));
const goalsShort = (list) => block("Goals", list.map((g) => { const part = g.saved == null ? 0 : g.saved / g.target; return el("div", { className: "goal" }, el("div", { className: "goalhead" }, el("b", { textContent: g.name }), el("span", { className: "n", textContent: `${usd(g.saved, true)} of ${usd(g.target, true)}` })), progress(part, `${Math.floor(part * 100)}% saved`)); }), el("p", { className: "pad" }, el("a", { className: "out", href: "#goals", textContent: "Edit goals" })));

function flowBlock(accounts, d) {
  const usable = accounts.filter((a) => !a.hidden && a.currency === "USD" && a.balance != null), of = (k) => usable.filter((a) => a.kind === k), sum = (l) => l.reduce((n, a) => n + a.balance, 0);
  const cash = of("bank"), cards = of("credit"), invest = of("investment"), now = d.flow.at(-1)?.in ? d.flow.at(-1) : d.flow.at(-2) || d.flow.at(-1), fresh = now === d.flow.at(-1);
  if (!cash.length || !(cards.length || invest.length)) return null;
  const many = (list, one) => list.length === 1 ? list[0].name : one, to = (a) => `#account?id=${a.id}`;
  const lines = (list, amount) => list.length > 1 && el("ul", {}, list.map((a) => el("li", {}, el("a", { href: to(a), textContent: a.name }), el("span", { className: "n", textContent: amount(a) }))));
  const owe = (n) => n < 0 ? `${usd(-n)} owed` : usd(n), node = (name, amount, note, list, show_) => el("div", { className: "node" }, el("div", {}, el("b", {}, list.length === 1 ? el("a", { href: to(list[0]), textContent: name }) : name), el("span", { className: "n", textContent: amount })), note && el("p", { className: "small muted", textContent: note }), lines(list, show_));
  const wires = svg("svg", { "aria-hidden": "true" }), into = el("div", { className: "node" }, el("div", {}, el("b", { textContent: "Money in" }), now && el("span", { className: "n", textContent: usd(now.in) })), el("p", { className: "small muted", textContent: now ? `${month(now.month, true)}${fresh ? " so far" : ""}` : "Paychecks and deposits" }));
  const hub = el("div", { className: "node hub" }, el("h2", {}, cash.length === 1 ? el("a", { href: to(cash[0]), textContent: cash[0].name }) : "Cash"), el("p", { className: "mid", textContent: usd(sum(cash)) }), lines(cash, (a) => usd(a.balance)));
  const outs = [cards.length && node(many(cards, "Credit cards"), owe(sum(cards)), "Purchases, paid off from your cash.", cards, (a) => owe(a.balance)), invest.length && node(many(invest, "Savings and investments"), usd(sum(invest)), "", invest, (a) => usd(a.balance))].filter(Boolean);
  const box = el("section", { className: "flow", attrs: { "aria-label": "How your money moves" } }, wires, into, hub, el("div", { className: "outs" }, outs));
  new ResizeObserver(() => {
    const o = box.getBoundingClientRect(), at = (n) => { const r = n.getBoundingClientRect(); return { l: r.left - o.left, r: r.right - o.left, y: r.top - o.top + r.height / 2 }; }, h = at(hub), i = at(into);
    const line = (x1, y1, x2, y2) => { const m = (x1 + x2) / 2; return [svg("path", { d: `M${x1} ${y1}C${m} ${y1} ${m} ${y2} ${x2} ${y2}` }), svg("path", { d: `M${x2 - 6} ${y2 - 5}L${x2} ${y2}L${x2 - 6} ${y2 + 5}` })]; };
    wires.replaceChildren(...line(i.r + 5, i.y, h.l - 5, h.y), ...outs.flatMap((n, k) => line(h.r + 5, h.y + (k - (outs.length - 1) / 2) * 36, at(n).l - 5, at(n).y)));
  }).observe(box);
  return box;
}

function sidebar(d, current) {
  const list = d.accounts.filter((a) => !a.hidden), usable = list.filter((a) => a.currency === "USD" && a.balance != null), old = $("#side details");
  const row = (a) => el("a", { className: "acct", href: `#account?id=${a.id}`, attrs: { "aria-current": String(a.id) === current ? "page" : null } }, el("span", { textContent: a.name }), el("span", { className: "n", textContent: a.balance == null ? "No balance" : ["credit", "loan"].includes(a.kind) && a.balance < 0 ? `${usd(-a.balance)} owed` : other(a.balance, a.currency) }),
    el("small", { textContent: a.mask }), a.change && a.change.amount !== 0 && el("small", { className: `n ${a.change.amount < 0 ? "bad" : "good"}`, title: `Since ${day(a.change.since, true)}`, textContent: `${signed(a.change.amount)} (${(a.change.part * 100).toFixed(2)}%)` }));
  const groups = [["Everyday", ["bank", "credit"]], ["Savings and investments", ["investment"]], ["Property and loans", ["property", "loan"]]].map(([name, kinds]) => [name, kinds.flatMap((k) => list.filter((a) => a.kind === k))]).filter(([, l]) => l.length);
  $("#side").replaceChildren(el("details", { open: wide.matches || (old?.open ?? false) }, el("summary", {}, "Accounts", usable.length > 0 && el("span", { className: "n", textContent: usd(usable.reduce((n, a) => n + a.balance, 0)) })),
    el("a", { className: "acct all", href: "#overview", attrs: { "aria-current": current === "all" ? "page" : null } }, el("span", { textContent: "All accounts" }), el("span", { className: "n", textContent: usable.length ? usd(usable.reduce((n, a) => n + a.balance, 0)) : "–" })),
    groups.map(([name, l]) => [el("h3", { textContent: name }), l.map(row)])));
}
const wide = matchMedia("(min-width:1000px)");
wide.onchange = () => { const d = $("#side details"); if (d) d.open = wide.matches; };
const title = (text) => { $("#title").textContent = text; document.title = `${text} · Money`; };
const titles = { overview: "All accounts", transactions: "Transactions", spending: "Spending", investments: "Investments", research: "Research", goals: "Goals", accounts: "Manage accounts", account: "Account" };

function safeBlock(s) {
  const line = (name, amount, note) => el("li", { className: "row" }, el("span", {}, name, note && el("small", { textContent: note })), el("span", { className: "n", textContent: usd(amount) }));
  return block("Safe to spend", el("div", { className: "pad" }, el("p", { className: `mid${s.amount < 0 ? " bad" : ""}`, textContent: usd(s.amount) }),
    el("p", { className: "small muted", textContent: (s.amount < 0 ? "You're short by this much " : s.daily ? `About ${usd(s.daily, true)} a day ` : "") + (s.payday ? `until your next paycheck, expected ${day(s.payday)}.` : `for the next ${s.days} days. No regular paycheck has been found yet.`) })),
    el("ul", { className: "rows top" }, line("Cash", s.cash), s.owed > 0 && line("Owed on cards", -s.owed), s.aside > 0 && line("Set aside for goals", -s.aside),
      line(s.payday ? "Bills due by payday" : "Bills expected", -s.due || 0, s.bills.length ? s.bills.map((b) => b.name).slice(0, 4).join(", ") + (s.bills.length > 4 ? ` and ${s.bills.length - 4} more` : "") : "None found")),
    el("p", { className: "small muted pad" }, "Card purchases your bank hasn't posted yet aren't counted.", s.as_of && ` The oldest balance here is from ${day(s.as_of, true)}.`,
      s.unknown.length > 0 && ` Left out because the amount isn't known: ${s.unknown.join(", ")}.`, s.over.length > 0 && ` Your goals set aside more than ${s.over.join(" and ")} holds.`));
}

function goalsBlock(list, places, fresh) {
  const form = (g, done) => {
    const money = (c) => c ? (c / 100).toString() : "", f = {
      name: el("input", { required: true, maxLength: 60, value: g?.name || "", placeholder: "Emergency fund" }), target: el("input", { required: true, inputMode: "decimal", value: money(g?.target), placeholder: "5000" }),
      place: el("select", {}, options([["", "Not in a listed account"], ...places.map((p) => [p.id, p.name])], g?.account_id || "")), how: el("select", {}, options([["amount", "An amount I enter"], ["whole", "The account's whole balance"]], g?.whole ? "whole" : "amount")),
      saved: el("input", { inputMode: "decimal", value: g?.whole ? "" : money(g?.saved), placeholder: "0" }), monthly: el("input", { inputMode: "decimal", value: money(g?.monthly), placeholder: "Optional" }), by: el("input", { type: "date", value: g?.by || "" }) };
    const savedLabel = el("label", {}, "Saved so far", f.saved), sync = () => { savedLabel.hidden = f.how.value === "whole"; };
    f.how.onchange = sync; sync();
    return el("form", { className: "edit pad", onsubmit: attempt(async () => {
      await call(g ? "PUT" : "POST", g ? `/api/goals/${g.id}` : "/api/goals", { name: f.name.value, target: f.target.value, account_id: f.place.value || null, whole: f.how.value === "whole", saved: f.saved.value, monthly: f.monthly.value, by: f.by.value || null });
      await show(true); toast(g ? "Saved." : "Goal added.");
    }) }, el("label", {}, "Goal", f.name), el("label", {}, "Amount to reach", f.target), el("label", {}, "Where the money is", f.place), el("label", {}, "What counts", f.how), savedLabel, el("label", {}, "Plan to save each month", f.monthly), el("label", {}, "Want it by", f.by),
      el("div", { className: "side" }, el("button", { type: "submit", className: "main", textContent: g ? "Save" : "Add goal" }), button("Cancel", done, "plain"), g && button("Delete goal", attempt(async () => { if (confirm(`Delete the goal “${g.name}”? Your money and accounts aren't touched.`)) { await call("DELETE", `/api/goals/${g.id}`); await show(true); } }), "plain")));
  };
  const line = (g) => {
    const part = g.saved == null ? 0 : Math.max(0, Math.min(1, g.saved / g.target)), bar = el("span", { className: "bar" }), slot = el("div"), done = g.saved != null && g.left === 0;
    bar.style.width = `${part * 100}%`; bar.hidden = part === 0;
    const short_ = g.needed && g.monthly < g.needed;
    const words = g.saved == null ? "The balance isn't known, so progress can't be shown. Edit the goal to choose where the money is." : done ? "Reached" : [
      g.reach ? `At ${usd(g.monthly)} a month, you'd reach it in ${month(g.reach, true)}.` : g.monthly ? "" : "Add a monthly amount to see when you'd reach it.",
      g.late ? `The date you chose, ${day(g.by, true)}, has passed.` : g.needed ? `Reaching it by ${day(g.by, true)} takes ${usd(g.needed)} a month.` : ""].filter(Boolean).join(" ");
    const open = (what) => slot.replaceChildren(what);
    return el("div", { className: "goal" }, el("div", { className: "goalhead" }, el("b", { textContent: g.name }), el("span", { className: "n", textContent: `${usd(g.saved)} of ${usd(g.target, g.target % 100 === 0)}` })),
      el("span", { className: "meter", attrs: { role: "img", "aria-label": `${Math.floor(part * 100)}% saved` } }, el("span", { className: "track full" }), bar),
      el("div", { className: "goalhead" }, el("small", { className: done ? "good" : short_ || g.late ? "warm" : "muted", textContent: words }), el("span", { className: "side" },
        !g.whole && !done && button("Add money", () => {
          const amount = el("input", { inputMode: "decimal", required: true, size: 10, placeholder: "100", attrs: { "aria-label": `Amount to add to ${g.name}` } });
          open(el("form", { className: "edit pad", onsubmit: attempt(async () => {
            const more = Math.round(parseFloat(amount.value.replace(/[$,\s]/g, "")) * 100);
            if (!Number.isFinite(more)) throw new Error("Enter an amount, like 100. Use a minus sign to take some back out.");
            if (g.saved + more < 0) throw new Error("That's more than this goal has saved.");
            await call("PUT", `/api/goals/${g.id}`, { ...g, target: g.target / 100, monthly: g.monthly / 100, saved: (g.saved + more) / 100 }); await show(true); toast("Saved. This only keeps track. It doesn't move money.");
          }) }, el("label", {}, "Amount to add", amount), el("button", { type: "submit", className: "main", textContent: "Add" }), button("Cancel", () => slot.replaceChildren(), "plain")));
          amount.focus();
        }, "plain"), button("Edit", () => open(form(g, () => slot.replaceChildren())), "plain"))), slot);
  };
  const slot = el("div"), add = button("Add a goal", () => { slot.replaceChildren(form(null, () => slot.replaceChildren())); slot.querySelector("input").focus(); });
  if (fresh) slot.append(form(null, () => slot.replaceChildren()));
  return el("section", { className: "block" }, el("header", {}, el("h2", { textContent: "Savings goals" }), add), slot, list.length ? list.map(line) : el("p", { className: "empty", textContent: "None yet. Add one to see your progress and when you'd get there." }));
}

function summaryBlock(s, m, running) {
  const b = s.before, than = b && (b.through ? `the same days in ${month(b.month, true)}` : month(b.month, true));
  const line = (name, now, was, good) => el("li", { className: "row" }, el("span", {}, name, b && el("small", { textContent: now === was ? `Same as ${than}` : `${usd(Math.abs(now - was))} ${now > was ? "more" : "less"} than ${than}`, className: now === was ? "" : (now > was) === good ? "good" : "warm" })), el("span", { className: "n" }, el("b", { textContent: usd(now) })));
  return block(running ? "This month in short" : `${month(m, true)} in short`, el("ul", { className: "rows" }, line("Money in", s.in, b?.in, true), line("Money out", s.out, b?.out, false),
    el("li", { className: "row" }, el("span", {}, s.left < 0 ? "Spent beyond what came in" : "Left over", s.rate != null && s.left >= 0 && el("small", { textContent: `${pct(s.rate)} of money in` })), el("span", { className: `n ${s.left < 0 ? "bad" : ""}` }, el("b", { textContent: usd(Math.abs(s.left)) })))),
    !b && el("p", { className: "pad small muted", textContent: "There's no full month before this one to compare with." }),
    s.changes.length > 0 && [el("h3", { textContent: "Biggest changes" }), el("ul", { className: "rows" }, s.changes.map((c) => el("li", { className: "row" }, el("span", {}, c.category, el("small", { textContent: `${usd(c.before)} before, ${usd(c.now)} now` })), el("span", { className: `n ${c.now > c.before ? "warm" : "good"}`, textContent: signed(c.now - c.before) }))))],
    s.raises.length > 0 && [el("h3", { textContent: "Price changes" }), el("ul", { className: "rows" }, s.raises.map((r) => el("li", { className: "row" }, el("span", { textContent: r.name }), el("span", { className: "n", textContent: `${usd(r.from)} to ${usd(r.amount)}` }))))],
    s.big.length > 0 && [el("h3", { textContent: "Largest one-off purchases" }), el("ul", { className: "rows" }, s.big.map((r) => el("li", { className: "row" }, el("span", {}, r.description, el("small", { textContent: `${day(r.day)} · ${r.category}` })), el("span", { className: "n", textContent: usd(-r.amount) }))))]);
}

function versusBlock(v) {
  const title = el("h2", { textContent: "Compared with the S&P 500" }), names = ["You", "S&P 500"], part = (x) => `${x > 0 ? "+" : ""}${(x * 100).toFixed(2)}%`, hundredths = (x) => part(x / 1e4);
  const picks = el("div", { className: "picks", attrs: { role: "group", "aria-label": "Time range for the comparison" } }, [["3m", "3 months"], ["1y", "1 year"], ["all", "All"]].map(([k, t]) => el("button", { type: "button", textContent: t, attrs: { "aria-pressed": keep.versus === k }, onclick: () => { keep.versus = k; show(true); } })));
  const outside = v.left_out.length > 0 && el("p", { textContent: `Not included, because balances entered by hand don't show deposits: ${v.left_out.join(", ")}.` });
  if (!v.ready) return el("section", { className: "block" }, title, el("div", { className: "pad" }, el("p", { textContent: v.priced ? `This needs at least a week of balances. The first comparison should appear around ${day(v.ready_on, true)}, or a few days later.` : "Waiting for S&P 500 prices. The app checks for them when it updates your accounts." }), outside));
  const gap = v.you - v.index, tile = (k, x) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: part(x) })), few = (Date.parse(v.through) - Date.parse(v.since)) / 864e5 < 60;
  return el("section", { className: "block" }, el("header", {}, title, picks), el("div", { className: "worth" }, el("dl", { className: "tiles" }, tile("Your return", v.you), tile("S&P 500", v.index), el("div", {}, el("dt", { textContent: "Difference" }), el("dd", { textContent: `${gap > 0 ? "+" : ""}${(gap * 100).toFixed(2)} points` })))),
    el("div", { className: "legend" }, el("span", {}, el("i", { className: "k1" }), "You"), el("span", {}, el("i", { className: "k2" }), "S&P 500")),
    lineChart(v.points.map((p) => ({ day: p.day, amount: p.you, other: p.index })), [], "Return compared with the S&P 500", { fmt: hundredths, axis: (x) => `${+(x / 100).toFixed(2)}%`, names }),
    asTable(["Date", ...names], [...v.points].reverse().map((p) => [day(p.day, true), hundredths(p.you), hundredths(p.index)])),
    el("div", { className: "small muted pad" }, el("p", { textContent: `${day(v.since, true)} to ${day(v.through, true)}. Money you added or took out doesn't count as a gain or loss. Your return includes dividends, but the S&P 500 line doesn't, so it's a little lower than an index fund's real return.${few ? " Over a short stretch, a balance that arrives a day late can shift the result." : ""}` }),
      v.skipped > 0 && el("p", { textContent: `${plural(v.skipped, "day")} left out of both lines, because shares moved without a value or the accounts were empty.` }), v.unsure > 0 && el("p", { textContent: `${plural(v.unsure, "transaction")} had a type the app doesn't recognize. If any were deposits or withdrawals, your return here is off.` }), outside));
}

// ---- research
const dollars = (x) => x == null ? "–" : usd(Math.round(x * 100));
const worth = (r) => r?.low == null || r.high == null ? "–" : `${dollars(r.low)} to ${dollars(r.high)}`;
const outside = (href, text) => el("a", { href, target: "_blank", rel: "noopener noreferrer", textContent: text });
const verdict = (s, d) => s.bot?.result ? el("b", { textContent: s.bot.result.verdict }) : el("span", { className: "muted", textContent: s.bot?.checking ? "Checking now…" : s.bot?.error || (d.connected ? "Not checked yet" : "–") });
// A refresh nobody asked for waits while something on the page is half filled in.
const editing = () => [...page.querySelectorAll("input[type=text], textarea")].some((x) => x.value) || [...page.querySelectorAll("form.lines select")].some((x) => x.selectedIndex > 0);
function refreshSoon(node, wait = 6000) {
  setTimeout(() => { if (!node.isConnected) return; if (editing()) refreshSoon(node, wait); else show(true); }, wait);
}
const checkButton = (stocks, text) => button(text, attempt(async () => {
  const r = await call("POST", "/api/research/check", { tickers: stocks.map((s) => s.ticker) }), bad = Object.entries(r.failed);
  await show(true); toast(bad.length ? `${bad[0][0]}: ${bad[0][1]}${bad.length > 1 ? ` ${plural(bad.length - 1, "other stock")} had a problem too.` : ""}` : "The value bot is checking. The first results take a minute or so.");
}));
const connectBot = () => block("Connect the value bot", el("div", { className: "pad" }, el("p", {}, "To see what your value bot says about these stocks, set ", el("code", { textContent: "VALUEBOT_URL" }), " to its address in this app's Portainer stack, like ", el("code", { textContent: "http://192.168.1.10:8090" }), ", then update the stack.")));

function newsBlock(stock) {
  const body = el("div", {}, el("p", { className: "empty muted", textContent: "Loading headlines…" }));
  call("GET", `/api/research/news${stock ? `?ticker=${stock.ticker}` : ""}`).then((d) => {
    const when = (at) => new Date(at * 1000).toLocaleDateString("en-US", { month: "short", day: "numeric" }), gone = d.missing.map((m) => outside(`https://seekingalpha.com/symbol/${encodeURIComponent(m.replace(/[-/]/g, "."))}`, m));
    body.replaceChildren(d.items.length ? el("ul", { className: "rows" }, d.items.slice(0, stock ? 20 : 12).map((i) => el("li", { className: "row" }, el("span", {}, outside(i.link, i.title), el("small", { textContent: [!stock && i.symbols.join(", "), i.author, when(i.at)].filter(Boolean).join(" · ") }))))) : el("p", { className: "empty", textContent: gone.length ? "Headlines couldn't be loaded." : "No recent headlines." }),
      ...(gone.length ? [el("p", { className: "small muted pad" }, "Not loaded right now. Open on Seeking Alpha: ", gone.flatMap((a, n) => n ? [", ", a] : [a]))] : []),
      el("p", { className: "small muted pad", textContent: `From Seeking Alpha's public feeds, refreshed at most once an hour. Seeking Alpha can see which tickers are asked for.${d.skipped ? ` Your ${plural(d.skipped, "smallest stock")} ${d.skipped === 1 ? "isn't" : "aren't"} included.` : ""}` }));
  }).catch((e) => body.replaceChildren(el("p", { className: "empty", textContent: e.message })));
  return block("Headlines", body);
}

function briefBlock(stock) {
  const body = el("div"), path = `/api/research/brief/${stock.ticker}`;
  const draw = (b) => {
    const ask = (text) => button(text, attempt(async () => draw(await call("POST", path))), b.brief ? "plain" : "main"), used = `${dollars(b.spent)} of this month's ${dollars(b.cap)} limit is used.`, topics = b.brief ? [...new Set(b.brief.points.map((p) => p.topic))] : [];
    body.replaceChildren(...[
      b.error && el("div", { className: "pad" }, el("p", { className: "warm", textContent: b.error })),
      b.writing && el("p", { className: "empty", textContent: "Claude is reading the annual reports. This can take a few minutes. You can leave this page." }),
      topics.map((t) => [el("h3", { textContent: t[0].toUpperCase() + t.slice(1) }), el("ul", { className: "rows" }, b.brief.points.filter((p) => p.topic === t).map((p) => el("li", { className: "row" }, el("span", {}, p.point, el("small", { textContent: `“${p.quote}” ${p.section}, ${p.report} report` })))))]),
      b.brief && !topics.length && el("p", { className: "empty", textContent: "Nothing in the brief could be matched to the reports, so it was left out." }),
      b.brief && el("p", { className: "small muted pad", textContent: `Written by Claude (${b.brief.model}) from the annual report filed ${day(b.brief.filed, true)}. Every quote was found in the filing, but the points are Claude's reading of it.${b.brief.dropped ? ` ${plural(b.brief.dropped, "point")} dropped because the quote couldn't be found.` : ""}` }),
      !b.brief && !b.writing && b.ready && el("p", { className: "pad", textContent: `Claude can read the last two annual reports and list the strengths, risks and changes, each with a quote. It usually costs $0.50 to $2, billed to your Claude key. ${used}` }),
      !b.brief && !b.ready && el("p", { className: "empty" }, "Claude isn't set up yet. Add ", el("code", { textContent: "ANTHROPIC_API_KEY" }), " to the value bot's Portainer stack."),
      b.ready && !b.writing && el("div", { className: "pad" }, ask(b.brief ? "Check for a newer annual report" : "Write a brief"))].flat(3).filter(Boolean));
    if (b.writing) setTimeout(async () => { if (body.isConnected) { try { draw(await call("GET", path)); } catch (e) { fail(e); } } }, 5000);
  };
  const fail = (e) => body.replaceChildren(el("p", { className: "empty", textContent: e.message }));
  body.append(el("p", { className: "empty muted", textContent: "Loading…" }));
  call("GET", path).then(draw).catch(fail);
  return block("Brief from the annual reports", body);
}

const stockCell = (s) => el("td", { className: "wide who" }, el("a", { href: `#research?stock=${s.ticker}` }, el("b", { textContent: s.symbol })), el("small", { textContent: s.name }));

function watchBlock(d) {
  const input = el("input", { type: "text", maxLength: 8, placeholder: "Any ticker, like AAPL", required: true, attrs: { "aria-label": "Ticker" } });
  const form = el("form", { className: "filters pad" }, input, el("button", { type: "submit", className: "main", textContent: "Add to watchlist" }));
  form.onsubmit = attempt(async () => {
    await call("POST", "/api/research/watch", { ticker: input.value });
    input.value = "";
    await show(true); toast("Added. The value bot takes a minute or so to check it.");
  });
  const remove = (s) => button("Remove", attempt(async () => { await call("DELETE", `/api/research/watch/${s.ticker}`); await show(true); }), "plain");
  return block("Watchlist", form, d.watching.length ? el("div", { className: "scroll" }, el("table", { className: "stack" },
    el("thead", {}, el("tr", {}, ["Stock", "Price", "Estimated worth", "What the value bot says", ""].map((t, i) => el("th", { textContent: t, className: i === 1 || i === 2 ? "n" : "" })))),
    el("tbody", {}, d.watching.map((s) => { const r = s.bot.result; return el("tr", {}, stockCell(s), el("td", { className: "n", data: { l: "Price" }, textContent: dollars(r?.price) }), el("td", { className: "n", data: { l: "Worth" }, textContent: worth(r) }),
      el("td", { className: "wide" }, verdict(s, d), r && el("small", { textContent: r.reason })), el("td", { className: "wide" }, remove(s))); }))))
    : el("p", { className: "empty", textContent: "Research a stock before you buy it. Add its ticker above." }),
    el("p", { className: "small muted pad", textContent: "This is the value bot's watchlist. It has no password, so anyone on your home network can see it. Seeking Alpha is asked for headlines about these tickers." }));
}

function journalBlock(d, ticker) {
  const rows = d.journal.filter((j) => !ticker || j.ticker === ticker), change = (x) => x == null ? "–" : `${x > 0 ? "+" : ""}${pct(x)}`;
  if (!rows.length) return ticker ? null : block("Decision journal", el("p", { className: "empty", textContent: "Open a stock to write down why you would or wouldn't buy it. Its price is tracked from that day." }));
  return block("Decision journal", el("ul", { className: "rows" }, rows.map((j) => el("li", { className: "row" },
    el("span", {}, el("b", { textContent: `${j.call} ${j.ticker.replace("-", ".")}` }), " ", el("span", { className: "muted", textContent: `${day(j.day, true)} at ${dollars(j.price)}` }),
      el("small", { textContent: `Why: ${j.why}` }), el("small", { textContent: `Would change my mind: ${j.change_mind}` }),
      button("Delete", attempt(async () => { if (confirm("Delete this journal entry? This can't be undone.")) { await call("DELETE", `/api/research/journal/${j.id}`); await show(true); } }), "plain tight")),
    el("span", { className: "n" }, el("b", { className: j.move == null || j.move === 0 ? "" : j.move > 0 ? "good" : "bad", textContent: change(j.move) }), el("small", { textContent: `S&P 500 ${change(j.market)}` }))))),
    el("p", { className: "small muted pad", textContent: "A few months of price moves says little. Reread your reasons and ask whether they still hold. Removing a stock from your watchlist pauses its price here until you add it again. A stock split would throw these figures off." }));
}

// Each question is graded by the value bot's own growth test: 2 points is a good sign, 1 is okay, 0 is a caution.
const QUESTIONS = [
  ["Sales growth", "Is it growing?", "How much more it sold than the year before. Growth investors want this climbing."],
  ["Steady growth", "Has it kept growing?", "Average yearly sales growth over three years. One good year can be luck."],
  ["Profit margin", "Does it make money?", "The share of each sale left as profit. A fast grower can lose money for a while, but that is riskier."],
  ["Cash left over", "Is cash left over?", "Money left after running and growing the business. It pays for bad years without borrowing."],
  ["Few new shares", "Is your slice shrinking?", "New shares split the company into more pieces, so each one you own is worth less of it."],
];

function beforeBlock(s) {
  const r = s.bot?.result, g = s.bot?.growth, tile = (k, v) => el("div", {}, el("dt", { textContent: k }), el("dd", { textContent: v }));
  if (!r && !g) return null;
  const grade = (points) => points == null ? ["Not known", "muted"] : [["Caution", "warm"], ["Okay", "muted"], ["Good sign", "good"]][points];
  const ask = (points, question, answer, meaning, caution) => { const [word, tone] = caution ? ["Check first", "warm"] : grade(points); return el("li", { className: "q" }, el("b", { className: `small ${tone}`, textContent: word }),
    el("div", {}, el("p", {}, el("b", { textContent: question }), ` ${answer}`), caution && el("p", { className: "warm", textContent: caution }), el("details", {}, el("summary", { textContent: "What does this mean?" }), meaning))); };
  const priced = r?.price != null && r.low != null && r.high != null;
  return block("Before you buy",
    el("dl", { className: "tiles pad" }, tile("Price", dollars(r?.price)), tile("Estimated worth", worth(r)), tile("Sales growth", pct(g?.growth_1y)), tile("Profit margin", pct(g?.margin)),
      tile("Cash left over", pct(g?.cash_margin)), tile("Share count change", pct(g?.share_growth)), tile("Quality checks passed", r?.quality == null ? "–" : pct(r.quality)), tile("Confidence", r?.confidence || "–")),
    el("ul", { className: "rows top" },
      g && QUESTIONS.map(([name, question, meaning]) => ask(g.tests[name]?.points, question, g.tests[name]?.text || "No figure.", meaning, name === "Sales growth" && g.caution)),
      ask(r?.quality == null ? null : r.quality_passed ? 2 : 0, "Is it a solid business?", r?.quality == null ? "No figure." : `It passes ${pct(r.quality)} of the value bot's quality checks.`,
        "The checks look at what it earns on the money put into it, margins, cash, debt, share count and how steady these are."),
      ask(!priced ? null : r.price < r.low ? 2 : r.price <= r.high ? 1 : 0, "Is the price fair?", priced ? `It costs ${dollars(r.price)}. The estimate of its worth is ${worth(r)}.` : "The value bot has no estimate of its worth.",
        "A good company bought at too high a price can still lose you money. The estimate is rough and strict.")),
    !g && el("p", { className: "small muted pad", textContent: "The value bot has no growth figures for this company. It has them for Nasdaq and NYSE companies that report sales in a usable way." }),
    el("p", { className: "small muted pad", textContent: "Graded by the value bot's rules, which haven't been tested against past results. Not advice to buy or sell." }));
}

function decideBlock(s) {
  const pick = el("select", {}, options([["would_buy", "Would buy"], ["bought", "Bought"], ["skipped", "Skipped"]]));
  const why = el("textarea", { maxLength: 1000, required: true }), change = el("textarea", { maxLength: 1000, required: true });
  const form = el("form", { className: "lines pad" }, el("label", {}, "Your call", pick), el("label", {}, "Why?", why), el("label", {}, "What would change your mind?", change),
    el("button", { type: "submit", className: "main", textContent: "Save to journal" }));
  form.onsubmit = attempt(async () => {
    await call("POST", "/api/research/journal", { ticker: s.ticker, call: pick.value, why: why.value, change: change.value });
    why.value = change.value = "";
    await show(true); toast("Saved to your journal.");
  });
  return block("Write it down", form);
}

function stockPage(d, ticker) {
  const s = [...d.stocks, ...d.watching].find((x) => x.ticker === ticker), back = el("p", { className: "back" }, el("a", { href: "#research", textContent: "← All research" }));
  if (!s) { title("Research"); return [back, el("section", { className: "block" }, el("p", { className: "empty", textContent: `Add ${ticker} to your watchlist to look it up.` }))]; }
  title(s.name || s.symbol);
  const r = s.bot?.result, box = block("What the value bot says", el("div", { className: "pad" }, el("p", { className: "mid" }, verdict(s, d)), r && el("p", { textContent: r.reason })),
    r && s.bot.error && el("p", { className: "small warm pad", textContent: s.bot.error }),
    !s.bot && d.connected && !d.problem && el("div", { className: "pad" }, checkButton([s], `Check ${s.symbol}`)),
    el("p", { className: "small muted pad" }, r?.price_date && `Price from ${day(r.price_date, true)}. `, "An estimate from public filings, not advice. ", r && d.bot_url && !who.demo && outside(`${d.bot_url}/company/${s.ticker}`, "Full report")));
  if (s.bot?.checking) refreshSoon(box);
  return [back, el("div", { className: "two" }, el("div", {}, d.connected ? box : connectBot(), beforeBlock(s), decideBlock(s), journalBlock(d, s.ticker), s.bot && briefBlock(s)),
    el("div", {}, "value" in s && block("You hold", el("div", { className: "pad" }, el("p", { className: "mid", textContent: usd(s.value) }), s.share != null && el("p", { className: "small muted", textContent: `${pct(s.share)} of your investments` }))), newsBlock(s)))];
}

function importer() {
  const area = el("div"), file = el("input", { type: "file", accept: ".qfx,.ofx,.csv,.txt", attrs: { "aria-label": "Choose a file" } });
  let text = "", columns = null, flip = false;
  const read = attempt(async () => {
    const d = await call("POST", "/api/import/read", { text, columns, flip }), targets = [];
    const cards = d.parts.map((p) => {
      const csv = !!p.header, mapping = csv && (p.needs_columns || columns);
      const where = el("select", {}, options([...d.accounts.map((a) => [a.id, a.name]), ["new", "A new account"], ["skip", "Don't import this"]], p.account || (d.accounts.length && csv ? d.accounts[0].id : "new")));
      const name = el("input", { maxLength: 60, value: [p.kind === "credit" ? "Credit card" : p.label || "Checking", p.mask].filter(Boolean).join(" ") }), bank = el("input", { maxLength: 60, placeholder: "Optional" }), kind = el("select", {}, options([["bank", "Bank or debit card"], ["credit", "Credit card"]], p.kind)), owed = el("input", { type: "checkbox", checked: true });
      const fresh = el("div", { className: "side" }, el("label", {}, "Name", name), el("label", {}, "Bank", bank), el("label", {}, "Kind", kind)), debt = el("label", { className: "tick" }, owed, p.balance && `The ${usd(Math.abs(p.balance[1]))} balance is money I owe`);
      const sync = () => { fresh.hidden = where.value !== "new"; const k = where.value === "new" ? kind.value : d.accounts.find((a) => String(a.id) === where.value)?.kind; debt.hidden = !(p.balance && k === "credit"); };
      where.onchange = kind.onchange = sync; sync();
      targets.push(() => where.value === "skip" ? null : where.value === "new" ? { name: name.value, institution: bank.value, kind: kind.value, owed: owed.checked } : { account: +where.value, owed: owed.checked });
      const map = () => { const use = {}, form = el("div", { className: "side" }, [["day", "Date"], ["description", "Description"], ["amount", "Amount"], ["debit", "Money out"], ["credit", "Money in"], ["balance", "Balance"]].map(([k, t]) => {
        use[k] = el("select", {}, options([["", "Not in this file"], ...p.header.map((h, i) => [i, h || `Column ${i + 1}`])], p.columns[k] ?? ""));
        return el("label", {}, t, use[k]); }));
        return el("div", {}, el("p", { textContent: "Say which column is which. Use either Amount, or Money out and Money in." }), form, el("p", {}, button("Read it again", (e) => { columns = Object.fromEntries(Object.entries(use).filter(([, s]) => s.value !== "").map(([k, s]) => [k, +s.value])); return read(e); }))); };
      return el("div", { className: "pad" }, p.needs_columns ? el("p", { textContent: "The app couldn't tell what the columns mean." }) : el("p", {}, `${plural(p.count, "transaction")}${p.count ? ` from ${day(p.first, true)} to ${day(p.last, true)}. ${usd(p.in)} in, ${usd(p.out)} out.` : "."}`, p.balance && ` Balance on ${day(p.balance[0], true)}: ${usd(p.balance[1])}.`, !p.balance && " No balance in this file, so set it with Edit afterwards.", p.unreadable > 0 && ` ${plural(p.unreadable, "line")} couldn't be read.`),
        p.rows.length > 0 && el("div", { className: "scroll" }, el("table", {}, el("tbody", {}, p.rows.map((r) => el("tr", {}, el("td", { className: "day", textContent: day(r.day, true) }), el("td", { textContent: r.description }), el("td", { className: "n", textContent: usd(r.amount) })))))),
        mapping && map(), csv && !p.needs_columns && el("div", { className: "side" }, el("label", { className: "tick" }, el("input", { type: "checkbox", checked: flip, onchange: (e) => { flip = e.target.checked; read(); } }), "Swap money in and money out"), !mapping && button("Columns are wrong", () => { columns = p.columns; read(); }, "plain")),
        !p.needs_columns && el("form", { className: "lines pad" }, el("label", {}, "Put these in", where), fresh, debt));
    });
    const ready = !d.parts.some((p) => p.needs_columns);
    area.replaceChildren(...cards, ...(ready ? [el("div", { className: "pad" }, button("Import", attempt(async () => {
      const r = await call("POST", "/api/import", { text, columns, flip, targets: targets.map((t) => t()) });
      await show(true);
      toast(r.results.map((x) => `${x.account}: ${x.added} added${x.already ? `, ${x.already} already there` : ""}.`).join(" ") || "Nothing imported.");
    }), "main"))] : []));
  });
  file.onchange = attempt(async () => {
    if (!file.files[0]) return;
    const bytes = await file.files[0].arrayBuffer();
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); } catch { text = new TextDecoder("windows-1252").decode(bytes); }
    columns = null; flip = false; area.replaceChildren();
    await read();
  });
  return [el("div", { className: "pad" }, el("p", { textContent: "In your bank's online banking, download transactions as QFX, OFX or CSV. QFX is best because it carries your balance. Overlapping dates are fine: repeats are skipped." }), file), area];
}

// ---- frame
function status(s) {
  const when = s.at && new Date(s.at).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  $("#status").textContent = who.demo ? "Demo with made-up data" : s.busy ? "Updating from SnapTrade…" : !s.configured ? "SnapTrade isn't connected yet" : when ? `Updated from SnapTrade ${when}` : "Waiting for the first update";
  $("#sync").hidden = who.demo || !s.configured;
  $("#sync").disabled = s.busy;
  return (s.problems || []).length && !who.demo ? el("div", { className: "notice warn" }, s.problems.map((p) => el("p", { textContent: p }))) : null;
}
async function show(quiet) {
  const mine = ++turn, [name, q = ""] = location.hash.slice(1).split("?"), key = pages[name] ? name : "overview", y = scrollY;
  document.querySelectorAll("#tabs a").forEach((a) => a.hash === `#${key}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  hideTip();
  try {
    const listed = call("GET", "/api/accounts"), [nodes, acc] = await Promise.all([pages[key](q, listed), listed]);
    if (mine !== turn) return;
    if (key !== "account" && !q.startsWith("stock=")) title(titles[key]);
    sidebar(acc, key === "account" ? new URLSearchParams(q).get("id") : key === "overview" ? "all" : null);
    page.replaceChildren(...[status(acc.sync), ...nodes].flat().filter(Boolean));
    if (quiet) scrollTo({ top: y, behavior: "instant" }); else { scrollTo({ top: 0, behavior: "instant" }); page.focus({ preventScroll: true }); document.getElementById(new URLSearchParams(q).get("go") || "")?.scrollIntoView(); if (!wide.matches) { const s = $("#side details"); if (s) s.open = false; } }
    clearTimeout(pollTimer);
    if (acc.sync.busy) pollTimer = setTimeout(watch, 3000);
  } catch (e) { if (mine === turn && who?.signed_in) page.replaceChildren(el("div", { className: "notice wrong" }, el("p", { textContent: e.message }), el("p", {}, button("Try again", () => show())))); }
}
async function watch() {
  const d = await call("GET", "/api/accounts").catch(() => null);
  if (d?.sync.busy || (d && editing())) pollTimer = setTimeout(watch, 3000); else if (d) show(true);
}
function gate() {
  const fresh = who.new, code = el("input", { autocomplete: "off", required: true, spellcheck: false }), pass = el("input", { type: "password", required: true, minLength: fresh ? 10 : 1, autocomplete: fresh ? "new-password" : "current-password" }), again = el("input", { type: "password", required: true, autocomplete: "new-password" }), wrong = el("p", { className: "bad", attrs: { role: "alert" }, hidden: true });
  page.replaceChildren(el("section", { className: "block gate" }, el("h2", { textContent: fresh ? "Choose a password" : "Sign in" }), el("form", { className: "lines pad", onsubmit: async (e) => {
    e.preventDefault();
    const b = e.submitter; b.disabled = true; wrong.hidden = true;
    try {
      if (fresh && pass.value !== again.value) throw new Error("The two passwords don't match.");
      await call("POST", fresh ? "/api/setup" : "/api/login", { password: pass.value, ...(fresh && { code: code.value }) });
      await start();
    } catch (err) { wrong.textContent = err.message; wrong.hidden = false; } finally { b.disabled = false; }
  } }, fresh && el("p", { className: "muted small", textContent: "The setup code is in the container's log. In Portainer, open the container and choose Logs." }), fresh && el("label", {}, "Setup code", code), el("label", {}, fresh ? "Password, 10 characters or more" : "Password", pass), fresh && el("label", {}, "Same password again", again), wrong, el("div", {}, el("button", { type: "submit", className: "main", textContent: fresh ? "Save password" : "Sign in" })))));
  (fresh ? code : pass).focus();
}
async function start() {
  try { who = await fetch("/api/who").then((r) => r.json()); } catch { page.replaceChildren(el("div", { className: "notice wrong" }, el("p", { textContent: "Can't reach the app. Check that its container is running." }))); return; }
  for (const id of ["#nav", "#sub", "#side", "#tabs", "#title"]) $(id).hidden = !who.signed_in;
  $("#frame").classList.toggle("alone", !who.signed_in);
  $("#out").hidden = who.demo;
  who.signed_in ? await show() : gate();
}
$("#out").onclick = attempt(async () => { await call("POST", "/api/logout"); page.replaceChildren(); await start(); });
$("#sync").onclick = attempt(async () => { await call("POST", "/api/sync"); toast("Checking SnapTrade. It refreshes your accounts about once a day."); setTimeout(() => { if (editing()) watch(); else show(true); }, 800); });
$("#search").onsubmit = (e) => { e.preventDefault(); const q = e.target.elements[0].value.trim(); e.target.reset(); location.hash = `#transactions${q ? `?${new URLSearchParams({ q })}` : ""}`; };
addEventListener("hashchange", () => who?.signed_in && show());
start();
