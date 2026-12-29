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
  const title = make("b"), text = make("span");
  box.append(form, random, play, speeds, again, make("p", {}, title, " ", text));

  function draw(next, sender) {
    box.hidden = !next;
    if (!next) return;
    if (state?.day !== next.day) day.value = next.day;
    [state, send] = [next, sender];
    [day.min, day.max] = [state.first, state.last];
    if (!speeds.children.length) speeds.append(...state.speeds.map((n) => button(`${n}×`, () => act("speed", n))));
    state.speeds.forEach((n, place) => speeds.children[place].setAttribute("aria-pressed", n === state.speed));
    put(play, state.playing ? "Pause" : "Play");
    play.disabled = state.loading || state.over;
    for (const node of [random, again, form.lastElementChild]) node.disabled = state.loading;
    put(title, state.title);
    put(text, state.text);
  }
  return { draw };
})();
