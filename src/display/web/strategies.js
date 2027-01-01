"use strict";
/* Put options together, see what they can make and lose, test them and trade them on paper.
   The app on this computer decides everything. */
{
  const $ = (id) => document.getElementById(id);
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const svg = (tag, attributes, text = "") => { const n = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attributes)) n.setAttribute(k, v); n.textContent = text; return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const number = (v, digits = 0) => Math.abs(v).toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const plain = (v) => `${Math.round(v) < 0 ? "−" : ""}₹${number(Math.round(v))}`;
  const rupees = (v) => `${Math.round(v) === 0 ? "" : v < 0 ? "−" : "+"}₹${number(Math.round(v))}`;
  const tone = (v) => (Math.round(v) > 0 ? "gain" : Math.round(v) < 0 ? "loss" : "");
  const money = (v) => make("b", { className: tone(v), textContent: rupees(v) });
  const percent = (v) => `${Math.round(100 * v)}%`;
  const date = (text) => new Date(`${text}T00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const toTime = (minute) => { const m = 555 + minute; return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; };
  const toMinute = (text) => { const [h, m] = text.split(":").map(Number); return text ? h * 60 + m - 555 : null; };
  const typed = (node) => { const text = node.value.trim().replace(/[,₹\s]/g, ""); return text === "" ? null : Number.isFinite(Number(text)) ? Number(text) : text; };
  const small = (textContent, title, onclick) => make("button", { type: "button", textContent, title, onclick });
  const SIDES = ["Call", "Put"];
  const WHY = { stop: "Stop", target: "Target", time: "Time", day: "10% day loss", you: "You", close: "Market closing", closed: "App was closed" };
  const MOST_AWAY = 20;
  let link, setup = null, draft, state = {}, live = null, picture = null, noPicture = "", unfinished = "", report = null, tested = "", busy = false, picked = "", problemUntil = 0;

  function say(text) { put($("notice"), text); $("notice").hidden = !text; problemUntil = Date.now() + 8000; }
  function send(action) {
    if (link.send(action)) return true;
    say("The app is not running. Start it and try again.");
    return false;
  }

  // The strategy you are making

  function open(values, about = "") {
    draft = structuredClone(values);
    report = null; picture = null; noPicture = "";
    $("about").textContent = about;
    $("about").hidden = !about;
    $("from").value = toTime(draft.start);
    $("until").value = toTime(draft.end);
    $("days").value = draft.days;
    for (const key of ["stop", "target"]) $(key).value = draft[key] ?? "";
    $("name").value = draft.id ? draft.name : "";
    drawLegs(); changed(); drawResult();
  }

  const away = (n) => (n === 0 ? "Nearest to Nifty" : `${Math.abs(n)} ${n > 0 ? "above" : "below"}`);
  const strikeOf = (n) => (live?.ready ? Math.round(live.index / live.step) * live.step + n * live.step : null);

  function chooser(label, options, value, set) {
    const box = make("select", { ariaLabel: label }, ...options.map(([id, name]) => make("option", { value: id, textContent: name })));
    box.value = value;
    box.onchange = () => { set(Number(box.value)); changed(); };
    return box;
  }

  function drawLegs() {
    $("legs").tBodies[0].replaceChildren(...draft.legs.map((leg, n) => {
      const lots = make("input", { inputMode: "numeric", value: leg.lots, ariaLabel: `Option ${n + 1}: lots` });
      lots.oninput = () => { leg.lots = typed(lots); changed(); };
      const strikes = Array.from({ length: 2 * MOST_AWAY + 1 }, (_, k) => MOST_AWAY - k).map((k) => [k, away(k)]);
      const remove = small("✕", "Take this option out", () => { draft.legs.splice(n, 1); drawLegs(); changed(); });
      remove.ariaLabel = `Take option ${n + 1} out`;
      return make("tr", {},
        make("td", {}, chooser(`Option ${n + 1}: buy or sell`, [[1, "Buy"], [-1, "Sell"]], leg.way, (v) => { leg.way = v; })),
        make("td", {}, chooser(`Option ${n + 1}: call or put`, [[0, "Call"], [1, "Put"]], leg.side, (v) => { leg.side = v; })),
        make("td", {}, chooser(`Option ${n + 1}: strike`, strikes, leg.away, (v) => { leg.away = v; })),
        make("td", {}, lots), make("td", { textContent: "–" }), make("td", {}, remove));
    }));
    nameStrikes();
  }

  /* The real strikes beside "2 above", while live prices tell where Nifty is. A list that is open
     stays as it is. */
  function nameStrikes() {
    for (const row of $("legs").tBodies[0].rows) {
      const box = row.cells[2].firstElementChild;
      if (document.activeElement === box) continue;
      for (const option of box.options) { const n = Number(option.value), k = strikeOf(n); put(option, k == null ? away(n) : `${k.toLocaleString("en-IN")} (${n ? away(n) : "nearest"})`); }
    }
  }
  function namePrices() {
    [...$("legs").tBodies[0].rows].forEach((row, n) => put(row.cells[4], picture?.prices[n] == null ? "–" : `₹${number(picture.prices[n], 2)}`));
  }

  $("addLeg").onclick = () => { draft.legs.push({ way: 1, side: 0, away: 0, lots: 1 }); drawLegs(); changed(); };
  for (const [id, key] of [["from", "start"], ["until", "end"]]) $(id).oninput = () => { draft[key] = toMinute($(id).value); changed(); };
  for (const key of ["stop", "target"]) $(key).oninput = () => { draft[key] = typed($(key)); changed(); };
  $("days").onchange = () => { draft.days = $("days").value; changed(); };
  for (const id of ["since", "upto"]) $(id).oninput = () => { if (report) drawResult(); };

  let wait = 0;
  function changed() {
    clearTimeout(wait);
    wait = setTimeout(() => link.send({ type: "draft", strategy: draft }), 120);
    if (report) drawResult();
  }
  const same = () => JSON.stringify({ ...draft, name: "", id: "" });
  const period = () => { const days = [$("since").value || null, $("upto").value || null]; return days[0] || days[1] ? days : null; };
  const asked = () => same() + JSON.stringify(period());

  $("strategy").onsubmit = (event) => { event.preventDefault(); test(false); };
  function test(newest) {
    if (newest) $("since").value = $("upto").value = "";
    if (busy || !send({ type: "test", strategy: draft, newest, period: period() })) return;
    busy = true; tested = asked();
    $("test").disabled = true;
    drawProgress({});
  }
  $("save").onclick = () => send({ type: "save", strategy: { ...draft, name: $("name").value } });
  $("name").onkeydown = (event) => { if (event.key === "Enter") { event.preventDefault(); $("save").click(); } };
  $("trade").onclick = () => send({ type: "open", strategy: { ...draft, name: $("name").value.trim() || picked || "My strategy" }, sets: typed($("sets")) });
  $("sets").onkeydown = (event) => { if (event.key === "Enter") event.preventDefault(); };
  $("reset").onsubmit = (event) => { event.preventDefault(); send({ type: "reset", value: typed($("startMoney")) }); };

  // The graph

  const signed = (v, unit) => `${v < 0 ? "−" : "+"}₹${number(v, Math.abs(v) < 10 ? 1 : 0)} ${unit}`;
  const limit = (v) => (v == null ? "No limit" : rupees(v));
  const drawn = {}; // the parts of the graph that stay while prices move
  function drawGraph() {
    const p = picture || report?.example, box = $("graph");
    put($("unfinished"), unfinished);
    $("unfinished").hidden = !unfinished;
    $("trade").disabled = Boolean(unfinished || !picture);
    $("test").disabled = busy || Boolean(unfinished);
    namePrices();
    if (!p || unfinished) {
      const text = unfinished || noPicture || (setup?.can_trade ? "Waiting for live prices." : "The graph appears after a test. With the app open while the market trades, it follows the live prices.");
      box.replaceChildren(make("h2", { textContent: "What it can make and lose" }), make("p", { className: "soft", textContent: text }));
      drawn.box = null;
      return;
    }
    if (!drawn.box) {
      for (const part of ["title", "key", "plot", "numbers", "text"]) drawn[part] = make("div");
      drawn.numbers.className = "numbers"; drawn.key.className = "key";
      drawn.rows = make("div", { className: "wide" });
      drawn.more = make("details", {}, make("summary", { textContent: "The graph as a table" }), drawn.rows);
      box.replaceChildren(drawn.title, drawn.key, drawn.plot, drawn.numbers, drawn.text, drawn.more);
      drawn.box = box;
    }
    const until = `Closed at ${p.until ?? toTime(draft.end)} ${p.day ? "that day" : "today"}`, closing = p.closing !== false;
    drawn.title.replaceChildren(make("h2", { textContent: "What it can make and lose" }), make("p", { className: "soft", textContent: `One set, before charges, for each price of Nifty.${p.day ? ` With the prices of ${date(p.day)}, the newest day of the test.` : ""}` }));
    drawn.key.replaceChildren(...(closing ? [make("span", { className: "close" }, make("i"), until)] : []), make("span", {}, make("i"), "Held until expiry"));
    plot(p, closing ? until : null);
    const g = p.greeks, zero = p.zero.map((v) => number(v)).join(" and ");
    drawn.numbers.replaceChildren(...[
      ["Most it can make, at expiry", limit(p.most), p.most === null || p.most > 0 ? "gain" : "loss"],
      ["Most it can lose, at expiry", limit(p.least), p.least === null || p.least < 0 ? "loss" : "gain"],
      ["Makes nothing at", zero || "Nowhere", ""],
      [p.paid >= 0 ? "You pay" : "You are paid", `₹${number(p.paid)}`, ""],
      ["Money blocked, about", `₹${number(p.blocked)}`, ""],
      ["Charges, about", `₹${number(p.charges)}`, ""],
      ["For each point Nifty rises", signed(g.delta, ""), ""],
      ["For each day that passes", signed(g.theta, ""), ""],
      ["For 1% more volatility", signed(g.vega, ""), ""],
    ].map(([name, text, color]) => make("div", {}, make("span", { textContent: name }), make("b", { className: color, textContent: text }))));
    drawn.text.replaceChildren(make("p", { className: "soft", textContent: "Money blocked is an estimate, because the exchange changes the real amount every day. The line for closing the same day assumes that volatility stays as it is." }));
    if (drawn.more.open) {
      const near = p.spots.map((v, n) => n).filter((n) => n % 8 === 0);
      drawn.rows.replaceChildren(table(["Nifty at", ...(closing ? [until] : []), "Held until expiry"], near.map((n) => [number(p.spots[n]), ...(closing ? [money(p.today[n])] : []), money(p.expiry[n])])));
    }
  }

  let pointer = null; // where the mouse is, in the units of the graph
  function plot(p, until) {
    const W = 600, H = 280, LEFT = 74, RIGHT = 10, TOP = 22, BOTTOM = 26;
    const lines = [["expiry", p.expiry, "Held until expiry"], ...(until ? [["close", p.today, until]] : [])];
    const all = lines.flatMap(([, values]) => values), low = Math.min(0, ...all), high = Math.max(0, ...all), span = high - low || 1;
    const first = p.spots[0], width = p.spots.at(-1) - first;
    const x = (v) => LEFT + ((v - first) / width) * (W - LEFT - RIGHT), y = (v) => TOP + ((high - v) / span) * (H - TOP - BOTTOM);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Gain and loss for Nifty from ${number(first)} to ${number(p.spots.at(-1))}. The same numbers are in the table below.` });
    for (const v of new Set([high, 0, low])) {
      if (v && Math.abs(y(v) - y(0)) < 16) continue;
      root.append(svg("line", { class: v ? "grid" : "zero", x1: LEFT, x2: W - RIGHT, y1: y(v), y2: y(v) }), svg("text", { x: LEFT - 8, y: y(v) + 4, "text-anchor": "end" }, v ? plain(v) : "0"));
    }
    const step = [50, 100, 200, 250, 500, 1000].find((s) => width / s <= 7) || 2000;
    for (let v = Math.ceil(first / step) * step; v <= p.spots.at(-1); v += step) {
      if (x(v) > LEFT + 20 && x(v) < W - 24) root.append(svg("text", { x: x(v), y: H - 6, "text-anchor": "middle" }, number(v)));
    }
    root.append(svg("line", { class: "cross", x1: x(p.spot), x2: x(p.spot), y1: TOP, y2: H - BOTTOM }), svg("text", { x: x(p.spot), y: 12, "text-anchor": "middle" }, `Nifty ${number(p.spot)}`));
    for (const [name, values] of lines) root.append(svg("path", { class: `path ${name}`, d: values.map((v, n) => `${n ? "L" : "M"}${x(p.spots[n]).toFixed(1)} ${y(v).toFixed(1)}`).join("") }));
    const tip = make("div", { className: "tip", hidden: true }), box = make("div", { className: "plot" }, root, tip);
    const point = svg("g", {});
    const show = () => {
      point.replaceChildren(); tip.hidden = pointer === null;
      if (pointer === null) return;
      const wanted = first + ((pointer - LEFT) / (W - LEFT - RIGHT)) * width;
      const n = p.spots.reduce((best, v, k) => (Math.abs(v - wanted) < Math.abs(p.spots[best] - wanted) ? k : best), 0), at = x(p.spots[n]);
      point.append(svg("line", { class: "cross", x1: at, x2: at, y1: TOP, y2: H - BOTTOM }), ...lines.map(([name, values]) => svg("circle", { class: `dot ${name}`, r: 5, cx: at, cy: y(values[n]) })));
      root.append(point);
      tip.textContent = [`Nifty ${number(p.spots[n])}`, ...lines.map(([, values, title]) => `${title}: ${rupees(values[n])}`)].join("\n");
      const scale = box.clientWidth / W, left = at * scale;
      tip.style.left = left > box.clientWidth / 2 ? "" : `${left + 12}px`;
      tip.style.right = left > box.clientWidth / 2 ? `${box.clientWidth - left + 12}px` : "";
    };
    root.onpointermove = (event) => { pointer = Math.min(Math.max(new DOMPoint(event.clientX, event.clientY).matrixTransform(root.getScreenCTM().inverse()).x, LEFT), W - RIGHT); show(); };
    root.onpointerleave = () => { pointer = null; show(); };
    drawn.plot.replaceChildren(box);
    show();
  }

  function table(heads, rows) {
    return make("table", {}, make("thead", {}, make("tr", {}, ...heads.map((textContent) => make("th", { textContent, scope: "col" })))), make("tbody", {}, ...rows.map((row) => make("tr", {}, ...row.map((cell) => make("td", {}, cell instanceof Node ? cell : String(cell)))))));
  }

  // The test

  function drawProgress({ done, count }) {
    const text = count ? `Getting the past days ready: ${done.toLocaleString("en-IN")} of ${count.toLocaleString("en-IN")}. The first time takes a few minutes, later ones a few seconds.` : "Testing.";
    $("result").hidden = false;
    $("result").replaceChildren(make("h2", { textContent: "Testing" }), make("p", { textContent: text }), count ? make("progress", { max: count, value: done, ariaLabel: "Days ready" }) : "");
  }

  const maybe = (v, write) => (v == null ? "–" : write(v));
  const shown = { usual: false, trades: false };
  function details(key, title, ...inside) { return make("details", { open: shown[key], ontoggle: (e) => { shown[key] = e.target.open; } }, make("summary", { textContent: title }), ...inside); }

  function drawResult() {
    const box = $("result");
    if (busy) return;
    box.hidden = !report;
    if (!report) return;
    const r = report, t = r.trade, old = asked() !== tested;
    const nodes = [
      old ? make("p", { className: "old", textContent: "You have changed the strategy or the dates since this test." }) : "",
      make("div", {}, make("p", { className: "soft", textContent: r.from ? `${r.own_dates ? "Your dates" : r.newest ? "The newest days" : "The older days"}, ${date(r.from)} to ${date(r.to)}` : "No days" }), make("h2", { textContent: r.verdict.title }), make("p", { textContent: r.verdict.text })),
      make("ul", {}, ...r.checks.map((c) => make("li", {}, make("b", { className: c.passed ? "gain" : "loss", textContent: c.passed ? "✓" : "✕", ariaLabel: c.passed ? "Passed:" : "Missed:" }), c.text))),
    ];
    if (r.trades) nodes.push(
      make("div", { className: "wide" }, table(["", "One set each day"], [
        ["All days, after charges", money(r.one_lot)],
        ["Without the best 5 days", money(r.without_best)],
        ["If every price is 1 point worse", money(r.wide)],
        ["Days traded, and how many won", `${number(r.trades)}, ${percent(r.won)}`],
        ["Money blocked, usually about", `₹${number(r.blocked)}`],
      ])),
      r.skipped ? make("p", { className: "soft", textContent: `${number(r.skipped)} ${r.skipped === 1 ? "day is" : "days are"} left out, because one of the options had no price at that time. Before May 2026 there are only prices within 4 strikes of Nifty.` }) : "",
      make("div", {}, make("h3", { textContent: "One set every day, added up" }), line(r.line)),
      make("div", { className: "wide" }, table(["Year", "Days", "Won", "Made", "Biggest fall"], r.years.map((y) => [y.year, y.trades, percent(y.won), money(y.one_lot), money(-y.fall)]))),
      details("usual", "What a day is like", make("div", { className: "wide" }, table(["", "One set, after charges"], [
        ["Average of all days", money(t.usual)], ["Average win", maybe(t.win, money)], ["Average loss", maybe(t.loss, money)],
        ["Biggest win", maybe(t.best, money)], ["Biggest loss", maybe(t.worst, money)],
        ["Most wins in a row", t.wins_in_a_row], ["Most losses in a row", t.losses_in_a_row], ["Biggest fall from a high", money(-t.fall)],
      ])), make("div", { className: "wide" }, table(["Closed by", "Days", "Made"], Object.entries(t.why).map(([why, [count, total]]) => [WHY[why], number(count), money(total)])))),
      details("trades", `All ${number(r.trades)} days`, list(r)),
    );
    nodes.push(make("p", { className: "soft", textContent: `You have tested ${state.tested.older} different ${state.tested.older === 1 ? "strategy" : "strategies"} here, and about ${setup.earlier} were tried on the same days before. The more you try, the more easily a useless one looks good.` }));
    if (!old && !r.newest) nodes.push(make("div", { className: "next" }, make("button", { type: "button", className: "main", textContent: `Check it on ${setup.newest}`, onclick: () => test(true) }), make("p", { className: "soft", textContent: `Best kept for a strategy you believe in. You have checked ${state.tested.newest} so far.` })));
    box.replaceChildren(...nodes);
  }

  const legText = (way, side, strike) => `${way > 0 ? "Buy" : "Sell"} ${SIDES[side].toLowerCase()} ${number(strike)}`;
  function list(r) {
    const legs = JSON.parse(tested.slice(0, tested.lastIndexOf("}") + 1)).legs, rows = r.all.slice().reverse(), box = make("div", { className: "wide" });
    let count = 12;
    const more = small("Show more", "Show 100 more days", () => { count += 100; draw(); });
    const draw = () => {
      more.hidden = count >= rows.length;
      box.replaceChildren(table(["Day", "Time", "Strikes", "Closed by", "Made"], rows.slice(0, count).map((t) => [date(t.day), `${t.from}–${t.to}`, t.strikes.map((k) => number(k)).join(", "), WHY[t.why], money(t.rupees)])));
    };
    draw();
    return make("div", {}, make("div", { className: "next" }, small("Download the list", "A file that opens in Excel", () => download(r.all, legs))), box, more);
  }
  function download(rows, legs) {
    let total = 0;
    const heads = ["Day", "Opened at", "Closed at", ...legs.flatMap((leg, n) => [`Option ${n + 1}`, `Opened at (Rs)`, `Closed at (Rs)`]), "Closed by", "Money blocked (Rs)", "Made after charges (Rs)", "Added up (Rs)"];
    const lines = rows.map((t) => { total += t.rupees; return [t.day, t.from, t.to, ...legs.flatMap((leg, n) => [`${leg.way > 0 ? "Buy" : "Sell"} ${leg.lots} ${SIDES[leg.side]} ${t.strikes[n]}`, t.first[n], t.last[n]]), WHY[t.why], t.blocked, t.rupees.toFixed(2), total.toFixed(2)]; });
    const file = make("a", { href: URL.createObjectURL(new Blob([[heads, ...lines].map((row) => row.join(",")).join("\r\n")], { type: "text/csv" })), download: `strategy ${rows[0].day} to ${rows.at(-1).day}.csv` });
    file.click();
    setTimeout(() => URL.revokeObjectURL(file.href), 10_000);
  }

  /* The running total of the test. */
  function line(rows) {
    const W = 600, H = 190, LEFT = 74, TOP = 12, BOTTOM = 24, values = rows.map(([, v]) => v);
    const low = Math.min(0, ...values), high = Math.max(0, ...values), span = high - low || 1;
    const x = (n) => LEFT + (n / Math.max(rows.length - 1, 1)) * (W - LEFT - 8), y = (v) => TOP + ((high - v) / span) * (H - TOP - BOTTOM);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Running total, ending at ${rupees(values.at(-1))}` });
    for (const v of new Set([high, 0, low])) {
      if (v && Math.abs(y(v) - y(0)) < 16) continue;
      root.append(svg("line", { class: v ? "grid" : "zero", x1: LEFT, x2: W - 8, y1: y(v), y2: y(v) }), svg("text", { x: LEFT - 8, y: y(v) + 4, "text-anchor": "end" }, v ? rupees(v) : "0"));
    }
    let year = "";
    rows.forEach(([day], n) => { if (day.slice(0, 4) !== year) { year = day.slice(0, 4); root.append(svg("text", { x: x(n), y: H - 6 }, year)); } });
    root.append(svg("path", { class: "path", d: values.map((v, n) => `${n ? "L" : "M"}${x(n).toFixed(1)} ${y(v).toFixed(1)}`).join("") }));
    const tip = make("div", { className: "tip", hidden: true }), dot = svg("circle", { class: "dot", r: 5 }), box = make("div", { className: "plot" }, root, tip);
    root.onpointermove = (event) => {
      const place = new DOMPoint(event.clientX, event.clientY).matrixTransform(root.getScreenCTM().inverse()).x;
      const n = Math.min(Math.max(Math.round(((place - LEFT) / (W - LEFT - 8)) * (rows.length - 1)), 0), rows.length - 1), left = (x(n) / W) * box.clientWidth;
      dot.setAttribute("cx", x(n)); dot.setAttribute("cy", y(values[n])); root.append(dot);
      tip.hidden = false; tip.textContent = `${date(rows[n][0])}: ${rupees(values[n])}`;
      tip.style.left = left > box.clientWidth / 2 ? "" : `${left + 12}px`;
      tip.style.right = left > box.clientWidth / 2 ? `${box.clientWidth - left + 12}px` : "";
    };
    root.onpointerleave = () => { tip.hidden = true; dot.remove(); };
    return box;
  }

  // The paper account

  const heldLegs = (h) => h.legs.map((leg) => `${legText(leg.way, leg.side, leg.strike)}${leg.lots > 1 ? ` × ${leg.lots}` : ""}${leg.price ? ` at ₹${number(leg.price, 2)}` : ""}`).join(", ");
  function drawLive() {
    const on = Boolean(live);
    for (const id of ["money", "paper"]) $(id).hidden = !on;
    if (!on) return;
    $("spot").hidden = live.index == null;
    put($("spot"), live.index == null ? "" : number(live.index, 2));
    put($("expiry"), `Options expiring ${live.expiry}`);
    put($("clock"), live.time);
    put($("source"), `${live.source}, pretend money`);
    if (Date.now() > problemUntil) { $("notice").hidden = !live.notice; put($("notice"), live.notice); }
    $("note").hidden = !live.note;
    put($("note"), live.note);
    const a = live.account;
    put($("value"), plain(a.value)); put($("free"), plain(a.free)); put($("today"), rupees(a.today));
    $("today").className = tone(a.today);
    $("open").hidden = !live.held.length;
    const ids = live.held.map((h) => `${h.id}${h.state}`).join();
    if ($("held").dataset.ids !== ids) {
      $("held").dataset.ids = ids;
      $("held").replaceChildren(...live.held.map((h) => {
        const levels = [h.stop && `at ${rupees(-h.stop)}`, h.target && `at ${rupees(h.target)}`, `at ${h.until} at the latest`].filter(Boolean).join(", ");
        const close = small(h.state === "opening" ? "Cancel" : h.state === "closing" ? "Closing…" : "Close all", "Close every option of this strategy", () => send({ type: "close", id: h.id }));
        close.disabled = h.state === "closing";
        return make("div", { className: "held" },
          make("div", {}, make("b", { textContent: `${h.name}${h.sets > 1 ? ` × ${h.sets}` : ""}` }), make("small", { textContent: heldLegs(h) }), make("small", { textContent: h.state === "opening" ? "Opening…" : `Opened at ${h.from}${h.by ? " by itself" : ""}. It closes ${levels}. About ₹${number(h.blocked)} blocked.` })),
          make("b", { className: "pnl" }), close);
      }));
    }
    live.held.forEach((h, n) => { const node = $("held").children[n].querySelector(".pnl"); put(node, h.state === "opening" ? "" : rupees(h.result)); node.className = `pnl ${tone(h.result)}`; });
    $("closed").hidden = !live.done.length;
    const done = JSON.stringify(live.done);
    if ($("done").dataset.text !== done) {
      $("done").dataset.text = done;
      $("done").replaceChildren(table(["Strategy", "Time", "Closed by", "Made"], live.done.map((t) => [`${t.name}${t.sets > 1 ? ` × ${t.sets}` : ""}`, `${t.from}–${t.to}`, WHY[t.why] || t.why, money(t.rupees)])), make("p", { className: "soft", textContent: `All strategies closed so far, also on earlier days: ${number(live.finished)}, ${rupees(live.total)}.` }));
    }
    nameStrikes();
  }

  function drawSaved() {
    $("mine").hidden = !state.saved.length;
    $("saved").replaceChildren(...state.saved.map((s) => {
      const running = state.running[s.id], sets = make("input", { value: running ?? 1, inputMode: "numeric", ariaLabel: `Sets of ${s.name}`, disabled: running != null });
      const remove = small("Remove", `Remove ${s.name}`, () => {
        if (remove.dataset.sure) return send({ type: "remove", id: s.id });
        remove.dataset.sure = "yes"; remove.textContent = "Really remove?";
        setTimeout(() => { delete remove.dataset.sure; remove.textContent = "Remove"; }, 4000);
      });
      const about = `${s.legs.map((leg) => `${leg.way > 0 ? "Buy" : "Sell"} ${SIDES[leg.side].toLowerCase()} ${leg.away ? away(leg.away) : "nearest"}${leg.lots > 1 ? ` × ${leg.lots}` : ""}`).join(", ")}. ${toTime(s.start)} to ${toTime(s.end)}, ${setup.days[s.days]}.`;
      return make("li", {}, make("span", {}, make("b", { textContent: s.name }), about, running != null ? make("em", { textContent: `Opens by itself on paper while the app is open, ${running} ${running === 1 ? "set" : "sets"}.` }) : ""),
        make("label", {}, "Sets", sets),
        small(running != null ? "Stop" : "Trade by itself", running != null ? "It opens no more. What is open stays until it closes." : `Opens at ${toTime(s.start)} on its days, on the paper account of this page`, () => send({ type: "run", id: s.id, sets: running != null ? null : typed(sets) })),
        small("Open", "Look at it and change it", () => { press(s.name); open(s); }), remove);
    }));
  }

  function press(which) {
    picked = which;
    for (const button of $("examples").children) button.setAttribute("aria-pressed", button.textContent === which);
  }

  link = Link("/strategies/live", {
    message(message) {
      if (message.problem) {
        say(message.problem);
        if (busy) { busy = false; drawResult(); drawGraph(); }
        return;
      }
      if (message.saved) { state = { saved: message.saved, running: message.running, tested: message.tested }; }
      if (message.ready) {
        setup = message;
        $("days").replaceChildren(...Object.entries(setup.days).map(([value, name]) => make("option", { value, textContent: name[0].toUpperCase() + name.slice(1) })));
        $("examples").replaceChildren(...setup.ready.map((e) => make("button", { type: "button", textContent: e.strategy.name, onclick: () => { press(e.strategy.name); open(e.strategy, e.about); } })));
        if (draft) changed(); // the line was lost for a moment
        else { press(setup.ready[0].strategy.name); open(setup.ready[0].strategy, setup.ready[0].about); }
      }
      if (message.progress) drawProgress(message.progress);
      if (message.report) { busy = false; report = message.report; say(""); drawResult(); }
      if (message.saved) drawSaved();
      if (message.saved_as) { draft.id = message.saved_as; draft.name = $("name").value; }
      if ("unfinished" in message) { unfinished = message.unfinished; if (unfinished) picture = null; }
      if (message.picture) { picture = message.picture; noPicture = ""; }
      if (message.no_picture) { picture = null; noPicture = message.no_picture; }
      if (message.live) { live = message.live; drawLive(); }
      if (setup) drawGraph();
    },
    back: () => { problemUntil = 0; $("notice").hidden = true; busy = false; },
    stopped: () => { say("The app has stopped, so this window is frozen. Start the app again."); problemUntil = Infinity; },
    silent: () => {},
  });
}
