"use strict";
/* Lists of shares, scans and one share at a time. The app on this computer reads the prices and
   decides what fits a scan; this page shows it. */
{
  const $ = (id) => document.getElementById(id);
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const number = (v, digits = 2) => (v == null ? "–" : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits }));
  const percent = (v, digits = 2) => (v == null ? "–" : `${v.toFixed(digits) === (0).toFixed(digits) || v.toFixed(digits) === `-${(0).toFixed(digits)}` ? "" : v < 0 ? "−" : "+"}${Math.abs(v).toFixed(digits)}%`);
  const tone = (v) => (v > 0.004 ? "gain" : v < -0.004 ? "loss" : "");
  const day = (text) => new Date(`${text}T00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const DAY = 375, SIZES = { 5: "5m", 15: "15m", 60: "1h", [DAY]: "1D" }, LONG = { 5: "5 minutes", 15: "15 minutes", 60: "1 hour", [DAY]: "1 day" };

  let setup = null, saved = { lists: {}, mine: [], alerts: [] }, groups = {}, names = {}, live = { quotes: {}, hits: {} };
  let view = { kind: "group", id: "Nifty 50 shares" }, sort = { by: "change", down: true }, within = "", asMap = false;
  let share = null, size = DAY, picture = null, link, problemUntil = 0;
  let parts = [], draft = null, past = null, checking = false, wait = 0;

  const say = (text) => { put($("notice"), text); $("notice").hidden = !text; problemUntil = text ? Date.now() + 7000 : 0; };
  const send = (action) => { if (link.send(action)) return true; say("The app is not running. Start it and try again."); return false; };
  const scans = () => [...(setup?.ready || []), ...saved.mine.map((s) => ({ ...s, group: "Your own" }))];
  const scan = () => (view.kind === "scan" ? scans().find((s) => s.id === view.id) : null);

  // Which shares are shown

  function symbols() {
    if (view.kind === "group") return groups[view.id] || [];
    if (view.kind === "list") return saved.lists[view.id] || [];
    const hits = Object.keys(live.hits[view.id] || {});
    const only = groups[within] || saved.lists[within];
    return only ? hits.filter((s) => only.includes(s)) : hits;
  }
  const COLUMNS = [
    ["name", "Share"], ["price", "Price"], ["change", "Today"], ["busy", "Volume", "Today’s volume so far against the average day of the last 20"],
    ["week", "5 days"], ["month", "21 days"], ["place", "In its year", "Where the price is between the lowest and highest of the last 250 days"],
  ];
  const place = (q) => (q.year_high > q.year_low ? (q.price - q.year_low) / (q.year_high - q.year_low) : 0.5);
  const value = (symbol, by) => { const q = live.quotes[symbol]; return by === "name" ? symbol : !q ? null : by === "place" ? place(q) : q[by]; };
  function sorted() {
    const way = sort.down ? -1 : 1;
    return [...symbols()].sort((a, b) => {
      const [x, y] = [value(a, sort.by), value(b, sort.by)];
      if (x == null || y == null) return (x == null) - (y == null);
      return way * (typeof x === "string" ? x.localeCompare(y) : x - y);
    });
  }

  function open(next) {
    view = next;
    within = "";
    if (next.kind === "scan") $("matches").replaceChildren();
    draw(true);
    if ($("shown").getBoundingClientRect().top < 0) $("desk").scrollIntoView();
  }

  // The left side

  function row(title, count, next, ...more) {
    const on = view.kind === next.kind && view.id === next.id;
    const button = make("button", { type: "button", onclick: () => open(next) }, make("span", { textContent: title }), make("b", { textContent: count }));
    button.setAttribute("aria-pressed", on);
    return make("div", { className: "row" }, button, ...more);
  }
  let drawnPick = "";
  function drawPick() {
    const counts = Object.fromEntries(scans().map((s) => [s.id, Object.keys(live.hits[s.id] || {}).length]));
    const text = JSON.stringify([view, counts, saved, groups]);
    if (text === drawnPick) return;
    drawnPick = text;
    const focus = document.activeElement?.closest("#pick .row") && document.activeElement.textContent;
    $("lists").replaceChildren(
      ...Object.entries(groups).map(([name, all]) => row(name, all.length, { kind: "group", id: name })),
      ...Object.entries(saved.lists).map(([name, all]) => row(name, all.length, { kind: "list", id: name })));
    const blocks = [];
    for (const group of new Set(scans().map((s) => s.group))) {
      blocks.push(make("h3", { textContent: group }), ...scans().filter((s) => s.group === group).map((s) => row(saved.alerts.includes(s.id) ? `${s.name} 🔔` : s.name, counts[s.id], { kind: "scan", id: s.id })));
    }
    $("scans").replaceChildren(make("h2", { textContent: "Scans, and how many fit now" }), ...blocks);
    if (focus) [...$("pick").querySelectorAll(".row > button")].find((b) => b.textContent === focus)?.focus();
  }
  $("newList").onsubmit = (event) => {
    event.preventDefault();
    const name = $("listName").value.trim();
    if (send({ type: "new_list", name })) { $("listName").value = ""; if (name) open({ kind: "list", id: name }); }
  };

  // The middle

  const button = (textContent, onclick, title = "") => make("button", { type: "button", textContent, onclick, title });
  function drawHead() {
    const s = scan();
    put($("title"), s ? s.name : view.id);
    put($("scanAbout"), s ? `${s.about ? `${s.about} ` : ""}In full: ${s.words.join(" and ")}.` : view.kind === "list" ? "Your own list." : view.id === "Indexes" ? "Nifty 50, Bank Nifty and the sectors." : "The shares in the index today.");
    $("adder").hidden = view.kind !== "list";
    $("within").hidden = !s;
    if (s) {
      const all = ["", ...Object.keys(groups), ...Object.keys(saved.lists)];
      if ([...$("within").options].map((o) => o.value).join() !== all.join()) $("within").replaceChildren(...all.map((v) => make("option", { value: v, textContent: v || "In everything" })));
      $("within").value = within;
    }
    const tools = [];
    if (s) {
      tools.push(button("Change it", () => { take(s); $("maker").scrollIntoView({ behavior: "smooth" }); }, "Copy its conditions to your own scan below"));
      if (s.days) tools.push(button("Check the past", () => { take(s); askPast(); $("maker").scrollIntoView({ behavior: "smooth" }); }, "What the shares did after it, over the years"));
      if (setup.can_alert) {
        const tick = make("input", { type: "checkbox", checked: saved.alerts.includes(s.id), onchange: () => send({ type: "alert", id: s.id, on: tick.checked }) });
        tools.push(make("label", { title: "In the app’s windows, and on your phone if you set that up" }, tick, "Alert me when a share is new here"));
      }
      if (s.group === "Your own") tools.push(button("Remove", () => { if (send({ type: "remove", id: s.id })) open({ kind: "group", id: "Nifty 50 shares" }); }));
    } else if (view.kind === "list") tools.push(button("Remove this list", () => { const id = view.id; if (send({ type: "remove_list", name: id })) open({ kind: "group", id: "Nifty 50 shares" }); }));
    $("scanTools").hidden = !tools.length;
    $("scanTools").replaceChildren(...tools);
  }
  $("within").onchange = () => { within = $("within").value; draw(); };
  function setView(map) {
    asMap = map;
    $("asTable").setAttribute("aria-pressed", !map);
    $("asMap").setAttribute("aria-pressed", map);
    draw();
  }
  $("asTable").onclick = () => setView(false);
  $("asMap").onclick = () => setView(true);

  function drawTableHead() {
    $("table").tHead.replaceChildren(make("tr", {}, ...COLUMNS.map(([id, title, help]) => {
      const cell = make("th", { scope: "col" }, make("button", { type: "button", title: help || "", textContent: title + (sort.by === id ? (sort.down ? " ↓" : " ↑") : ""), onclick: () => { sort = { by: id, down: sort.by === id ? !sort.down : id !== "name" }; drawTableHead(); draw(); } }));
      if (sort.by === id) cell.ariaSort = sort.down ? "descending" : "ascending";
      return cell;
    })));
  }
  const rows = new Map();
  function rowOf(symbol) {
    if (rows.has(symbol)) return rows.get(symbol);
    const label = make("small"), name = make("button", { type: "button", onclick: (event) => { event.stopPropagation(); pick(symbol); } }, symbol);
    const mark = make("i"), cells = COLUMNS.map(() => make("td"));
    cells[0].append(name, label);
    cells[6].append(make("span", { className: "place" }, mark));
    const made = { node: make("tr", { onclick: () => pick(symbol) }, ...cells), cells, label, mark };
    rows.set(symbol, made);
    return made;
  }
  function drawRows(shown) {
    const nodes = shown.map((symbol) => {
      const { node, cells, label, mark } = rowOf(symbol), q = live.quotes[symbol], since = live.hits[view.id]?.[symbol];
      const texts = [null, number(q?.price), percent(q?.change), q?.busy == null ? "–" : `${q.busy.toFixed(1)}×`, percent(q?.week, 1), percent(q?.month, 1)];
      texts.forEach((text, n) => { if (n) put(cells[n], text); });
      for (const [n, v] of [[2, q?.change], [4, q?.week], [5, q?.month]]) cells[n].className = tone(v ?? 0);
      const full = names[symbol] && names[symbol] !== symbol ? names[symbol] : "";
      put(label, view.kind === "scan" && since ? `New at ${new Date(since).toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}` : full);
      mark.style.left = `${q ? Math.round(100 * Math.min(1, Math.max(0, place(q)))) : 50}%`;
      cells[6].title = q ? `Lowest ${number(q.year_low)}, highest ${number(q.year_high)}` : "";
      node.className = symbol === share ? "on" : "";
      return node;
    });
    const body = $("table").tBodies[0];
    if (nodes.length !== body.children.length || nodes.some((n, at) => body.children[at] !== n)) {
      const focus = document.activeElement;
      body.replaceChildren(...nodes);
      if (body.contains(focus)) focus.focus();
    }
  }
  const tiles = new Map();
  function drawMap(shown) {
    const nodes = shown.map((symbol) => {
      if (!tiles.has(symbol)) { const text = make("span"); tiles.set(symbol, { text, node: make("button", { type: "button", onclick: () => pick(symbol) }, symbol, text) }); }
      const { node, text } = tiles.get(symbol), change = live.quotes[symbol]?.change;
      put(text, percent(change));
      // Grey in the middle, and full colour from 3% up or down. The sign says it without colour.
      node.style.background = `color-mix(in srgb, var(--${change < 0 ? "fall" : "rise"}) ${Math.round(Math.min(Math.abs(change || 0) / 3, 1) * 62)}%, var(--panel))`;
      node.title = names[symbol] || symbol;
      node.className = symbol === share ? "on" : "";
      return node;
    });
    if (nodes.length !== $("map").children.length || nodes.some((n, at) => $("map").children[at] !== n)) $("map").replaceChildren(...nodes);
  }

  function draw(head) {
    if (!setup) return;
    if (view.kind === "scan" && !scan()) view = { kind: "group", id: "Nifty 50 shares" };
    if (head) drawHead();
    drawPick();
    const shown = sorted(), loading = live.ready < live.count || !live.count;
    $("tableBox").hidden = asMap || !shown.length;
    $("map").hidden = !asMap || !shown.length;
    if (asMap) drawMap(shown); else drawRows(shown);
    $("empty").hidden = Boolean(shown.length);
    put($("empty"), view.kind === "list" ? "This list is empty. Add a share above, or tick the list beside any share’s chart." : loading ? "The prices are still being read." : "Nothing fits this scan at the moment.");
    $("loading").hidden = !loading;
    $("loading").max = live.count || 1;
    $("loading").value = live.ready || 0;
    put($("state"), loading ? `Reading prices: ${live.ready || 0} of ${live.count || "…"}` : live.finished ? "After the close: final prices" : live.oldest != null ? `Every share is read again within ${Math.max(1, Math.ceil((live.count * 1.9) / 60))} minutes` : "");
    put($("source"), live.source || "");
    if (Date.now() > problemUntil) { $("notice").hidden = !live.note; put($("notice"), live.note || ""); }
    drawShareQuote();
  }

  let finding = 0;
  $("find").oninput = () => { clearTimeout(finding); finding = setTimeout(() => send({ type: "find", text: $("find").value }), 200); };
  function drawMatches(found) {
    $("matches").replaceChildren(...found.map((m) => button(`${m.symbol}${m.name !== m.symbol ? `, ${m.name}` : ""}`, () => {
      if (send({ type: "list", name: view.id, symbol: m.symbol, on: true })) { $("find").value = ""; $("matches").replaceChildren(); $("find").focus(); }
    })));
  }

  // One share

  let chart = null;
  const look = {};
  function pick(symbol) {
    share = symbol; picture = null;
    send({ type: "pick", symbol, size });
    const sizes = make("div", { className: "choice", role: "group", ariaLabel: "Candle size" }, ...Object.entries(SIZES).map(([id, name]) => button(name, () => { size = Number(id); send({ type: "pick", symbol: share, size }); pressSize(); })));
    Object.assign(look, { price: make("b"), change: make("span"), sizes, lists: make("div", { className: "inLists" }), words: make("div") });
    klinecharts.dispose("chart");
    chart = null;
    $("share").replaceChildren(
      make("h2", { textContent: names[symbol] && names[symbol] !== symbol ? `${symbol}, ${names[symbol]}` : symbol }),
      make("div", { className: "line" }, look.price, look.change, sizes),
      make("div", { id: "chart" }), look.lists, look.words);
    pressSize(); drawLists(); draw();
    if (innerWidth < 1200) $("share").scrollIntoView({ behavior: "smooth" });
  }
  function pressSize() { for (const b of look.sizes.children) b.setAttribute("aria-pressed", b.textContent === SIZES[size]); }
  function drawLists() {
    if (!share) return;
    look.lists.replaceChildren(...Object.entries(saved.lists).map(([name, all]) => {
      const tick = make("input", { type: "checkbox", checked: all.includes(share), onchange: () => send({ type: "list", name, symbol: share, on: tick.checked }) });
      return make("label", {}, tick, name);
    }));
  }
  function drawShareQuote() {
    const q = share && live.quotes[share];
    if (!q) return;
    put(look.price, number(q.price));
    put(look.change, percent(q.change));
    look.change.className = tone(q.change);
  }
  const colour = (name) => { const probe = document.body.appendChild(make("i")); probe.style.color = `var(--${name})`; const found = getComputedStyle(probe).color; probe.remove(); return found; };
  const OPEN = 9 * 60 + 15, EPOCH = 719_163; // the day number of 1 January 1970
  const time = ([date, minute]) => ((date - EPOCH) * 1440 + OPEN + minute - 330) * 60_000;
  function drawChart() {
    klinecharts.dispose("chart");
    chart = klinecharts.init("chart", { timezone: "Asia/Kolkata", thousandsSeparator: { format: (v) => (v !== "" && Number.isFinite(Number(v)) ? Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 }) : String(v)) } });
    const [soft, rule, rise, fall] = ["soft", "rule", "rise", "fall"].map(colour), family = getComputedStyle(document.body).fontFamily;
    const text = { color: soft, family, size: 12 }, two = { upColor: rise, downColor: fall, noChangeColor: soft };
    chart.setStyles({
      grid: { horizontal: { color: rule }, vertical: { show: false } },
      candle: {
        bar: { ...two, upBorderColor: rise, downBorderColor: fall, noChangeBorderColor: soft, upWickColor: rise, downWickColor: fall, noChangeWickColor: soft },
        priceMark: { high: { color: soft }, low: { color: soft }, last: { ...two, text: { family } } },
        tooltip: { title: { show: false }, legend: { ...text, template: [["", "{time}"], ["O ", "{open}"], ["H ", "{high}"], ["L ", "{low}"], ["C ", "{close}"]].map(([title, value]) => ({ title, value })) } },
      },
      xAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: text }, yAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: text },
    });
    const bars = picture.bars.map((bar) => ({ timestamp: time(bar), open: bar[2], high: bar[3], low: bar[4], close: bar[5], volume: bar[6] }));
    chart.setSymbol({ ticker: picture.symbol, pricePrecision: 2, volumePrecision: 0 });
    chart.setPeriod(picture.size === DAY ? { type: "day", span: 1 } : { type: "minute", span: picture.size });
    chart.setDataLoader({ getBars: ({ type, callback }) => callback(type === "init" ? bars : [], false) });
    for (const level of picture.levels.filter((l) => l.touches)) {
      chart.createOverlay({ name: "priceLine", lock: true, points: [{ timestamp: bars.at(-1).timestamp, value: level.price }], styles: { line: { color: soft, style: "dashed" }, text: { color: soft, backgroundColor: "transparent", borderSize: 0, family } } });
    }
  }
  const ARROWS = { 1: "▲ up", 0: "– neither", "-1": "▼ down" };
  function drawPicture() {
    drawChart();
    const open_ = look.words.querySelector("details")?.open;
    const summary = make("table", {}, make("thead", {}, make("tr", {}, ...["Candles", "Together", "Up", "Down"].map((t) => make("th", { scope: "col", textContent: t })))), make("tbody", {}, ...picture.technicals.map((t) => make("tr", {}, make("td", { textContent: LONG[t.size] }), make("td", { textContent: t.word, className: t.word.endsWith("up") ? "gain" : t.word.endsWith("down") ? "loss" : "" }), make("td", { textContent: t.up }), make("td", { textContent: t.down })))));
    const now = picture.technicals.find((t) => t.size === picture.size);
    const all = make("details", { open: Boolean(open_) }, make("summary", { textContent: `Each indicator on candles of ${LONG[picture.size]}` }), make("table", {}, make("tbody", {}, ...now.rows.map((r) => make("tr", {}, make("td", { textContent: r.name }), make("td", { textContent: number(r.value) }), make("td", { textContent: ARROWS[r.way], className: r.way > 0 ? "gain" : r.way < 0 ? "loss" : "" }))))));
    const price = live.quotes[share]?.price, levels = [];
    let above = true;
    const line = () => make("tr", { className: "now" }, make("td", { textContent: "Price now" }), make("td", { textContent: number(price) }), make("td"));
    for (const l of picture.levels) {
      if (above && l.price <= price) { levels.push(line()); above = false; }
      levels.push(make("tr", {}, make("td", { textContent: l.name }), make("td", { textContent: number(l.price) }), make("td", { textContent: percent(l.away, 1) })));
    }
    if (above && levels.length) levels.push(line());
    look.words.replaceChildren(
      make("h3", { textContent: "What the indicators say" }), summary, all,
      make("p", { className: "soft", textContent: "A count of 11 averages and trend lines and 6 momentum indicators. It describes the past, and says little about what comes next." }),
      make("h3", { textContent: "Support and resistance" }), make("table", {}, make("tbody", {}, ...levels)),
      make("p", { className: "soft", textContent: "Dashed lines on the chart are prices where it turned round at least twice in a year." }));
  }

  // Your own scan

  const editor = PartsEditor({ parts: () => setup.parts, redraw: () => { drawParts(); changed(); }, changed: () => changed(), draw: () => drawParts() });
  function take(s) { parts = structuredClone(s.parts); $("name").value = ""; past = null; drawParts(); changed(); }
  function changed() {
    past = null;
    clearTimeout(wait);
    wait = setTimeout(ask, 200);
  }
  function ask() {
    if (parts.length) send({ type: "draft", scan: { name: "", parts } });
    else { draft = null; drawResult(); }
  }
  function card(list, at, inGroup) {
    const part = list[at], again = () => { drawParts(); changed(); };
    const remove = editor.small("Remove", "Remove this condition", () => { list.splice(at, 1); again(); });
    if (part.what === "any") {
      return make("div", { className: "group" }, make("div", { className: "head" }, make("b", { textContent: "At least one of these" }), make("span", {}, editor.small("All of them", "Take the group apart, so that every one must be true", () => { list.splice(at, 1, ...part.of); again(); }), remove)),
        make("div", {}, ...part.of.map((_, n) => card(part.of, n, true))), part.of.length < setup.parts.most_alternatives ? adder("Add another one to this group", part.of) : "");
    }
    const tools = make("span", {});
    if (!inGroup) tools.append(editor.small("Or…", "Make a group with this condition, of which one is enough", () => { list[at] = { what: "any", of: [part] }; again(); }));
    tools.append(remove);
    return make("div", { className: "part" }, make("div", { className: "head" }, make("b", { textContent: part.what === "compare" ? "Comparison" : "Candlestick pattern" }), tools), part.what === "compare" ? editor.compareBox(part) : editor.patternBox(part));
  }
  const onDays = (part) => { for (const v of [...part.left.of, ...part.right.of]) if (v.candle) v.candle = DAY; return part; };
  function adder(title, list) {
    const box = make("select", { ariaLabel: title }, make("option", { value: "", textContent: title }), make("option", { value: "candlestick", textContent: "Candlestick pattern" }));
    for (const group of new Set(setup.parts.values.map((v) => v.group))) box.append(make("optgroup", { label: group }, ...setup.parts.values.filter((v) => v.group === group).map((v) => make("option", { value: v.id, textContent: v.name }))));
    box.onchange = () => {
      list.push(box.value === "candlestick" ? { what: "candlestick", pattern: "engulfing", way: "up", candle: DAY, style: "usual" } : onDays(editor.comparison(box.value)));
      drawParts(); changed();
    };
    return box;
  }
  function drawParts() {
    parts = parts.filter((p) => p.what !== "any" || p.of.length);
    $("parts").replaceChildren(...parts.map((_, n) => card(parts, n, false)));
    $("add").replaceChildren(parts.length < setup.most ? adder("Add a condition", parts) : "");
  }
  $("save").onsubmit = (event) => {
    event.preventDefault();
    if (!parts.length) { say("Add at least one condition first."); return; }
    if (send({ type: "save", scan: { name: $("name").value, parts } })) saving = $("name").value.trim();
  };
  let saving = "";
  function askPast() {
    clearTimeout(wait);
    if (!parts.length || !send({ type: "draft", scan: { name: "", parts } }) || !send({ type: "past", scan: { name: "", parts } })) return;
    checking = true; past = null; drawResult();
  }
  const asRule = () => window.open(`/rules#scan=${encodeURIComponent(JSON.stringify({ name: $("name").value, parts }))}`, "_blank");
  const times = (n) => `${n.toLocaleString("en-IN")} ${n === 1 ? "time" : "times"}`;
  function drawResult() {
    const box = $("result");
    if (!parts.length || !draft) { box.replaceChildren(make("p", { className: "soft", textContent: "Add a condition, and the shares that fit it now appear here." })); return; }
    if (draft.problem) { box.replaceChildren(make("p", { className: "error", textContent: draft.problem })); return; }
    const nodes = [make("h2", { textContent: `${draft.hits.length} fit now` }), make("p", { className: "soft", textContent: `When ${draft.words}.` }),
      make("div", { className: "hits" }, ...draft.hits.map((s) => button(`${s} ${percent(live.quotes[s]?.change)}`, () => { pick(s); $("desk").scrollIntoView({ behavior: "smooth" }); })))];
    const tools = make("div", { className: "hits" }, button("Test as a rule on Nifty", asRule, "Open the rules page with these conditions"));
    if (draft.days) tools.prepend(button(checking ? "Checking…" : "Check the past", askPast, "What the Nifty 50 shares did after it, over the years"));
    nodes.push(tools);
    if (!draft.days) nodes.push(make("p", { className: "soft", textContent: "The past can be checked when every condition uses 1-day candles." }));
    if (past) nodes.push(...drawPast());
    box.replaceChildren(...nodes);
  }
  function drawPast() {
    const p = past;
    if (!p.times) return [make("h2", { textContent: "It never happened" }), make("p", { textContent: "Not once in the past years, in any of the Nifty 50 shares." })];
    const best = p.after.filter((a) => a.luck != null), clear = best.filter((a) => a.luck >= 3), worse = best.filter((a) => a.luck <= -3);
    const verdict = clear.length ? "Better than an ordinary day" : worse.length ? "Worse than an ordinary day" : "No clear difference from an ordinary day";
    const list = (rows) => make("table", {}, make("thead", {}, make("tr", {}, ...["Sold after", "Average after it", "Any day", "Ended higher"].map((t) => make("th", { scope: "col", textContent: t })))), make("tbody", {}, ...rows));
    return [
      make("h2", { textContent: verdict }),
      make("p", { textContent: `It became true ${times(p.times)} in ${p.shares} Nifty 50 shares, ${day(p.from)} to ${day(p.to)}. Bought at the next morning’s open and sold at a later close, before charges:` }),
      make("div", { className: "wide" }, list(p.after.map((a) => make("tr", {}, make("td", { textContent: `${a.days} trading ${a.days === 1 ? "day" : "days"}` }), make("td", { textContent: percent(a.average) }), make("td", { textContent: percent(a.usual) }), make("td", { textContent: a.won == null ? "–" : `${Math.round(100 * a.won)}%` }))))),
      make("p", { className: "soft", textContent: `“Any day” is the average of buying on every day. A difference only counts here when it is at least three times what luck usually makes. You have checked ${p.tried} different ${p.tried === 1 ? "scan" : "scans"}, and the more you check, the more easily luck looks good. These are the shares in the Nifty 50 today, so the ones that fell out are missing and every number is flattered. A trade in shares also costs about 0.25% in charges.` }),
    ];
  }

  // Messages of the app

  link = Link("/scanner/live", {
    message(message) {
      if (message.problem) { say(message.problem); checking = false; saving = ""; if (parts.length) drawResult(); return; }
      if (message.ready) {
        setup = message;
        setup.parts.values.find((v) => v.id === "price").name = "Price";
        say("");
        drawTableHead(); drawParts(); drawResult();
        if (share) send({ type: "pick", symbol: share, size });
      }
      if (message.lists) {
        saved = message;
        if (view.kind === "list" && !saved.lists[view.id]) view = { kind: "group", id: "Nifty 50 shares" };
        drawLists();
        if (saving) { const made = saved.mine.find((s) => s.name === saving); saving = ""; if (made) { $("name").value = ""; open({ kind: "scan", id: made.id }); scrollTo({ top: 0, behavior: "smooth" }); } }
      }
      if (message.groups) { groups = message.groups; names = message.names; }
      if (message.live) live = message.live;
      if (message.matches) drawMatches(message.matches);
      if (message.draft) { draft = message.draft; drawResult(); }
      if (message.past) { past = message.past; checking = false; drawResult(); }
      if (message.picture?.symbol === share && message.picture.size === size) { picture = message.picture; drawPicture(); }
      draw(Boolean(message.ready || message.lists || message.groups));
    },
    back: () => { say(""); },
    stopped: () => { say("The app has stopped, so this page is frozen. Start the app again."); problemUntil = Infinity; },
    silent: () => { say("The app is not answering, so what you see may be old. Trying again."); problemUntil = Infinity; },
  });
}
