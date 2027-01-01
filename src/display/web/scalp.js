"use strict";
/* The index, a call and a put side by side, with buttons that trade them on the paper account.
   The app on this computer decides everything; the charts are the same as on the chart page. */
{
  const $ = (id) => document.getElementById(id);
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const number = (v, digits = 0) => (v == null ? "–" : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits }));
  const rupees = (v) => `${Math.round(v) === 0 ? "" : v < 0 ? "−" : "+"}₹${number(Math.abs(Math.round(v)))}`;
  const tone = (v) => (Math.round(v) > 0 ? "gain" : Math.round(v) < 0 ? "loss" : "");
  const SIDES = ["call", "put"], NAMES = { call: "Call", put: "Put" }, INTERVALS = ["1m", "2m", "3m", "5m", "15m"];
  const memory = {
    get(name, usual) { try { return localStorage.getItem(name) ?? usual; } catch { return usual; } },
    set(name, value) { try { localStorage.setItem(name, value); } catch { /* private mode */ } },
  };
  let state = null, link, problemUntil = 0, limit = false, strikes = {}, shownIndex = "", sent = 0;
  let interval = memory.get("scalp-interval", "1m");
  if (!INTERVALS.includes(interval)) interval = "1m";

  const say = (text) => { put($("notice"), text); $("notice").hidden = false; problemUntil = Date.now() + 6000; };
  function send(action) {
    if (link.send(action)) { problemUntil = 0; return true; }
    say("Not sent, because the app is not running. Start it and try again.");
    return false;
  }

  // The charts

  const frames = { index: $("chart-index").querySelector("iframe") }, parts = {};
  for (const side of SIDES) {
    const box = make("select", { ariaLabel: `${NAMES[side]} strike`, onchange: () => { strikes[side] = Number(box.value); box.blur(); draw(); } });
    const move = (way) => () => {
      const all = state.chain.map((row) => row.strike), at = all.indexOf(strikes[side]) + way;
      if (all[at] != null) { strikes[side] = all[at]; draw(); }
    };
    const down = make("button", { type: "button", className: "move", textContent: "−", title: "One strike lower", ariaLabel: `${NAMES[side]}: one strike lower`, onclick: move(-1) });
    const up = make("button", { type: "button", className: "move", textContent: "+", title: "One strike higher", ariaLabel: `${NAMES[side]}: one strike higher`, onclick: move(1) });
    const near = make("button", { type: "button", className: "move", textContent: "Near", title: "The first strike in the money, as Nifty is now", ariaLabel: `${NAMES[side]}: first strike in the money`, onclick: () => { strikes[side] = first(side); draw(); } });
    const buy = make("button", { type: "button", className: `buy ${side}`, onclick: () => order(side, null) });
    frames[side] = make("iframe", { title: `${NAMES[side]} chart`, allow: "fullscreen" });
    $(`chart-${side}`).append(make("div", { className: "top" }, down, box, up, near, buy), frames[side]);
    parts[side] = { box, buy, near };
  }
  const symbol = (part) => (part === "index" ? state.id : `${state.id}-${part}-${strikes[part]}`);
  const row = (side) => state.chain.find((r) => r.strike === strikes[side])?.[side];
  /* The first strike in the money: the last one below the index for a call, the next above for a put. */
  function first(side) {
    const all = state.chain.map((r) => r.strike);
    return side === "call" ? all.filter((k) => k <= state.index).at(-1) ?? all[0] : all.find((k) => k >= state.index) ?? all.at(-1);
  }
  const toFrame = (part, message) => frames[part].contentWindow?.postMessage(message, location.origin);
  function openCharts() {
    for (const part of ["index", ...SIDES]) {
      const wanted = symbol(part), frame = frames[part];
      if (frame.dataset.symbol === wanted) continue;
      // Only the part after # changes, so the chart stays and just gets other prices.
      if (frame.dataset.symbol) frame.contentWindow.location.hash = wanted;
      else frame.src = `/scalp-chart#${wanted}`;
      frame.dataset.symbol = wanted;
    }
  }
  /* The order that waits for its price, as a line on its own chart. */
  function orderLines() {
    const waiting = state.orders.find((o) => o.state === "waiting" && o.limit);
    for (const side of SIDES) {
      const mine = waiting && waiting.side === side && waiting.strike === strikes[side];
      const text = mine ? JSON.stringify({ price: waiting.limit, text: `${waiting.action === "buy" ? "Buy" : "Sell"} waits here` }) : "";
      if (frames[side].dataset.order !== text) { frames[side].dataset.order = text; toFrame(side, { order: text ? JSON.parse(text) : null }); }
    }
  }

  window.addEventListener("message", ({ origin, source, data }) => {
    const part = Object.keys(frames).find((p) => frames[p].contentWindow === source);
    if (origin !== location.origin || !part || !state) return;
    if (data.ready) { toFrame(part, { interval, pick: limit && part !== "index" }); delete frames[part].dataset.order; }
    if (data.key) key(data.key);
    if (data.price && limit && part !== "index" && data.symbol === symbol(part)) clicked(part, Math.round(data.price / 0.05) * 0.05);
  });

  for (const name of INTERVALS) $("intervals").append(make("button", { type: "button", textContent: name, onclick: () => { interval = name; memory.set("scalp-interval", name); pressInterval(); } }));
  function pressInterval() {
    for (const button of $("intervals").children) button.setAttribute("aria-pressed", button.textContent === interval);
    for (const part in frames) toFrame(part, { interval });
  }

  // Buying and selling

  const holds = (side) => state.holding?.side === side && state.holding.strike === strikes[side];
  /* As many lots as the money buys, less a little for charges and for a price that runs away. */
  function lotsFor(price) {
    if (!$("most").checked) return Number($("lots").value.replace(/[,\s]/g, ""));
    return price > 0 ? Math.floor((state.account.cash - 60) / (price * state.lot_size * 1.01)) : 0;
  }
  function order(side, price) {
    const ask = row(side)?.ask;
    if (!state || state.waiting || !ask || Date.now() - sent < 700) return;
    const lots = lotsFor(price ?? ask);
    if (!Number.isInteger(lots) || lots < 1) return say($("most").checked ? "The money is not enough for one lot of this option." : "Lots must be a whole number, 1 or more.");
    if (send({ type: "buy", side, strike: strikes[side], lots, limit: price })) sent = Date.now();
  }
  function clicked(side, price) {
    price = Math.round(price * 100) / 100;
    const h = state.holding;
    if (state.waiting) return say("An order is still waiting. Cancel it first.");
    if (h && !holds(side)) return say("Sell the option you hold before buying another.");
    // A price on the wrong side would fill at once, which a click on the chart must not do.
    const ask = row(side)?.ask;
    if (!h && ask && price >= ask) return say(`The price is ₹${number(ask, 2)} now. Click below it to wait for a lower price, or buy at the market.`);
    if (h && price <= h.bid) return say(`The price is ₹${number(h.bid, 2)} now. Click above it to wait for a higher price, or press Sell all now.`);
    if (!h) return order(side, price);
    if (Date.now() - sent > 700 && send({ type: "sell", side, strike: h.strike, lots: h.lots, limit: price })) sent = Date.now();
  }
  const sellAll = () => { if (state?.holding && !state.selling) send({ type: "sell_held" }); };
  $("sell").onclick = sellAll;
  $("cancel").onclick = () => send({ type: "cancel" });
  function kind(isLimit) {
    limit = isLimit;
    $("market").setAttribute("aria-pressed", !limit);
    $("limit").setAttribute("aria-pressed", limit);
    for (const side of SIDES) toFrame(side, { pick: limit });
    draw();
  }
  $("market").onclick = () => kind(false);
  $("limit").onclick = () => kind(true);
  $("lots").oninput = () => { $("most").checked = false; draw(); };
  $("most").onchange = () => draw();

  function key(name) {
    if (!$("keys").checked) return;
    const letter = name.toLowerCase();
    if (letter === "c" || letter === "p") order(letter === "c" ? "call" : "put", null);
    if (letter === "s") sellAll();
  }
  document.addEventListener("keydown", (event) => {
    if (event.repeat || event.ctrlKey || event.metaKey || event.altKey || event.target.closest?.("input:not([type=checkbox]), select")) return;
    key(event.key);
  });

  $("index").onchange = () => { send({ type: "index", value: $("index").value }); $("index").blur(); };

  function draw() {
    if (!state?.chain.length) return;
    const h = state.holding, busy = Boolean(h || state.waiting), a = state.account;
    const list = $("index");
    if (!list.options.length) list.append(...state.indexes.map((c) => make("option", { value: c.id, textContent: c.name })));
    if (document.activeElement !== list || busy) list.value = state.id;
    list.disabled = busy;
    const shown = `${state.id} ${state.replay?.day || ""}`; // another day of the replay is another level
    if (shownIndex !== shown) { shownIndex = shown; strikes = { call: first("call"), put: first("put") }; if (h) strikes[h.side] = h.strike; }
    const all = state.chain.map((r) => r.strike);
    for (const side of SIDES) {
      // Nifty moved far away, or the replay opened another day.
      if (!all.includes(strikes[side]) && !holds(side)) strikes[side] = first(side);
      const { box, buy, near } = parts[side], options = [...new Set([...all, strikes[side]])].sort((x, y) => x - y), text = options.join();
      if (box.dataset.strikes !== text && document.activeElement !== box) { box.dataset.strikes = text; box.replaceChildren(...options.map((k) => make("option", { value: k, textContent: `${number(k)} ${side}` }))); }
      if (document.activeElement !== box) box.value = strikes[side];
      near.disabled = strikes[side] === first(side);
      const ask = row(side)?.ask;
      buy.disabled = !ask || state.waiting || limit || Boolean(h && !holds(side));
      put(buy, limit ? (holds(side) ? "Click to sell" : "Click to buy") : ask ? `Buy ${side} ₹${number(ask, 2)}` : "No price");
    }
    put($("spot"), number(state.index, 2));
    put($("indexName"), state.name);
    put($("clock"), state.time);
    put($("source"), `${state.source}, pretend money`);
    put($("cash"), `₹${number(a.cash)}`);
    put($("today"), rupees(a.result));
    $("today").className = tone(a.result);
    const price = row("call")?.ask, lots = $("most").checked ? lotsFor(price) : null;
    if (lots != null && document.activeElement !== $("lots")) $("lots").value = lots || "";
    $("lots").title = lots != null ? "For this call. The put is counted when you press." : "";
    if (Date.now() > problemUntil) { $("notice").hidden = !state.notice; put($("notice"), state.notice); }
    const sign = h && state.exit;
    if (h) $("held").dataset.action = sign?.action || "hold"; else delete $("held").dataset.action;
    put($("heldName"), h ? `${NAMES[h.side]} ${number(h.strike)}, ${h.lots} ${h.lots === 1 ? "lot" : "lots"}` : "You hold nothing");
    const done = state.orders.find((o) => o.state === "filled" && o.action === "sell");
    const last = done ? `Last sale: ${done.lots} ${done.lots === 1 ? "lot" : "lots"} of ${done.side} ${number(done.strike)} at ₹${number(done.price, 2)}, ${done.time}.${done.note ? ` ${done.note}.` : ""}` : "";
    const ends = sign ? `Stop ₹${number(sign.stop, 2)}${sign.target == null ? "" : `, target ₹${number(sign.target, 2)}`}${sign.at_once ? ", sells there by itself" : ""}.` : "";
    put($("heldText"), h ? `${sign && sign.action !== "hold" ? `${sign.title}. ` : ""}Paid ₹${number(h.paid, 2)}, sells for ₹${number(h.bid, 2)} now. ${ends}` : last);
    put($("heldResult"), h ? `${rupees(h.rupees)} (${h.percent < 0 ? "−" : "+"}${Math.abs(h.percent).toFixed(1)}%)` : "");
    $("sell").hidden = !h;
    $("sell").disabled = Boolean(state.selling);
    put($("sell"), state.selling ? "Selling…" : "Sell all now");
    const waiting = state.orders.find((o) => o.state === "waiting");
    $("cancel").hidden = !waiting || Boolean(state.selling);
    put($("waitingText"), waiting ? `${waiting.action === "buy" ? "Buying" : "Selling"} ${waiting.lots} ${waiting.lots === 1 ? "lot" : "lots"} of ${NAMES[waiting.side].toLowerCase()} ${number(waiting.strike)}${waiting.limit ? `, waiting for ₹${number(waiting.limit, 2)}` : " at the market"}.` : "");
    openCharts();
    orderLines();
  }

  let hadHeld = false;
  link = Link("/paper/live", {
    message(message) {
      if (message.problem) return say(message.problem);
      state = message;
      const h = state.holding;
      if (h && !hadHeld) strikes[h.side] = h.strike; // bought elsewhere, so show that one
      hadHeld = Boolean(h);
      draw();
      Replay.draw(message.replay, send);
    },
    back: () => { problemUntil = 0; },
    stopped: () => { say("The app has stopped, so this window is frozen. Start the app again."); problemUntil = Infinity; },
    silent: () => { say("The app is not answering, so what you see may be old. Trying again."); problemUntil = Infinity; },
  });
  pressInterval();
}
