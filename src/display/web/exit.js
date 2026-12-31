"use strict";
/* The band on top of both windows while a paper trade is open: hold, exit or sell, and why.
   The app decides everything; this only draws it. */
const Exit = (() => {
  const box = document.getElementById("exit"), page = () => document.title.replace(/^(EXIT|SELL NOW|SELLING)! /, "");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const price = (v) => `₹${v.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const rupees = (v) => { const n = Math.round(v); return `${n === 0 ? "" : n < 0 ? "−" : "+"}₹${Math.abs(n).toLocaleString("en-IN")}`; };
  const percent = (v) => { const n = Math.round(v * 10) / 10; return `${n === 0 ? "" : n < 0 ? "−" : "+"}${Math.abs(n).toFixed(1)}%`; };
  const title = make("b"), text = make("span"), note = make("small"), result = make("b"), money = make("strong"), name = make("span"), levels = make("small");
  title.setAttribute("aria-live", "assertive");
  const button = make("button", { type: "button" });
  box.append(make("p", {}, title, text, note), make("div", { className: "numbers" }, result, money, name, levels), button);

  function draw(sign, selling, sell) {
    box.hidden = !sign;
    const wanted = sign && sign.action !== "hold" ? sign.title.split(":")[0].toUpperCase() : "";
    // The name of the window changes too, so it is seen on the taskbar when the window is behind.
    const named = wanted ? `${wanted}! ${page()}` : page();
    if (document.title !== named) document.title = named;
    if (!sign) return;
    box.dataset.action = sign.action;
    put(title, sign.title);
    put(text, sign.text);
    put(note, sign.note);
    note.hidden = !sign.note;
    put(result, percent(sign.percent));
    put(money, `${rupees(sign.rupees)} after charges`);
    put(name, `${sign.name}, now ${price(sign.bid)}`);
    const ends = [`stop ${price(sign.stop)}`, ...(sign.target == null ? [] : [`target ${price(sign.target)}`])].join(", ");
    put(levels, sign.at_once ? `Sells at once at ${ends}` : ends[0].toUpperCase() + ends.slice(1));
    button.onclick = sell;
    button.disabled = Boolean(selling);
    put(button, selling ? "Selling…" : "Sell now, on paper");
  }
  return { draw };
})();
