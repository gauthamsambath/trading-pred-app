"use strict";
/* The paper trading window. The app on this computer decides everything; this only draws it. */
{
  const $ = (id) => document.getElementById(id);
  const number = (v, digits = 0) => v == null ? "–" : v.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const rupees = (v) => `${Math.round(v) === 0 ? "" : v < 0 ? "−" : "+"}₹${number(Math.abs(Math.round(v)))}`;
  const percent = (v) => { const n = Math.round(v * 10) / 10; return `${n === 0 ? "" : n < 0 ? "−" : "+"}${Math.abs(n).toFixed(1)}%`; };
  /* Units in lakh, as Indian option tables show them. */
  const lakh = (v, signed = false) => {
    if (v == null) return "–";
    const n = Math.abs(v) / 1e5, digits = n >= 100 ? 0 : n >= 1 || n === 0 ? 1 : 2, text = number(n, digits);
    return `${!signed || Number(n.toFixed(digits)) === 0 ? "" : v < 0 ? "−" : "+"}${text}`;
  };
  const tone = (v) => (Math.round(v) > 0 ? "gain" : Math.round(v) < 0 ? "loss" : "");
  const title = (side, strike) => `${side === "call" ? "Call" : "Put"} ${number(strike)}`;
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  let state, link, picked = null, held = false, limit = false, problemUntil = 0, more = "interest", sent = "", unsure = null;

  const say = (text) => { put($("notice"), text); $("notice").hidden = false; problemUntil = Date.now() + 6000; };
  function send(action) {
    if (link.send(action)) problemUntil = 0;
    else say("Not sent, because the app is not running. Start it and try again.");
  }

  function pick(side, strike) {
    picked = { index: state.id, side, strike };
    if (limit) $("price").value = (quote()?.ask ?? 0).toFixed(2);
    draw();
  }
  const quote = () => picked && state?.chain.find((row) => row.strike === picked.strike)?.[picked.side];

  function kind(isLimit) {
    limit = isLimit;
    $("market").setAttribute("aria-pressed", !limit);
    $("limit").setAttribute("aria-pressed", limit);
    $("price").disabled = !limit;
    $("price").value = limit && quote()?.ask ? quote().ask.toFixed(2) : "";
    draw();
  }
  $("market").onclick = () => kind(false);
  $("limit").onclick = () => kind(true);
  $("lots").oninput = $("price").oninput = () => draw();
  const typed = (id) => Number($(id).value.replace(/[,₹\s]/g, ""));

  /* What a warning is about. It goes away when any of this changes. */
  const order = () => JSON.stringify([picked, typed("lots"), limit && typed("price"), state.models?.stop?.chosen, state.account.result, Boolean(state.holding || state.waiting)]);

  $("order").onsubmit = (event) => {
    event.preventDefault();
    const lots = typed("lots"), price = typed("price");
    if (!Number.isInteger(lots) || lots < 1) return say("Lots must be a whole number, 1 or more.");
    if (limit && !(price > 0)) return say("Enter a limit price above zero.");
    if (!picked || (unsure && Date.now() - unsure.at < 700)) return; // a double click is not a second answer
    sent = order();
    send({ type: "buy", side: picked.side, strike: picked.strike, lots, limit: limit ? price : null, sure: Boolean(unsure) });
  };
  $("sellAll").onclick = () => {
    const h = state.holding;
    if (h) send({ type: "sell", side: h.side, strike: h.strike, lots: h.lots, limit: null });
  };
  $("reset").onsubmit = (event) => { event.preventDefault(); send({ type: "reset", value: typed("start") }); };

  function indexes() {
    const box = $("index"), busy = Boolean(state.holding || state.waiting);
    if (!box.options.length) box.append(...state.indexes.map((c) => make("option", { value: c.id, textContent: c.name })));
    if (document.activeElement !== box || busy) box.value = state.id;
    box.disabled = busy;
    box.title = busy ? "Sell what you hold and cancel waiting orders before changing the index." : "";
    if (picked && picked.index !== state.id) picked = null;
  }
  $("index").onchange = () => { send({ type: "index", value: $("index").value }); $("index").blur(); };

  function chain() {
    const body = $("chain").tBodies[0];
    if (body.rows.length !== state.chain.length || body.dataset.first !== String(state.chain[0]?.strike)) {
      body.dataset.first = state.chain[0]?.strike;
      body.replaceChildren(...state.chain.map(({ strike }) => {
        const buy = (side) => make("td", {}, make("button", { type: "button", onclick: () => pick(side, strike) }));
        const more = () => [make("td", { className: "oi" }, make("i"), make("span"), make("small")), make("td", { className: "oi" }, make("i"), make("span"), make("small"))];
        return make("tr", {}, ...more(), make("td"), buy("call"), make("td", { className: "strike", }, number(strike), make("small")), buy("put"), make("td"), ...more().reverse());
      }));
    }
    const greek = more === "greeks", known = state.volatility;
    $("more").hidden = !state.interest && !known;
    $("chain").classList.toggle("short", greek ? !known : !state.interest);
    for (const button of $("more").children) button.setAttribute("aria-pressed", button.dataset.more === more);
    for (const head of document.querySelectorAll("#chain th[data-interest]")) put(head, head.dataset[more]);
    const most = (side, what) => Math.max(0, ...state.chain.map((row) => row[side]?.[what] ?? 0));
    const top = Object.fromEntries(["call", "put"].map((side) => [side, { interest: most(side, "interest"), traded: most(side, "traded") }]));
    state.chain.forEach((row, n) => {
      const [callHeld, callTraded, callBid, callBuy, middle, putBuy, putBid, putTraded, putHeld] = body.rows[n].cells;
      body.rows[n].className = row.middle ? "middle" : "";
      const now = known?.rows[row.strike];
      put(middle.lastElementChild, greek && now ? `${number(100 * now.vol, 1)}%` : "");
      put(callBid, number(row.call?.bid, 2));
      put(putBid, number(row.put?.bid, 2));
      for (const [cell, side, what] of [[callHeld, "call", "interest"], [callTraded, "call", "traded"], [putTraded, "put", "traded"], [putHeld, "put", "interest"]]) {
        if (greek) { greeks(cell, now?.[side], what === "traded"); continue; }
        const [bar, text, change] = cell.children, units = row[side]?.[what];
        // Calls and puts share one scale, so their bars can be compared.
        bar.style.width = `${100 * (units ?? 0) / (Math.max(top.call[what], top.put[what]) || 1)}%`;
        put(text, lakh(units));
        cell.classList.toggle("most", units > 0 && units === top[side][what]);
        put(change, what === "traded" || row[side]?.added == null ? "" : lakh(row[side].added, true));
      }
      for (const [cell, side] of [[callBuy, "call"], [putBuy, "put"]]) {
        const button = cell.firstElementChild;
        put(button, number(row[side]?.ask, 2));
        button.disabled = !row[side]?.ask;
        button.setAttribute("aria-label", `Pick ${title(side, row.strike)}`);
        button.setAttribute("aria-pressed", picked?.side === side && picked.strike === row.strike);
      }
    });
  }

  const signed = (v, digits) => (v == null ? "–" : `${v < 0 && Number(v.toFixed(digits)) !== 0 ? "−" : ""}${number(Math.abs(v), digits)}`);
  function greeks(cell, values, near) {
    const [bar, text, small] = cell.children;
    bar.style.width = "0";
    cell.classList.remove("most");
    put(text, signed(near ? values?.delta : values?.theta, near ? 2 : 1));
    put(small, values ? signed(near ? values.gamma : values.vega, near ? 4 : 1) : "");
  }
  $("more").onclick = (event) => { if (event.target.dataset.more) { more = event.target.dataset.more; draw(); } };

  /* Says in words where open interest is largest. */
  function interest() {
    const all = more === "greeks" ? null : state.interest, name = state.name, v = state.volatility;
    $("greeks").hidden = more !== "greeks" || !v;
    if (v) put($("straddle"), v.straddle == null ? "" : `The call and the put at ${number(v.strike)} together cost ₹${number(v.straddle, 2)}. Options are priced as if ${name} will move about that much by expiry.`);
    $("interest").hidden = !all;
    if (!all) return;
    const { call, put: puts } = all;
    put($("interestMost"), `Most open interest in the ${all.strikes} strikes nearest ${name}: calls at ${number(call.strike)} (${lakh(call.units)} lakh), puts at ${number(puts.strike)} (${lakh(puts.units)} lakh).`);
    const grown = [["calls", call.added], ["puts", puts.added]].filter(([, a]) => a).map(([side, a]) => `${side} at ${number(a.strike)} (${lakh(a.units, true)} lakh)`);
    put($("interestAdded"), grown.length ? `Grown most since yesterday: ${grown.join(", ")}.` : "");
    put($("ratio"), `Put-call ratio of these strikes: ${number(all.ratio, 2)}. Above 1, more puts than calls are open.`);
  }

  function orders() {
    const text = JSON.stringify(state.orders);
    if ($("orders").dataset.text === text) return;
    $("orders").dataset.text = text;
    if (!state.orders.length) { $("orders").replaceChildren(make("p", { textContent: "None yet." })); return; }
    $("orders").replaceChildren(make("table", {}, make("tbody", {}, ...state.orders.map((o) => {
      const what = make("td", { textContent: `${o.action === "buy" ? "Buy" : "Sell"} ${o.index} ${title(o.side, o.strike)} × ${o.lots}` });
      if (o.note) what.append(make("small", { textContent: o.note }));
      const end = make("td", { textContent: o.state === "filled" ? `₹${number(o.price, 2)}` : o.state === "cancelled" ? "Cancelled" : o.limit ? `Waiting for ₹${number(o.limit, 2)} ` : "Filling… " });
      if (o.state === "waiting") end.append(make("button", { type: "button", textContent: "Cancel", onclick: () => send({ type: "cancel" }) }));
      return make("tr", {}, make("td", { textContent: o.time }), what, end);
    }))));
  }

  function trials() {
    const list = state.trials || [], text = JSON.stringify(list);
    $("trials").hidden = !list.length;
    if ($("trialRows").dataset.text === text) return;
    $("trialRows").dataset.text = text;
    $("trialRows").replaceChildren(...list.map((t) => {
      const now = t.problem ? `The last order was not placed. ${t.problem}` : t.holding ? `Holding ${t.holding.lots} ${t.holding.lots === 1 ? "lot" : "lots"} of ${title(t.holding.side, t.holding.strike)}, ${rupees(t.holding.rupees)} so far.` : t.stopped ? "Stopped for the day at the 10% loss limit." : "Holding nothing.";
      const done = `${t.trades} ${t.trades === 1 ? "trade" : "trades"} finished today.`;
      const total = t.days > 1 ? make("small", { textContent: `${rupees(t.total)} over ${t.days} days` }) : "";
      return make("div", { className: "trial" },
        make("p", {}, make("b", { textContent: t.name }), make("small", { textContent: t.text }), make("small", { textContent: `${now} ${done}${t.stopping ? " You stopped this rule, so it only sells what it holds." : ""}` })),
        make("p", {}, make("b", { className: tone(t.today), textContent: rupees(t.today) }), make("small", { textContent: "today" }), make("small", { textContent: `Balance ₹${number(t.balance)}` }), total));
    }));
  }

  /* Says when the option picked here is not the one the signal screen says to buy. It never
     changes the pick by itself. */
  function hint() {
    const box = $("hint"), [text, button] = box.children, signal = state.signal, buy = signal?.buy;
    const same = buy && picked && buy.side === picked.side && buy.strike === picked.strike && buy.index === picked.index;
    box.hidden = !signal || state.holding || state.waiting || same || (!buy && !picked);
    if (box.hidden) return;
    const against = Boolean(buy && picked && (buy.side !== picked.side || buy.index !== picked.index));
    box.classList.toggle("against", against);
    button.hidden = !buy;
    if (!buy) return put(text, "The signal screen does not say buy right now.");
    const name = `${buy.index === state.id ? "" : `${state.indexes.find((c) => c.id === buy.index)?.name} `}${title(buy.side, buy.strike)}`;
    put(text, `The signal screen says buy ${name}.${against ? ` You have picked ${title(picked.side, picked.strike)}.` : ""}`);
    put(button, `${picked ? "Switch to" : "Pick"} ${name}`);
    button.onclick = () => { asked = { ...buy }; ask(); };
  }

  function draw() {
    if (!state) return;
    const a = state.account, h = state.holding;
    if (held && !h) picked = null; // the last trade is over, so the next one is chosen afresh
    held = Boolean(h);
    const q = quote();
    indexes();
    put($("spot"), number(state.index, 2));
    put($("expiry"), `Options expiring ${state.expiry}`);
    put($("clock"), state.time);
    put($("source"), state.source);
    $("source").classList.toggle("real", state.real);
    if (Date.now() > problemUntil) { $("notice").hidden = !state.notice; put($("notice"), state.notice); }
    $("note").hidden = !state.note;
    put($("note"), state.note);
    put($("value"), `₹${number(a.value)}`);
    put($("result"), rupees(a.result));
    $("result").className = tone(a.result);
    put($("cash"), `₹${number(a.cash)}`);
    chain();
    interest();
    $("holding").hidden = !h;
    if (h) {
      put($("heldName"), `Holding ${title(h.side, h.strike)}, ${h.lots} ${h.lots > 1 ? "lots" : "lot"}`);
      put($("heldResult"), `${percent(h.percent)}, ${rupees(h.rupees)}`);
      put($("heldText"), `After charges. You paid ₹${number(h.paid, 2)} and it sells for ₹${number(h.bid, 2)} now.`);
      $("sellAll").disabled = state.waiting;
    }
    put($("orderName"), picked ? `Buy ${title(picked.side, picked.strike)}` : "Pick an option from the table");
    const price = limit ? typed("price") : q?.ask, cost = price * typed("lots") * state.lot_size;
    put($("cost"), !picked ? "" : cost > 0 ? `About ₹${number(cost)} plus charges for ${number(typed("lots") * state.lot_size)} units.` : "No price right now.");
    $("buy").disabled = !picked || !(cost > 0) || state.waiting;
    if (unsure && unsure.order !== order()) unsure = null;
    $("unsure").hidden = !unsure;
    put($("unsure"), unsure ? `Keep Half: ${unsure.why} Press Buy again if you still want it.` : "");
    put($("buy"), state.waiting ? "An order is waiting" : unsure ? `Buy ${title(picked.side, picked.strike)} anyway` : picked ? `Buy ${title(picked.side, picked.strike)} on paper` : "Buy on paper");
    hint();
    orders();
    trials();
  }

  /* The signal screen passes on what to trade as #index-side-strike. It is used once, and only
     after the app has moved this window to that index. */
  let asked = null;
  function fromAddress() {
    const [index, side, strike] = location.hash.slice(1).split("-");
    asked = index ? { index, side, strike: Number(strike) } : null;
    if (asked && state) ask();
  }
  function ask() {
    const { index, side, strike } = asked;
    if (state.id !== index) {
      if (state.holding || state.waiting) asked = null;
      else if (!asked.sent && state.indexes.some((c) => c.id === index)) { asked.sent = true; send({ type: "index", value: index }); }
      return;
    }
    asked = null;
    if (["call", "put"].includes(side) && state.chain.some((row) => row.strike === strike)) pick(side, strike);
  }
  window.addEventListener("hashchange", fromAddress);

  fromAddress();
  link = Link("/paper/live", {
    message(message) {
      if (message.problem) return say(message.problem);
      if (message.unsure) { unsure = { why: message.unsure, order: sent, at: Date.now() }; return draw(); }
      state = message;
      draw();
      Replay.draw(message.replay, send);
      document.getElementById("toScanner").hidden = Boolean(message.replay); // it shows today, not a past day
      Models.draw(message.models, send);
      Auto.draw(message.auto, send);
      Alerts.draw(message.alerts, send);
      Exit.draw(message.exit, message.selling, () => send({ type: "sell_held" }));
      if (asked) ask();
    },
    back: () => { problemUntil = 0; },
    stopped: () => { say("The app has stopped, so this window is frozen. Start the app again."); problemUntil = Infinity; },
    silent: () => { say("The app is not answering, so what you see may be old. Trying again."); problemUntil = Infinity; },
  });
}
