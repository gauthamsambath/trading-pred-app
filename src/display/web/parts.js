"use strict";
/* The editor for comparisons and candlestick patterns, which the rules page and the scanner share.
   `parts` gives the list of values and patterns that the app sent. `changed` is called after a
   number was typed, `redraw` when the fields themselves change, and `draw` only draws again. */
const PartsEditor = ({ parts, redraw, changed, draw }) => {
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const typed = (node) => { const text = node.value.trim().replace(/,/g, ""); return text === "" ? null : Number.isFinite(Number(text)) ? Number(text) : text; };
  const typedBox = (label, title, get, set, after) => {
    const box = make("input", { inputMode: "decimal", ariaLabel: label, title });
    box.value = get() ?? "";
    box.oninput = () => { set(typed(box)); changed(); };
    if (after) box.onchange = after;
    return box;
  };
  const chooser = (label, options, value, set) => {
    const box = make("select", { ariaLabel: label }, ...options.map((o) => make("option", { value: o.id, textContent: o.name })));
    box.value = value;
    box.onchange = () => { set(options.find((o) => String(o.id) === box.value).id); redraw(); };
    return box;
  };
  const small = (textContent, title, onclick) => make("button", { type: "button", textContent, title, onclick });

  // Comparing any two values

  const valueOf = (id) => parts().values.find((v) => v.id === id);
  function fresh(given, like) {
    if (given.id === "number") return { id: "number", value: given.value ?? 0 };
    const kind = valueOf(given.id), value = { id: kind.id };
    if (kind.lines.length) value.line = given.line || kind.lines[0].id;
    for (const s of kind.settings) value[s.id] = given[s.id] ?? s.usual;
    return kind.daily ? value : { ...value, candle: like?.candle ?? 5, style: like?.style ?? "usual", back: 0 };
  }
  const opened = new WeakSet(); // the values whose less usual settings are shown
  const only = (value) => ({ of: [value], signs: [] });
  function comparison(id) {
    const { start } = valueOf(id), left = fresh({ id });
    return { what: "compare", left: only(left), is: start.is, right: only(fresh(start.with, left)) };
  }

  /* MACD against its own signal line means the same MACD on both sides, so they change together. */
  function setAll(part, value, key, v) {
    const old = value[key];
    for (const other of [...part.left.of, ...part.right.of]) {
      if (other[key] === old && (other.id === value.id || key === "candle" || key === "style")) other[key] = v;
    }
  }

  function valueBox(part, side, place, title) {
    const value = part[side].of[place], put = (v) => { part[side].of[place] = v; };
    const pick = make("select", { ariaLabel: title }, make("option", { value: "number", textContent: "A number" }));
    for (const group of new Set(parts().values.map((v) => v.group))) {
      pick.append(make("optgroup", { label: group }, ...parts().values.filter((v) => v.group === group).map((v) => make("option", { value: v.id, textContent: v.name }))));
    }
    pick.value = value.id;
    pick.onchange = () => { put(fresh({ id: pick.value }, value.candle ? value : part.left.of[0])); redraw(); };
    const box = make("span", { className: "value" }, pick);
    if (value.id === "number") { box.append(typedBox(`${title}: number`, "", () => value.value, (v) => { value.value = v; })); return box; }
    const kind = valueOf(value.id);
    if (kind.lines.length) box.append(chooser(`${kind.name}: which line`, kind.lines, value.line, (v) => { value.line = v; }));
    for (const s of kind.settings) box.append(make("label", {}, `${s.name} `, typedBox(`${kind.name}: ${s.name}`, `${s.low} to ${s.high}`, () => value[s.id], (v) => setAll(part, value, s.id, v), () => redraw())));
    if (!kind.daily) {
      const sizes = parts().sizes.map((o) => ({ ...o, name: `${o.name} candles` }));
      box.append(chooser(`${kind.name}: candle size`, sizes, value.candle, (v) => setAll(part, value, "candle", v)));
      if (value.style === "usual" && value.back === 0 && !opened.has(value)) {
        box.append(small("More", "Heikin Ashi candles, or an earlier candle", () => { opened.add(value); draw(); }));
      } else {
        box.append(chooser(`${kind.name}: kind of candle`, parts().styles, value.style, (v) => setAll(part, value, "style", v)));
        box.append(make("label", {}, typedBox(`${kind.name}: candles earlier`, "0 is the newest finished candle", () => value.back, (v) => { value.back = v; }), " candles earlier"));
      }
    }
    return box;
  }

  function compareBox(part) {
    const box = make("div", { className: "compare" });
    for (const side of ["left", "right"]) {
      if (side === "right") box.append(chooser("How they compare", parts().is, part.is, (v) => { part.is = v; }));
      const sum = part[side], group = make("div", { className: "sum" });
      sum.of.forEach((_, place) => {
        const row = make("div", { className: "term" });
        if (place) row.append(chooser("Sum", parts().signs, sum.signs[place - 1], (v) => { sum.signs[place - 1] = v; }));
        row.append(valueBox(part, side, place, `${side === "left" ? "First" : "Second"} side, value ${place + 1}`));
        if (place) row.append(small("✕", "Take this value out", () => { sum.of.splice(place, 1); sum.signs.splice(place - 1, 1); redraw(); }));
        group.append(row);
      });
      if (sum.of.length < parts().most_values) group.append(small("Add + − × ÷", "Add, subtract, multiply or divide by another value. Worked out from top to bottom.", () => { sum.of.push({ id: "number", value: 1 }); sum.signs.push("*"); redraw(); }));
      box.append(group);
    }
    return box;
  }

  function patternBox(part) {
    const names = parts().patterns.flatMap((p) => [{ id: `${p.id} up`, name: p.up }, ...(p.down ? [{ id: `${p.id} down`, name: p.down }] : [])]);
    return make("p", { className: "line" }, "A ",
      chooser("Pattern", names, `${part.pattern} ${part.way}`, (v) => { [part.pattern, part.way] = v.split(" "); }), " has just formed on ",
      chooser("Candle size", parts().sizes.map((o) => ({ ...o, name: `${o.name} candles` })), part.candle, (v) => { part.candle = v; }), " ",
      chooser("Kind of candle", parts().styles, part.style, (v) => { part.style = v; }));
  }

  return { typed, typedBox, chooser, small, valueOf, fresh, only, comparison, compareBox, patternBox };
};
