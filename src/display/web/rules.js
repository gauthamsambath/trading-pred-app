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
  const NUMBERS = ["confirm", "most", "stop", "target", "trail", "hold"], TICKS = ["flip", "average"];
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
    drawParts();
    changed();
    drawResult();
  }

  function changed() {
    for (const button of $("side").children) button.setAttribute("aria-pressed", button.dataset.side === rule.side);
    $("sideText").textContent = SIDE_TEXT[rule.side];
    clearTimeout(wait);
    wait = setTimeout(() => send({ type: "words", rule }), 150);
    if (report) drawResult();
  }

  function drawParts() {
    $("when").replaceChildren(...rule.when.map((part, place) => {
      const kind = setup.conditions.find((c) => c.id === part.what);
      const line = make("p", { className: "line" });
      for (const piece of kind.ways.find((w) => w.id === part.way).text.split(/(\{\w+\})/)) {
        const field = kind.fields.find((f) => `{${f.id}}` === piece);
        if (!field) { line.append(piece); continue; }
        const label = `${kind.name}: ${field.unit || field.id}`;
        const box = field.choices.length
          ? make("select", { ariaLabel: label }, ...field.choices.map((v) => make("option", { value: v, textContent: v })))
          : make("input", { inputMode: "decimal", ariaLabel: label, title: `${field.low} to ${field.high}` });
        box.value = part[field.id];
        box.oninput = () => { part[field.id] = typed(box); changed(); };
        line.append(box);
      }
      const other = kind.ways.find((w) => w.id !== part.way);
      const turn = make("button", { type: "button", textContent: "Other way", title: "Turn this condition round", onclick: () => { part.way = other.id; drawParts(); changed(); } });
      const remove = make("button", { type: "button", textContent: "Remove", ariaLabel: `Remove ${kind.name}`, onclick: () => { rule.when.splice(place, 1); drawParts(); changed(); } });
      return make("div", { className: "part" }, make("div", { className: "head" }, make("b", { textContent: kind.name }), make("span", {}, turn, remove)), line, make("small", { textContent: kind.help }));
    }));
  }

  function drawWords(message) {
    const box = $("words");
    words = message.words ?? null;
    if (message.unfinished) box.replaceChildren(make("p", { className: "error", textContent: message.unfinished }));
    else {
      const { call, put, time, sell } = message.words;
      const lines = [["Buys a call when", call && `${call}.`], ["Buys a put when", put && `${put}.`], ["Time:", time], ["Sells", sell]];
      box.replaceChildren(...lines.filter(([, text]) => text).map(([title, text]) => make("p", {}, make("b", { textContent: `${title} ` }), text)));
    }
    $("test").disabled = busy || !words;
  }

  $("side").onclick = (event) => { if (event.target.dataset.side) { rule.side = event.target.dataset.side; changed(); } };
  for (const key of NUMBERS) $(key).oninput = () => { rule[key] = typed($(key)); changed(); };
  for (const key of TICKS) $(key).onchange = () => { rule[key] = $(key).checked; changed(); };
  for (const key of ["first", "last"]) $(key).oninput = () => { rule[key] = toBar($(key).value); changed(); };
  $("add").onchange = () => {
    const kind = setup.conditions.find((c) => c.id === $("add").value);
    rule.when.push({ what: kind.id, way: kind.ways[0].id, ...Object.fromEntries(kind.fields.map((f) => [f.id, f.usual])) });
    $("add").value = "";
    drawParts(); changed();
  };
  $("rule").onsubmit = (event) => { event.preventDefault(); if (words) test(false); };

  function test(newest) {
    if (busy || !send({ type: "test", rule, newest })) return;
    busy = true; tested = same();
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
    const r = report, old = same() !== tested;
    const tries = `You have tested ${state.tested.older} different rule${state.tested.older === 1 ? "" : "s"} here. Before this page, about ${state.earlier.toLocaleString("en-IN")} were tried on the same days in this project. The more you try, the more easily a useless one looks good.`;
    const nodes = [
      old ? make("p", { className: "old", textContent: "You have changed the rule since this test." }) : "",
      make("div", {}, make("p", { className: "soft", textContent: r.from ? `${r.newest ? "The newest days" : "The older days"}, ${date(r.from)} to ${date(r.to)}` : "No days" }), make("h2", { textContent: r.verdict.title }), make("p", { textContent: r.verdict.text })),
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
        make("details", {}, make("summary", { textContent: "The latest trades" }), make("div", { className: "wide" }, table(
          ["Day", "Time", "Option", "Paid, sold", "Why", "One lot"],
          r.latest.map((t) => [date(t.day), `${t.from}–${t.to}`, `${t.side === "call" ? "Call" : "Put"} ${number(t.strike)}`, `${t.paid.toFixed(1)}, ${t.got.toFixed(1)}`, WHY[t.why], money(t.rupees)]),
        ))),
      );
    }
    nodes.push(make("p", { className: "soft", textContent: tries }), next(old));
    box.replaceChildren(...nodes);
  }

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
      return make("li", {}, make("span", {}, make("b", { textContent: r.rule.name }), about), make("button", { type: "button", textContent: "Open", onclick: () => { press(""); open(r.rule); } }), setup.can_use ? use(r.id) : "", remove);
    }));
  }

  function press(which) {
    picked = which;
    for (const button of $("examples").children) button.setAttribute("aria-pressed", button.textContent === picked);
  }

  function drawSetup() {
    $("examples").replaceChildren(...setup.examples.map((e) => make("button", { type: "button", textContent: e.rule.name, onclick: () => { if (busy) return; press(e.rule.name); open(e.rule, e.about, e.seen); } })));
    const groups = Map.groupBy(setup.conditions, (c) => c.group);
    $("add").replaceChildren(make("option", { value: "", textContent: "Add a condition…" }), ...[...groups].map(([label, all]) => make("optgroup", { label }, ...all.map((c) => make("option", { value: c.id, textContent: c.name })))));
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
        drawSetup();
        if (first) { press(setup.examples[0].rule.name); open(setup.examples[0].rule, setup.examples[0].about, setup.examples[0].seen); }
        else { press(picked); drawResult(); $("test").disabled = !words; }
      }
      if (message.rules) drawSaved();
      if (message.problem) {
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
