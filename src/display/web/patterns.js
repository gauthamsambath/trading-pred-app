"use strict";
/* The trend and the chart pattern of the moment: its name, the book's drawing of it, and the same
   shape on the real candles. While a paper option is held, also a suggestion to follow or ignore.
   The app finds the pattern and decides what to say; this only draws it. */
const Patterns = (() => {
  const box = document.getElementById("patterns");
  const make = (tag, props = {}, ...children) => { const n = Object.assign(document.createElement(tag), props); n.append(...children); return n; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const svg = (tag, attributes = {}, ...children) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [name, value] of Object.entries(attributes)) n.setAttribute(name, value);
    n.append(...children);
    return n;
  };
  const path = (points) => points.map(([x, y], n) => `${n ? "L" : "M"}${x.toFixed(1)} ${y.toFixed(1)}`).join("");
  let send = () => {}, id = "";

  // The drawings from the books, on a square of 100 by 100 with up as up. `flip` turns one upside
  // down. `end` is where the price goes after it breaks out, by direction.
  const flip = (d) => ({
    path: d.path.map(([x, y]) => [x, 100 - y]),
    lines: d.lines.map((line) => line.map(([x, y]) => [x, 100 - y])),
    end: { 1: d.end[-1]?.map(([x, y]) => [x, 100 - y]), "-1": d.end[1]?.map(([x, y]) => [x, 100 - y]) },
  });
  const twoTops = { path: [[4, 20], [26, 82], [44, 46], [64, 82]], lines: [[[14, 46], [94, 46]]], end: { "-1": [[78, 46], [94, 12]] } };
  const threeTops = { path: [[2, 18], [18, 82], [31, 46], [45, 82], [58, 46], [71, 82]], lines: [[[10, 46], [96, 46]]], end: { "-1": [[82, 46], [95, 12]] } };
  const head = { path: [[2, 16], [18, 62], [31, 42], [47, 90], [62, 42], [75, 62]], lines: [[[12, 42], [97, 42]]], end: { "-1": [[84, 42], [96, 10]] } };
  const box4 = { path: [[2, 50], [14, 74], [30, 32], [46, 74], [62, 32], [72, 58]], lines: [[[8, 74], [92, 74]], [[8, 32], [92, 32]]], end: { 1: [[80, 74], [96, 97]], "-1": [[80, 32], [96, 6]] } };
  const ascending = { path: [[2, 14], [18, 74], [34, 34], [48, 74], [62, 54], [70, 66]], lines: [[[8, 74], [92, 74]], [[14, 20], [86, 76]]], end: { 1: [[78, 74], [96, 98]], "-1": [[76, 64], [94, 26]] } };
  const symmetrical = { path: [[2, 44], [14, 84], [30, 24], [46, 68], [60, 38], [70, 54]], lines: [[[8, 87], [84, 49]], [[22, 20], [84, 50]]], end: { 1: [[80, 54], [96, 88]], "-1": [[78, 46], [94, 12]] } };
  const wedge = { path: [[2, 12], [18, 50], [30, 32], [46, 66], [58, 56], [70, 77]], lines: [[[8, 46], [88, 85]], [[14, 16], [88, 84]]], end: { 1: [[80, 84], [94, 98]], "-1": [[80, 74], [96, 24]] } };
  const channel = { path: [[2, 12], [18, 48], [32, 30], [50, 72], [64, 52], [74, 78]], lines: [[[8, 36], [90, 98]], [[14, 12], [94, 80]]], end: { 1: [[80, 92], [94, 100]], "-1": [[84, 70], [97, 26]] } };
  const flag = { path: [[4, 8], [34, 74], [44, 60], [52, 70], [62, 58], [70, 66]], lines: [[[32, 76], [82, 70]], [[38, 60], [82, 54]]], end: { 1: [[80, 72], [96, 98]] } };
  const levelUp = { path: [[2, 26], [16, 64], [30, 34], [46, 64], [60, 40], [72, 58]], lines: [[[6, 64], [96, 64]]], end: { 1: [[78, 64], [95, 94]] } };
  const bounceUp = { path: [[2, 82], [18, 36], [34, 70], [50, 36], [64, 66], [78, 36]], lines: [[[6, 36], [96, 36]]], end: { 1: [[86, 52], [96, 78]] } };
  function drawing({ kind, form, way }) {
    const down = (d) => (way > 0 ? flip(d) : d), up = (d) => (way < 0 ? flip(d) : d);
    switch (kind) {
      case "double": return down(twoTops);
      case "triple": return down(threeTops);
      case "head": return down(head);
      case "rectangle": return box4;
      case "triangle": return form === "ascending" ? ascending : form === "descending" ? flip(ascending) : symmetrical;
      case "wedge": return form === "rising" ? wedge : flip(wedge);
      case "channel": return form === "rising" ? channel : flip(channel);
      case "flag": return up(flag);
      case "level_bounce": return up(bounceUp);
      default: return up(levelUp);
    }
  }
  function book(p) {
    const d = drawing(p), place = ([x, y]) => [10 + x * 2.2, 160 - y * 1.5];
    const picture = svg("svg", { viewBox: "0 0 240 170", role: "img", "aria-label": `The book’s drawing of ${p.name.toLowerCase()}` });
    d.lines.forEach((line) => picture.append(svg("path", { d: path(line.map(place)), class: "edge" })));
    picture.append(svg("path", { d: path(d.path.map(place)), class: "price" }));
    const last = d.path.at(-1);
    for (const way of p.way ? [p.way] : [1, -1]) {
      const end = [last, ...d.end[way]].map(place);
      const [[x0, y0], [x, y]] = end.slice(-2), turn = Math.atan2(y - y0, x - x0) * 180 / Math.PI;
      const tone = way > 0 ? "up" : "down";
      picture.append(svg("path", { d: path(end), class: `next ${tone}` }), svg("path", { d: "M2 0L-9 -5.5V5.5Z", transform: `translate(${x} ${y}) rotate(${turn})`, class: `tip ${tone}` }));
    }
    return picture;
  }

  function real(p) {
    const c = p.chart, W = 620, H = 230, left = 6, right = 86, top = 12, bottom = 24;
    const prices = [...c.bars.flatMap((b) => [b[2], b[3]]), ...c.lines.flat().map((q) => q[1])];
    let low = Math.min(...prices), high = Math.max(...prices);
    const room = (high - low) * 0.5; // an aim far away would squeeze the candles
    const aim = c.aim !== null && c.aim > low - room && c.aim < high + room ? c.aim : null;
    if (aim !== null) { low = Math.min(low, aim); high = Math.max(high, aim); }
    const pad = Math.max((high - low) * 0.06, 1);
    [low, high] = [low - pad, high + pad];
    const span = Math.max(c.to - c.from, 5);
    const x = (minute) => left + (minute - c.from) / span * (W - left - right);
    const y = (price) => top + (high - price) / (high - low) * (H - top - bottom);
    const picture = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${p.name} on ${p.index}, five-minute candles` });
    const text = (words, at, className, anchor = "start") => { const n = svg("text", { x: at[0], y: at[1], class: className, "text-anchor": anchor }); n.textContent = words; return n; };
    // The times from which to which the pattern is there, shaded and written under the chart.
    const ends = [];
    if (c.span) {
      const [begin, end, first, last] = c.span, a = Math.max(x(begin), left), b = x(end);
      picture.append(svg("rect", { x: a, width: Math.max(b - a, 1), y: top, height: H - top - bottom, class: "span" }));
      if (begin >= c.from) ends.push([a, first]);
      if (!ends.length || b - a > 44) ends.push([b, last]);
      for (const [place, label] of ends) picture.append(text(label, [Math.max(place, 20), H - 7], "strong", "middle"));
    }
    const free = (place) => ends.every(([other]) => Math.abs(Math.max(other, 20) - place) > 44);
    for (const [minute, label] of c.times) picture.append(svg("line", { x1: x(minute), x2: x(minute), y1: top, y2: H - bottom, class: "grid" }), text(x(minute) < 22 || !free(x(minute)) ? "" : label, [x(minute), H - 7], "soft", "middle"));
    if (c.bought !== null) picture.append(svg("line", { x1: x(c.bought), x2: x(c.bought), y1: top, y2: H - bottom, class: "bought" }), text("You bought", [x(c.bought) + (x(c.bought) > W - 150 ? -5 : 5), top + 9], "strong", x(c.bought) > W - 150 ? "end" : "start"));
    const wide = Math.max(2, (W - left - right) / (span / 5) * 0.6);
    for (const [minute, first, most, least, last] of c.bars) {
      const middle = x(minute + 2.5), tone = last >= first ? "up" : "down";
      picture.append(
        svg("line", { x1: middle, x2: middle, y1: y(most), y2: y(least), class: `wick ${tone}` }),
        svg("rect", { x: middle - wide / 2, width: wide, y: y(Math.max(first, last)), height: Math.max(1, Math.abs(y(first) - y(last))), class: `body ${tone}` }));
    }
    const at = ([minute, price]) => [x(minute + 0.5), y(price)];
    for (const line of c.lines) picture.append(svg("path", { d: path(line.map(at)), class: "edge" }));
    const turns = c.joined && c.broke ? [...c.points, c.broke] : c.points;
    if (c.joined && turns.length > 1) picture.append(svg("path", { d: path(turns.map(at)), class: "shape" }));
    c.points.forEach((q) => picture.append(svg("circle", { cx: at(q)[0], cy: at(q)[1], r: 4.5, class: "turn" })));
    if (c.broke) picture.append(svg("circle", { cx: at(c.broke)[0], cy: at(c.broke)[1], r: 5.5, class: `broke ${p.way > 0 ? "up" : "down"}` }));
    if (aim !== null) picture.append(svg("line", { x1: Math.max(left, Math.min(x(c.broke[0]), W - right - 70)), x2: W - right, y1: y(aim), y2: y(aim), class: `aim ${p.way > 0 ? "up" : "down"}` }), text("Book’s aim", [W - right + 5, y(aim) + 4], "soft"));
    const newest = c.bars.at(-1);
    if (newest && (aim === null || Math.abs(y(newest[4]) - y(aim)) > 13)) picture.append(text(Math.round(newest[4]).toLocaleString("en-IN"), [W - right + 5, y(newest[4]) + 4], "strong"));
    return picture;
  }

  const title = make("b", { className: "title" }), since = make("span"), story = make("p"), next = make("p"), stays = make("p", { className: "past" });
  const past = make("p", { className: "past" }), verdict = make("b"), counted = make("span");
  past.append(verdict, " ", counted);
  const advice = make("b"), act = (what) => send({ type: "pattern", do: what, id });
  const follow = make("button", { type: "button", className: "follow", textContent: "Follow it: sell now, on paper", onclick: () => act("follow") });
  const ignore = make("button", { type: "button", textContent: "Ignore it", onclick: () => act("ignore") });
  const caution = make("small");
  const choice = make("div", { className: "choice" }, advice, follow, ignore, caution);
  choice.setAttribute("aria-live", "polite");
  const others = make("p", { className: "others" });
  const bookBox = make("div"), realBox = make("div");
  const pictures = make("div", { className: "pictures" },
    make("figure", {}, make("figcaption", { textContent: "In the books" }), bookBox),
    make("figure", {}, make("figcaption", { textContent: "On the chart now, five-minute candles" }), realBox));
  const toggle = make("button", { type: "button", className: "switch", onclick: () => send({ type: "pattern", do: "switch", value: toggle.getAttribute("aria-checked") !== "true" }) }, make("i"));
  toggle.setAttribute("role", "switch");
  toggle.setAttribute("aria-label", "Trend and chart pattern");
  const state = make("span");
  const bar = make("div", { className: "bar" }, toggle, make("p", {}, make("b", { textContent: "Trend and chart pattern" }), state));
  const trend = make("b"), why = make("span");
  const trendRow = make("p", { className: "trend" }, make("span", { textContent: "Trend now" }), " ", trend, " ", why);
  const words = make("div", { className: "words" }, make("div", {}, title, " ", since), story, next, past, stays, choice, others);
  const body = make("div", { className: "body" }, words, pictures);
  box.append(bar, trendRow, body);
  const SAYS = { sell: "says sell", hold: "says hold", watch: "wait", up: "points up", down: "points down" };

  function draw(message, sender) {
    const p = message.patterns;
    box.hidden = !p;
    if (!p) return;
    [send, id] = [sender, p.id];
    toggle.setAttribute("aria-checked", p.on);
    put(state, p.on ? "On, before and after a buy. It never buys or sells by itself." : "Off.");
    trendRow.hidden = body.hidden = !p.on;
    if (!p.on) { box.dataset.suggests = ""; return; }
    put(trend, p.trend.text);
    trend.className = p.trend.way > 0 ? "gain" : p.trend.way < 0 ? "loss" : "";
    put(why, p.trend.reasons);
    put(title, p.name);
    put(story, p.story);
    const clear = Boolean(p.id);
    for (const node of [since, next, past, stays, choice, pictures]) node.hidden = !clear;
    others.hidden = !p.others?.length;
    box.dataset.suggests = p.ignored ? "ignored" : p.suggests;
    if (!clear) return;
    put(since, `${p.when}${p.forming ? ", still forming" : ""}`);
    put(stays, p.until ? `This stays here until ${p.until} at the latest. It goes earlier if the price closes back over the broken line.` : "");
    stays.hidden = !p.until;
    put(next, p.expects);
    put(verdict, p.record.verdict);
    put(counted, p.record.text);
    put(advice, p.ignored ? "You ignored this one. It stays quiet until the pattern changes." : p.advice);
    follow.hidden = ignore.hidden = p.suggests !== "sell" || p.ignored;
    caution.hidden = follow.hidden;
    put(caution, p.caution);
    follow.disabled = ignore.disabled = Boolean(message.selling);
    put(follow, message.selling ? "Selling…" : "Follow it: sell now, on paper");
    put(others, `Also there: ${p.others.map((o) => `${o.text}, ${o.when} (${SAYS[o.suggests]})`).join("; ")}.`);
    const look = JSON.stringify([p.id, p.chart]);
    if (pictures.dataset.look === look) return;
    pictures.dataset.look = look;
    bookBox.replaceChildren(book(p));
    realBox.replaceChildren(real(p));
  }
  return { draw };
})();
