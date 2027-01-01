"use strict";
/* Which model says BUY, which one says SELL, and which stop loss holds. Both windows show the same lists. */
const Models = (() => {
  const box = document.getElementById("models");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  let send = () => {};
  const part = (kind, title) => {
    const list = make("select", { onchange: () => { send({ type: "model", kind, value: list.value }); list.blur(); } });
    const text = make("small"), says = make("ul");
    return { kind, list, text, says, node: make("div", {}, make("label", {}, make("b", { textContent: title }), list), text, says) };
  };
  const parts = [part("buy", "Model that buys"), part("sell", "Model that sells after a buy"), part("stop", "Stop loss")];
  const safety = make("p"), own = make("p", {}, make("a", { href: "/rules", target: "_blank", textContent: "Make and test your own rule" }));
  box.append(...parts.map((p) => p.node), safety, own);

  function draw(next, sender) {
    box.hidden = !next;
    if (!next) return;
    send = sender;
    put(safety, next.safety);
    for (const { kind, list, text, says } of parts) {
      const { chosen, options, says: lines } = next[kind];
      const ids = options.map((o) => o.id).join();
      if (list.dataset.ids !== ids) {
        list.dataset.ids = ids;
        list.replaceChildren(...options.map((o) => make("option", { value: o.id, textContent: o.name })));
      }
      if (document.activeElement !== list) list.value = chosen; // not while it is being used
      put(text, options.find((o) => o.id === chosen).text);
      const all = JSON.stringify(lines);
      if (says.dataset.text !== all) {
        says.dataset.text = all;
        says.replaceChildren(...lines.map((l) => make("li", {}, make("b", { textContent: l.name }), ` ${l.text}`)));
      }
    }
  }
  return { draw };
})();
