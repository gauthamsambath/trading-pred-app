"use strict";
/* The controls for playing back a past day. Both windows show them, and only the replay app
   sends the state they need. */
const Replay = (() => {
  const box = document.getElementById("replay");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  let send = () => {}, state = null;
  const act = (action, value) => send({ type: "replay", do: action, value });
  const button = (text, onclick, className = "") => make("button", { type: "button", textContent: text, onclick, className });

  const day = make("input", { type: "date", required: true });
  day.setAttribute("aria-label", "Day to replay");
  const form = make("form", {}, day, make("button", { textContent: "Open day" }));
  form.onsubmit = (event) => { event.preventDefault(); act("open", day.value); };
  const random = button("Random day", () => act("random"));
  const play = button("Play", () => act(state.playing ? "pause" : "play"), "play");
  const again = button("Start again", () => act("restart"));
  const speeds = make("div", { className: "speeds" });
  speeds.setAttribute("role", "group");
  speeds.setAttribute("aria-label", "Speed");
  // The slider is finer at low speeds, where a small change matters more.
  const slider = make("input", { type: "range", min: 0, max: 100, step: "any" });
  slider.setAttribute("aria-label", "Speed slider");
  const custom = make("input", { type: "number", min: 1, step: "any", required: true });
  custom.setAttribute("aria-label", "Speed, times real time");
  const speedOf = (place) => { const n = state.fastest ** (place / 100); return n < 10 ? Math.round(n * 2) / 2 : Math.round(n); };
  slider.oninput = () => { custom.value = speedOf(slider.value); };
  slider.onchange = () => act("speed", speedOf(slider.value));
  const own = make("form", { className: "own-speed" }, slider, make("label", {}, custom, " ×"), make("button", { textContent: "Set speed" }));
  own.onsubmit = (event) => { event.preventDefault(); act("speed", custom.valueAsNumber); };
  const pauses = make("input", { type: "checkbox", onchange: () => act("pauses", pauses.checked) });
  const pausesRow = make("label", {}, pauses, " Pause at each new signal");
  let shown = null;
  const next = make("button", { type: "button", className: "play", onclick: () => act("next") });
  const rounds = make("table");
  const money = (v) => `${Math.round(v) < 0 ? "−" : "+"}₹${Math.abs(Math.round(v)).toLocaleString("en-IN")}`;
  const NAMES = { mixed: "Mixed", simple: "Simple trend", trained: "Trained models", strict: "Strict Mixed", rules: "trained buying and simple sell rules" };
  const title = make("b"), text = make("span");
  /* Always there and always the same height, so that nothing moves under the pointer after an order. */
  const why = make("div", { className: "why-row", role: "group" }), asks = make("span"), taps = make("div");
  why.setAttribute("aria-label", "Why you made the last order");
  why.append(asks, taps);
  box.append(form, random, play, speeds, own, again, next, pausesRow, make("p", {}, title, " ", text), why, rounds);

  function drawWhy() {
    const w = state.why;
    put(asks, w ? `Why did you ${w.action} ${w.side} ${w.strike.toLocaleString("en-IN")}? Optional.` : "After you buy or sell, you can tap why here. The replay goes on.");
    const key = w ? `${w.order} ${state.day}` : "";
    if (taps.dataset.key !== key) {
      taps.dataset.key = key;
      taps.replaceChildren(...(w ? w.reasons.map((r) => button(r.text, () => act("why", { order: w.order, reason: r.id }))) : []));
    }
    w?.reasons.forEach((r, n) => taps.children[n].setAttribute("aria-pressed", r.id === w.chosen));
  }

  function drawRounds() {
    next.hidden = !state.next;
    put(next, `Play again with ${NAMES[state.next]}`);
    rounds.hidden = !state.rounds.length;
    const all = JSON.stringify(state.rounds);
    if (rounds.dataset.text === all) return;
    rounds.dataset.text = all;
    const row = (tag, ...cells) => make("tr", {}, ...cells.map((c) => make(tag, { textContent: c })));
    rounds.replaceChildren(make("tbody", {}, row("th", "This day so far", "Buys", "Sells after a buy", "Trades", "Result"),
      ...state.rounds.map((r, n) => row("td", `Round ${n + 1}${r.auto ? "" : ", auto mode off"}`, r.buy, r.sell, r.trades, money(r.rupees)))));
  }

  function draw(latest, sender) {
    box.hidden = !latest;
    if (!latest) return;
    if (state?.day !== latest.day) day.value = latest.day;
    [state, send] = [latest, sender];
    drawRounds();
    drawWhy();
    [day.min, day.max] = [state.first, state.last];
    if (!speeds.children.length) speeds.append(...state.speeds.map((n) => button(`${n}×`, () => act("speed", n))));
    state.speeds.forEach((n, place) => speeds.children[place].setAttribute("aria-pressed", n === state.speed));
    custom.max = state.fastest;
    if (shown !== state.speed) { // only when it changed, so that typing is not disturbed
      shown = state.speed;
      custom.value = shown;
      slider.value = 100 * Math.log(shown) / Math.log(state.fastest);
    }
    put(play, state.playing ? "Pause" : "Play");
    play.disabled = state.loading || state.over;
    for (const node of [random, again, form.lastElementChild]) node.disabled = state.loading;
    pauses.checked = state.pauses;
    put(title, state.title);
    put(text, state.text);
  }
  return { draw };
})();
