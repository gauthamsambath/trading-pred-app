"use strict";
/* Make a rule, test it on past days, save it. The app on this computer decides everything. */
{
  const $ = (id) => document.getElementById(id);
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const number = (v) => Math.abs(Math.round(v)).toLocaleString("en-IN");
  const rupees = (v) => `${Math.round(v) === 0 ? "" : v < 0 ? "−" : "+"}₹${number(v)}`;
  const tone = (v) => (Math.round(v) > 0 ? "gain" : Math.round(v) < 0 ? "loss" : "");
  const percent = (v) => `${Math.round(100 * v)}%`;
  const date = (text) => new Date(`${text}T00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const NUMBERS = ["confirm", "most", "stop", "target", "trail", "trail_after", "hold"], TICKS = ["flip", "average"];
  const SIDE_TEXT = {
    both: "Write the conditions for the call. The put is bought when everything is the other way round.",
    call: "Buys only when the conditions are true, and never a put.",
    put: "Buys only puts, so write conditions for a falling market.",
  };
  const WHY = { stop: "Stop", target: "Target", time: "Time was up", rule: "Rule said sell", close: "3:29 pm" };
  let socket, setup, state = {}, rule, name = "", picked = "", report = null, tested = "", busy = false, saved = "", savedAs = "", words = null, wait = 0;

  // Times are kept as the minute of the day that ends at them.
  const OPEN = 9 * 60 + 15;
  const toTime = (bar) => { const m = OPEN + bar + 1; return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; };
  const toBar = (text) => { const [h, m] = text.split(":").map(Number); return text ? h * 60 + m - OPEN - 1 : null; };
  const typed = (node) => { const text = node.value.trim().replace(/,/g, ""); return text === "" ? null : Number.isFinite(Number(text)) ? Number(text) : text; };

  function say(text) { $("notice").textContent = text; $("notice").hidden = !text; }
  function send(action) {
    if (socket.readyState === WebSocket.OPEN) { socket.send(JSON.stringify(action)); return true; }
    say("The app is not running. Start it and try again.");
    return false;
  }
  const same = () => JSON.stringify({ ...rule, name: "", id: "" });

  // The form

  function open(values, about, seen) {
    rule = structuredClone(values);
    name = "";
    report = null; saved = values.id || "";
    savedAs = same();
    if (saved) name = values.name;
    $("about").textContent = about ? `${about}${seen ? " Its results here flatter it, because it was picked after a look at these same days." : ""}` : "";
    $("about").hidden = !about;
    for (const key of NUMBERS) $(key).value = rule[key] ?? "";
    for (const key of TICKS) $(key).checked = rule[key];
    $("first").value = toTime(rule.first);
    $("last").value = toTime(rule.last);
    drawStrike(); drawUnit();
    redraw();
    drawResult();
  }

  function changed() {
    for (const button of $("side").children) button.setAttribute("aria-pressed", button.dataset.side === rule.side);
    $("sideText").textContent = SIDE_TEXT[rule.side];
    clearTimeout(wait);
    wait = setTimeout(() => send({ type: "words", rule }), 150);
    if (report) drawResult();
  }

  // The conditions. Each card changes its own part of the rule and then draws the list again.

  const redraw = () => { drawParts(); changed(); };
  const typedBox = (label, title, get, set, after) => {
    const box = make("input", { inputMode: "decimal", ariaLabel: label, title });
    box.value = get() ?? "";
    box.oninput = () => { set(typed(box)); changed(); };
    if (after) box.onchange = after;
    return box;
  };
  const chooser = (label, options, value, set) => {
    const box = make("select", { ariaLabel: label }, ...options.map((o) => make("option", { value: o.id, textContent: o.name })));
    box.value = value;
    box.onchange = () => { set(options.find((o) => String(o.id) === box.value).id); redraw(); };
    return box;
  };
  const small = (textContent, title, onclick) => make("button", { type: "button", textContent, title, onclick });

  function ready(part, kind) {
    const line = make("p", { className: "line" });
    for (const piece of kind.ways.find((w) => w.id === part.way).text.split(/(\{\w+\})/)) {
      const field = kind.fields.find((f) => `{${f.id}}` === piece);
      if (!field) { line.append(piece); continue; }
      const label = `${kind.name}: ${field.unit || field.id}`;
      const set = (v) => { part[field.id] = v; };
      line.append(field.choices.length
        ? chooser(label, field.choices.map((v) => ({ id: v, name: v })), part[field.id], set)
        : typedBox(label, `${field.low} to ${field.high}`, () => part[field.id], set));
    }
    return line;
  }

  // Comparing any two values

  const valueOf = (id) => setup.parts.values.find((v) => v.id === id);
  function fresh(given, like) {
    if (given.id === "number") return { id: "number", value: given.value ?? 0 };
    const kind = valueOf(given.id), value = { id: kind.id };
    if (kind.lines.length) value.line = given.line || kind.lines[0].id;
    for (const s of kind.settings) value[s.id] = given[s.id] ?? s.usual;
    return kind.daily ? value : { ...value, candle: like?.candle ?? 5, style: like?.style ?? "usual", back: 0 };
  }
  const opened = new WeakSet(); // the values whose less usual settings are shown
  const only = (value) => ({ of: [value], signs: [] });
  function comparison(id) {
    const { start } = valueOf(id), left = fresh({ id });
    return { what: "compare", left: only(left), is: start.is, right: only(fresh(start.with, left)) };
  }

  /* MACD against its own signal line means the same MACD on both sides, so they change together. */
  function setAll(part, value, key, v) {
    const old = value[key];
    for (const other of [...part.left.of, ...part.right.of]) {
      if (other[key] === old && (other.id === value.id || key === "candle" || key === "style")) other[key] = v;
    }
  }

  function valueBox(part, side, place, title) {
    const value = part[side].of[place], put = (v) => { part[side].of[place] = v; };
    const pick = make("select", { ariaLabel: title }, make("option", { value: "number", textContent: "A number" }));
    for (const group of new Set(setup.parts.values.map((v) => v.group))) {
      pick.append(make("optgroup", { label: group }, ...setup.parts.values.filter((v) => v.group === group).map((v) => make("option", { value: v.id, textContent: v.name }))));
    }
    pick.value = value.id;
    pick.onchange = () => { put(fresh({ id: pick.value }, value.candle ? value : part.left.of[0])); redraw(); };
    const box = make("span", { className: "value" }, pick);
    if (value.id === "number") { box.append(typedBox(`${title}: number`, "", () => value.value, (v) => { value.value = v; })); return box; }
    const kind = valueOf(value.id);
    if (kind.lines.length) box.append(chooser(`${kind.name}: which line`, kind.lines, value.line, (v) => { value.line = v; }));
    for (const s of kind.settings) box.append(make("label", {}, `${s.name} `, typedBox(`${kind.name}: ${s.name}`, `${s.low} to ${s.high}`, () => value[s.id], (v) => setAll(part, value, s.id, v), () => redraw())));
    if (!kind.daily) {
      const sizes = setup.parts.sizes.map((o) => ({ ...o, name: `${o.name} candles` }));
      box.append(chooser(`${kind.name}: candle size`, sizes, value.candle, (v) => setAll(part, value, "candle", v)));
      if (value.style === "usual" && value.back === 0 && !opened.has(value)) {
        box.append(small("More", "Heikin Ashi candles, or an earlier candle", () => { opened.add(value); drawParts(); }));
      } else {
        box.append(chooser(`${kind.name}: kind of candle`, setup.parts.styles, value.style, (v) => setAll(part, value, "style", v)));
        box.append(make("label", {}, typedBox(`${kind.name}: candles earlier`, "0 is the newest finished candle", () => value.back, (v) => { value.back = v; }), " candles earlier"));
      }
    }
    return box;
  }

  function compareBox(part) {
    const box = make("div", { className: "compare" });
    for (const side of ["left", "right"]) {
      if (side === "right") box.append(chooser("How they compare", setup.parts.is, part.is, (v) => { part.is = v; }));
      const sum = part[side], group = make("div", { className: "sum" });
      sum.of.forEach((_, place) => {
        const row = make("div", { className: "term" });
        if (place) row.append(chooser("Sum", setup.parts.signs, sum.signs[place - 1], (v) => { sum.signs[place - 1] = v; }));
        row.append(valueBox(part, side, place, `${side === "left" ? "First" : "Second"} side, value ${place + 1}`));
        if (place) row.append(small("✕", "Take this value out", () => { sum.of.splice(place, 1); sum.signs.splice(place - 1, 1); redraw(); }));
        group.append(row);
      });
      if (sum.of.length < setup.parts.most_values) group.append(small("Add + − × ÷", "Add, subtract, multiply or divide by another value. Worked out from top to bottom.", () => { sum.of.push({ id: "number", value: 1 }); sum.signs.push("*"); redraw(); }));
      box.append(group);
    }
    return box;
  }

  function patternBox(part) {
    const names = setup.parts.patterns.flatMap((p) => [{ id: `${p.id} up`, name: p.up }, ...(p.down ? [{ id: `${p.id} down`, name: p.down }] : [])]);
    return make("p", { className: "line" }, "A ",
      chooser("Pattern", names, `${part.pattern} ${part.way}`, (v) => { [part.pattern, part.way] = v.split(" "); }), " has just formed on ",
      chooser("Candle size", setup.parts.sizes.map((o) => ({ ...o, name: `${o.name} candles` })), part.candle, (v) => { part.candle = v; }), " ",
      chooser("Kind of candle", setup.parts.styles, part.style, (v) => { part.style = v; }));
  }

  /* The same part the other way round, or null when it has no other way. */
  function opposite(part) {
    const other = structuredClone(part);
    if (part.what === "compare") {
      const [way, rest] = part.is.startsWith("crosses") ? ["crosses_", part.is.slice(8)] : ["", part.is];
      other.is = way + (rest === "above" ? "below" : "above");
    } else if (part.what === "candlestick") {
      if (!setup.parts.patterns.find((p) => p.id === part.pattern).down) return null;
      other.way = part.way === "up" ? "down" : "up";
    } else if (part.what !== "any") other.way = setup.conditions.find((c) => c.id === part.what).ways.find((w) => w.id !== part.way).id;
    else return null;
    return other;
  }

  function named(part) {
    if (part.what === "compare") return ["Comparison", part.left.of.concat(part.right.of).map((v) => v.id !== "number" && valueOf(v.id).help).filter(Boolean).join(" ")];
    if (part.what === "candlestick") return ["Candlestick pattern", "True for one minute, when the candle that completes it ends."];
    const kind = setup.conditions.find((c) => c.id === part.what);
    return [kind.name, kind.help];
  }

  function card(list, place, inGroup) {
    const part = list[place];
    const remove = () => { list.splice(place, 1); redraw(); };
    if (part.what === "any") {
      const inside = make("div", {}, ...part.of.map((_, n) => card(part.of, n, true)));
      const ungroup = () => { list.splice(place, 1, ...part.of); redraw(); };
      return make("div", { className: "group" }, make("div", { className: "head" }, make("b", { textContent: "At least one of these" }), make("span", {}, small("All of them", "Take the group apart, so that every one must be true", ungroup), small("Remove", "Remove the whole group", remove))),
        inside, part.of.length < setup.parts.most_alternatives ? adder("Add another one to this group", part.of) : "");
    }
    const [name, help] = named(part), other = opposite(part), tools = make("span", {});
    if (other) tools.append(small("Other way", "Turn this condition round", () => { list[place] = other; redraw(); }));
    if (!inGroup) tools.append(small("Or…", "Make a group with this condition, of which one is enough", () => { list[place] = { what: "any", of: [part] }; redraw(); }));
    if (other && list === rule.when) tools.append(small("Sell on the opposite", "Add the opposite of this condition to when to sell", () => { rule.sell.push(other); redraw(); }));
    const last = small("Remove", `Remove ${name}`, remove);
    last.ariaLabel = `Remove ${name}`;
    tools.append(last);
    const body = part.what === "compare" ? compareBox(part) : part.what === "candlestick" ? patternBox(part) : ready(part, setup.conditions.find((c) => c.id === part.what));
    return make("div", { className: "part" }, make("div", { className: "head" }, make("b", { textContent: name }), tools), body, help ? make("small", { textContent: help }) : "");
  }

  function adder(title, list) {
    const box = make("select", { ariaLabel: title }, make("option", { value: "", textContent: title }));
    const group = (label, rows) => box.append(make("optgroup", { label }, ...rows.map(([value, textContent]) => make("option", { value, textContent }))));
    group("Your own", [["compare", "Compare any two values"], ["candlestick", "Candlestick pattern"]]);
    for (const name of new Set(setup.conditions.map((c) => c.group))) group(name, setup.conditions.filter((c) => c.group === name).map((c) => [c.id, c.name]));
    for (const name of new Set(setup.parts.values.map((v) => v.group))) group(`Compare: ${name}`, setup.parts.values.filter((v) => v.group === name).map((v) => [`=${v.id}`, v.name]));
    box.onchange = () => {
      const kind = setup.conditions.find((c) => c.id === box.value);
      if (box.value === "compare") list.push(comparison("price"));
      else if (box.value === "candlestick") list.push({ what: "candlestick", pattern: "engulfing", way: "up", candle: 5, style: "usual" });
      else if (kind) list.push({ what: kind.id, way: kind.ways[0].id, ...Object.fromEntries(kind.fields.map((f) => [f.id, f.usual])) });
      else list.push(comparison(box.value.slice(1)));
      redraw();
    };
    return box;
  }

  function drawParts() {
    for (const key of ["when", "sell"]) {
      rule[key] = rule[key].filter((part) => part.what !== "any" || part.of.length);
      $(key).replaceChildren(...rule[key].map((_, place) => card(rule[key], place, false)));
    }
    $("add").replaceChildren(adder("Add a condition", rule.when));
    $("addSell").replaceChildren(adder("Add a condition for selling", rule.sell));
    $("sellText").hidden = !rule.sell.length;
  }

  function drawStrike() {
    $("strike").value = !rule.strike ? "app" : rule.strike.by === "price" ? "price" : String(rule.strike.place);
    $("strikePrice").hidden = rule.strike?.by !== "price";
    if (rule.strike?.by === "price") $("price").value = rule.strike.price ?? "";
  }
  $("strike").onchange = () => {
    const v = $("strike").value;
    rule.strike = v === "app" ? null : v === "price" ? { by: "price", price: 150 } : { by: "place", place: Number(v) };
    drawStrike(); changed();
  };
  $("price").oninput = () => { rule.strike.price = typed($("price")); changed(); };
  const UNIT = { points: "points", percent: "%" };
  function drawUnit() {
    for (const button of $("unit").children) button.setAttribute("aria-pressed", button.dataset.unit === rule.unit);
    for (const node of document.querySelectorAll(".unit")) node.textContent = UNIT[rule.unit];
  }
  $("unit").onclick = (event) => { if (event.target.dataset.unit) { rule.unit = event.target.dataset.unit; drawUnit(); changed(); } };

  function drawWords(message) {
    const box = $("words");
    words = message.words ?? null;
    if (message.unfinished) box.replaceChildren(make("p", { className: "error", textContent: message.unfinished }));
    else {
      const { call, put, time, sell, strike } = message.words;
      const lines = [["Buys a call when", call && `${call}.`], ["Buys a put when", put && `${put}.`], ["Takes", strike], ["Time:", time], ["Sells", sell]];
      box.replaceChildren(...lines.filter(([, text]) => text).map(([title, text]) => make("p", {}, make("b", { textContent: `${title} ` }), text)));
    }
    $("test").disabled = busy || !words;
  }

  $("side").onclick = (event) => { if (event.target.dataset.side) { rule.side = event.target.dataset.side; changed(); } };
  for (const key of NUMBERS) $(key).oninput = () => { rule[key] = typed($(key)); changed(); };
  for (const key of TICKS) $(key).onchange = () => { rule[key] = $(key).checked; changed(); };
  for (const key of ["first", "last"]) $(key).oninput = () => { rule[key] = toBar($(key).value); changed(); };
  for (const key of ["since", "until"]) $(key).oninput = () => { if (report) drawResult(); };
  // No dates is the usual test: the older days first, and the newest ones kept for a second look.
  const period = () => { const days = [$("since").value || null, $("until").value || null]; return days[0] || days[1] ? days : null; };
  const asked = () => same() + JSON.stringify(period());
  $("rule").onsubmit = (event) => { event.preventDefault(); if (words) test(false); };

  function test(newest) {
    if (newest) $("since").value = $("until").value = "";
    if (busy || !send({ type: "test", rule, newest, period: period() })) return;
    busy = true; tested = asked();
    say("");
    drawProgress({});
    $("test").disabled = true;
  }

  // The result

  function drawProgress({ done, count }) {
    const text = count ? `Getting the past days ready: ${done.toLocaleString("en-IN")} of ${count.toLocaleString("en-IN")}. The first time takes a few minutes, later ones a few seconds.` : "Testing.";
    $("result").replaceChildren(make("h2", { textContent: "Testing" }), make("p", { textContent: text }), count ? make("progress", { max: count, value: done, ariaLabel: "Days ready" }) : "");
  }

  function drawResult() {
    const box = $("result");
    if (busy) return;
    if (!report) {
      box.replaceChildren(
        make("h2", { textContent: "How to begin" }),
        make("ol", {}, ...[
          "Pick an example and press Test on past years. See what a rule looks like and how it did.",
          "Change one thing, such as the time or the stop, and test again.",
          `When a rule passes the first look, check it once on ${setup.limits.newest}. Those days are kept apart, so that they can surprise you.`,
          "Save it. It then appears in both model lists, trades on paper and works in the replay.",
        ].map((textContent) => make("li", { textContent, style: "display: list-item" }))),
        make("p", { className: "soft", textContent: "Most rules lose money, also the famous ones. Finding that out here costs nothing." }),
      );
      box.querySelector("ol").style.paddingLeft = "20px";
      return;
    }
    const r = report, old = asked() !== tested, t = r.trade;
    const tries = `You have tested ${state.tested.older} different rule${state.tested.older === 1 ? "" : "s"} here. Before this page, about ${state.earlier.toLocaleString("en-IN")} were tried on the same days in this project. The more you try, the more easily a useless one looks good.`;
    const nodes = [
      old ? make("p", { className: "old", textContent: "You have changed the rule or the dates since this test." }) : "",
      make("div", {}, make("p", { className: "soft", textContent: r.from ? `${r.own_dates ? "Your dates" : r.newest ? "The newest days" : "The older days"}, ${date(r.from)} to ${date(r.to)}` : "No days" }), make("h2", { textContent: r.verdict.title }), make("p", { textContent: r.verdict.text })),
      make("ul", {}, ...r.checks.map((c) => make("li", {}, make("b", { className: c.passed ? "gain" : "loss", textContent: c.passed ? "✓" : "✕", ariaLabel: c.passed ? "Passed:" : "Missed:" }), c.text))),
    ];
    if (r.trades) {
      nodes.push(
        make("div", { className: "wide" }, table(["", "One lot each time"], [
          ["All trades, after charges", money(r.one_lot)],
          ["Without the best 5 trades", money(r.without_best)],
          ["If every price is 1 point worse", money(r.wide)],
          ["Trades, and how many won", `${r.trades.toLocaleString("en-IN")}, ${percent(r.won)}`],
        ])),
        make("div", {}, make("h3", { textContent: "One lot of every trade, added up" }), plot(r.line)),
        make("div", {}, make("h3", { textContent: `With your money rules, ₹${number(r.capital)} at the start of each year` }), make("div", { className: "wide" }, table(
          ["Year", "Trades", "One lot made", `₹${number(r.capital)} became`, "Biggest fall", "Most lots"],
          r.years.map((y) => [y.year, y.trades, money(y.one_lot), make("b", { className: tone(y.end - r.capital), textContent: `₹${number(y.end)}` }), percent(y.fall), y.lots]),
        )), make("p", { className: "soft", textContent: `As many lots as the money buys. ${r.years.reduce((sum, y) => sum + y.limits, 0)} days ended at the 10% loss limit.${r.years.some((y) => y.broke) ? " In at least one year it was left with too little for the option it wanted." : ""}` })),
        make("details", { open: details.average, ontoggle: (e) => { details.average = e.target.open; } }, make("summary", { textContent: "What a trade is like" }), make("div", { className: "wide" }, table(["", "One lot, after charges"], [
          ["Average of all trades", money(t.usual)],
          ["Average win", maybe(t.win, money)],
          ["Average loss", maybe(t.loss, money)],
          ["Biggest win", maybe(t.best, money)],
          ["Biggest loss", maybe(t.worst, money)],
          ["Won for every ₹1 lost", maybe(t.per_rupee_lost, (v) => `₹${v.toFixed(2)}`)],
          ["Most wins in a row", t.wins_in_a_row],
          ["Most losses in a row", t.losses_in_a_row],
          ["Biggest fall from a high", money(-t.fall)],
          ["Winners held, on average", maybe(t.minutes_won, minutes)],
          ["Losers held, on average", maybe(t.minutes_lost, minutes)],
        ])), make("div", { className: "wide" }, table(["", "Trades", "One lot made"], [
          ...t.sides.map(([count, total], side) => [side ? "Puts" : "Calls", number(count), money(total)]),
          ...Object.entries(t.why).map(([why, [count, total]]) => [`Sold: ${WHY[why]}`, number(count), money(total)]),
        ]))),
        make("details", { open: details.trades, ontoggle: (e) => { details.trades = e.target.open; } }, make("summary", { textContent: `All ${number(r.trades)} trades` }), list(r)),
      );
    }
    nodes.push(make("p", { className: "soft", textContent: tries }), next(old));
    box.replaceChildren(...nodes);
  }

  const details = { average: false, trades: false }; // which parts of the result are open
  const maybe = (v, write) => (v == null ? "–" : write(v));
  const minutes = (v) => `${Math.round(v)} min`;
  const option = (t) => `${t.side === "call" ? "Call" : "Put"} ${number(t.strike)}`;

  /* Every trade, newest first. Long lists are shown in parts, because they can have thousands. */
  function list(r) {
    const rows = r.all.slice().reverse(), box = make("div", { className: "wide" });
    const more = small("Show more", "Show 100 more trades", () => { count += 100; draw(); });
    let count = 12;
    const draw = () => {
      more.hidden = count >= rows.length;
      box.replaceChildren(table(["Day", "Time", "Option", "Paid, sold", "Why", "One lot", ""], rows.slice(0, count).map((t) => [
        date(t.day), `${t.from}–${t.to}`, option(t), `${t.paid.toFixed(1)}, ${t.got.toFixed(1)}`, WHY[t.why], money(t.rupees),
        small("Chart", "See this trade on the chart", () => look(t, Boolean(r.wide_strikes))),
      ])));
    };
    draw();
    return make("div", {}, make("div", { className: "next" }, small("Download the list", "A file that opens in Excel", () => download(r.all))), box, more);
  }

  function download(rows) {
    let total = 0;
    const heads = ["Day", "Signal at", "Sold at", "Option", "Strike", "Paid", "Sold for", "Why sold", "One lot after charges (Rs)", "Added up (Rs)"];
    const lines = rows.map((t) => { total += t.rupees; return [t.day, t.from, t.to, t.side, t.strike, t.paid.toFixed(2), t.got.toFixed(2), WHY[t.why], t.rupees.toFixed(2), total.toFixed(2)]; });
    const link = make("a", { href: URL.createObjectURL(new Blob([[heads, ...lines].map((line) => line.join(",")).join("\r\n")], { type: "text/csv" })), download: `trades ${rows[0].day} to ${rows.at(-1).day}.csv` });
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
  }

  let looking = null;
  function look(trade, wide) {
    looking = trade;
    if (!send({ type: "look", day: trade.day, side: trade.side, option: trade.option, wide })) return;
    $("lookTitle").textContent = `${date(trade.day)}, ${option(trade)}`;
    $("lookText").replaceChildren(`Signal at ${trade.from}, bought at ₹${trade.paid.toFixed(1)}. Sold at ${trade.to} for ₹${trade.got.toFixed(1)}: ${WHY[trade.why]}. One lot made `, money(trade.rupees), ".");
    $("lookName").textContent = option(trade);
    if (!$("look").open) $("look").showModal();
  }
  $("lookClose").onclick = () => $("look").close();
  $("look").onclose = () => { looking = null; TradeChart.clear(); };

  function next(old) {
    const box = make("div", { className: "next" });
    if (old) return box;
    if (!report.newest) box.append(
      make("button", { type: "button", className: "main", textContent: `Check it on ${setup.limits.newest}`, onclick: () => test(true) }),
      make("p", { className: "soft", textContent: `Best kept for a rule you believe in. If you keep changing a rule until ${setup.limits.newest} looks good too, that check is worth nothing. You have checked ${state.tested.newest} so far.` }),
    );
    if (saved && same() === savedAs) {
      const mine = state.rules.find((r) => r.id === saved);
      box.append(make("p", { textContent: `Saved as ${mine ? mine.rule.name : name}.` }), use(saved));
      return box;
    }
    const field = make("input", { value: name, maxLength: 40, placeholder: "Name of the rule", ariaLabel: "Name of the rule", oninput: () => { name = field.value; } });
    box.append(make("form", { className: "save", onsubmit: (event) => { event.preventDefault(); send({ type: "save", rule: { ...rule, name: field.value } }); } }, field, make("button", { textContent: "Save" })));
    return box;
  }

  function use(id) {
    if (!setup.can_use) return make("span", { className: "soft", textContent: "To trade it on paper, choose it in both model lists of the live app or the replay." });
    return make("button", { type: "button", textContent: "Use for paper trades", onclick: () => send({ type: "use", id }) });
  }

  const money = (v) => make("b", { className: tone(v), textContent: rupees(v) });
  function table(heads, rows) {
    return make("table", {}, make("thead", {}, make("tr", {}, ...heads.map((textContent) => make("th", { textContent, scope: "col" })))), make("tbody", {}, ...rows.map((row) => make("tr", {}, ...row.map((cell) => make("td", {}, cell instanceof Node ? cell : String(cell)))))));
  }

  /* One line, with the value and day under the pointer. The table of years below has the numbers. */
  function plot(line) {
    const W = 600, H = 190, LEFT = 74, TOP = 12, BOTTOM = 24;
    const svg = (tag, attributes, text = "") => { const n = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attributes)) n.setAttribute(k, v); n.textContent = text; return n; };
    const values = line.map(([, v]) => v);
    const low = Math.min(0, ...values), high = Math.max(0, ...values), span = high - low || 1;
    const x = (n) => LEFT + (n / Math.max(line.length - 1, 1)) * (W - LEFT - 8);
    const y = (v) => TOP + ((high - v) / span) * (H - TOP - BOTTOM);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Running total, ending at ${rupees(values.at(-1))}` });
    for (const v of new Set([high, 0, low])) {
      if (v && Math.abs(y(v) - y(0)) < 16) continue;
      root.append(svg("line", { class: v ? "grid" : "zero", x1: LEFT, x2: W - 8, y1: y(v), y2: y(v) }), svg("text", { x: LEFT - 8, y: y(v) + 4, "text-anchor": "end" }, v ? rupees(v) : "0"));
    }
    let year = "";
    line.forEach(([day], n) => {
      if (day.slice(0, 4) === year) return;
      year = day.slice(0, 4);
      root.append(svg("text", { x: x(n), y: H - 6 }, year));
    });
    root.append(svg("path", { class: "path", d: line.map(([, v], n) => `${n ? "L" : "M"}${x(n).toFixed(1)} ${y(v).toFixed(1)}`).join("") }));
    const cross = svg("line", { class: "cross", y1: TOP, y2: H - BOTTOM }), dot = svg("circle", { class: "dot", r: 5 });
    const tip = make("div", { className: "tip", hidden: true });
    const box = make("div", { className: "plot" }, root, tip);
    root.onpointermove = (event) => {
      const place = new DOMPoint(event.clientX, event.clientY).matrixTransform(root.getScreenCTM().inverse()).x;
      const n = Math.min(Math.max(Math.round(((place - LEFT) / (W - LEFT - 8)) * (line.length - 1)), 0), line.length - 1);
      cross.setAttribute("x1", x(n)); cross.setAttribute("x2", x(n));
      dot.setAttribute("cx", x(n)); dot.setAttribute("cy", y(line[n][1]));
      root.append(cross, dot);
      tip.textContent = `${date(line[n][0])}: ${rupees(line[n][1])}`;
      tip.hidden = false;
      const at = root.getScreenCTM(), left = x(n) * at.a + at.e - box.getBoundingClientRect().left;
      if (left > box.clientWidth / 2) { tip.style.left = ""; tip.style.right = `${box.clientWidth - left + 12}px`; }
      else { tip.style.right = ""; tip.style.left = `${left + 12}px`; }
    };
    root.onpointerleave = () => { tip.hidden = true; cross.remove(); dot.remove(); };
    return box;
  }

  // Your saved rules

  function drawSaved() {
    $("mine").hidden = !state.rules.length;
    $("saved").replaceChildren(...state.rules.map((r) => {
      const remove = make("button", { type: "button", textContent: "Remove", ariaLabel: `Remove ${r.rule.name}` });
      remove.onclick = () => {
        if (remove.dataset.sure) send({ type: "remove", id: r.id });
        else { remove.dataset.sure = "yes"; remove.textContent = "Really remove?"; setTimeout(() => { delete remove.dataset.sure; remove.textContent = "Remove"; }, 4000); }
      };
      const about = Object.entries(r.words).filter(([key]) => key === "call" || key === "put").map(([key, text]) => `${key === "call" ? "Call" : "Put"}: ${text}.`).join(" ");
      return make("li", {}, make("span", {}, make("b", { textContent: r.rule.name }), about, state.running.includes(r.id) ? make("em", { textContent: "Runs on its own paper account while the app is open." }) : ""), runs(r.id), make("button", { type: "button", textContent: "Open", onclick: () => { press(""); open(r.rule); } }), setup.can_use ? use(r.id) : "", remove);
    }));
  }

  function runs(id) {
    const on = state.running.includes(id);
    return make("button", { type: "button", textContent: on ? "Stop" : "Run on paper", title: on ? "It buys nothing more, and sells what it holds by its own conditions" : "It trades by itself on a paper account of its own, next to your other rules", onclick: () => send({ type: "run", id, on: !on }) });
  }

  function press(which) {
    picked = which;
    for (const button of $("examples").children) button.setAttribute("aria-pressed", button.textContent === picked);
  }

  function drawSetup() {
    $("examples").replaceChildren(...setup.examples.map((e) => make("button", { type: "button", textContent: e.rule.name, onclick: () => { if (busy) return; press(e.rule.name); open(e.rule, e.about, e.seen); } })));
  }

  // A rule from the indicators on the price chart

  const two = (id) => ([a, b]) => ({ id, settings: { length: a }, with: b && { id, length: b } });
  const ON_CHART = {
    MA: two("sma"), EMA: two("ema"),
    BOLL: ([length, times]) => ({ id: "bollinger", settings: { length, times } }),
    SUPERTREND: ([length, times]) => ({ id: "supertrend", settings: { length, times } }),
    SAR: ([, step, most]) => ({ id: "sar", settings: { step, most } }),
    PIVOTS: () => ({ id: "pivots", settings: {} }),
    RSI: ([length]) => ({ id: "rsi", settings: { length } }),
    MACD: ([fast, slow, signal]) => ({ id: "macd", settings: { fast, slow, signal } }),
    STOCH: ([length, smooth, signal]) => ({ id: "stochastic", settings: { length, smooth, signal } }),
    ADX: ([length]) => ({ id: "adx", settings: { length } }),
    ATR: ([length]) => ({ id: "atr", settings: { length } }),
    CCI: ([length]) => ({ id: "cci", settings: { length } }),
  };
  function fromChart() {
    if (!location.hash.startsWith("#chart=")) return false;
    let chart;
    try { chart = JSON.parse(decodeURIComponent(location.hash.slice(7))); } catch { return false; }
    history.replaceState(null, "", location.pathname); // so that a reload does not undo your changes
    const sizes = setup.parts.sizes.map((s) => s.id);
    const candle = sizes.reduce((best, size) => (Math.abs(size - chart.minutes) < Math.abs(best - chart.minutes) ? size : best));
    const when = [], skipped = [];
    for (const [name, numbers] of Object.entries(chart.indicators || {})) {
      const found = ON_CHART[name]?.(numbers);
      if (!found || when.length === 8) { if (name !== "VOL") skipped.push(name); continue; }
      const part = comparison(found.id);
      if (found.with) { part.is = "crosses_above"; part.right = only(fresh(found.with, part.left.of[0])); }
      for (const value of [...part.left.of, ...part.right.of]) {
        if (value.id === found.id && !(found.with && value === part.right.of[0])) Object.assign(value, found.settings);
        if (value.candle) { value.candle = candle; value.style = chart.heikin ? "heikin" : "usual"; }
      }
      // Two crossings hardly ever come in the same minute, so only the first one has to cross.
      if (when.some((p) => p.is.startsWith("crosses"))) part.is = part.is.replace("crosses_", "");
      when.push(part);
    }
    if (!when.length) { say("None of the indicators on the chart can be used in a rule. Here is an example instead."); return false; }
    const about = `Made from the indicators on your chart, on ${setup.parts.sizes.find((s) => s.id === candle).name} candles. Each one starts with its usual meaning, so change what you meant differently.${candle === chart.minutes ? "" : " Rules do not have the size of your chart’s candles, so this is the nearest."}${skipped.length ? ` Left out: ${skipped.join(", ")}.` : ""}`;
    press("");
    open({ ...structuredClone(setup.examples[0].rule), when, first: 15, last: 330 }, about);
    return true;
  }

  function connect() {
    socket = new WebSocket(`ws://${location.host}/rules/live`);
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.rules) { state = message; }
      if (message.conditions) {
        const first = !setup;
        setup = message;
        say(""); busy = false;
        $("dayText").textContent = `Leave both empty for the usual test: everything before ${setup.limits.newest} first, and ${setup.limits.newest} for a second check. Trying dates until one set looks good proves nothing.`;
        drawSetup();
        if (first && fromChart()) { /* opened from the price chart */ }
        else if (first) { press(setup.examples[0].rule.name); open(setup.examples[0].rule, setup.examples[0].about, setup.examples[0].seen); }
        else { press(picked); drawResult(); $("test").disabled = !words; }
      }
      if (message.rules) drawSaved();
      if (message.chart && looking) TradeChart.draw(message.chart, looking);
      if (message.problem) {
        $("look").close();
        say(message.problem);
        if (busy) { busy = false; drawResult(); $("test").disabled = !words; }
      }
      if (message.progress) drawProgress(message.progress);
      if (message.unfinished || (message.words && !message.report)) drawWords(message);
      if (message.report) { report = message.report; busy = false; $("test").disabled = !words; drawResult(); }
      if (message.saved) { say(""); saved = message.saved; savedAs = same(); drawResult(); }
      if (message.used) say("Chosen in both model lists. Auto mode decides whether it trades by itself.");
    };
    socket.onclose = () => { say("The app has stopped, so nothing can be tested. Start it again."); $("test").disabled = true; setTimeout(connect, 2000); };
  }
  connect();
}
