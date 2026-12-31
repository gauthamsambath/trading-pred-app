"use strict";
/* Today's BUY, SELL and EXIT recommendations, and whether each was acted on. */
const Signals = (() => {
  const box = document.getElementById("signals");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const price = (v) => (v == null ? "–" : `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
  const strike = (v) => (v == null ? "" : ` ${v.toLocaleString("en-IN")}`);
  const BY = { you: "by you", auto: "automatically", close: "by the app before the close" };
  const title = make("b"), counts = make("span"), body = make("div");
  box.append(make("summary", {}, title, " ", counts), body);
  let shown = "";

  function result(r) {
    if (r.done) {
      const other = r.done.strike === r.strike ? "" : ` (strike${strike(r.done.strike)})`;
      const what = r.action === "buy" ? "Bought" : "Sold";
      return make("td", {}, make("b", { className: "gain", textContent: "Yes" }), make("small", { textContent: `${what} ${r.done.time} at ${price(r.done.price)}${other}, ${BY[r.done.by]}` }));
    }
    if (!r.until) return make("td", {}, make("b", { textContent: "Not yet" }), make("small", { textContent: "Still on screen" }));
    return make("td", {}, make("b", { className: "loss", textContent: "No" }));
  }

  function draw(list, name) {
    box.hidden = !list;
    if (!list) return;
    const text = JSON.stringify([list, name]);
    if (text === shown) return;
    shown = text;
    title.textContent = `Recommended today on ${name}: ${list.count}`;
    counts.textContent = list.count ? `Acted on ${list.acted}, not acted on ${list.missed}${list.showing ? `, on screen now ${list.showing}` : ""}` : "";
    if (!list.count) { body.replaceChildren(make("p", { textContent: "None yet. Each BUY, SELL and EXIT the screen shows is listed here." })); return; }
    const head = make("tr", {}, ...["Shown", "Recommended", "Acted on"].map((t) => make("th", { textContent: t })));
    body.replaceChildren(make("table", {}, make("tbody", {}, head, ...list.rows.map((r) => make("tr", {},
      make("td", { textContent: !r.until ? `${r.from}–now` : r.until === r.from ? r.from : `${r.from}–${r.until}` }),
      make("td", {}, make("b", { textContent: `${{ buy: "Buy", sell: "Sell", exit: "Exit" }[r.action]} ${r.side}${strike(r.strike)}` }), r.price == null ? "" : ` at ${price(r.price)}`, make("small", { textContent: r.why })),
      result(r))))));
  }
  return { draw };
})();
