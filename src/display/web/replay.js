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
  let shown = null;
  const title = make("b"), text = make("span");
  box.append(form, random, play, speeds, own, again, make("p", {}, title, " ", text));

  function draw(next, sender) {
    box.hidden = !next;
    if (!next) return;
    if (state?.day !== next.day) day.value = next.day;
    [state, send] = [next, sender];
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
    put(title, state.title);
    put(text, state.text);
  }
  return { draw };
})();
