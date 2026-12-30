"use strict";
/* The auto mode switch. Both windows show it, and it is one and the same switch. */
const Auto = (() => {
  const box = document.getElementById("auto");
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const toggle = Object.assign(document.createElement("button"), { type: "button", id: "autoSwitch" });
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", "Auto mode for paper trades");
  toggle.append(document.createElement("i"));
  const title = Object.assign(document.createElement("b"), { textContent: "Auto mode, paper money only" });
  const text = document.createElement("span");
  const words = document.createElement("p");
  words.append(title, text);
  box.append(toggle, words);
  let send = () => {}, on = false;
  toggle.onclick = () => send({ type: "auto", value: !on });

  function draw(next, sender) {
    box.hidden = !next;
    if (!next) return;
    [on, send] = [next.on, sender];
    toggle.setAttribute("aria-checked", on);
    box.classList.toggle("on", on);
    put(text, next.text);
  }
  return { draw };
})();
