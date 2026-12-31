"use strict";
/* Draws one state object. It makes no trading decisions: everything it shows is in the state,
   and everything the person does is passed to `send`. */
const View = (() => {
  const $ = (id) => document.getElementById(id);
  const SIDES = ["call", "put"];
  const MARK = { 1: ["✓", "helps"], 0: ["•", "neutral"], "-1": ["✕", "against"] };
  let state = null;
  let send = () => {};
  const open = { call: null, put: null }; // which ticket is open: "buy", "sell" or "amend"

  const number = (value, digits = 0) =>
    value == null ? "–" : value.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const price = (value) => number(value, 2);
  const rupees = (value) => `${Math.round(value) === 0 ? "" : value < 0 ? "−" : "+"}₹${number(Math.abs(Math.round(value)))}`;
  const share = (value, digits = 1) => `${value < 0 ? "−" : "+"}${number(Math.abs(value), digits)}%`;
  const percent = (v) => { const n = Math.round(v * 10) / 10; return `${n === 0 ? "" : n < 0 ? "−" : "+"}${Math.abs(n).toFixed(1)}%`; };
  const tone = (value) => (value > 0 ? "gain" : value < 0 ? "loss" : "");
  const APPS = { paper: "Paper", zerodha: "Zerodha" };
  const paper = () => state.following === "paper";
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };

  function make(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
  }

  const parts = {};
  for (const side of SIDES) {
    const p = (parts[side] = {
      name: make("span", { className: "name" }),
      premium: make("span", { className: "premium" }),
      word: make("p", { className: "word" }),
      why: make("p", { className: "why" }),
      pnl: make("p", { className: "pnl", style: "margin:0" }),
      sees: make("p", { className: "sees", textContent: "What Simple trend sees", hidden: true }),
      reasons: make("ul"),
      act: make("div", { className: "act" }),
      main: make("button", { type: "button" }),
      links: make("div", { className: "links" }),
      ticket: null,
    });
    p.word.setAttribute("aria-live", "assertive");
    p.main.onclick = () => {
      if (!paper()) ticket(side, state.position ? "sell" : "buy");
      else if (state.position) send({ type: "sell_paper" });
      else openPaper(side);
    };
    p.links.append(
      make("button", { type: "button", textContent: "Change price paid", onclick: () => ticket(side, "amend") }),
      make("button", { type: "button", textContent: "I didn’t buy", onclick: () => send({ type: "cancel" }) }),
    );
    p.act.append(p.main, p.links);
    $(side).append(make("div", { className: "top" }, p.name, p.premium), p.word, p.why, p.pnl, p.sees, p.reasons, p.act);
  }

  /* The paper window reads the option to trade from the part of its address after the #. */
  function openPaper(side) {
    const strike = side && (state.position?.strike ?? state.sides[side].strike);
    const opened = window.open(`/paper#${state.index.id}${side ? `-${side}-${strike}` : ""}-${Date.now()}`, "paper", "popup,width=1080,height=820");
    opened?.focus(); // it may already be open behind this one
  }
  $("signIn").onclick = () => window.open("/zerodha/login");
  $("openPaper").onclick = () => openPaper();

  function drawApps() {
    const apps = state.apps || [];
    $("apps").hidden = apps.length < 2;
    $("openPaper").hidden = !paper();
    const others = state.others?.length ? `Also holding: ${state.others.join(", ")}.` : "";
    $("account").hidden = !state.zerodha && !others;
    put($("account").firstElementChild, [state.zerodha?.text, others].filter(Boolean).join(" "));
    $("signIn").hidden = !state.zerodha?.sign_in;
    document.body.dataset.following = state.following || "";
    if (!$("apps").children.length) {
      $("apps").append(...apps.map((name) => make("button", { type: "button", textContent: APPS[name], onclick: () => { close(); send({ type: "follow", value: name }); } })));
    }
    apps.forEach((name, n) => $("apps").children[n].setAttribute("aria-pressed", name === state.following));
  }

  function drawIndexes() {
    const box = $("index"), choices = state.indexes, i = state.index;
    if (!box.options.length) box.append(...choices.map((c) => make("option", { value: c.id, textContent: c.name })));
    if (document.activeElement !== box || state.position) box.value = i.id;
    box.disabled = Boolean(state.position);
    box.title = state.position ? "Sell the option you hold before changing the index." : "";
    put($("chartName"), i.name);
    const title = `${state.replay ? "Replay: " : ""}${i.name} signals`;
    if (box.dataset.title !== title) { box.dataset.title = document.title = title; close(); }
  }
  $("index").onchange = () => { close(); send({ type: "index", value: $("index").value }); $("index").blur(); };

  function field(id, label, input) {
    return make("div", {}, make("label", { htmlFor: id, textContent: label }), Object.assign(input, { id }));
  }

  function ticket(side, kind) {
    close();
    const p = parts[side], s = state.sides[side], held = state.position;
    const form = make("form", { className: "ticket", noValidate: true });
    const paid = make("input", { inputMode: "decimal", autocomplete: "off" });
    const error = make("p", { className: "error", hidden: true });
    let strike, lots;
    if (kind === "buy") {
      strike = make("select");
      for (const row of s.chain) strike.append(make("option", { value: row.strike, textContent: number(row.strike), selected: row.strike === s.strike }));
      lots = make("input", { inputMode: "numeric", value: s.lots || 1, autocomplete: "off" });
      const fill = () => { paid.value = s.chain.find((row) => row.strike === +strike.value).ask.toFixed(2); };
      strike.onchange = fill;
      fill();
      form.append(field(`${side}-strike`, "Strike", strike), field(`${side}-price`, "Price you paid", paid), field(`${side}-lots`, "Lots", lots));
      if (s.status !== "BUY") form.append(make("p", { textContent: "There is no BUY signal here. You can still record a trade you made." }));
    } else {
      paid.value = (kind === "sell" ? held.bid : held.entry).toFixed(2);
      form.append(field(`${side}-price`, kind === "sell" ? "Price you sold at" : "Price you paid", paid));
    }
    const done = { buy: "Save buy", sell: "Save sale", amend: "Save price" }[kind];
    form.append(error, make("div", { className: "buttons" }, make("button", { textContent: done }), make("button", { type: "button", textContent: "Close", onclick: () => { close(); render(state); } })));
    form.onsubmit = (event) => {
      event.preventDefault();
      const value = Number(paid.value.replace(/,/g, "")), count = lots ? Number(lots.value) : 1;
      const wrong = !(value > 0) ? "Enter the price as a number above zero." : !(Number.isInteger(count) && count > 0) ? "Lots must be a whole number, 1 or more." : "";
      if (wrong) { error.textContent = wrong; error.hidden = false; return; }
      close();
      send(kind === "buy" ? { type: "buy", side, strike: +strike.value, price: value, lots: count } : { type: kind, price: value });
    };
    open[side] = kind;
    p.ticket = form;
    p.act.hidden = true;
    $(side).append(form);
    paid.focus();
    paid.select();
  }

  function close() {
    for (const side of SIDES) {
      open[side] = null;
      parts[side].ticket?.remove();
      parts[side].ticket = null;
      parts[side].act.hidden = false;
    }
  }

  function drawSide(side) {
    const s = state.sides[side], p = parts[side], held = state.position?.side === side ? state.position : null;
    if (open[side] && (state.automatic || (open[side] === "buy") !== !state.position)) close();
    $(side).dataset.status = s.status;
    put(p.name, `${side === "call" ? "Call" : "Put"} ${number(held ? held.strike : s.strike)}`);
    put(p.premium, `₹${price(held ? held.bid : s.price)}`);
    put(p.word, { OFF: "Off", WAIT: "Wait", BUY: "Buy", HOLD: "Hold", SELL: "Sell", EXIT: "Exit" }[s.status]);
    put(p.why, s.why);
    p.pnl.hidden = !held;
    if (held) p.pnl.replaceChildren(percent(held.percent), make("small", { textContent: `  ${rupees(held.rupees)} after charges, ${held.lots} ${held.lots > 1 ? "lots" : "lot"}` }));
    const reasons = held ? held.reasons : s.reasons;
    // With several models, the ticks and crosses are one model's view and not the reason to buy.
    p.sees.hidden = !state.day.asked || Boolean(held) || !reasons.length;
    const text = JSON.stringify(reasons);
    if (p.reasons.dataset.text !== text) {
      p.reasons.dataset.text = text;
      p.reasons.replaceChildren(...reasons.map((r) => {
        const icon = make("b", { textContent: MARK[r.way][0] });
        icon.setAttribute("aria-label", MARK[r.way][1]);
        return make("li", {}, icon, make("span", { textContent: r.text }));
      }));
    }
    p.main.hidden = Boolean(state.position && !held) || (state.automatic && !paper());
    p.main.disabled = Boolean(paper() && held && state.selling);
    put(p.main, paper() ? (!held ? "Buy in paper trading" : state.selling ? "Selling…" : "Sell now, on paper") : held ? "I sold" : `I bought this ${side}`);
    p.links.hidden = !held || paper() || state.automatic;
  }

  /* Each model's own view, in its own words: only the simple trend has a confidence in percent. */
  function drawEach(asked) {
    const buy = state.models?.buy, box = $("each");
    box.hidden = !asked || !buy?.each;
    if (box.hidden) return;
    const text = JSON.stringify([buy.each, buy.past, state.day.follows, state.day.line]);
    if (box.dataset.text === text) return;
    box.dataset.text = text;
    const past = (p) => (p ? `${Math.round((100 * p[0]) / p[1])}% of ${number(p[1])}` : "Not tested");
    const head = make("tr", {}, ...["Model", "Call", "Put", "What it says now", "Past buys in profit"].map((t) => make("th", { textContent: t })));
    const rows = buy.each.map((m) => make("tr", { className: m.shares.call === 1 || m.shares.put === 1 ? "on" : "" },
      make("td", { textContent: m.name }), ...SIDES.map((side) => make("td", { textContent: `${Math.round(m.shares[side] * 100)}%` })), make("td", { textContent: m.text }), make("td", { textContent: past(m.past) })));
    $("eachRows").replaceChildren(head, ...rows);
    put($("eachHow"), `The bars are the average of these ${asked}. Only Simple trend works in percentages. For the others, yes is 100% and no is 0%. They change when a minute ends. ${state.day.follows ? `Buy shows when the average reaches ${Math.round((state.day.line ?? 1) * 100)}% and is higher than the other side’s.` : "Buy does not follow the average: it takes two models saying buy, and none for the other side."}`);
    const all = buy.past ? ` All together, with this choice: ${past(buy.past)}.` : "";
    put($("eachPast"), `Past buys are test results on Nifty 50 from March 2023 to December 2026, after charges, held to a 12-point stop or 3:29 pm, not the app’s own stop. They are not the chance for this trade.${all} Most buys lost, and the few that won were larger.`);
  }

  function drawMiddle() {
    const held = state.position;
    $("gauge").hidden = Boolean(held);
    $("ladder").hidden = !held;
    if (held) $("each").hidden = true;
    if (!held) {
      const asked = state.day.asked;
      for (const side of SIDES) {
        const s = state.sides[side], col = $(`${side}Col`), known = s.confidence != null;
        col.dataset.status = s.status;
        col.querySelector("i").style.height = `${known ? s.confidence * 100 : 0}%`;
        put($(`${side}Share`), known ? `${Math.round(s.confidence * 100)}%` : "–");
      }
      drawEach(asked);
      $("whose").hidden = !asked;
      put($("whose"), `Average of ${asked} models`);
      const line = state.day.line;
      // In strict Mixed the bars are an average that a buy does not follow, so there is no line.
      // Only the simple trend has a confidence. Without it the line would mean nothing.
      $("line").hidden = line != null && !state.day.follows && (asked || SIDES.every((side) => state.sides[side].confidence == null) && SIDES.some((side) => state.sides[side].status !== "OFF"));
      $("gauge").classList.toggle("shut", line == null);
      $("line").style.bottom = `${(line ?? 1) * 100}%`;
      put($("line").firstElementChild, line == null ? "No trades" : `Needs ${Math.round(line * 100)}%`);
      return;
    }
    // Without a target, leave some room above the price paid.
    const top = held.target ?? Math.max(held.top, held.guide?.reach.usual?.price ?? 0);
    const low = Math.min(held.stop, held.bid) , high = Math.max(top, held.bid);
    const at = (value) => ((value - low) / (high - low)) * 100;
    for (const rung of document.querySelectorAll(".rung")) {
      // The guide moves the stop up to the price paid, and then the two are one line.
      rung.hidden = held[rung.dataset.k] == null || (rung.dataset.k === "stop" && held.stop === held.entry);
      if (rung.dataset.k === "entry") put(rung.firstElementChild, held.stop === held.entry ? "You paid, and stop" : "You paid");
      if (rung.hidden) continue;
      rung.style.bottom = `${at(held[rung.dataset.k])}%`;
      // After a large gain the two lie close together, so the words move up to stay readable.
      if (rung.dataset.k === "entry" && held.stop < held.entry) rung.style.bottom = `max(${at(held.entry)}%, ${at(held.stop)}% + 66px)`;
      put(rung.querySelector("b"), price(held[rung.dataset.k]));
      const result = held[`${rung.dataset.k}_percent`];
      if (result != null) put(rung.firstElementChild, `${rung.dataset.k === "stop" ? "Stop" : "Target"}, ${percent(result)}`);
    }
    document.querySelector(".rail .good").style.flex = 100 - at(held.entry);
    document.querySelector(".rail .bad").style.flex = at(held.entry);
    $("now").style.bottom = `${at(held.bid)}%`;
    put($("nowPercent"), percent(held.percent));
    put($("nowPrice"), price(held.bid));
    $("now").dataset.tone = tone(Math.round(held.percent * 10));
  }

  function drawDay() {
    const d = state.day;
    put($("result"), rupees(d.result));
    $("result").className = tone(Math.round(d.result));
    put($("resultShare"), d.result ? `${share((d.result / d.capital) * 100)} of capital` : "No trades yet");
    const place = Math.max(-0.1, Math.min(0.05, d.result / d.capital));
    $("dayMark").style.left = `${((place + 0.1) / 0.15) * 100}%`;
    put($("ruleTitle"), d.title);
    put($("ruleText"), d.text);
    if (document.activeElement !== $("capital") && $("capital").dataset.set !== String(d.capital)) {
      $("capital").value = number(d.capital);
      $("capital").dataset.set = d.capital;
    }
    const rules = JSON.stringify(d.rules);
    if ($("rules").dataset.text !== rules) {
      $("rules").dataset.text = rules;
      $("rules").replaceChildren(...d.rules.map((r) => make("tr", { className: r.on ? "on" : "" }, make("td", { textContent: r.when }), make("td", { textContent: r.needs }))));
    }
  }

  function drawTrades() {
    const text = JSON.stringify([state.trades, state.following, state.automatic]);
    if ($("trades").dataset.text === text) return;
    $("trades").dataset.text = text;
    if (!state.trades.length) {
      $("trades").replaceChildren(make("p", { textContent: paper() ? "None yet. Trades you finish in the paper trading window show here by themselves." : state.automatic ? "None yet. Trades you finish in Zerodha show here by themselves." : "None yet. Each trade you save shows here with its result after charges." }));
      return;
    }
    const cell = (value, className = "") => make("td", { textContent: value, className });
    const head = make("tr", {}, ...["Time", "Option", "Bought, sold", "Who", "Best price", "Result"].map((t) => make("th", { textContent: t })));
    $("trades").replaceChildren(make("table", {}, make("tbody", {}, head, ...state.trades.map((t) => make("tr", {},
      cell(`${t.from}–${t.to}`), cell(`${t.name} ${t.side === "call" ? "Call" : "Put"} ${number(t.strike)} × ${t.lots}`), cell(`${price(t.entry)}, ${price(t.exit)}`), cell(t.buyer || t.seller ? `Bought by ${t.buyer || "you"}, sold by ${t.seller || "you"}` : "–"), cell(price(t.best)), cell(rupees(t.rupees), tone(t.rupees)))))));
  }

  /* The chart is a page of its own, so it can also be opened in a tab. */
  function drawChart() {
    const frame = $("chartFrame"), address = `/chart#${state.index.id}`;
    if (frame.dataset.address === address) return;
    if (frame.dataset.address) frame.contentWindow.location.replace(address);
    else frame.src = address;
    frame.dataset.address = address;
  }

  $("capitalForm").onsubmit = (event) => {
    event.preventDefault();
    const value = Number($("capital").value.replace(/[,₹\s]/g, ""));
    if (value > 0) { delete $("capital").dataset.set; document.activeElement?.blur(); send({ type: "capital", value }); }
    else $("capital").select();
  };

  function render(next) {
    state = next;
    const i = state.index;
    put($("spot"), price(i.price));
    put($("move"), i.change == null ? "" : `${i.change < 0 ? "▼" : "▲"} ${price(Math.abs(i.change))} (${share(i.share, 2)})`);
    $("move").className = tone(i.change);
    put($("vix"), price(state.vix));
    put($("clock"), state.time);
    put($("source"), state.source.text);
    $("source").classList.toggle("real", state.source.real);
    $("notice").hidden = !state.notice;
    put($("notice"), state.notice || "");
    drawIndexes();
    drawApps();
    $("capitalForm").hidden = paper();
    drawDay();
    SIDES.forEach(drawSide);
    drawMiddle();
    drawTrades();
    drawChart();
  }
  return { render, onAction: (handler) => { send = handler; } };
})();
