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
      reasons: make("ul"),
      act: make("div", { className: "act" }),
      main: make("button", { type: "button" }),
      links: make("div", { className: "links" }),
      ticket: null,
    });
    p.word.setAttribute("aria-live", "assertive");
    p.main.onclick = () => paper() ? openPaper(state.position ? null : side) : ticket(side, state.position ? "sell" : "buy");
    p.links.append(
      make("button", { type: "button", textContent: "Change price paid", onclick: () => ticket(side, "amend") }),
      make("button", { type: "button", textContent: "I didn’t buy", onclick: () => send({ type: "cancel" }) }),
    );
    p.act.append(p.main, p.links);
    $(side).append(make("div", { className: "top" }, p.name, p.premium), p.word, p.why, p.pnl, p.reasons, p.act);
  }

  /* The paper window reads the option to trade from the part of its address after the #. */
  function openPaper(side) {
    const strike = side && (state.position?.strike ?? state.sides[side].strike);
    window.open(`/paper#${state.index.id}${side ? `-${side}-${strike}` : ""}-${Date.now()}`, "paper", "popup,width=1080,height=820");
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
    if (document.title !== title) { document.title = title; close(); }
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
    put(p.word, { OFF: "Off", WAIT: "Wait", BUY: "Buy", HOLD: "Hold", SELL: "Sell" }[s.status]);
    put(p.why, s.why);
    p.pnl.hidden = !held;
    if (held) p.pnl.replaceChildren(rupees(held.rupees), make("small", { textContent: `  after charges, ${held.lots} ${held.lots > 1 ? "lots" : "lot"}` }));
    const reasons = held ? held.reasons : s.reasons;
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
    put(p.main, paper() ? `${held ? "Sell" : "Buy"} in paper trading` : held ? "I sold" : `I bought this ${side}`);
    p.links.hidden = !held || paper() || state.automatic;
  }

  function drawMiddle() {
    const held = state.position;
    $("gauge").hidden = Boolean(held);
    $("ladder").hidden = !held;
    if (!held) {
      for (const side of SIDES) {
        const s = state.sides[side], col = $(`${side}Col`), known = s.confidence != null;
        col.dataset.status = s.status;
        col.querySelector("i").style.height = `${known ? s.confidence * 100 : 0}%`;
        put($(`${side}Share`), known ? `${Math.round(s.confidence * 100)}%` : "–");
      }
      const line = state.day.line;
      $("gauge").classList.toggle("shut", line == null);
      $("line").style.bottom = `${(line ?? 1) * 100}%`;
      put($("line").firstElementChild, line == null ? "No trades" : `Needs ${Math.round(line * 100)}%`);
      return;
    }
    const low = Math.min(held.stop, held.bid) , high = Math.max(held.target, held.bid);
    const at = (value) => ((value - low) / (high - low)) * 100;
    for (const rung of document.querySelectorAll(".rung")) {
      rung.style.bottom = `${at(held[rung.dataset.k])}%`;
      put(rung.querySelector("b"), price(held[rung.dataset.k]));
    }
    document.querySelector(".rail .good").style.flex = 100 - at(held.entry);
    document.querySelector(".rail .bad").style.flex = at(held.entry);
    $("now").style.bottom = `${at(held.bid)}%`;
    put($("now").firstElementChild, price(held.bid));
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
    const head = make("tr", {}, ...["Time", "Option", "Bought, sold", "Result"].map((t) => make("th", { textContent: t })));
    $("trades").replaceChildren(make("table", {}, make("tbody", {}, head, ...state.trades.map((t) => make("tr", {},
      cell(`${t.from}–${t.to}`), cell(`${t.name} ${t.side === "call" ? "Call" : "Put"} ${number(t.strike)} × ${t.lots}`), cell(`${price(t.entry)}, ${price(t.exit)}`), cell(rupees(t.rupees), tone(t.rupees)))))));
  }

  let pointer = null;
  function drawChart() {
    const svg = $("chart"), width = svg.clientWidth, height = svg.clientHeight, prices = state.index.minutes;
    if (!width || !prices.length) return;
    const known = prices.filter((v) => v != null);
    if (!known.length) return;
    const [left, right, top, bottom] = [6, 66, 12, 24];
    const low = Math.min(...known), high = Math.max(...known), pad = Math.max((high - low) * 0.08, 5);
    const x = (n) => left + (n / 375) * (width - left - right);
    const y = (v) => top + ((high + pad - v) / (high - low + 2 * pad)) * (height - top - bottom);
    const size = [10, 20, 50, 100, 200, 500, 1000].find((n) => (high - low + 2 * pad) / n <= 4) || 2000;
    let out = "";
    for (let v = Math.ceil((low - pad) / size) * size; v < high + pad; v += size) out += `<line class="grid" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text x="${width - right + 8}" y="${y(v) + 4}">${number(v)}</text>`;
    const start = state.index.start;
    const clock = (t, minutes) => `${Math.floor(t / 60) % 12 || 12}${minutes ? `:${String(t % 60).padStart(2, "0")}` : ""} ${t % 1440 < 720 ? "am" : "pm"}`;
    for (let t = Math.ceil((start + 20) / 60) * 60; t < start + 355; t += 120) out += `<text x="${x(t - start)}" y="${height - 5}" text-anchor="middle">${clock(t)}</text>`;
    let path = "", pen = false;
    prices.forEach((v, n) => { if (v == null) { pen = false; return; } path += `${pen ? "L" : "M"}${x(n).toFixed(1)} ${y(v).toFixed(1)}`; pen = true; });
    out += `<path class="price" d="${path}"/>`;
    for (const m of state.index.marks) if (prices[m.minute] != null) out += `<circle class="mark ${m.kind === "sell" ? "out" : ""}" r="5" cx="${x(m.minute)}" cy="${y(prices[m.minute])}"><title>${m.kind === "sell" ? "Sold" : "Bought"}</title></circle>`;
    let text = "";
    if (pointer != null) {
      const n = Math.max(0, Math.min(prices.length - 1, Math.round(((pointer - left) / (width - left - right)) * 375)));
      if (prices[n] != null) {
        out += `<line class="cross" x1="${x(n)}" x2="${x(n)}" y1="${top}" y2="${height - bottom}"/><circle r="4" cx="${x(n)}" cy="${y(prices[n])}" fill="currentColor"/>`;
        text = `${clock(start + n, true)}, ${price(prices[n])}`;
      }
    }
    svg.innerHTML = out; // numbers and fixed words only
    put($("hover"), text);
  }
  $("chart").addEventListener("pointermove", (event) => { pointer = event.offsetX; if (state) drawChart(); });
  $("chart").addEventListener("pointerleave", () => { pointer = null; if (state) drawChart(); });
  new ResizeObserver(() => state && drawChart()).observe($("chart"));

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
