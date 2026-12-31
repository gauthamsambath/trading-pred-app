"use strict";
/* The after-buy guide: its switches, and what it says about the paper option that is held.
   The app decides everything; this only draws it. */
const Guide = (() => {
  const box = document.getElementById("guide");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const price = (v) => `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const rupees = (v) => { const n = Math.round(v); return `${n === 0 ? "" : n < 0 ? "−" : "+"}₹${Math.abs(n).toLocaleString("en-IN")}`; };
  const MARK = { 1: ["✓", "helps"], 0: ["•", "neutral"], "-1": ["✕", "against"] };
  let send = () => {}, state = {};
  const set = (name, value) => send({ type: "guide", name, value });

  const toggle = make("button", { type: "button", className: "switch", onclick: () => set("on", !state.on) }, make("i"));
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", "After-buy guide");
  const text = make("span");
  const modes = [["Suggest only", false], ["Full control", true]].map(([name, full]) => make("button", { type: "button", textContent: name, onclick: () => set("full", full) }));
  const pair = make("div", { className: "modes" }, ...modes);
  pair.setAttribute("role", "group");
  pair.setAttribute("aria-label", "What the guide may do");
  const early = make("input", { type: "checkbox", onchange: () => set("early", early.checked) });
  const earlyRow = make("label", { className: "early" }, early, make("span", {}, "Also sell when the trend turns", make("small", { textContent: "Takes gains sooner. On past days this lost more than holding on." })));

  const title = make("b", { className: "title" }), why = make("span");
  const advice = make("div", { className: "advice" }, title, why);
  advice.setAttribute("aria-live", "polite");
  const fact = (name) => { const value = make("b"), note = make("small"); return { row: make("div", {}, make("span", { textContent: name }), value, note), value, note }; };
  const facts = { trend: fact("Trend now"), usual: fact("May still reach"), good: fact("On a good run"), best: fact("Best so far"), stop: fact("Stop") };
  const signs = make("ul");
  const patterns = make("div", { className: "signs" }, make("span", { textContent: "Candles and pace. Shown only: on past days the candle patterns did not tell what came next." }), signs);
  const held = make("div", { className: "held" }, advice, make("div", { className: "facts" }, ...Object.values(facts).map((f) => f.row)), patterns);
  box.append(make("div", { className: "bar" }, toggle, make("p", {}, make("b", { textContent: "After-buy guide, paper trades only" }), text), pair, earlyRow), held);

  function show(f, value, note = "", tone = "") { put(f.value, value); put(f.note, note); f.value.className = tone; }

  function drawHeld(position) {
    const g = position.guide, last = g.minutes === 1 ? "minute" : `${g.minutes} minutes`;
    held.dataset.action = g.action;
    put(title, g.title);
    put(why, g.text);
    show(facts.trend, g.trend.text, "", g.trend.way > 0 ? "gain" : g.trend.way < 0 ? "loss" : "");
    const reach = (f, r, odds) => (r ? show(f, price(r.price), `${rupees(r.rupees)}. ${odds} in the next ${last}`) : show(f, "–", "Not enough prices or time"));
    reach(facts.usual, g.reach.usual, "Half of past cases got there");
    reach(facts.good, g.reach.good, "One in four got there");
    show(facts.best, price(g.best), `${rupees(g.best_rupees)} then${Math.round(g.given_back) ? `, ₹${Math.round(g.given_back).toLocaleString("en-IN")} given back since` : ""}`);
    show(facts.stop, price(position.stop), g.at_once ? "The app sells at once there" : g.protected ? "Moved up to what you paid" : g.protects_at === null ? "It stays there with this after-buy model" : `Moves up to what you paid once it reaches ${price(g.protects_at)}`);
    const all = JSON.stringify(g.signs);
    if (signs.dataset.text !== all) {
      signs.dataset.text = all;
      signs.replaceChildren(...g.signs.map((s) => { const icon = make("b", { textContent: MARK[s.way][0] }); icon.setAttribute("aria-label", MARK[s.way][1]); return make("li", {}, icon, make("span", { textContent: s.text })); }));
    }
    patterns.hidden = !g.signs.length;
  }

  function draw(message, sender) {
    box.hidden = !message.guide || message.following !== "paper";
    if (box.hidden) return;
    [state, send] = [message.guide, sender];
    toggle.setAttribute("aria-checked", state.on);
    box.classList.toggle("on", state.on);
    put(text, state.text);
    const model = message.models?.sell.chosen, rules = !model || model === "trend" || model === "mixed";
    pair.hidden = !state.on || Boolean(message.auto?.on); // auto mode sells whatever the guide's mode
    earlyRow.hidden = !state.on || !rules;
    modes[0].setAttribute("aria-pressed", !state.full);
    modes[1].setAttribute("aria-pressed", state.full);
    early.checked = state.early;
    held.hidden = !message.position?.guide;
    if (!held.hidden) drawHeld(message.position);
  }
  return { draw };
})();
